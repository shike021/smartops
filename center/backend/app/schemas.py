from __future__ import annotations

from datetime import date
from email.utils import parseaddr
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_core import PydanticCustomError

from center.backend.app.services.collection_jobs import (
    DEFAULT_COLLECTION_TIMEZONE,
    InvalidCollectionScheduleError,
    InvalidCollectionTimezoneError,
    validate_collection_schedule,
)


class LicenseActivateRequest(BaseModel):
    signed_license_token: str


class LicenseKeyActivateRequest(BaseModel):
    license_key: str
    machine_fingerprint_hash: str
    center_version: str = "0.1.0"
    asset_count: int = 0


class LicenseStatusResponse(BaseModel):
    status: str
    reason: str
    max_assets: int | None = None
    enabled_features: list[str] = Field(default_factory=list)
    allowed_modes: list[str] = Field(default_factory=list)


UserRole = Literal["system_admin", "operations_user"]


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    password: str = Field(min_length=8, max_length=128)
    role: UserRole

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        return value.strip()


class UserUpdate(BaseModel):
    role: UserRole | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def require_change(self) -> UserUpdate:
        if self.role is None and self.is_active is None:
            raise PydanticCustomError("user_update", "至少提供一个要修改的字段")
        return self


class UserPasswordReset(BaseModel):
    password: str = Field(min_length=8, max_length=128)


RiskPolicyLevel = Literal["R0", "R1", "R2", "R3", "R4"]
ExecutionRiskLevel = Literal["R0", "R1", "R2", "R3"]


class RiskLevelPolicyUpdate(BaseModel):
    level: RiskPolicyLevel
    name: str = Field(min_length=2, max_length=32)
    description: str = Field(min_length=4, max_length=240)
    execution_mode: Literal["auto", "approval", "blocked", "offline"]
    approval_role: Literal["none", "operations_user", "system_admin", "dual_control", "offline"]
    max_assets: int = Field(ge=0, le=50)
    max_tool_calls: int = Field(ge=0, le=16)
    grant_ttl_minutes: int = Field(ge=0, le=15)
    max_privilege: Literal["none", "read", "controlled_write", "privileged"]


class RiskPolicyDraftUpdate(BaseModel):
    levels: list[RiskLevelPolicyUpdate] = Field(min_length=5, max_length=5)


class RiskPolicySimulationRequest(BaseModel):
    suggested_risk: ExecutionRiskLevel
    tool_risk: ExecutionRiskLevel
    command_policy_risk: ExecutionRiskLevel
    asset_criticality_risk: ExecutionRiskLevel
    actor_permission_risk: ExecutionRiskLevel
    asset_count: int = Field(ge=1, le=1000)
    use_draft: bool = False


class WeeklyReportRunRequest(BaseModel):
    target_date: date | None = None


class SMTPConfigurationUpdate(BaseModel):
    host: str
    port: int = Field(ge=1, le=65535)
    tls_mode: Literal["none", "starttls", "smtps"] = "starttls"
    username: str | None = None
    password: str | None = None
    sender: str
    reply_to: str | None = None
    enabled: bool = True

    @field_validator("host")
    @classmethod
    def normalize_host(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or any(character.isspace() for character in normalized):
            raise PydanticCustomError("smtp_host", "SMTP 服务器地址无效")
        return normalized

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str | None) -> str | None:
        return value.strip() if value and value.strip() else None

    @field_validator("sender", "reply_to")
    @classmethod
    def validate_email_address(cls, value: str | None) -> str | None:
        return _validated_email(value, "邮件地址") if value else None

    @model_validator(mode="after")
    def validate_authentication(self) -> SMTPConfigurationUpdate:
        if self.password and not self.username:
            raise PydanticCustomError("smtp_auth", "填写 SMTP 密码时必须同时填写登录账号")
        return self


class SMTPTestRequest(BaseModel):
    recipient: str | None = None

    @field_validator("recipient")
    @classmethod
    def validate_recipient(cls, value: str | None) -> str | None:
        return _validated_email(value, "测试收件地址") if value else None


