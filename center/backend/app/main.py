from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from aiops_common.approvals import ApprovalTokenError
from aiops_common.license import LicenseTokenError, verify_license_token

from center.backend.app.collector.templates import default_collection_templates
from center.backend.app.db.session import get_session
from center.backend.app.schemas import (
    AIAnalyzeRequest,
    ApprovalRequestCreate,
    AssetCreate,
    CollectionJobCreate,
    CredentialCreate,
    LicenseActivateRequest,
    LicenseStatusResponse,
    PublicApprovalDecision,
)
from center.backend.app.services.assets import AssetRepository, asset_to_dict
from center.backend.app.services.collection_jobs import (
    CollectionJobRepository,
    CollectionRunRepository,
    collection_job_to_dict,
    collection_run_to_dict,
)
from center.backend.app.services.credentials import CredentialRepository, credential_to_dict
from center.backend.app.services.incidents import (
    ApprovalRepository,
    IncidentRepository,
    action_run_to_dict,
    approval_to_dict,
    incident_to_dict,
)
from center.backend.app.services.licenses import LicenseStatusRepository
from center.backend.app.state import CLOUD_SIGNING_SECRET, state


app = FastAPI(title="SmartOps Center", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "center"}


@app.post("/api/license/activate", response_model=LicenseStatusResponse)
def activate_license(payload: LicenseActivateRequest, session: Session = Depends(get_session)) -> LicenseStatusResponse:
    try:
        claims = verify_license_token(payload.signed_license_token, secret=CLOUD_SIGNING_SECRET)
    except LicenseTokenError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    state.license_claims = claims
    state.last_heartbeat_at = datetime.now(timezone.utc)
    LicenseStatusRepository(session).upsert(claims, "active", state.last_heartbeat_at)
    state.record_audit("license_activated", {"license_id": claims.license_id, "installation_id": claims.installation_id})
    return _license_status_response()


@app.post("/api/license/heartbeat", response_model=LicenseStatusResponse)
def heartbeat(session: Session = Depends(get_session)) -> LicenseStatusResponse:
    if state.license_claims is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="license missing")
    state.last_heartbeat_at = datetime.now(timezone.utc)
    LicenseStatusRepository(session).upsert(state.license_claims, "active", state.last_heartbeat_at)
    state.record_audit("license_heartbeat", {"installation_id": state.license_claims.installation_id})
    return _license_status_response()


@app.get("/api/license/status", response_model=LicenseStatusResponse)
def license_status() -> LicenseStatusResponse:
    return _license_status_response()


@app.get("/api/assets")
def list_assets(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [asset_to_dict(asset) for asset in AssetRepository(session).list()]}


@app.post("/api/assets", status_code=status.HTTP_201_CREATED)
def create_asset(payload: AssetCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    _require_capability("asset_write")
    repository = AssetRepository(session)
    if state.license_claims and repository.count() >= state.license_claims.max_assets:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="asset limit exceeded")
    asset = repository.create(payload)
    state.record_audit("asset_created", {"asset_id": asset.asset_id})
    return asset_to_dict(asset)


@app.get("/api/assets/{asset_id}")
def get_asset(asset_id: str, session: Session = Depends(get_session)) -> dict[str, object]:
    asset = AssetRepository(session).get(asset_id)
    if asset is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="asset not found")
    return asset_to_dict(asset)


