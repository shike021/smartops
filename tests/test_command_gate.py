from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from center.backend.app.agents.command_gate import evaluate_im_command
from center.backend.app.models import (
    AIAnalysisRecord,
    ApprovalRequest,
    Base,
    Incident,
    User,
)


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as database_session:
        database_session.add(
            User(
                id=1,
                username="admin",
                password_hash="test-hash",
                role="system_admin",
            )
        )
        database_session.add(
            User(
                id=2,
                username="operator",
                password_hash="test-hash",
                role="operator",
            )
        )
        database_session.commit()
        yield database_session


def _seed_actionable_incident(session: Session) -> None:
    session.add(
        Incident(
            incident_id="inc_1",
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
            analysis_id="analysis_1",
            incident_id="inc_1",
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
                "approval_required": True,
            },
            evidence_revision=1,
            is_final=True,
        )
    )
    session.commit()


def _admin(session: Session) -> User:
    return session.get(User, 1)


def _operator(session: Session) -> User:
    return session.get(User, 2)


def test_unknown_text_falls_through_to_model(session: Session) -> None:
    result = evaluate_im_command(
        "你好，今天有什么新的吗",
        session=session,
        actor_user=_admin(session),
        runtime_mode="diagnosis",
        channel_id="conn_1",
    )
    assert result is None


def test_list_incidents_command(session: Session) -> None:
    result = evaluate_im_command(
        "查看异常",
        session=session,
        actor_user=_admin(session),
        runtime_mode="diagnosis",
        channel_id="conn_1",
    )
    assert result is not None
    assert result.intent == "list_incidents"
    assert "没有未处理异常" in result.reply_text


def test_help_command(session: Session) -> None:
    result = evaluate_im_command(
        "帮助",
        session=session,
        actor_user=_admin(session),
        runtime_mode="diagnosis",
        channel_id="conn_1",
    )
    assert result is not None
    assert result.intent == "help"
    assert "查看异常" in result.reply_text


def test_analyze_incident_wakes_diagnosis(session: Session) -> None:
    _seed_actionable_incident(session)
    woken: list[str] = []

    result = evaluate_im_command(
        "分析 inc_1",
        session=session,
        actor_user=_admin(session),
        runtime_mode="diagnosis",
        channel_id="conn_1",
        diagnosis_waker=lambda incident_id: woken.append(incident_id) or "agtask_1",
    )

    assert result is not None
    assert result.intent == "analyze_incident"
    assert woken == ["inc_1"]
    assert "已受理" in result.reply_text


def test_analyze_incident_requires_id(session: Session) -> None:
    result = evaluate_im_command(
        "分析",
        session=session,
        actor_user=_admin(session),
        runtime_mode="diagnosis",
        channel_id="conn_1",
    )
    assert result is not None
    assert "请指定事件 ID" in result.reply_text


def test_request_approval_creates_approval(session: Session) -> None:
    _seed_actionable_incident(session)
    result = evaluate_im_command(
        "执行 nginx_reload inc_1",
        session=session,
        actor_user=_admin(session),
        runtime_mode="active",
        channel_id="conn_1",
    )
    assert result is not None
    assert result.intent == "request_approval"
    approval = session.scalar(select(ApprovalRequest))
    assert approval is not None
    assert approval.playbook_id == "nginx_reload"
    assert "已创建审批" in result.reply_text


def test_request_approval_blocked_outside_active_mode(session: Session) -> None:
    _seed_actionable_incident(session)
    result = evaluate_im_command(
        "执行 nginx_reload inc_1",
        session=session,
        actor_user=_admin(session),
        runtime_mode="diagnosis",
        channel_id="conn_1",
    )
    assert result is not None
    assert result.intent == "request_approval"
    assert "仅在 active 模式生效" in result.reply_text
    assert session.scalar(select(ApprovalRequest)) is None


