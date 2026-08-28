from __future__ import annotations

import os
import hmac
from time import monotonic
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aiops_common.approvals import ApprovalTokenError
from aiops_common.license import LicenseClaims, LicenseTokenError, verify_license_token

from center.backend.app.agents.api import router as agent_runtime_router
from center.backend.app.agents.observation import create_manual_observation_task
from center.backend.app.agents.modes import (
    action_agents_take_over,
    configured_agent_runtime_mode,
    normalize_agent_runtime_mode,
    observation_agent_tracks_shadow,
)
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.worker import enqueue_agent_task
from center.backend.app.action.playbook_executor import (
    CommandResult,
    PlaybookCommandExecutor,
    execute_playbook,
    list_playbook_metadata,
    unavailable_playbook_executor,
)
from center.backend.app.audit.context import begin_request_context, end_request_context, normalize_request_id
from center.backend.app.auth.service import (
    CENTER_SESSION_COOKIE,
    LoginRequest,
    authenticate,
    cookie_settings,
    current_user,
    logout,
    require_center_access,
)
from center.backend.app.analyzer.provider import (
    AIAnalysisProvider,
    AIProviderError,
    AITransport,
    SmartOpsManagedAIConfig,
    SmartOpsManagedAIProvider,
    default_ai_transport,
)
from center.backend.app.collector.runner import CommandOutput, SSHCommandExecutor
from center.backend.app.collector.templates import default_collection_templates
from center.backend.app.db.session import get_session
from center.backend.app.im.webhook import IMWebhookError, build_approval_message, send_webhook
from center.backend.app.schemas import (
    AIAnalyzeRequest,
    ApprovalRequestCreate,
    AssetCreate,
    AssetBatchCreate,
    AssetBatchCreateResponse,
    AssetImportCommitResponse,
    AssetImportResponse,
    AssetNodeCreate,
    AssetNodeUpdate,
    AssetPlatformCreate,
    AssetPlatformUpdate,
    AssetUpdate,
    AssetCredentialBindingCreate,
    AssetCredentialBindingUpdate,
    CollectionJobCreate,
    CredentialCreate,
    CredentialUpdate,
    ConnectionTestRequest,
    DirectIMBindingCreate,
    DirectIMConnectionCreate,
    DirectIMConnectionUpdate,
    DirectIMInboundMessage,
    ExecutionTaskCreate,
    IMChannelCreate,
    IMCommandRequest,
    LicenseActivateRequest,
    LicenseKeyActivateRequest,
    LicenseStatusResponse,
    PublicApprovalDecision,
    SMTPConfigurationUpdate,
    SMTPTestRequest,
    NotificationPoliciesUpdate,
    UserCreate,
    UserPasswordReset,
    UserUpdate,
    WeeklyReportRunRequest,
)
from center.backend.app.services.assets import AssetRepository, asset_to_dict
from center.backend.app.models import EmailOutboxDelivery, User
from center.backend.app.services.asset_batch import AssetBatchError, AssetBatchRepository
from center.backend.app.services.asset_imports import AssetImportError, AssetImportRepository, import_to_dict, template_bytes
from center.backend.app.services.asset_catalog import (
    AssetCatalogError,
    AssetNodeRepository,
    AssetPlatformRepository,
    asset_platform_to_dict,
)
from center.backend.app.services.collection_jobs import (
    ActiveCollectionRunConflict,
    CollectionJobRepository,
    CollectionRunRepository,
    collection_job_to_dict,
    collection_run_to_dict,
)
from center.backend.app.services.cloud_heartbeat import (
    CloudHeartbeatClient,
    CloudHeartbeatError,
    HTTPCloudHeartbeatClient,
)
from center.backend.app.services.dashboard import build_center_dashboard
from center.backend.app.services.credentials import (
    AssetCredentialBindingRepository,
    CredentialRepository,
    CredentialServiceError,
    binding_to_dict,
    credential_to_dict,
)
from center.backend.app.services.execution_tasks import (
    ExecutionTaskError,
    ExecutionTaskPlanner,
    ExecutionTaskService,
    ManagedExecutionTaskPlanner,
    execution_task_to_dict,
    list_execution_tasks as load_execution_tasks,
)
from center.backend.app.services.incidents import (
    ApprovalEligibilityError,
    ApprovalRepository,
    IncidentRepository,
    action_run_to_dict,
    approval_to_dict,
    incident_to_dict,
)
from center.backend.app.services.im_channels import IMChannelRepository, im_channel_to_dict, open_signing_secret, open_webhook_url
from center.backend.app.services.im_commands import handle_im_command
from center.backend.app.services.direct_im import (
    DirectIMError,
    DirectIMRepository,
    direct_im_binding_to_dict,
    direct_im_connection_to_dict,
)
from center.backend.app.services.licenses import CloudLicenseActivationError, CloudLicenseActivator, HTTPCloudLicenseActivator, LicenseStatusRepository
from center.backend.app.services.audit import audit_log_to_dict, record_audit
from center.backend.app.services.operations import OperationFilters, OperationRepository, operations_csv
from center.backend.app.services.reports import WeeklyReportRepository, weekly_report_to_dict
from center.backend.app.services.smtp_notifications import SMTPNotificationError, SMTPNotificationRepository, delivery_to_dict, policies_to_dict, smtp_configuration_to_dict, smtp_password, test_smtp_configuration
from center.backend.app.services.users import UserManagementError, UserRepository, user_to_dict
from center.backend.app.state import CLOUD_SIGNING_SECRET, state
from center.backend.app.ssh.executor import AsyncSSHRemoteRunner, DatabaseSSHCommandExecutor, SSHRemoteRunner, resolve_ssh_connection_config
from center.backend.app.worker.collection import (
    enqueue_collection_run,
    get_raw_log_store,
)


app = FastAPI(title="SmartOps Center", version="0.1.0", dependencies=[Depends(require_center_access)])
app.include_router(agent_runtime_router)


@app.exception_handler(RequestValidationError)
async def safe_request_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {key: value for key, value in error.items() if key in {"loc", "msg", "type"}}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, content={"detail": errors})


@app.middleware("http")
async def attach_audit_request_context(request: Request, call_next):
    request_id = normalize_request_id(request.headers.get("X-Request-ID"))
    source_ip = request.client.host if request.client else None
    token = begin_request_context(request_id, source_ip)
    request.state.request_id = request_id
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        end_request_context(token)


def get_playbook_command_executor() -> PlaybookCommandExecutor | None:
    return None


def _require_system_admin(request: Request, session: Session) -> None:
    actor = current_user(request, session)
    if actor.role != "system_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="当前账号无权管理消息接入")


def _verify_im_bridge_token(authorization: str | None) -> None:
    expected = os.getenv("SMARTOPS_IM_BRIDGE_TOKEN", "")
    supplied = authorization.removeprefix("Bearer ").strip() if authorization else ""
    if not expected:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="消息网关内部凭证未配置")
    if not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="消息网关内部凭证无效")


def get_ssh_runner() -> SSHRemoteRunner:
    return AsyncSSHRemoteRunner()


def get_collection_executor(
    session: Session = Depends(get_session),
    ssh_runner: SSHRemoteRunner = Depends(get_ssh_runner),
) -> SSHCommandExecutor:
    return DatabaseSSHCommandExecutor(session, ssh_runner)


def get_collection_run_enqueuer():
    return enqueue_collection_run


def get_agent_task_enqueuer():
    return enqueue_agent_task


