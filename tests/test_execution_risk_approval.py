from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from aiops_common.agent_contracts import RiskProposal
from aiops_common.crypto import canonical_json, sha256_hex
from center.backend.app.agents.execution_risk import (
    ExecutionRiskApprovalAgent,
    RiskPolicyEngine,
)
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import (
    AgentEvent,
    ApprovalRequest,
    ExecutionGrant,
    ExecutionPlanSnapshot,
    ExecutionTask,
    RiskAssessment,
)


class _RiskModel:
    def __init__(self, proposal: RiskProposal) -> None:
        self.proposal = proposal
        self.calls: list[dict] = []

    def call(self, **kwargs):
        self.calls.append(kwargs)
        return self.proposal


def test_policy_engine_never_allows_model_to_lower_deterministic_risk() -> None:
    result = RiskPolicyEngine().assess(
        suggested_risk="R0",
        tool_risk="R1",
        playbook_risk="R2",
        command_policy_risk="R1",
        asset_criticality_risk="R0",
        actor_permission_risk="R0",
    )

    assert result.effective_risk == "R2"
    assert result.factors["suggested_risk"] == "R0"
    assert result.policy_version == "execution-risk-v1"
    assert len(result.policy_hash) == 64


def test_active_r0_assessment_issues_scoped_one_time_grant_and_queues_execution() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    model = _RiskModel(
        RiskProposal(
            suggested_risk="R0",
            risk_reasons=["仅查询文件系统使用率"],
            affected_assets=["asset_000001"],
            change_scope="只读查询",
            possible_failures=["目标主机暂时不可达"],
            required_approval_role=None,
        )
    )
    with factory() as session:
        execution_task, risk_task = _seed_planned_workflow(
            session,
            risk_level="R0",
            tool_name="execution.observe.v1",
        )
        claimed = AgentRuntimeRepository(session).claim_task(risk_task.task_id)
        assert claimed is not None

        result = ExecutionRiskApprovalAgent(
            session,
            model_client=model,
            task_enqueuer=enqueued.append,
        ).run(claimed)

        assert result.state == "completed"
        assert result.output_summary["outcome"] == "auto_authorized"
        assert model.calls[0]["context"]["output_contract"] == {
            "affected_assets": {
                "allowed_exact_values": ["asset_000001"],
                "copy_ids_verbatim": True,
                "forbid_labels_or_hostnames": True,
            }
        }
        grant = session.scalar(select(ExecutionGrant))
        assert grant is not None
        assert grant.status == "active"
        assert grant.plan_id == execution_task.active_plan_id
        assert grant.allowed_tools == ["execution.observe.v1", "execution.verify.v1"]
        assert grant.max_tool_calls == 4
        expires_at = grant.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        assert expires_at > datetime.now(timezone.utc)
        session.expire_all()
        persisted = session.get(ExecutionTask, execution_task.execution_task_id)
        assert persisted is not None
        assert persisted.status == "execution_queued"
        assert len(enqueued) == 1
        event_types = list(
            session.scalars(
                select(AgentEvent.event_type)
                .where(AgentEvent.session_id == execution_task.agent_session_id)
                .order_by(AgentEvent.sequence)
            )
        )
        assert event_types == ["risk.started", "risk.completed", "execution.authorized"]


def test_active_r1_assessment_creates_plan_bound_approval_without_grant() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    model = _RiskModel(
        RiskProposal(
            suggested_risk="R0",
            risk_reasons=["模型认为风险较低"],
            affected_assets=["asset_000001"],
            change_scope="服务配置检测",
            possible_failures=["检测失败"],
            required_approval_role="operations_user",
        )
    )
    with factory() as session:
        execution_task, risk_task = _seed_planned_workflow(
            session,
            risk_level="R1",
            tool_name="execution.execute.v1",
        )
        claimed = AgentRuntimeRepository(session).claim_task(risk_task.task_id)
        assert claimed is not None

        result = ExecutionRiskApprovalAgent(session, model_client=model).run(claimed)

        assert result.state == "waiting_external"
        assert result.output_summary["outcome"] == "pending_approval"
        assessment = session.scalar(select(RiskAssessment))
        approval = session.scalar(select(ApprovalRequest))
        assert assessment is not None
        assert assessment.suggested_risk == "R0"
        assert assessment.effective_risk == "R1"
        assert approval is not None
        assert approval.plan_id == execution_task.active_plan_id
        assert approval.plan_hash == session.get(
            ExecutionPlanSnapshot,
            execution_task.active_plan_id,
        ).plan_hash
        assert approval.policy_hash == assessment.policy_hash
        assert approval.agent_task_id == risk_task.task_id
        assert session.scalar(select(ExecutionGrant)) is None
        session.expire_all()
        assert session.get(ExecutionTask, execution_task.execution_task_id).status == "pending_approval"


