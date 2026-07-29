from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from center.backend.app.collector.runner import CollectionResult, CollectedLogEvent
from center.backend.app.models import CollectionRun, Incident, LogEvent
from center.backend.app.services.audit import record_audit
from center.backend.app.services.incidents import build_incidents_from_log_events
from center.backend.app.services.notification_outbox import (
    DeliveryPublisher,
    create_incident_notification_event,
    publish_notification_deliveries,
)
from center.backend.app.services.smtp_notifications import enqueue_policy_email


NotificationPublisher = DeliveryPublisher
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
    delivery_ids: list[str] = []
    for detected_incident in build_incidents_from_log_events(result.events):
        incident, event_kind = _upsert_incident(session, detected_incident, result.collection_run_id)
        incidents.append(incident)
        if event_kind is not None:
            delivery_ids.extend(
                create_incident_notification_event(
                    session,
                    incident_id=incident.incident_id,
                    source_run_id=result.collection_run_id,
                    event_kind=event_kind,
                    severity=incident.severity,
                )
            )
            if incident.severity.lower() in {"high", "critical"}:
                severity_label = "严重" if incident.severity.lower() == "critical" else "高危"
                enqueue_policy_email(
                    session,
                    "high_incident",
                    f"SmartOps {severity_label}事件：{incident.title}",
                    f"巡检发现{severity_label}事件 {incident.incident_id}，关联资产：{', '.join(incident.asset_ids or []) or '未识别'}。请登录本地中心查看分析与处置建议。",
                    idempotency_key=f"high_incident:{incident.incident_id}:{result.collection_run_id}:{event_kind}:{incident.severity}",
                )
    record_audit(
        session,
        "collection_result_persisted",
        {
            "run_id": result.collection_run_id,
            "asset_id": result.asset_id,
            "status": result.status,
            "event_count": len(result.events),
            "incident_count": len(incidents),
        },
        source="worker",
        result="success" if result.status == "success" else "failed",
    )
    if commit and not session.info.get("defer_collection_result_commits"):
        session.commit()
        for incident in incidents:
            session.refresh(incident)
        publish_notification_deliveries(session, delivery_ids, publish=publish_notification)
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


def _upsert_log_event(session: Session, event: CollectedLogEvent) -> LogEvent:
    event_id = event.event_id or f"{event.collection_run_id}_{event.source_type}_{event.fingerprint}"
    record = session.get(LogEvent, event_id)
    if record is None:
        record = LogEvent(
            event_id=event_id,
            collection_run_id=event.collection_run_id,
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
        record.collection_run_id = event.collection_run_id
        record.timestamp = event.timestamp
        record.severity = event.severity
        record.message = event.message
        record.fingerprint = event.fingerprint
        record.raw_block_path = event.raw_block_path
    return record


def _upsert_incident(session: Session, incident, collection_run_id: str) -> tuple[Incident, str | None]:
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
        event_kind = "new"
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
        event_kind = (
            "severity_upgrade"
            if _severity_rank(incident.severity) > _severity_rank(record.severity)
            else None
        )
        record.title = incident.title
        record.severity = incident.severity
        record.status = incident.status
        if incident.status == "resolved" and record.resolved_at is None:
            record.resolved_at = datetime.now(timezone.utc)
        record.asset_ids = incident.asset_ids
        record.evidence = evidence
    return record, event_kind


def _severity_rank(severity: str) -> int:
    return _SEVERITY_RANK.get(severity.lower(), -1)


def _first_event_timestamp(events: list[CollectedLogEvent]) -> datetime | None:
    if not events:
        return None
    first = events[0].timestamp
    if first.tzinfo is None:
        return first.replace(tzinfo=timezone.utc)
    return first
