from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims, LicensePolicy
from center.backend.app.services.licenses import LicenseStatusRepository


class GuardClient:
    def __init__(self, endpoint: str = "unix:///var/run/smartops-guard.sock") -> None:
        self.endpoint = endpoint

    def check_feature(self, license_status: str, feature_name: str) -> bool:
        if license_status == "active":
            return feature_name in {"read", "collection", "weekly_report", "asset_write", "ai_analysis", "playbook_execution"}
        if license_status == "grace":
            return feature_name in {"read", "collection", "weekly_report"}
        return feature_name == "read"

    def check_persisted_feature(self, session: Session, feature_name: str) -> bool:
        record = LicenseStatusRepository(session).latest()
        if record is None or record.status != "active":
            return False
        try:
            claims = LicenseClaims.from_payload(record.token_payload)
        except (KeyError, TypeError, ValueError):
            return False
        last_heartbeat_at = _as_utc(record.last_heartbeat_at)
        license_state = LicensePolicy(
            now=datetime.now(timezone.utc),
            heartbeat_timeout=timedelta(hours=24),
        ).evaluate(claims, last_heartbeat_at)
        return license_state.can(feature_name)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
