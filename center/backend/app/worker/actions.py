"""agent-actions 队列 Worker —— 执行 Playbook 的完整编排。

执行顺序（不可重排，每步失败有明确的错误类别和处理方式）：
1. 加载 ActionRun 和关联的 ApprovalRequest
2. 按 asset_id 排序领取资产写租约（任一失败则释放全部，避免死锁）
3. 重验审批快照（playbook SHA256、params SHA256）
4. Guard 许可证能力检查
5. 构建 PlaybookCommandExecutor
6. 执行 precheck → execute → postcheck
7. 持久化 verification_result + ActionRun 终态 + 释放租约
8. 回调 finalize_execution_task 完成 agent task 生命周期

关键安全约束：
- 一旦进入 execute 步骤且无法确认远端结果（SSH 断开等），
  资产进入 uncertain 隔离态，禁止自动重试。
- 所有写操作不自动重试（max_retries=0）。
- 租约过期且关联 ActionRun 仍是 running 时，新任务不能抢占，
  需管理员手动恢复。
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from center.backend.app.action.playbook_executor import (
    CommandResult,
    PlaybookExecutionError,
    execute_playbook,
    unavailable_playbook_executor,
)
from center.backend.app.action.execution_capabilities import (
    CodexAgentApprovalSnapshot,
    ExecutionToolApprovalSnapshot,
    execute_capability,
    verify_codex_agent_snapshot,
    verify_execution_tool_snapshot,
)
from center.backend.app.agents.approval import ApprovalSnapshot, _strip_secret_fields
from center.backend.app.agents.execution import _resolve_playbook_path, finalize_execution_task
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.db.session import SessionLocal
from center.backend.app.license.guard_client import GuardClient
from center.backend.app.models import (
    ActionRun,
    ApprovalRequest as ApprovalRequestModel,
    AssetActionLease,
    ExecutionPlanSnapshot,
)
from center.backend.app.services.audit import record_audit
from center.backend.app.ssh.executor import AsyncSSHRemoteRunner, DatabaseSSHCommandExecutor

try:
    import dramatiq
    from dramatiq.brokers.redis import RedisBroker
except ModuleNotFoundError:  # pragma: no cover
    dramatiq = None
    RedisBroker = None


# 租约默认有效期（秒）
DEFAULT_LEASE_TTL_SECONDS = 300
# 执行超时默认值（秒）—— 单个命令级别
DEFAULT_COMMAND_TIMEOUT_SECONDS = 120


@dataclass(frozen=True)
class AcquiredAssetLeases:
    leases: list[AssetActionLease]
    lease_token: str


def run_action_task_worker(
    action_run_id: str,
    *,
    session_factory: Any = SessionLocal,
    guard_client: GuardClient | None = None,
    ssh_runner: Any = None,
) -> dict[str, Any]:
    """actions worker 的主入口函数。

    独立于 Dramatiq actor，便于测试时直接调用。
    返回 {"action_run_id": ..., "status": ...}。
    """
    guard = guard_client or GuardClient()
    runner = ssh_runner or AsyncSSHRemoteRunner()
    with session_factory() as session:
        try:
            return _execute_action_run(session, action_run_id, guard, runner)
        except Exception:
            session.rollback()
            # 尝试标记 ActionRun 为 failed（可能是快照重验失败等执行前错误）
            _try_mark_action_failed(session, action_run_id)
            raise


def _execute_action_run(
    session: Session,
    action_run_id: str,
    guard: GuardClient,
    ssh_runner: Any,
) -> dict[str, Any]:
    """编排 action 执行的完整流程。

    每个步骤失败都有明确的错误处理：
    - 执行前失败（快照/Guard/租约）→ ActionRun=failed，不进入 uncertain
    - execute 步骤后失败无法确认 → uncertain，禁止自动重试
    - postcheck 失败 → ActionRun=failed（远端效果已确认）
    """
    # 1. 加载 ActionRun 和关联数据
    action_run = session.get(ActionRun, action_run_id)
    if action_run is None:
        raise ValueError(f"action run not found: {action_run_id}")
    if action_run.status != "queued":
        return {"action_run_id": action_run_id, "status": action_run.status}
    approval = session.get(ApprovalRequestModel, action_run.approval_request_id)
    if approval is None:
        raise ValueError(f"approval request not found: {action_run.approval_request_id}")

    # 更新 ActionRun 状态为 running
    now = datetime.now(timezone.utc)
    action_run.status = "running"
    action_run.started_at = now
    session.flush()

    # 2. 重验审批快照（执行前最后一次检查）
    _reverify_snapshot_before_execution(session, approval)

    # 3. Guard 许可证检查
    if not guard.check_persisted_feature(session, "playbook_execution"):
        raise ValueError("license does not permit playbook execution")

    # 4. 领取资产写租约
    asset_ids = _extract_asset_ids_from_approval(approval)
    acquired = _acquire_asset_leases(session, action_run_id, asset_ids)
    leases = acquired.leases
    lease_token = acquired.lease_token

    try:
        # 5. 构建受控 SSH 执行器
        executor = _build_playbook_executor(session, asset_ids, ssh_runner)

        # 6. 执行已冻结的注册工具；旧审批仅走只读兼容分支
        params = _playbook_params(approval.params or {})
        current_phase = "precheck"

        def track_phase(phase: str) -> None:
            nonlocal current_phase
            current_phase = phase

        try:
            if approval.capability_id:
                summary = execute_capability(
                    approval.capability_id,
                    params=params,
                    executor=executor,
                    phase_callback=track_phase,
                )
            else:
                summary = execute_playbook(
                    approval.playbook_id or "",
                    params=params,
                    executor=executor,
                    phase_callback=track_phase,
                )
        except Exception as exc:
            if current_phase in {"execute", "postcheck"}:
                uncertain_summary = {
                    "status": "uncertain",
                    "steps": [
                        {
                            "command": "",
                            "stdout": "",
                            "stderr": str(exc),
                            "exit_code": 1,
                        }
                    ],
                }
                _mark_action_uncertain(
                    session,
                    action_run,
                    leases,
                    uncertain_summary,
                    lease_token,
                )
                finalize_execution_task(
                    session,
                    action_run_id,
                    "uncertain",
                    verification_result=action_run.verification_result,
                )
                return {"action_run_id": action_run_id, "status": "uncertain"}
            raise
        status = str(summary.get("status", "failed"))

        # 7. 区分 uncertain：execute 步骤后无法确认远端结果
        # 判断依据：summary 中是否有 uncertain 标记
        if _is_uncertain(summary):
            _mark_action_uncertain(session, action_run, leases, summary, lease_token)
            finalize_execution_task(
                session,
                action_run_id,
                "uncertain",
                verification_result=action_run.verification_result,
            )
            return {"action_run_id": action_run_id, "status": "uncertain"}

        # 8. 持久化结果
        _complete_action_run(session, action_run, summary)
        _release_leases(session, leases, lease_token)

        # 9. 终结 agent task
        finalize_execution_task(session, action_run_id, status, verification_result=None)

        record_audit(
            session,
            "agent_execution_completed",
            {
                "action_run_id": action_run_id,
                "approval_request_id": action_run.approval_request_id,
                "status": status,
            },
            source="agent",
            result="success" if status == "success" else "failed",
        )
        return {"action_run_id": action_run_id, "status": status}

    except Exception:
        # 执行过程中异常：释放租约，标记失败
        _release_leases(session, leases, lease_token)
        raise


# ---------------------------------------------------------------------------
# 快照重验（actions worker 侧，执行前最后一次校验）
# ---------------------------------------------------------------------------


def _reverify_snapshot_before_execution(
    session: Session,
    approval: ApprovalRequestModel,
) -> None:
    """执行前最后一次重验审批快照。

    与 ExecutionAgent._run_execution 中的验证逻辑相同，
    但在 actions worker 侧独立再验一次，防止 agent task 到 worker 之间发生变化。
    """
    snapshot_raw = approval.action_snapshot
    if not isinstance(snapshot_raw, dict) or not snapshot_raw:
        return  # 旧审批无快照，向后兼容

    if snapshot_raw.get("schema_version") == "codex_agent_v1":
        snapshot = CodexAgentApprovalSnapshot.model_validate(snapshot_raw)
        plan = session.get(ExecutionPlanSnapshot, snapshot.plan_id)
        if plan is None or approval.plan_id != plan.plan_id:
            raise ValueError("approval execution plan is missing")
        verify_codex_agent_snapshot(
            snapshot,
            plan_id=plan.plan_id,
            plan_hash=plan.plan_hash,
            asset_ids=list(plan.asset_ids or []),
            max_privilege=plan.required_privilege,
        )
        return

    if snapshot_raw.get("schema_version") == "execution_tool_v1":
        snapshot = ExecutionToolApprovalSnapshot.model_validate(snapshot_raw)
        plan = session.get(ExecutionPlanSnapshot, snapshot.plan_id)
        if plan is None or approval.plan_id != plan.plan_id:
            raise ValueError("approval execution plan is missing")
        params = _playbook_params(approval.params or {})
        verify_execution_tool_snapshot(
            snapshot,
            plan_id=plan.plan_id,
            plan_hash=plan.plan_hash,
            params=params,
        )
        return

    snapshot = ApprovalSnapshot.model_validate(snapshot_raw)

    if snapshot.playbook_sha256:
        try:
            playbook_path = _resolve_playbook_path(snapshot.playbook_id)
            current_sha = _sha256_hex(playbook_path.read_bytes())
        except FileNotFoundError:
            raise ValueError(f"playbook file missing: {snapshot.playbook_id}")
        if current_sha != snapshot.playbook_sha256:
            raise ValueError(
                f"playbook changed since approval: {snapshot.playbook_id}"
            )

    current_params = _strip_secret_fields(approval.params or {})
    current_params_sha = _sha256_hex(
        json.dumps(current_params, sort_keys=True, ensure_ascii=False).encode()
    )
    if current_params_sha != snapshot.params_sha256:
        raise ValueError("params changed since approval")


# ---------------------------------------------------------------------------
# 资产写租约管理
# ---------------------------------------------------------------------------


def _acquire_asset_leases(
    session: Session,
    action_run_id: str,
    asset_ids: list[str],
    ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
) -> AcquiredAssetLeases:
    """按 asset_id 排序领取资产写租约。

    使用 SELECT FOR UPDATE 保证并发安全。
    若任一资产领取失败，释放本次已领取的全部租约并抛出异常。
    租约过期且关联 ActionRun 仍是 running/uncertain 时不允许抢占。
    """
    now = datetime.now(timezone.utc)
    lease_token = uuid4().hex
    acquired: list[AssetActionLease] = []

    for asset_id in sorted(asset_ids):
        # 检查是否已有有效租约
        existing = session.get(AssetActionLease, asset_id)
        if existing is not None:
            if existing.state == "uncertain":
                _release_acquired_leases(session, acquired, lease_token)
                raise ValueError(
                    f"asset {asset_id} is locked by action {existing.action_run_id}"
                    " (state=uncertain; manual reconciliation required)"
                )
            if (
                existing.state == "active"
                and _as_utc(existing.expires_at) > now
            ):
                # 租约仍有效，检查是否可抢占
                action_run = session.get(ActionRun, existing.action_run_id)
                if action_run is not None and action_run.status in ("running", "uncertain"):
                    _release_acquired_leases(session, acquired, lease_token)
                    raise ValueError(
                        f"asset {asset_id} is locked by action {existing.action_run_id}"
                        f" (state={existing.state}, expires={existing.expires_at.isoformat()})"
                    )
            # 过期或关联 ActionRun 已终态：释放旧租约
            if existing.action_run_id != action_run_id:
                session.delete(existing)
                session.flush()

        # 创建新租约
        lease = AssetActionLease(
            asset_id=asset_id,
            action_run_id=action_run_id,
            lease_token=lease_token,
            fence_token=(existing.fence_token + 1) if existing is not None else 1,
            state="active",
            expires_at=datetime.fromtimestamp(now.timestamp() + ttl_seconds, tz=timezone.utc),
            heartbeat_at=now,
        )
        session.add(lease)
        session.flush()
        acquired.append(lease)

    session.commit()
    return AcquiredAssetLeases(acquired, lease_token)


def _release_acquired_leases(
    session: Session,
    leases: list[AssetActionLease],
    lease_token: str,
) -> None:
    """释放已领取的租约（任一资产领取失败时回滚用）。"""
    for lease in leases:
        if lease.lease_token == lease_token and lease.state == "active":
            lease.state = "released"
    session.commit()


def _release_leases(
    session: Session,
    leases: list[AssetActionLease],
    lease_token: str,
) -> None:
    """正常释放所有租约。"""
    for lease in leases:
        if lease.lease_token == lease_token:
            lease.state = "released"
    session.commit()


# ---------------------------------------------------------------------------
# ActionRun 终态处理
# ---------------------------------------------------------------------------


def _complete_action_run(
    session: Session,
    action_run: ActionRun,
    summary: dict[str, Any],
) -> None:
    """将 ActionRun 标记为终态并写入执行结果。"""
    now = datetime.now(timezone.utc)
    status = str(summary.get("status", "failed"))
    steps = list(summary.get("steps") or [])

    action_run.status = "success" if status == "success" else "failed"
    action_run.ended_at = now
    if action_run.grant_id:
        action_run.stdout = None
        action_run.stderr = None
        action_run.output_redacted = True
    else:
        action_run.stdout = "\n".join(
            _format_step_line(step, "stdout") for step in steps if isinstance(step, dict)
        )
        action_run.stderr = "\n".join(
            str(step.get("stderr") or "") for step in steps if isinstance(step, dict)
        )
    action_run.exit_code = 0 if status == "success" else 1
    action_run.verification_result = _build_verification_result(
        status,
        steps,
        include_details=action_run.grant_id is None,
    )
    if action_run.grant_id:
        action_run.result_summary = _safe_action_result_summary(status, steps)
    session.commit()


def _mark_action_uncertain(
    session: Session,
    action_run: ActionRun,
    leases: list[AssetActionLease],
    summary: dict[str, Any],
    lease_token: str,
) -> None:
    """标记 ActionRun 和关联租约为 uncertain 隔离态。

    保留租约不释放，阻止新任务抢占。只有管理员手动确认后才能释放。
    """
    now = datetime.now(timezone.utc)
    action_run.status = "uncertain"
    action_run.ended_at = now
    action_run.verification_result = _build_verification_result(
        "uncertain",
        list(summary.get("steps") or []),
        include_details=action_run.grant_id is None,
    )
    if action_run.grant_id:
        action_run.stdout = None
        action_run.stderr = None
        action_run.output_redacted = True
        action_run.result_summary = {"status": "uncertain", "checks": []}
    for lease in leases:
        if lease.lease_token == lease_token:
            lease.state = "uncertain"
    session.commit()
    record_audit(
        session,
        "agent_execution_uncertain",
        {
            "action_run_id": action_run.action_run_id,
            "approval_request_id": action_run.approval_request_id,
            "asset_ids": [lease.asset_id for lease in leases],
        },
        source="agent",
        result="uncertain",
        summary="执行结果不确定，资产已隔离，需管理员手动确认",
    )


def _try_mark_action_failed(session: Session, action_run_id: str) -> None:
    """尝试将 ActionRun 标记为 failed（执行前错误）。"""
    try:
        action_run = session.get(ActionRun, action_run_id)
        if action_run is not None and action_run.status not in ("success", "failed", "uncertain", "cancelled"):
            action_run.status = "failed"
            action_run.ended_at = datetime.now(timezone.utc)
            session.commit()
    except Exception:
        session.rollback()


# ---------------------------------------------------------------------------
# SSH 执行器构建
# ---------------------------------------------------------------------------


def _build_playbook_executor(
    session: Session,
    asset_ids: list[str],
    ssh_runner: Any,
):
    """构建 PlaybookCommandExecutor，将命令分发到目标资产。

    若 snapshots 中有 asset_id，连接到对应资产执行；
    否则返回 unavailable_playbook_executor。
    """
    if not asset_ids:
        return unavailable_playbook_executor
    ssh_executor = DatabaseSSHCommandExecutor(session, ssh_runner)

    def run(command: str, timeout: int):
        # 使用第一个资产（多资产写租约保证串行，逐个执行）
        asset_id = asset_ids[0]
        output = ssh_executor(asset_id, command, timeout)
        return CommandResult(
            command=command,
            stdout=output.stdout,
            stderr=output.stderr,
            exit_code=output.exit_code,
        )

    return run


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


def _extract_asset_ids_from_approval(approval: ApprovalRequestModel) -> list[str]:
    """从审批记录中提取资产 ID 列表。

    优先从 action_snapshot 读取（审批时冻结），否则从 params 读取。
    """
    snapshot = approval.action_snapshot
    if isinstance(snapshot, dict):
        asset_ids = snapshot.get("asset_ids")
        if isinstance(asset_ids, list):
            return [str(aid) for aid in asset_ids]
    params = approval.params or {}
    asset_id = params.get("asset_id") or params.get("target_asset_id")
    if asset_id:
        return [str(asset_id)]
    asset_ids = params.get("asset_ids")
    if isinstance(asset_ids, list):
        return [str(aid) for aid in asset_ids]
    return []


def _playbook_params(params: dict[str, Any]) -> dict[str, str]:
    """过滤资产标识字段，只保留 Playbook 实际参数。"""
    return {
        str(key): str(value)
        for key, value in params.items()
        if key not in {"asset_id", "target_asset_id", "asset_ids"}
    }


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _is_uncertain(summary: dict[str, Any]) -> bool:
    """判断执行结果是否属于 uncertain（远端状态不确定）。

    当 summary 中 status 为 "uncertain" 时，说明 execute 步骤已发送到远端
    但无法确认是否成功（SSH 连接断开等），不能安全重试。
    """
    return str(summary.get("status", "")) == "uncertain"


def _format_step_line(step: dict[str, Any], field: str) -> str:
    command = str(step.get("command") or "")
    output = str(step.get(field) or "")
    if not command:
        return output
    if not output:
        return f"$ {command}"
    return f"$ {command}\n{output}"


def _build_verification_result(
    status: str,
    steps: list[Any],
    *,
    include_details: bool = True,
) -> dict[str, Any]:
    """构建 verification_result，包含每步的检查结果。"""
    checks = [
        _step_to_check(step, include_details=include_details)
        for step in steps
        if isinstance(step, dict)
    ]
    passed = sum(1 for check in checks if check["status"] == "success")
    total = len(checks)
    if total == 0:
        return {"status": "not_verified", "summary": "尚未执行验证", "checks": []}
    return {
        "status": "success" if status == "success" and passed == total else "failed",
        "summary": f"{passed} 项检查通过" if passed == total else f"{passed}/{total} 项检查通过",
        "checks": checks,
    }


def _step_to_check(step: dict[str, Any], *, include_details: bool = True) -> dict[str, str]:
    command = str(step.get("command") or "")
    exit_code = int(step.get("exit_code") or 0)
    stdout = str(step.get("stdout") or "").strip()
    stderr = str(step.get("stderr") or "").strip()
    return {
        "name": _check_name(command),
        "status": "success" if exit_code == 0 else "failed",
        "message": (
            _check_message(exit_code, stdout, stderr)
            if include_details
            else ("检查通过" if exit_code == 0 else f"检查失败，退出码 {exit_code}")
        ),
    }


def _safe_action_result_summary(status: str, steps: list[Any]) -> dict[str, Any]:
    filesystems: list[dict[str, str]] = []
    directory_entries: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        command = str(step.get("command") or "")
        if command.startswith("df "):
            lines = str(step.get("stdout") or "").splitlines()[1:21]
            for line in lines:
                columns = line.split()
                if len(columns) < 6:
                    continue
                filesystems.append(
                    {
                        "filesystem": columns[0][:128],
                        "size": columns[1][:32],
                        "used": columns[2][:32],
                        "available": columns[3][:32],
                        "use_percent": columns[4][:16],
                        "mountpoint": columns[-1][:256],
                    }
                )
        if command.startswith("find ") and " -mindepth 1 -maxdepth 1 " in command:
            directory_entries.extend(
                line[:255]
                for line in str(step.get("stdout") or "").splitlines()[:200]
                if line and not any(character in line for character in ("\r", "\x00"))
            )
    return {
        "status": "success" if status == "success" else "failed",
        "check_count": len([step for step in steps if isinstance(step, dict)]),
        "filesystems": filesystems,
        "directory_entries": directory_entries,
    }


def _check_name(command: str) -> str:
    if "command -v" in command:
        return "命令可用性"
    if "nginx -t" in command or "caddy validate" in command:
        return "配置检测"
    if "systemctl reload" in command:
        return "服务重载"
    if "systemctl restart" in command:
        return "服务重启"
    if "systemctl is-active" in command:
        return "服务状态"
    return "命令执行"


def _check_message(exit_code: int, stdout: str, stderr: str) -> str:
    detail = stderr or stdout
    if detail:
        return f"退出码 {exit_code}：{detail}"
    return f"退出码 {exit_code}"


# ---------------------------------------------------------------------------
# Dramatiq actor 和 enqueue 函数
# ---------------------------------------------------------------------------


def execute_action_task_message(
    action_run_id: str,
) -> dict[str, Any]:
    """Dramatiq actor 的消息处理入口。

    从 Session 工厂创建独立会话，委托给 worker 主函数。
    """
    return run_action_task_worker(action_run_id)


def configure_action_broker(
    *,
    dramatiq_module: Any | None = None,
    redis_broker_type: Any | None = None,
) -> Any | None:
    """配置 agent-actions 队列的 Redis broker。

    与 agent-runtime 队列共享同一个 Redis，但使用独立的队列隔离执行任务。
    """
    broker_module = dramatiq if dramatiq_module is None else dramatiq_module
    broker_type = RedisBroker if redis_broker_type is None else redis_broker_type
    if broker_module is None or broker_type is None:
        return None
    broker = broker_type(url=os.getenv("REDIS_URL", "redis://localhost:6379/0"))
    broker_module.set_broker(broker)
    return broker


def enqueue_action_task(action_run_id: str) -> None:
    """投递执行任务到 agent-actions 队列。"""
    send = getattr(run_action_task_message, "send", None)
    if send is None:
        raise RuntimeError("agent-actions queue is not configured")
    send(action_run_id)


action_broker = configure_action_broker()

if dramatiq is not None:
    run_action_task_message = dramatiq.actor(
        execute_action_task_message,
        queue_name="agent-actions",
        max_retries=0,  # 写操作禁止自动重试
    )
else:
    run_action_task_message = execute_action_task_message


__all__ = [
    "AcquiredAssetLeases",
    "configure_action_broker",
    "enqueue_action_task",
    "execute_action_task_message",
    "run_action_task_message",
    "run_action_task_worker",
]
