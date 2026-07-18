from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import EmailOutboxDelivery, SMTPConfiguration, SystemAuditLog
from center.backend.app.services.smtp_notifications import SMTPNotificationRepository, process_due_email_deliveries


def _client() -> tuple[TestClient, object]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    return TestClient(app), session_factory


def test_smtp_configuration_is_encrypted_and_api_never_returns_password(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    client, session_factory = _client()
    try:
        response = client.put("/api/notification-channels/smtp", json={
            "host": "smtp.example.test",
            "port": 587,
            "tls_mode": "starttls",
            "username": "smartops@example.test",
            "password": "smtp-secret-password",
            "sender": "smartops@example.test",
            "reply_to": "ops@example.test",
            "enabled": True,
        })
        assert response.status_code == 200, response.text
        assert response.json()["password_configured"] is True
        assert "smtp-secret-password" not in response.text
        assert "password" not in response.json()
        with session_factory() as session:
            config = session.get(SMTPConfiguration, 1)
            assert config is not None
            assert "smtp-secret-password" not in config.encrypted_password
            assert "smtp-secret-password" not in str(list(session.scalars(select(SystemAuditLog.payload))))
    finally:
        app.dependency_overrides.clear()


def test_smtp_connection_test_uses_saved_configuration_without_echoing_secret(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    calls: list[dict[str, object]] = []
    client, _ = _client()
    monkeypatch.setattr("center.backend.app.main.test_smtp_configuration", lambda config, password, recipient=None: calls.append({"host": config.host, "password": password, "recipient": recipient}))
    try:
        client.put("/api/notification-channels/smtp", json={
            "host": "smtp.example.test", "port": 465, "tls_mode": "smtps", "username": "ops",
            "password": "real-password", "sender": "ops@example.test", "enabled": True,
        })
        response = client.post("/api/notification-channels/smtp/test", json={"recipient": "demo@example.test"})
        assert response.status_code == 200
        assert response.json() == {"status": "success", "message": "SMTP 测试成功"}
        assert calls == [{"host": "smtp.example.test", "password": "real-password", "recipient": "demo@example.test"}]
        assert "real-password" not in response.text
    finally:
        app.dependency_overrides.clear()


def test_email_outbox_retries_four_times_then_fails_without_storing_smtp_secret(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime.now(timezone.utc)
    with session_factory() as session:
        repository = SMTPNotificationRepository(session)
        repository.save_configuration(host="smtp.example.test", port=587, tls_mode="starttls", username="ops", password="smtp-password", sender="ops@example.test", reply_to=None, enabled=True)
        delivery = repository.enqueue("weekly_report", ["demo@example.test"], "SmartOps 周报", "正文", idempotency_key="weekly-1")
        delivery_id = delivery.delivery_id

    def fail_send(*args, **kwargs) -> None:
        raise TimeoutError("smtp timeout with smtp-password")

    for attempt in range(4):
        process_due_email_deliveries(session_factory, adapter=fail_send, now=now + timedelta(hours=attempt + 1))

    with session_factory() as session:
        delivery = session.get(EmailOutboxDelivery, delivery_id)
        assert delivery is not None
        assert delivery.status == "failed"
        assert delivery.attempts == 4
        assert delivery.last_error_type == "TimeoutError"
        assert "smtp-password" not in str(delivery.__dict__)
        audit_text = str(list(session.scalars(select(SystemAuditLog.payload))))
        assert "smtp-password" not in audit_text


def test_notification_policies_and_delivery_list_are_persistent_and_chinese_safe() -> None:
    client, session_factory = _client()
    try:
        saved = client.put("/api/notification-policies", json={
            "recipient_groups": {"运维组": ["ops@example.test"], "负责人": ["owner@example.test"]},
            "event_groups": {
                "high_incident": ["运维组", "负责人"],
                "pending_approval": ["负责人"],
                "action_result": ["运维组"],
                "weekly_report": ["运维组"],
            },
            "enabled_events": {"high_incident": True, "pending_approval": True, "action_result": True, "weekly_report": True},
        })
        assert saved.status_code == 200, saved.text
        assert client.get("/api/notification-policies").json() == saved.json()
        with session_factory() as session:
            SMTPNotificationRepository(session).enqueue("weekly_report", ["ops@example.test"], "周报", "正文", idempotency_key="list-1")
        deliveries = client.get("/api/notification-deliveries").json()["items"]
        assert deliveries[0]["event_type"] == "weekly_report"
        assert deliveries[0]["recipient_count"] == 1
        assert "body_text" not in deliveries[0]
    finally:
        app.dependency_overrides.clear()
