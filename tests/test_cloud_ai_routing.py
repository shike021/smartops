from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from cloud.backend.app import main as cloud_main
from cloud.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from cloud.backend.app.main import app
from cloud.backend.app.services.ai_gateway import CloudAIProviderError


ENCRYPTION_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"


def _client(monkeypatch, transport):
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: transport
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", ENCRYPTION_KEY)
    return TestClient(app), session_factory


def _create_healthy_model(client: TestClient, name: str, model_name: str) -> dict[str, object]:
    created = client.post(
        "/api/cloud/ai/models",
        json={
            "provider_name": name,
            "endpoint": f"https://{name}.example/v1",
            "api_key": f"sk-{name}",
            "upstream_model_id": model_name,
            "display_name": model_name,
        },
    )
    assert created.status_code == 201, created.text
    model = created.json()
    checked = client.post(f"/api/cloud/ai/models/{model['model_id']}/test")
    assert checked.status_code == 200, checked.text
    return {"model": model}


def _activate(client: TestClient, license_key: str) -> str:
    activated = client.post(
        "/api/cloud/installations/activate",
        json={"license_key": license_key, "machine_fingerprint_hash": "routing-fingerprint", "center_version": "0.1.0", "asset_count": 1},
    )
    assert activated.status_code == 200, activated.text
    return activated.json()["signed_license_token"]


def _route_license(client: TestClient, primary_model_id: str, fallback_model_id: str) -> tuple[str, str]:
    route = client.post("/api/cloud/ai/routes", json={"name": "标准事件分析", "enabled": True})
    assert route.status_code == 201, route.text
    route_id = route.json()["route_id"]
    targets = client.put(
        f"/api/cloud/ai/routes/{route_id}/targets",
        json={"targets": [{"model_id": primary_model_id, "priority": 1}, {"model_id": fallback_model_id, "priority": 2}]},
    )
    assert targets.status_code == 200, targets.text
    license_record = client.post(
        "/api/cloud/licenses",
        json={"customer_id": "cust-routing", "partner_id": "partner-routing", "max_assets": 10, "enabled_features": ["ai_analysis"], "allowed_modes": ["playbook"], "expires_in_days": 30},
    ).json()
    authorized = client.put(
        f"/api/cloud/licenses/{license_record['license_id']}/ai-routes",
        json={"route_ids": [route_id], "default_route_id": route_id},
    )
    assert authorized.status_code == 200, authorized.text
    return license_record["license_id"], license_record["license_key"]


