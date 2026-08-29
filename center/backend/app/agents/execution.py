"""执行验证 Agent —— 审批通过后执行 Playbook，包含完整验证链路。

执行顺序（由 worker/actions.py 的 Dramatiq actor 编排）：
1. 按 asset_id 排序领取写租约（任一失败则释放全部）
2. 重验审批快照（playbook SHA256 / params SHA256）
3. 调用 Guard 检查许可证能力（playbook_execution）
4. 校验签名并执行 precheck → execute → postcheck
5. 在同一事务中持久化 verification_result、ActionRun 终态
6. 释放租约并追加 AgentEvent

一旦进入 execute 步骤后无法确认远端结果，资产进入 uncertain 隔离态，
禁止自动重试，需管理员手动确认现场状态后恢复。
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from aiops_common.safe_text import assert_no_secret_material, redact_secret_material
from center.backend.app.action.execution_capabilities import (
    CODEX_EXECUTION_TOOL_NAMES,
    CodexAgentApprovalSnapshot,
    ExecutionToolApprovalSnapshot,
    get_execution_capability,
    is_codex_agent_tool,
    list_execution_capability_metadata,
    verify_codex_agent_snapshot,
    verify_execution_tool_snapshot,
)
from center.backend.app.agents.approval import ApprovalSnapshot
from center.backend.app.agents.repository import (
    AgentRuntimeRepository,
    ClaimedAgentTask,
)
from center.backend.app.agents.runtime import AgentDispatchResult
from center.backend.app.agents.tool_registry import ToolExecutionContext, ToolRegistry
from center.backend.app.agents.tools import (
    ToolDefinition,
    ToolResult,
)
from center.backend.app.license.guard_client import GuardClient
from center.backend.app.models import (
    ActionRun,
    AgentSession,
    ApprovalRequest as ApprovalRequestModel,
    ExecutionGrant,
    ExecutionPlanSnapshot,
    ExecutionTask,
    RiskAssessment,
    User,
)
from center.backend.app.services.audit import record_audit


class ExecutionRequest(BaseModel):
    """执行 Agent 的输入合同。

    approval_request_id 关联已批准的审批记录，执行前从 approval.action_snapshot
    中读取快照进行重验，而非信任传入参数。
    """

    model_config = ConfigDict(extra="forbid")

    approval_request_id: str = Field(min_length=1, max_length=128)
    action_run_id: str = Field(min_length=1, max_length=64)


class ExecutionResult(BaseModel):
    """执行 Agent 的输出结果。

    status 反映 ActionRun 当前状态：
    - queued: 已入队等待 actions worker 执行
    - running: worker 已开始执行
    - success/failed/uncertain: worker 执行后终态
    """

    model_config = ConfigDict(extra="forbid")

    action_run_id: str
    approval_request_id: str
    status: Literal["queued", "running", "success", "failed", "uncertain", "cancelled"]


class ExecutionAgent:
    """执行验证 Agent。

    职责：
    - 接收审批通过后的执行任务
    - 重验审批快照（playbook/params 未篡改）
    - Guard 许可证能力检查
    - 创建 ActionRun 并投递到 agent-actions 队列执行
    - 不直接执行 SSH 命令 —— 由 worker/actions.py 的独立 Worker 完成
    """

    def __init__(
        self,
        session: Any,
        *,
        guard_client: GuardClient | None = None,
        action_enqueuer: Any | None = None,
        codex_executor: Any | None = None,
    ) -> None:
        self.session = session
        self.guard_client = guard_client or GuardClient()
        self._action_enqueuer = action_enqueuer
        self._codex_executor = codex_executor
        self.tool_registry = ToolRegistry(session)
        self.tool_registry.register(
            ToolDefinition(
                name="execution.execute",
                version="v1",
                description="审批通过后执行 Playbook：重验快照 → Guard 检查 → 入队 actions worker → precheck/execute/postcheck",
                risk_level="R1",
                side_effect=True,
                allowed_agents=frozenset({"execution_verification"}),
                required_roles=frozenset({"operations_user", "system_admin"}),
                timeout_seconds=60,
                idempotent=True,
                audit_category="agent.execution.execute",
            ),
            input_schema=ExecutionRequest,
            handler=self._run_execution,
            safe_summary=lambda output: ToolResult(
                status="success",
                output_summary={
                    "action_run_id": output["action_run_id"],
                    "approval_request_id": output["approval_request_id"],
                    "status": output["status"],
                    "is_new": output.get("is_new", False),
                },
                object_refs={"action_run_id": output["action_run_id"]},
            ),
        )
        for metadata in list_execution_capability_metadata():
            tool_name = str(metadata["tool_name"])
            name, version = tool_name.rsplit(".", 1)
            risk_level = str(metadata["risk_level"])
            required_roles = (
                frozenset()
                if risk_level == "R0"
                else frozenset({"operations_user", "system_admin"})
                if risk_level == "R1"
                else frozenset({"system_admin"})
            )
            self.tool_registry.register(
                ToolDefinition(
                    name=name,
                    version=version,
                    description=str(metadata["description"]),
                    risk_level=risk_level,
                    side_effect=not bool(metadata["is_read_only"]),
                    allowed_agents=frozenset({"execution_verification"}),
                    required_roles=required_roles,
                    timeout_seconds=60,
                    idempotent=True,
                    audit_category=f"agent.execution.{name.replace('.', '_')}",
                ),
                input_schema=ExecutionRequest,
                handler=self._run_execution,
                safe_summary=lambda output: ToolResult(
                    status="success",
                    output_summary={
                        "action_run_id": output["action_run_id"],
                        "approval_request_id": output["approval_request_id"],
                        "status": output["status"],
                        "is_new": output.get("is_new", False),
                    },
                    object_refs={"action_run_id": output["action_run_id"]},
                ),
            )
        self.tool_registry.register(
            ToolDefinition(
                name="execution.observe",
                version="v1",
                description="在一次性 Grant 范围内执行只读 Playbook 并验证结果",
                risk_level="R0",
                side_effect=False,
                allowed_agents=frozenset({"execution_verification"}),
                required_roles=frozenset(),
                timeout_seconds=60,
                idempotent=True,
                audit_category="agent.execution.observe",
            ),
            input_schema=ExecutionRequest,
            handler=self._run_execution,
            safe_summary=lambda output: ToolResult(
                status="success",
                output_summary={
                    "action_run_id": output["action_run_id"],
                    "approval_request_id": output["approval_request_id"],
                    "status": output["status"],
                    "is_new": output.get("is_new", False),
                },
                object_refs={"action_run_id": output["action_run_id"]},
            ),
        )

    def run(self, task: ClaimedAgentTask) -> AgentDispatchResult:
        """Agent 入口 —— 校验任务类型、会话状态和 runtime mode 后调用工具。"""
        if task.agent_type != "execution_verification":
            raise ValueError("execution verification agent received a task for another agent")
        runtime_session = self.session.get(AgentSession, task.session_id)
        if runtime_session is None:
            raise ValueError("execution verification agent session does not exist")
        if runtime_session.runtime_mode != "active":
            raise ValueError(
                "execution verification agent takeover is disabled for this runtime mode"
            )
        if task.input_refs.get("workflow_kind") == "operator_execution":
            return self._run_granted(task)
        # 从 task input_refs 中读取审批 ID 和 action_run_id
        approval_request_id = task.input_refs.get("approval_request_id", "")
        action_run_id = task.input_refs.get("action_run_id", "")
        result = self.tool_registry.invoke(
            "execution.execute.v1",
            ToolExecutionContext(
                session_id=task.session_id,
                task_id=task.task_id,
                step_id=task.step_id,
                agent_type="execution_verification",
                actor_user_id=task.input_refs.get("actor_user_id", 1),
                actor_role="system_admin",
                idempotency_key=task.task_id,
                expected_risk_level="R1",
            ),
            {
                "approval_request_id": approval_request_id,
                "action_run_id": action_run_id,
            },
        )
        output_summary = dict(result.output_summary)
        is_new = output_summary.pop("is_new", False)

        if is_new:
            # 新创建的 ActionRun，投递到 actions worker 并等待完成
            return AgentDispatchResult.waiting_external(
                output_summary,
                after_state_commit=lambda: _enqueue_action_task(
                    action_run_id, enqueuer=self._action_enqueuer
                ),
            )
        # 已存在的 ActionRun（幂等复用），直接返回当前状态
        return AgentDispatchResult.completed(output_summary)

    def _run_granted(self, task: ClaimedAgentTask) -> AgentDispatchResult:
        record, plan, grant, approval = self._validate_grant(task)
        if self._codex_executor is not None:
            output_summary = self._codex_executor.run(task, record, plan, grant)
            if output_summary.get("status") in {"queued", "running"}:
                return AgentDispatchResult.waiting_external(output_summary)
            return AgentDispatchResult.completed(output_summary)
        tool_names = [name for name in list(grant.allowed_tools or []) if name != "execution.verify.v1"]
        if len(tool_names) != 1:
            raise ValueError("execution grant tool scope is unsupported")
        tool_name = tool_names[0]
        if record.capability_id:
            if tool_name != record.capability_id:
                raise ValueError("execution grant tool does not match the task capability")
            expected_risk = get_execution_capability(tool_name).risk_level
        elif tool_name in {"execution.observe.v1", "execution.execute.v1"}:
            expected_risk = "R0" if tool_name == "execution.observe.v1" else grant_risk(self.session, grant)
        else:
            raise ValueError("execution grant tool scope is unsupported")
        actor_user_id = approval.decided_by_user_id or record.requested_by_user_id
        actor_role = None
        if actor_user_id is not None:
            user = self.session.get(User, actor_user_id)
            if user is None or not user.is_active:
                raise ValueError("execution grant actor is not active")
            actor_role = user.role
        action_run_id = f"act_{grant.grant_id.removeprefix('grant_')[:48]}"
        result = self.tool_registry.invoke(
            tool_name,
            ToolExecutionContext(
                session_id=task.session_id,
                task_id=task.task_id,
                step_id=task.step_id,
                agent_type="execution_verification",
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                idempotency_key=f"grant:{grant.grant_hash}",
                expected_risk_level=expected_risk,
            ),
            {
                "approval_request_id": approval.approval_request_id,
                "action_run_id": action_run_id,
            },
        )
        output_summary = dict(result.output_summary)
        is_new = bool(output_summary.pop("is_new", False))
        action_run = self.session.get(ActionRun, action_run_id)
        if action_run is None:
            raise ValueError("granted execution did not create an ActionRun")
        action_run.session_id = task.session_id
        action_run.plan_id = plan.plan_id
        action_run.grant_id = grant.grant_id
        action_run.agent_task_id = task.task_id
        action_run.output_redacted = True
        grant.status = "consumed"
        grant.consumed_at = datetime.now(timezone.utc)
        record.status = "executing"
        record.current_phase = "execution"
        record.version += 1
        self.session.commit()
        from center.backend.app.services.execution_workflow import ExecutionWorkflowRepository

        ExecutionWorkflowRepository(self.session).append_event(
            record.execution_task_id,
            producer="execution_verification",
            event_type="execution.started",
            payload={
                "action_run_id": action_run.action_run_id,
                "grant_id": grant.grant_id,
                "tool_name": tool_name,
            },
            correlation_id=record.execution_task_id,
            causation_id=task.task_id,
        )
        if is_new:
            return AgentDispatchResult.waiting_external(
                output_summary,
                after_state_commit=lambda: _enqueue_action_task(
                    action_run_id,
                    enqueuer=self._action_enqueuer,
                ),
            )
        return AgentDispatchResult.completed(output_summary)

    def _validate_grant(
        self,
        task: ClaimedAgentTask,
    ) -> tuple[ExecutionTask, ExecutionPlanSnapshot, ExecutionGrant, ApprovalRequestModel]:
        execution_task_id = str(task.input_refs.get("execution_task_id") or "")
        plan_id = str(task.input_refs.get("plan_id") or "")
        grant_id = str(task.input_refs.get("grant_id") or "")
        record = self.session.get(ExecutionTask, execution_task_id)
        plan = self.session.get(ExecutionPlanSnapshot, plan_id)
        grant = self.session.get(ExecutionGrant, grant_id)
        if record is None or plan is None or grant is None:
            raise ValueError("execution grant references are invalid")
        expires_at = grant.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= datetime.now(timezone.utc):
            grant.status = "expired"
            self.session.commit()
            raise ValueError("execution grant expired")
        if grant.status != "active":
            replay = self.session.get(ActionRun, f"act_{grant.grant_id.removeprefix('grant_')[:48]}")
            if grant.status == "consumed" and replay is not None and replay.agent_task_id == task.task_id:
                approval = self.session.get(ApprovalRequestModel, grant.approval_request_id)
                if approval is None:
                    raise ValueError("execution grant approval is missing")
                return record, plan, grant, approval
            raise ValueError("execution grant is not active")
        if (
            record.active_plan_id != plan.plan_id
            or grant.execution_task_id != record.execution_task_id
            or grant.plan_id != plan.plan_id
            or grant.plan_hash != plan.plan_hash
            or sorted(grant.asset_ids or []) != sorted(plan.asset_ids or [])
        ):
            raise ValueError("execution grant does not match the active plan")
        plan_tools = sorted({str(item.get("tool_name")) for item in (plan.tool_intents or [])})
        if is_codex_agent_tool(record.capability_id):
            plan_tools = sorted(CODEX_EXECUTION_TOOL_NAMES)
        elif not record.capability_id:
            plan_tools = sorted(set(plan_tools) | {"execution.verify.v1"})
        if sorted(grant.allowed_tools or []) != plan_tools:
            raise ValueError("execution grant tool scope does not match the plan")
        approval = self.session.get(ApprovalRequestModel, grant.approval_request_id)
        if (
            approval is None
            or approval.status != "approved"
            or approval.plan_id != plan.plan_id
            or approval.plan_hash != plan.plan_hash
        ):
            raise ValueError("execution grant approval is invalid")
        _verify_approval_snapshot(approval, self.session)
        return record, plan, grant, approval

    def _run_execution(
        self,
        _context: ToolExecutionContext,
        request: ExecutionRequest,
        _timeout_seconds: int,
    ) -> dict[str, Any]:
        """执行前验证和 ActionRun 创建。

        1. 加载 ApprovalRequest 及其审批快照
        2. 重验快照：Playbook 文件哈希、参数哈希与审批时一致
        3. Guard 许可证能力检查
        4. 幂等：若已有同 approval 的 ActionRun 在非终态则复用
        5. 创建 ActionRun (status=queued)，持久化后返回
        """
        approval = self.session.get(ApprovalRequestModel, request.approval_request_id)
        if approval is None:
            raise ValueError(f"approval request not found: {request.approval_request_id}")
        if approval.status != "approved":
            raise ValueError(
                f"approval request is not in approved status: {approval.status}"
            )

        # 1. 重验审批快照
        _verify_approval_snapshot(approval, self.session)

        # 2. Guard 许可证能力检查
        if not self.guard_client.check_feature("active", "playbook_execution"):
            raise ValueError("license does not permit controlled agent execution")

        # 3. 幂等：检查是否已有同 action_run_id 的 ActionRun
        existing = _find_existing_action_run(self.session, request)
        if existing is not None:
            return {
                "action_run_id": existing.action_run_id,
                "approval_request_id": request.approval_request_id,
                "status": existing.status,
                "is_new": False,
            }

        # 4. 创建 ActionRun 记录
        action_run = _create_action_run(self.session, request)
        record_audit(
            self.session,
            "agent_execution_queued",
            {
                "action_run_id": action_run.action_run_id,
                "approval_request_id": request.approval_request_id,
            },
            source="agent",
        )
        return {
            "action_run_id": action_run.action_run_id,
            "approval_request_id": request.approval_request_id,
            "status": "queued",
            "is_new": True,
        }


def grant_risk(session: Session, grant: ExecutionGrant) -> Literal["R0", "R1", "R2", "R3"]:
    assessment = session.get(RiskAssessment, grant.risk_assessment_id)
    if assessment is None or assessment.effective_risk not in {"R0", "R1", "R2", "R3"}:
        raise ValueError("execution grant risk assessment is invalid")
    return assessment.effective_risk  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# 快照重验
# ---------------------------------------------------------------------------


def _verify_approval_snapshot(
    approval: ApprovalRequestModel,
    session: Session,
) -> None:
    """重验审批快照：对比当前 Playbook 文件哈希和参数哈希。

    检测审批后到执行前之间 Playbook 内容是否被替换、参数是否被修改。
    若快照不存在（旧审批记录），跳过重验并记录审计。
    """
    snapshot_raw = approval.action_snapshot
    if not isinstance(snapshot_raw, dict) or not snapshot_raw:
        # 旧审批记录没有快照，记录审计但放行（向后兼容）
        record_audit(
            session,
            "agent_execution_snapshot_missing",
            {"approval_request_id": approval.approval_request_id},
            source="agent",
            result="warning",
        )
        return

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
        record_audit(
            session,
            "agent_execution_snapshot_verified",
            {
                "approval_request_id": approval.approval_request_id,
                "tool_name": "codex.agent.v1",
            },
            source="agent",
        )
        return

    if snapshot_raw.get("schema_version") == "execution_tool_v1":
        snapshot = ExecutionToolApprovalSnapshot.model_validate(snapshot_raw)
        plan = session.get(ExecutionPlanSnapshot, snapshot.plan_id)
        if plan is None or approval.plan_id != plan.plan_id:
            raise ValueError("approval execution plan is missing")
        params = {
            str(key): value
            for key, value in (approval.params or {}).items()
            if key not in {"asset_id", "target_asset_id", "asset_ids"}
        }
        verify_execution_tool_snapshot(
            snapshot,
            plan_id=plan.plan_id,
            plan_hash=plan.plan_hash,
            params=params,
        )
        record_audit(
            session,
            "agent_execution_snapshot_verified",
            {
                "approval_request_id": approval.approval_request_id,
                "tool_name": snapshot.tool_name,
            },
            source="agent",
        )
        return

    snapshot = ApprovalSnapshot.model_validate(snapshot_raw)

    # 重验 Playbook 文件哈希
    if snapshot.playbook_sha256:
        try:
            playbook_path = _resolve_playbook_path(snapshot.playbook_id)
            current_playbook_sha256 = _sha256_hex(playbook_path.read_bytes())
        except FileNotFoundError:
            record_audit(
                session,
                "agent_execution_snapshot_playbook_missing",
                {"approval_request_id": approval.approval_request_id, "playbook_id": snapshot.playbook_id},
                source="agent",
                result="failed",
            )
            raise ValueError(
                f"playbook file missing at execution time: {snapshot.playbook_id}"
            )
        if current_playbook_sha256 != snapshot.playbook_sha256:
            record_audit(
                session,
                "agent_execution_snapshot_mismatch",
                {
                    "approval_request_id": approval.approval_request_id,
                    "playbook_id": snapshot.playbook_id,
                    "approved_sha256": snapshot.playbook_sha256,
                    "current_sha256": current_playbook_sha256,
                },
                source="agent",
                result="failed",
            )
            raise ValueError(
                f"playbook content changed since approval: {snapshot.playbook_id}"
                f" (approved={snapshot.playbook_sha256[:12]}"
                f" current={current_playbook_sha256[:12]})"
            )

    # 重验参数哈希
    current_params = _strip_secret_fields(approval.params or {})
    current_params_sha256 = _sha256_hex(
        json.dumps(current_params, sort_keys=True, ensure_ascii=False).encode()
    )
    if current_params_sha256 != snapshot.params_sha256:
        record_audit(
            session,
            "agent_execution_params_mismatch",
            {
                "approval_request_id": approval.approval_request_id,
                "approved_sha256": snapshot.params_sha256,
                "current_sha256": current_params_sha256,
            },
            source="agent",
            result="failed",
        )
        raise ValueError(
            f"execution params changed since approval"
            f" (approved={snapshot.params_sha256[:12]}"
            f" current={current_params_sha256[:12]})"
        )

    record_audit(
        session,
        "agent_execution_snapshot_verified",
        {"approval_request_id": approval.approval_request_id},
        source="agent",
    )


# ---------------------------------------------------------------------------
# ActionRun 管理
# ---------------------------------------------------------------------------


def _find_existing_action_run(
    session: Session,
    request: ExecutionRequest,
) -> ActionRun | None:
    """查找同一审批是否已有非终态的 ActionRun，实现幂等。

    若已有 queued 或 running 的 ActionRun，复用而非重复创建。
    若已有 success/failed/uncertain/cancelled 的 ActionRun，返回 None 允许重新创建。
    """
    from sqlalchemy import select

    existing = session.scalar(
        select(ActionRun).where(
            ActionRun.action_run_id == request.action_run_id,
        )
    )
    if existing is None:
        return None
    # 非终态可复用，终态返回 None 允许新建
    if existing.status in ("queued", "running"):
        return existing
    return None


def _create_action_run(
    session: Session,
    request: ExecutionRequest,
) -> ActionRun:
    """创建新的 ActionRun 记录，状态为 queued。"""
    action_run = ActionRun(
        action_run_id=request.action_run_id,
        approval_request_id=request.approval_request_id,
        status="queued",
    )
    session.add(action_run)
    session.flush()
    return action_run


# ---------------------------------------------------------------------------
# 公共辅助函数
# ---------------------------------------------------------------------------


def _enqueue_action_task(
    action_run_id: str,
    *,
    enqueuer: Any | None = None,
) -> None:
    """投递执行任务到 agent-actions 队列。

    若提供了自定义 enqueuer（测试注入），使用自定义的；
    否则尝试导入 Dramatiq actor。
    """
    if enqueuer is not None:
        enqueuer(action_run_id)
        return
    # 尝试导入并调用 Dramatiq actor
    try:
        from center.backend.app.worker.actions import run_action_task_message

        send = getattr(run_action_task_message, "send", None)
        if send is None:
            raise RuntimeError("agent-actions queue is not configured")
        send(action_run_id)
    except ImportError:
        raise RuntimeError(
            "agent-actions worker module is not available; "
            "ensure worker/actions.py is importable when running with Dramatiq"
        )


def _resolve_playbook_path(playbook_id: str) -> Path:
    """查找 Playbook 文件路径。"""
    root = Path(__file__).resolve().parents[4] / "playbooks"
    for path in root.glob("**/*.yaml"):
        raw_text = path.read_text()
        if (
            f"id: {playbook_id}" in raw_text
            or f'id: "{playbook_id}"' in raw_text
            or f"id: '{playbook_id}'" in raw_text
        ):
            return path
    raise FileNotFoundError(f"playbook not found: {playbook_id}")


def _sha256_hex(data: bytes) -> str:
    """计算字节数据的 SHA256 十六进制摘要。"""
    return hashlib.sha256(data).hexdigest()


def _strip_secret_fields(params: dict[str, Any]) -> dict[str, Any]:
    """移除参数中可能包含凭据的字段。"""
    secret_keys = {
        "password", "passwd", "private_key", "token",
        "secret", "api_key", "credential",
    }
    return {k: v for k, v in params.items() if k.lower() not in secret_keys}


# ---------------------------------------------------------------------------
# 从 actions worker 回调的终结函数
# ---------------------------------------------------------------------------


def finalize_execution_task(
    session: Session,
    action_run_id: str,
    status: str,
    verification_result: dict[str, Any] | None = None,
) -> bool:
    """actions worker 执行完成后回调，终结 waiting_external 的 agent task。

    通过 ActionRun 的 approval_request_id 反查 ApprovalRequest.agent_task_id，
    然后调用 finalize_external_task 完成 agent task 生命周期。
    """
    action_run = session.get(ActionRun, action_run_id)
    if action_run is None:
        return False
    approval = session.get(ApprovalRequestModel, action_run.approval_request_id)
    agent_task_id = action_run.agent_task_id or (
        approval.agent_task_id if approval is not None else None
    )
    if agent_task_id is None:
        return False
    repository = AgentRuntimeRepository(session)
    # 更新 verification_result
    if verification_result is not None:
        action_run.verification_result = verification_result
    succeeded = status == "success"
    finalized = repository.finalize_external_task(
        agent_task_id,
        succeeded=succeeded,
        output_summary={
            "action_run_id": action_run_id,
            "approval_request_id": action_run.approval_request_id,
            "status": status,
        },
        finalize_session=True,
    )
    if not finalized or action_run.plan_id is None:
        return finalized

    execution_task = session.scalar(
        select(ExecutionTask).where(ExecutionTask.active_plan_id == action_run.plan_id)
    )
    if execution_task is None:
        return finalized
    execution_task.status = (
        "completed" if status == "success" else "uncertain" if status == "uncertain" else "failed"
    )
    execution_task.current_phase = "completed"
    execution_task.failure_category = None if status == "success" else f"execution_{status}"
    execution_task.version += 1
    safe_result = {
        **_safe_structured_action_result(action_run.result_summary or {}),
        "status": status,
        "verification_status": str((action_run.verification_result or {}).get("status") or "unknown"),
        "checks": [
            {
                "name": str(item.get("name") or "验证"),
                "status": str(item.get("status") or "unknown"),
            }
            for item in list((action_run.verification_result or {}).get("checks") or [])[:20]
            if isinstance(item, dict)
        ],
    }
    assert_no_secret_material(safe_result, path="execution_result_summary")
    action_run.result_summary = safe_result
    action_run.output_redacted = True
    session.commit()
    from center.backend.app.services.execution_workflow import ExecutionWorkflowRepository

    workflow = ExecutionWorkflowRepository(session)
    workflow.append_event(
        execution_task.execution_task_id,
        producer="execution_verification",
        event_type="verification.completed",
        payload={
            "action_run_id": action_run.action_run_id,
            "status": safe_result["verification_status"],
            "checks": safe_result["checks"],
        },
        correlation_id=execution_task.execution_task_id,
        causation_id=agent_task_id,
    )
    workflow.append_event(
        execution_task.execution_task_id,
        producer="execution_verification",
        event_type=(
            "execution.completed"
            if status == "success"
            else "execution.uncertain"
            if status == "uncertain"
            else "execution.failed"
        ),
        payload={"action_run_id": action_run.action_run_id, "status": status},
        correlation_id=execution_task.execution_task_id,
        causation_id=agent_task_id,
    )
    if status == "success":
        _remember_verified_action(session, execution_task, action_run)
    return True


def _safe_structured_action_result(result_summary: dict[str, Any]) -> dict[str, Any]:
    """Preserve only bounded, customer-safe command result fields across finalization."""

    result: dict[str, Any] = {}
    check_count = result_summary.get("check_count")
    if isinstance(check_count, int) and 0 <= check_count <= 100:
        result["check_count"] = check_count

    filesystems: list[dict[str, str]] = []
    allowed_filesystem_fields = (
        "filesystem",
        "size",
        "used",
        "available",
        "use_percent",
        "mountpoint",
    )
    for raw_item in list(result_summary.get("filesystems") or [])[:20]:
        if not isinstance(raw_item, dict):
            continue
        filesystems.append(
            {
                key: redact_secret_material(str(raw_item.get(key) or ""))[:256]
                for key in allowed_filesystem_fields
            }
        )
    if filesystems:
        result["filesystems"] = filesystems

    directory_entries = [
        redact_secret_material(str(item))[:255]
        for item in list(result_summary.get("directory_entries") or [])[:200]
        if isinstance(item, str) and item.strip()
    ]
    if directory_entries:
        result["directory_entries"] = directory_entries
    return result


def _remember_verified_action(
    session: Session,
    execution_task: ExecutionTask,
    action_run: ActionRun,
) -> None:
    from uuid import uuid4

    from center.backend.app.models import AssetMemory

    for asset_id in [str(value) for value in (session.get(ExecutionPlanSnapshot, action_run.plan_id).asset_ids or [])]:
        memory_id = f"agmem_{uuid4().hex}"
        existing = list(
            session.scalars(
                select(AssetMemory)
                .where(
                    AssetMemory.asset_id == asset_id,
                    AssetMemory.category == "verified_action",
                    AssetMemory.superseded_at.is_(None),
                )
                .order_by(AssetMemory.created_at.desc(), AssetMemory.memory_id.desc())
            )
        )
        for stale in existing[4:]:
            stale.superseded_at = datetime.now(timezone.utc)
            stale.superseded_by = memory_id
        session.add(
            AssetMemory(
                memory_id=memory_id,
                asset_id=asset_id,
                category="verified_action",
                summary=f"已验证完成任务：{execution_task.objective or execution_task.description}"[:500],
                confidence=1.0,
                source_session_id=execution_task.agent_session_id or "",
                source_object_type="action_run",
                source_object_id=action_run.action_run_id,
                verified=True,
            )
        )
    session.commit()