class NotificationPoliciesUpdate(BaseModel):
    recipient_groups: dict[str, list[str]] = Field(default_factory=dict)
    event_groups: dict[str, list[str]] = Field(default_factory=dict)
    enabled_events: dict[str, bool] = Field(default_factory=dict)

    @field_validator("recipient_groups")
    @classmethod
    def validate_recipient_groups(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for name, recipients in value.items():
            normalized_name = str(name).strip()
            if not normalized_name:
                raise PydanticCustomError("recipient_group", "收件组名称不能为空")
            result[normalized_name] = [_validated_email(recipient, "收件地址") for recipient in recipients]
        return result


def _validated_email(value: str, label: str) -> str:
    normalized = value.strip()
    display_name, address = parseaddr(normalized)
    if (
        not normalized
        or display_name
        or address != normalized
        or address.count("@") != 1
        or any(character.isspace() for character in address)
    ):
        raise PydanticCustomError("email_address", f"{label}格式无效")
    local_part, domain = address.rsplit("@", maxsplit=1)
    if not local_part or not domain or domain.startswith(".") or domain.endswith("."):
        raise PydanticCustomError("email_address", f"{label}格式无效")
    return address


AssetCategory = Literal["host", "network", "database", "middleware", "container", "cloud", "web"]
CapabilityLevel = Literal["inventory", "inspection", "execution"]


class AssetPlatformCreate(BaseModel):
    platform_id: str
    name: str
    category: AssetCategory
    protocols: list[str] = Field(default_factory=list)
    default_port: int | None = Field(default=None, ge=1, le=65535)
    field_schema: dict[str, Any] = Field(default_factory=dict)
    capability_level: CapabilityLevel = "inventory"
    enabled: bool = True


class AssetPlatformUpdate(BaseModel):
    name: str | None = None
    category: AssetCategory | None = None
    protocols: list[str] | None = None
    default_port: int | None = Field(default=None, ge=1, le=65535)
    field_schema: dict[str, Any] | None = None
    capability_level: CapabilityLevel | None = None
    enabled: bool | None = None


class AssetNodeCreate(BaseModel):
    node_id: str | None = None
    name: str
    parent_id: str | None = "node_default"

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not value.strip() or "/" in value:
            raise PydanticCustomError("asset_node_name", "节点名称不能为空且不能包含 /")
        return value.strip()


class AssetNodeUpdate(BaseModel):
    name: str | None = None
    parent_id: str | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "/" in value):
            raise PydanticCustomError("asset_node_name", "节点名称不能为空且不能包含 /")
        return value.strip() if value is not None else None


class AssetCreate(BaseModel):
    hostname: str
    ip: str
    ssh_port: int = Field(default=22, ge=1, le=65535)
    asset_type: str | None = None
    platform_id: str | None = None
    node_id: str | None = None
    os_type: str = "linux"
    vendor: str | None = None
    credential_id: str | None = None
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_platform_reference(self) -> AssetCreate:
        if not self.asset_type and not self.platform_id:
            raise PydanticCustomError("asset_platform", "必须提供资产类型或资产平台")
        return self


class AssetUpdate(BaseModel):
    hostname: str | None = None
    ip: str | None = None
    ssh_port: int | None = Field(default=None, ge=1, le=65535)
    asset_type: str | None = None
    platform_id: str | None = None
    node_id: str | None = None
    os_type: str | None = None
    credential_id: str | None = None
    tags: list[str] | None = None

    @model_validator(mode="after")
    def require_matching_platform_references(self) -> AssetUpdate:
        if self.asset_type and self.platform_id and self.asset_type != self.platform_id:
            raise PydanticCustomError("asset_platform", "资产类型与资产平台必须一致")
        return self


class AssetImportNormalizedAsset(BaseModel):
    asset_id: str
    hostname: str
    ip: str
    ssh_port: int | None
    platform_id: str
    node_path: str
    os_type: str
    tags: list[str] = Field(default_factory=list)
    credential_id: str


class AssetImportRowResponse(BaseModel):
    row_number: int
    action: Literal["create", "update"]
    status: Literal["valid", "invalid"]
    errors: list[str] = Field(default_factory=list)
    asset: AssetImportNormalizedAsset


class AssetImportSummaryResponse(BaseModel):
    total: int
    valid: int
    invalid: int
    create: int
    update: int


