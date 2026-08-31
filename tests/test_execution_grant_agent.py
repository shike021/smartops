from __future__ import annotations

from datetime import datetime, timedelta, timezone
import urllib.error

import pytest
from sqlalchemy import select

from center.backend.app.agents.approval import ApprovalAgentRequest, build_approval_snapshot
from center.backend.app.action.execution_capabilities import (
    build_codex_agent_snapshot,
    build_execution_tool_snapshot,
    codex_agent_baseline,
)
from center.backend.app.agents.execution import ExecutionAgent, finalize_execution_task
from center.backend.app.agents.codex_execution import CodexExecutionClient, CodexExecutionError
from center.backend.app.agents.mcp_adapter import MCPBoundContext, SmartOpsMCPGateway
from center.backend.app.agents.mcp_adapter import validate_codex_shell_command
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import (
    ActionRun,
    AgentEvent,
    AgentTask,
    ApprovalRequest,
    ExecutionGrant,
    ExecutionPlanSnapshot,
    ExecutionTask,
    RiskAssessment,
    AssetMemory,
    Asset,
)
from center.backend.app.collector.runner import CommandOutput
from aiops_common.license import LicenseClaims
from center.backend.app.services.licenses import LicenseStatusRepository


class _AllowGuard:
    def check_feature(self, _mode: str, _feature: str) -> bool:
        return True


def test_operator_execution_consumes_grant_and_queues_linked_action_once() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    action_messages: list[str] = []
    with factory() as session:
        task, grant, agent_task = _seed_granted_execution(session)
        claimed = AgentRuntimeRepository(session).claim_task(agent_task.task_id)
        assert claimed is not None

        result = ExecutionAgent(
            session,
            guard_client=_AllowGuard(),
            action_enqueuer=action_messages.append,
        ).run(claimed)

        assert result.state == "waiting_external"
        action = session.scalar(select(ActionRun))
        assert action is not None
        assert action.session_id == task.agent_session_id
        assert action.plan_id == task.active_plan_id
        assert action.grant_id == grant.grant_id
        assert action.agent_task_id == agent_task.task_id
        assert action.output_redacted is True
        session.refresh(grant)
        assert grant.status == "consumed"
        assert action_messages == []
        assert AgentRuntimeRepository(session).defer_task(
            claimed.task_id,
            claimed.lease_token,
            result.output_summary,
        )
        assert result.after_state_commit is not None
        result.after_state_commit()
        assert action_messages == [action.action_run_id]

        action.status = "success"
        action.verification_result = {
            "status": "success",
            "summary": "2 项检查通过",
            "checks": [
                {"name": "命令可用性", "status": "success", "message": "检查通过"},
                {"name": "命令执行", "status": "success", "message": "检查通过"},
            ],
        }
        action.result_summary = {
            "status": "success",
            "check_count": 2,
            "filesystems": [
                {
                    "filesystem": "/dev/sda1",
                    "size": "100G",
                    "used": "40G",
                    "available": "60G",
                    "use_percent": "40%",
                    "mountpoint": "/",
                }
            ],
            "directory_entries": [],
        }
        session.commit()
        assert finalize_execution_task(session, action.action_run_id, "success") is True
        session.expire_all()
        assert session.get(ExecutionTask, task.execution_task_id).status == "completed"
        persisted_action = session.get(ActionRun, action.action_run_id)
        assert persisted_action is not None
        assert persisted_action.result_summary["filesystems"] == [
            {
                "filesystem": "/dev/sda1",
                "size": "100G",
                "used": "40G",
                "available": "60G",
                "use_percent": "40%",
                "mountpoint": "/",
            }
        ]
        assert persisted_action.result_summary["verification_status"] == "success"
        assert persisted_action.result_summary["checks"] == [
            {"name": "命令可用性", "status": "success"},
            {"name": "命令执行", "status": "success"},
        ]
        memory = session.scalar(select(AssetMemory))
        assert memory is not None
        assert memory.category == "verified_action"
        assert memory.verified is True
        assert memory.source_object_id == action.action_run_id


