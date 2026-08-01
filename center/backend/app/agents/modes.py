from __future__ import annotations

import os
from typing import Literal


AgentRuntimeMode = Literal["off", "shadow", "diagnosis", "active"]
AGENT_RUNTIME_MODES = frozenset({"off", "shadow", "diagnosis", "active"})
_MODE_ORDER = {"off": 0, "shadow": 1, "diagnosis": 2, "active": 3}


def normalize_agent_runtime_mode(value: str | None) -> AgentRuntimeMode:
    return value if value in AGENT_RUNTIME_MODES else "off"  # type: ignore[return-value]


def observation_agent_takes_over(mode: AgentRuntimeMode) -> bool:
    return mode in {"diagnosis", "active"}


def observation_agent_tracks_shadow(mode: AgentRuntimeMode) -> bool:
    return mode == "shadow"


def action_agents_take_over(mode: AgentRuntimeMode) -> bool:
    return mode == "active"


def resolve_approved_agent_runtime_mode(
    requested: str | None,
    approved_stage: str | None,
) -> AgentRuntimeMode:
    requested_mode = normalize_agent_runtime_mode(requested)
    approved_mode = normalize_agent_runtime_mode(approved_stage)
    if _MODE_ORDER[requested_mode] <= _MODE_ORDER[approved_mode]:
        return requested_mode
    return approved_mode


def configured_agent_runtime_mode() -> AgentRuntimeMode:
    return resolve_approved_agent_runtime_mode(
        os.getenv("SMARTOPS_AGENT_RUNTIME_MODE"),
        os.getenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE"),
    )


__all__ = [
    "AGENT_RUNTIME_MODES",
    "AgentRuntimeMode",
    "action_agents_take_over",
    "configured_agent_runtime_mode",
    "normalize_agent_runtime_mode",
    "observation_agent_tracks_shadow",
    "observation_agent_takes_over",
    "resolve_approved_agent_runtime_mode",
]