def test_openai_compatible_route_uses_fallback_and_keeps_usage_safe(monkeypatch) -> None:
    calls: list[str] = []

    def transport(_url, _headers, payload, _timeout):
        model = payload["model"]
        if payload["messages"][1]["content"].find("provider_test") >= 0:
            return {"summary": "测试成功", "severity": "low", "confidence": 0.9}
        calls.append(model)
        if model == "primary-model":
            raise CloudAIProviderError("rate limited", status_code=429)
        return {
            "choices": [{"message": {"content": '{"summary":"备用模型分析","severity":"medium","confidence":0.7}'}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
        }

    client, _ = _client(monkeypatch, transport)
    try:
        primary = _create_healthy_model(client, "primary", "primary-model")
        fallback = _create_healthy_model(client, "fallback", "fallback-model")
        license_id, license_key = _route_license(client, primary["model"]["model_id"], fallback["model"]["model_id"])

        response = client.post(
            "/api/cloud/ai/analyze",
            headers={"Authorization": f"Bearer {_activate(client, license_key)}"},
            json={"context": {"incident_id": "inc-route", "raw_log_snippets": [{"message": "secret log"}]}},
        )

        assert response.status_code == 200, response.text
        assert response.json()["summary"] == "备用模型分析"
        assert calls == ["primary-model", "fallback-model"]
        usage = client.get(f"/api/cloud/ai/usage?license_id={license_id}").json()["items"]
        assert usage[0]["result"] == "success"
        assert usage[0]["attempt_count"] == 2
        assert usage[0]["total_tokens"] == 18
        assert "secret log" not in str(usage)
        assert "sk-primary" not in str(usage)
        assert "primary.example" not in str(usage)
    finally:
        app.dependency_overrides.clear()


def test_non_retryable_upstream_error_does_not_try_fallback(monkeypatch) -> None:
    calls: list[str] = []

    def transport(_url, _headers, payload, _timeout):
        model = payload["model"]
        if payload["messages"][1]["content"].find("provider_test") >= 0:
            return {"summary": "测试成功", "severity": "low", "confidence": 0.9}
        calls.append(model)
        raise CloudAIProviderError("unauthorized", status_code=401)

    client, _ = _client(monkeypatch, transport)
    try:
        primary = _create_healthy_model(client, "primary-auth", "primary-auth-model")
        fallback = _create_healthy_model(client, "fallback-auth", "fallback-auth-model")
        license_id, license_key = _route_license(client, primary["model"]["model_id"], fallback["model"]["model_id"])

        response = client.post(
            "/api/cloud/ai/analyze",
            headers={"Authorization": f"Bearer {_activate(client, license_key)}"},
            json={"context": {"incident_id": "inc-auth"}},
        )

        assert response.status_code == 502
        assert calls == ["primary-auth-model"]
        usage = client.get(f"/api/cloud/ai/usage?license_id={license_id}").json()["items"]
        assert usage[0]["result"] == "failed"
        assert usage[0]["attempt_count"] == 1
        assert usage[0]["route_id"] is not None
    finally:
        app.dependency_overrides.clear()


def test_retryable_failures_open_provider_circuit_and_skip_primary(monkeypatch) -> None:
    calls: list[str] = []

    def transport(_url, _headers, payload, _timeout):
        model = payload["model"]
        if payload["messages"][1]["content"].find("provider_test") >= 0:
            return {"summary": "测试成功", "severity": "low", "confidence": 0.9}
        calls.append(model)
        if model == "circuit-primary":
            raise CloudAIProviderError("unavailable", status_code=503)
        return {"summary": "备用成功", "severity": "medium", "confidence": 0.7}

    client, _ = _client(monkeypatch, transport)
    try:
        primary = _create_healthy_model(client, "circuit-primary-provider", "circuit-primary")
        fallback = _create_healthy_model(client, "circuit-fallback-provider", "circuit-fallback")
        _, license_key = _route_license(client, primary["model"]["model_id"], fallback["model"]["model_id"])
        token = _activate(client, license_key)

        for number in range(4):
            response = client.post(
                "/api/cloud/ai/analyze",
                headers={"Authorization": f"Bearer {token}"},
                json={"context": {"incident_id": f"inc-circuit-{number}"}},
            )
            assert response.status_code == 200, response.text

        assert calls.count("circuit-primary") == 3
        assert calls.count("circuit-fallback") == 4
    finally:
        app.dependency_overrides.clear()


def test_model_gateway_migration_creates_routing_and_usage_tables(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    database_url = f"sqlite+pysqlite:///{tmp_path / 'model-gateway.db'}"
    config = Config(str(root / "cloud/backend/alembic.ini"))
    config.set_main_option("script_location", str(root / "cloud/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "head")

    inspector = inspect(create_engine(database_url))
    assert {
        "ai_model_routes",
        "ai_model_route_targets",
        "license_ai_model_routes",
        "ai_usage_records",
    }.issubset(set(inspector.get_table_names()))
    workload_index = any(
        index["name"] == "uq_license_ai_model_routes_workload" and index["unique"]
        for index in inspector.get_indexes("license_ai_model_routes")
    )
    workload_constraint = any(
        constraint["name"] == "uq_license_ai_model_routes_workload"
        for constraint in inspector.get_unique_constraints("license_ai_model_routes")
    )
    assert workload_index or workload_constraint, "workload unique constraint not found"
    usage_columns = {
        column["name"] for column in inspector.get_columns("ai_usage_records")
    }
    assert "context_hash" in usage_columns


def test_openai_model_owns_connection_configuration_and_can_be_tested(monkeypatch) -> None:
    def transport(_url, _headers, payload, _timeout):
        assert payload["model"] == "ops-model"
        return {"summary": "测试成功", "severity": "low", "confidence": 0.9}

    client, _ = _client(monkeypatch, transport)
    try:
        created = client.post(
            "/api/cloud/ai/models",
            json={
                "provider_name": "OpenAI 兼容服务",
                "endpoint": "https://models.example/v1",
                "api_key": "sk-model-owned-secret",
                "upstream_model_id": "ops-model",
                "display_name": "运维分析模型",
            },
        )

        assert created.status_code == 201, created.text
        model = created.json()
        assert model["provider_name"] == "OpenAI 兼容服务"
        assert model["endpoint"] == "https://models.example/v1"
        assert model["api_key_configured"] is True
        assert "sk-model-owned-secret" not in str(model)
        checked = client.post(f"/api/cloud/ai/models/{model['model_id']}/test")
        assert checked.status_code == 200, checked.text
        assert checked.json()["model"]["last_test_status"] == "healthy"
    finally:
        app.dependency_overrides.clear()


def test_model_owned_connection_migration_removes_provider_table(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    database_url = f"sqlite+pysqlite:///{tmp_path / 'model-owned-connection.db'}"
    config = Config(str(root / "cloud/backend/alembic.ini"))
    config.set_main_option("script_location", str(root / "cloud/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "head")

    inspector = inspect(create_engine(database_url))
    assert "ai_providers" not in inspector.get_table_names()
    fields = {column["name"] for column in inspector.get_columns("ai_models")}
    assert {"provider_name", "endpoint", "encrypted_api_key", "circuit_open_until"}.issubset(fields)
    assert "provider_id" not in fields


def test_model_owned_connection_migration_copies_existing_provider_configuration(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    database_url = f"sqlite+pysqlite:///{tmp_path / 'model-owned-copy.db'}"
    config = Config(str(root / "cloud/backend/alembic.ini"))
    config.set_main_option("script_location", str(root / "cloud/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "d3e7f9a1c204")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO ai_providers (provider_id, name, endpoint, encrypted_api_key, adapter_type, enabled, created_at, updated_at, last_test_status, consecutive_retryable_failures) VALUES ('provider_old', '旧模型服务', 'https://old.example/v1', 'encrypted-value', 'openai_compatible', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'healthy', 2)")
        connection.exec_driver_sql("INSERT INTO ai_models (model_id, provider_id, upstream_model_id, display_name, capabilities, enabled, is_global_default, created_at, updated_at, last_test_status) VALUES ('model_old', 'provider_old', 'old-model', '旧运维模型', '[]', 1, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'healthy')")

    command.upgrade(config, "head")

    with engine.connect() as connection:
        row = connection.exec_driver_sql("SELECT provider_name, endpoint, encrypted_api_key, consecutive_retryable_failures FROM ai_models WHERE model_id = 'model_old'").one()
    assert tuple(row) == ("旧模型服务", "https://old.example/v1", "encrypted-value", 2)
