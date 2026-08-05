from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from aiops_common.agent_contracts import InteractionDecision
from center.backend.app.agents.contracts import AgentEventEnvelope, new_agent_id
from center.backend.app.agents.interaction import (
    InteractionAgent,
    InteractionPolicyError,
)
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.tool_registry import ToolExecutionError
from center.backend.app.models import (
    AgentConversationLink,
    AgentEvent,
    AgentSession,
    ApprovalRequest,
    Base,
    DirectIMConnection,
    DirectIMOutboundDelivery,
    DirectIMUserBinding,
    Incident,
    User,
)


class FakeInteractionModel:
    def __init__(self, decision: InteractionDecision) -> None:
        self.decision = decision
        self.calls: list[dict[str, Any]] = []

    def call(self, **kwargs: Any) -> InteractionDecision:
        self.calls.append(kwargs)
        assert kwargs["workload"] == "operator_interaction"
        assert kwargs["response_type"] is InteractionDecision
        return self.decision


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as database_session:
        database_session.add(
            DirectIMConnection(
                connection_id="conn_1",
                platform="qq",
                name="QQ 机器人",
                enabled=True,
            )
        )
        database_session.add(
            User(
                id=1,
                username="ops_user",
                password_hash="test-hash",
                role="system_admin",
            )
        )
        database_session.add(
            DirectIMUserBinding(
                binding_id="imb_1",
                connection_id="conn_1",
                user_id=1,
                external_user_id="qq_10001",
                bind_code_hash="test-code-hash",
                code_expires_at=datetime(2099, 1, 1),
                is_active=True,
            )
        )
        database_session.commit()
        yield database_session


def _conversation_session(session: Session, *, runtime_mode: str = "diagnosis") -> AgentSession:
    return AgentRuntimeRepository(session).create_session(
        kind="operator_conversation",
        goal="处理运维消息",
        trigger_source="im",
        runtime_mode=runtime_mode,
    )


def _seed_conversation(
    session: Session,
    *,
    message: str,
    runtime_mode: str = "diagnosis",
    event_id: str | None = None,
) -> tuple[AgentSession, str]:
    runtime_session = _conversation_session(session, runtime_mode=runtime_mode)
    AgentRuntimeRepository(session).update_session_status(
        runtime_session.session_id,
        "running",
        expected_version=runtime_session.version,
    )
    session.add(
        AgentConversationLink(
            link_id="imcl_1",
            channel_connection_id="conn_1",
            external_user_id="qq_10001",
            local_user_id=1,
            agent_session_id=runtime_session.session_id,
            last_message_at=datetime.now(timezone.utc),
        )
    )
    repository = AgentRuntimeRepository(session)
    envelope = AgentEventEnvelope(
        event_id=event_id or new_agent_id("agevt_"),
        session_id=runtime_session.session_id,
        event_type="interaction.message_received",
        producer="interaction",
        correlation_id="conn_1",
        payload={
            "message_excerpt": message,
            "channel_connection_id": "conn_1",
            "external_user_id": "qq_10001",
            "external_message_id": "ext_1",
        },
    )
    repository.append_event(envelope)
    session.commit()
    return runtime_session, envelope.event_id


def _claimed_interaction_task(
    session: Session,
    runtime_session: AgentSession,
) -> Any:
    repository = AgentRuntimeRepository(session)
    task = repository.enqueue_task(
        runtime_session.session_id,
        "interaction",
        "处理运维消息",
        {"message_event_id": "unused"},
        f"interaction:{runtime_session.session_id}:ext_1",
    )
    claimed = repository.claim_task(task.task_id)
    assert claimed is not None
    return claimed


def test_command_gate_bypasses_model(session: Session) -> None:
    runtime_session, _ = _seed_conversation(session, message="查看异常")
    model = FakeInteractionModel(
        InteractionDecision(action="reply", message="不应到达模型")
    )
    agent = InteractionAgent(session, model_client_factory=lambda session_id: model)

    result = agent.run(_claimed_interaction_task(session, runtime_session))

    assert model.calls == []
    assert result.output_summary["intent"] == "list_incidents"
    assert "没有未处理异常" in result.output_summary["reply_text"]
    delivery = session.scalar(select(DirectIMOutboundDelivery))
    assert delivery is not None
    assert delivery.binding_id == "imb_1"
    assert delivery.idempotency_key.startswith("agent:")
    event = session.scalar(select(AgentEvent).where(AgentEvent.event_type == "interaction.completed"))
    assert event is not None
    assert event.payload["intent"] == "list_incidents"


def test_model_path_produces_reply_and_outbox(session: Session) -> None:
    runtime_session, _ = _seed_conversation(session, message="请解释一下这个告警的含义")
    model = FakeInteractionModel(
        InteractionDecision(action="reply", message="该告警表示 Nginx 服务状态异常，建议检查配置。")
    )
    agent = InteractionAgent(session, model_client_factory=lambda session_id: model)

    result = agent.run(_claimed_interaction_task(session, runtime_session))

    assert len(model.calls) == 1
    assert result.output_summary["intent"] == "reply"
    assert "Nginx" in result.output_summary["reply_text"]
    delivery = session.scalar(select(DirectIMOutboundDelivery))
    assert delivery is not None and "Nginx" in delivery.text
    completed = session.scalar(
        select(AgentEvent).where(AgentEvent.event_type == "interaction.completed")
    )
    assert completed is not None
    assert completed.payload["reply_text"] == "该告警表示 Nginx 服务状态异常，建议检查配置。"