def test_expired_or_plan_mismatched_grant_is_blocked_before_action_creation() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with factory() as session:
        _task, grant, agent_task = _seed_granted_execution(session)
        grant.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()
        claimed = AgentRuntimeRepository(session).claim_task(agent_task.task_id)
        assert claimed is not None

        with pytest.raises(ValueError, match="expired"):
            ExecutionAgent(session, guard_client=_AllowGuard()).run(claimed)

        assert session.scalar(select(ActionRun)) is None


def test_mcp_gateway_enforces_persisted_grant_tool_call_budget() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with factory() as session:
        task, grant, agent_task = _seed_granted_execution(session)
        grant.max_tool_calls = 1
        session.commit()
        gateway = SmartOpsMCPGateway(
            session,
            MCPBoundContext(
                session_id=task.agent_session_id,
                task_id=agent_task.task_id,
                execution_task_id=task.execution_task_id,
                plan_id=task.active_plan_id,
                grant_id=grant.grant_id,
            ),
        )

        assert gateway.call_tool("execution_verify_v1", {})["isError"] is False
        session.refresh(grant)
        assert grant.tool_call_count == 1
        event_types = list(
            session.scalars(
                select(AgentEvent.event_type)
                .where(AgentEvent.session_id == task.agent_session_id)
                .order_by(AgentEvent.sequence)
            )
        )
        assert event_types == ["tool.started", "tool.completed"]
        with pytest.raises(ValueError, match="tool call limit"):
            gateway.call_tool("execution_verify_v1", {})


def test_r0_codex_shell_policy_allows_observation_and_rejects_mutation() -> None:
    assert codex_agent_baseline("查看下 sdwnet 运行状态") == ("R0", "read")
    assert codex_agent_baseline("执行维护任务") == ("R1", "controlled_write")
    assert validate_codex_shell_command("systemctl is-active sdwnet", max_privilege="read") == (
        "systemctl is-active sdwnet"
    )
    assert validate_codex_shell_command("ps aux | grep sdwnet", max_privilege="read") == (
        "ps aux | grep sdwnet"
    )
    assert validate_codex_shell_command(
        "lsblk -o NAME,SIZE,TYPE,MOUNTPOINTS", max_privilege="read"
    ) == "lsblk -o NAME,SIZE,TYPE,MOUNTPOINTS"
    assert validate_codex_shell_command(
        "/container print detail",
        max_privilege="read",
        asset_os_type="RouteOS",
    ) == "/container print detail"
    assert validate_codex_shell_command(
        '/log print where message~"mosdns"',
        max_privilege="read",
        asset_os_type="routeros",
    ) == '/log print where message~"mosdns"'
    with pytest.raises(ValueError, match="read-only"):
        validate_codex_shell_command("systemctl restart sdwnet", max_privilege="read")
    with pytest.raises(ValueError, match="read-only"):
        validate_codex_shell_command("rm -rf /tmp/sdwnet", max_privilege="read")
    with pytest.raises(ValueError, match="read-only"):
        validate_codex_shell_command(
            "/container start 0",
            max_privilege="read",
            asset_os_type="routeros",
        )
    with pytest.raises(ValueError, match="read-only"):
        validate_codex_shell_command(
            "/log print file=exported-log",
            max_privilege="read",
            asset_os_type="routeros",
        )