def get_agent_runtime_mode() -> str:
    return configured_agent_runtime_mode()


def get_ai_gateway_transport() -> AITransport:
    return default_ai_transport


def get_ai_provider(
    session: Session = Depends(get_session),
    transport: AITransport = Depends(get_ai_gateway_transport),
) -> AIAnalysisProvider | None:
    _restore_license_state_from_database(session)
    if state.license_claims is None or not state.license_state().can("ai_analysis"):
        return None
    installation_token = LicenseStatusRepository(session).get_signed_license_token(state.license_claims.installation_id)
    if not installation_token:
        return None
    return SmartOpsManagedAIProvider(
        SmartOpsManagedAIConfig(
            cloud_url=os.getenv("SMARTOPS_CLOUD_URL", "http://localhost:8001"),
            installation_token=installation_token,
        ),
        transport=transport,
    )


def get_execution_task_planner(
    session: Session = Depends(get_session),
    transport: AITransport = Depends(get_ai_gateway_transport),
) -> ExecutionTaskPlanner:
    _restore_license_state_from_database(session)
    if state.license_claims is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="托管 AI 授权未就绪")
    installation_token = LicenseStatusRepository(session).get_signed_license_token(
        state.license_claims.installation_id
    )
    if not installation_token:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="托管 AI 授权令牌不可用")
    return ManagedExecutionTaskPlanner(
        cloud_url=os.getenv("SMARTOPS_CLOUD_URL", "http://localhost:8001"),
        installation_token=installation_token,
        transport=transport,
    )


def get_cloud_license_activator() -> CloudLicenseActivator:
    return HTTPCloudLicenseActivator(os.getenv("SMARTOPS_CLOUD_URL", "http://localhost:8001"))


def get_cloud_heartbeat_client() -> CloudHeartbeatClient:
    return HTTPCloudHeartbeatClient(os.getenv("SMARTOPS_CLOUD_URL", "http://localhost:8001"))


def deliver_im_notification(session: Session, channel_id: str, message: dict[str, str]) -> None:
    channel = IMChannelRepository(session).get(channel_id)
    if channel is None or not channel.enabled:
        return
    try:
        send_webhook(
            channel.channel_type,
            open_webhook_url(channel.webhook_url_encrypted),
            message,
            signing_secret=open_signing_secret(channel.signing_secret_encrypted),
        )
        record_audit(
            session,
            "im_notification_sent",
            {"channel_id": channel.channel_id, "channel_type": channel.channel_type, "title": message["title"]},
            source="im",
        )
    except (IMWebhookError, ValueError) as exc:
        record_audit(
            session,
            "im_notification_failed",
            {"channel_id": channel.channel_id, "channel_type": channel.channel_type, "error": str(exc)},
            source="im",
            result="failed",
        )
    session.commit()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "center"}


@app.post("/api/auth/login")
def login(payload: LoginRequest, response: Response, session: Session = Depends(get_session)) -> dict[str, str]:
    user, token = authenticate(payload, session)
    response.set_cookie(CENTER_SESSION_COOKIE, token, **cookie_settings())
    return user.response()


@app.get("/api/auth/me")
def auth_me(request: Request, session: Session = Depends(get_session)) -> dict[str, str]:
    return current_user(request, session).response()


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response, session: Session = Depends(get_session)) -> dict[str, str]:
    logout(request, session)
    response.delete_cookie(CENTER_SESSION_COOKIE, path="/")
    return {"status": "ok"}


def _user_repository(request: Request, session: Session) -> UserRepository:
    return UserRepository(session, current_user(request, session))


