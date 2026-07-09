from __future__ import annotations

from pydantic import BaseModel, Field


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
    context: dict
