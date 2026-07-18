from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from center.backend.app.db.session import SessionLocal
from center.backend.app.im.webhook import send_webhook
from center.backend.app.models import (
    IMChannel,
    Incident,
    NotificationOutboxDelivery,
    NotificationOutboxEvent,
)
from center.backend.app.services.audit import record_audit
from center.backend.app.services.im_channels import open_signing_secret, open_webhook_url

try:
    import dramatiq
except ModuleNotFoundError:  # pragma: no cover - local unit tests may omit worker dependencies.
    dramatiq = None


NotificationAdapter = Callable[[str, str, dict[str, str], str | None], None]
MAX_NOTIFICATION_DELIVERY_ATTEMPTS = 4
CLAIMABLE_DELIVERY_STATUSES = ("pending", "queued", "retryable")


class IncidentNotificationDeliveryError(RuntimeError):
    pass


def send_incident_notification(
    delivery_id: str,
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
    adapter: NotificationAdapter = send_webhook,
) -> dict[str, str]:
    with session_factory() as session:
        claimed_delivery_id = session.execute(
            update(NotificationOutboxDelivery)
            .where(
                NotificationOutboxDelivery.delivery_id == delivery_id,
                NotificationOutboxDelivery.status.in_(CLAIMABLE_DELIVERY_STATUSES),
                NotificationOutboxDelivery.attempts < MAX_NOTIFICATION_DELIVERY_ATTEMPTS,
            )
            .values(
                status="sending",
                attempts=NotificationOutboxDelivery.attempts + 1,
                claimed_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
            .returning(NotificationOutboxDelivery.delivery_id)
        ).scalar_one_or_none()
        if claimed_delivery_id is None:
            session.rollback()
            return {"delivery_id": delivery_id, "status": "ignored"}
        session.commit()

        delivery = session.get(NotificationOutboxDelivery, delivery_id)
        event = session.get(NotificationOutboxEvent, delivery.event_id) if delivery is not None else None
        channel = session.get(IMChannel, delivery.channel_id) if delivery is not None else None
        incident = session.get(Incident, event.incident_id) if event is not None else None
        if delivery is None or event is None or channel is None or incident is None or not channel.enabled:
            _finish_delivery_failure(
                session,
                delivery_id,
                error_type="DeliveryTargetUnavailable",
                terminal=True,
                channel=channel,
                incident=incident,
            )
            return {"delivery_id": delivery_id, "status": "failed"}

        try:
            adapter(
                channel.channel_type,
                open_webhook_url(channel.webhook_url_encrypted),
                _incident_message(incident, event.severity, delivery_id),
                open_signing_secret(channel.signing_secret_encrypted),
            )
        except Exception as exc:
            terminal = delivery.attempts >= MAX_NOTIFICATION_DELIVERY_ATTEMPTS
            _finish_delivery_failure(
                session,
                delivery_id,
                error_type=type(exc).__name__,
                terminal=terminal,
                channel=channel,
                incident=incident,
            )
            if terminal:
                return {"delivery_id": delivery_id, "status": "failed"}
            raise IncidentNotificationDeliveryError(
                f"incident notification delivery failed ({type(exc).__name__})"
            ) from None

        delivered_at = datetime.now(timezone.utc)
        session.execute(
            update(NotificationOutboxDelivery)
            .where(
                NotificationOutboxDelivery.delivery_id == delivery_id,
                NotificationOutboxDelivery.status == "sending",
            )
            .values(
                status="delivered",
                delivered_at=delivered_at,
                updated_at=delivered_at,
                last_error_type=None,
            )
        )
        record_audit(
            session,
            "incident_notification_sent",
            {
                "delivery_id": delivery_id,
                "channel_id": channel.channel_id,
                "channel_type": channel.channel_type,
                "incident_id": incident.incident_id,
            },
            source="worker",
            result="success",
            summary="事件通知发送成功",
        )
        session.commit()
        return {"delivery_id": delivery_id, "status": "delivered"}


def execute_incident_notification_message(delivery_id: str) -> dict[str, str]:
    return send_incident_notification(delivery_id)


def enqueue_incident_notification(delivery_id: str) -> None:
    send = getattr(send_incident_notification_task, "send", None)
    if send is None:
        raise RuntimeError("incident notification queue is not configured")
    send(delivery_id)


def _incident_message(incident: Incident, severity: str, delivery_id: str) -> dict[str, str]:
    base_url = os.getenv("SMARTOPS_PUBLIC_BASE_URL", "").rstrip("/")
    return {
        "title": f"SmartOps 事件告警：{incident.title}",
        "risk_level": severity,
        "approval_url": f"{base_url}/incidents/{incident.incident_id}",
        "delivery_id": delivery_id,
    }


def _finish_delivery_failure(
    session: Session,
    delivery_id: str,
    *,
    error_type: str,
    terminal: bool,
    channel: IMChannel | None,
    incident: Incident | None,
) -> None:
    updated_at = datetime.now(timezone.utc)
    session.execute(
        update(NotificationOutboxDelivery)
        .where(
            NotificationOutboxDelivery.delivery_id == delivery_id,
            NotificationOutboxDelivery.status == "sending",
        )
        .values(
            status="failed" if terminal else "retryable",
            last_error_type=error_type,
            updated_at=updated_at,
        )
    )
    record_audit(
        session,
        "incident_notification_failed",
        {
            "delivery_id": delivery_id,
            "channel_id": channel.channel_id if channel is not None else None,
            "channel_type": channel.channel_type if channel is not None else None,
            "incident_id": incident.incident_id if incident is not None else None,
            "error_type": error_type,
        },
        source="worker",
        result="failed",
        summary="事件通知发送失败",
    )
    session.commit()


if dramatiq is not None:
    send_incident_notification_task = dramatiq.actor(
        max_retries=3,
        min_backoff=1_000,
        max_backoff=10_000,
    )(execute_incident_notification_message)
else:
    send_incident_notification_task = execute_incident_notification_message


__all__ = [
    "IncidentNotificationDeliveryError",
    "enqueue_incident_notification",
    "execute_incident_notification_message",
    "send_incident_notification",
    "send_incident_notification_task",
]
