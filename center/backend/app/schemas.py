from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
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


class AssetCreate(BaseModel):
    hostname: str
    ip: str
    ssh_port: int = Field(default=22, ge=1, le=65535)
    asset_type: Literal["host_linux", "nginx", "caddy"]
    os_type: str = "linux"
    vendor: str | None = None
    credential_id: str | None = None
    tags: list[str] = Field(default_factory=list)


class CredentialCreate(BaseModel):
    name: str
    username: str
    auth_type: Literal["password", "private_key"]
    secret_ref: str


class IMChannelCreate(BaseModel):
    channel_type: Literal["feishu", "dingtalk", "wecom"]
    webhook_url: str
    signing_secret: str | None = None
    enabled: bool = True


class IMCommandRequest(BaseModel):
    channel_type: Literal["feishu", "dingtalk", "wecom"]
    channel_id: str
    conversation_id: str
    sender_id: str
    text: str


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
    playbook_id: str
    risk_level: Literal["R1"]
    channel_id: str
    approval_group: str
    params: dict[str, Any] = Field(default_factory=dict)


class PublicApprovalDecision(BaseModel):
    action: Literal["approve", "reject"]


class AIAnalyzeRequest(BaseModel):
    data_policy: Literal["strict", "controlled_raw", "full_raw_authorized"] = "controlled_raw"
