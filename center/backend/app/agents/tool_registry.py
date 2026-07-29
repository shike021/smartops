from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
from time import monotonic
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from aiops_common.crypto import canonical_json, sha256_hex
from center.backend.app.agents.contracts import new_agent_id
from center.backend.app.agents.tools import ToolDefinition, ToolExecutionContext, ToolResult
from center.backend.app.models import AgentToolCall
from center.backend.app.services.audit import record_audit


ToolHandler = Callable[[ToolExecutionContext, BaseModel], Any]
ToolSafeSummary = Callable[[Any], ToolResult | dict[str, Any]]
_SAFE_TOOL_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*\.v[1-9][0-9]*$")


class ToolPolicyError(RuntimeError):
    def __init__(self, message: str, *, category: str) -> None:
        super().__init__(message)
        self.category = category


class ToolExecutionError(RuntimeError):
    pass


@dataclass(frozen=True)
class _RegisteredTool:
    definition: ToolDefinition
    input_schema: type[BaseModel]
    handler: ToolHandler
    safe_summary: ToolSafeSummary


class ToolRegistry:
    """Code-owned tool whitelist and durable policy enforcement boundary."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self._tools: dict[str, _RegisteredTool] = {}

    def register(
        self,
        definition: ToolDefinition,
        *,
        input_schema: type[BaseModel],
        handler: ToolHandler,
        safe_summary: ToolSafeSummary,
    ) -> None:
        qualified_name = definition.qualified_name
        if qualified_name in self._tools:
            raise ValueError(f"tool is already registered: {qualified_name}")
        if not isinstance(input_schema, type) or not issubclass(input_schema, BaseModel):
            raise TypeError("input_schema must be a Pydantic BaseModel type")
        if not callable(handler) or not callable(safe_summary):
            raise TypeError("tool handler and safe_summary must be callable")
        self._tools[qualified_name] = _RegisteredTool(
            definition=definition,
            input_schema=input_schema,
            handler=handler,
            safe_summary=safe_summary,
        )

    def invoke(
        self,
        qualified_name: str,
        context: ToolExecutionContext,
        payload: dict[str, Any],
    ) -> ToolResult:
        registered = self._tools.get(qualified_name)
        if registered is None:
            self._record_unknown_tool(qualified_name, context)
            raise ToolPolicyError("tool is not registered", category="unknown_tool")

        input_hash = _input_hash(payload)
        try:
            self._enforce_policy(registered.definition, context)
            validated_input = registered.input_schema.model_validate(payload)
        except ValidationError:
            error = ToolPolicyError("tool input schema validation failed", category="invalid_input")
            self._record_blocked_call(registered.definition, context, input_hash, error.category)
            raise error from None
        except ToolPolicyError as error:
            self._record_blocked_call(registered.definition, context, input_hash, error.category)
            raise

        input_hash = sha256_hex(canonical_json(validated_input.model_dump(mode="json")))
        tool_call = AgentToolCall(
            tool_call_id=new_agent_id("agtc_"),
            step_id=context.step_id,
            tool_name=registered.definition.name,
            tool_version=registered.definition.version,
            risk_level=registered.definition.risk_level,
            input_hash=input_hash,
            output_summary={},
            status="running",
        )
        self.session.add(tool_call)
        self.session.commit()

        started_at = monotonic()
        try:
            raw_output = registered.handler(context, validated_input)
            result = ToolResult.model_validate(registered.safe_summary(raw_output))
        except Exception as exc:
            self.session.rollback()
            error_category = _error_category(exc)
            self._finish_call(
                tool_call.tool_call_id,
                registered.definition,
                context,
                status="failed",
                output_summary={"error_category": error_category},
                duration_ms=_duration_ms(started_at),
                error_category=error_category,
            )
            raise ToolExecutionError(f"tool handler failed: {error_category}") from None

        persisted_status = "succeeded" if result.status == "success" else result.status
        self._finish_call(
            tool_call.tool_call_id,
            registered.definition,
            context,
            status=persisted_status,
            output_summary=result.output_summary,
            duration_ms=_duration_ms(started_at),
            error_category=result.error_category,
        )
        return result

    @staticmethod
    def _enforce_policy(definition: ToolDefinition, context: ToolExecutionContext) -> None:
        if context.agent_type not in definition.allowed_agents:
            raise ToolPolicyError("agent is not allowed to invoke this tool", category="agent_not_allowed")
        if definition.risk_level == "R3":
            raise ToolPolicyError("R3 tools are blocked", category="risk_r3_blocked")
        if (
            context.expected_risk_level is not None
            and context.expected_risk_level != definition.risk_level
        ):
            raise ToolPolicyError("tool risk mismatch", category="risk_mismatch")
        if definition.required_roles and (
            context.actor_user_id is None or context.actor_role not in definition.required_roles
        ):
            raise ToolPolicyError("tool requires role not held by actor", category="role_not_allowed")
        if definition.side_effect and not context.idempotency_key.strip():
            raise ToolPolicyError(
                "side-effect tool requires an idempotency key",
                category="missing_idempotency_key",
            )

    def _record_unknown_tool(self, qualified_name: str, context: ToolExecutionContext) -> None:
        safe_identifier = (
            qualified_name
            if _SAFE_TOOL_IDENTIFIER.fullmatch(qualified_name)
            else f"unknown:{sha256_hex(qualified_name)[:16]}"
        )
        audit = record_audit(
            self.session,
            "agent_tool_blocked",
            {"status": "blocked", "error_type": "unknown_tool"},
            source="agent_runtime",
            action="agent.tool.invoke",
            object_type="agent_tool",
            object_id=safe_identifier,
            result="blocked",
            summary="Agent Tool 调用被阻断",
        )
        _apply_actor_context(audit, context)
        self.session.commit()

    def _record_blocked_call(
        self,
        definition: ToolDefinition,
        context: ToolExecutionContext,
        input_hash: str,
        error_category: str,
    ) -> None:
        tool_call = AgentToolCall(
            tool_call_id=new_agent_id("agtc_"),
            step_id=context.step_id,
            tool_name=definition.name,
            tool_version=definition.version,
            risk_level=definition.risk_level,
            input_hash=input_hash,
            output_summary={"error_category": error_category},
            status="blocked",
            duration_ms=0,
        )
        self.session.add(tool_call)
        audit = self._add_audit(
            tool_call.tool_call_id,
            definition,
            context,
            status="blocked",
            duration_ms=0,
            error_category=error_category,
        )
        self.session.flush()
        tool_call.audit_id = audit.audit_id
        self.session.commit()

    def _finish_call(
        self,
        tool_call_id: str,
        definition: ToolDefinition,
        context: ToolExecutionContext,
        *,
        status: str,
        output_summary: dict[str, Any],
        duration_ms: int,
        error_category: str | None,
    ) -> None:
        tool_call = self.session.get(AgentToolCall, tool_call_id)
        if tool_call is None:
            raise RuntimeError(f"agent tool call does not exist: {tool_call_id}")
        tool_call.status = status
        tool_call.output_summary = output_summary
        tool_call.duration_ms = duration_ms
        audit = self._add_audit(
            tool_call_id,
            definition,
            context,
            status=status,
            duration_ms=duration_ms,
            error_category=error_category,
        )
        self.session.flush()
        tool_call.audit_id = audit.audit_id
        self.session.commit()

    def _add_audit(
        self,
        tool_call_id: str,
        definition: ToolDefinition,
        context: ToolExecutionContext,
        *,
        status: str,
        duration_ms: int,
        error_category: str | None,
    ):
        payload: dict[str, Any] = {
            "status": status,
            "risk_level": definition.risk_level,
            "duration_ms": duration_ms,
        }
        if error_category is not None:
            payload["error_type"] = error_category
        audit = record_audit(
            self.session,
            "agent_tool_invoked",
            payload,
            source="agent_runtime",
            action=definition.audit_category,
            object_type="agent_tool_call",
            object_id=tool_call_id,
            result=_audit_result(status),
            risk_level=definition.risk_level,
            summary="Agent Tool 调用完成" if status == "succeeded" else "Agent Tool 调用未成功",
        )
        _apply_actor_context(audit, context)
        return audit


def _input_hash(payload: dict[str, Any]) -> str:
    try:
        serialized = canonical_json(payload)
    except (TypeError, ValueError):
        serialized = canonical_json({"field_names": sorted(str(key) for key in payload)})
    return sha256_hex(serialized)


def _error_category(exc: Exception) -> str:
    category = type(exc).__name__
    return category if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", category) else "ToolError"


def _duration_ms(started_at: float) -> int:
    return max(0, int((monotonic() - started_at) * 1000))


def _audit_result(status: str) -> str:
    if status == "succeeded":
        return "success"
    if status == "blocked":
        return "blocked"
    return "failed"


def _apply_actor_context(audit, context: ToolExecutionContext) -> None:
    if context.actor_user_id is None:
        return
    audit.actor_id = str(context.actor_user_id)
    audit.actor_name = f"用户 {context.actor_user_id}"
    audit.actor_role = context.actor_role


__all__ = [
    "ToolExecutionError",
    "ToolPolicyError",
    "ToolRegistry",
]
