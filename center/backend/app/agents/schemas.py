from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from center.backend.app.agents.contracts import SAFE_RUNTIME_METADATA_FIELD_NAMES


MAX_SUMMARY_STRING_LENGTH = 1000
MAX_SUMMARY_COLLECTION_ITEMS = 50
MAX_SUMMARY_DEPTH = 6
_REDACTED_FIELD_NAMES = frozenset(
    {
        "access_key",
        "api_key",
        "apikey",
        "app_secret",
        "authorization",
        "credential",
        "credentials",
        "encrypted_secret",
        "instruction",
        "instructions",
        "key",
        "message_history",
        "messages",
        "password",
        "passwd",
        "pem",
        "private_key",
        "privatekey",
        "prompt",
        "raw_prompt",
        "secret",
        "system_prompt",
        "system_instruction",
        "token",
        "user_prompt",
        "developer_instruction",
    }
)
_SECRET_TEXT_PATTERNS = (
    re.compile(r"(?i)(authorization\s*:\s*(?:basic|bearer|digest|token)\s+)[^\s,;]+"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)(basic\s+)[A-Za-z0-9+/=]{8,}"),
    re.compile(r"(?i)((?:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"-----BEGIN [^-]+PRIVATE KEY-----.*?-----END [^-]+PRIVATE KEY-----", re.DOTALL),
    re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@"),
)


class AgentRuntimeStatusResponse(BaseModel):
    runtime_mode: str
    enabled: bool
    session_counts: dict[str, int]
    task_counts: dict[str, int]


class AgentTaskResponse(BaseModel):
    task_id: str
    agent_type: str
    objective: str
    status: str
    priority: int
    attempts: int
    max_attempts: int
    next_attempt_at: datetime | None
    heartbeat_at: datetime | None
    error_category: str | None
    created_at: datetime
    updated_at: datetime


class AgentSessionResponse(BaseModel):
    session_id: str
    kind: str
    goal: str
    trigger_source: str
    incident_id: str | None
    asset_ids: list[str]
    evidence_revision: int | None
    runtime_mode: str
    status: str
    risk_level: str | None
    step_count: int
    model_call_count: int
    deadline_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None


class AgentSessionListResponse(BaseModel):
    items: list[AgentSessionResponse]
    total: int
    offset: int
    limit: int


class AgentSessionDetailResponse(AgentSessionResponse):
    tasks: list[AgentTaskResponse] = Field(default_factory=list)


class AgentEventResponse(BaseModel):
    event_id: str
    sequence: int
    event_type: str
    producer: str
    payload: dict[str, Any]
    correlation_id: str
    causation_id: str | None
    created_at: datetime


class AgentToolCallResponse(BaseModel):
    tool_call_id: str
    tool_name: str
    tool_version: str
    risk_level: str
    output_summary: dict[str, Any]
    status: str
    duration_ms: int | None
    audit_id: int | None
    created_at: datetime


class AgentStepResponse(BaseModel):
    step_id: str
    task_id: str
    agent_type: str
    status: str
    input_summary: dict[str, Any]
    decision: dict[str, Any]
    output_summary: dict[str, Any]
    model_workload: str | None
    started_at: datetime | None
    ended_at: datetime | None
    created_at: datetime
    tool_calls: list[AgentToolCallResponse] = Field(default_factory=list)


class AgentTimelineResponse(BaseModel):
    session_id: str
    events: list[AgentEventResponse]
    steps: list[AgentStepResponse]


def sanitize_runtime_summary(value: Any, *, depth: int = 0) -> Any:
    if depth >= MAX_SUMMARY_DEPTH:
        return "[内容层级过深]"
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for index, (key, nested_value) in enumerate(value.items()):
            if index >= MAX_SUMMARY_COLLECTION_ITEMS:
                sanitized["_truncated"] = True
                break
            if _is_redacted_field_name(key):
                continue
            sanitized[str(key)] = sanitize_runtime_summary(nested_value, depth=depth + 1)
        return sanitized
    if isinstance(value, list):
        items = [
            sanitize_runtime_summary(item, depth=depth + 1)
            for item in value[:MAX_SUMMARY_COLLECTION_ITEMS]
        ]
        if len(value) > MAX_SUMMARY_COLLECTION_ITEMS:
            items.append("[列表已截断]")
        return items
    if isinstance(value, str):
        return sanitize_runtime_text(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return sanitize_runtime_text(str(value))


def sanitize_runtime_text(value: str) -> str:
    redacted = value
    for pattern in _SECRET_TEXT_PATTERNS:
        redacted = pattern.sub(
            lambda match: f"{match.group(1)}[已脱敏]" if match.lastindex else "[已脱敏]",
            redacted,
        )
    if len(redacted) > MAX_SUMMARY_STRING_LENGTH:
        return f"{redacted[:MAX_SUMMARY_STRING_LENGTH]}...[已截断]"
    return redacted


def _is_redacted_field_name(value: object) -> bool:
    raw_value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(value))
    normalized = re.sub(r"[^a-z0-9]+", "_", raw_value.lower()).strip("_")
    if normalized in SAFE_RUNTIME_METADATA_FIELD_NAMES:
        return False
    return normalized in _REDACTED_FIELD_NAMES or bool(set(normalized.split("_")) & _REDACTED_FIELD_NAMES)


__all__ = [
    "AgentRuntimeStatusResponse",
    "AgentSessionDetailResponse",
    "AgentSessionListResponse",
    "AgentSessionResponse",
    "AgentTimelineResponse",
    "sanitize_runtime_summary",
    "sanitize_runtime_text",
]
