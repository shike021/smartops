"""执行验证 Agent 测试套件。

覆盖：输入校验、快照重验、Guard 检查、ActionRun 幂等、租约管理、
Dispatcher 注册、waiting_external 终结机制。
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError
from sqlalchemy import text as sa_text

from center.backend.app.agents.approval import ApprovalSnapshot
from center.backend.app.agents.execution import (
    ExecutionAgent,
    ExecutionRequest,
    ExecutionResult,
    _create_action_run,
    _find_existing_action_run,
    _verify_approval_snapshot,
    finalize_execution_task,
)
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.runtime import AgentDispatcher
from center.backend.app.agents.tool_registry import ToolExecutionError
from center.backend.app.agents.worker import get_agent_dispatcher
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.license.guard_client import GuardClient
from center.backend.app.models import (
    ActionRun,
    AgentSession,
    AgentTask,
    ApprovalRequest as ApprovalRequestModel,
    Asset,
    AssetActionLease,
    Incident,
    User,
)


# ---------------------------------------------------------------------------
# 测试数据工厂
# ---------------------------------------------------------------------------


def _seed_execution_user(session, *, user_id: int = 1) -> User:
    user = User(
        id=user_id,
        username="admin",
        password_hash="hashed",
        role="system_admin",
        is_active=True,
    )
    session.add(user)
    session.flush()
    return user


def _seed_execution_session(
    session,
    *,
    session_id: str = "ags_exec_1",
    runtime_mode: str = "active",
) -> AgentSession:
    """创建 AgentSession 并关联必要的资产数据。"""
    session.add(
        Asset(
            asset_id="asset_exec_1",
            hostname="web01",
            ip="10.0.0.1",
            asset_type="nginx",
            os_type="linux",
        )
    )
    session.flush()
    repository = AgentRuntimeRepository(
        session,
        now=lambda: datetime(2026, 7, 30, tzinfo=timezone.utc),
    )
    ags = repository.create_session(
        kind="playbook_execution",
        goal="执行验证测试",
        trigger_source="manual",
        asset_ids=["asset_exec_1"],
        runtime_mode=runtime_mode,
    )
    repository.update_session_status(
        ags.session_id,
        "running",
        expected_version=ags.version,
    )
    return ags


def _seed_incident(session, *, incident_id: str = "inc_exec_1") -> Incident:
    inc = Incident(
        incident_id=incident_id,
        title="Test incident",
        severity="medium",
        status="open",
        asset_ids=["asset_exec_1"],
        evidence={"items": [], "event_ids": []},
    )
    session.add(inc)
    session.flush()
    return inc


def _seed_approval(
    session,
    *,
    approval_request_id: str = "apr_exec_1",
    incident_id: str = "inc_exec_1",
    playbook_id: str = "nginx_config_test",
    status: str = "approved",
    agent_task_id: str | None = None,
    action_snapshot: dict | None = None,
    params: dict | None = None,
) -> ApprovalRequestModel:
    """创建审批记录，可选附带 action_snapshot。"""
    apr = ApprovalRequestModel(
        approval_request_id=approval_request_id,
        incident_id=incident_id,
        playbook_id=playbook_id,
        risk_level="R1",
        status=status,
        channel_id="ch_exec_1",
        approval_group="运维组",
        params=params or {"asset_id": "asset_exec_1"},
        agent_task_id=agent_task_id,
        action_snapshot=action_snapshot,
    )
    session.add(apr)
    session.flush()
    return apr


def _build_test_snapshot(
    *,
    playbook_id: str = "nginx_config_test",
    validated_params: dict | None = None,
    asset_ids: list | None = None,
) -> dict:
    """构建测试用的审批快照，包含正确的 playbook SHA256。"""
    import hashlib
    import json
    from pathlib import Path

    params = validated_params or {"asset_id": "asset_exec_1"}
    params_sha256 = hashlib.sha256(
        json.dumps(params, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()

    # 读取真实 playbook 文件计算 SHA256
    root = Path(__file__).resolve().parents[1] / "playbooks"
    playbook_sha256 = ""
    for path in root.glob("**/*.yaml"):
        raw = path.read_text()
        if f"id: {playbook_id}" in raw:
            playbook_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
            break

    return {
        "incident_id": "inc_exec_1",
        "evidence_revision": 1,
        "playbook_id": playbook_id,
        "playbook_sha256": playbook_sha256,
        "validated_params": params,
        "params_sha256": params_sha256,
        "asset_ids": asset_ids or ["asset_exec_1"],
        "risk_level": "R1",
    }


# ---------------------------------------------------------------------------
# ExecutionRequest 输入校验
# ---------------------------------------------------------------------------


class TestExecutionRequest:
    def test_valid_request(self) -> None:
        req = ExecutionRequest(
            approval_request_id="apr_1",
            action_run_id="act_1",
        )
        assert req.approval_request_id == "apr_1"
        assert req.action_run_id == "act_1"

    def test_approval_request_id_empty_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ExecutionRequest(approval_request_id="", action_run_id="act_1")

    def test_extra_fields_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ExecutionRequest(
                approval_request_id="apr_1",
                action_run_id="act_1",
                extra_field="no",  # type: ignore[call-arg]
            )


class TestExecutionResult:
    def test_valid_result(self) -> None:
        result = ExecutionResult(
            action_run_id="act_1",
            approval_request_id="apr_1",
            status="queued",
        )
        assert result.status == "queued"

    def test_invalid_status_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ExecutionResult(
                action_run_id="act_1",
                approval_request_id="apr_1",
                status="unknown",  # type: ignore[arg-type]
            )


# ---------------------------------------------------------------------------
# ExecutionAgent 核心行为
# ---------------------------------------------------------------------------


class TestExecutionAgent:
    def test_queued_returns_waiting_external(self) -> None:
        """审批通过且快照有效时，Agent 返回 waiting_external 等待 actions worker。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session)
            _seed_incident(session)
            snapshot = _build_test_snapshot()
            _seed_approval(session, action_snapshot=snapshot)

            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "执行 nginx_config_test",
                {
                    "approval_request_id": "apr_exec_1",
                    "action_run_id": "act_exec_1",
                },
                "execution:apr_exec_1",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            result = agent.run(task)
            assert result.state == "waiting_external"
            assert result.output_summary["status"] == "queued"
            assert result.output_summary["action_run_id"] == "act_exec_1"

    def test_wrong_agent_type_raises(self) -> None:
        """非 execution_verification 类型的任务被拒绝。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session)
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "错误类型的任务",
                {},
                "wrong:type",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            with pytest.raises(ValueError, match="another agent"):
                agent.run(task)

    def test_missing_session_raises(self) -> None:
        """不存在的 session 被拒绝。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                "ags_nonexistent",
                "execution_verification",
                "缺失 session",
                {},
                "exec:missing",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            with pytest.raises(ValueError, match="session does not exist"):
                agent.run(task)

    def test_off_mode_raises(self) -> None:
        """off 模式下执行 Agent 拒绝接管。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session, runtime_mode="off")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "off 模式",
                {},
                "exec:off",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            with pytest.raises(ValueError, match="disabled"):
                agent.run(task)

    def test_shadow_mode_raises(self) -> None:
        """shadow 模式下执行 Agent 拒绝接管。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session, runtime_mode="shadow")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "shadow 模式",
                {},
                "exec:shadow",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            with pytest.raises(ValueError, match="disabled"):
                agent.run(task)

    def test_approval_not_found_raises(self) -> None:
        """审批记录缺失时抛出异常。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session)
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "不存在的审批",
                {
                    "approval_request_id": "apr_nonexistent",
                    "action_run_id": "act_exec_1",
                },
                "exec:missing_apr",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            with pytest.raises(ToolExecutionError, match="tool handler failed"):
                agent.run(task)

    def test_not_approved_status_raises(self) -> None:
        """审批状态不是 approved 时被拒绝。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session)
            _seed_incident(session)
            _seed_approval(session, status="pending")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "未批准的审批",
                {
                    "approval_request_id": "apr_exec_1",
                    "action_run_id": "act_exec_1",
                },
                "exec:pending",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            with pytest.raises(ToolExecutionError, match="tool handler failed"):
                agent.run(task)

    def test_idempotent_reuses_existing_queued_action_run(self) -> None:
        """同 approval_request_id 已有 queued ActionRun 时复用，不重复创建。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session)
            _seed_incident(session)
            snapshot = _build_test_snapshot()
            _seed_approval(session, action_snapshot=snapshot)

            # 先创建一个 ActionRun
            action_run = ActionRun(
                action_run_id="act_exec_idem",
                approval_request_id="apr_exec_1",
                status="queued",
            )
            session.add(action_run)
            session.commit()

            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "幂等测试",
                {
                    "approval_request_id": "apr_exec_1",
                    "action_run_id": "act_exec_idem",
                },
                "execution:apr_exec_1",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            result = agent.run(task)
            assert result.state == "completed"
            assert result.output_summary["action_run_id"] == "act_exec_idem"
            assert result.output_summary["status"] == "queued"

    def test_guard_license_denied_raises(self) -> None:
        """Guard 检查许可证能力不足时抛出异常。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session)
            _seed_incident(session)
            snapshot = _build_test_snapshot()
            _seed_approval(session, action_snapshot=snapshot)

            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "Guard 拒绝",
                {
                    "approval_request_id": "apr_exec_1",
                    "action_run_id": "act_exec_1",
                },
                "exec:guard_deny",
            )
            task = repository.claim_task(task.task_id)
            # 创建一个拒绝 playbook_execution 的 GuardClient
            deny_guard = GuardClient()
            deny_guard.check_feature = MagicMock(return_value=False)
            agent = ExecutionAgent(session, guard_client=deny_guard)
            with pytest.raises(ToolExecutionError, match="tool handler failed"):
                agent.run(task)


