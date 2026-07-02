from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from center.backend.app.collector.runner import CollectionResult, CollectedLogEvent
from center.backend.app.models import CollectionRun, Incident, LogEvent, SystemAuditLog
from center.backend.app.services.incidents import build_incidents_from_log_events


def persist_collection_result(session: Session, job_id: str, result: CollectionResult) -> list[Incident]:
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
    else:
        run.status = result.status
        run.ended_at = now

    for event in result.events:
        _upsert_log_event(session, event)

    incidents = [_upsert_incident(session, incident, result.collection_run_id) for incident in build_incidents_from_log_events(result.events)]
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
    session.commit()
    for incident in incidents:
        session.refresh(incident)
    return incidents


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


def _upsert_incident(session: Session, incident, collection_run_id: str) -> Incident:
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
        record.title = incident.title
        record.severity = incident.severity
        record.status = incident.status
        record.asset_ids = incident.asset_ids
        record.evidence = evidence
    return record


def _first_event_timestamp(events: list[CollectedLogEvent]) -> datetime | None:
    if not events:
        return None
    first = events[0].timestamp
    if first.tzinfo is None:
        return first.replace(tzinfo=timezone.utc)
    return first