def test_approve_command_uses_cas(session: Session) -> None:
    _seed_actionable_incident(session)
    session.add(
        ApprovalRequest(
            approval_request_id="apr_1",
            incident_id="inc_1",
            playbook_id="nginx_reload",
            risk_level="R1",
            status="pending",
            channel_id="conn_1",
            approval_group="ops",
            params={},
        )
    )
    session.commit()

    first = evaluate_im_command(
        "批准 apr_1",
        session=session,
        actor_user=_admin(session),
        runtime_mode="active",
        channel_id="conn_1",
    )
    second = evaluate_im_command(
        "批准 apr_1",
        session=session,
        actor_user=_admin(session),
        runtime_mode="active",
        channel_id="conn_1",
    )

    assert first is not None and first.intent == "approve"
    approval = session.get(ApprovalRequest, "apr_1")
    assert approval is not None and approval.status == "approved"
    assert second is not None
    assert "不能重复处理" in second.reply_text


def test_approve_uses_injected_executor_factory(session: Session) -> None:
    from center.backend.app.action.playbook_executor import CommandResult
    from center.backend.app.models import ActionRun

    _seed_actionable_incident(session)
    session.add(
        ApprovalRequest(
            approval_request_id="apr_exec",
            incident_id="inc_1",
            playbook_id="nginx_reload",
            risk_level="R1",
            status="pending",
            channel_id="conn_1",
            approval_group="ops",
            params={"asset_id": "asset_web"},
        )
    )
    session.commit()

    class FakeExecutor:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(self, command: str, timeout: int) -> CommandResult:
            self.calls += 1
            return CommandResult(command=command, stdout="ok", stderr="", exit_code=0)

    fake = FakeExecutor()
    result = evaluate_im_command(
        "批准 apr_exec",
        session=session,
        actor_user=_admin(session),
        runtime_mode="active",
        channel_id="conn_1",
        playbook_executor_factory=lambda params: fake,
    )

    assert result is not None and result.intent == "approve"
    assert fake.calls > 0
    action_run = session.scalar(select(ActionRun))
    assert action_run is not None
    assert action_run.status == "success"


def test_approve_rejected_in_diagnosis_mode(session: Session) -> None:
    _seed_actionable_incident(session)
    session.add(
        ApprovalRequest(
            approval_request_id="apr_2",
            incident_id="inc_1",
            playbook_id="nginx_reload",
            risk_level="R1",
            status="pending",
            channel_id="conn_1",
            approval_group="ops",
            params={},
        )
    )
    session.commit()

    result = evaluate_im_command(
        "批准 apr_2",
        session=session,
        actor_user=_admin(session),
        runtime_mode="diagnosis",
        channel_id="conn_1",
    )

    assert result is not None
    assert "active 模式" in result.reply_text
    assert session.get(ApprovalRequest, "apr_2").status == "pending"


def test_cancel_requires_requester(session: Session) -> None:
    _seed_actionable_incident(session)
    session.add(
        ApprovalRequest(
            approval_request_id="apr_3",
            incident_id="inc_1",
            playbook_id="nginx_reload",
            risk_level="R1",
            status="pending",
            channel_id="conn_1",
            approval_group="ops",
            params={},
            requested_by_user_id=2,
        )
    )
    session.commit()

    by_other = evaluate_im_command(
        "取消 apr_3",
        session=session,
        actor_user=_admin(session),
        runtime_mode="active",
        channel_id="conn_1",
    )
    assert by_other is not None
    assert "仅发起人" in by_other.reply_text
    assert session.get(ApprovalRequest, "apr_3").status == "pending"

    by_requester = evaluate_im_command(
        "取消 apr_3",
        session=session,
        actor_user=_operator(session),
        runtime_mode="active",
        channel_id="conn_1",
    )
    assert by_requester is not None
    assert "已取消" in by_requester.reply_text
    assert session.get(ApprovalRequest, "apr_3").status == "cancelled"


def test_r2_requires_system_admin(session: Session) -> None:
    _seed_actionable_incident(session)
    session.add(
        ApprovalRequest(
            approval_request_id="apr_r2",
            incident_id="inc_1",
            playbook_id="nginx_reload",
            risk_level="R2",
            status="pending",
            channel_id="conn_1",
            approval_group="ops",
            params={},
            requested_by_user_id=None,
        )
    )
    session.commit()

    denied = evaluate_im_command(
        "批准 apr_r2",
        session=session,
        actor_user=_operator(session),
        runtime_mode="active",
        channel_id="conn_1",
    )
    assert denied is not None
    assert "R2" in denied.reply_text
    assert session.get(ApprovalRequest, "apr_r2").status == "pending"
