from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from threading import Lock
from typing import Any, Literal, Protocol

from center.backend.app.agents.capabilities import CapabilityRegistry
from center.backend.app.agents.contracts import AgentType
from center.backend.app.agents.invocation import (
    AgentInvocationContext,
    AgentInvocationHost,
    CancellationReason,
    CapabilityCloseError,
)
from center.backend.app.agents.repository import ClaimedAgentTask


@dataclass(frozen=True)
class AgentDispatchResult:
    state: Literal["completed", "waiting_external"]
    output_summary: dict[str, Any]
    after_state_commit: Callable[[], None] | None = None

    @classmethod
    def completed(cls, output_summary: dict[str, Any]) -> AgentDispatchResult:
        return cls(state="completed", output_summary=output_summary)

    @classmethod
    def waiting_external(
        cls,
        output_summary: dict[str, Any],
        *,
        after_state_commit: Callable[[], None] | None = None,
    ) -> AgentDispatchResult:
        return cls(
            state="waiting_external",
            output_summary=output_summary,
            after_state_commit=after_state_commit,
        )


class AgentHandler(Protocol):
    def run(self, task: ClaimedAgentTask) -> dict[str, Any] | AgentDispatchResult: ...


class AgentDispatcher:
    def __init__(self, handlers: Mapping[AgentType, AgentHandler]) -> None:
        self._handlers = dict(handlers)

    def dispatch(self, task: ClaimedAgentTask) -> dict[str, Any] | AgentDispatchResult:
        handler = self._handlers.get(task.agent_type)  # type: ignore[arg-type]
        if handler is None:
            raise LookupError(f"agent handler is not registered: {task.agent_type}")
        return handler.run(task)

    def has_handler(self, agent_type: AgentType) -> bool:
        return agent_type in self._handlers

    def register(self, agent_type: AgentType, handler: AgentHandler) -> None:
        if agent_type in self._handlers:
            raise ValueError(f"agent handler is already registered: {agent_type}")
        self._handlers[agent_type] = handler


@dataclass(frozen=True)
class AgentAssemblyPlan:
    agent_type: AgentType
    handler_capability: str
    required_capabilities: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "required_capabilities", tuple(self.required_capabilities))
        if self.handler_capability not in self.required_capabilities:
            raise ValueError("handler capability must be explicitly required")
        if len(set(self.required_capabilities)) != len(self.required_capabilities):
            raise ValueError("required capabilities must be unique")


class CapabilityAgentDispatcher:
    """Explicit opt-in dispatcher backed by one capability scope per task."""

    def __init__(
        self,
        registry: CapabilityRegistry,
        plans: Sequence[AgentAssemblyPlan],
        *,
        context_factory: Callable[[ClaimedAgentTask], AgentInvocationContext],
        host: AgentInvocationHost | None = None,
        close_timeout_seconds: float = 5.0,
    ) -> None:
        if close_timeout_seconds <= 0:
            raise ValueError("capability close timeout must be greater than zero")
        self._registry = registry
        self._plans = {plan.agent_type: plan for plan in plans}
        if len(self._plans) != len(plans):
            raise ValueError("agent assembly plans must be unique")
        self._context_factory = context_factory
        self._host = host or AgentInvocationHost()
        self._close_timeout_seconds = close_timeout_seconds
        self._pending_lock = Lock()
        self._pending_cancellations: dict[str, CancellationReason] = {}
        self._preparing_tasks: set[str] = set()

    def prepare_task(self, task_id: str) -> None:
        with self._pending_lock:
            self._preparing_tasks.add(task_id)

    def dispatch(self, task: ClaimedAgentTask) -> dict[str, Any] | AgentDispatchResult:
        plan = self._plans.get(task.agent_type)  # type: ignore[arg-type]
        if plan is None:
            with self._pending_lock:
                self._preparing_tasks.discard(task.task_id)
                self._pending_cancellations.pop(task.task_id, None)
            raise LookupError(f"agent handler is not registered: {task.agent_type}")

        self.prepare_task(task.task_id)
        try:
            context = self._context_factory(task)
            self._validate_context(task, context)
            with self._pending_lock:
                pending_reason = self._pending_cancellations.pop(task.task_id, None)
                self._preparing_tasks.discard(task.task_id)
            if pending_reason is not None:
                context.cancellation.cancel(pending_reason)
            scope = self._host.open(self._registry, context, plan.required_capabilities)
        except BaseException:
            with self._pending_lock:
                self._preparing_tasks.discard(task.task_id)
                self._pending_cancellations.pop(task.task_id, None)
            raise

        handler_error: BaseException | None = None
        try:
            handler = scope.get(plan.handler_capability)
            run = getattr(handler, "run", None)
            if not callable(run):
                raise TypeError(
                    f"agent handler capability has no run method: {plan.handler_capability}"
                )
            return run(task)
        except BaseException as exc:
            handler_error = exc
            raise
        finally:
            try:
                scope.close("invocation_close", self._close_timeout_seconds)
            except CapabilityCloseError:
                if handler_error is None:
                    raise

    def has_handler(self, agent_type: AgentType) -> bool:
        return agent_type in self._plans

    def cancel_active(self, task_id: str, reason: CancellationReason) -> bool:
        if self._host.cancel(task_id, reason):
            return True
        with self._pending_lock:
            if task_id in self._preparing_tasks:
                self._pending_cancellations.setdefault(task_id, reason)
        return False

    def shutdown(self, timeout_seconds: float) -> None:
        self._host.shutdown(timeout_seconds)

    @staticmethod
    def _validate_context(task: ClaimedAgentTask, context: AgentInvocationContext) -> None:
        if (
            context.task_id != task.task_id
            or context.session_id != task.session_id
            or context.step_id != task.step_id
            or context.agent_type != task.agent_type
        ):
            raise ValueError("invocation context does not match claimed task")


__all__ = [
    "AgentAssemblyPlan",
    "AgentDispatchResult",
    "AgentDispatcher",
    "AgentHandler",
    "CapabilityAgentDispatcher",
]
