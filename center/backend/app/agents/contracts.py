from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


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
