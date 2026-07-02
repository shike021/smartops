from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

from aiops_common.crypto import b64url_decode, b64url_encode, canonical_json, constant_time_equal, hmac_signature, sha256_hex


class ApprovalTokenError(ValueError):
    pass


class ApprovalTokenStore(Protocol):
    def is_used(self, token_hash: str) -> bool:
        ...

    def mark_used(self, token_hash: str) -> None:
        ...


class InMemoryApprovalTokenStore:
    def __init__(self) -> None:
        self._used: set[str] = set()

    def is_used(self, token_hash: str) -> bool:
        return token_hash in self._used

    def mark_used(self, token_hash: str) -> None:
        self._used.add(token_hash)


@dataclass(frozen=True)
class ApprovalDecision:
    approval_request_id: str
    action: str
    risk_level: str
    channel_id: str
    approval_group: str
    decided_at: datetime
    source_ip: str
    user_agent: str


@dataclass(frozen=True)
class ApprovalTokenPreview:
    approval_request_id: str
    action: str
    risk_level: str
    channel_id: str
    approval_group: str
    expires_at: datetime


class ApprovalTokenService:
    def __init__(self, secret: str, store: ApprovalTokenStore, ttl: timedelta) -> None:
        self.secret = secret
        self.store = store
        self.ttl = ttl

    def issue(
        self,
        approval_request_id: str,
        action: str,
        risk_level: str,
        channel_id: str,
        approval_group: str,
        now: datetime | None = None,
    ) -> str:
        if risk_level != "R1":
            raise ApprovalTokenError("public approval token is limited to R1 Playbooks")
        if action not in {"approve", "reject"}:
            raise ApprovalTokenError("approval action must be approve or reject")

        issued_at = now or datetime.now(timezone.utc)
        payload = {
            "approval_request_id": approval_request_id,
            "action": action,
            "risk_level": risk_level,
            "channel_id": channel_id,
            "approval_group": approval_group,
            "issued_at": issued_at.isoformat(),
            "expires_at": (issued_at + self.ttl).isoformat(),
        }
        payload_segment = b64url_encode(canonical_json(payload).encode("utf-8"))
        signature = hmac_signature(payload_segment, self.secret)
        return f"{payload_segment}.{signature}"

    def consume(self, token: str, now: datetime | None = None, source_ip: str = "", user_agent: str = "") -> ApprovalDecision:
        payload = self._verify(token)
        current = now or datetime.now(timezone.utc)
        expires_at = _parse_datetime(payload["expires_at"])
        if current > expires_at:
            raise ApprovalTokenError("approval token expired")

        token_hash = sha256_hex(token)
        if self.store.is_used(token_hash):
            raise ApprovalTokenError("approval token already used")

        self.store.mark_used(token_hash)
        return ApprovalDecision(
            approval_request_id=payload["approval_request_id"],
            action=payload["action"],
            risk_level=payload["risk_level"],
            channel_id=payload["channel_id"],
            approval_group=payload["approval_group"],
            decided_at=current,
            source_ip=source_ip,
            user_agent=user_agent,
        )

    def inspect(self, token: str, now: datetime | None = None) -> ApprovalTokenPreview:
        payload = self._verify(token)
        current = now or datetime.now(timezone.utc)
        expires_at = _parse_datetime(payload["expires_at"])
        if current > expires_at:
            raise ApprovalTokenError("approval token expired")

        token_hash = sha256_hex(token)
        if self.store.is_used(token_hash):
            raise ApprovalTokenError("approval token already used")

        return ApprovalTokenPreview(
            approval_request_id=payload["approval_request_id"],
            action=payload["action"],
            risk_level=payload["risk_level"],
            channel_id=payload["channel_id"],
            approval_group=payload["approval_group"],
            expires_at=expires_at,
        )

    def _verify(self, token: str) -> dict[str, str]:
        try:
            payload_segment, signature = token.split(".")
        except ValueError as exc:
            raise ApprovalTokenError("invalid approval token format") from exc

        expected = hmac_signature(payload_segment, self.secret)
        if not constant_time_equal(signature, expected):
            raise ApprovalTokenError("invalid approval token signature")

        try:
            payload = json.loads(b64url_decode(payload_segment))
        except (json.JSONDecodeError, ValueError) as exc:
            raise ApprovalTokenError("invalid approval token payload") from exc

        if payload.get("risk_level") != "R1":
            raise ApprovalTokenError("public approval token is limited to R1 Playbooks")
        return payload


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