def test_r0_registered_tool_auto_approval_freezes_tool_and_command_scope() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    model = _RiskModel(
        RiskProposal(
            suggested_risk="R0",
            risk_reasons=["仅查看指定目录"],
            affected_assets=["asset_000001"],
            change_scope="只读目录查询",
            possible_failures=["目录不存在或权限不足"],
            required_approval_role=None,
        )
    )
    with factory() as session:
        execution_task, risk_task = _seed_capability_workflow(session)
        claimed = AgentRuntimeRepository(session).claim_task(risk_task.task_id)
        assert claimed is not None

        result = ExecutionRiskApprovalAgent(session, model_client=model).run(claimed)

        assert result.output_summary["outcome"] == "auto_authorized"
        approval = session.scalar(select(ApprovalRequest))
        grant = session.scalar(select(ExecutionGrant))
        assert approval is not None
        assert approval.playbook_id is None
        assert approval.capability_id == "host.filesystem_list.v1"
        assert approval.action_snapshot["schema_version"] == "execution_tool_v1"
        assert approval.action_snapshot["validated_params"] == {"path": "/root"}
        assert grant is not None
        assert grant.allowed_tools == ["host.filesystem_list.v1"]
        assert grant.max_tool_calls == 1
        assert grant.allowed_commands == [
            "find /root -mindepth 1 -maxdepth 1 -printf '%f\\n'"
        ]
        assert grant.allowed_paths == ["/root"]
        assert execution_task.playbook_id is None


def test_codex_agent_r0_grant_opens_runtime_tools_after_risk_assessment() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    model = _RiskModel(
        RiskProposal(
            suggested_risk="R0",
            risk_reasons=["仅查看服务、进程和状态信息"],
            affected_assets=["asset_000001"],
            change_scope="只读状态查询",
            possible_failures=["服务名称或运行方式未知"],
            required_approval_role=None,
        )
    )
    with factory() as session:
        execution_task, risk_task = _seed_codex_agent_workflow(session)
        claimed = AgentRuntimeRepository(session).claim_task(risk_task.task_id)
        assert claimed is not None

        result = ExecutionRiskApprovalAgent(session, model_client=model).run(claimed)

        assert result.output_summary["outcome"] == "auto_authorized"
        approval = session.scalar(select(ApprovalRequest))
        grant = session.scalar(select(ExecutionGrant))
        assert approval is not None
        assert approval.capability_id == "codex.agent.v1"
        assert approval.action_snapshot["schema_version"] == "codex_agent_v1"
        assert grant is not None
        assert grant.allowed_tools == ["host.shell.v1", "execution.verify.v1"]
        assert grant.max_tool_calls == 16
        assert grant.max_privilege == "read"


def _seed_codex_agent_workflow(session):
    runtime = AgentRuntimeRepository(session).create_session(
        kind="operator_execution",
        goal="查看 sdwnet 状态",
        trigger_source="console",
        asset_ids=["asset_000001"],
        runtime_mode="active",
    )
    task = ExecutionTask(
        execution_task_id="optask_codex_agent_r0",
        idempotency_key="risk-test-codex-agent-r0",
        description="查看下 sdwnet 运行状态",
        asset_id="asset_000001",
        asset_resolution="input_match",
        objective="查看 sdwnet 运行状态",
        details=["读取服务与进程状态"],
        playbook_id=None,
        capability_id="codex.agent.v1",
        risk_level="R0",
        status="planned",
        current_phase="risk",
        version=2,
        last_event_sequence=0,
        agent_session_id=runtime.session_id,
    )
    plan_payload = {
        "execution_task_id": task.execution_task_id,
        "objective": task.objective,
        "asset_ids": [task.asset_id],
        "steps": [{"sequence": 1, "summary": "读取服务与进程状态"}],
        "tool_intents": [{"tool_name": "codex.agent.v1"}],
        "command_scope": {"execution_mode": "codex_agent", "validated_params": {}},
        "required_privilege": "read",
        "expected_results": ["获得运行状态"],
        "verification_rules": [{"kind": "codex_result"}],
        "stop_conditions": ["tool_failed", "execution_uncertain"],
        "evidence_revision": None,
        "context_hash": "context-codex-agent-r0",
    }
    plan = ExecutionPlanSnapshot(
        plan_id="plan_codex_agent_r0",
        plan_version=1,
        plan_hash=sha256_hex(canonical_json(plan_payload)),
        **plan_payload,
    )
    task.active_plan_id = plan.plan_id
    session.add_all([task, plan])
    session.commit()
    risk_task = AgentRuntimeRepository(session).enqueue_task(
        runtime.session_id,
        "approval",
        "评估 Codex 任务风险",
        {
            "workflow_kind": "operator_execution",
            "execution_task_id": task.execution_task_id,
            "plan_id": plan.plan_id,
        },
        "execution-risk:codex-agent-r0",
        max_attempts=2,
    )
    return task, risk_task


