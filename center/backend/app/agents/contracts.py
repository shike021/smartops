from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator


AGENT_TYPES = (
    "supervisor",
    "observation",
    "detection",
    "diagnosis",
    "approval",
    "execution_verification",
    "interaction",
)
AGENT_SESSION_STATUSES = (
    "created",
    "running",
    "waiting_approval",
    "waiting_retry",
    "verifying",
    "completed",
    "blocked",
    "failed",
    "cancelled",
)
AGENT_TASK_STATUSES = (
    "queued",
    "claimed",
    "running",
    "succeeded",
    "retryable",
    "failed",
    "cancelled",
)
RUNTIME_ID_PREFIXES = ("ags_", "agtask_", "agstep_", "agevt_", "agtc_")
SECRET_FIELD_NAMES = frozenset(
    {
        "access_key",
        "api_key",
        "apikey",
        "app_secret",
        "authorization",
        "credential",
        "credentials",
        "encrypted_secret",
        "password",
        "passwd",
        "private_key",
        "secret",
        "token",
    }
)

AgentType = Literal[
    "supervisor",
    "observation",
    "detection",
    "diagnosis",
    "approval",
    "execution_verification",
    "interaction",
]
AgentSessionStatus = Literal[
    "created",
    "running",
    "waiting_approval",
    "waiting_retry",
    "verifying",
    "completed",
    "blocked",
    "failed",
    "cancelled",
]
AgentTaskStatus = Literal[
    "queued",
    "claimed",
    "running",
    "succeeded",
    "retryable",
    "failed",
    "cancelled",
]


def ensure_safe_runtime_payload(value: Any, *, path: str = "payload") -> None:
    """Reject secrets before structured runtime data can be persisted or published."""

    if isinstance(value, dict):
        for key, nested_value in value.items():
            normalized_key = str(key).lower().replace("-", "_").replace(" ", "_")
            nested_path = f"{path}.{key}"
            if normalized_key in SECRET_FIELD_NAMES:
                raise ValueError(f"secret-like field is not allowed in agent runtime data: {nested_path}")
            ensure_safe_runtime_payload(nested_value, path=nested_path)
    elif isinstance(value, list):
        for index, nested_value in enumerate(value):
            ensure_safe_runtime_payload(nested_value, path=f"{path}[{index}]")


def new_agent_id(prefix: Literal["ags_", "agtask_", "agstep_", "agevt_", "agtc_"]) -> str:
    """Create an opaque runtime identifier with a type-specific prefix."""

    return f"{prefix}{uuid4().hex}"


class AgentEventEnvelope(BaseModel):
    """Versioned event contract passed between logical agents."""

    model_config = ConfigDict(extra="forbid")

    event_id: str
    session_id: str
    event_type: str
    producer: AgentType
    correlation_id: str
    causation_id: str | None = None
    schema_version: Literal["v1"] = "v1"
    payload: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("event_id")
    @classmethod
    def _validate_event_id(cls, value: str) -> str:
        if not value.startswith("agevt_"):
            raise ValueError("event_id must use the agevt_ prefix")
        return value

    @field_validator("session_id")
    @classmethod
    def _validate_session_id(cls, value: str) -> str:
        if not value.startswith("ags_"):
            raise ValueError("session_id must use the ags_ prefix")
        return value

    @field_validator("payload")
    @classmethod
    def _validate_payload(cls, value: dict[str, Any]) -> dict[str, Any]:
        ensure_safe_runtime_payload(value)
        return value
