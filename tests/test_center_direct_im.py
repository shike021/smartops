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