def _raise_user_error(exc: UserManagementError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.get("/api/users")
def list_users(request: Request, session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    repository = _user_repository(request, session)
    return {"items": [user_to_dict(user, repository.actor.id) for user in repository.list()]}


@app.post("/api/users", status_code=status.HTTP_201_CREATED)
def create_user(payload: UserCreate, request: Request, session: Session = Depends(get_session)) -> dict[str, object]:
    repository = _user_repository(request, session)
    try:
        user = repository.create(username=payload.username, password=payload.password, role=payload.role)
    except UserManagementError as exc:
        _raise_user_error(exc)
    return user_to_dict(user, repository.actor.id)


@app.patch("/api/users/{user_id}")
def update_user(user_id: int, payload: UserUpdate, request: Request, session: Session = Depends(get_session)) -> dict[str, object]:
    repository = _user_repository(request, session)
    try:
        user = repository.update(user_id, role=payload.role, is_active=payload.is_active)
    except UserManagementError as exc:
        _raise_user_error(exc)
    return user_to_dict(user, repository.actor.id)


@app.post("/api/users/{user_id}/reset-password")
def reset_user_password(user_id: int, payload: UserPasswordReset, request: Request, session: Session = Depends(get_session)) -> dict[str, object]:
    repository = _user_repository(request, session)
    try:
        user = repository.reset_password(user_id, payload.password)
    except UserManagementError as exc:
        _raise_user_error(exc)
    return user_to_dict(user, repository.actor.id)


@app.delete("/api/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(user_id: int, request: Request, session: Session = Depends(get_session)) -> Response:
    repository = _user_repository(request, session)
    try:
        repository.delete(user_id)
    except UserManagementError as exc:
        _raise_user_error(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/license/activate", response_model=LicenseStatusResponse)
def activate_license(payload: LicenseActivateRequest, session: Session = Depends(get_session)) -> LicenseStatusResponse:
    _activate_signed_license_token(payload.signed_license_token, session)
    return _license_status_response()


@app.post("/api/license/activate-key", response_model=LicenseStatusResponse)
def activate_license_key(
    payload: LicenseKeyActivateRequest,
    session: Session = Depends(get_session),
    cloud_activator: CloudLicenseActivator = Depends(get_cloud_license_activator),
) -> LicenseStatusResponse:
    try:
        signed_license_token = cloud_activator.activate(payload)
    except CloudLicenseActivationError as exc:
        status_code = status.HTTP_400_BAD_REQUEST if exc.status_code in {status.HTTP_404_NOT_FOUND, status.HTTP_422_UNPROCESSABLE_ENTITY} else exc.status_code
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    _activate_signed_license_token(signed_license_token, session)
    state.record_audit("license_key_activated", {"asset_count": payload.asset_count, "center_version": payload.center_version})
    return _license_status_response()


def _activate_signed_license_token(signed_license_token: str, session: Session) -> None:
    try:
        claims = verify_license_token(signed_license_token, secret=CLOUD_SIGNING_SECRET)
    except LicenseTokenError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    state.license_claims = claims
    state.last_heartbeat_at = datetime.now(timezone.utc)
    LicenseStatusRepository(session).upsert(claims, "active", state.last_heartbeat_at, signed_license_token=signed_license_token)
    state.record_audit("license_activated", {"license_id": claims.license_id, "installation_id": claims.installation_id})


@app.post("/api/license/heartbeat", response_model=LicenseStatusResponse)
def heartbeat(
    session: Session = Depends(get_session),
    cloud_heartbeat: CloudHeartbeatClient = Depends(get_cloud_heartbeat_client),
) -> LicenseStatusResponse:
    _restore_license_state_from_database(session)
    if state.license_claims is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="license missing")
    signed_token = LicenseStatusRepository(session).get_signed_license_token(state.license_claims.installation_id)
    if not signed_token:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="installation token missing; reactivate the license")
    try:
        result = cloud_heartbeat.send(
            installation_id=state.license_claims.installation_id,
            signed_token=signed_token,
            asset_count=AssetRepository(session).count(),
            center_version=os.getenv("SMARTOPS_CENTER_VERSION", "0.1.0"),
            enabled_features=list(state.license_claims.enabled_features),
        )
    except CloudHeartbeatError as exc:
        record_audit(
            session,
            "license_heartbeat_failed",
            {"installation_id": state.license_claims.installation_id, "error": str(exc)},
            result="failed",
        )
        session.commit()
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    state.last_heartbeat_at = _parse_cloud_time(result.last_heartbeat_at)
    LicenseStatusRepository(session).upsert(state.license_claims, result.status, state.last_heartbeat_at)
    state.record_audit("license_heartbeat", {"installation_id": state.license_claims.installation_id})
    return _license_status_response()


@app.get("/api/license/status", response_model=LicenseStatusResponse)
def license_status(session: Session = Depends(get_session)) -> LicenseStatusResponse:
    _restore_license_state_from_database(session)
    return _license_status_response()


@app.get("/api/dashboard")
def dashboard(session: Session = Depends(get_session)) -> dict[str, Any]:
    _restore_license_state_from_database(session)
    return build_center_dashboard(session, state.license_state(), state.license_claims, state.last_heartbeat_at)


@app.get("/api/notification-channels/smtp")
def get_smtp_configuration(session: Session = Depends(get_session)) -> dict[str, object]:
    return smtp_configuration_to_dict(SMTPNotificationRepository(session).get_configuration())


@app.put("/api/notification-channels/smtp")
def update_smtp_configuration(payload: SMTPConfigurationUpdate, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        config = SMTPNotificationRepository(session).save_configuration(**payload.model_dump())
    except SMTPNotificationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return smtp_configuration_to_dict(config)


@app.post("/api/notification-channels/smtp/test")
def test_smtp(payload: SMTPTestRequest, session: Session = Depends(get_session)) -> dict[str, str]:
    config = SMTPNotificationRepository(session).get_configuration()
    if config is None:
        raise HTTPException(status_code=409, detail="请先保存 SMTP 配置")
    try:
        test_smtp_configuration(config, smtp_password(config), payload.recipient)
    except Exception as exc:
        record_audit(session, "smtp_test_failed", {"error_type": type(exc).__name__}, result="failed", summary="SMTP 测试失败")
        session.commit()
        raise HTTPException(status_code=502, detail=f"SMTP 测试失败：{type(exc).__name__}") from exc
    record_audit(session, "smtp_test_succeeded", {"recipient_count": 1 if payload.recipient else 0}, result="success", summary="SMTP 测试成功")
    session.commit()
    return {"status": "success", "message": "SMTP 测试成功"}


@app.get("/api/notification-policies")
def get_notification_policies(session: Session = Depends(get_session)) -> dict[str, object]:
    return policies_to_dict(SMTPNotificationRepository(session).get_policies())


@app.put("/api/notification-policies")
def update_notification_policies(payload: NotificationPoliciesUpdate, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        config = SMTPNotificationRepository(session).save_policies(**payload.model_dump())
    except SMTPNotificationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return policies_to_dict(config)


@app.get("/api/notification-deliveries")
def list_notification_deliveries(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    items = session.scalars(select(EmailOutboxDelivery).order_by(EmailOutboxDelivery.created_at.desc()).limit(200))
    return {"items": [delivery_to_dict(item) for item in items]}


@app.post("/api/notification-deliveries/{delivery_id}/retry")
def retry_notification_delivery(delivery_id: str, session: Session = Depends(get_session)) -> dict[str, object]:
    try:
        delivery = SMTPNotificationRepository(session).requeue_failed_delivery(delivery_id)
    except SMTPNotificationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return delivery_to_dict(delivery)


@app.get("/api/ai/config")
def ai_config_status(session: Session = Depends(get_session)) -> dict[str, Any]:
    _restore_license_state_from_database(session)
    return _ai_config_status(session)


@app.post("/api/ai/test")
def test_ai_config(session: Session = Depends(get_session)) -> dict[str, Any]:
    _restore_license_state_from_database(session)
    config = _ai_config_status(session)
    return {
        **config,
        "test_result": "ready" if config["configured"] else "not_configured",
    }


@app.get("/api/assets")
def list_assets(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    repository = AssetRepository(session)
    return {"items": [repository.to_dict(asset) for asset in repository.list()]}


@app.post("/api/assets/batch", status_code=status.HTTP_201_CREATED, response_model=AssetBatchCreateResponse)
def create_assets_batch(payload: AssetBatchCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    _require_capability("asset_write", session)
    try:
        asset_ids = AssetBatchRepository(session).create(
            payload,
            state.license_claims.max_assets if state.license_claims else None,
        )
    except AssetBatchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {"created": len(asset_ids), "asset_ids": asset_ids}


@app.get("/api/assets/import-template")
def download_asset_import_template(format: str = Query("csv")) -> Response:
    if format not in {"csv", "xlsx"}:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="模板格式仅支持 csv 或 xlsx")
    content, media_type, filename = template_bytes(format)
    disposition = f"attachment; filename=asset-import-template.{format}; filename*=UTF-8''{quote(filename)}"
    return Response(content=content, media_type=media_type, headers={"Content-Disposition": disposition})


@app.post("/api/assets/imports/preview", status_code=status.HTTP_201_CREATED, response_model=AssetImportResponse)
async def preview_asset_import(
    request: Request,
    file: UploadFile = File(...),
    mode: str = Form("create"),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    _require_capability("asset_write", session)
    if mode not in {"create", "update"}:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="导入模式仅支持 create 或 update")
    try:
        record = AssetImportRepository(session).preview(
            file.filename,
            await file.read(5 * 1024 * 1024 + 1),
            mode,
            getattr(getattr(request.state, "current_user", None), "username", None),
            state.license_claims.max_assets if state.license_claims else None,
        )
    except AssetImportError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    finally:
        await file.close()
    return import_to_dict(record)


@app.get("/api/assets/imports/{import_id}", response_model=AssetImportResponse)
def get_asset_import(import_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    try:
        return import_to_dict(AssetImportRepository(session).get(import_id))
    except AssetImportError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.post("/api/assets/imports/{import_id}/commit", response_model=AssetImportCommitResponse)
def commit_asset_import(import_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    _require_capability("asset_write", session)
    try:
        record = AssetImportRepository(session).commit(import_id, state.license_claims.max_assets if state.license_claims else None)
    except AssetImportError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    payload = import_to_dict(record)
    return {**payload, "created": record.summary["create"], "updated": record.summary["update"]}


@app.get("/api/asset-platforms")
def list_asset_platforms(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [asset_platform_to_dict(item) for item in AssetPlatformRepository(session).list()]}


@app.post("/api/asset-platforms", status_code=status.HTTP_201_CREATED)
def create_asset_platform(payload: AssetPlatformCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    _require_capability("asset_write", session)
    try:
        return asset_platform_to_dict(AssetPlatformRepository(session).create(payload))
    except AssetCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.patch("/api/asset-platforms/{platform_id}")
def update_asset_platform(platform_id: str, payload: AssetPlatformUpdate, session: Session = Depends(get_session)) -> dict[str, object]:
    _require_capability("asset_write", session)
    try:
        return asset_platform_to_dict(AssetPlatformRepository(session).update(platform_id, payload))
    except AssetCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.delete("/api/asset-platforms/{platform_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_asset_platform(platform_id: str, session: Session = Depends(get_session)) -> Response:
    _require_capability("asset_write", session)
    try:
        AssetPlatformRepository(session).delete(platform_id)
    except AssetCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/asset-nodes")
def list_asset_nodes(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": AssetNodeRepository(session).list()}


@app.post("/api/asset-nodes", status_code=status.HTTP_201_CREATED)
def create_asset_node(payload: AssetNodeCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    _require_capability("asset_write", session)
    try:
        node = AssetNodeRepository(session).create(payload)
        return {"node_id": node.node_id, "name": node.name, "parent_id": node.parent_id, "path": node.path, "asset_count": 0}
    except AssetCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.patch("/api/asset-nodes/{node_id}")
def update_asset_node(node_id: str, payload: AssetNodeUpdate, session: Session = Depends(get_session)) -> dict[str, object]:
    _require_capability("asset_write", session)
    try:
        node = AssetNodeRepository(session).update(node_id, payload)
        return {"node_id": node.node_id, "name": node.name, "parent_id": node.parent_id, "path": node.path, "asset_count": 0}
    except AssetCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.delete("/api/asset-nodes/{node_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_asset_node(node_id: str, session: Session = Depends(get_session)) -> Response:
    _require_capability("asset_write", session)
    try:
        AssetNodeRepository(session).delete(node_id)
    except AssetCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/assets", status_code=status.HTTP_201_CREATED)
def create_asset(payload: AssetCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    _require_capability("asset_write", session)
    repository = AssetRepository(session)
    if state.license_claims and repository.count() >= state.license_claims.max_assets:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="asset limit exceeded")
    try:
        asset = repository.create(payload)
    except AssetCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    state.record_audit("asset_created", {"asset_id": asset.asset_id})
    return repository.to_dict(asset)


@app.get("/api/assets/{asset_id}")
def get_asset(asset_id: str, session: Session = Depends(get_session)) -> dict[str, object]:
    repository = AssetRepository(session)
    asset = repository.get(asset_id)
    if asset is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="asset not found")
    return repository.to_dict(asset)


@app.patch("/api/assets/{asset_id}")
def update_asset(asset_id: str, payload: AssetUpdate, session: Session = Depends(get_session)) -> dict[str, object]:
    _require_capability("asset_write", session)
    repository = AssetRepository(session)
    try:
        asset = repository.update(asset_id, payload)
    except AssetCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    assert asset is not None
    return repository.to_dict(asset)


@app.delete("/api/assets/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_asset(asset_id: str, session: Session = Depends(get_session)) -> Response:
    _require_capability("asset_write", session)
    try:
        AssetRepository(session).delete(asset_id)
    except AssetCatalogError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/assets/{asset_id}/test-ssh")
def test_ssh(
    asset_id: str,
    session: Session = Depends(get_session),
    ssh_runner: SSHRemoteRunner = Depends(get_ssh_runner),
) -> dict[str, Any]:
    if AssetRepository(session).get(asset_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="asset not found")
    config_or_error = resolve_ssh_connection_config(session, asset_id)
    if isinstance(config_or_error, CommandOutput):
        output = config_or_error
        secrets: list[str | None] = []
    else:
        output = ssh_runner.run(config_or_error, "echo smartops-ssh-ok", 5)
        secrets = [config_or_error.secret, config_or_error.passphrase]
    ssh_status = "success" if output.exit_code == 0 else "failed"
    record_audit(
        session,
        "asset_ssh_tested",
        {"asset_id": asset_id, "ssh_status": ssh_status, "exit_code": output.exit_code},
        result=ssh_status,
    )
    session.commit()
    return {
        "asset_id": asset_id,
        "ssh_status": ssh_status,
        "stdout": _safe_connection_output(output.stdout, secrets),
        "stderr": _safe_connection_output(output.stderr, secrets),
        "exit_code": output.exit_code,
    }


@app.get("/api/credentials")
def list_credentials(session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    repository = CredentialRepository(session)
    return {"items": [credential_to_dict(item, binding_count=repository.binding_count(item.credential_id)) for item in repository.list()]}


@app.post("/api/credentials", status_code=status.HTTP_201_CREATED)
def create_credential(payload: CredentialCreate, session: Session = Depends(get_session)) -> dict[str, Any]:
    repository = CredentialRepository(session)
    credential = repository.create(payload)
    return credential_to_dict(credential, binding_count=0)


@app.get("/api/credentials/{credential_id}")
def get_credential(credential_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    repository = CredentialRepository(session)
    credential = repository.get(credential_id)
    if credential is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="凭据不存在")
    return credential_to_dict(credential, binding_count=repository.binding_count(credential_id))


@app.patch("/api/credentials/{credential_id}")
def update_credential(credential_id: str, payload: CredentialUpdate, session: Session = Depends(get_session)) -> dict[str, Any]:
    repository = CredentialRepository(session)
    try:
        credential = repository.update(credential_id, payload)
    except CredentialServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return credential_to_dict(credential, binding_count=repository.binding_count(credential_id))


@app.delete("/api/credentials/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_credential(credential_id: str, session: Session = Depends(get_session)) -> Response:
    try:
        CredentialRepository(session).delete(credential_id)
    except CredentialServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/assets/{asset_id}/credential-bindings")
def list_asset_credential_bindings(asset_id: str, session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    try:
        return {"items": [binding_to_dict(item) for item in AssetCredentialBindingRepository(session).list(asset_id)]}
    except CredentialServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.post("/api/assets/{asset_id}/credential-bindings", status_code=status.HTTP_201_CREATED)
def create_asset_credential_binding(
    asset_id: str,
    payload: AssetCredentialBindingCreate,
    session: Session = Depends(get_session),
) -> dict[str, object]:
    try:
        return binding_to_dict(AssetCredentialBindingRepository(session).create(asset_id, payload))
    except CredentialServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.delete("/api/assets/{asset_id}/credential-bindings/{binding_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_asset_credential_binding(asset_id: str, binding_id: str, session: Session = Depends(get_session)) -> Response:
    try:
        AssetCredentialBindingRepository(session).delete(asset_id, binding_id)
    except CredentialServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.patch("/api/assets/{asset_id}/credential-bindings/{binding_id}")
def update_asset_credential_binding(
    asset_id: str,
    binding_id: str,
    payload: AssetCredentialBindingUpdate,
    session: Session = Depends(get_session),
) -> dict[str, object]:
    try:
        return binding_to_dict(AssetCredentialBindingRepository(session).promote_default(asset_id, binding_id))
    except CredentialServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.post("/api/assets/{asset_id}/connection-tests")
def connection_test(
    asset_id: str,
    payload: ConnectionTestRequest,
    session: Session = Depends(get_session),
    ssh_runner: SSHRemoteRunner = Depends(get_ssh_runner),
) -> dict[str, object]:
    if AssetRepository(session).get(asset_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="资产不存在")
    started_at = monotonic()
    if payload.protocol != "ssh":
        _record_connection_test_audit(session, asset_id, payload.binding_id, payload.protocol, "unsupported", None, "unsupported_protocol", int((monotonic() - started_at) * 1000))
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="该协议尚不支持认证连接测试")
    config_or_error = resolve_ssh_connection_config(session, asset_id, payload.binding_id)
    if isinstance(config_or_error, CommandOutput):
        duration_ms = int((monotonic() - started_at) * 1000)
        _record_connection_test_audit(session, asset_id, payload.binding_id, "ssh", "failed", config_or_error.exit_code, "credential_unavailable", duration_ms)
        return {
            "asset_id": asset_id,
            "binding_id": payload.binding_id,
            "protocol": "ssh",
            "status": "failed",
            "exit_code": config_or_error.exit_code,
            "duration_ms": duration_ms,
            "stdout": "",
            "stderr": _safe_connection_output(config_or_error.stderr, []),
        }
    output = ssh_runner.run(config_or_error, "echo smartops-connection-ok", payload.timeout)
    test_status = "success" if output.exit_code == 0 else "failed"
    duration_ms = int((monotonic() - started_at) * 1000)
    _record_connection_test_audit(session, asset_id, payload.binding_id, "ssh", test_status, output.exit_code, None if test_status == "success" else "runner_failed", duration_ms)
    return {
        "asset_id": asset_id,
        "binding_id": payload.binding_id,
        "protocol": "ssh",
        "status": test_status,
        "exit_code": output.exit_code,
        "duration_ms": duration_ms,
        "stdout": _safe_connection_output(output.stdout, [config_or_error.secret, config_or_error.passphrase]),
        "stderr": _safe_connection_output(output.stderr, [config_or_error.secret, config_or_error.passphrase]),
    }


@app.get("/api/im/channels")
def list_im_channels(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [im_channel_to_dict(item) for item in IMChannelRepository(session).list()]}


@app.post("/api/im/channels", status_code=status.HTTP_201_CREATED)
def create_im_channel(payload: IMChannelCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    return im_channel_to_dict(IMChannelRepository(session).create(payload))


@app.post("/api/im/channels/{channel_id}/test")
def test_im_channel(channel_id: str, session: Session = Depends(get_session)) -> dict[str, str]:
    channel = IMChannelRepository(session).get(channel_id)
    if channel is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="IM channel not found")
    send_webhook(
        channel.channel_type,
        open_webhook_url(channel.webhook_url_encrypted),
        build_approval_message(
            title="SmartOps 通知接入测试",
            approval_url="本消息用于验证 IM 通道可用性，无需审批。",
            risk_level="测试",
        ),
        signing_secret=open_signing_secret(channel.signing_secret_encrypted),
    )
    record_audit(session, "im_channel_test_sent", {"channel_id": channel.channel_id, "channel_type": channel.channel_type}, source="im")
    session.commit()
    return {"channel_id": channel.channel_id, "status": "sent"}


@app.post("/api/im/commands")
def receive_im_command(
    payload: IMCommandRequest,
    session: Session = Depends(get_session),
    ai_provider: AIAnalysisProvider | None = Depends(get_ai_provider),
    playbook_executor: PlaybookCommandExecutor | None = Depends(get_playbook_command_executor),
    ssh_runner: SSHRemoteRunner = Depends(get_ssh_runner),
) -> dict[str, Any]:
    _restore_license_state_from_database(session)
    def resolve_executor(params: dict[str, Any]) -> PlaybookCommandExecutor:
        return playbook_executor or _asset_backed_playbook_executor(session, params, ssh_runner)

    return handle_im_command(session, payload, ai_provider=ai_provider, playbook_executor_factory=resolve_executor)


@app.get("/api/im/direct-connections")
def list_direct_im_connections(request: Request, session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    _require_system_admin(request, session)
    repository = DirectIMRepository(session)
    return {"items": [direct_im_connection_to_dict(item) for item in repository.list_connections()]}


@app.post("/api/im/direct-connections", status_code=status.HTTP_201_CREATED)
def create_direct_im_connection(
    payload: DirectIMConnectionCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    _require_system_admin(request, session)
    try:
        return direct_im_connection_to_dict(DirectIMRepository(session).create_connection(payload))
    except DirectIMError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@app.patch("/api/im/direct-connections/{connection_id}")
def update_direct_im_connection(
    connection_id: str,
    payload: DirectIMConnectionUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    _require_system_admin(request, session)
    try:
        connection = DirectIMRepository(session).update_connection(connection_id, payload)
    except DirectIMError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    if connection is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="消息连接不存在")
    return direct_im_connection_to_dict(connection)


@app.delete("/api/im/direct-connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_direct_im_connection(connection_id: str, request: Request, session: Session = Depends(get_session)) -> Response:
    _require_system_admin(request, session)
    if not DirectIMRepository(session).delete_connection(connection_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="消息连接不存在")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/im/direct-connections/{connection_id}/wechat/qr")
def begin_direct_wechat_qr_login(connection_id: str, request: Request, session: Session = Depends(get_session)) -> dict[str, Any]:
    _require_system_admin(request, session)
    try:
        return DirectIMRepository(session).begin_wechat_qr_login(connection_id)
    except DirectIMError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@app.post("/api/im/direct-connections/{connection_id}/wechat/qr/poll")
def poll_direct_wechat_qr_login(connection_id: str, request: Request, session: Session = Depends(get_session)) -> dict[str, Any]:
    _require_system_admin(request, session)
    try:
        return DirectIMRepository(session).poll_wechat_qr_login(connection_id)
    except DirectIMError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@app.get("/api/im/direct-bindings")
def list_direct_im_bindings(request: Request, connection_id: str | None = None, session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    _require_system_admin(request, session)
    repository = DirectIMRepository(session)
    items: list[dict[str, Any]] = []
    for binding in repository.list_bindings(connection_id):
        items.append(direct_im_binding_to_dict(binding, session.get(User, binding.user_id)))
    return {"items": items}


@app.post("/api/im/direct-bindings", status_code=status.HTTP_201_CREATED)
def create_direct_im_binding(
    payload: DirectIMBindingCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    _require_system_admin(request, session)
    try:
        binding, bind_code = DirectIMRepository(session).create_binding(payload)
    except DirectIMError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    result = direct_im_binding_to_dict(binding, session.get(User, binding.user_id))
    result["bind_code"] = bind_code
    return result


@app.delete("/api/im/direct-bindings/{binding_id}", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_direct_im_binding(binding_id: str, request: Request, session: Session = Depends(get_session)) -> Response:
    _require_system_admin(request, session)
    if not DirectIMRepository(session).deactivate_binding(binding_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="消息绑定不存在")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/internal/im/direct-messages")
def receive_direct_im_message(
    payload: DirectIMInboundMessage,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    ai_provider: AIAnalysisProvider | None = Depends(get_ai_provider),
    playbook_executor: PlaybookCommandExecutor | None = Depends(get_playbook_command_executor),
    ssh_runner: SSHRemoteRunner = Depends(get_ssh_runner),
) -> dict[str, Any]:
    _verify_im_bridge_token(authorization)
    _restore_license_state_from_database(session)

    def resolve_executor(params: dict[str, Any]) -> PlaybookCommandExecutor:
        return playbook_executor or _asset_backed_playbook_executor(session, params, ssh_runner)

    try:
        return DirectIMRepository(session).handle_inbound(
            payload,
            ai_provider=ai_provider,
            playbook_executor_factory=resolve_executor,
            agent_enqueue=enqueue_agent_task,
        )
    except DirectIMError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@app.get("/api/collection/jobs")
def list_collection_jobs(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [collection_job_to_dict(job) for job in CollectionJobRepository(session).list()]}


@app.get("/api/collection/runs")
def list_collection_runs(session: Session = Depends(get_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": [collection_run_to_dict(run) for run in CollectionRunRepository(session).list()]}


@app.get("/api/collection/runs/{run_id}")
def get_collection_run(run_id: str, session: Session = Depends(get_session)) -> dict[str, object]:
    run = CollectionRunRepository(session).get(run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="collection run not found")
    return collection_run_to_dict(run)


@app.get("/api/collection/templates")
def list_collection_templates() -> dict[str, list[dict[str, object]]]:
    return {"items": default_collection_templates()}


@app.get("/api/playbooks")
def list_playbooks() -> dict[str, list[dict[str, object]]]:
    return {"items": list_playbook_metadata()}


@app.get("/api/execution-tasks")
def list_execution_tasks(
    session: Session = Depends(get_session),
) -> dict[str, list[dict[str, Any]]]:
    return {
        "items": [
            execution_task_to_dict(item)
            for item in load_execution_tasks(session)
        ]
    }


@app.post("/api/execution-tasks", status_code=status.HTTP_201_CREATED)
def create_execution_task(
    payload: ExecutionTaskCreate,
    response: Response,
    session: Session = Depends(get_session),
    planner: ExecutionTaskPlanner = Depends(get_execution_task_planner),
    runtime_mode: str = Depends(get_agent_runtime_mode),
) -> dict[str, Any]:
    _require_capability("ai_analysis", session)
    _require_capability("playbook_execution", session)
    try:
        task, created = ExecutionTaskService(
            session,
            planner,
            runtime_mode=runtime_mode,
        ).create(payload)
    except ExecutionTaskError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return execution_task_to_dict(task)


@app.post("/api/collection/jobs", status_code=status.HTTP_201_CREATED)
def create_collection_job(payload: CollectionJobCreate, session: Session = Depends(get_session)) -> dict[str, object]:
    _require_capability("collection", session)
    repository = CollectionJobRepository(session)
    missing_assets = repository.missing_asset_ids(payload.asset_ids)
    if missing_assets:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"unknown assets: {', '.join(missing_assets)}")
    return collection_job_to_dict(repository.create(payload))


@app.post("/api/collection/jobs/{job_id}/enable")
def enable_collection_job(job_id: str, session: Session = Depends(get_session)) -> dict[str, object]:
    return _set_collection_job_enabled(job_id, True, session)


@app.post("/api/collection/jobs/{job_id}/disable")
def disable_collection_job(job_id: str, session: Session = Depends(get_session)) -> dict[str, object]:
    return _set_collection_job_enabled(job_id, False, session)


@app.post("/api/collection/jobs/{job_id}/run", status_code=status.HTTP_202_ACCEPTED)
def run_collection_job(
    job_id: str,
    session: Session = Depends(get_session),
    enqueue_agent=Depends(get_agent_task_enqueuer),
    enqueue_collection=Depends(get_collection_run_enqueuer),
    runtime_mode: str = Depends(get_agent_runtime_mode),
) -> dict[str, Any]:
    _require_capability("collection", session)
    jobs = CollectionJobRepository(session)
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"collection job not found: {job_id}")

    normalized_mode = normalize_agent_runtime_mode(runtime_mode)
    if normalized_mode == "off":
        runs = CollectionRunRepository(session)
        try:
            run = runs.create_queued(job_id=job_id, trigger_source="manual")
        except ActiveCollectionRunConflict as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该采集任务已有排队或运行中的执行记录",
            ) from exc
        try:
            enqueue_collection(run.run_id)
            runs.mark_enqueued(run.run_id, datetime.now(timezone.utc))
        except Exception as exc:
            session.rollback()
            _audit_collection_enqueue_failure(session, job_id, run.run_id, exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="采集任务暂时无法入队，系统将自动重试",
            ) from exc
        return {
            "run_id": run.run_id,
            "status": run.status,
            "trigger_source": run.trigger_source,
        }

    try:
        task, run = create_manual_observation_task(
            session,
            job,
            runtime_mode=normalized_mode,
        )
    except (ActiveCollectionRunConflict, IntegrityError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="该采集任务已有排队或运行中的执行记录",
        ) from exc
    try:
        if observation_agent_tracks_shadow(normalized_mode):
            enqueue_collection(run.run_id)
            CollectionRunRepository(session).mark_enqueued(
                run.run_id,
                datetime.now(timezone.utc),
            )
        else:
            enqueue_agent(task.task_id)
            AgentRuntimeRepository(session).mark_task_enqueued(
                task.task_id,
                datetime.now(timezone.utc),
            )
    except Exception as exc:
        session.rollback()
        _audit_collection_enqueue_failure(
            session,
            job_id,
            run.run_id,
            exc,
            task_id=task.task_id,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="采集任务暂时无法入队，系统将自动重试",
        ) from exc
    return {
        "run_id": run.run_id,
        "status": run.status,
        "trigger_source": run.trigger_source,
    }


def _audit_collection_enqueue_failure(
    session: Session,
    job_id: str,
    run_id: str,
    exc: Exception,
    *,
    task_id: str | None = None,
) -> None:
    payload = {
        "job_id": job_id,
        "run_id": run_id,
        "trigger_source": "manual",
        "error_type": type(exc).__name__,
    }
    if task_id is not None:
        payload["task_id"] = task_id
    record_audit(session, "collection_enqueue_failed", payload, result="failed")
    session.commit()


def _set_collection_job_enabled(job_id: str, enabled: bool, session: Session) -> dict[str, object]:
    _require_capability("collection", session)
    job = CollectionJobRepository(session).set_enabled(job_id, enabled)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"collection job not found: {job_id}")
    return collection_job_to_dict(job)


def _latest_display_analysis(repository: IncidentRepository, incident: Any) -> Any:
    """Select the analysis shown in the incident detail.

    In effective ``diagnosis``/``active`` mode only the newest final analysis
    for the current evidence revision is eligible; ``off``/``shadow`` keeps the
    legacy latest-analysis behavior.
    """
    if configured_agent_runtime_mode() in {"diagnosis", "active"}:
        return repository.latest_final_analysis(incident)
    return repository.latest_analysis(incident.incident_id)


def _wake_durable_diagnosis(
    session: Session,
    repository: IncidentRepository,
    incident: Any,
    *,
    data_policy: str = "controlled_raw",
) -> dict[str, Any]:
    """Wake the durable diagnosis workflow instead of a parallel legacy analysis.

    Returns the newest final analysis when present; otherwise creates or finds
    the incident's agent session and enqueues an idempotent round-zero diagnosis
    task carrying the operator-chosen ``data_policy``. No approval or execution
    is created here.
    """
    from center.backend.app.models import AgentSession, AgentTask

    existing = repository.latest_final_analysis(incident)
    if existing is not None:
        return analysis_to_dict(existing)
    runtime = AgentRuntimeRepository(session)
    agent_session = session.scalar(
        select(AgentSession)
        .where(
            AgentSession.incident_id == incident.incident_id,
            AgentSession.runtime_mode.in_({"diagnosis", "active"}),
        )
        .order_by(AgentSession.created_at.desc(), AgentSession.session_id.desc())
        .limit(1)
    )
    if agent_session is None:
        agent_session = runtime.create_session(
            kind="incident_diagnosis",
            goal=f"诊断事件 {incident.incident_id}",
            trigger_source="manual",
            incident_id=incident.incident_id,
            asset_ids=incident.asset_ids or [],
            evidence_revision=incident.evidence_revision,
            runtime_mode=configured_agent_runtime_mode(),
        )
    from center.backend.app.agents.supervisor_repository import ensure_supervisor_state

    ensure_supervisor_state(session, agent_session.session_id)
    idempotency_key = (
        f"session:{agent_session.session_id}:incident:{incident.incident_id}:revision:"
        f"{incident.evidence_revision}:diagnosis:0"
    )
    existing_task = session.scalar(
        select(AgentTask).where(AgentTask.idempotency_key == idempotency_key)
    )
    task = existing_task or runtime.enqueue_task(
        session_id=agent_session.session_id,
        agent_type="diagnosis",
        objective=f"诊断事件 {incident.incident_id}",
        input_refs={
            "incident_id": incident.incident_id,
            "evidence_revision": incident.evidence_revision,
            "diagnosis_round": 0,
            "data_policy": data_policy,
        },
        idempotency_key=idempotency_key,
    )
    # The queued payload keeps the LatestAnalysis response contract so the
    # console renders a "分析中" state instead of a misleading "无需审批".
    return {
        "incident_id": incident.incident_id,
        "status": "queued",
        "message": "诊断已受理，后台分析进行中",
        "diagnosis_task_id": task.task_id,
        "analysis_id": "",
        "summary": "AI 分析进行中，结果生成后将在事件详情中呈现。",
        "severity": incident.severity,
        "confidence": None,
        "possible_causes": [],
        "evidence": [],
        "suggested_actions": [],
        "recommended_playbooks": [],
        "need_human_approval": False,
        "approval_required": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/incidents")
def list_incidents(session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    repository = IncidentRepository(session)
    analyses_by_incident = repository.latest_analyses_by_incident()
    return {
        "items": [
            incident_to_dict(item, analyses_by_incident.get(item.incident_id))
            for item in repository.list()
        ]
    }


@app.get("/api/incidents/{incident_id}")
def get_incident(incident_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    repository = IncidentRepository(session)
    incident = repository.get(incident_id)
    if incident is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="incident not found")
    return incident_to_dict(incident, _latest_display_analysis(repository, incident))


@app.post("/api/incidents/{incident_id}/analyze")
def analyze_incident(
    incident_id: str,
    payload: AIAnalyzeRequest,
    session: Session = Depends(get_session),
    ai_provider: AIAnalysisProvider | None = Depends(get_ai_provider),
) -> dict[str, Any]:
    _require_capability("ai_analysis", session)
    repository = IncidentRepository(session)
    if configured_agent_runtime_mode() in {"diagnosis", "active"}:
        incident = repository.get(incident_id)
        if incident is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="incident not found")
        return _wake_durable_diagnosis(
            session,
            repository,
            incident,
            data_policy=payload.data_policy,
        )
    if ai_provider is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="AI provider is not configured")
    try:
        return repository.create_analysis(incident_id, payload.data_policy, ai_provider)
    except AIProviderError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@app.post("/api/incidents/{incident_id}/approval-requests", status_code=status.HTTP_201_CREATED)
def create_approval_request(
    incident_id: str,
    payload: ApprovalRequestCreate,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    _require_capability("playbook_execution", session)
    incident_repository = IncidentRepository(session)
    try:
        incident_repository.ensure_approval_is_actionable(incident_id, payload.playbook_id)
    except ApprovalEligibilityError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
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
    deliver_im_notification(
        session,
        payload.channel_id,
        build_approval_message(
            title=f"需要审批：{payload.playbook_id}",
            approval_url=_public_approval_url(token),
            risk_level=payload.risk_level,
        ),
    )
    return approval_to_dict(approval, public_approval_token=token)


@app.get("/api/approvals")
def list_approvals(session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    return {"items": [approval_to_dict(item) for item in ApprovalRepository(session).list()]}


@app.post("/api/approvals/{approval_request_id}/approve")
def approve_in_console(
    approval_request_id: str,
    session: Session = Depends(get_session),
    playbook_executor: PlaybookCommandExecutor | None = Depends(get_playbook_command_executor),
    ssh_runner: SSHRemoteRunner = Depends(get_ssh_runner),
) -> dict[str, str]:
    repository = ApprovalRepository(session)
    approval = repository.set_status(approval_request_id, "approved")
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="approval request not found")
    _finalize_approval_agent_task(session, approval_request_id, "approved")

    # Agent 接管执行时，enqueue execution task 到 agent-runtime 队列
    if _execution_agent_active() and approval.agent_task_id:
        return _enqueue_execution_task(session, approval)

    action_run = repository.create_action_run(approval_request_id)
    executor = playbook_executor or _asset_backed_playbook_executor(session, approval.params or {}, ssh_runner)
    summary = execute_playbook(approval.playbook_id, params=_playbook_params(approval.params or {}), executor=executor)
    repository.complete_action_run(action_run.action_run_id, summary)
    return {"approval_request_id": approval_request_id, "status": "approved"}


@app.post("/api/approvals/{approval_request_id}/reject")
def reject_in_console(approval_request_id: str, session: Session = Depends(get_session)) -> dict[str, str]:
    approval = ApprovalRepository(session).set_status(approval_request_id, "rejected")
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="approval request not found")
    _finalize_approval_agent_task(session, approval_request_id, "rejected")
    return {"approval_request_id": approval_request_id, "status": "rejected"}


@app.post("/api/public/approvals/{token}")
def public_approval(
    token: str,
    payload: PublicApprovalDecision,
    request: Request,
    user_agent: str | None = Header(default=None),
    session: Session = Depends(get_session),
    playbook_executor: PlaybookCommandExecutor | None = Depends(get_playbook_command_executor),
    ssh_runner: SSHRemoteRunner = Depends(get_ssh_runner),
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
    approval, action_run = decided
    _finalize_approval_agent_task(session, decision.approval_request_id, approval.status)
    if payload.action == "approve":
        # Agent 接管执行时，更新 action_run_id 并 enqueue execution task
        if _execution_agent_active() and approval.agent_task_id:
            return _enqueue_execution_task(
                session,
                approval,
                action_run_id=action_run.action_run_id,
            )
        executor = playbook_executor or _asset_backed_playbook_executor(session, approval.params or {}, ssh_runner)
        summary = execute_playbook(approval.playbook_id, params=_playbook_params(approval.params or {}), executor=executor)
        ApprovalRepository(session).complete_action_run(action_run.action_run_id, summary)
    return {"approval_request_id": decision.approval_request_id, "status": approval.status}


@app.get("/api/public/approvals/{token}")
def get_public_approval(token: str, session: Session = Depends(get_session)) -> dict[str, str]:
    try:
        preview = state.approval_tokens().inspect(token)
    except ApprovalTokenError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    approval = ApprovalRepository(session).get(preview.approval_request_id)
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="approval request not found")
    return {
        "approval_request_id": approval.approval_request_id,
        "playbook_id": approval.playbook_id,
        "risk_level": approval.risk_level,
        "status": approval.status,
        "approval_group": approval.approval_group,
        "action": preview.action,
    }


@app.get("/api/action-runs")
def list_action_runs(session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    return {"items": [action_run_to_dict(item) for item in ApprovalRepository(session).list_action_runs()]}


def _operation_filters(
    start: datetime | None,
    end: datetime | None,
    actor: str | None,
    object_filter: str | None,
    source: str | None,
    action: str | None,
    result: str | None,
) -> OperationFilters:
    if start is not None and end is not None and start >= end:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="结束时间必须晚于开始时间")
    return OperationFilters(
        start=start,
        end=end,
        actor=actor,
        object=object_filter,
        source=source,
        action=action,
        result=result,
    )


@app.get("/api/operations")
def list_operations(
    start: datetime | None = None,
    end: datetime | None = None,
    actor: str | None = None,
    object_filter: str | None = Query(default=None, alias="object"),
    source: str | None = None,
    action: str | None = None,
    result: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    filters = _operation_filters(start, end, actor, object_filter, source, action, result)
    items, total = OperationRepository(session).list(filters, page, page_size)
    return {
        "items": [audit_log_to_dict(item) for item in items],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@app.get("/api/operations/export")
def export_operations(
    start: datetime | None = None,
    end: datetime | None = None,
    actor: str | None = None,
    object_filter: str | None = Query(default=None, alias="object"),
    source: str | None = None,
    action: str | None = None,
    result: str | None = None,
    session: Session = Depends(get_session),
) -> Response:
    filters = _operation_filters(start, end, actor, object_filter, source, action, result)
    content = operations_csv(OperationRepository(session).all(filters))
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="smartops-operations.csv"'},
    )


@app.get("/api/operations/{audit_id}")
def get_operation(audit_id: int, session: Session = Depends(get_session)) -> dict[str, Any]:
    record = OperationRepository(session).get(audit_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="操作记录不存在")
    return audit_log_to_dict(record, include_payload=True)


@app.get("/api/reports/weekly")
def list_weekly_reports(session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    return {"items": [weekly_report_to_dict(item) for item in WeeklyReportRepository(session).list()]}


@app.post("/api/reports/weekly/run", status_code=status.HTTP_201_CREATED)
def run_weekly_report(
    payload: WeeklyReportRunRequest | None = None,
    target_date: date | None = None,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    _require_capability("weekly_report", session)
    selected_date = payload.target_date if payload and payload.target_date else target_date
    return weekly_report_to_dict(WeeklyReportRepository(session).generate(target_date=selected_date, source="manual"))


@app.get("/api/reports/weekly/{report_id}/export")
def export_weekly_report(
    report_id: str,
    format: str = Query(default="markdown", pattern="^(markdown|html)$"),
    session: Session = Depends(get_session),
) -> Response:
    report = WeeklyReportRepository(session).get(report_id)
    if report is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="周报不存在")
    if format == "html":
        content = weekly_report_to_dict(report)["content_html"]
        media_type = "text/html; charset=utf-8"
        suffix = "html"
    else:
        content = report.content_markdown
        media_type = "text/markdown; charset=utf-8"
        suffix = "md"
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{report.report_id}.{suffix}"'},
    )


@app.get("/api/reports/weekly/{report_id}")
def get_weekly_report(report_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    report = WeeklyReportRepository(session).get(report_id)
    if report is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="周报不存在")
    return weekly_report_to_dict(report)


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


def _restore_license_state_from_database(session: Session) -> None:
    record = LicenseStatusRepository(session).latest()
    if record is None:
        return
    state.license_claims = LicenseClaims.from_payload(record.token_payload)
    last_heartbeat_at = record.last_heartbeat_at
    if last_heartbeat_at is not None and last_heartbeat_at.tzinfo is None:
        last_heartbeat_at = last_heartbeat_at.replace(tzinfo=timezone.utc)
    state.last_heartbeat_at = last_heartbeat_at


def _parse_cloud_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _require_capability(capability: str, session: Session | None = None) -> None:
    if session is not None:
        _restore_license_state_from_database(session)
    license_state = state.license_state()
    if not license_state.can(capability):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"license does not allow {capability}: {license_state.reason}")


def _record_connection_test_audit(
    session: Session,
    asset_id: str,
    binding_id: str | None,
    protocol: str,
    test_status: str,
    exit_code: int | None,
    error_category: str | None,
    duration_ms: int,
) -> None:
    record_audit(
        session,
        "asset_connection_tested",
        {
            "asset_id": asset_id,
            "binding_id": binding_id,
            "protocol": protocol,
            "status": test_status,
            "exit_code": exit_code,
            "error_category": error_category,
            "duration_ms": duration_ms,
        },
        result=test_status,
    )
    session.commit()


def _safe_connection_output(value: str, secrets: list[str | None], limit: int = 4096) -> str:
    for secret in secrets:
        if secret:
            value = value.replace(secret, "***")
    return value[:limit]


def _ai_config_status(session: Session) -> dict[str, Any]:
    installation_token = None
    if state.license_claims is not None:
        installation_token = LicenseStatusRepository(session).get_signed_license_token(state.license_claims.installation_id)
    configured = bool(installation_token and state.license_state().can("ai_analysis"))
    return {
        "configured": configured,
        "status": "ready" if configured else "not_configured",
        "provider": "smartops_managed",
        "provider_label": "SmartOps 托管 AI",
        "credential_policy": "cloud_managed",
        "customer_visible_secret": False,
        "model_alias": "托管模型" if configured else "待开通",
        "message": (
            "托管 AI 服务已启用：可以在事件页发起 AI 分析。"
            if configured
            else "托管 AI 服务未启用：请联系 SmartOps 云授权后台开通。"
        ),
    }


def _public_approval_url(token: str) -> str:
    base_url = os.getenv("SMARTOPS_PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
    return f"{base_url}/api/public/approvals/{token}"


def _finalize_approval_agent_task(session: Session, approval_request_id: str, status: str) -> None:
    from center.backend.app.agents.approval import finalize_approval_agent_task

    finalize_approval_agent_task(session, approval_request_id, status)


def _execution_agent_active() -> bool:
    """检查执行验证 Agent 是否应接管 Playbook 执行。

    仅在有效配置和审批阶段都达到 active 时接管执行链路。
    """
    return action_agents_take_over(configured_agent_runtime_mode())


def _enqueue_execution_task(
    session: Session,
    approval: Any,
    *,
    action_run_id: str | None = None,
) -> dict[str, str]:
    """审批通过后创建执行 Agent 任务并投递到 agent-runtime 队列。

    执行 Agent 负责重验快照 → Guard 检查 → 创建 ActionRun →
    投递到 agent-actions 队列 → actions worker 执行。
    """
    from center.backend.app.agents.repository import AgentRuntimeRepository
    from center.backend.app.agents.worker import enqueue_agent_task
    from center.backend.app.models import AgentTask

    repository = AgentRuntimeRepository(session)
    approval_task = session.get(AgentTask, approval.agent_task_id)
    if approval_task is None:
        raise ValueError("approval agent task does not exist")
    resolved_action_run_id = action_run_id or f"act_{approval.approval_request_id}"
    task = repository.enqueue_task(
        approval_task.session_id,
        "execution_verification",
        "执行 Playbook",
        {
            "approval_request_id": approval.approval_request_id,
            "action_run_id": resolved_action_run_id,
        },
        f"execution:{approval.approval_request_id}",
    )
    enqueue_agent_task(task.task_id)
    return {
        "approval_request_id": approval.approval_request_id,
        "action_run_id": resolved_action_run_id,
        "status": "queued",
    }


def _asset_backed_playbook_executor(session: Session, params: dict[str, Any], ssh_runner: SSHRemoteRunner) -> PlaybookCommandExecutor:
    asset_id = str(params.get("asset_id") or params.get("target_asset_id") or "")
    if not asset_id:
        return unavailable_playbook_executor
    ssh_executor = DatabaseSSHCommandExecutor(session, ssh_runner)

    def run(command: str, timeout: int):
        output = ssh_executor(asset_id, command, timeout)
        return CommandResult(
            command=command,
            stdout=output.stdout,
            stderr=output.stderr,
            exit_code=output.exit_code,
        )

    return run


def _playbook_params(params: dict[str, Any]) -> dict[str, str]:
    return {str(key): str(value) for key, value in params.items() if key not in {"asset_id", "target_asset_id"}}
