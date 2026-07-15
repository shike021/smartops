from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from center.backend.app.collector.runner import CollectionResult, CollectedLogEvent
from center.backend.app.models import CollectionRun, IMChannel, Incident, LogEvent, SystemAuditLog
from center.backend.app.services.incidents import build_incidents_from_log_events


NotificationPublisher = Callable[[str, str], None]
_PENDING_NOTIFICATION_KEY = "pending_incident_notification_ids"
_SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


def persist_collection_result(
    session: Session,
    job_id: str,
    result: CollectionResult,
    *,
    commit: bool = True,
    publish_notification: NotificationPublisher | None = None,
) -> list[Incident]:
    now = datetime.now(timezone.utc)
    run = session.get(CollectionRun, result.collection_run_id)
    if run is None:
        run = CollectionRun(
            run_id=result.collection_run_id,
            job_id=job_id,
            status=result.status,
            started_at=_first_event_timestamp(result.events) or now,
            ended_at=now,
        )
        session.add(run)

    for event in result.events:
        _upsert_log_event(session, event)

    incidents: list[Incident] = []
    for detected_incident in build_incidents_from_log_events(result.events):
        incident, should_notify = _upsert_incident(session, detected_incident, result.collection_run_id)
        incidents.append(incident)
        if should_notify:
            _mark_incident_for_notification(session, incident.incident_id)
    session.add(
        SystemAuditLog(
            event_type="collection_result_persisted",
            payload={
                "collection_run_id": result.collection_run_id,
                "asset_id": result.asset_id,
                "status": result.status,
                "event_count": len(result.events),
                "incident_count": len(incidents),
            },
        )
    )
    if commit and not session.info.get("defer_collection_result_commits"):
        session.commit()
        for incident in incidents:
            session.refresh(incident)
        publish_pending_incident_notifications(session, publish_notification=publish_notification)
    else:
        session.flush()
    return incidents


@contextmanager
def defer_collection_result_commits(session: Session) -> Iterator[None]:
    previous = session.info.get("defer_collection_result_commits")
    session.info["defer_collection_result_commits"] = True
    try:
        yield
    finally:
        if previous is None:
            session.info.pop("defer_collection_result_commits", None)
        else:
            session.info["defer_collection_result_commits"] = previous


def publish_pending_incident_notifications(
    session: Session,
    *,
    publish_notification: NotificationPublisher | None = None,
) -> None:
    pending_incident_ids = list(session.info.get(_PENDING_NOTIFICATION_KEY) or [])
    if not pending_incident_ids:
        return
    channel_ids = list(
        session.scalars(
            select(IMChannel.channel_id).where(IMChannel.enabled.is_(True)).order_by(IMChannel.channel_id)
        )
    )
    publisher = publish_notification or _enqueue_incident_notification
    for incident_id in pending_incident_ids:
        for channel_id in channel_ids:
            publisher(channel_id, incident_id)
    session.info.pop(_PENDING_NOTIFICATION_KEY, None)


def discard_pending_incident_notifications(session: Session) -> None:
    session.info.pop(_PENDING_NOTIFICATION_KEY, None)


def _upsert_log_event(session: Session, event: CollectedLogEvent) -> LogEvent:
    event_id = event.event_id or f"{event.collection_run_id}_{event.source_type}_{event.fingerprint}"
    record = session.get(LogEvent, event_id)
    if record is None:
        record = LogEvent(
            event_id=event_id,
            asset_id=event.asset_id,
            source_type=event.source_type,
            timestamp=event.timestamp,
            severity=event.severity,
            message=event.message,
            fingerprint=event.fingerprint,
            raw_block_path=event.raw_block_path,
        )
        session.add(record)
    else:
        record.timestamp = event.timestamp
        record.severity = event.severity
        record.message = event.message
        record.fingerprint = event.fingerprint
        record.raw_block_path = event.raw_block_path
    return record


def _upsert_incident(session: Session, incident, collection_run_id: str) -> tuple[Incident, bool]:
    event_ids = [event.event_id for event in incident.related_events if event.event_id]
    evidence = {
        "collection_run_id": collection_run_id,
        "rule_id": incident.rule_id,
        "event_ids": event_ids,
        "source_types": sorted({event.source_type for event in incident.related_events}),
        "fingerprints": sorted({getattr(event, "fingerprint", "") for event in incident.related_events if getattr(event, "fingerprint", "")}),
    }
    record = session.get(Incident, incident.incident_id)
    if record is None:
        should_notify = True
        record = Incident(
            incident_id=incident.incident_id,
            title=incident.title,
            severity=incident.severity,
            status=incident.status,
            asset_ids=incident.asset_ids,
            evidence=evidence,
        )
        session.add(record)
    else:
        should_notify = _severity_rank(incident.severity) > _severity_rank(record.severity)
        record.title = incident.title
        record.severity = incident.severity
        record.status = incident.status
        record.asset_ids = incident.asset_ids
        record.evidence = evidence
    return record, should_notify


def _mark_incident_for_notification(session: Session, incident_id: str) -> None:
    pending = session.info.setdefault(_PENDING_NOTIFICATION_KEY, [])
    if incident_id not in pending:
        pending.append(incident_id)


def _severity_rank(severity: str) -> int:
    return _SEVERITY_RANK.get(severity.lower(), -1)


def _enqueue_incident_notification(channel_id: str, incident_id: str) -> None:
    from center.backend.app.worker.notifications import enqueue_incident_notification

    enqueue_incident_notification(channel_id, incident_id)


def _first_event_timestamp(events: list[CollectedLogEvent]) -> datetime | None:
    if not events:
        return None
    first = events[0].timestamp
    if first.tzinfo is None:
        return first.replace(tzinfo=timezone.utc)
    return first