def test_codex_agent_mcp_exposes_and_executes_shell_after_risk_authorization(monkeypatch) -> None:
    monkeypatch.setenv(
        "SMARTOPS_CENTER_ENCRYPTION_KEY",
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    )
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with factory() as session:
        runtime = AgentRuntimeRepository(session).create_session(
            kind="operator_execution",
            goal="查看 sdwnet 状态",
            trigger_source="console",
            asset_ids=["asset_000001"],
            runtime_mode="active",
        )
        asset = Asset(
            asset_id="asset_000001",
            hostname="Ros路由器",
            ip="192.168.88.97",
            asset_type="firewall",
            os_type="RouteOS",
            tags=[],
        )
        task = ExecutionTask(
            execution_task_id="optask_codex_shell",
            idempotency_key="codex-shell-test",
            description="查看 sdwnet 运行状态",
            asset_id=asset.asset_id,
            capability_id="codex.agent.v1",
            risk_level="R0",
            status="execution_queued",
            current_phase="execution",
            version=4,
            agent_session_id=runtime.session_id,
            active_plan_id="plan_codex_shell",
        )
        plan = ExecutionPlanSnapshot(
            plan_id="plan_codex_shell",
            execution_task_id=task.execution_task_id,
            plan_version=1,
            plan_hash="6" * 64,
            objective="查看 sdwnet 运行状态",
            asset_ids=[asset.asset_id],
            steps=[{"sequence": 1, "summary": "读取运行状态"}],
            tool_intents=[{"tool_name": "codex.agent.v1"}],
            command_scope={"execution_mode": "codex_agent", "validated_params": {}},
            required_privilege="read",
            expected_results=["获得运行状态"],
            verification_rules=[{"kind": "codex_result"}],
            stop_conditions=["tool_failed"],
            context_hash="7" * 64,
        )
        assessment = RiskAssessment(
            risk_assessment_id="risk_codex_shell",
            execution_task_id=task.execution_task_id,
            plan_id=plan.plan_id,
            plan_hash=plan.plan_hash,
            suggested_risk="R0",
            effective_risk="R0",
            proposal={"risk_reasons": ["只读"]},
            factors={"capability_risk": "R0"},
            policy_version="execution-risk-v1",
            policy_hash="8" * 64,
            context_hash="9" * 64,
        )
        snapshot = build_codex_agent_snapshot(
            execution_task_id=task.execution_task_id,
            plan_id=plan.plan_id,
            plan_hash=plan.plan_hash,
            asset_ids=[asset.asset_id],
            risk_level="R0",
            max_privilege="read",
        )
        approval = ApprovalRequest(
            approval_request_id="apr_codex_shell",
            incident_id=task.execution_task_id,
            capability_id="codex.agent.v1",
            risk_level="R0",
            status="approved",
            channel_id="policy",
            approval_group="自动授权策略",
            plan_id=plan.plan_id,
            plan_hash=plan.plan_hash,
            policy_version=assessment.policy_version,
            policy_hash=assessment.policy_hash,
            params={"asset_id": asset.asset_id},
            action_snapshot=snapshot.model_dump(mode="json"),
        )
        grant = ExecutionGrant(
            grant_id="grant_codex_shell",
            execution_task_id=task.execution_task_id,
            plan_id=plan.plan_id,
            plan_hash=plan.plan_hash,
            risk_assessment_id=assessment.risk_assessment_id,
            asset_ids=[asset.asset_id],
            allowed_tools=["host.shell.v1", "execution.verify.v1"],
            allowed_commands=[],
            allowed_paths=[],
            allowed_network_targets=[],
            max_privilege="read",
            max_tool_calls=16,
            timeout_seconds=300,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            issued_by="risk_policy:auto",
            approval_request_id=approval.approval_request_id,
            grant_hash="0" * 64,
            status="active",
        )
        session.add_all([asset, task, plan, assessment, approval, grant])
        session.commit()
        agent_task = AgentRuntimeRepository(session).enqueue_task(
            runtime.session_id,
            "execution_verification",
            "通过 Codex Agent 查看运行状态",
            {
                "workflow_kind": "operator_execution",
                "execution_task_id": task.execution_task_id,
                "plan_id": plan.plan_id,
                "grant_id": grant.grant_id,
            },
            "execution-codex-shell-test",
            max_attempts=1,
        )
        claimed = AgentRuntimeRepository(session).claim_task(agent_task.task_id)
        assert claimed is not None
        gateway = SmartOpsMCPGateway(
            session,
            MCPBoundContext(
                session_id=runtime.session_id,
                task_id=agent_task.task_id,
                execution_task_id=task.execution_task_id,
                plan_id=plan.plan_id,
                grant_id=grant.grant_id,
            ),
            execution_agent=ExecutionAgent(session, guard_client=_AllowGuard()),
            shell_executor=lambda _asset_id, _command, _timeout: CommandOutput(
                stdout="active\n",
                stderr="",
                exit_code=0,
            ),
        )

        listed_tools = gateway.list_tools()
        assert [item["name"] for item in listed_tools] == [
            "host_shell_v1",
            "execution_verify_v1",
        ]
        assert "RouterOS" in listed_tools[0]["description"]
        response = gateway.call_tool(
            "host_shell_v1",
            {"command": "/container print detail", "timeout_seconds": 15},
        )

        assert response["structuredContent"]["stdout"] == "active\n"
        action = session.get(ActionRun, "act_codex_shell")
        assert action is not None
        assert action.result_summary["command_results"][0]["stdout"] == "active\n"
        assert action.output_redacted is True
        _seed_execution_license(session)

        result = CodexExecutionClient(
            session,
            transport=lambda _url, _headers, payload, _timeout: {
                "request_id": payload["request_id"],
                "result": {"summary": "sdwnet 当前处于运行状态", "tool_call_count": 1},
                "usage": {"total_tokens": 12},
                "thread_id": "thread_codex_shell",
                "turn_id": "turn_codex_shell",
            },
        ).run(claimed, task, plan, grant)

        assert result["status"] == "success"
        session.expire_all()
        assert session.get(ExecutionTask, task.execution_task_id).status == "completed"
        assert session.get(ExecutionGrant, grant.grant_id).status == "consumed"
        assert session.get(ActionRun, action.action_run_id).status == "success"


