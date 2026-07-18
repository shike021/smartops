from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from cloud.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from cloud.backend.app import main as cloud_main
from cloud.backend.app.main import app
from cloud.backend.app.models import AIModel, AIProvider, CloudAuditLog, LicenseAIModel
from cloud.backend.app.services.ai_gateway import CloudAIProviderError


def test_provider_create_requires_cloud_key_and_never_returns_api_key(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    monkeypatch.delenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", raising=False)
    try:
        client = TestClient(app)
        payload = {
            "name": "测试供应商",
            "endpoint": "HTTPS://provider.example/v1/",
            "api_key": "sk-provider-secret",
        }

        missing_key = client.post("/api/cloud/ai/providers", json=payload)
        assert missing_key.status_code == 400
        assert "SMARTOPS_CLOUD_ENCRYPTION_KEY" in missing_key.json()["detail"]
        assert "SMARTOPS_CENTER_ENCRYPTION_KEY" not in missing_key.json()["detail"]

        monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
        created = client.post("/api/cloud/ai/providers", json=payload)

        assert created.status_code == 201
        body = created.json()
        assert body["endpoint"] == "https://provider.example/v1"
        assert body["api_key_configured"] is True
        assert "api_key" not in body
        assert "sk-provider-secret" not in str(body)

        with session_factory() as session:
            provider = session.get(AIProvider, body["provider_id"])
            assert provider is not None
            assert provider.encrypted_api_key != "sk-provider-secret"
            assert "sk-provider-secret" not in provider.encrypted_api_key
    finally:
        app.dependency_overrides.clear()


def test_provider_create_rejects_standard_base64_cloud_encryption_key(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "//////////////////////////////////////////8=")
    try:
        response = TestClient(app).post(
            "/api/cloud/ai/providers",
            json={"name": "Provider", "endpoint": "https://provider.example/v1", "api_key": "sk-secret"},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "SMARTOPS_CLOUD_ENCRYPTION_KEY 未配置或无效"
    finally:
        app.dependency_overrides.clear()


def test_duplicate_provider_name_returns_conflict(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    try:
        client = TestClient(app, raise_server_exceptions=False)
        payload = {"name": "Provider", "endpoint": "https://provider.example/v1", "api_key": "sk-secret"}
        assert client.post("/api/cloud/ai/providers", json=payload).status_code == 201
        duplicate = client.post("/api/cloud/ai/providers", json=payload)
        assert duplicate.status_code == 409
        assert duplicate.json()["detail"] == "AI 供应商名称已存在"
    finally:
        app.dependency_overrides.clear()


def test_untested_model_cannot_be_selected_as_global_default(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    try:
        client = TestClient(app)
        provider = client.post(
            "/api/cloud/ai/providers",
            json={"name": "Provider", "endpoint": "https://provider.example/v1", "api_key": "sk-secret"},
        ).json()
        created = client.post(
            "/api/cloud/ai/models",
            json={
                "provider_id": provider["provider_id"],
                "upstream_model_id": "ops-model",
                "display_name": "运维模型",
                "capabilities": ["analysis"],
            },
        )
        assert created.status_code == 201

        rejected = client.patch(f"/api/cloud/ai/models/{created.json()['model_id']}", json={"is_global_default": True})
        assert rejected.status_code == 409
        assert rejected.json()["detail"] == "模型尚未通过健康测试，不能设为默认模型"
    finally:
        app.dependency_overrides.clear()


def test_license_model_authorization_exposes_safe_fields_and_protects_default(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        assert url == "https://provider.example/v1/chat/completions"
        assert headers["Authorization"] == "Bearer sk-secret"
        assert payload["model"] == "ops-model"
        return {"summary": "测试成功", "severity": "low", "confidence": 0.9}

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: transport
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    try:
        client = TestClient(app)
        provider = client.post(
            "/api/cloud/ai/providers",
            json={"name": "Provider", "endpoint": "https://provider.example/v1", "api_key": "sk-secret"},
        ).json()
        model = client.post(
            "/api/cloud/ai/models",
            json={
                "provider_id": provider["provider_id"],
                "upstream_model_id": "ops-model",
                "display_name": "运维模型",
                "capabilities": ["analysis"],
            },
        ).json()
        tested = client.post(f"/api/cloud/ai/providers/{provider['provider_id']}/test", json={"model_id": model["model_id"]})
        assert tested.status_code == 200
        assert tested.json()["status"] == "healthy"

        created_license = client.post(
            "/api/cloud/licenses",
            json={
                "customer_id": "cust_models",
                "partner_id": "partner_models",
                "max_assets": 10,
                "enabled_features": ["ai_analysis"],
                "allowed_modes": ["playbook"],
                "expires_in_days": 30,
            },
        ).json()
        assigned = client.put(
            f"/api/cloud/licenses/{created_license['license_id']}/models",
            json={"model_ids": [model["model_id"]], "default_model_id": model["model_id"]},
        )
        assert assigned.status_code == 200
        assert assigned.json()["items"] == [
            {
                "model_id": model["model_id"],
                "alias": "运维模型",
                "capabilities": ["analysis"],
                "health": "healthy",
                "available": True,
                "is_default": True,
            }
        ]
        assert "provider.example" not in assigned.text
        assert "ops-model" not in assigned.text
        assert "sk-secret" not in assigned.text

        assert client.patch(f"/api/cloud/ai/models/{model['model_id']}", json={"enabled": False}).status_code == 409
        assert client.delete(f"/api/cloud/ai/models/{model['model_id']}").status_code == 409
        assert client.patch(f"/api/cloud/ai/providers/{provider['provider_id']}", json={"enabled": False}).status_code == 409

        with session_factory() as session:
            assert session.get(AIModel, model["model_id"]).last_test_status == "healthy"
            association = session.get(LicenseAIModel, {"license_id": created_license["license_id"], "model_id": model["model_id"]})
            assert association is not None and association.is_default is True
    finally:
        app.dependency_overrides.clear()


def test_cloud_model_catalog_revision_creates_relational_constraints(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    database_url = f"sqlite+pysqlite:///{tmp_path / 'cloud-model-catalog.db'}"
    config = Config(str(root / "cloud/backend/alembic.ini"))
    config.set_main_option("script_location", str(root / "cloud/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "head")

    inspector = inspect(create_engine(database_url))
    assert {"ai_providers", "ai_models", "license_ai_models"}.issubset(set(inspector.get_table_names()))
    assert any(index["name"] == "uq_ai_models_one_global_default" and index["unique"] for index in inspector.get_indexes("ai_models"))
    assert any(index["name"] == "uq_license_ai_models_one_default" and index["unique"] for index in inspector.get_indexes("license_ai_models"))
    assert any(
        constraint["name"] == "uq_ai_models_provider_upstream"
        for constraint in inspector.get_unique_constraints("ai_models")
    )


def test_legacy_env_import_tests_provider_at_startup_then_promotes_and_associates_existing_licenses(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    initialize_database(engine)
    captured: list[dict[str, object]] = []

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        captured.append({"url": url, "headers": headers, "payload": payload})
        return {"summary": "数据库模型响应", "severity": "medium", "confidence": 0.7}

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: transport
    monkeypatch.setattr(cloud_main, "SessionLocal", session_factory)
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_ENDPOINT", "https://legacy.example/v1")
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_API_KEY", "sk-legacy-key")
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_MODEL", "legacy-ops-model")
    try:
        client = TestClient(app)
        created_license = client.post(
            "/api/cloud/licenses",
            json={
                "customer_id": "cust_import",
                "partner_id": "partner_import",
                "max_assets": 10,
                "enabled_features": ["ai_analysis"],
                "allowed_modes": ["playbook"],
                "expires_in_days": 30,
            },
        ).json()
        with TestClient(app) as started_client:
            assert captured
            assert '"provider_test": true' in captured[0]["payload"]["messages"][1]["content"]
            activated = started_client.post(
                "/api/cloud/installations/activate",
                json={
                    "license_key": created_license["license_key"],
                    "machine_fingerprint_hash": "fp-import",
                    "center_version": "0.1.0",
                    "asset_count": 1,
                },
            ).json()
            response = started_client.post(
                "/api/cloud/ai/analyze",
                headers={"Authorization": f"Bearer {activated['signed_license_token']}"},
                json={"context": {"incident_id": "inc_import"}},
            )
            assert response.status_code == 200
            assert response.json()["summary"] == "数据库模型响应"
            assert captured[-1]["url"] == "https://legacy.example/v1/chat/completions"
            assert captured[-1]["headers"] == {"Authorization": "Bearer sk-legacy-key", "Content-Type": "application/json"}
            assert captured[-1]["payload"]["model"] == "legacy-ops-model"

            later_license = started_client.post(
                "/api/cloud/licenses",
                json={
                    "customer_id": "cust_after_import",
                    "partner_id": "partner_import",
                    "max_assets": 10,
                    "enabled_features": ["ai_analysis"],
                    "allowed_modes": ["playbook"],
                    "expires_in_days": 30,
                },
            ).json()
            rejected_assignment = started_client.put(
                f"/api/cloud/licenses/{later_license['license_id']}/models",
                json={"model_ids": ["placeholder"], "default_model_id": "placeholder"},
            )
            assert rejected_assignment.status_code == 400

            with session_factory() as session:
                provider = session.scalar(select(AIProvider))
                model = session.scalar(select(AIModel))
                association = session.get(LicenseAIModel, {"license_id": created_license["license_id"], "model_id": model.model_id})
                assert provider is not None and provider.encrypted_api_key != "sk-legacy-key"
                assert model is not None and model.last_test_status == "healthy" and model.is_global_default is True
                assert association is not None and association.is_default is True
                assert session.get(LicenseAIModel, {"license_id": later_license["license_id"], "model_id": model.model_id}) is None
                assert len(list(session.scalars(select(AIProvider)))) == 1
                assert len(list(session.scalars(select(AIModel)))) == 1
                analysis_audit = session.scalar(
                    select(CloudAuditLog)
                    .where(CloudAuditLog.event_type == "managed_ai_analysis_requested")
                    .order_by(CloudAuditLog.audit_id.desc())
                )
                assert analysis_audit is not None
                assert analysis_audit.payload["result"] == "success"
                assert analysis_audit.payload["status_category"] == "success"
                assert analysis_audit.payload["provider_id"] == provider.provider_id
                assert analysis_audit.payload["model_id"] == model.model_id

            rejected_reassignment = started_client.put(
                f"/api/cloud/licenses/{later_license['license_id']}/models",
                json={"model_ids": [model.model_id], "default_model_id": model.model_id},
            )
            assert rejected_reassignment.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_failed_legacy_startup_import_stays_unassigned_and_cannot_route(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    captured: list[dict[str, object]] = []

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def failing_transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        captured.append({"url": url, "headers": headers, "payload": payload})
        raise CloudAIProviderError("upstream body includes sk-legacy-key and https://legacy.example/v1?token=hidden")

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: failing_transport
    monkeypatch.setattr(cloud_main, "SessionLocal", session_factory)
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_ENDPOINT", "https://legacy.example/v1")
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_API_KEY", "sk-legacy-key")
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_MODEL", "legacy-ops-model")
    try:
        client = TestClient(app)
        created_license = client.post(
            "/api/cloud/licenses",
            json={
                "customer_id": "cust_failed_import",
                "partner_id": "partner_import",
                "max_assets": 10,
                "enabled_features": ["ai_analysis"],
                "allowed_modes": ["playbook"],
                "expires_in_days": 30,
            },
        ).json()

        with TestClient(app) as started_client:
            assert len(captured) == 1
            assert '"provider_test": true' in captured[0]["payload"]["messages"][1]["content"]
            activated = started_client.post(
                "/api/cloud/installations/activate",
                json={
                    "license_key": created_license["license_key"],
                    "machine_fingerprint_hash": "fp-failed-import",
                    "center_version": "0.1.0",
                    "asset_count": 1,
                },
            ).json()
            response = started_client.post(
                "/api/cloud/ai/analyze",
                headers={"Authorization": f"Bearer {activated['signed_license_token']}"},
                json={"context": {"incident_id": "inc_failed_import"}},
            )
            assert response.status_code == 503
            assert response.json()["detail"] == "许可证未授权可用托管模型"
            assert len(captured) == 1

        with session_factory() as session:
            provider = session.scalar(select(AIProvider))
            model = session.scalar(select(AIModel))
            assert provider is not None and provider.last_test_status == "failed"
            assert model is not None and model.last_test_status == "failed" and model.is_global_default is False
            assert not list(session.scalars(select(LicenseAIModel)))
            startup_audit = session.scalar(
                select(CloudAuditLog)
                .where(CloudAuditLog.event_type == "legacy_ai_environment_imported")
                .order_by(CloudAuditLog.audit_id.desc())
            )
            assert startup_audit is not None
            assert startup_audit.payload["result"] == "failed"
            assert startup_audit.payload["status_category"] == "provider_request_failed"
            assert "sk-legacy-key" not in str(startup_audit.payload)
            assert "legacy.example" not in str(startup_audit.payload)
    finally:
        app.dependency_overrides.clear()


def test_new_license_without_explicit_model_association_fails_closed(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    captured: dict[str, object] = {}

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        captured.update({"url": url, "headers": headers, "payload": payload})
        return {"summary": "默认模型响应", "severity": "low", "confidence": 0.8}

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: transport
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    monkeypatch.delenv("SMARTOPS_CLOUD_AI_ENDPOINT", raising=False)
    monkeypatch.delenv("SMARTOPS_CLOUD_AI_API_KEY", raising=False)
    monkeypatch.delenv("SMARTOPS_CLOUD_AI_MODEL", raising=False)
    try:
        client = TestClient(app)
        provider = client.post(
            "/api/cloud/ai/providers",
            json={"name": "Provider", "endpoint": "https://provider.example/v1", "api_key": "sk-secret"},
        ).json()
        model = client.post(
            "/api/cloud/ai/models",
            json={
                "provider_id": provider["provider_id"],
                "upstream_model_id": "ops-model",
                "display_name": "运维模型",
            },
        ).json()
        assert client.post(f"/api/cloud/ai/providers/{provider['provider_id']}/test", json={"model_id": model["model_id"]}).status_code == 200
        assert client.patch(f"/api/cloud/ai/models/{model['model_id']}", json={"is_global_default": True}).status_code == 200
        captured.clear()
        license_record = client.post(
            "/api/cloud/licenses",
            json={
                "customer_id": "cust_legacy",
                "partner_id": "partner_legacy",
                "max_assets": 10,
                "enabled_features": ["ai_analysis"],
                "allowed_modes": ["playbook"],
                "expires_in_days": 30,
            },
        ).json()
        installation = client.post(
            "/api/cloud/installations/activate",
            json={
                "license_key": license_record["license_key"],
                "machine_fingerprint_hash": "fp-legacy-default",
                "center_version": "0.1.0",
                "asset_count": 1,
            },
        ).json()

        response = client.post(
            "/api/cloud/ai/analyze",
            headers={"Authorization": f"Bearer {installation['signed_license_token']}"},
            json={"context": {"incident_id": "inc_legacy_default"}},
        )
        assert response.status_code == 503
        assert response.json()["detail"] == "许可证未授权可用托管模型"
        assert not captured
        with session_factory() as session:
            assert session.scalar(select(LicenseAIModel).where(LicenseAIModel.license_id == license_record["license_id"])) is None
    finally:
        app.dependency_overrides.clear()


def test_license_assignment_rejects_any_untested_model(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        return {"summary": "测试成功", "severity": "low", "confidence": 0.9}

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: transport
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    try:
        client = TestClient(app)
        provider = client.post(
            "/api/cloud/ai/providers",
            json={"name": "Provider", "endpoint": "https://provider.example/v1", "api_key": "sk-secret"},
        ).json()
        healthy_model = client.post(
            "/api/cloud/ai/models",
            json={"provider_id": provider["provider_id"], "upstream_model_id": "healthy", "display_name": "健康模型"},
        ).json()
        untested_model = client.post(
            "/api/cloud/ai/models",
            json={"provider_id": provider["provider_id"], "upstream_model_id": "untested", "display_name": "未测试模型"},
        ).json()
        assert client.post(f"/api/cloud/ai/providers/{provider['provider_id']}/test", json={"model_id": healthy_model["model_id"]}).status_code == 200
        license_record = client.post(
            "/api/cloud/licenses",
            json={
                "customer_id": "cust_assignment",
                "partner_id": "partner_assignment",
                "max_assets": 10,
                "enabled_features": ["ai_analysis"],
                "allowed_modes": ["playbook"],
                "expires_in_days": 30,
            },
        ).json()

        assigned = client.put(
            f"/api/cloud/licenses/{license_record['license_id']}/models",
            json={"model_ids": [healthy_model["model_id"], untested_model["model_id"]], "default_model_id": healthy_model["model_id"]},
        )

        assert assigned.status_code == 409
        assert assigned.json()["detail"] == "模型尚未通过健康测试，不能授权给许可证"
    finally:
        app.dependency_overrides.clear()


def test_startup_rejects_legacy_provider_environment_without_cloud_encryption_key(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    monkeypatch.setattr(cloud_main, "SessionLocal", session_factory)
    monkeypatch.delenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", raising=False)
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_ENDPOINT", "https://legacy.example/v1")
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_API_KEY", "sk-legacy-key")
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_MODEL", "legacy-ops-model")

    with pytest.raises(RuntimeError, match="SMARTOPS_CLOUD_ENCRYPTION_KEY"):
        with TestClient(app):
            pass


def test_provider_and_model_reads_preserve_rotation_contract_and_hide_test_failure_secret(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def failing_transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        raise CloudAIProviderError("upstream body includes sk-provider-secret and https://provider.example/v1?token=hidden")

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: failing_transport
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    try:
        client = TestClient(app)
        invalid_endpoint = client.post(
            "/api/cloud/ai/providers",
            json={"name": "Invalid", "endpoint": "https://user:pass@provider.example/v1?token=hidden", "api_key": "sk-invalid"},
        )
        assert invalid_endpoint.status_code == 400
        assert "token=hidden" not in invalid_endpoint.text

        provider = client.post(
            "/api/cloud/ai/providers",
            json={"name": "Provider", "endpoint": "https://provider.example/v1", "api_key": "sk-provider-secret"},
        ).json()
        model = client.post(
            "/api/cloud/ai/models",
            json={
                "provider_id": provider["provider_id"],
                "upstream_model_id": "ops-model",
                "display_name": "运维模型",
            },
        ).json()

        assert client.get(f"/api/cloud/ai/providers/{provider['provider_id']}").json()["provider_id"] == provider["provider_id"]
        assert client.get(f"/api/cloud/ai/models/{model['model_id']}").json()["model_id"] == model["model_id"]

        with session_factory() as session:
            encrypted_before = session.get(AIProvider, provider["provider_id"]).encrypted_api_key
        preserved = client.patch(f"/api/cloud/ai/providers/{provider['provider_id']}", json={"name": "Renamed"})
        assert preserved.status_code == 200
        with session_factory() as session:
            assert session.get(AIProvider, provider["provider_id"]).encrypted_api_key == encrypted_before
        rotated = client.patch(f"/api/cloud/ai/providers/{provider['provider_id']}", json={"api_key": "sk-rotated"})
        assert rotated.status_code == 200
        assert "sk-rotated" not in rotated.text
        assert client.patch(f"/api/cloud/ai/providers/{provider['provider_id']}", json={"api_key": ""}).status_code == 400

        failed = client.post(f"/api/cloud/ai/providers/{provider['provider_id']}/test", json={"model_id": model["model_id"]})
        assert failed.status_code == 502
        assert failed.json()["detail"] == "供应商连通性测试失败"
        assert "sk-provider-secret" not in failed.text
        assert "provider.example" not in failed.text
        assert client.patch(f"/api/cloud/ai/models/{model['model_id']}", json={"is_global_default": True}).status_code == 409

        with session_factory() as session:
            failed_model = session.get(AIModel, model["model_id"])
            audit = session.scalar(select(CloudAuditLog).where(CloudAuditLog.event_type == "ai_provider_tested"))
            assert failed_model is not None and failed_model.last_test_status == "failed"
            assert audit is not None and audit.payload["error_category"] == "provider_request_failed"
            assert "sk-provider-secret" not in str(audit.payload)
            assert "provider.example" not in str(audit.payload)
    finally:
        app.dependency_overrides.clear()
