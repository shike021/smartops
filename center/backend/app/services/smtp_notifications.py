from __future__ import annotations

import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from aiops_common.secret_envelope import open_secret, seal_secret
from center.backend.app.models import EmailOutboxDelivery, NotificationPolicyConfiguration, SMTPConfiguration
from center.backend.app.services.audit import record_audit


class SMTPNotificationError(Exception):
    def __init__(self, detail: str, status_code: int = 422) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


class SMTPNotificationRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_configuration(self) -> SMTPConfiguration | None:
        return self.session.get(SMTPConfiguration, 1)

    def save_configuration(self, **values) -> SMTPConfiguration:
        config = self.get_configuration()
        password = values.pop("password", None)
        if config is None:
            if values.get("username") and not password:
                raise SMTPNotificationError("首次配置 SMTP 账号时必须填写密码")
            config = SMTPConfiguration(config_id=1, **values)
            self.session.add(config)
        else:
            username_changed = values.get("username") != config.username
            if username_changed and values.get("username") and not password:
                raise SMTPNotificationError("更换 SMTP 登录账号时必须重新填写密码")
            for key, value in values.items():
                setattr(config, key, value)
            if username_changed and not values.get("username"):
                config.encrypted_password = None
        if password is not None:
            if not password:
                raise SMTPNotificationError("SMTP 密码不能为空")
            config.encrypted_password = seal_secret(password)
        config.updated_at = datetime.utcnow()
        record_audit(self.session, "smtp_configuration_updated", {"enabled": config.enabled, "tls_mode": config.tls_mode}, action="smtp.update", object_type="smtp_configuration", object_id="1", summary="更新 SMTP 配置")
        self.session.commit()
        self.session.refresh(config)
        return config

    def requeue_failed_delivery(self, delivery_id: str) -> EmailOutboxDelivery:
        delivery = self.session.get(EmailOutboxDelivery, delivery_id)
        if delivery is None:
            raise SMTPNotificationError("邮件发送记录不存在", 404)
        if delivery.status != "failed":
            raise SMTPNotificationError("只有发送失败的邮件可以重新发送", 409)
        current = datetime.now(timezone.utc)
        delivery.status = "pending"
        delivery.attempts = 0
        delivery.last_error_type = None
        delivery.next_attempt_at = current
        delivery.updated_at = current
        delivery.delivered_at = None
        record_audit(
            self.session,
            "email_delivery_requeued",
            {"delivery_id": delivery.delivery_id, "event_type": delivery.event_type},
            action="email.retry",
            object_type="email_delivery",
            object_id=delivery.delivery_id,
            result="success",
            summary="邮件已重新进入发送队列",
        )
        self.session.commit()
        self.session.refresh(delivery)
        return delivery

    def enqueue(self, event_type: str, recipients: list[str], subject: str, body_text: str, *, body_html: str | None = None, idempotency_key: str) -> EmailOutboxDelivery:
        delivery = self.enqueue_in_transaction(
            event_type,
            recipients,
            subject,
            body_text,
            body_html=body_html,
            idempotency_key=idempotency_key,
        )
        self.session.commit()
        self.session.refresh(delivery)
        return delivery

    def enqueue_in_transaction(self, event_type: str, recipients: list[str], subject: str, body_text: str, *, body_html: str | None = None, idempotency_key: str) -> EmailOutboxDelivery:
        pending = next(
            (
                item
                for item in self.session.new
                if isinstance(item, EmailOutboxDelivery) and item.idempotency_key == idempotency_key
            ),
            None,
        )
        if pending is not None:
            return pending
        existing = self.session.scalar(select(EmailOutboxDelivery).where(EmailOutboxDelivery.idempotency_key == idempotency_key))
        if existing is not None:
            return existing
        if not recipients:
            raise SMTPNotificationError("邮件收件人不能为空")
        now = datetime.now(timezone.utc)
        delivery = EmailOutboxDelivery(delivery_id=f"email_{uuid4().hex}", event_type=event_type, recipients=recipients, subject=subject, body_text=body_text, body_html=body_html, idempotency_key=idempotency_key, status="pending", next_attempt_at=now, created_at=now, updated_at=now)
        self.session.add(delivery)
        record_audit(self.session, "email_delivery_enqueued", {"delivery_id": delivery.delivery_id, "event_type": event_type, "recipient_count": len(recipients)}, source="system", action="email.enqueue", object_type="email_delivery", object_id=delivery.delivery_id, summary="邮件已进入发送队列")
        return delivery

    def get_policies(self) -> NotificationPolicyConfiguration | None:
        return self.session.get(NotificationPolicyConfiguration, 1)

    def save_policies(self, recipient_groups: dict[str, list[str]], event_groups: dict[str, list[str]], enabled_events: dict[str, bool]) -> NotificationPolicyConfiguration:
        allowed_events = {"high_incident", "pending_approval", "action_result", "weekly_report"}
        if set(event_groups) - allowed_events or set(enabled_events) - allowed_events:
            raise SMTPNotificationError("通知事件类型无效")
        missing_groups = {group for groups in event_groups.values() for group in groups if group not in recipient_groups}
        if missing_groups:
            raise SMTPNotificationError(f"通知收件组不存在：{sorted(missing_groups)[0]}")
        if any(not name.strip() or not recipients for name, recipients in recipient_groups.items()):
            raise SMTPNotificationError("收件组名称和地址不能为空")
        config = self.get_policies() or NotificationPolicyConfiguration(config_id=1)
        config.recipient_groups = recipient_groups
        config.event_groups = event_groups
        config.enabled_events = enabled_events
        config.updated_at = datetime.utcnow()
        self.session.add(config)
        record_audit(self.session, "notification_policies_updated", {"recipient_group_count": len(recipient_groups), "enabled_event_count": sum(enabled_events.values())}, action="notification_policy.update", object_type="notification_policy", object_id="1", summary="更新邮件通知策略")
        self.session.commit()
        self.session.refresh(config)
        return config