def test_codex_mcp_invokes_registered_capability_after_approval() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    action_messages: list[str] = []
    with factory() as session:
        task, grant, agent_task = _seed_capability_granted_execution(session)
        claimed = AgentRuntimeRepository(session).claim_task(agent_task.task_id)
        assert claimed is not None
        gateway = SmartOpsMCPGateway(
            session,
            MCPBoundContext(
                session_id=task.agent_session_id,
                task_id=agent_task.task_id,
                execution_task_id=task.execution_task_id,
                plan_id=task.active_plan_id,
                grant_id=grant.grant_id,
            ),
            execution_agent=ExecutionAgent(
                session,
                guard_client=_AllowGuard(),
                action_enqueuer=action_messages.append,
            ),
        )

        tools = {item["name"] for item in gateway.list_tools()}
        assert "host_filesystem_list_v1" in tools
        response = gateway.call_tool("host_filesystem_list_v1", {})

        assert response["isError"] is False
        action = session.scalar(select(ActionRun))
        assert action is not None
        assert action.plan_id == task.active_plan_id
        assert action.grant_id == grant.grant_id
        assert action_messages == [action.action_run_id]
        session.refresh(grant)
        assert grant.status == "consumed"


def test_mcp_scope_violation_revokes_grant_and_queues_fresh_plan() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with factory() as session:
        task, grant, agent_task = _seed_granted_execution(session)
        gateway = SmartOpsMCPGateway(
            session,
            MCPBoundContext(
                session_id=task.agent_session_id,
                task_id=agent_task.task_id,
                execution_task_id=task.execution_task_id,
                plan_id=task.active_plan_id,
                grant_id=grant.grant_id,
            ),
        )

        with pytest.raises(ValueError, match="not registered"):
            gateway.call_tool("unregistered_shell", {})

        session.expire_all()
        persisted = session.get(ExecutionTask, task.execution_task_id)
        assert persisted is not None
        assert persisted.status == "planning_queued"
        assert persisted.current_phase == "planning"
        assert persisted.failure_category == "approval_scope_exceeded"
        assert persisted.version == 5
        assert session.get(ExecutionGrant, grant.grant_id).status == "revoked"
        assert session.scalar(select(ActionRun).where(ActionRun.grant_id == grant.grant_id)) is None
        replanning = session.scalar(
            select(AgentTask).where(
                AgentTask.session_id == task.agent_session_id,
                AgentTask.agent_type == "supervisor",
            )
        )
        assert replanning is not None
        assert replanning.status == "queued"
        assert replanning.input_refs == {
            "workflow_kind": "operator_execution",
            "execution_task_id": task.execution_task_id,
        }
        event = session.scalar(
            select(AgentEvent).where(AgentEvent.event_type == "approval.scope_exceeded")
        )
        assert event is not None
        assert event.payload == {
            "grant_id": grant.grant_id,
            "plan_id": task.active_plan_id,
            "reason": "tool_not_registered",
        }


