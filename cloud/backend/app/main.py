from __future__ import annotations

from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims, sign_license_token

from cloud.backend.app.db.session import get_session
from cloud.backend.app.schemas import InstallationActivate, InstallationHeartbeat, LicenseCreate
from cloud.backend.app.services.licenses import InstallationRepository, LicenseRepository, installation_to_dict, license_to_dict
from cloud.backend.app.state import CLOUD_SIGNING_SECRET


app = FastAPI(title="SmartOps Cloud", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "cloud"}


@app.post("/api/cloud/licenses", status_code=status.HTTP_201_CREATED)
def create_license(payload: LicenseCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    license_record, license_key = LicenseRepository(session).create(payload)
    return license_to_dict(license_record, license_key=license_key)


@app.get("/api/cloud/licenses")
def list_licenses(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [license_to_dict(item) for item in LicenseRepository(session).list()]}


@app.post("/api/cloud/installations/activate")
def activate_installation(payload: InstallationActivate, session: Session = Depends(get_session)) -> dict[str, object]:
    license_record = LicenseRepository(session).get_by_key(payload.license_key)
    if license_record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="license key not found")
    if license_record.status != "active":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="license is not active")
    if payload.asset_count > int(license_record.max_assets):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="asset count exceeds license limit")

    installation = InstallationRepository(session).activate(license_record, payload)
    claims = LicenseClaims(
        license_id=license_record.license_id,
        customer_id=license_record.customer_id,
        partner_id=license_record.partner_id,
        installation_id=installation.installation_id,
        max_assets=int(license_record.max_assets),
        enabled_features=list(license_record.enabled_features or []),
        allowed_modes=list(license_record.allowed_modes or []),
        issued_at=_as_utc(license_record.issued_at),
        expires_at=_as_utc(license_record.expires_at),
        grace_period_days=int(license_record.grace_period_days),
    )
    token = sign_license_token(claims, secret=CLOUD_SIGNING_SECRET)
    return {**installation_to_dict(installation), "signed_license_token": token, "max_assets": claims.max_assets}


@app.post("/api/cloud/installations/{installation_id}/heartbeat")
def heartbeat(installation_id: str, payload: InstallationHeartbeat, session: Session = Depends(get_session)) -> dict[str, object]:
    installation = InstallationRepository(session).heartbeat(installation_id, payload)
    if installation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="installation not found")
    return {
        "installation_id": installation_id,
        "heartbeat_status": installation.heartbeat_status,
        "last_heartbeat_at": installation_to_dict(installation)["last_heartbeat_at"],
    }


@app.get("/api/cloud/installations")
def list_installations(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [installation_to_dict(item) for item in InstallationRepository(session).list()]}


@app.get("/api/cloud/dashboard")
def dashboard(session: Session = Depends(get_session)) -> dict[str, int]:
    license_repository = LicenseRepository(session)
    installation_repository = InstallationRepository(session)
    return {
        "license_count": license_repository.count(),
        "installation_count": installation_repository.count(),
        "active_installation_count": installation_repository.active_count(),
        "heartbeat_count": installation_repository.heartbeat_count(),
    }


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
