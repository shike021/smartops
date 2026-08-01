from center.backend.app.agents.modes import (
    action_agents_take_over,
    normalize_agent_runtime_mode,
    observation_agent_tracks_shadow,
    observation_agent_takes_over,
    resolve_approved_agent_runtime_mode,
)


def test_agent_runtime_mode_is_fail_closed_and_observation_takeover_is_staged() -> None:
    assert normalize_agent_runtime_mode(None) == "off"
    assert normalize_agent_runtime_mode("typo") == "off"
    assert normalize_agent_runtime_mode("shadow") == "shadow"
    assert observation_agent_takes_over("off") is False
    assert observation_agent_takes_over("shadow") is False
    assert observation_agent_tracks_shadow("shadow") is True
    assert observation_agent_tracks_shadow("diagnosis") is False
    assert observation_agent_takes_over("diagnosis") is True
    assert observation_agent_takes_over("active") is True
    assert action_agents_take_over("diagnosis") is False
    assert action_agents_take_over("active") is True
    assert resolve_approved_agent_runtime_mode("active", "off") == "off"
    assert resolve_approved_agent_runtime_mode("active", "shadow") == "shadow"
    assert resolve_approved_agent_runtime_mode("active", "diagnosis") == "diagnosis"
    assert resolve_approved_agent_runtime_mode("active", "active") == "active"


def test_execution_takeover_uses_effective_approved_runtime_mode(monkeypatch) -> None:
    from center.backend.app.main import _execution_agent_active

    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_MODE", "active")
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE", "diagnosis")
    assert _execution_agent_active() is False

    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE", "active")
    assert _execution_agent_active() is True
