from __future__ import annotations

from collections.abc import Iterator

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from aiops_common.auth import hash_password
from aiops_common.secret_envelope import generate_secret_key
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app, get_ai_provider
from center.backend.app.models import User


def test_direct_im_binds_users_and_enforces_approval_roles(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    monkeypatch.setenv("SMARTOPS_AUTH_DISABLED", "0")
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", generate_secret_key())
    monkeypatch.setenv("SMARTOPS_IM_BRIDGE_TOKEN", "direct-im-test-token")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_PASSWORD", "Center-Admin-2026!")
    app.dependency_overrides[get_session] = override_session

    class ChatProvider:
        def __init__(self) -> None:
            self.contexts: list[dict[str, object]] = []

        def analyze(self, context: dict[str, object]) -> dict[str, object]:
            self.contexts.append(context)
            return {
                "summary": "SmartOps 是面向中小企业的本地智能运维中心，可巡检资产、分析异常，并通过审批执行受控操作。",
                "severity": "low",
                "confidence": 1,
                "possible_causes": [],
                "evidence": [],
                "suggested_actions": [],
                "recommended_playbooks": [],
                "need_human_approval": False,
            }

        def audit_metadata(self) -> dict[str, object]:
            return {"provider": "test"}

    chat_provider = ChatProvider()
    app.dependency_overrides[get_ai_provider] = lambda: chat_provider

    with session_factory() as session:
        session.add_all(
                [
                User(username="admin", password_hash=hash_password("Center-Admin-2026!"), role="system_admin"),
                User(username="operator", password_hash=hash_password("Operator-2026!"), role="operations_user"),
                User(username="approver", password_hash=hash_password("Approver-2026!"), role="system_admin"),
            ]
        )
        session.commit()

    try:
        admin = TestClient(app)
        assert admin.post("/api/auth/login", json={"username": "admin", "password": "Center-Admin-2026!"}).status_code == 200
        connection = admin.post(
            "/api/im/direct-connections",
            json={
                "platform": "qq",
                "name": "值班 QQ",
                "config": {"app_id": "qq-app-id", "app_secret": "qq-app-secret"},
            },
        )
        assert connection.status_code == 201, connection.text
        connection_body = connection.json()
        assert connection_body["platform"] == "qq"
        assert "app_secret" not in str(connection_body)

        users = admin.get("/api/users").json()["items"]
        operator = next(item for item in users if item["username"] == "operator")
        approver = next(item for item in users if item["username"] == "approver")
        operator_binding = admin.post(
            "/api/im/direct-bindings",
            json={"connection_id": connection_body["connection_id"], "user_id": operator["id"]},
        )
        assert operator_binding.status_code == 201, operator_binding.text
        operator_code = operator_binding.json()["bind_code"]

        headers = {"Authorization": "Bearer direct-im-test-token"}
        rejected = admin.post(
            "/api/internal/im/direct-messages",
            headers=headers,
            json={
                "connection_id": connection_body["connection_id"],
                "event_id": "qq-event-unbound",
                "sender_id": "qq-user-operator",
                "conversation_id": "qq-user-operator",
                "text": "查看异常",
            },
        )
        assert rejected.status_code == 200
        assert "绑定" in rejected.json()["reply_text"]

        bound = admin.post(
            "/api/internal/im/direct-messages",
            headers=headers,
            json={
                "connection_id": connection_body["connection_id"],
                "event_id": "qq-event-bind-operator",
                "sender_id": "qq-user-operator",
                "conversation_id": "qq-user-operator",
                "text": f"绑定 {operator_code}",
            },
        )
        assert bound.status_code == 200
        assert "已绑定" in bound.json()["reply_text"]

        chat = admin.post(
            "/api/internal/im/direct-messages",
            headers=headers,
            json={
                "connection_id": connection_body["connection_id"],
                "event_id": "qq-event-chat",
                "sender_id": "qq-user-operator",
                "conversation_id": "qq-user-operator",
                "text": "介绍 SmartOps 平台",
            },
        )
        assert chat.status_code == 200
        assert chat.json()["intent"] == "operator_chat"
        assert "本地智能运维中心" in chat.json()["reply_text"]
        assert chat_provider.contexts == [{"task": "operator_chat", "user_message": "介绍 SmartOps 平台"}]

        denied = admin.post(
            "/api/internal/im/direct-messages",
            headers=headers,
            json={
                "connection_id": connection_body["connection_id"],
                "event_id": "qq-event-operator-approve",
                "sender_id": "qq-user-operator",
                "conversation_id": "qq-user-operator",
                "text": "批准 apr_missing",
            },
        )
        assert denied.status_code == 200
        assert "无权" in denied.json()["reply_text"]

        approver_binding = admin.post(
            "/api/im/direct-bindings",
            json={"connection_id": connection_body["connection_id"], "user_id": approver["id"]},
        )
        approver_code = approver_binding.json()["bind_code"]
        approved = admin.post(
            "/api/internal/im/direct-messages",
            headers=headers,
            json={
                "connection_id": connection_body["connection_id"],
                "event_id": "qq-event-bind-approver",
                "sender_id": "qq-user-approver",
                "conversation_id": "qq-user-approver",
                "text": f"绑定 {approver_code}",
            },
        )
        assert approved.status_code == 200
        assert "已绑定" in approved.json()["reply_text"]
    finally:
        app.dependency_overrides.clear()


def test_agent_runtime_path_creates_conversation_and_enqueues_task(monkeypatch) -> None:
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import select

    from aiops_common.license import LicenseClaims
    from center.backend.app.agents.repository import AgentRuntimeRepository
    from center.backend.app.models import (
        AgentConversationLink,
        AgentEvent,
        AgentTask,
        DirectIMConnection,
        DirectIMUserBinding,
    )
    from center.backend.app.schemas import DirectIMInboundMessage
    from center.backend.app.services.direct_im import DirectIMRepository
    from center.backend.app.services.licenses import LicenseStatusRepository

    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_MODE", "diagnosis")
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE", "active")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []

    with session_factory() as session:
        session.add(DirectIMConnection(connection_id="conn_agent", platform="qq", name="值班 QQ", enabled=True))
        session.add(User(username="agent_ops", password_hash=hash_password("Operator-2026!"), role="operations_user"))
        session.flush()
        user = session.scalar(select(User).where(User.username == "agent_ops"))
        session.add(
            DirectIMUserBinding(
                binding_id="imb_agent",
                connection_id="conn_agent",
                user_id=user.id,
                external_user_id="qq_agent_user",
                bind_code_hash="agent-code-hash",
                code_expires_at=datetime(2099, 1, 1),
                is_active=True,
            )
        )
        now = datetime.now(timezone.utc)
        LicenseStatusRepository(session).upsert(
            LicenseClaims(
                license_id="lic_agent",
                customer_id="cust_1",
                partner_id="partner_1",
                installation_id="inst_agent",
                max_assets=10,
                enabled_features=["ai_analysis", "collection"],
                allowed_modes=["diagnosis", "active"],
                issued_at=now - timedelta(days=1),
                expires_at=now + timedelta(days=30),
                grace_period_days=7,
            ),
            "active",
            now,
            signed_license_token="agent-installation-token",
        )
        session.commit()
        repository = DirectIMRepository(session)
        payload = DirectIMInboundMessage(
            connection_id="conn_agent",
            event_id="event_agent_1",
            sender_id="qq_agent_user",
            conversation_id="qq_agent_user",
            text="查看异常",
        )
        response = repository.handle_inbound(payload, agent_enqueue=lambda task_id: enqueued.append(task_id))

        assert response["intent"] == "task_accepted"
        assert response["reply_text"] == "任务已受理，请稍候。"
        link = session.scalar(select(AgentConversationLink))
        assert link is not None
        assert link.local_user_id == user.id
        task = session.scalar(select(AgentTask).where(AgentTask.agent_type == "interaction"))
        assert task is not None
        assert task.input_refs["message_event_id"].startswith("agevt_")
        event = session.scalar(
            select(AgentEvent).where(AgentEvent.event_type == "interaction.message_received")
        )
        assert event is not None
        assert event.payload["message_excerpt"] == "查看异常"
        assert enqueued == [task.task_id]

        # A replay returns the duplicate ack and creates no second task.
        duplicate = repository.handle_inbound(payload, agent_enqueue=lambda task_id: enqueued.append(task_id))
        assert duplicate["duplicate"] is True
        assert len(enqueued) == 1


def test_legacy_path_preserved_in_shadow_mode(monkeypatch) -> None:
    from datetime import datetime

    from sqlalchemy import select

    from center.backend.app.models import (
        AgentConversationLink,
        DirectIMConnection,
        DirectIMUserBinding,
    )
    from center.backend.app.schemas import DirectIMInboundMessage
    from center.backend.app.services.direct_im import DirectIMRepository

    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_MODE", "shadow")
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE", "shadow")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        session.add(DirectIMConnection(connection_id="conn_legacy", platform="qq", name="值班 QQ", enabled=True))
        session.add(User(username="legacy_ops", password_hash=hash_password("Operator-2026!"), role="operations_user"))
        session.flush()
        user = session.scalar(select(User).where(User.username == "legacy_ops"))
        session.add(
            DirectIMUserBinding(
                binding_id="imb_legacy",
                connection_id="conn_legacy",
                user_id=user.id,
                external_user_id="qq_legacy_user",
                bind_code_hash="legacy-code-hash",
                code_expires_at=datetime(2099, 1, 1),
                is_active=True,
            )
        )
        session.commit()
        repository = DirectIMRepository(session)
        payload = DirectIMInboundMessage(
            connection_id="conn_legacy",
            event_id="event_legacy_1",
            sender_id="qq_legacy_user",
            conversation_id="qq_legacy_user",
            text="查看异常",
        )
        response = repository.handle_inbound(payload, agent_enqueue=lambda task_id: None)

        assert response["intent"] == "list_incidents"
        assert session.scalar(select(AgentConversationLink)) is None


def test_agent_path_requires_license_even_in_diagnosis_mode(monkeypatch) -> None:
    """Mode alone must not route to the agent path; a valid license is required.

    When the runtime mode allows agents but no license grants ``ai_analysis``,
    the interaction handler is not registered and an enqueued task would fail
    with no reply. The message must instead fall back to the legacy path.
    """
    from datetime import datetime

    from sqlalchemy import select

    from center.backend.app.models import (
        AgentConversationLink,
        AgentTask,
        DirectIMConnection,
        DirectIMUserBinding,
    )
    from center.backend.app.schemas import DirectIMInboundMessage
    from center.backend.app.services.direct_im import DirectIMRepository

    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_MODE", "diagnosis")
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE", "active")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        session.add(DirectIMConnection(connection_id="conn_nolic", platform="qq", name="值班 QQ", enabled=True))
        session.add(User(username="nolic_ops", password_hash=hash_password("Operator-2026!"), role="operations_user"))
        session.flush()
        user = session.scalar(select(User).where(User.username == "nolic_ops"))
        session.add(
            DirectIMUserBinding(
                binding_id="imb_nolic",
                connection_id="conn_nolic",
                user_id=user.id,
                external_user_id="qq_nolic_user",
                bind_code_hash="nolic-code-hash",
                code_expires_at=datetime(2099, 1, 1),
                is_active=True,
            )
        )
        session.commit()
        repository = DirectIMRepository(session)
        payload = DirectIMInboundMessage(
            connection_id="conn_nolic",
            event_id="event_nolic_1",
            sender_id="qq_nolic_user",
            conversation_id="qq_nolic_user",
            text="查看异常",
        )
        response = repository.handle_inbound(payload, agent_enqueue=lambda task_id: None)

        assert response["intent"] == "list_incidents"
        assert response["reply_text"]
        assert session.scalar(select(AgentConversationLink)) is None
        assert session.scalar(select(AgentTask)) is None