# ---------------------------------------------------------------------------
# 快照重验
# ---------------------------------------------------------------------------


class TestSnapshotVerification:
    def test_valid_snapshot_passes(self) -> None:
        """正确的快照重验通过。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            _seed_incident(session)
            snapshot = _build_test_snapshot()
            approval = _seed_approval(session, action_snapshot=snapshot)
            # 不应抛出异常
            _verify_approval_snapshot(approval, session)

    def test_missing_snapshot_is_ok(self) -> None:
        """旧审批无快照时向后兼容，记录审计但不报错。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            _seed_incident(session)
            approval = _seed_approval(session, action_snapshot=None)
            _verify_approval_snapshot(approval, session)

    def test_empty_snapshot_is_ok(self) -> None:
        """空快照字典向后兼容。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            _seed_incident(session)
            approval = _seed_approval(session, action_snapshot={})
            _verify_approval_snapshot(approval, session)

    def test_params_changed_raises(self) -> None:
        """审批后参数被修改时重验失败。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            _seed_incident(session)
            # 快照中的 params 和 approval.params 不一致
            snapshot = _build_test_snapshot(
                validated_params={"asset_id": "asset_exec_1", "port": "80"},
            )
            approval = _seed_approval(
                session,
                action_snapshot=snapshot,
                params={"asset_id": "asset_exec_1", "port": "443"},  # 被篡改了
            )
            with pytest.raises(ValueError, match="params changed"):
                _verify_approval_snapshot(approval, session)

    def test_playbook_file_not_found_raises(self) -> None:
        """Playbook 文件在执行时被删除时抛出异常。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            _seed_incident(session)
            snapshot = _build_test_snapshot(
                playbook_id="nonexistent_playbook",
            )
            # 手动设置一个假的 playbook_sha256 使快照有值
            snapshot["playbook_sha256"] = "abc123"
            approval = _seed_approval(session, action_snapshot=snapshot)
            with pytest.raises(ValueError, match="playbook file missing"):
                _verify_approval_snapshot(approval, session)


# ---------------------------------------------------------------------------
# ActionRun 管理
# ---------------------------------------------------------------------------


class TestActionRunManagement:
    def test_create_action_run(self) -> None:
        """创建 ActionRun 记录并持久化。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            request = ExecutionRequest(
                approval_request_id="apr_1",
                action_run_id="act_create_1",
            )
            action_run = _create_action_run(session, request)
            assert action_run.status == "queued"
            assert action_run.action_run_id == "act_create_1"
            session.commit()
            loaded = session.get(ActionRun, "act_create_1")
            assert loaded is not None
            assert loaded.status == "queued"

    def test_find_existing_queued_returns_action_run(self) -> None:
        """已有 queued ActionRun 时返回它。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            action_run = ActionRun(
                action_run_id="act_find_1",
                approval_request_id="apr_1",
                status="queued",
            )
            session.add(action_run)
            session.commit()
            request = ExecutionRequest(
                approval_request_id="apr_1",
                action_run_id="act_find_1",
            )
            found = _find_existing_action_run(session, request)
            assert found is not None
            assert found.action_run_id == "act_find_1"

    def test_find_existing_terminal_returns_none(self) -> None:
        """已有终态 ActionRun 时返回 None 允许重建。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        for terminal_status in ("success", "failed", "uncertain", "cancelled"):
            with session_factory() as session:
                action_run = ActionRun(
                    action_run_id=f"act_term_{terminal_status}",
                    approval_request_id="apr_1",
                    status=terminal_status,
                )
                session.add(action_run)
                session.commit()
                request = ExecutionRequest(
                    approval_request_id="apr_1",
                    action_run_id=f"act_term_{terminal_status}",
                )
                found = _find_existing_action_run(session, request)
                assert found is None, f"expected None for status={terminal_status}"

    def test_find_nonexistent_returns_none(self) -> None:
        """不存在的 ActionRun 返回 None。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            request = ExecutionRequest(
                approval_request_id="apr_1",
                action_run_id="act_noexist",
            )
            found = _find_existing_action_run(session, request)
            assert found is None


# ---------------------------------------------------------------------------
# 资产写租约
# ---------------------------------------------------------------------------


class TestAssetLeases:
    def test_lease_acquire_sorted_by_asset_id(self) -> None:
        """多资产领取租约时按 asset_id 排序。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            from center.backend.app.worker.actions import _acquire_asset_leases

            acquired = _acquire_asset_leases(
                session,
                "act_lease_1",
                ["asset_z", "asset_a", "asset_m"],
                ttl_seconds=300,
            )
            leases = acquired.leases
            # 验证按 asset_id 排序
            assert leases[0].asset_id == "asset_a"
            assert leases[1].asset_id == "asset_m"
            assert leases[2].asset_id == "asset_z"
            # 验证租约字段
            for lease in leases:
                assert lease.action_run_id == "act_lease_1"
                assert lease.state == "active"
                assert lease.fence_token == 1

    def test_lease_fence_token_increments(self) -> None:
        """重复领取同一资产时 fence_token 递增。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            from center.backend.app.worker.actions import _acquire_asset_leases, _release_leases

            # 第一次领取
            acquired1 = _acquire_asset_leases(session, "act_1", ["asset_a"])
            leases1 = acquired1.leases
            assert leases1[0].fence_token == 1
            _release_leases(session, leases1, acquired1.lease_token)

            # 第二次领取 —— fence_token 应递增
            acquired2 = _acquire_asset_leases(session, "act_2", ["asset_a"])
            leases2 = acquired2.leases
            assert leases2[0].fence_token == 2
            _release_leases(session, leases2, acquired2.lease_token)

    def test_existing_active_lease_blocks_new(self) -> None:
        """已有有效租约时新任务被阻止。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            from center.backend.app.worker.actions import _acquire_asset_leases, _release_leases

            # 创建 ActionRun 并领取租约
            action_run = ActionRun(
                action_run_id="act_block_1",
                approval_request_id="apr_1",
                status="running",
            )
            session.add(action_run)
            session.commit()

            acquired = _acquire_asset_leases(session, "act_block_1", ["asset_a"])
            leases = acquired.leases
            assert len(leases) == 1

            # 另一个 ActionRun 尝试领取同一资产
            action_run2 = ActionRun(
                action_run_id="act_block_2",
                approval_request_id="apr_2",
                status="running",
            )
            session.add(action_run2)
            session.commit()

            with pytest.raises(ValueError, match="is locked"):
                _acquire_asset_leases(session, "act_block_2", ["asset_a"])

            _release_leases(session, leases, acquired.lease_token)