def test_escalate_records_audit(session: Session) -> None:
    runtime_session, _ = _seed_conversation(session, message="我怀疑有安全问题需要人工介入")
    model = FakeInteractionModel(
        InteractionDecision(
            action="escalate",
            message="已升级人工处理",
            escalate=True,
            escalate_reason="用户报告疑似安全事件",
        )
    )
    agent = InteractionAgent(session, model_client_factory=lambda session_id: model)

    result = agent.run(_claimed_interaction_task(session, runtime_session))

    assert result.output_summary["intent"] == "escalate"
    from center.backend.app.models import SystemAuditLog

    audit = session.scalar(
        select(SystemAuditLog).where(SystemAuditLog.event_type == "interaction_escalated")
    )
    assert audit is not None


def test_secret_echo_in_model_is_rejected(session: Session) -> None:
    runtime_session, _ = _seed_conversation(session, message="查询我的密码")
    model = FakeInteractionModel(
        InteractionDecision(action="reply", message="你的密码是 password=supersecret123")
    )
    agent = InteractionAgent(session, model_client_factory=lambda session_id: model)

    with pytest.raises(ToolExecutionError, match="interaction_policy_violation"):
        agent.run(_claimed_interaction_task(session, runtime_session))
    assert session.scalar(select(func.count()).select_from(DirectIMOutboundDelivery)) == 0


def test_approve_uses_wired_executor_factory(session: Session) -> None:
    from center.backend.app.action.playbook_executor import CommandResult
    from center.backend.app.models import ActionRun

    session.add(
        Incident(
            incident_id="inc_exec",
            title="Nginx 故障",
            severity="high",
            status="open",
            asset_ids=[],
            evidence={"items": []},
        )
    )
    session.add(
        ApprovalRequest(
            approval_request_id="apr_exec",
            incident_id="inc_exec",
            playbook_id="nginx_reload",
            risk_level="R1",
            status="pending",
            channel_id="conn_1",
            approval_group="ops",
            params={"asset_id": "asset_web"},
        )
    )
    session.commit()
    runtime_session, _ = _seed_conversation(session, message="批准 apr_exec", runtime_mode="active")

    class FakeExecutor:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(self, command: str, timeout: int) -> CommandResult:
            self.calls += 1
            return CommandResult(command=command, stdout="ok", stderr="", exit_code=0)

    fake = FakeExecutor()
    model = FakeInteractionModel(InteractionDecision(action="reply", message="不应到达"))
    agent = InteractionAgent(
        session,
        model_client_factory=lambda session_id: model,
        playbook_executor_factory=lambda params: fake,
    )

    result = agent.run(_claimed_interaction_task(session, runtime_session))

    assert result.output_summary["intent"] == "approve"
    assert fake.calls > 0
    action_run = session.scalar(select(ActionRun))
    assert action_run is not None and action_run.status == "success"


def test_request_approval_notifies_admin_bindings(session: Session) -> None:
    from center.backend.app.models import AIAnalysisRecord

    session.add(
        Incident(
            incident_id="inc_exec2",
            title="Nginx 故障",
            severity="high",
            status="open",
            asset_ids=[],
            evidence={"items": []},
            evidence_revision=1,
        )
    )
    session.add(
        AIAnalysisRecord(
            analysis_id="analysis_exec2",
            incident_id="inc_exec2",
            data_policy="controlled_raw",
            request_audit={},
            response_payload={
                "summary": "需要处理",
                "needs_action": True,
                "suggested_actions": [
                    {"kind": "playbook", "summary": "重载 Nginx", "playbook_id": "nginx_reload"}
                ],
                "recommended_playbooks": [{"playbook_id": "nginx_reload"}],
                "need_human_approval": True,
            },
            evidence_revision=1,
            is_final=True,
        )
    )
    session.commit()
    runtime_session, _ = _seed_conversation(session, message="执行 nginx_reload inc_exec2", runtime_mode="active")
    model = FakeInteractionModel(InteractionDecision(action="reply", message="不应到达"))
    agent = InteractionAgent(session, model_client_factory=lambda session_id: model)

    result = agent.run(_claimed_interaction_task(session, runtime_session))

    assert result.output_summary["intent"] == "request_approval"
    deliveries = session.scalars(select(DirectIMOutboundDelivery)).all()
    admin_delivery = next(
        (d for d in deliveries if d.binding_id == "imb_1" and d.text.startswith("SmartOps 待审批")),
        None,
    )
    assert admin_delivery is not None
    assert admin_delivery.status == "pending"
    assert admin_delivery.idempotency_key.startswith("approval:")