def test_codex_scope_replan_is_not_overwritten_as_uncertain(monkeypatch) -> None:
    monkeypatch.setenv(
        "SMARTOPS_CENTER_ENCRYPTION_KEY",
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    )
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with factory() as session:
        task, grant, agent_task = _seed_granted_execution(session)
        _seed_execution_license(session)
        claimed = AgentRuntimeRepository(session).claim_task(agent_task.task_id)
        assert claimed is not None
        plan = session.get(ExecutionPlanSnapshot, task.active_plan_id)
        assert plan is not None

        def scope_violation(_url, _headers, _payload, _timeout):
            gateway = SmartOpsMCPGateway(
                session,
                MCPBoundContext(
                    session_id=task.agent_session_id,
                    task_id=agent_task.task_id,
                    execution_task_id=task.execution_task_id,
                    plan_id=task.active_plan_id,
                    grant_id=grant.grant_id,
                ),
            )
            with pytest.raises(ValueError, match="outside"):
                gateway.call_tool("execution_execute_v1", {})
            raise urllib.error.HTTPError("http://runtime", 500, "rejected", {}, None)

        with pytest.raises(CodexExecutionError) as raised:
            CodexExecutionClient(session, transport=scope_violation).run(
                claimed,
                task,
                plan,
                grant,
            )

        assert raised.value.category == "approval_scope_exceeded"
        session.expire_all()
        persisted = session.get(ExecutionTask, task.execution_task_id)
        assert persisted is not None and persisted.status == "planning_queued"
        assert persisted.failure_category == "approval_scope_exceeded"
        assert session.scalar(select(ActionRun).where(ActionRun.grant_id == grant.grant_id)) is None


def test_codex_execution_transport_failure_is_uncertain_and_never_retryable(monkeypatch) -> None:
    monkeypatch.setenv(
        "SMARTOPS_CENTER_ENCRYPTION_KEY",
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    )
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with factory() as session:
        task, grant, agent_task = _seed_granted_execution(session)
        _seed_execution_license(session)
        claimed = AgentRuntimeRepository(session).claim_task(agent_task.task_id)
        assert claimed is not None
        plan = session.get(ExecutionPlanSnapshot, task.active_plan_id)
        assert plan is not None

        def unavailable(_url, _headers, _payload, _timeout):
            raise urllib.error.HTTPError("http://runtime", 503, "down", {}, None)

        with pytest.raises(CodexExecutionError) as raised:
            CodexExecutionClient(session, transport=unavailable).run(claimed, task, plan, grant)

        assert raised.value.retryable is False
        session.expire_all()
        assert session.get(ExecutionTask, task.execution_task_id).status == "uncertain"
        action = session.scalar(select(ActionRun).where(ActionRun.grant_id == grant.grant_id))
        assert action is not None and action.status == "uncertain"
        assert action.verification_result == {
            "status": "not_executed",
            "summary": "Codex 执行运行时请求失败，未获得可确认的工具输出",
            "checks": [],
        }
        assert action.result_summary == {
            "status": "uncertain",
            "error_category": "codex_runtime_rejected",
            "tool_invoked": False,
        }
        assert session.get(ExecutionGrant, grant.grant_id).status == "consumed"


def _seed_execution_license(session) -> None:
    now = datetime.now(timezone.utc)
    LicenseStatusRepository(session).upsert(
        LicenseClaims(
            license_id="lic_execution_test",
            customer_id="customer_test",
            partner_id="partner_test",
            installation_id="installation_execution_test",
            max_assets=10,
            enabled_features=["ai_analysis", "playbook_execution"],
            allowed_modes=["active"],
            issued_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(days=1),
            grace_period_days=1,
        ),
        "active",
        now,
        signed_license_token="signed-installation-token",
    )