@app.post("/api/assets/{asset_id}/test-ssh")
def test_ssh(asset_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    if AssetRepository(session).get(asset_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="asset not found")
    return {"asset_id": asset_id, "ssh_status": "not_configured", "message": "SSH execution adapter is ready for integration"}


@app.get("/api/credentials")
def list_credentials(session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    return {"items": [credential_to_dict(item) for item in CredentialRepository(session).list()]}


@app.post("/api/credentials", status_code=status.HTTP_201_CREATED)
def create_credential(payload: CredentialCreate, session: Session = Depends(get_session)) -> dict[str, Any]:
    return credential_to_dict(CredentialRepository(session).create(payload))


@app.get("/api/collection/jobs")
def list_collection_jobs(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [collection_job_to_dict(job) for job in CollectionJobRepository(session).list()]}


@app.get("/api/collection/templates")
def list_collection_templates() -> dict[str, list[dict[str, object]]]:
    return {"items": default_collection_templates()}


@app.post("/api/collection/jobs", status_code=status.HTTP_201_CREATED)
def create_collection_job(payload: CollectionJobCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    _require_capability("collection")
    repository = CollectionJobRepository(session)
    missing_assets = repository.missing_asset_ids(payload.asset_ids)
    if missing_assets:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"unknown assets: {', '.join(missing_assets)}")
    return collection_job_to_dict(repository.create(payload))


@app.post("/api/collection/jobs/{job_id}/run", status_code=status.HTTP_202_ACCEPTED)
def run_collection_job(job_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    _require_capability("collection")
    job = CollectionJobRepository(session).get(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="collection job not found")
    return collection_run_to_dict(CollectionRunRepository(session).create_queued(job.job_id))


@app.get("/api/incidents")
def list_incidents(session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    return {"items": [incident_to_dict(item) for item in IncidentRepository(session).list()]}


@app.get("/api/incidents/{incident_id}")
def get_incident(incident_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    incident = IncidentRepository(session).get(incident_id)
    if incident is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="incident not found")
    return incident_to_dict(incident)


@app.post("/api/incidents/{incident_id}/analyze")
def analyze_incident(incident_id: str, payload: AIAnalyzeRequest, session: Session = Depends(get_session)) -> dict[str, Any]:
    _require_capability("ai_analysis")
    return IncidentRepository(session).create_mock_analysis(incident_id, payload.data_policy)


@app.post("/api/incidents/{incident_id}/approval-requests", status_code=status.HTTP_201_CREATED)
def create_approval_request(
    incident_id: str,
    payload: ApprovalRequestCreate,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    _require_capability("playbook_execution")
    repository = ApprovalRepository(session)
    approval_id = repository.next_approval_id()
    token = state.approval_tokens().issue(
        approval_request_id=approval_id,
        action="approve",
        risk_level=payload.risk_level,
        channel_id=payload.channel_id,
        approval_group=payload.approval_group,
    )
    approval = repository.create(approval_id, incident_id, payload)
    return approval_to_dict(approval, public_approval_token=token)


@app.get("/api/approvals")
def list_approvals(session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    return {"items": [approval_to_dict(item) for item in ApprovalRepository(session).list()]}


@app.post("/api/approvals/{approval_request_id}/approve")
def approve_in_console(approval_request_id: str, session: Session = Depends(get_session)) -> dict[str, str]:
    approval = ApprovalRepository(session).set_status(approval_request_id, "approved")
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="approval request not found")
    return {"approval_request_id": approval_request_id, "status": "approved"}


@app.post("/api/approvals/{approval_request_id}/reject")
def reject_in_console(approval_request_id: str, session: Session = Depends(get_session)) -> dict[str, str]:
    approval = ApprovalRepository(session).set_status(approval_request_id, "rejected")
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="approval request not found")
    return {"approval_request_id": approval_request_id, "status": "rejected"}


@app.post("/api/public/approvals/{token}")
def public_approval(
    token: str,
    payload: PublicApprovalDecision,
    request: Request,
    user_agent: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    try:
        decision = state.approval_tokens().consume(
            token,
            source_ip=request.client.host if request.client else "",
            user_agent=user_agent or "",
        )
    except ApprovalTokenError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    decided = ApprovalRepository(session).decide_public_approval(
        decision.approval_request_id,
        payload.action,
        {
            "channel_id": decision.channel_id,
            "approval_group": decision.approval_group,
            "source_ip": decision.source_ip,
            "user_agent": decision.user_agent,
            "decided_at": decision.decided_at.isoformat(),
        },
    )
    if decided is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="approval request not found")
    approval, _action_run = decided
    return {"approval_request_id": decision.approval_request_id, "status": approval.status}


@app.get("/api/action-runs")
def list_action_runs(session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    return {"items": [action_run_to_dict(item) for item in ApprovalRepository(session).list_action_runs()]}


@app.get("/api/reports/weekly")
def list_weekly_reports() -> dict[str, list[dict[str, Any]]]:
    return {"items": list(state.weekly_reports.values())}


def _license_status_response() -> LicenseStatusResponse:
    license_state = state.license_state()
    claims = state.license_claims
    return LicenseStatusResponse(
        status=license_state.status,
        reason=license_state.reason,
        max_assets=claims.max_assets if claims else None,
        enabled_features=claims.enabled_features if claims else [],
        allowed_modes=claims.allowed_modes if claims else [],
    )


def _require_capability(capability: str) -> None:
    license_state = state.license_state()
    if not license_state.can(capability):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"license does not allow {capability}: {license_state.reason}")
