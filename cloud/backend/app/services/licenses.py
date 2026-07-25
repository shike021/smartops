from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aiops_common.crypto import sha256_hex

from cloud.backend.app.models import CloudAuditLog, Installation, InstallationHeartbeat, License
from cloud.backend.app.schemas import InstallationActivate, InstallationHeartbeat as InstallationHeartbeatPayload
from cloud.backend.app.schemas import LicenseCreate


class LicenseRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, payload: LicenseCreate) -> tuple[License, str]:
        license_id = self._next_license_id()
        license_key = f"sk_{license_id}"
        now = datetime.now(timezone.utc)
        license_record = License(
            license_id=license_id,
            license_key_hash=sha256_hex(license_key),
            customer_id=payload.customer_id,
            partner_id=payload.partner_id,
            max_assets=payload.max_assets,
            enabled_features=payload.enabled_features,
            allowed_modes=payload.allowed_modes,
            status="active",
            issued_at=now,
            expires_at=now + timedelta(days=payload.expires_in_days),
            grace_period_days=7,
        )
        self.session.add(license_record)
        self.record_audit("license_created", {"license_id": license_id, "customer_id": payload.customer_id})
        self.session.commit()
        self.session.refresh(license_record)
        return license_record, license_key

    def list(self) -> list[License]:
        return list(self.session.scalars(select(License).order_by(License.issued_at, License.license_id)))

    def get_by_key(self, license_key: str) -> License | None:
        return self.session.scalar(select(License).where(License.license_key_hash == sha256_hex(license_key)))

    def count(self) -> int:
        return int(self.session.scalar(select(func.count()).select_from(License)) or 0)

    def record_audit(self, event_type: str, payload: dict[str, object]) -> None:
        self.session.add(CloudAuditLog(event_type=event_type, payload=payload))

    def _next_license_id(self) -> str:
        return _next_identifier("lic_", self.session.scalars(select(License.license_id)))


class InstallationRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def activate(self, license_record: License, payload: InstallationActivate) -> Installation:
        installation = Installation(
            installation_id=self._next_installation_id(),
            license_id=license_record.license_id,
            customer_id=license_record.customer_id,
            partner_id=license_record.partner_id,
            machine_fingerprint_hash=payload.machine_fingerprint_hash,
            center_version=payload.center_version,
            asset_count=payload.asset_count,
            enabled_features=license_record.enabled_features or [],
            first_activated_at=datetime.now(timezone.utc),
            last_heartbeat_at=None,
            heartbeat_status="activated",
            license_status=license_record.status,
        )
        self.session.add(installation)
        self.record_audit(
            "installation_activated",
            {"installation_id": installation.installation_id, "license_id": license_record.license_id},
        )
        self.session.commit()
        self.session.refresh(installation)
        return installation

    def heartbeat(self, installation_id: str, payload: InstallationHeartbeatPayload) -> Installation | None:
        installation = self.get(installation_id)
        if installation is None:
            return None
        now = datetime.now(timezone.utc)
        installation.last_heartbeat_at = now
        installation.heartbeat_status = "active"
        installation.asset_count = payload.asset_count
        installation.center_version = payload.center_version
        installation.enabled_features = payload.enabled_features
        self.session.add(
            InstallationHeartbeat(
                installation_id=installation_id,
                asset_count=payload.asset_count,
                center_version=payload.center_version,
                enabled_features=payload.enabled_features,
                created_at=now,
            )
        )
        self.record_audit("installation_heartbeat", {"installation_id": installation_id, "asset_count": payload.asset_count})
        self.session.commit()
        self.session.refresh(installation)
        return installation

    def list(self) -> list[Installation]:
        return list(self.session.scalars(select(Installation).order_by(Installation.first_activated_at, Installation.installation_id)))

    def get(self, installation_id: str) -> Installation | None:
        return self.session.get(Installation, installation_id)

    def count(self) -> int:
        return int(self.session.scalar(select(func.count()).select_from(Installation)) or 0)

    def active_count(self) -> int:
        return int(
            self.session.scalar(select(func.count()).select_from(Installation).where(Installation.heartbeat_status == "active")) or 0
        )

    def heartbeat_count(self) -> int:
        return int(self.session.scalar(select(func.count()).select_from(InstallationHeartbeat)) or 0)

    def record_audit(self, event_type: str, payload: dict[str, object]) -> None:
        self.session.add(CloudAuditLog(event_type=event_type, payload=payload))

    def _next_installation_id(self) -> str:
        return _next_identifier("inst_", self.session.scalars(select(Installation.installation_id)))


def _next_identifier(prefix: str, identifiers: Iterable[str]) -> str:
    highest = 0
    for identifier in identifiers:
        suffix = identifier.removeprefix(prefix)
        if identifier.startswith(prefix) and suffix.isdigit():
            highest = max(highest, int(suffix))
    return f"{prefix}{highest + 1:06d}"


def license_to_dict(license_record: License, license_key: str | None = None) -> dict[str, object]:
    result: dict[str, object] = {
        "license_id": license_record.license_id,
        "customer_id": license_record.customer_id,
        "partner_id": license_record.partner_id,
        "max_assets": license_record.max_assets,
        "enabled_features": license_record.enabled_features or [],
        "allowed_modes": license_record.allowed_modes or [],
        "issued_at": _iso(_as_utc(license_record.issued_at)),
        "expires_at": _iso(_as_utc(license_record.expires_at)),
        "status": license_record.status,
        "grace_period_days": license_record.grace_period_days,
    }
    if license_key is not None:
        result["license_key"] = license_key
    return result


def installation_to_dict(installation: Installation) -> dict[str, object]:
    return {
        "installation_id": installation.installation_id,
        "license_id": installation.license_id,
        "customer_id": installation.customer_id,
        "partner_id": installation.partner_id,
        "machine_fingerprint_hash": installation.machine_fingerprint_hash,
        "center_version": installation.center_version,
        "asset_count": installation.asset_count,
        "enabled_features": installation.enabled_features or [],
        "first_activated_at": _iso(_as_utc(installation.first_activated_at)),
        "last_heartbeat_at": _iso(_as_utc(installation.last_heartbeat_at)),
        "heartbeat_status": installation.heartbeat_status,
        "license_status": installation.license_status,
    }


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