def _seed_granted_execution(session):
    runtime = AgentRuntimeRepository(session).create_session(
        kind="operator_execution",
        goal="查看硬盘使用量",
        trigger_source="console",
        asset_ids=["asset_000001"],
        runtime_mode="active",
    )
    task = ExecutionTask(
        execution_task_id="optask_grant",
        idempotency_key="grant-agent-test",
        description="查看硬盘使用量",
        asset_id="asset_000001",
        asset_resolution="input_match",
        objective="查看硬盘使用量",
        details=["读取文件系统使用率"],
        playbook_id="host_disk_usage",
        risk_level="R0",
        status="execution_queued",
        current_phase="execution",
        version=4,
        last_event_sequence=0,
        agent_session_id=runtime.session_id,
        active_plan_id="plan_grant",
    )
    plan = ExecutionPlanSnapshot(
        plan_id="plan_grant",
        execution_task_id=task.execution_task_id,
        plan_version=1,
        plan_hash="a" * 64,
        objective=task.objective,
        asset_ids=[task.asset_id],
        steps=[{"sequence": 1, "summary": "读取文件系统使用率"}],
        tool_intents=[{"tool_name": "execution.observe.v1", "playbook_id": "host_disk_usage"}],
        command_scope={"playbook_id": "host_disk_usage", "validated_params": {}},
        required_privilege="read",
        expected_results=["获得磁盘使用率"],
        verification_rules=[{"kind": "playbook_postcheck", "playbook_id": "host_disk_usage"}],
        stop_conditions=["tool_failed"],
        context_hash="b" * 64,
    )
    assessment = RiskAssessment(
        risk_assessment_id="risk_grant",
        execution_task_id=task.execution_task_id,
        plan_id=plan.plan_id,
        plan_hash=plan.plan_hash,
        suggested_risk="R0",
        effective_risk="R0",
        proposal={"risk_reasons": ["只读"]},
        factors={"playbook_risk": "R0"},
        policy_version="execution-risk-v1",
        policy_hash="c" * 64,
        context_hash="d" * 64,
    )
    snapshot_request = ApprovalAgentRequest(
        incident_id=task.execution_task_id,
        playbook_id="host_disk_usage",
        risk_level="R1",
        params={"asset_id": task.asset_id},
        channel_id="policy",
        approval_group="自动授权策略",
        evidence_revision=1,
    )
    approval = ApprovalRequest(
        approval_request_id="apr_grant",
        incident_id=task.execution_task_id,
        playbook_id="host_disk_usage",
        risk_level="R0",
        status="approved",
        channel_id="policy",
        approval_group="自动授权策略",
        plan_id=plan.plan_id,
        plan_hash=plan.plan_hash,
        policy_version=assessment.policy_version,
        policy_hash=assessment.policy_hash,
        params={"asset_id": task.asset_id},
        action_snapshot=build_approval_snapshot(snapshot_request).model_dump(mode="json"),
    )
    task.approval_request_id = approval.approval_request_id
    grant = ExecutionGrant(
        grant_id="grant_test",
        execution_task_id=task.execution_task_id,
        plan_id=plan.plan_id,
        plan_hash=plan.plan_hash,
        risk_assessment_id=assessment.risk_assessment_id,
        asset_ids=[task.asset_id],
        allowed_tools=["execution.observe.v1", "execution.verify.v1"],
        allowed_commands=[],
        allowed_paths=[],
        allowed_network_targets=[],
        max_privilege="read",
        max_tool_calls=4,
        timeout_seconds=300,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        issued_by="risk_policy:auto",
        approval_request_id=approval.approval_request_id,
        grant_hash="e" * 64,
        status="active",
    )
    session.add_all([task, plan, assessment, approval, grant])
    session.commit()
    agent_task = AgentRuntimeRepository(session).enqueue_task(
        runtime.session_id,
        "execution_verification",
        "执行并验证",
        {
            "workflow_kind": "operator_execution",
            "execution_task_id": task.execution_task_id,
            "plan_id": plan.plan_id,
            "grant_id": grant.grant_id,
        },
        "execution-grant-agent-test",
        max_attempts=1,
    )
    return task, grant, agent_task


