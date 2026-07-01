from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class AuditEvent:
    event_type: str
    payload: dict[str, object]
    created_at: str


def make_audit_event(event_type: str, payload: dict[str, object]) -> AuditEvent:
    return AuditEvent(event_type=event_type, payload=payload, created_at=datetime.now(timezone.utc).isoformat())

