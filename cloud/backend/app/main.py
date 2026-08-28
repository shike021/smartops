from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hashlib
import json
import uuid
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aiops_common.agent_contracts import AgentModelResponse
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
from cloud.backend.app.db.session import SessionLocal, get_session
from cloud.backend.app.models import AIUsageRecord, CloudAuditLog, License
from cloud.backend.app.schemas import (
    AIModelCreate,
    AIModelRouteCreate,
    AIModelRouteTargetsUpdate,
    AIModelRouteUpdate,
    AIModelUpdate,
    CloudAIAnalyzeRequest,
    InstallationActivate,
    InstallationHeartbeat,
    LicenseAIModelsUpdate,
    LicenseAIModelRoutesUpdate,
    LicenseCreate,
)
from cloud.backend.app.services.ai_gateway import (
    CloudAIProviderError,
    CloudAITransport,
    default_cloud_ai_transport,
)
from cloud.backend.app.services.codex_app_server import (
    CodexAppServerError,
    CodexAppServerRuntime,
    default_codex_app_server_runtime,
)
from cloud.backend.app.services.dashboard import build_cloud_dashboard
from cloud.backend.app.services.licenses import InstallationRepository, LicenseRepository, installation_to_dict, license_to_dict
from cloud.backend.app.services.model_catalog import (
    ModelCatalog,
    ModelCatalogError,
    analysis_context_hash,
    license_model_to_dict,
    license_route_to_dict,
    model_to_dict,
    route_to_dict,
    usage_to_dict,
)
from cloud.backend.app.services.responses_proxy import (
    ResponsesProxyError,
    ResponsesProxyTransport,
    default_responses_proxy_transport,
    response_usage,
    responses_url,
)
from cloud.backend.app.state import CLOUD_SIGNING_SECRET


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        with SessionLocal() as session:
            ModelCatalog(session).import_legacy_environment_if_empty(get_startup_cloud_ai_transport())
    except ModelCatalogError as exc:
        raise RuntimeError(exc.detail) from exc
    yield


app = FastAPI(title="SmartOps Cloud", version="0.1.0", dependencies=[Depends(require_cloud_access)], lifespan=lifespan)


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


def get_codex_app_server_runtime() -> CodexAppServerRuntime:
    return default_codex_app_server_runtime


def get_responses_proxy_transport() -> ResponsesProxyTransport:
    return default_responses_proxy_transport


def get_startup_cloud_ai_transport() -> CloudAITransport:
    factory = app.dependency_overrides.get(get_cloud_ai_transport, get_cloud_ai_transport)
    return factory()


@app.get("/api/cloud/ai/chatgpt/status")
def chatgpt_auth_status(
    runtime: CodexAppServerRuntime = Depends(get_codex_app_server_runtime),
) -> dict[str, object]:
    return runtime.status()


@app.post("/api/cloud/ai/chatgpt/device-login")
def start_chatgpt_device_login(
    session: Session = Depends(get_session),
    runtime: CodexAppServerRuntime = Depends(get_codex_app_server_runtime),
) -> dict[str, object]:
    try:
        result = runtime.start_device_login()
    except CodexAppServerError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=exc.detail) from exc
    session.add(CloudAuditLog(event_type="chatgpt_device_login_started", payload={"status": "pending"}))
    session.commit()
    return result


@app.post("/api/cloud/ai/chatgpt/logout")
def logout_chatgpt(
    session: Session = Depends(get_session),
    runtime: CodexAppServerRuntime = Depends(get_codex_app_server_runtime),
) -> dict[str, object]:
    try:
        result = runtime.logout()
    except CodexAppServerError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=exc.detail) from exc
    session.add(CloudAuditLog(event_type="chatgpt_device_logout", payload={"status": "signed_out"}))
    session.commit()
    return result


@app.get("/api/cloud/ai/chatgpt/models")
def list_chatgpt_models(
    runtime: CodexAppServerRuntime = Depends(get_codex_app_server_runtime),
) -> dict[str, list[dict[str, object]]]:
    try:
        return {"items": runtime.list_models()}
    except CodexAppServerError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=exc.detail) from exc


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


