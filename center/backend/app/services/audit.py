from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import Any

from sqlalchemy.orm import Session

from center.backend.app.audit.context import get_request_context
from center.backend.app.models import SystemAuditLog


_SENSITIVE_KEYS = {
    "authorization",
    "access_key_id",
    "command",
    "cookie",
    "encrypted_license_token",
    "encrypted_secret",
    "password",
    "private_key",
    "raw_command",
    "secret",
    "secret_ref",
    "signing_secret",
    "stderr",
    "stdout",
    "token",
    "webhook_url",
}
_SECRET_TEXT_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)((?:password|secret|token|api[_-]?key)\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"-----BEGIN [^-]+PRIVATE KEY-----.*?-----END [^-]+PRIVATE KEY-----", re.DOTALL),
    re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@"),
)

_SAFE_AUDIT_KEYS = {
    "action",
    "active_status",
    "approval_group",
    "asset_count",
    "auth_type",
    "center_version",
    "channel_type",
    "created",
    "duration_ms",
    "enabled",
    "error_type",
    "failed",
    "fields",
    "is_active",
    "is_default",
    "max_assets",
    "mode",
    "protocol",
    "purpose",
    "reason",
    "result",
    "retention_days",
    "risk_level",
    "root_hash",
    "sent_raw_event_count",
    "source",
    "status",
    "status_category",
    "total",
    "trigger_source",
    "updated",
    "user_agent",
}


def sanitize_audit_payload(value: Any, *, key: str | None = None) -> Any:
    if key is not None and _is_sensitive_key(key):
        return "[REDACTED]"
    if key is not None and not _is_safe_audit_key(key):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {str(item_key): sanitize_audit_payload(item_value, key=str(item_key)) for item_key, item_value in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [sanitize_audit_payload(item) for item in value]
    if isinstance(value, str):
        redacted = value
        for pattern in _SECRET_TEXT_PATTERNS:
            redacted = pattern.sub(lambda match: f"{match.group(1)}[REDACTED]" if match.lastindex else "[REDACTED]", redacted)
        return redacted[:4096]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:4096]


def record_audit(
    session: Session,
    event_type: str,
    payload: dict[str, Any] | None = None,
    *,
    source: str | None = None,
    action: str | None = None,
    object_type: str | None = None,
    object_id: str | None = None,
    result: str | None = None,
    risk_level: str | None = None,
    summary: str | None = None,
) -> SystemAuditLog:
    safe_payload = sanitize_audit_payload(payload or {})
    context = get_request_context()
    inferred_type, inferred_id = _infer_object(payload or {})
    record = SystemAuditLog(
        event_type=event_type,
        payload=safe_payload,
        actor_id=context.actor_id if context else None,
        actor_name=context.actor_name if context else "系统",
        actor_role=context.actor_role if context else None,
        source=source or (context.source if context else "system"),
        request_id=context.request_id if context else None,
        action=action or event_type.replace("_", "."),
        object_type=object_type or inferred_type,
        object_id=str(object_id or inferred_id) if (object_id or inferred_id) is not None else None,
        result=result or _infer_result(event_type),
        risk_level=risk_level or _risk_from_payload(payload or {}),
        source_ip=context.source_ip if context else None,
        summary=str(sanitize_audit_payload(summary or _summary(event_type, payload or {})))[:512],
    )
    session.add(record)
    return record


def audit_log_to_dict(record: SystemAuditLog, *, include_payload: bool = False) -> dict[str, Any]:
    item = {
        "audit_id": record.audit_id,
        "event_type": record.event_type,
        "actor_id": record.actor_id,
        "actor_name": record.actor_name or "系统",
        "actor_role": record.actor_role,
        "source": record.source or "legacy",
        "request_id": record.request_id,
        "action": record.action or record.event_type,
        "object_type": record.object_type,
        "object_id": record.object_id,
        "result": record.result or "neutral",
        "risk_level": record.risk_level,
        "source_ip": record.source_ip,
        "summary": str(sanitize_audit_payload(record.summary or record.event_type)),
        "created_at": record.created_at.isoformat(),
    }
    if include_payload:
        item["payload"] = sanitize_audit_payload(record.payload or {})
    return item


def _is_sensitive_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return normalized in _SENSITIVE_KEYS or normalized.endswith(("_password", "_secret", "_token", "_private_key"))


def _is_safe_audit_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return normalized in _SAFE_AUDIT_KEYS or normalized.endswith(("_id", "_ids", "_count", "_counts"))


def _infer_object(payload: dict[str, Any]) -> tuple[str | None, Any | None]:
    for key, object_type in (
        ("asset_id", "asset"),
        ("credential_id", "credential"),
        ("import_id", "asset_import"),
        ("approval_request_id", "approval"),
        ("action_run_id", "action_run"),
        ("run_id", "collection_run"),
        ("job_id", "collection_job"),
        ("report_id", "weekly_report"),
        ("incident_id", "incident"),
        ("execution_task_id", "execution_task"),
        ("channel_id", "im_channel"),
        ("license_id", "license"),
    ):
        if payload.get(key) is not None:
            return object_type, payload[key]
    return None, None


def _infer_result(event_type: str) -> str:
    if any(marker in event_type for marker in ("failed", "rejected", "error")):
        return "failed"
    if "skipped" in event_type:
        return "skipped"
    return "success"


def _risk_from_payload(payload: dict[str, Any]) -> str | None:
    value = payload.get("risk_level")
    return str(value)[:16] if value is not None else None


def _summary(event_type: str, payload: dict[str, Any]) -> str:
    labels = {
        "asset_created": "创建资产",
        "asset_updated": "更新资产",
        "asset_deleted": "删除资产",
        "credential_created": "创建凭据",
        "credential_updated": "更新凭据",
        "credential_deleted": "删除凭据",
        "asset_import_committed": "提交资产导入",
        "approval_requested": "发起审批",
        "approval_status_changed": "更新审批状态",
        "weekly_report_generated": "生成周报",
    }
    label = labels.get(event_type, event_type)
    object_type, object_id = _infer_object(payload)
    if object_type and object_id:
        return f"{label}：{object_type} {object_id}"
    return label