def test_approve_command_uses_cas_and_active_mode(session: Session) -> None:
    session.add(
        Incident(
            incident_id="inc_int",
            title="Nginx 故障",
            severity="high",
            status="open",
            asset_ids=[],
            evidence={"items": []},
        )
    )
    session.add(
        ApprovalRequest(
            approval_request_id="apr_int",
            incident_id="inc_int",
            playbook_id="nginx_reload",
            risk_level="R1",
            status="pending",
            channel_id="conn_1",
            approval_group="ops",
            params={},
        )
    )
    session.commit()
    runtime_session, _ = _seed_conversation(session, message="批准 apr_int", runtime_mode="active")
    model = FakeInteractionModel(InteractionDecision(action="reply", message="不应到达"))
    agent = InteractionAgent(session, model_client_factory=lambda session_id: model)

    result = agent.run(_claimed_interaction_task(session, runtime_session))

    assert model.calls == []
    assert result.output_summary["intent"] == "approve"
    approval = session.get(ApprovalRequest, "apr_int")
    assert approval is not None and approval.status == "approved"


def test_approve_rejected_in_diagnosis_mode(session: Session) -> None:
    session.add(
        Incident(
            incident_id="inc_int2",
            title="Nginx 故障",
            severity="high",
            status="open",
            asset_ids=[],
            evidence={"items": []},
        )
    )
    session.add(
        ApprovalRequest(
            approval_request_id="apr_int2",
            incident_id="inc_int2",
            playbook_id="nginx_reload",
            risk_level="R1",
            status="pending",
            channel_id="conn_1",
            approval_group="ops",
            params={},
        )
    )
    session.commit()
    runtime_session, _ = _seed_conversation(session, message="批准 apr_int2", runtime_mode="diagnosis")
    model = FakeInteractionModel(InteractionDecision(action="reply", message="不应到达"))
    agent = InteractionAgent(session, model_client_factory=lambda session_id: model)

    result = agent.run(_claimed_interaction_task(session, runtime_session))

    assert result.output_summary["intent"] == "approve"
    approval = session.get(ApprovalRequest, "apr_int2")
    assert approval is not None and approval.status == "pending"


def test_manually_woken_diagnosis_observation_is_routed(session: Session) -> None:
    from center.backend.app.agents.contracts import AgentEventEnvelope, new_agent_id
    from center.backend.app.agents.supervisor_reconciler import reconcile_supervisor_events
    from center.backend.app.models import AgentSupervisorState, AgentTask, Asset

    session.add(
        Asset(
            asset_id="asset_web",
            hostname="web-01",
            ip="10.0.0.1",
            asset_type="nginx",
            os_type="linux",
            tags=[],
        )
    )
    session.add(
        Incident(
            incident_id="inc_wake",
            title="Nginx 故障",
            severity="high",
            status="open",
            asset_ids=["asset_web"],
            evidence={"event_ids": ["evt_wake"]},
            evidence_revision=1,
        )
    )
    session.commit()
    runtime_session = _conversation_session(session)
    agent = InteractionAgent(
        session,
        model_client_factory=lambda sid: FakeInteractionModel(
            InteractionDecision(action="reply", message="不应到达")
        ),
    )
    task_id = agent._wake_diagnosis("inc_wake", runtime_session.session_id)
    assert task_id is not None
    state = session.scalar(select(AgentSupervisorState))
    assert state is not None and state.stage == "diagnosing"

    # Simulate the diagnosis round-0 result requesting supplementary observation.
    diag_session = session.scalar(
        select(AgentSession).where(AgentSession.incident_id == "inc_wake")
    )
    event_id = new_agent_id("agevt_")
    AgentRuntimeRepository(session).append_event(
        AgentEventEnvelope(
            event_id=event_id,
            session_id=diag_session.session_id,
            event_type="diagnosis.observation_requested",
            producer="diagnosis",
            correlation_id="inc_wake",
            payload={
                "incident_id": "inc_wake",
                "outcome": "observation_requested",
                "needs_action": False,
                "diagnosis_round": 0,
                "evidence_revision": 1,
                "requested_observation": {
                    "template_id": "nginx_basic_collect",
                    "asset_ids": ["asset_web"],
                },
            },
        )
    )
    session.commit()

    routed = reconcile_supervisor_events(session)

    assert len(routed) == 1
    supervisor_task = session.scalar(
        select(AgentTask).where(AgentTask.agent_type == "supervisor")
    )
    assert supervisor_task is not None


def test_unknown_message_falls_through_to_model(session: Session) -> None:
    runtime_session, _ = _seed_conversation(session, message="你好，今天有什么新的吗")
    model = FakeInteractionModel(
        InteractionDecision(action="reply", message="当前没有新的告警。")
    )
    agent = InteractionAgent(session, model_client_factory=lambda session_id: model)

    result = agent.run(_claimed_interaction_task(session, runtime_session))

    assert len(model.calls) == 1
    assert result.output_summary["reply_text"] == "当前没有新的告警。"
