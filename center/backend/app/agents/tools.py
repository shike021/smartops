from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from center.backend.app.agents.contracts import AgentType, ensure_safe_runtime_payload


RiskLevel = Literal["R0", "R1", "R2", "R3"]
ActorRole = Literal["operations_user", "system_admin"]
_SECRET_VALUE_PATTERNS = (
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)(?:password|secret|token|api[_-]?key)\s*[:=]\s*[^\s,;]+"),
    re.compile(r"-----BEGIN [^-]+PRIVATE KEY-----.*?-----END [^-]+PRIVATE KEY-----", re.DOTALL),
    re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@"),
    re.compile(r"(?i)^\s*(?:sudo\s+)?(?:rm|shutdown|reboot|systemctl|service|docker|kubectl|bash|sh)\b"),
    re.compile(r"(?i)\bhttps?://"),
)


class ToolDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$")
    version: str = Field(pattern=r"^v[1-9][0-9]*$")
    description: str = Field(min_length=1, max_length=500)
    risk_level: RiskLevel
    side_effect: bool
    allowed_agents: frozenset[AgentType] = Field(min_length=1)
    required_roles: frozenset[ActorRole] = Field(default_factory=frozenset)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    idempotent: bool
    audit_category: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$", max_length=128)

    @property
    def qualified_name(self) -> str:
        return f"{self.name}.{self.version}"

    @model_validator(mode="after")
    def _validate_risk_policy(self) -> ToolDefinition:
        if self.risk_level == "R0" and self.side_effect:
            raise ValueError("R0 tools cannot have side effects")
        if self.risk_level == "R1" and self.required_roles != frozenset(
            {"operations_user", "system_admin"}
        ):
            raise ValueError("R1 tools must require operations_user and system_admin roles")
        if self.risk_level == "R2" and self.required_roles != frozenset({"system_admin"}):
            raise ValueError("R2 tools must require the system_admin role")
        if self.side_effect and not self.idempotent:
            raise ValueError("side-effect tools must be idempotent")
        return self


class ToolExecutionContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    task_id: str
    step_id: str
    agent_type: AgentType
    actor_user_id: int | None
    actor_role: ActorRole | None
    idempotency_key: str = Field(default="", max_length=255)
    expected_risk_level: RiskLevel | None = None

    @field_validator("session_id")
    @classmethod
    def _validate_session_id(cls, value: str) -> str:
        if not value.startswith("ags_"):
            raise ValueError("session_id must use the ags_ prefix")
        return value

    @field_validator("task_id")
    @classmethod
    def _validate_task_id(cls, value: str) -> str:
        if not value.startswith("agtask_"):
            raise ValueError("task_id must use the agtask_ prefix")
        return value

    @field_validator("step_id")
    @classmethod
    def _validate_step_id(cls, value: str) -> str:
        if not value.startswith("agstep_"):
            raise ValueError("step_id must use the agstep_ prefix")
        return value


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["success", "failed", "blocked"]
    output_summary: dict[str, Any]
    object_refs: dict[str, str] = Field(default_factory=dict)
    error_category: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")

    @field_validator("output_summary")
    @classmethod
    def _validate_output_summary(cls, value: dict[str, Any]) -> dict[str, Any]:
        if "_object_refs" in value:
            raise ValueError("_object_refs is reserved for Tool Registry persistence")
        ensure_safe_runtime_payload(value, path="tool_result.output_summary")
        _ensure_no_secret_values(value, path="tool_result.output_summary")
        return value

    @field_validator("object_refs")
    @classmethod
    def _validate_object_refs(cls, value: dict[str, str]) -> dict[str, str]:
        ensure_safe_runtime_payload(value, path="tool_result.object_refs")
        _ensure_no_secret_values(value, path="tool_result.object_refs")
        return value

    @model_validator(mode="after")
    def _validate_error_category(self) -> ToolResult:
        if self.status in {"failed", "blocked"} and self.error_category is None:
            raise ValueError("error_category is required for failed or blocked tool results")
        if self.status == "success" and self.error_category is not None:
            raise ValueError("successful tool results cannot include error_category")
        return self


def _ensure_no_secret_values(value: Any, *, path: str) -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            _ensure_no_secret_values(str(key), path=f"{path}.<key>")
            _ensure_no_secret_values(nested, path=f"{path}.{key}")
        return
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, nested in enumerate(value):
            _ensure_no_secret_values(nested, path=f"{path}[{index}]")
        return
    if isinstance(value, str):
        if any(pattern.search(value) for pattern in _SECRET_VALUE_PATTERNS):
            raise ValueError(f"secret-like value is not allowed in tool result: {path}")
        if any(character in value for character in ("\n", "\r", ";", "&", "|", "`", "$", ">", "<")):
            raise ValueError(f"command-like value is not allowed in tool result: {path}")
        stripped = value.strip()
        if any(character.isspace() for character in stripped) and any(
            character.isascii() and not character.isspace() for character in stripped
        ):
            raise ValueError(f"unstructured ASCII text is not allowed in tool result: {path}")


__all__ = [
    "ActorRole",
    "RiskLevel",
    "ToolDefinition",
    "ToolExecutionContext",
    "ToolResult",
]
