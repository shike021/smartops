from __future__ import annotations

import pytest

from center.backend.app.agents.mcp_adapter import MCPBoundContext
from center.backend.app.agents.mcp_capability import (
    MCPCapabilityError,
    issue_mcp_capability,
    verify_mcp_capability,
)


def test_mcp_capability_round_trip_is_bound_to_execution_context(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "test-center-key")
    context = MCPBoundContext(
        session_id="ags_1",
        task_id="agt_1",
        execution_task_id="optask_1",
        plan_id="plan_1",
        grant_id="grant_1",
    )
    assert verify_mcp_capability(issue_mcp_capability(context)) == context


def test_mcp_capability_rejects_tampering(monkeypatch) -> None:
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", "test-center-key")
    context = MCPBoundContext("ags_1", "agt_1", "optask_1", "plan_1", "grant_1")
    token = issue_mcp_capability(context)
    with pytest.raises(MCPCapabilityError):
        verify_mcp_capability(token[:-1] + ("A" if token[-1] != "A" else "B"))