class AssetImportResponse(BaseModel):
    import_id: str
    mode: Literal["create", "update"]
    status: Literal["previewed", "expired", "committing", "committed", "failed"]
    rows: list[AssetImportRowResponse]
    summary: AssetImportSummaryResponse
    created_at: str
    expires_at: str
    committed_at: str | None
    asset_ids: list[str]


class AssetImportCommitResponse(AssetImportResponse):
    created: int
    updated: int


class AssetBatchItem(BaseModel):
    hostname: str
    ip: str
    login_port: int = Field(default=22, ge=1, le=65535)
    username: str | None = None
    password: SecretStr | None = None
    credential_id: str | None = None
    platform_id: str | None = None
    node_id: str | None = None
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_one_credential_source(self) -> AssetBatchItem:
        saved_credential = bool(self.credential_id and self.credential_id.strip())
        manual_username = bool(self.username and self.username.strip())
        manual_password = bool(self.password and self.password.get_secret_value())
        if saved_credential and (manual_username or manual_password):
            raise PydanticCustomError("asset_credential", "已有凭据与手工账号密码只能选择一种")
        if not saved_credential and not (manual_username and manual_password):
            raise PydanticCustomError("asset_credential", "请输入账号密码或选择已有凭据")
        return self


class AssetBatchCreate(BaseModel):
    items: list[AssetBatchItem] = Field(min_length=1, max_length=500)


class AssetBatchCreateResponse(BaseModel):
    created: int
    batch_id: str
    asset_ids: list[str]
    discovery_job_ids: list[str]
    discovery_status: Literal["queued"] = "queued"


class AssetDiscoveryJobResponse(BaseModel):
    job_id: str
    batch_id: str
    asset_id: str
    requested_port: int
    status: Literal["queued", "running", "succeeded", "partial", "failed"]
    detected_protocol: str | None
    detected_port: int | None
    detected_os_family: str | None
    detected_os_name: str | None
    detected_os_version: str | None
    failure_category: str | None
    attempts: list[dict[str, object]]
    created_at: str
    updated_at: str
    completed_at: str | None


class AssetDiscoveryBatchResponse(BaseModel):
    batch_id: str
    status: Literal["queued", "running", "succeeded", "partial", "failed"]
    jobs: list[AssetDiscoveryJobResponse]


CredentialType = Literal["password", "private_key", "token", "api_key", "database", "cloud_access_key"]


class CredentialCreate(BaseModel):
    name: str
    username: str = ""
    auth_type: CredentialType
    secret_ref: str | None = None
    secret: dict[str, str] | None = None

    @model_validator(mode="after")
    def validate_secret(self) -> CredentialCreate:
        if (self.secret_ref is None) == (self.secret is None):
            raise PydanticCustomError("credential_secret", "必须提供 secret 或兼容的 secret_ref")
        if self.secret_ref is not None:
            if self.auth_type not in {"password", "private_key"}:
                raise PydanticCustomError("credential_secret", "secret_ref 仅支持 password 和 private_key")
            if not self.secret_ref:
                raise PydanticCustomError("credential_secret", "secret_ref 不能为空")
        if self.secret is not None:
            validate_credential_secret(self.auth_type, self.secret)
        return self


class CredentialUpdate(BaseModel):
    name: str | None = None
    username: str | None = None
    is_active: bool | None = None
    secret: dict[str, str] | None = None


class AssetCredentialBindingCreate(BaseModel):
    credential_id: str
    protocol: str
    purpose: str = "default"
    username_override: str | None = None
    is_default: bool = False

    @field_validator("protocol", "purpose")
    @classmethod
    def normalize_binding_value(cls, value: str) -> str:
        value = value.strip().lower()
        if not value:
            raise PydanticCustomError("credential_binding", "协议和用途不能为空")
        return value


class AssetCredentialBindingUpdate(BaseModel):
    is_default: Literal[True]


class ConnectionTestRequest(BaseModel):
    binding_id: str | None = None
    protocol: str = "ssh"
    timeout: int = Field(default=10, ge=1, le=60)

    @field_validator("protocol")
    @classmethod
    def normalize_protocol(cls, value: str) -> str:
        value = value.strip().lower()
        if not value:
            raise PydanticCustomError("connection_protocol", "协议不能为空")
        return value


