from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from aiops_common.crypto import sha256_hex
from center.backend.app.models import (
    IMChannel,
    NotificationOutboxDelivery,
    NotificationOutboxEvent,
)
from center.backend.app.services.audit import record_audit


DeliveryPublisher = Callable[[str], None]
PUBLISHABLE_DELIVERY_STATUSES = ("pending", "retryable")


def create_incident_notification_event(
    session: Session,
    *,
    incident_id: str,
    source_run_id: str,
    event_kind: str,
    severity: str,
) -> list[str]:
    event_id = _stable_id("noe", incident_id, source_run_id, event_kind, severity)
    event = session.get(NotificationOutboxEvent, event_id)
    if event is None:
        session.add(
            NotificationOutboxEvent(
                event_id=event_id,
                incident_id=incident_id,
                source_run_id=source_run_id,
                event_kind=event_kind,
                severity=severity,
            )
        )

    delivery_ids: list[str] = []
    channel_ids = session.scalars(
        select(IMChannel.channel_id).where(IMChannel.enabled.is_(True)).order_by(IMChannel.channel_id)
    )
    for channel_id in channel_ids:
        delivery_id = _stable_id("nod", event_id, channel_id)
        delivery_ids.append(delivery_id)
        if session.get(NotificationOutboxDelivery, delivery_id) is None:
            session.add(
                NotificationOutboxDelivery(
                    delivery_id=delivery_id,
                    event_id=event_id,
                    channel_id=channel_id,
                    status="pending",
                )
            )
    return delivery_ids


def delivery_ids_for_run(session: Session, source_run_id: str) -> list[str]:
    return list(
        session.scalars(
            select(NotificationOutboxDelivery.delivery_id)
            .join(NotificationOutboxEvent, NotificationOutboxEvent.event_id == NotificationOutboxDelivery.event_id)
            .where(NotificationOutboxEvent.source_run_id == source_run_id)
            .order_by(NotificationOutboxDelivery.delivery_id)
        )
    )


def publish_notification_deliveries(
    session: Session,
    delivery_ids: Iterable[str],
    *,
    publish: DeliveryPublisher | None = None,
    include_queued: bool = False,
    now: datetime | None = None,
) -> list[str]:
    publisher = publish or _enqueue_notification_delivery
    publishable_statuses = (*PUBLISHABLE_DELIVERY_STATUSES, "queued") if include_queued else PUBLISHABLE_DELIVERY_STATUSES
    queued_at = now or datetime.now(timezone.utc)
    queued: list[str] = []
    for delivery_id in delivery_ids:
        delivery = session.get(NotificationOutboxDelivery, delivery_id)
        if delivery is None or delivery.status not in publishable_statuses:
            continue
        try:
            publisher(delivery_id)
        except Exception as exc:
            session.rollback()
            _record_enqueue_failure(session, delivery_id, exc)
            continue

        try:
            marked = session.execute(
                update(NotificationOutboxDelivery)
                .where(
                    NotificationOutboxDelivery.delivery_id == delivery_id,
                    NotificationOutboxDelivery.status.in_(publishable_statuses),
                )
                .values(status="queued", updated_at=queued_at, last_error_type=None)
                .returning(NotificationOutboxDelivery.delivery_id)
            ).scalar_one_or_none()
            session.commit()
        except Exception as exc:
            session.rollback()
            _record_enqueue_failure(session, delivery_id, exc)
            continue
        if marked is not None:
            queued.append(delivery_id)
    return queued


def dispatch_notification_outbox(
    session: Session,
    now: datetime,
    publish: DeliveryPublisher,
    *,
    recovery_after_seconds: int = 120,
) -> list[str]:
    now_utc = _as_utc(now)
    cutoff = now_utc - timedelta(seconds=max(60, recovery_after_seconds))
    session.execute(
        update(NotificationOutboxDelivery)
        .where(
            NotificationOutboxDelivery.status == "sending",
            NotificationOutboxDelivery.updated_at <= cutoff,
            NotificationOutboxDelivery.attempts < 4,
        )
        .values(status="retryable", updated_at=now_utc, last_error_type="ClaimExpired")
    )
    session.execute(
        update(NotificationOutboxDelivery)
        .where(
            NotificationOutboxDelivery.status == "sending",
            NotificationOutboxDelivery.updated_at <= cutoff,
            NotificationOutboxDelivery.attempts >= 4,
        )
        .values(status="failed", updated_at=now_utc, last_error_type="ClaimExpired")
    )
    delivery_ids = list(
        session.scalars(
            select(NotificationOutboxDelivery.delivery_id)
            .where(
                or_(
                    NotificationOutboxDelivery.status.in_(PUBLISHABLE_DELIVERY_STATUSES),
                    (
                        (NotificationOutboxDelivery.status == "queued")
                        & (NotificationOutboxDelivery.updated_at <= cutoff)
                    ),
                )
            )
            .order_by(NotificationOutboxDelivery.delivery_id)
        )
    )
    session.commit()
    return publish_notification_deliveries(
        session,
        delivery_ids,
        publish=publish,
        include_queued=True,
        now=now_utc,
    )


def _record_enqueue_failure(session: Session, delivery_id: str, exc: Exception) -> None:
    try:
        delivery = session.get(NotificationOutboxDelivery, delivery_id)
        record_audit(
            session,
            "incident_notification_enqueue_failed",
            {
                "delivery_id": delivery_id,
                "event_id": delivery.event_id if delivery is not None else None,
                "channel_id": delivery.channel_id if delivery is not None else None,
                "error_type": type(exc).__name__,
            },
            source="worker",
            result="failed",
            summary="事件通知入队失败",
        )
        session.commit()
    except Exception:
        session.rollback()


def _enqueue_notification_delivery(delivery_id: str) -> None:
    from center.backend.app.worker.notifications import enqueue_incident_notification

    enqueue_incident_notification(delivery_id)


def _stable_id(prefix: str, *parts: str) -> str:
    return f"{prefix}_{sha256_hex(':'.join(parts))[:60]}"


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = [
    "DeliveryPublisher",
    "create_incident_notification_event",
    "delivery_ids_for_run",
    "dispatch_notification_outbox",
    "publish_notification_deliveries",
]
