from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims, LicenseTokenError, sign_license_token, verify_license_token

from cloud.backend.app.auth.service import (
    CLOUD_SESSION_COOKIE,
    LoginRequest,
    authenticate,
    cookie_settings,
    current_user,
    logout,
    require_cloud_access,
)
from cloud.backend.app.db.session import get_session
from cloud.backend.app.models import CloudAuditLog, License
from cloud.backend.app.schemas import (
    AIModelCreate,
    AIModelUpdate,
    AIProviderCreate,
    AIProviderTestRequest,
    AIProviderUpdate,
    CloudAIAnalyzeRequest,
    InstallationActivate,
    InstallationHeartbeat,
    LicenseAIModelsUpdate,
    LicenseCreate,
)
from cloud.backend.app.services.ai_gateway import (
    CloudAIProvider,
    CloudAIProviderError,
    CloudAITransport,
    OpenAICompatibleCloudAIConfig,
    OpenAICompatibleCloudAIProvider,
    default_cloud_ai_transport,
)
from cloud.backend.app.services.dashboard import build_cloud_dashboard
from cloud.backend.app.services.licenses import InstallationRepository, LicenseRepository, installation_to_dict, license_to_dict
from cloud.backend.app.services.model_catalog import (
    ModelCatalog,
    ModelCatalogError,
    license_model_to_dict,
    model_to_dict,
    provider_to_dict,
)
from cloud.backend.app.state import CLOUD_SIGNING_SECRET


app = FastAPI(title="SmartOps Cloud", version="0.1.0", dependencies=[Depends(require_cloud_access)])


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "cloud"}


@app.post("/api/auth/login")
def login(payload: LoginRequest, response: Response, session: Session = Depends(get_session)) -> dict[str, str]:
    user, token = authenticate(payload, session)
    response.set_cookie(CLOUD_SESSION_COOKIE, token, **cookie_settings())
    return user.response()


@app.get("/api/auth/me")
def auth_me(request: Request, session: Session = Depends(get_session)) -> dict[str, str]:
    return current_user(request, session).response()


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response, session: Session = Depends(get_session)) -> dict[str, str]:
    logout(request, session)
    response.delete_cookie(CLOUD_SESSION_COOKIE, path="/")
    return {"status": "ok"}


