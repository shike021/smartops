from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
from time import monotonic
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from aiops_common.crypto import canonical_json, sha256_hex
from center.backend.app.agents.contracts import new_agent_id
from center.backend.app.agents.tools import ToolDefinition, ToolExecutionContext, ToolResult
from center.backend.app.models import AgentSession, AgentStep, AgentTask, AgentToolCall, User
from center.backend.app.services.audit import record_audit


ToolHandler = Callable[[ToolExecutionContext, BaseModel, int], Any]
ToolSafeSummary = Callable[[Any], ToolResult | dict[str, Any]]
_SAFE_TOOL_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*\.v[1-9][0-9]*$")


class ToolPolicyError(RuntimeError):
    def __init__(self, message: str, *, category: str) -> None:
        super().__init__(message)
        self.category = category
        self.retryable = False


class ToolExecutionError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        category: str,
        retryable: bool,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.retryable = retryable


@dataclass(frozen=True)
class _RegisteredTool:
    definition: ToolDefinition
    input_schema: type[BaseModel]
    handler: ToolHandler
    safe_summary: ToolSafeSummary


@dataclass(frozen=True)
class _ActorIdentity:
    user_id: int
    username: str
    role: str


class ToolRegistry:
    """Code-owned tool whitelist with isolated audit transactions."""

    def __init__(self, business_session: Session) -> None:
        self.business_session = business_session
        self._audit_session_factory = sessionmaker(
            bind=business_session.get_bind(),
            autoflush=False,
            expire_on_commit=False,
            future=True,
        )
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
        self._tools[qualified_name] = _RegisteredTool(definition, input_schema, handler, safe_summary)

    def invoke(
        self,
        qualified_name: str,
        context: ToolExecutionContext,
        payload: dict[str, Any],
    ) -> ToolResult:
        registered = self._tools.get(qualified_name)
        if registered is None:
            with self._audit_session_factory() as audit_session:
                identity = self._validate_actor(audit_session, context)
                self._record_unknown_tool(audit_session, qualified_name, identity)
            raise ToolPolicyError("tool is not registered", category="unknown_tool")

        raw_input_hash = _input_hash(payload)
        identity: _ActorIdentity | None = None
        try:
            with self._audit_session_factory() as audit_session:
                identity = self._validate_actor(audit_session, context)
                self._validate_execution_context(audit_session, context)
                self._enforce_policy(registered.definition, context, identity)
            validated_input = registered.input_schema.model_validate(payload)
        except ValidationError:
            error = ToolPolicyError("tool input schema validation failed", category="invalid_input")
            self._record_blocked_call(registered.definition, context, raw_input_hash, error.category, identity)
            raise error from None
        except ToolPolicyError as error:
            self._record_blocked_call(registered.definition, context, raw_input_hash, error.category, identity)
            raise

        input_hash = sha256_hex(canonical_json(validated_input.model_dump(mode="json")))
        started = self._start_call(registered.definition, context, input_hash, identity)
        if isinstance(started, ToolResult):
            return started
        tool_call_id = started

        started_at = monotonic()
        try:
            raw_output = registered.handler(
                context,
                validated_input,
                registered.definition.timeout_seconds,
            )
            summary_candidate = registered.safe_summary(raw_output)
            if isinstance(summary_candidate, BaseModel):
                summary_candidate = summary_candidate.model_dump(mode="python")
            result = ToolResult.model_validate(summary_candidate)
        except Exception as exc:
            self.business_session.rollback()
            error_category = _error_category(exc)
            self._finish_call(
                tool_call_id,
                registered.definition,
                identity,
                status="failed",
                output_summary={"error_category": error_category},
                duration_ms=_duration_ms(started_at),
                error_category=error_category,
            )
            raise ToolExecutionError(
                f"tool handler failed: {error_category}",
                category=error_category,
                retryable=bool(
                    getattr(
                        exc,
                        "retryable",
                        error_category not in {"ValidationError", "ValueError"},
                    )
                ),
            ) from None

        if result.status != "success":
            self.business_session.rollback()
        persisted_status = "succeeded" if result.status == "success" else result.status
        persisted_summary = dict(result.output_summary)
        if result.object_refs:
            persisted_summary["_object_refs"] = result.object_refs
        self._finish_call(
            tool_call_id,
            registered.definition,
            identity,
            status=persisted_status,
            output_summary=persisted_summary,
            duration_ms=_duration_ms(started_at),
            error_category=result.error_category,
        )
        return result

    @staticmethod
    def _validate_actor(
        audit_session: Session,
        context: ToolExecutionContext,
        *,
        lock: bool = False,
    ) -> _ActorIdentity | None:
        if context.actor_user_id is None and context.actor_role is None:
            return None
        if context.actor_user_id is None or context.actor_role is None:
            raise ToolPolicyError(
                "actor identity does not match an active local user",
                category="actor_identity_invalid",
            )
        user_query = select(User).where(User.id == context.actor_user_id)
        if lock and audit_session.get_bind().dialect.name == "postgresql":
            user_query = user_query.with_for_update()
        user = audit_session.scalar(user_query)
        if user is None or not user.is_active or user.role != context.actor_role:
            raise ToolPolicyError(
                "actor identity does not match an active local user",
                category="actor_identity_invalid",
            )
        return _ActorIdentity(user.id, user.username, user.role)

    @staticmethod
    def _validate_execution_context(
        audit_session: Session,
        context: ToolExecutionContext,
        *,
        lock: bool = False,
    ) -> None:
        step_query = select(AgentStep).where(AgentStep.step_id == context.step_id)
        task_query = select(AgentTask).where(AgentTask.task_id == context.task_id)
        session_query = select(AgentSession).where(AgentSession.session_id == context.session_id)
        if lock and audit_session.get_bind().dialect.name == "postgresql":
            step_query = step_query.with_for_update()
            task_query = task_query.with_for_update()
            session_query = session_query.with_for_update()
        step = audit_session.scalar(step_query)
        task = audit_session.scalar(task_query)
        runtime_session = audit_session.scalar(session_query)
        if (
            step is None
            or task is None
            or runtime_session is None
            or step.status != "running"
            or task.status != "running"
            or runtime_session.status in {"completed", "blocked", "failed", "cancelled"}
            or step.session_id != context.session_id
            or step.task_id != context.task_id
            or step.agent_type != context.agent_type
            or task.session_id != context.session_id
            or task.agent_type != context.agent_type
        ):
            raise ToolPolicyError(
                "tool execution context does not match the persisted running Agent step",
                category="execution_context_invalid",
            )

    @staticmethod
    def _enforce_policy(
        definition: ToolDefinition,
        context: ToolExecutionContext,
        identity: _ActorIdentity | None,
    ) -> None:
        if context.agent_type not in definition.allowed_agents:
            raise ToolPolicyError("agent is not allowed to invoke this tool", category="agent_not_allowed")
        if definition.risk_level == "R3":
            raise ToolPolicyError("R3 tools are blocked", category="risk_r3_blocked")
        if context.expected_risk_level is not None and context.expected_risk_level != definition.risk_level:
            raise ToolPolicyError("tool risk mismatch", category="risk_mismatch")
        if definition.required_roles and (
            identity is None or identity.role not in definition.required_roles
        ):
            raise ToolPolicyError("tool requires role not held by actor", category="role_not_allowed")
        if definition.side_effect and not context.idempotency_key.strip():
            raise ToolPolicyError(
                "side-effect tool requires an idempotency key",
                category="missing_idempotency_key",
            )

    def _start_call(
        self,
        definition: ToolDefinition,
        context: ToolExecutionContext,
        input_hash: str,
        identity: _ActorIdentity | None,
    ) -> str | ToolResult:
        with self._audit_session_factory() as audit_session:
            try:
                claimed_identity = self._validate_actor(
                    audit_session,
                    context,
                    lock=definition.side_effect,
                )
                self._validate_execution_context(
                    audit_session,
                    context,
                    lock=definition.side_effect,
                )
                if claimed_identity != identity:
                    raise ToolPolicyError(
                        "actor identity changed before tool execution claim",
                        category="actor_identity_invalid",
                    )
            except ToolPolicyError as error:
                audit_session.rollback()
                self._record_blocked_call(
                    definition,
                    context,
                    input_hash,
                    error.category,
                    identity,
                )
                raise
            if definition.side_effect:
                replay = audit_session.scalar(
                    select(AgentToolCall).where(
                        AgentToolCall.idempotency_key == context.idempotency_key
                    )
                )
                if replay is not None:
                    return self._resolve_replay(
                        audit_session,
                        replay,
                        definition,
                        input_hash,
                        identity,
                    )
            call = AgentToolCall(
                tool_call_id=new_agent_id("agtc_"),
                step_id=context.step_id,
                tool_name=definition.name,
                tool_version=definition.version,
                risk_level=definition.risk_level,
                input_hash=input_hash,
                idempotency_key=context.idempotency_key if definition.side_effect else None,
                output_summary={},
                status="running",
            )
            audit_session.add(call)
            try:
                audit_session.commit()
            except IntegrityError:
                audit_session.rollback()
                replay = audit_session.scalar(
                    select(AgentToolCall).where(
                        AgentToolCall.idempotency_key == context.idempotency_key
                    )
                )
                if replay is None:
                    raise
                return self._resolve_replay(
                    audit_session,
                    replay,
                    definition,
                    input_hash,
                    identity,
                )
            return call.tool_call_id

    def _resolve_replay(
        self,
        audit_session: Session,
        call: AgentToolCall,
        definition: ToolDefinition,
        input_hash: str,
        identity: _ActorIdentity | None,
    ) -> ToolResult:
        if (
            call.tool_name != definition.name
            or call.tool_version != definition.version
            or call.input_hash != input_hash
        ):
            self._add_audit(
                audit_session,
                call.tool_call_id,
                definition,
                identity,
                status="blocked",
                duration_ms=0,
                error_category="idempotency_conflict",
            )
            audit_session.commit()
            raise ToolPolicyError("tool idempotency conflict", category="idempotency_conflict")
        if call.status == "running":
            raise ToolPolicyError("tool idempotency key is already in progress", category="idempotency_in_progress")
        result_status = "success" if call.status == "succeeded" else call.status
        output_summary = dict(call.output_summary)
        object_refs = output_summary.pop("_object_refs", {})
        return ToolResult(
            status=result_status,
            output_summary=output_summary,
            object_refs=object_refs,
            error_category=(
                None if result_status == "success" else str(call.output_summary.get("error_category") or "ToolError")
            ),
        )

    def _record_unknown_tool(
        self,
        audit_session: Session,
        qualified_name: str,
        identity: _ActorIdentity | None,
    ) -> None:
        safe_identifier = (
            qualified_name
            if _SAFE_TOOL_IDENTIFIER.fullmatch(qualified_name)
            else f"unknown:{sha256_hex(qualified_name)[:16]}"
        )
        audit = record_audit(
            audit_session,
            "agent_tool_blocked",
            {"status": "blocked", "error_type": "unknown_tool"},
            source="agent_runtime",
            action="agent.tool.invoke",
            object_type="agent_tool",
            object_id=safe_identifier,
            result="blocked",
            summary="Agent Tool 调用被阻断",
        )
        _apply_actor_identity(audit, identity)
        audit_session.commit()

    def _record_blocked_call(
        self,
        definition: ToolDefinition,
        context: ToolExecutionContext,
        input_hash: str,
        error_category: str,
        identity: _ActorIdentity | None,
    ) -> None:
        with self._audit_session_factory() as audit_session:
            if audit_session.get(AgentStep, context.step_id) is None:
                audit = record_audit(
                    audit_session,
                    "agent_tool_blocked",
                    {"status": "blocked", "error_type": error_category},
                    source="agent_runtime",
                    action=definition.audit_category,
                    object_type="agent_step",
                    object_id=context.step_id,
                    result="blocked",
                    risk_level=definition.risk_level,
                    summary="Agent Tool 调用上下文无效",
                )
                _apply_actor_identity(audit, identity)
                audit_session.commit()
                return
            call = AgentToolCall(
                tool_call_id=new_agent_id("agtc_"),
                step_id=context.step_id,
                tool_name=definition.name,
                tool_version=definition.version,
                risk_level=definition.risk_level,
                input_hash=input_hash,
                idempotency_key=None,
                output_summary={"error_category": error_category},
                status="blocked",
                duration_ms=0,
            )
            audit_session.add(call)
            audit = self._add_audit(
                audit_session,
                call.tool_call_id,
                definition,
                identity,
                status="blocked",
                duration_ms=0,
                error_category=error_category,
            )
            audit_session.flush()
            call.audit_id = audit.audit_id
            audit_session.commit()

    def _finish_call(
        self,
        tool_call_id: str,
        definition: ToolDefinition,
        identity: _ActorIdentity | None,
        *,
        status: str,
        output_summary: dict[str, Any],
        duration_ms: int,
        error_category: str | None,
    ) -> None:
        with self._audit_session_factory() as audit_session:
            call = audit_session.get(AgentToolCall, tool_call_id)
            if call is None:
                raise RuntimeError(f"agent tool call does not exist: {tool_call_id}")
            call.status = status
            call.output_summary = output_summary
            call.duration_ms = duration_ms
            audit = self._add_audit(
                audit_session,
                tool_call_id,
                definition,
                identity,
                status=status,
                duration_ms=duration_ms,
                error_category=error_category,
            )
            audit_session.flush()
            call.audit_id = audit.audit_id
            audit_session.commit()

    @staticmethod
    def _add_audit(
        audit_session: Session,
        tool_call_id: str,
        definition: ToolDefinition,
        identity: _ActorIdentity | None,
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
            audit_session,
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
        _apply_actor_identity(audit, identity)
        return audit


def _apply_actor_identity(audit, identity: _ActorIdentity | None) -> None:
    if identity is None:
        return
    audit.actor_id = str(identity.user_id)
    audit.actor_name = identity.username
    audit.actor_role = identity.role


def _input_hash(payload: dict[str, Any]) -> str:
    try:
        serialized = canonical_json(payload)
    except (TypeError, ValueError):
        serialized = canonical_json({"field_names": sorted(str(key) for key in payload)})
    return sha256_hex(serialized)


def _error_category(exc: Exception) -> str:
    category = str(getattr(exc, "category", type(exc).__name__))
    return category if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", category) else "ToolError"


def _duration_ms(started_at: float) -> int:
    return max(0, int((monotonic() - started_at) * 1000))


def _audit_result(status: str) -> str:
    if status == "succeeded":
        return "success"
    if status == "blocked":
        return "blocked"
    return "failed"


__all__ = ["ToolExecutionError", "ToolPolicyError", "ToolRegistry"]