# ---------------------------------------------------------------------------
# Dispatcher 集成
# ---------------------------------------------------------------------------


class TestExecutionDispatcher:
    def test_dispatcher_registers_execution_agent(self) -> None:
        """验证执行 Agent 在 dispatcher 中正确注册。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            dispatcher = get_agent_dispatcher(session)
            agent = dispatcher._handlers.get("execution_verification")
            assert isinstance(agent, ExecutionAgent)

    def test_dispatcher_rejects_unknown_agent(self) -> None:
        """dispatcher 拒绝未注册的 agent type（如 interaction 尚未注册时抛出 LookupError）。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session)
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "interaction",  # 合法 agent_type 但未在测试 dispatcher 中注册
                "未注册类型",
                {},
                "unknown:interaction",
            )
            repository.claim_task(task.task_id)
            dispatcher = get_agent_dispatcher(session)
            with pytest.raises(LookupError, match="agent handler is not registered"):
                dispatcher.dispatch(task)

    def test_diagnosis_mode_rejects_execution_takeover(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session, runtime_mode="diagnosis")
            _seed_incident(session)
            _seed_approval(session, action_snapshot=_build_test_snapshot())
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "诊断模式禁止执行",
                {"approval_request_id": "apr_exec_1", "action_run_id": "act_diag"},
                "execution:diagnosis-mode",
            )
            task = repository.claim_task(task.task_id)

            with pytest.raises(ValueError, match="disabled"):
                ExecutionAgent(session).run(task)

    def test_execution_task_continues_approval_session(self, monkeypatch) -> None:
        from center.backend.app.main import _enqueue_execution_task
        import center.backend.app.agents.worker as agent_worker

        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        enqueued: list[str] = []
        monkeypatch.setattr(agent_worker, "enqueue_agent_task", enqueued.append)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session, runtime_mode="active")
            _seed_incident(session)
            repository = AgentRuntimeRepository(session)
            approval_task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "等待审批",
                {},
                "approval:execution-continuation",
            )
            approval = _seed_approval(session, agent_task_id=approval_task.task_id)

            result = _enqueue_execution_task(session, approval)

            execution_task = session.get(AgentTask, enqueued[0])
            assert result["status"] == "queued"
            assert execution_task is not None
            assert execution_task.session_id == runtime_session.session_id


