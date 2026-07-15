from __future__ import annotations

import os
from collections.abc import Callable

from sqlalchemy.orm import Session, sessionmaker

from center.backend.app.db.session import SessionLocal, engine, initialize_database
from center.backend.app.im.webhook import send_webhook
from center.backend.app.models import IMChannel, Incident, SystemAuditLog
from center.backend.app.services.im_channels import open_signing_secret, open_webhook_url

try:
    import dramatiq
except ModuleNotFoundError:  # pragma: no cover - local unit tests may omit worker dependencies.
    dramatiq = None


NotificationAdapter = Callable[[str, str, dict[str, str], str | None], None]


class IncidentNotificationDeliveryError(RuntimeError):
    pass


def send_incident_notification(
    channel_id: str,
    incident_id: str,
    *,
    session_factory: sessionmaker[Session] = SessionLocal,
    adapter: NotificationAdapter = send_webhook,
) -> dict[str, str]:
    with session_factory() as session:
        channel = session.get(IMChannel, channel_id)
        incident = session.get(Incident, incident_id)
        if channel is None or incident is None or not channel.enabled:
            return {"channel_id": channel_id, "incident_id": incident_id, "status": "ignored"}

        try:
            adapter(
                channel.channel_type,
                open_webhook_url(channel.webhook_url_encrypted),
                _incident_message(incident),
                open_signing_secret(channel.signing_secret_encrypted),
            )
        except Exception as exc:
            session.add(
                SystemAuditLog(
                    event_type="incident_notification_failed",
                    payload={
                        "channel_id": channel.channel_id,
                        "channel_type": channel.channel_type,
                        "incident_id": incident.incident_id,
                        "error_type": type(exc).__name__,
                    },
                )
            )
            session.commit()
            raise IncidentNotificationDeliveryError(
                f"incident notification delivery failed ({type(exc).__name__})"
            ) from None

        session.add(
            SystemAuditLog(
                event_type="incident_notification_sent",
                payload={
                    "channel_id": channel.channel_id,
                    "channel_type": channel.channel_type,
                    "incident_id": incident.incident_id,
                },
            )
        )
        session.commit()
        return {"channel_id": channel_id, "incident_id": incident_id, "status": "sent"}


def execute_incident_notification_message(channel_id: str, incident_id: str) -> dict[str, str]:
    initialize_database(engine)
    return send_incident_notification(channel_id, incident_id)


def enqueue_incident_notification(channel_id: str, incident_id: str) -> None:
    send = getattr(send_incident_notification_task, "send", None)
    if send is None:
        raise RuntimeError("incident notification queue is not configured")
    send(channel_id, incident_id)


def _incident_message(incident: Incident) -> dict[str, str]:
    base_url = os.getenv("SMARTOPS_PUBLIC_BASE_URL", "").rstrip("/")
    return {
        "title": f"SmartOps 事件告警：{incident.title}",
        "risk_level": incident.severity,
        "approval_url": f"{base_url}/incidents/{incident.incident_id}",
    }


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
