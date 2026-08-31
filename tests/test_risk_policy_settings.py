from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from center.backend.app.agents.execution_risk import RiskPolicyEngine
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import RiskPolicyVersion
from center.backend.app.services.risk_policies import RiskPolicyError, policy_snapshot_by_hash


def _client(monkeypatch) -> tuple[TestClient, object]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    monkeypatch.setenv("SMARTOPS_AUTH_DISABLED", "0")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_PASSWORD", "Center-Admin-2026!")
    app.dependency_overrides[get_session] = override_session
    client = TestClient(app)
    assert client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "Center-Admin-2026!"},
    ).status_code == 200
    return client, session_factory


def test_risk_policy_api_exposes_safe_default_and_registered_tools(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        response = client.get("/api/settings/risk-policy")
        assert response.status_code == 200
        payload = response.json()
        assert payload["published"]["version"] == "execution-risk-v1"
        assert payload["draft"] is None
        assert [item["level"] for item in payload["published"]["document"]["levels"]] == [
            "R0",
            "R1",
            "R2",
            "R3",
            "R4",
        ]
        assert payload["published"]["document"]["levels"][0]["execution_mode"] == "auto"
        assert payload["published"]["document"]["levels"][3]["execution_mode"] == "blocked"
        assert any(item["tool_name"] == "codex.agent.v1" for item in payload["tools"])
        assert all("minimum_risk" in item for item in payload["tools"])
    finally:
        app.dependency_overrides.clear()


def test_draft_publish_is_versioned_and_cannot_weaken_security_floor(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        current = client.get("/api/settings/risk-policy").json()["published"]["document"]
        levels = [dict(item) for item in current["levels"]]
        levels[1]["name"] = "低风险变更"
        levels[1]["max_assets"] = 3
        levels[1]["max_tool_calls"] = 8
        levels[1]["grant_ttl_minutes"] = 10

        saved = client.put(
            "/api/settings/risk-policy/draft",
            json={"levels": levels},
        )
        assert saved.status_code == 200
        assert saved.json()["draft"]["version"] == "execution-risk-v2"
        assert saved.json()["draft"]["document"]["levels"][1]["name"] == "低风险变更"

        weakened = [dict(item) for item in levels]
        weakened[0]["max_privilege"] = "controlled_write"
        rejected = client.put(
            "/api/settings/risk-policy/draft",
            json={"levels": weakened},
        )
        assert rejected.status_code == 422

        published = client.post("/api/settings/risk-policy/publish")
        assert published.status_code == 200
        assert published.json()["published"]["version"] == "execution-risk-v2"
        assert published.json()["draft"] is None

        next_levels = [dict(item) for item in published.json()["published"]["document"]["levels"]]
        next_levels[2]["description"] = "仅允许系统管理员批准的高权限受控任务。"
        assert client.put(
            "/api/settings/risk-policy/draft",
            json={"levels": next_levels},
        ).json()["draft"]["version"] == "execution-risk-v3"
        assert client.post("/api/settings/risk-policy/publish").status_code == 200

        with session_factory() as session:
            versions = list(session.scalars(select(RiskPolicyVersion).order_by(RiskPolicyVersion.version_number)))
            assert [(item.version_number, item.status) for item in versions] == [
                (2, "superseded"),
                (3, "published"),
            ]

            result = RiskPolicyEngine.from_session(session).assess(
                suggested_risk="R0",
                tool_risk="R0",
                capability_risk="R0",
                command_policy_risk="R0",
                asset_criticality_risk="R0",
                actor_permission_risk="R0",
                asset_count=2,
            )
            assert result.effective_risk == "R1"
            assert result.policy_version == "execution-risk-v3"
    finally:
        app.dependency_overrides.clear()


def test_policy_simulation_uses_deterministic_maximum_and_asset_limit(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        response = client.post(
            "/api/settings/risk-policy/simulate",
            json={
                "suggested_risk": "R0",
                "tool_risk": "R1",
                "command_policy_risk": "R0",
                "asset_criticality_risk": "R2",
                "actor_permission_risk": "R0",
                "asset_count": 1,
                "use_draft": False,
            },
        )
        assert response.status_code == 200
        assert response.json()["effective_risk"] == "R2"
        assert response.json()["decision"] == "系统管理员审批"
        assert response.json()["policy_version"] == "execution-risk-v1"
    finally:
        app.dependency_overrides.clear()


def test_missing_policy_snapshot_fails_closed() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        with pytest.raises(RiskPolicyError, match="拒绝生成执行授权"):
            policy_snapshot_by_hash(session, "f" * 64)