def smtp_configuration_to_dict(config: SMTPConfiguration | None) -> dict[str, object]:
    if config is None:
        return {"configured": False, "host": "", "port": 587, "tls_mode": "starttls", "username": None, "sender": "", "reply_to": None, "enabled": False, "password_configured": False}
    return {"configured": True, "host": config.host, "port": config.port, "tls_mode": config.tls_mode, "username": config.username, "sender": config.sender, "reply_to": config.reply_to, "enabled": config.enabled, "password_configured": bool(config.encrypted_password)}


def policies_to_dict(config: NotificationPolicyConfiguration | None) -> dict[str, object]:
    if config is None:
        return {"recipient_groups": {}, "event_groups": {}, "enabled_events": {}}
    return {"recipient_groups": config.recipient_groups or {}, "event_groups": config.event_groups or {}, "enabled_events": config.enabled_events or {}}


def enqueue_policy_email(
    session: Session,
    event_type: str,
    subject: str,
    body_text: str,
    *,
    idempotency_key: str,
    body_html: str | None = None,
) -> EmailOutboxDelivery | None:
    repository = SMTPNotificationRepository(session)
    smtp_config = repository.get_configuration()
    policy = repository.get_policies()
    if smtp_config is None or not smtp_config.enabled or policy is None:
        return None
    if not (policy.enabled_events or {}).get(event_type, False):
        return None

    group_names = (policy.event_groups or {}).get(event_type, [])
    recipient_groups = policy.recipient_groups or {}
    recipients: list[str] = []
    seen: set[str] = set()
    for group_name in group_names:
        for recipient in recipient_groups.get(group_name, []):
            normalized = str(recipient).strip()
            if normalized and normalized not in seen:
                seen.add(normalized)
                recipients.append(normalized)
    if not recipients:
        return None
    return repository.enqueue_in_transaction(
        event_type,
        recipients,
        subject,
        body_text,
        body_html=body_html,
        idempotency_key=idempotency_key,
    )


def delivery_to_dict(delivery: EmailOutboxDelivery) -> dict[str, object]:
    return {"delivery_id": delivery.delivery_id, "event_type": delivery.event_type, "recipient_count": len(delivery.recipients or []), "subject": delivery.subject, "status": delivery.status, "attempts": delivery.attempts, "last_error_type": delivery.last_error_type, "created_at": delivery.created_at.isoformat(), "updated_at": delivery.updated_at.isoformat(), "delivered_at": delivery.delivered_at.isoformat() if delivery.delivered_at else None}


def smtp_password(config: SMTPConfiguration) -> str | None:
    return open_secret(config.encrypted_password) if config.encrypted_password else None


