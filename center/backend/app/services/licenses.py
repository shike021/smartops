from __future__ import annotations

import json
from datetime import datetime
from typing import Protocol
from urllib import request
from urllib.error import HTTPError, URLError

from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims

from center.backend.app.models import LicenseStatus, SystemAuditLog
from center.backend.app.schemas import LicenseKeyActivateRequest


class CloudLicenseActivationError(Exception):
    pass


class CloudLicenseActivator(Protocol):
    def activate(self, payload: LicenseKeyActivateRequest) -> str:
        ...


class HTTPCloudLicenseActivator:
    def __init__(self, cloud_url: str, timeout_seconds: int = 15) -> None:
        self.cloud_url = cloud_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def activate(self, payload: LicenseKeyActivateRequest) -> str:
        url = f"{self.cloud_url}/api/cloud/installations/activate"
        body = json.dumps(payload.model_dump()).encode("utf-8")
        http_request = request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with request.urlopen(http_request, timeout=self.timeout_seconds) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise CloudLicenseActivationError(f"cloud activation returned HTTP {exc.code}") from exc
        except URLError as exc:
            raise CloudLicenseActivationError(f"cloud activation failed: {exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise CloudLicenseActivationError("cloud activation returned invalid JSON") from exc

        token = response_payload.get("signed_license_token")
        if not isinstance(token, str) or not token:
            raise CloudLicenseActivationError("cloud activation response missing signed license token")
        return token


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
