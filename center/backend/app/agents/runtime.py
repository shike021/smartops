from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from collections.abc import Callable
from typing import Any, Literal, Protocol

from center.backend.app.agents.contracts import AgentType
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


__all__ = ["AgentDispatchResult", "AgentDispatcher", "AgentHandler"]
