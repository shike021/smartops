from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims

from center.backend.app.models import LicenseStatus, SystemAuditLog


class LicenseStatusRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def upsert(self, claims: LicenseClaims, status: str, last_heartbeat_at: datetime | None) -> LicenseStatus:
        record = self.session.get(LicenseStatus, claims.installation_id)
        if record is None:
            record = LicenseStatus(
                installation_id=claims.installation_id,
                license_id=claims.license_id,
                status=status,
                last_heartbeat_at=last_heartbeat_at,
                token_payload=claims.to_payload(),
            )
            self.session.add(record)
        else:
            record.license_id = claims.license_id
            record.status = status
            record.last_heartbeat_at = last_heartbeat_at
            record.token_payload = claims.to_payload()
        self.session.add(
            SystemAuditLog(
                event_type="license_status_updated",
                payload={"license_id": claims.license_id, "installation_id": claims.installation_id, "status": status},
            )
        )
        self.session.commit()
        self.session.refresh(record)
        return record
