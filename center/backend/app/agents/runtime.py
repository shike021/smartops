from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from center.backend.app.agents.contracts import AgentType
from center.backend.app.agents.repository import ClaimedAgentTask


class AgentHandler(Protocol):
    def run(self, task: ClaimedAgentTask) -> dict[str, Any]: ...


class AgentDispatcher:
    def __init__(self, handlers: Mapping[AgentType, AgentHandler]) -> None:
        self._handlers = dict(handlers)

    def dispatch(self, task: ClaimedAgentTask) -> dict[str, Any]:
        handler = self._handlers.get(task.agent_type)  # type: ignore[arg-type]
        if handler is None:
            raise LookupError(f"agent handler is not registered: {task.agent_type}")
        return handler.run(task)


__all__ = ["AgentDispatcher", "AgentHandler"]
