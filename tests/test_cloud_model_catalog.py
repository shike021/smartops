from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from cloud.backend.app import main as cloud_main
from cloud.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from cloud.backend.app.main import app
from cloud.backend.app.models import AIModel, CloudAuditLog, LicenseAIModel
from cloud.backend.app.services.ai_gateway import CloudAIProviderError


KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"


def _client(monkeypatch, transport=None):
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    if transport:
        app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: transport
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", KEY)
    return TestClient(app), session_factory


def _create_model(client: TestClient, name="运维模型", model_id="ops-model"):
    response = client.post(
        "/api/cloud/ai/models",
        json={
            "provider_name": "OpenAI 兼容服务",
            "endpoint": "https://provider.example/v1",
            "api_key": "sk-model-secret",
            "upstream_model_id": model_id,
            "display_name": name,
            "capabilities": ["analysis"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_model_create_requires_cloud_key_and_never_returns_api_key(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    monkeypatch.delenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", raising=False)
    try:
        response = TestClient(app).post(
            "/api/cloud/ai/models",
            json={"provider_name": "测试服务", "endpoint": "https://provider.example/v1", "api_key": "sk-secret", "upstream_model_id": "ops", "display_name": "运维模型"},
        )
        assert response.status_code == 400
        assert "SMARTOPS_CLOUD_ENCRYPTION_KEY" in response.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_model_connection_read_and_key_rotation_stay_secret(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        model = _create_model(client)
        assert model["endpoint"] == "https://provider.example/v1"
        assert model["api_key_configured"] is True
        assert "sk-model-secret" not in str(model)
        with session_factory() as session:
            encrypted_before = session.get(AIModel, model["model_id"]).encrypted_api_key
        preserved = client.patch(f"/api/cloud/ai/models/{model['model_id']}", json={"provider_name": "已重命名服务"})
        assert preserved.status_code == 200
        with session_factory() as session:
            assert session.get(AIModel, model["model_id"]).encrypted_api_key == encrypted_before
        rotated = client.patch(f"/api/cloud/ai/models/{model['model_id']}", json={"api_key": "sk-rotated"})
        assert rotated.status_code == 200
        assert "sk-rotated" not in rotated.text
        assert client.patch(f"/api/cloud/ai/models/{model['model_id']}", json={"api_key": ""}).status_code == 400
    finally:
        app.dependency_overrides.clear()


def test_model_test_sets_health_without_exposing_connection_secret(monkeypatch) -> None:
    def failing_transport(*_args):
        raise CloudAIProviderError("upstream includes sk-model-secret and provider.example")

    client, session_factory = _client(monkeypatch, failing_transport)
    try:
        model = _create_model(client)
        response = client.post(f"/api/cloud/ai/models/{model['model_id']}/test")
        assert response.status_code == 502
        assert response.json()["detail"] == "模型连通性测试失败"
        assert "sk-model-secret" not in response.text
        with session_factory() as session:
            stored = session.get(AIModel, model["model_id"])
            audit = session.scalar(select(CloudAuditLog).where(CloudAuditLog.event_type == "ai_model_tested"))
            assert stored is not None and stored.last_test_status == "failed"
            assert audit is not None and "sk-model-secret" not in str(audit.payload)
    finally:
        app.dependency_overrides.clear()


def test_untested_model_cannot_be_selected_as_global_default(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        model = _create_model(client)
        rejected = client.patch(f"/api/cloud/ai/models/{model['model_id']}", json={"is_global_default": True})
        assert rejected.status_code == 409
        assert rejected.json()["detail"] == "模型尚未通过健康测试，不能设为默认模型"
    finally:
        app.dependency_overrides.clear()


def test_model_catalog_migration_removes_provider_table(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    database_url = f"sqlite+pysqlite:///{tmp_path / 'model-catalog.db'}"
    config = Config(str(root / "cloud/backend/alembic.ini"))
    config.set_main_option("script_location", str(root / "cloud/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "head")

    engine = create_engine(database_url)
    inspector = inspect(engine)
    assert "ai_providers" not in inspector.get_table_names()
    with engine.connect() as connection:
        global_default_index_sql = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'uq_ai_models_one_global_default'"
        ).scalar_one()
        variant_index_sql = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'uq_ai_models_endpoint_upstream_options'"
        ).scalar_one()
        model_table_sql = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'ai_models'"
        ).scalar_one()
    assert "UNIQUE" in global_default_index_sql.upper()
    assert "uq_ai_models_endpoint_upstream" not in model_table_sql
    assert "coalesce(reasoning_effort, '')" in variant_index_sql
    assert "coalesce(service_tier, '')" in variant_index_sql

    insert_sql = """
        INSERT INTO ai_models (
            model_id, provider_name, endpoint, encrypted_api_key, auth_type, adapter_type,
            upstream_model_id, reasoning_effort, service_tier, display_name, capabilities,
            enabled, is_global_default, created_at, updated_at, last_test_status,
            consecutive_retryable_failures, structured_output_mode
        ) VALUES (
            :model_id, 'OpenAI', 'codex://app-server', '', 'chatgpt_device_code',
            'codex_app_server', 'gpt-5.6-sol', :reasoning_effort, :service_tier,
            :display_name, '[]', 1, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'unknown', 0,
            'json_object'
        )
    """

    def insert_variant(model_id: str, reasoning_effort: str | None, service_tier: str | None) -> None:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                insert_sql,
                {
                    "model_id": model_id,
                    "reasoning_effort": reasoning_effort,
                    "service_tier": service_tier,
                    "display_name": model_id,
                },
            )

    insert_variant("variant_high", "high", None)
    insert_variant("variant_max", "max", None)
    insert_variant("variant_priority", "max", "priority")
    with pytest.raises(IntegrityError):
        insert_variant("variant_duplicate", "max", "priority")