@app.post("/api/cloud/licenses", status_code=status.HTTP_201_CREATED)
def create_license(payload: LicenseCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    license_record, license_key = LicenseRepository(session).create(payload)
    return license_to_dict(license_record, license_key=license_key)


@app.get("/api/cloud/licenses")
def list_licenses(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [license_to_dict(item) for item in LicenseRepository(session).list()]}


def get_cloud_ai_transport() -> CloudAITransport:
    return default_cloud_ai_transport


@app.post("/api/cloud/ai/providers", status_code=status.HTTP_201_CREATED)
def create_ai_provider(payload: AIProviderCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        return provider_to_dict(ModelCatalog(session).create_provider(payload))
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.get("/api/cloud/ai/providers")
def list_ai_providers(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [provider_to_dict(item) for item in ModelCatalog(session).list_providers()]}


@app.get("/api/cloud/ai/providers/{provider_id}")
def get_ai_provider(provider_id: str, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        return provider_to_dict(ModelCatalog(session).get_provider(provider_id))
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.patch("/api/cloud/ai/providers/{provider_id}")
def update_ai_provider(provider_id: str, payload: AIProviderUpdate, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        return provider_to_dict(ModelCatalog(session).update_provider(provider_id, payload))
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.delete("/api/cloud/ai/providers/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_ai_provider(provider_id: str, session: Session = Depends(get_session)) -> Response:
    try:
        ModelCatalog(session).delete_provider(provider_id)
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/cloud/ai/models", status_code=status.HTTP_201_CREATED)
def create_ai_model(payload: AIModelCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        return model_to_dict(ModelCatalog(session).create_model(payload))
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.get("/api/cloud/ai/models")
def list_ai_models(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [model_to_dict(item) for item in ModelCatalog(session).list_models()]}


@app.get("/api/cloud/ai/models/{model_id}")
def get_ai_model(model_id: str, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        return model_to_dict(ModelCatalog(session).get_model(model_id))
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.patch("/api/cloud/ai/models/{model_id}")
def update_ai_model(model_id: str, payload: AIModelUpdate, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        return model_to_dict(ModelCatalog(session).update_model(model_id, payload))
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.delete("/api/cloud/ai/models/{model_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_ai_model(model_id: str, session: Session = Depends(get_session)) -> Response:
    try:
        ModelCatalog(session).delete_model(model_id)
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/cloud/ai/providers/{provider_id}/test")
def test_ai_provider(
    provider_id: str,
    payload: AIProviderTestRequest,
    session: Session = Depends(get_session),
    transport: CloudAITransport = Depends(get_cloud_ai_transport),
) -> dict[str, object]:
    try:
        provider, model = ModelCatalog(session).test_provider(provider_id, payload.model_id, transport)
        return {"status": "healthy", "provider": provider_to_dict(provider), "model": model_to_dict(model)}
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.get("/api/cloud/licenses/{license_id}/models")
def list_license_ai_models(license_id: str, session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    try:
        return {"items": [license_model_to_dict(association, model) for association, model in ModelCatalog(session).list_license_models(license_id)]}
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.put("/api/cloud/licenses/{license_id}/models")
def replace_license_ai_models(
    license_id: str, payload: LicenseAIModelsUpdate, session: Session = Depends(get_session)
) -> dict[str, list[dict[str, object]]]:
    try:
        catalog = ModelCatalog(session)
        catalog.replace_license_models(license_id, payload)
        return {"items": [license_model_to_dict(association, model) for association, model in catalog.list_license_models(license_id)]}
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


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
def heartbeat(
    installation_id: str,
    payload: InstallationHeartbeat,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    claims = _claims_from_authorization(authorization)
    if claims.installation_id != installation_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="installation token does not match heartbeat target")
    current = InstallationRepository(session).get(installation_id)
    if current is None or current.license_id != claims.license_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="installation is not authorized for heartbeat")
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


def get_cloud_ai_provider(transport: CloudAITransport = Depends(get_cloud_ai_transport)) -> CloudAIProvider | None:
    endpoint = os.getenv("SMARTOPS_CLOUD_AI_ENDPOINT")
    api_key = os.getenv("SMARTOPS_CLOUD_AI_API_KEY")
    if not endpoint or not api_key:
        return None
    return OpenAICompatibleCloudAIProvider(
        OpenAICompatibleCloudAIConfig(
            endpoint=endpoint,
            api_key=api_key,
            model=os.getenv("SMARTOPS_CLOUD_AI_MODEL", "default"),
        ),
        transport=transport,
    )


@app.post("/api/cloud/ai/analyze")
def analyze_with_managed_ai(
    payload: CloudAIAnalyzeRequest,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    transport: CloudAITransport = Depends(get_cloud_ai_transport),
) -> dict[str, object]:
    claims = _claims_from_authorization(authorization)
    installation = InstallationRepository(session).get(claims.installation_id)
    license_record = session.get(License, claims.license_id)
    if installation is None or license_record is None or installation.license_id != claims.license_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="installation is not authorized for managed AI")
    if license_record.status != "active" or "ai_analysis" not in list(license_record.enabled_features or []):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="license does not allow managed AI")

    context = payload.context if isinstance(payload.context, dict) else {}
    incident_id = str(context.get("incident_id") or "unknown")
    raw_log_snippets = context.get("raw_log_snippets")
    sent_raw_event_count = len(raw_log_snippets) if isinstance(raw_log_snippets, list) else 0
    try:
        routed = ModelCatalog(session).provider_for_license(license_record.license_id, transport)
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    ai_provider: CloudAIProvider | None = routed[0] if routed else get_cloud_ai_provider(transport)
    if ai_provider is None and os.getenv("SMARTOPS_ALLOW_BUILTIN_AI_FALLBACK", "0") != "1":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="SmartOps 托管 AI 尚未配置真实模型服务",
        )
    try:
        response = (
            ai_provider.analyze(context)
            if ai_provider is not None
            else _managed_ai_response(context, incident_id, sent_raw_event_count)
        )
    except CloudAIProviderError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    provider_audit = (
        routed[1]
        if routed
        else ai_provider.audit_metadata()
        if ai_provider is not None
        else {"provider": "smartops_builtin", "model_alias": "内置兜底模型"}
    )
    session.add(
        CloudAuditLog(
            event_type="managed_ai_analysis_requested",
            payload={
                "installation_id": claims.installation_id,
                "license_id": claims.license_id,
                "customer_id": claims.customer_id,
                "partner_id": claims.partner_id,
                "incident_id": incident_id,
                "data_policy": context.get("data_policy"),
                "sent_raw_event_count": sent_raw_event_count,
                **provider_audit,
            },
        )
    )
    session.commit()
    return response


@app.get("/api/cloud/dashboard")
def dashboard(session: Session = Depends(get_session)) -> dict[str, object]:
    return build_cloud_dashboard(session)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _claims_from_authorization(authorization: str | None) -> LicenseClaims:
    prefix = "Bearer "
    if not authorization or not authorization.startswith(prefix):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="managed AI authorization missing")
    token = authorization.removeprefix(prefix).strip()
    try:
        return verify_license_token(token, secret=CLOUD_SIGNING_SECRET)
    except LicenseTokenError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="managed AI authorization invalid") from exc


def _managed_ai_response(context: dict[str, Any], incident_id: str, sent_raw_event_count: int) -> dict[str, object]:
    title = str(context.get("title") or "运维事件")
    source_types = _context_list(context, "source_types")
    return {
        "summary": f"SmartOps 托管 AI 已接收事件 {incident_id}，建议围绕“{title}”按 R1 流程排查并保留人工审批。",
        "severity": "high" if sent_raw_event_count else "medium",
        "confidence": 0.72 if sent_raw_event_count else 0.55,
        "possible_causes": [
            {"name": "服务或上游依赖异常", "description": "结合采集证据检查 Nginx/Caddy upstream、端口连通和最近配置变更。"}
        ],
        "evidence": [
            {
                "name": "事件上下文",
                "message": f"已按数据策略接收 {sent_raw_event_count} 条原始日志片段。",
            }
        ],
        "suggested_actions": [
            {"title": "先执行只读检查", "description": "查看服务状态、配置检测结果和端口连通性。"},
            {"title": "需要变更时走审批", "description": "R1 Playbook 执行前必须保留人工审批和审计记录。"},
        ],
        "recommended_playbooks": [
            {"playbook_id": "nginx_config_test", "reason": "先验证配置语法和服务状态。"}
        ],
        "need_human_approval": True,
        "metadata": {
            "provider": "smartops_managed_gateway",
            "source_types": source_types,
        },
    }


def _context_list(context: dict[str, Any], key: str) -> list[str]:
    event_summary = context.get("event_summary")
    if isinstance(event_summary, dict) and isinstance(event_summary.get(key), list):
        return [str(item) for item in event_summary[key]]
    return []