def _seed_capability_workflow(session):
    runtime = AgentRuntimeRepository(session).create_session(
        kind="operator_execution",
        goal="查看目录",
        trigger_source="console",
        asset_ids=["asset_000001"],
        runtime_mode="active",
    )
    task = ExecutionTask(
        execution_task_id="optask_capability_r0",
        idempotency_key="risk-test-capability-r0",
        description="查看 /root 目录有什么文件",
        asset_id="asset_000001",
        asset_resolution="input_match",
        objective="查看 root 目录内容",
        details=["列出目录内容"],
        playbook_id=None,
        capability_id="host.filesystem_list.v1",
        risk_level="R0",
        status="planned",
        current_phase="risk",
        version=2,
        last_event_sequence=0,
        agent_session_id=runtime.session_id,
    )
    plan_payload = {
        "execution_task_id": task.execution_task_id,
        "objective": task.objective,
        "asset_ids": [task.asset_id],
        "steps": [{"sequence": 1, "summary": "列出目录内容"}],
        "tool_intents": [{"tool_name": "host.filesystem_list.v1"}],
        "command_scope": {
            "capability_id": "host.filesystem_list.v1",
            "validated_params": {"path": "/root"},
        },
        "required_privilege": "read",
        "expected_results": ["获得目录条目"],
        "verification_rules": [{"kind": "tool_result", "tool_name": "host.filesystem_list.v1"}],
        "stop_conditions": ["tool_failed"],
        "evidence_revision": None,
        "context_hash": "context-capability-r0",
    }
    plan = ExecutionPlanSnapshot(
        plan_id="plan_capability_r0",
        plan_version=1,
        plan_hash=sha256_hex(canonical_json(plan_payload)),
        **plan_payload,
    )
    task.active_plan_id = plan.plan_id
    session.add_all([task, plan])
    session.commit()
    risk_task = AgentRuntimeRepository(session).enqueue_task(
        runtime.session_id,
        "approval",
        "评估目录查看风险",
        {
            "workflow_kind": "operator_execution",
            "execution_task_id": task.execution_task_id,
            "plan_id": plan.plan_id,
        },
        "execution-risk:capability-r0",
        max_attempts=2,
    )
    return task, risk_task


def _seed_planned_workflow(session, *, risk_level: str, tool_name: str):
    runtime = AgentRuntimeRepository(session).create_session(
        kind="operator_execution",
        goal="执行测试任务",
        trigger_source="console",
        asset_ids=["asset_000001"],
        runtime_mode="active",
    )
    task = ExecutionTask(
        execution_task_id=f"optask_{risk_level.lower()}",
        idempotency_key=f"risk-test-{risk_level.lower()}",
        description="执行测试任务",
        asset_id="asset_000001",
        asset_resolution="input_match",
        objective="执行测试任务",
        details=["执行", "验证"],
        playbook_id="host_disk_usage" if risk_level == "R0" else "nginx_config_test",
        risk_level=risk_level,
        status="planned",
        current_phase="risk",
        version=2,
        last_event_sequence=0,
        agent_session_id=runtime.session_id,
    )
    plan_payload = {
        "execution_task_id": task.execution_task_id,
        "objective": task.objective,
        "asset_ids": [task.asset_id],
        "steps": [{"sequence": 1, "summary": "执行"}],
        "tool_intents": [{"tool_name": tool_name, "playbook_id": task.playbook_id}],
        "command_scope": {"playbook_id": task.playbook_id, "validated_params": {}},
        "required_privilege": "read" if risk_level == "R0" else "controlled_write",
        "expected_results": ["获得结果"],
        "verification_rules": [{"kind": "playbook_postcheck", "playbook_id": task.playbook_id}],
        "stop_conditions": ["tool_failed"],
        "evidence_revision": None,
        "context_hash": f"context-{risk_level.lower()}",
    }
    plan_hash = sha256_hex(canonical_json(plan_payload))
    plan = ExecutionPlanSnapshot(
        plan_id=f"plan_{risk_level.lower()}",
        plan_version=1,
        plan_hash=plan_hash,
        **plan_payload,
    )
    task.active_plan_id = plan.plan_id
    session.add_all([task, plan])
    session.commit()
    risk_task = AgentRuntimeRepository(session).enqueue_task(
        runtime.session_id,
        "approval",
        "评估风险并执行审批策略",
        {
            "workflow_kind": "operator_execution",
            "execution_task_id": task.execution_task_id,
            "plan_id": plan.plan_id,
        },
        f"execution-risk:{task.execution_task_id}:{plan.plan_hash}",
        max_attempts=2,
    )
    return task, risk_task
