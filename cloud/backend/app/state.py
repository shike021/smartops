from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import count
from typing import Any


CLOUD_SIGNING_SECRET = "dev-cloud-signing-secret"


@dataclass
class CloudState:
    customers: dict[str, dict[str, Any]] = field(default_factory=dict)
    partners: dict[str, dict[str, Any]] = field(default_factory=dict)
    licenses: dict[str, dict[str, Any]] = field(default_factory=dict)
    license_keys: dict[str, str] = field(default_factory=dict)
    installations: dict[str, dict[str, Any]] = field(default_factory=dict)
    heartbeats: list[dict[str, Any]] = field(default_factory=list)
    package_signatures: dict[str, dict[str, Any]] = field(default_factory=dict)
    audit_logs: list[dict[str, Any]] = field(default_factory=list)
    _license_counter: count = field(default_factory=lambda: count(1))
    _installation_counter: count = field(default_factory=lambda: count(1))

    def next_license_id(self) -> str:
        return f"lic_{next(self._license_counter):06d}"

    def next_installation_id(self) -> str:
        return f"inst_{next(self._installation_counter):06d}"

    def record_audit(self, event_type: str, payload: dict[str, Any]) -> None:
        self.audit_logs.append({"event_type": event_type, "payload": payload, "created_at": datetime.now(timezone.utc).isoformat()})


state = CloudState()

