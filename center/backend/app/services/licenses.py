from __future__ import annotations

import json
from datetime import datetime
from typing import Protocol
from urllib import request
from urllib.error import HTTPError, URLError

from sqlalchemy.orm import Session
from sqlalchemy import select

from aiops_common.license import LicenseClaims

from center.backend.app.models import LicenseStatus
from center.backend.app.schemas import LicenseKeyActivateRequest
from center.backend.app.services.audit import record_audit
from center.backend.app.services.credentials import decrypt_secret_ref, encrypt_secret_ref


class CloudLicenseActivationError(Exception):
    def __init__(self, detail: str, status_code: int = 502) -> None:
        super().__init__(detail)
        self.status_code = status_code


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
            detail = f"cloud activation returned HTTP {exc.code}"
            try:
                error_payload = json.loads(exc.read().decode("utf-8"))
                upstream_detail = error_payload.get("detail")
                if isinstance(upstream_detail, str) and upstream_detail:
                    detail = upstream_detail
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
            raise CloudLicenseActivationError(detail, status_code=exc.code) from exc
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

    def upsert(
        self,
        claims: LicenseClaims,
        status: str,
        last_heartbeat_at: datetime | None,
        signed_license_token: str | None = None,
    ) -> LicenseStatus:
        record = self.session.get(LicenseStatus, claims.installation_id)
        if record is None:
            record = LicenseStatus(
                installation_id=claims.installation_id,
                license_id=claims.license_id,
                status=status,
                last_heartbeat_at=last_heartbeat_at,
                token_payload=claims.to_payload(),
                encrypted_license_token=encrypt_secret_ref(signed_license_token) if signed_license_token else None,
            )
            self.session.add(record)
        else:
            record.license_id = claims.license_id
            record.status = status
            record.last_heartbeat_at = last_heartbeat_at
            record.token_payload = claims.to_payload()
            if signed_license_token:
                record.encrypted_license_token = encrypt_secret_ref(signed_license_token)
        record_audit(
            self.session,
            "license_status_updated",
            {"license_id": claims.license_id, "installation_id": claims.installation_id, "status": status},
            object_type="license",
            object_id=claims.license_id,
        )
        self.session.commit()
        self.session.refresh(record)
        return record

    def get_signed_license_token(self, installation_id: str) -> str | None:
        record = self.session.get(LicenseStatus, installation_id)
        if record is None or not record.encrypted_license_token:
            return None
        return decrypt_secret_ref(record.encrypted_license_token)

    def latest(self) -> LicenseStatus | None:
        return self.session.scalar(select(LicenseStatus).order_by(LicenseStatus.last_heartbeat_at.desc().nullslast()))