def test_smtp_configuration(config: SMTPConfiguration, password: str | None, recipient: str | None = None) -> None:
    message = None
    if recipient:
        message = EmailMessage()
        message["Subject"] = "SmartOps SMTP 测试邮件"
        message["From"] = config.sender
        message["To"] = recipient
        message.set_content("SmartOps 本地中心 SMTP 配置测试成功。")
    _smtp_session(config, password, message)


def send_smtp_delivery(config: SMTPConfiguration, password: str | None, delivery: EmailOutboxDelivery) -> None:
    message = EmailMessage()
    message["Subject"] = delivery.subject
    message["From"] = config.sender
    message["To"] = ", ".join(delivery.recipients)
    if config.reply_to:
        message["Reply-To"] = config.reply_to
    message.set_content(delivery.body_text)
    if delivery.body_html:
        message.add_alternative(delivery.body_html, subtype="html")
    _smtp_session(config, password, message)


def _smtp_session(config: SMTPConfiguration, password: str | None, message: EmailMessage | None) -> None:
    client_class = smtplib.SMTP_SSL if config.tls_mode == "smtps" else smtplib.SMTP
    with client_class(config.host, config.port, timeout=15, context=ssl.create_default_context() if config.tls_mode == "smtps" else None) if config.tls_mode == "smtps" else client_class(config.host, config.port, timeout=15) as client:
        client.ehlo()
        if config.tls_mode == "starttls":
            client.starttls(context=ssl.create_default_context())
            client.ehlo()
        if config.username:
            client.login(config.username, password or "")
        if message is not None:
            client.send_message(message)


def process_due_email_deliveries(session_factory: sessionmaker[Session], *, adapter=send_smtp_delivery, now: datetime | None = None) -> int:
    current = now or datetime.now(timezone.utc)
    sent = 0
    with session_factory() as session:
        due_ids = list(session.scalars(select(EmailOutboxDelivery.delivery_id).where(EmailOutboxDelivery.status.in_(("pending", "retryable")), EmailOutboxDelivery.next_attempt_at <= current).order_by(EmailOutboxDelivery.created_at).limit(100)))
    for delivery_id in due_ids:
        with session_factory() as session:
            claimed = session.execute(update(EmailOutboxDelivery).where(EmailOutboxDelivery.delivery_id == delivery_id, EmailOutboxDelivery.status.in_(("pending", "retryable"))).values(status="sending", updated_at=current))
            if claimed.rowcount != 1:
                session.rollback()
                continue
            session.commit()
            delivery = session.get(EmailOutboxDelivery, delivery_id)
            config = session.get(SMTPConfiguration, 1)
            if delivery is None or config is None or not config.enabled:
                if delivery is not None:
                    delivery.status = "failed"
                    delivery.last_error_type = "SMTPNotConfigured"
                    delivery.updated_at = current
                    record_audit(
                        session,
                        "email_delivery_failed",
                        {"delivery_id": delivery_id, "error_type": "SMTPNotConfigured", "attempt_count": delivery.attempts},
                        source="worker",
                        action="email.send",
                        object_type="email_delivery",
                        object_id=delivery_id,
                        result="failed",
                        summary="邮件发送失败：SMTP 未启用或未配置",
                    )
                    session.commit()
                continue
            try:
                adapter(config, smtp_password(config), delivery)
                delivery.attempts += 1
                delivery.status = "delivered"
                delivery.delivered_at = current
                delivery.updated_at = current
                record_audit(session, "email_delivery_sent", {"delivery_id": delivery_id, "event_type": delivery.event_type, "recipient_count": len(delivery.recipients)}, source="worker", result="success", summary="邮件发送成功")
                sent += 1
            except Exception as exc:
                delivery.attempts += 1
                delivery.last_error_type = type(exc).__name__
                delivery.updated_at = current
                delivery.status = "failed" if delivery.attempts >= 4 else "retryable"
                delivery.next_attempt_at = current + timedelta(minutes=2 ** (delivery.attempts - 1))
                record_audit(session, "email_delivery_failed", {"delivery_id": delivery_id, "error_type": type(exc).__name__, "attempt_count": delivery.attempts}, source="worker", result="failed", summary="邮件发送失败")
            session.commit()
    return sent
