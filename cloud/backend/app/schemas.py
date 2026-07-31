from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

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
    endpoint: str = Field(min_length=1, max_length=1024)
    api_key: str = Field(min_length=1, max_length=2048)
    adapter_type: Literal["openai_compatible"] = "openai_compatible"
    upstream_model_id: str = Field(min_length=1, max_length=255)
    display_name: str = Field(min_length=1, max_length=255)
    capabilities: list[str] = Field(default_factory=list)
    enabled: bool = True
    structured_output_mode: Literal["json_schema", "json_object"] = "json_object"


class AIModelUpdate(BaseModel):
    provider_name: str | None = Field(default=None, min_length=1, max_length=255)
    endpoint: str | None = Field(default=None, min_length=1, max_length=1024)
    api_key: str | None = Field(default=None, max_length=2048)
    adapter_type: Literal["openai_compatible"] | None = None
    upstream_model_id: str | None = Field(default=None, min_length=1, max_length=255)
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
