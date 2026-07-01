from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import count
from typing import Any

from aiops_common.approvals import ApprovalTokenService, InMemoryApprovalTokenStore
from aiops_common.license import LicenseClaims, LicensePolicy, LicenseState


CLOUD_SIGNING_SECRET = "dev-cloud-signing-secret"
CENTER_APPROVAL_SECRET = "dev-center-approval-secret"


@dataclass
class CenterState:
    license_claims: LicenseClaims | None = None
    last_heartbeat_at: datetime | None = None
    assets: dict[str, dict[str, Any]] = field(default_factory=dict)
    credentials: dict[str, dict[str, Any]] = field(default_factory=dict)
    collection_jobs: dict[str, dict[str, Any]] = field(default_factory=dict)
    collection_runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    incidents: dict[str, dict[str, Any]] = field(default_factory=dict)
    approval_requests: dict[str, dict[str, Any]] = field(default_factory=dict)
    action_runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    weekly_reports: dict[str, dict[str, Any]] = field(default_factory=dict)
    im_channels: dict[str, dict[str, Any]] = field(default_factory=dict)
    audit_logs: list[dict[str, Any]] = field(default_factory=list)
    _asset_counter: count = field(default_factory=lambda: count(1))
    _approval_counter: count = field(default_factory=lambda: count(1))
    _action_counter: count = field(default_factory=lambda: count(1))
    _collection_job_counter: count = field(default_factory=lambda: count(1))
    _collection_run_counter: count = field(default_factory=lambda: count(1))
    approval_store: InMemoryApprovalTokenStore = field(default_factory=InMemoryApprovalTokenStore)

    def license_state(self) -> LicenseState:
        if self.license_claims is None:
            return LicenseState("unlicensed", "license_missing", frozenset({"read"}))
        return LicensePolicy(now=datetime.now(timezone.utc), heartbeat_timeout=timedelta(hours=24)).evaluate(
            self.license_claims,
            self.last_heartbeat_at,
        )

    def approval_tokens(self) -> ApprovalTokenService:
        return ApprovalTokenService(
            secret=CENTER_APPROVAL_SECRET,
            store=self.approval_store,
            ttl=timedelta(minutes=15),
        )

    def next_asset_id(self) -> str:
        return f"asset_{next(self._asset_counter):06d}"

    def next_approval_id(self) -> str:
        return f"apr_{next(self._approval_counter):06d}"

    def next_action_id(self) -> str:
        return f"act_{next(self._action_counter):06d}"

    def next_collection_job_id(self) -> str:
        return f"job_{next(self._collection_job_counter):06d}"

    def next_collection_run_id(self) -> str:
        return f"run_{next(self._collection_run_counter):06d}"

    def record_audit(self, event_type: str, payload: dict[str, Any]) -> None:
        self.audit_logs.append({"event_type": event_type, "payload": payload, "created_at": datetime.now(timezone.utc).isoformat()})


state = CenterState()