# ---------------------------------------------------------------------------
# waiting_external 终结机制
# ---------------------------------------------------------------------------


class TestExecutionFinalization:
    def test_finalize_on_success(self) -> None:
        """actions worker 执行成功后终结 agent task。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session)
            _seed_incident(session)
            snapshot = _build_test_snapshot()
            approval = _seed_approval(session, action_snapshot=snapshot)

            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "执行测试",
                {"approval_request_id": "apr_exec_1", "action_run_id": "act_final_1"},
                "execution:apr_exec_1",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            result = agent.run(task)
            assert result.state == "waiting_external"

            # 模拟 worker 流程：defer_task → execute → finalize
            assert repository.defer_task(task.task_id, task.lease_token, result.output_summary)
            approval.agent_task_id = task.task_id
            # Agent 已创建 queued ActionRun，模拟 worker 更新为 running
            action_run = session.get(ActionRun, "act_final_1")
            assert action_run is not None
            action_run.status = "running"
            session.commit()

            # Worker 成功完成，调用 finalize
            success = finalize_execution_task(session, "act_final_1", "success")
            assert success
            finalized_task = session.get(AgentTask, task.task_id)
            assert finalized_task is not None
            assert finalized_task.status == "succeeded"

    def test_finalize_on_failed(self) -> None:
        """actions worker 执行失败后终结 agent task 为 failed。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session)
            _seed_incident(session)
            snapshot = _build_test_snapshot()
            approval = _seed_approval(session, action_snapshot=snapshot)

            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "执行测试",
                {"approval_request_id": "apr_exec_1", "action_run_id": "act_final_2"},
                "execution:apr_exec_1_fail",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            result = agent.run(task)
            assert result.state == "waiting_external"

            assert repository.defer_task(task.task_id, task.lease_token, result.output_summary)
            approval.agent_task_id = task.task_id
            action_run = session.get(ActionRun, "act_final_2")
            assert action_run is not None
            action_run.status = "running"
            session.commit()

            success = finalize_execution_task(session, "act_final_2", "failed")
            assert success
            finalized_task = session.get(AgentTask, task.task_id)
            assert finalized_task is not None
            assert finalized_task.status == "failed"

    def test_finalize_no_agent_task_is_noop(self) -> None:
        """ActionRun 无关联 agent_task_id 时 finalize 为 noop。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            action_run = ActionRun(
                action_run_id="act_no_agent",
                approval_request_id="apr_no_agent",
                status="running",
            )
            session.add(action_run)
            approval = ApprovalRequestModel(
                approval_request_id="apr_no_agent",
                incident_id="inc_exec_1",
                playbook_id="nginx_config_test",
                risk_level="R1",
                status="approved",
                channel_id="ch_1",
                approval_group="运维组",
                agent_task_id=None,
            )
            session.add(approval)
            session.commit()

            success = finalize_execution_task(session, "act_no_agent", "success")
            assert not success

    def test_finalize_uncertain_status(self) -> None:
        """uncertain 状态也能正常终结为 failed。"""
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_execution_user(session)
            runtime_session = _seed_execution_session(session)
            _seed_incident(session)
            snapshot = _build_test_snapshot()
            approval = _seed_approval(session, action_snapshot=snapshot)

            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "execution_verification",
                "uncertain 测试",
                {"approval_request_id": "apr_exec_1", "action_run_id": "act_uncertain"},
                "execution:apr_exec_1_uncertain",
            )
            task = repository.claim_task(task.task_id)
            agent = ExecutionAgent(session)
            result = agent.run(task)
            assert repository.defer_task(task.task_id, task.lease_token, result.output_summary)
            approval.agent_task_id = task.task_id
            action_run = session.get(ActionRun, "act_uncertain")
            assert action_run is not None
            action_run.status = "running"
            session.commit()

            # uncertain 被视为 failed 终结
            success_finalize = finalize_execution_task(session, "act_uncertain", "uncertain")
            assert success_finalize
            finalized_task = session.get(AgentTask, task.task_id)
            assert finalized_task is not None
            assert finalized_task.status == "failed"


# ---------------------------------------------------------------------------
# ApprovalSnapshot 模型
# ---------------------------------------------------------------------------


class TestApprovalSnapshot:
    def test_valid_snapshot(self) -> None:
        snapshot = ApprovalSnapshot(
            incident_id="inc_1",
            evidence_revision=1,
            playbook_id="nginx_config_test",
            playbook_sha256="abc123",
            validated_params={"asset_id": "host_1"},
            params_sha256="def456",
            asset_ids=["host_1"],
            risk_level="R1",
        )
        assert snapshot.playbook_id == "nginx_config_test"
        assert snapshot.risk_level == "R1"

    def test_snapshot_rejects_invalid_risk_level(self) -> None:
        with pytest.raises(ValidationError):
            ApprovalSnapshot(
                incident_id="inc_1",
                evidence_revision=1,
                playbook_id="nginx_config_test",
                playbook_sha256="abc",
                validated_params={},
                params_sha256="def",
                asset_ids=[],
                risk_level="R0",  # type: ignore[arg-type]
            )
