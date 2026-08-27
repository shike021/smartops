from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from aiops_common.agent_contracts import AgentWorkload


class LicenseCreate(BaseModel):
    customer_id: str
    partner_id: str
    max_assets: int = Field(ge=1, le=500)
    enabled_features: list[str]
    allowed_modes: list[str]
    expires_in_days: int = Field(default=365, ge=1)


class InstallationActivate(BaseModel):
    license_key: str
    machine_fingerprint_hash: str
    center_version: str
    asset_count: int = 0


class InstallationHeartbeat(BaseModel):
    asset_count: int
    center_version: str
    enabled_features: list[str]


class CloudAIAnalyzeRequest(BaseModel):
    workload: AgentWorkload = "incident_diagnosis"
    request_id: str | None = Field(default=None, max_length=64)
    schema_version: Literal["v1"] = "v1"
    context: dict[str, Any]


class AIModelCreate(BaseModel):
    provider_name: str = Field(min_length=1, max_length=255)
    endpoint: str | None = Field(default=None, min_length=1, max_length=1024)
    api_key: str | None = Field(default=None, min_length=1, max_length=2048)
    auth_type: Literal["api_key", "chatgpt_device_code"] = "api_key"
    adapter_type: Literal["openai_compatible", "codex_app_server"] = "openai_compatible"
    upstream_model_id: str = Field(min_length=1, max_length=255)
    reasoning_effort: str | None = Field(default=None, min_length=1, max_length=32)
    service_tier: str | None = Field(default=None, min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=255)
    capabilities: list[str] = Field(default_factory=list)
    enabled: bool = True
    structured_output_mode: Literal["json_schema", "json_object"] = "json_object"

    @model_validator(mode="after")
    def validate_authentication(self) -> "AIModelCreate":
        if self.auth_type == "api_key":
            if not self.api_key:
                raise ValueError("API Key 认证必须提供 API Key")
            if not self.endpoint:
                raise ValueError("API Key 认证必须提供接口基础地址")
            if self.adapter_type != "openai_compatible":
                raise ValueError("API Key 认证仅支持 OpenAI 兼容适配器")
            if self.reasoning_effort or self.service_tier:
                raise ValueError("API Key 认证不使用 ChatGPT 推理强度或服务速度档位")
        elif self.adapter_type != "codex_app_server":
            raise ValueError("ChatGPT 网页验证必须使用 Codex App Server 适配器")
        return self


class AIModelUpdate(BaseModel):
    provider_name: str | None = Field(default=None, min_length=1, max_length=255)
    endpoint: str | None = Field(default=None, min_length=1, max_length=1024)
    api_key: str | None = Field(default=None, max_length=2048)
    auth_type: Literal["api_key", "chatgpt_device_code"] | None = None
    adapter_type: Literal["openai_compatible", "codex_app_server"] | None = None
    upstream_model_id: str | None = Field(default=None, min_length=1, max_length=255)
    reasoning_effort: str | None = Field(default=None, min_length=1, max_length=32)
    service_tier: str | None = Field(default=None, min_length=1, max_length=64)
    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    capabilities: list[str] | None = None
    enabled: bool | None = None
    is_global_default: bool | None = None
    structured_output_mode: Literal["json_schema", "json_object"] | None = None


class LicenseAIModelsUpdate(BaseModel):
    model_ids: list[str] = Field(min_length=1)
    default_model_id: str = Field(min_length=1, max_length=64)


class AIModelRouteCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    workload: AgentWorkload = "incident_diagnosis"
    enabled: bool = True


class AIModelRouteUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    workload: AgentWorkload | None = None
    enabled: bool | None = None


class AIModelRouteTargetInput(BaseModel):
    model_id: str = Field(min_length=1, max_length=64)
    priority: int = Field(ge=1, le=100)


class AIModelRouteTargetsUpdate(BaseModel):
    targets: list[AIModelRouteTargetInput] = Field(min_length=1, max_length=10)


class LicenseAIModelRoutesUpdate(BaseModel):
    route_ids: list[str] = Field(min_length=1, max_length=20)
    default_route_id: str = Field(min_length=1, max_length=64)
    workload_routes: dict[str, str] = Field(default_factory=dict)
