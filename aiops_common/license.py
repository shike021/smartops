from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from aiops_common.crypto import b64url_decode, b64url_encode, canonical_json, constant_time_equal, hmac_signature


class LicenseTokenError(ValueError):
    pass


@dataclass(frozen=True)
class LicenseClaims:
    license_id: str
    customer_id: str
    partner_id: str
    installation_id: str
    max_assets: int
    enabled_features: list[str]
    allowed_modes: list[str]
    issued_at: datetime
    expires_at: datetime
    grace_period_days: int

    def to_payload(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["issued_at"] = self.issued_at.astimezone(timezone.utc).isoformat()
        payload["expires_at"] = self.expires_at.astimezone(timezone.utc).isoformat()
        return payload

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "LicenseClaims":
        return cls(
            license_id=payload["license_id"],
            customer_id=payload["customer_id"],
            partner_id=payload["partner_id"],
            installation_id=payload["installation_id"],
            max_assets=int(payload["max_assets"]),
            enabled_features=list(payload["enabled_features"]),
            allowed_modes=list(payload["allowed_modes"]),
            issued_at=_parse_datetime(payload["issued_at"]),
            expires_at=_parse_datetime(payload["expires_at"]),
            grace_period_days=int(payload["grace_period_days"]),
        )


@dataclass(frozen=True)
class LicenseState:
    status: str
    reason: str
    allowed_capabilities: frozenset[str]

    def can(self, capability: str) -> bool:
        return capability in self.allowed_capabilities


class LicensePolicy:
    def __init__(self, now: datetime | None = None, heartbeat_timeout: timedelta = timedelta(hours=24)) -> None:
        self.now = now or datetime.now(timezone.utc)
        self.heartbeat_timeout = heartbeat_timeout

    def evaluate(self, claims: LicenseClaims, last_heartbeat_at: datetime | None) -> LicenseState:
        if self.now > claims.expires_at:
            return LicenseState("read_only", "license_expired", frozenset({"read"}))

        if last_heartbeat_at is None:
            return LicenseState("grace", "heartbeat_missing", frozenset({"read", "collection", "weekly_report"}))

        heartbeat_age = self.now - last_heartbeat_at
        if heartbeat_age <= self.heartbeat_timeout:
            return LicenseState("active", "heartbeat_ok", frozenset({"read", *claims.enabled_features, "asset_write"}))

        grace_limit = self.heartbeat_timeout + timedelta(days=claims.grace_period_days)
        if heartbeat_age <= grace_limit:
            return LicenseState("grace", "heartbeat_late", frozenset({"read", "collection", "weekly_report"}))

        return LicenseState("read_only", "grace_period_exceeded", frozenset({"read"}))


def sign_license_token(claims: LicenseClaims, secret: str) -> str:
    header = {"alg": "HS256", "typ": "AIopsLicense"}
    header_segment = b64url_encode(canonical_json(header).encode("utf-8"))
    payload_segment = b64url_encode(canonical_json(claims.to_payload()).encode("utf-8"))
    signing_input = f"{header_segment}.{payload_segment}"
    signature = hmac_signature(signing_input, secret)
    return f"{signing_input}.{signature}"


def verify_license_token(token: str, secret: str, now: datetime | None = None) -> LicenseClaims:
    try:
        header_segment, payload_segment, signature = token.split(".")
    except ValueError as exc:
        raise LicenseTokenError("invalid license token format") from exc

    expected = hmac_signature(f"{header_segment}.{payload_segment}", secret)
    if not constant_time_equal(signature, expected):
        raise LicenseTokenError("invalid license token signature")

    try:
        header = json.loads(b64url_decode(header_segment))
        payload = json.loads(b64url_decode(payload_segment))
    except (json.JSONDecodeError, ValueError) as exc:
        raise LicenseTokenError("invalid license token payload") from exc

    if header.get("typ") != "AIopsLicense":
        raise LicenseTokenError("invalid license token type")

    claims = LicenseClaims.from_payload(payload)
    current = now or datetime.now(timezone.utc)
    if current > claims.expires_at:
        raise LicenseTokenError("license token expired")
    return claims


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)

