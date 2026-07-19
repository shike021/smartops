from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import ActionRun, EmailOutboxDelivery, Incident, SMTPConfiguration, SystemAuditLog
from center.backend.app.schemas import ApprovalRequestCreate
from center.backend.app.services.incidents import ApprovalRepository
from center.backend.app.services.reports import WeeklyReportRepository
from center.backend.app.services.smtp_notifications import (
    SMTPNotificationRepository,
    enqueue_policy_email,
    process_due_email_deliveries,
)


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


def test_smtp_username_change_requires_a_new_password(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    client, session_factory = _client()
    try:
        first = client.put("/api/notification-channels/smtp", json={
            "host": "smtp.example.test", "port": 587, "tls_mode": "starttls", "username": "old@example.test",
            "password": "old-password", "sender": "old@example.test", "enabled": True,
        })
        assert first.status_code == 200

        changed = client.put("/api/notification-channels/smtp", json={
            "host": "smtp.example.test", "port": 587, "tls_mode": "starttls", "username": "new@example.test",
            "sender": "new@example.test", "enabled": True,
        })
        assert changed.status_code == 422
        assert "重新填写密码" in changed.json()["detail"]

        with session_factory() as session:
            config = session.get(SMTPConfiguration, 1)
            assert config is not None
            assert config.username == "old@example.test"
    finally:
        app.dependency_overrides.clear()


def test_smtp_api_rejects_invalid_addresses() -> None:
    client, _ = _client()
    try:
        invalid_sender = client.put("/api/notification-channels/smtp", json={
            "host": "smtp.example.test", "port": 587, "tls_mode": "starttls", "username": None,
            "sender": "not-an-email", "enabled": True,
        })
        assert invalid_sender.status_code == 422

        invalid_recipient = client.post("/api/notification-channels/smtp/test", json={"recipient": "not-an-email"})
        assert invalid_recipient.status_code == 422

        invalid_policy = client.put("/api/notification-policies", json={
            "recipient_groups": {"运维组": ["not-an-email"]},
            "event_groups": {"high_incident": ["运维组"]},
            "enabled_events": {"high_incident": True},
        })
        assert invalid_policy.status_code == 422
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


def test_disabled_smtp_marks_queued_delivery_failed_and_writes_audit(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime.now(timezone.utc)
    with session_factory() as session:
        repository = SMTPNotificationRepository(session)
        repository.save_configuration(
            host="smtp.example.test", port=587, tls_mode="starttls", username="ops", password="smtp-password",
            sender="ops@example.test", reply_to=None, enabled=True,
        )
        delivery_id = repository.enqueue("weekly_report", ["demo@example.test"], "SmartOps 周报", "正文", idempotency_key="disabled-1").delivery_id
        repository.save_configuration(
            host="smtp.example.test", port=587, tls_mode="starttls", username="ops", password=None,
            sender="ops@example.test", reply_to=None, enabled=False,
        )

    process_due_email_deliveries(session_factory, now=now + timedelta(minutes=1))

    with session_factory() as session:
        delivery = session.get(EmailOutboxDelivery, delivery_id)
        assert delivery is not None
        assert delivery.status == "failed"
        assert delivery.last_error_type == "SMTPNotConfigured"
        assert session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "email_delivery_failed")) is not None


def test_admin_can_requeue_a_failed_email_delivery(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    client, session_factory = _client()
    try:
        with session_factory() as session:
            delivery = SMTPNotificationRepository(session).enqueue(
                "weekly_report", ["demo@example.test"], "SmartOps 周报", "正文", idempotency_key="retry-1"
            )
            delivery.status = "failed"
            delivery.attempts = 4
            delivery.last_error_type = "TimeoutError"
            session.commit()
            delivery_id = delivery.delivery_id

        response = client.post(f"/api/notification-deliveries/{delivery_id}/retry")
        assert response.status_code == 200
        assert response.json()["status"] == "pending"
        assert response.json()["attempts"] == 0
        assert response.json()["last_error_type"] is None

        with session_factory() as session:
            assert session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "email_delivery_requeued")) is not None
    finally:
        app.dependency_overrides.clear()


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


def test_policy_events_enqueue_business_email_once_in_the_business_transaction(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        repository = SMTPNotificationRepository(session)
        repository.save_configuration(
            host="smtp.example.test",
            port=587,
            tls_mode="starttls",
            username="ops",
            password="smtp-password",
            sender="ops@example.test",
            reply_to=None,
            enabled=True,
        )
        repository.save_policies(
            {"运维组": ["ops@example.test"], "负责人": ["owner@example.test", "ops@example.test"]},
            {
                "high_incident": ["运维组", "负责人"],
                "pending_approval": ["负责人"],
                "action_result": ["运维组"],
                "weekly_report": ["运维组"],
            },
            {"high_incident": True, "pending_approval": True, "action_result": True, "weekly_report": True},
        )

        incident = Incident(
            incident_id="inc_email",
            title="Web 服务异常",
            severity="high",
            status="open",
            asset_ids=["asset_1"],
            evidence={},
        )
        session.add(incident)
        enqueue_policy_email(
            session,
            "high_incident",
            "SmartOps 高危事件：Web 服务异常",
            "事件 inc_email 等级为高危。",
            idempotency_key="high_incident:inc_email:run_1:new:high",
        )
        enqueue_policy_email(
            session,
            "high_incident",
            "不应重复",
            "不应重复",
            idempotency_key="high_incident:inc_email:run_1:new:high",
        )
        session.commit()

        approvals = ApprovalRepository(session)
        approval = approvals.create(
            "apr_email",
            incident.incident_id,
            ApprovalRequestCreate(
                playbook_id="nginx_reload",
                risk_level="R1",
                channel_id="console",
                approval_group="系统管理员",
                params={},
            ),
        )
        action = ActionRun(
            action_run_id="act_email",
            approval_request_id=approval.approval_request_id,
            status="running",
            stdout=None,
            stderr=None,
            exit_code=None,
        )
        session.add(action)
        session.commit()
        approvals.complete_action_run("act_email", {"status": "success", "steps": []})
        WeeklyReportRepository(session).generate(target_date=datetime(2026, 7, 15).date())

        deliveries = list(session.scalars(select(EmailOutboxDelivery).order_by(EmailOutboxDelivery.event_type)))
        assert [item.event_type for item in deliveries] == [
            "action_result",
            "high_incident",
            "pending_approval",
            "weekly_report",
        ]
        high_incident = next(item for item in deliveries if item.event_type == "high_incident")
        assert high_incident.recipients == ["ops@example.test", "owner@example.test"]
        assert all(item.status == "pending" for item in deliveries)


def test_policy_email_is_skipped_when_smtp_or_event_is_disabled(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY")
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        repository = SMTPNotificationRepository(session)
        repository.save_configuration(
            host="smtp.example.test",
            port=587,
            tls_mode="starttls",
            username=None,
            password=None,
            sender="ops@example.test",
            reply_to=None,
            enabled=False,
        )
        repository.save_policies(
            {"运维组": ["ops@example.test"]},
            {"high_incident": ["运维组"]},
            {"high_incident": True},
        )

        assert enqueue_policy_email(
            session,
            "high_incident",
            "高危事件",
            "正文",
            idempotency_key="disabled-event",
        ) is None
        assert list(session.scalars(select(EmailOutboxDelivery))) == []
