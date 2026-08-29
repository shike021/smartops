from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from typing import Any

from center.backend.app.agents.mcp_adapter import MCPBoundContext


class MCPCapabilityError(ValueError):
    pass


def issue_mcp_capability(context: MCPBoundContext, *, lifetime_seconds: int = 300) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "v": 1,
        "session_id": context.session_id,
        "task_id": context.task_id,
        "execution_task_id": context.execution_task_id,
        "plan_id": context.plan_id,
        "grant_id": context.grant_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=max(30, min(lifetime_seconds, 900)))).timestamp()),
    }
    encoded = _encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(_signing_key(), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_encode(signature)}"


def verify_mcp_capability(token: str) -> MCPBoundContext:
    try:
        encoded, encoded_signature = token.split(".", 1)
        decoded_signature = _decode(encoded_signature)
        if _encode(decoded_signature) != encoded_signature:
            raise MCPCapabilityError("MCP capability signature encoding is invalid")
        expected = hmac.new(_signing_key(), encoded.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, decoded_signature):
            raise MCPCapabilityError("MCP capability signature is invalid")
        payload: Any = json.loads(_decode(encoded))
    except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        if isinstance(exc, MCPCapabilityError):
            raise
        raise MCPCapabilityError("MCP capability is invalid") from exc
    if not isinstance(payload, dict) or payload.get("v") != 1:
        raise MCPCapabilityError("MCP capability version is invalid")
    if not isinstance(payload.get("exp"), int) or payload["exp"] <= int(datetime.now(timezone.utc).timestamp()):
        raise MCPCapabilityError("MCP capability expired")
    values = {
        key: payload.get(key)
        for key in ("session_id", "task_id", "execution_task_id", "plan_id", "grant_id")
    }
    if any(not isinstance(value, str) or not value for value in values.values()):
        raise MCPCapabilityError("MCP capability scope is invalid")
    return MCPBoundContext(**values)


def _signing_key() -> bytes:
    value = os.getenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "")
    if not value:
        raise MCPCapabilityError("MCP capability signing key is unavailable")
    return hashlib.sha256(f"smartops-mcp-capability-v1:{value}".encode("utf-8")).digest()


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


__all__ = ["MCPCapabilityError", "issue_mcp_capability", "verify_mcp_capability"]