def _seed_capability_granted_execution(session):
    runtime = AgentRuntimeRepository(session).create_session(
        kind="operator_execution",
        goal="查看 root 目录",
        trigger_source="console",
        asset_ids=["asset_000001"],
        runtime_mode="active",
    )
    task = ExecutionTask(
        execution_task_id="optask_capability_grant",
        idempotency_key="capability-grant-agent-test",
        description="查看 /root 目录有什么文件",
        asset_id="asset_000001",
        asset_resolution="input_match",
        objective="查看 root 目录",
        details=["列出目录内容"],
        playbook_id=None,
        capability_id="host.filesystem_list.v1",
        risk_level="R0",
        status="execution_queued",
        current_phase="execution",
        version=4,
        last_event_sequence=0,
        agent_session_id=runtime.session_id,
        active_plan_id="plan_capability_grant",
    )
    plan = ExecutionPlanSnapshot(
        plan_id="plan_capability_grant",
        execution_task_id=task.execution_task_id,
        plan_version=1,
        plan_hash="1" * 64,
        objective=task.objective,
        asset_ids=[task.asset_id],
        steps=[{"sequence": 1, "summary": "列出目录内容"}],
        tool_intents=[{"tool_name": "host.filesystem_list.v1"}],
        command_scope={
            "capability_id": "host.filesystem_list.v1",
            "validated_params": {"path": "/root"},
        },
        required_privilege="read",
        expected_results=["获得目录条目"],
        verification_rules=[{"kind": "tool_result", "tool_name": "host.filesystem_list.v1"}],
        stop_conditions=["tool_failed"],
        context_hash="2" * 64,
    )
    assessment = RiskAssessment(
        risk_assessment_id="risk_capability_grant",
        execution_task_id=task.execution_task_id,
        plan_id=plan.plan_id,
        plan_hash=plan.plan_hash,
        suggested_risk="R0",
        effective_risk="R0",
        proposal={"risk_reasons": ["只读"]},
        factors={"capability_risk": "R0"},
        policy_version="execution-risk-v1",
        policy_hash="3" * 64,
        context_hash="4" * 64,
    )
    snapshot = build_execution_tool_snapshot(
        execution_task_id=task.execution_task_id,
        plan_id=plan.plan_id,
        plan_hash=plan.plan_hash,
        tool_name=task.capability_id,
        params={"path": "/root"},
        asset_ids=[task.asset_id],
        risk_level="R0",
    )
    approval = ApprovalRequest(
        approval_request_id="apr_capability_grant",
        incident_id=task.execution_task_id,
        playbook_id=None,
        capability_id=task.capability_id,
        risk_level="R0",
        status="approved",
        channel_id="policy",
        approval_group="自动授权策略",
        plan_id=plan.plan_id,
        plan_hash=plan.plan_hash,
        policy_version=assessment.policy_version,
        policy_hash=assessment.policy_hash,
        params={"asset_id": task.asset_id, "path": "/root"},
        action_snapshot=snapshot.model_dump(mode="json"),
    )
    task.approval_request_id = approval.approval_request_id
    grant = ExecutionGrant(
        grant_id="grant_capability_test",
        execution_task_id=task.execution_task_id,
        plan_id=plan.plan_id,
        plan_hash=plan.plan_hash,
        risk_assessment_id=assessment.risk_assessment_id,
        asset_ids=[task.asset_id],
        allowed_tools=["host.filesystem_list.v1"],
        allowed_commands=["find /root -mindepth 1 -maxdepth 1 -printf '%f\\n'"],
        allowed_paths=["/root"],
        allowed_network_targets=[],
        max_privilege="read",
        max_tool_calls=1,
        timeout_seconds=300,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        issued_by="risk_policy:auto",
        approval_request_id=approval.approval_request_id,
        grant_hash="5" * 64,
        status="active",
    )
    session.add_all([task, plan, assessment, approval, grant])
    session.commit()
    agent_task = AgentRuntimeRepository(session).enqueue_task(
        runtime.session_id,
        "execution_verification",
        "通过 Codex MCP 执行目录查看",
        {
            "workflow_kind": "operator_execution",
            "execution_task_id": task.execution_task_id,
            "plan_id": plan.plan_id,
            "grant_id": grant.grant_id,
        },
        "execution-capability-grant-test",
        max_attempts=1,
    )
    return task, grant, agent_task