@app.post("/api/cloud/ai/models/{model_id}/test")
def test_ai_model(
    model_id: str,
    session: Session = Depends(get_session),
    transport: CloudAITransport = Depends(get_cloud_ai_transport),
    codex_runtime: CodexAppServerRuntime = Depends(get_codex_app_server_runtime),
) -> dict[str, object]:
    try:
        model = ModelCatalog(session, codex_runtime).test_model(model_id, transport)
        return {"status": "healthy", "model": model_to_dict(model)}
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.post("/api/cloud/ai/routes", status_code=status.HTTP_201_CREATED)
def create_ai_route(payload: AIModelRouteCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        catalog = ModelCatalog(session)
        route = catalog.create_route(payload)
        return route_to_dict(route, [])
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.get("/api/cloud/ai/routes")
def list_ai_routes(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    catalog = ModelCatalog(session)
    return {"items": [route_to_dict(route, catalog.list_route_targets(route.route_id)) for route in catalog.list_routes()]}


@app.get("/api/cloud/ai/routes/{route_id}")
def get_ai_route(route_id: str, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        catalog = ModelCatalog(session)
        route = catalog.get_route(route_id)
        return route_to_dict(route, catalog.list_route_targets(route_id))
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.patch("/api/cloud/ai/routes/{route_id}")
def update_ai_route(route_id: str, payload: AIModelRouteUpdate, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        catalog = ModelCatalog(session)
        route = catalog.update_route(route_id, payload)
        return route_to_dict(route, catalog.list_route_targets(route_id))
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.delete("/api/cloud/ai/routes/{route_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_ai_route(route_id: str, session: Session = Depends(get_session)) -> Response:
    try:
        ModelCatalog(session).delete_route(route_id)
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.put("/api/cloud/ai/routes/{route_id}/targets")
def replace_ai_route_targets(
    route_id: str, payload: AIModelRouteTargetsUpdate, session: Session = Depends(get_session)
) -> dict[str, object]:
    try:
        catalog = ModelCatalog(session)
        catalog.replace_route_targets(route_id, payload)
        route = catalog.get_route(route_id)
        return route_to_dict(route, catalog.list_route_targets(route_id))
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


@app.get("/api/cloud/licenses/{license_id}/ai-routes")
def list_license_ai_routes(license_id: str, session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    try:
        return {"items": [license_route_to_dict(association, route) for association, route in ModelCatalog(session).list_license_routes(license_id)]}
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.put("/api/cloud/licenses/{license_id}/ai-routes")
def replace_license_ai_routes(
    license_id: str, payload: LicenseAIModelRoutesUpdate, session: Session = Depends(get_session)
) -> dict[str, list[dict[str, object]]]:
    try:
        catalog = ModelCatalog(session)
        catalog.replace_license_routes(license_id, payload)
        return {"items": [license_route_to_dict(association, route) for association, route in catalog.list_license_routes(license_id)]}
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.get("/api/cloud/ai/usage")
def list_ai_usage(
    license_id: str | None = None,
    installation_id: str | None = None,
    limit: int = 100,
    session: Session = Depends(get_session),
) -> dict[str, list[dict[str, object]]]:
    return {"items": [usage_to_dict(record) for record in ModelCatalog(session).list_usage(license_id=license_id, installation_id=installation_id, limit=limit)]}


@app.post("/api/cloud/installations/activate")
def activate_installation(payload: InstallationActivate, session: Session = Depends(get_session)) -> dict[str, object]:
    import logging
    logger = logging.getLogger(__name__)
    logger.info("Activation request received: machine_fingerprint_hash=%s", payload.machine_fingerprint_hash)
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


@app.post("/api/cloud/ai/analyze")
def analyze_with_managed_ai(
    payload: CloudAIAnalyzeRequest,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    transport: CloudAITransport = Depends(get_cloud_ai_transport),
    codex_runtime: CodexAppServerRuntime = Depends(get_codex_app_server_runtime),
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
    audit_payload = {
        "installation_id": claims.installation_id,
        "license_id": claims.license_id,
        "customer_id": claims.customer_id,
        "partner_id": claims.partner_id,
        "incident_id": incident_id,
        "workload": payload.workload,
        "data_policy": context.get("data_policy"),
        "sent_raw_event_count": sent_raw_event_count,
    }
    request_id = payload.request_id or f"ai_{uuid.uuid4().hex}"
    workload = payload.workload
    agent_request = payload.request_id is not None
    context_hash = analysis_context_hash(workload, context)
    catalog = ModelCatalog(session, codex_runtime)
    try:
        routed = catalog.analyze_for_license(
            license_record.license_id,
            claims.installation_id,
            context,
            transport,
            workload=workload,
            request_id=request_id,
            strict_validation=agent_request,
        )
    except ModelCatalogError as exc:
        if exc.status_category != "idempotency_context_mismatch":
            catalog.record_usage(
                request_id=request_id,
                license_id=claims.license_id,
                installation_id=claims.installation_id,
                workload=workload,
                result="failed",
                status_category=exc.status_category or "routing_failed",
                route_id=exc.route_id,
                provider_id=exc.provider_id,
                model_id=exc.model_id,
                attempt_count=exc.attempt_count,
                latency_ms=None,
                context_hash=context_hash,
            )
        _record_managed_ai_analysis_audit(
            session,
            audit_payload,
            result="failed",
            status_category=exc.status_category or "routing_failed",
            provider_id=exc.provider_id,
            model_id=exc.model_id,
        )
        session.commit()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if not routed.cached:
        catalog.record_usage(
            request_id=request_id,
            license_id=claims.license_id,
            installation_id=claims.installation_id,
            workload=workload,
            result="success",
            status_category="success",
            route_id=routed.route_id,
            provider_id=routed.provider_id,
            model_id=routed.model_id,
            attempt_count=routed.attempt_count,
            latency_ms=routed.latency_ms,
            usage=routed.usage,
            cached_response=routed.response,
            context_hash=context_hash,
        )
    _record_managed_ai_analysis_audit(
        session,
        audit_payload,
        result="success",
        status_category="success",
        provider_id=routed.provider_id,
        model_id=routed.model_id,
    )
    session.commit()
    if not agent_request:
        return routed.response
    safe_usage = {
        key: value
        for key, value in routed.usage.items()
        if isinstance(value, int)
    }
    return AgentModelResponse(
        workload=workload,
        request_id=request_id,
        decision=routed.response,
        usage=safe_usage,
    ).model_dump(mode="json")


@app.post("/v1/responses")
def proxy_responses(
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
    x_request_id: str | None = Header(default=None, alias="X-Request-ID"),
    session: Session = Depends(get_session),
    transport: ResponsesProxyTransport = Depends(get_responses_proxy_transport),
) -> StreamingResponse:
    claims = _claims_from_authorization(authorization)
    installation = InstallationRepository(session).get(claims.installation_id)
    license_record = session.get(License, claims.license_id)
    if installation is None or license_record is None or installation.license_id != claims.license_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="installation is not authorized for Responses")
    if license_record.status != "active" or "ai_analysis" not in list(license_record.enabled_features or []):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="license does not allow managed AI")
    if not isinstance(payload, dict) or "input" not in payload:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Responses input is required")

    request_id = (x_request_id or f"resp_{uuid.uuid4().hex}").strip()
    if not request_id or len(request_id) > 64 or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for char in request_id):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="X-Request-ID is invalid")
    if session.get(AIUsageRecord, request_id) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Responses request_id already exists")

    catalog = ModelCatalog(session)
    try:
        selected = catalog.resolve_responses_proxy_model(claims.license_id)
    except ModelCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    upstream_payload = dict(payload)
    upstream_payload["model"] = selected.model.upstream_model_id
    context_hash = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    catalog.record_usage(
        request_id=request_id,
        license_id=claims.license_id,
        installation_id=claims.installation_id,
        workload="codex_responses",
        result="reserved",
        status_category="reserved",
        route_id=selected.route_id,
        provider_id=None,
        model_id=selected.model.model_id,
        attempt_count=1,
        latency_ms=None,
        context_hash=context_hash,
    )
    session.add(
        CloudAuditLog(
            event_type="responses_proxy_requested",
            payload={
                "request_id": request_id,
                "license_id": claims.license_id,
                "installation_id": claims.installation_id,
                "model_id": selected.model.model_id,
                "route_id": selected.route_id,
            },
        )
    )
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Responses request_id already exists") from exc

    try:
        upstream = transport.open(
            responses_url(selected.model.endpoint),
            {
                "Authorization": f"Bearer {selected.api_key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream, application/json",
                "X-Request-ID": request_id,
            },
            upstream_payload,
            300,
        )
    except ResponsesProxyError as exc:
        usage_row = session.get(AIUsageRecord, request_id)
        if usage_row is not None:
            usage_row.result = "failed"
            usage_row.status_category = exc.category
            session.commit()
        public_status = exc.status_code if exc.status_code in {400, 401, 403, 408, 429, 500, 502, 503, 504} else 502
        raise HTTPException(status_code=public_status, detail="上游 Responses 请求失败") from exc
    if upstream.status_code < 200 or upstream.status_code >= 300:
        usage_row = session.get(AIUsageRecord, request_id)
        if usage_row is not None:
            usage_row.result = "failed"
            usage_row.status_category = "upstream_request_rejected"
            session.commit()
        raise HTTPException(status_code=502, detail="上游 Responses 请求失败")

    content_type = upstream.headers.get("content-type", "text/event-stream")

    def stream() -> Any:
        usage: dict[str, int | None] = {}
        text_buffer = ""
        json_buffer = bytearray()
        complete = False
        try:
            for chunk in upstream.chunks:
                if not isinstance(chunk, bytes):
                    continue
                if content_type.startswith("text/event-stream"):
                    text_buffer += chunk.decode("utf-8", errors="ignore")
                    lines = text_buffer.split("\n")
                    text_buffer = lines.pop()
                    for line in lines:
                        if not line.startswith("data:"):
                            continue
                        try:
                            event_payload = json.loads(line.removeprefix("data:").strip())
                        except (json.JSONDecodeError, TypeError):
                            continue
                        extracted = response_usage(event_payload) if isinstance(event_payload, dict) else {}
                        if extracted:
                            usage = extracted
                elif len(json_buffer) < 2 * 1024 * 1024:
                    json_buffer.extend(chunk[: 2 * 1024 * 1024 - len(json_buffer)])
                yield chunk
            if json_buffer:
                try:
                    parsed = json.loads(json_buffer)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    parsed = {}
                if isinstance(parsed, dict):
                    usage = response_usage(parsed)
            complete = True
        finally:
            usage_row = session.get(AIUsageRecord, request_id)
            if usage_row is not None:
                usage_row.result = "success" if complete else "uncertain"
                usage_row.status_category = "success" if complete else "stream_interrupted"
                usage_row.prompt_tokens = usage.get("prompt_tokens")
                usage_row.completion_tokens = usage.get("completion_tokens")
                usage_row.total_tokens = usage.get("total_tokens")
                session.commit()

    return StreamingResponse(
        stream(),
        status_code=200,
        media_type=content_type.split(";", 1)[0],
        headers={"X-Request-ID": request_id, "Cache-Control": "no-store"},
    )


@app.get("/api/cloud/dashboard")
def dashboard(session: Session = Depends(get_session)) -> dict[str, object]:
    return build_cloud_dashboard(session)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _record_managed_ai_analysis_audit(
    session: Session,
    payload: dict[str, object],
    *,
    result: str,
    status_category: str,
    provider_id: str | None = None,
    model_id: str | None = None,
) -> None:
    safe_payload = {**payload, "result": result, "status_category": status_category}
    if provider_id:
        safe_payload["provider_id"] = provider_id
    if model_id:
        safe_payload["model_id"] = model_id
    session.add(CloudAuditLog(event_type="managed_ai_analysis_requested", payload=safe_payload))


def _claims_from_authorization(authorization: str | None) -> LicenseClaims:
    prefix = "Bearer "
    if not authorization or not authorization.startswith(prefix):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="managed AI authorization missing")
    token = authorization.removeprefix(prefix).strip()
    try:
        return verify_license_token(token, secret=CLOUD_SIGNING_SECRET)
    except LicenseTokenError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="managed AI authorization invalid") from exc