def validate_credential_secret(credential_type: CredentialType, secret: dict[str, str]) -> None:
    required_keys = {
        "password": {"password"},
        "private_key": {"private_key"},
        "token": {"token"},
        "api_key": {"api_key"},
        "database": {"password"},
        "cloud_access_key": {"access_key_id", "secret_access_key"},
    }[credential_type]
    optional_keys = {
        "password": set(),
        "private_key": {"passphrase"},
        "token": set(),
        "api_key": set(),
        "database": {"database"},
        "cloud_access_key": {"session_token"},
    }[credential_type]
    keys = set(secret)
    if not required_keys.issubset(keys) or not keys.issubset(required_keys | optional_keys):
        raise PydanticCustomError("credential_secret", "凭据密钥字段与凭据类型不匹配")
    if any(not value for value in secret.values()):
        raise PydanticCustomError("credential_secret", "凭据密钥字段不能为空")


class IMChannelCreate(BaseModel):
    channel_type: Literal["feishu", "dingtalk", "wecom"]
    webhook_url: str
    signing_secret: str | None = None
    enabled: bool = True


class IMCommandRequest(BaseModel):
    channel_type: Literal["feishu", "dingtalk", "wecom", "qq", "wechat"]
    channel_id: str
    conversation_id: str
    sender_id: str
    text: str


class DirectIMConnectionCreate(BaseModel):
    platform: Literal["qq", "wechat"]
    name: str = Field(min_length=1, max_length=128)
    config: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class DirectIMConnectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    config: dict[str, str] | None = None
    enabled: bool | None = None

    @model_validator(mode="after")
    def require_change(self) -> DirectIMConnectionUpdate:
        if self.name is None and self.config is None and self.enabled is None:
            raise PydanticCustomError("direct_im_connection", "至少提供一个要修改的字段")
        return self


class DirectIMBindingCreate(BaseModel):
    connection_id: str
    user_id: int


class DirectIMInboundMessage(BaseModel):
    connection_id: str
    event_id: str = Field(min_length=1, max_length=255)
    sender_id: str = Field(min_length=1, max_length=255)
    conversation_id: str = Field(min_length=1, max_length=255)
    sender_name: str | None = Field(default=None, max_length=255)
    context_token: str | None = Field(default=None, max_length=4096)
    text: str = Field(min_length=1, max_length=4000)


class CollectionJobCreate(BaseModel):
    name: str
    asset_ids: list[str]
    template_id: str
    schedule: str = "manual"
    timezone: str = DEFAULT_COLLECTION_TIMEZONE

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            validate_collection_schedule("manual", value)
        except InvalidCollectionTimezoneError as exc:
            raise PydanticCustomError("collection_timezone", str(exc)) from exc
        return value

    @model_validator(mode="after")
    def validate_schedule(self) -> CollectionJobCreate:
        try:
            validate_collection_schedule(self.schedule, self.timezone)
        except InvalidCollectionScheduleError as exc:
            raise PydanticCustomError("collection_schedule", str(exc)) from exc
        return self


class ApprovalRequestCreate(BaseModel):
    playbook_id: str | None = None
    capability_id: str | None = None
    risk_level: Literal["R1", "R2"]
    channel_id: str
    approval_group: str
    params: dict[str, Any] = Field(default_factory=dict)
    action_snapshot: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_execution_reference(self) -> "ApprovalRequestCreate":
        if bool(self.playbook_id) == bool(self.capability_id):
            raise ValueError("审批必须且只能绑定一个执行工具或旧版 Playbook")
        return self


class ExecutionTaskCreate(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]+$")
    description: str = Field(min_length=1, max_length=2000)
    asset_ref: str | None = Field(default=None, max_length=255)


class ExecutionTaskMessage(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    asset_ref: str | None = Field(default=None, max_length=255)


class ActionRunReconcile(BaseModel):
    outcome: Literal["confirmed_success", "confirmed_failed"]
    note: str = Field(min_length=1, max_length=500)


class PublicApprovalDecision(BaseModel):
    action: Literal["approve", "reject"]


class AIAnalyzeRequest(BaseModel):
    data_policy: Literal["strict", "controlled_raw", "full_raw_authorized"] = "controlled_raw"
