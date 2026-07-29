from __future__ import annotations

from typing import Literal


AgentRuntimeMode = Literal["off", "shadow", "diagnosis", "active"]
AGENT_RUNTIME_MODES = frozenset({"off", "shadow", "diagnosis", "active"})


def normalize_agent_runtime_mode(value: str | None) -> AgentRuntimeMode:
    return value if value in AGENT_RUNTIME_MODES else "off"  # type: ignore[return-value]


def observation_agent_takes_over(mode: AgentRuntimeMode) -> bool:
    return mode in {"diagnosis", "active"}


def observation_agent_tracks_shadow(mode: AgentRuntimeMode) -> bool:
    return mode == "shadow"


__all__ = [
    "AGENT_RUNTIME_MODES",
    "AgentRuntimeMode",
    "normalize_agent_runtime_mode",
    "observation_agent_tracks_shadow",
    "observation_agent_takes_over",
]
