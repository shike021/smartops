from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud.backend.app import main as cloud_main
from cloud.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from cloud.backend.app.main import app
from cloud.backend.app.models import CloudAuditLog, Installation, InstallationHeartbeat, License
from cloud.backend.app.services.licenses import InstallationRepository, LicenseRepository
from cloud.backend.app.state import state


def test_license_repository_uses_the_highest_existing_identifier() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime.now(timezone.utc)

    with session_factory() as session:
        session.add(
            License(
                license_id="lic_000004",
                customer_id="existing_customer",
                partner_id="existing_partner",
                license_key_hash="existing-key-hash",
                max_assets=10,
                enabled_features=[],
                allowed_modes=[],
                status="active",
                issued_at=now,
                expires_at=now + timedelta(days=30),
                grace_period_days=7,
            )
        )
        session.commit()

        created, _ = LicenseRepository(session).create(
            cloud_main.LicenseCreate(
                customer_id="next_customer",
                partner_id="next_partner",
                max_assets=10,
                enabled_features=[],
                allowed_modes=[],
                expires_in_days=30,
            )
        )

        assert created.license_id == "lic_000005"


def test_installation_repository_uses_the_highest_existing_identifier() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    with session_factory() as session:
        session.add(
            Installation(
                installation_id="inst_000006",
                license_id="lic_existing",
                customer_id="existing_customer",
                partner_id="existing_partner",
                machine_fingerprint_hash="existing-fingerprint",
                center_version="0.1.0",
                asset_count=0,
                enabled_features=[],
                first_activated_at=datetime.now(timezone.utc),
                last_heartbeat_at=None,
                heartbeat_status="activated",
                license_status="active",
            )
        )
        session.commit()

        assert InstallationRepository(session)._next_installation_id() == "inst_000007"


def test_cloud_license_activation_and_heartbeat_write_to_database() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    state.licenses.clear()
    state.license_keys.clear()
    state.installations.clear()
    state.heartbeats.clear()

    try:
        client = TestClient(app)
        created = client.post(
            "/api/cloud/licenses",
            json={
                "customer_id": "cust_db",
                "partner_id": "partner_db",
                "max_assets": 500,
                "enabled_features": ["collection", "ai_analysis", "playbook_execution", "weekly_report"],
                "allowed_modes": ["playbook"],
                "expires_in_days": 30,
            },
        )
        assert created.status_code == 201
        license_id = created.json()["license_id"]
        license_key = created.json()["license_key"]

        activated = client.post(
            "/api/cloud/installations/activate",
            json={
                "license_key": license_key,
                "machine_fingerprint_hash": "fp_db",
                "center_version": "0.1.0",
                "asset_count": 12,
            },
        )
        assert activated.status_code == 200
        installation_id = activated.json()["installation_id"]

        missing_auth = client.post(
            f"/api/cloud/installations/{installation_id}/heartbeat",
            json={"asset_count": 13, "center_version": "0.1.1", "enabled_features": ["collection"]},
        )
        assert missing_auth.status_code == 401

        heartbeat = client.post(
            f"/api/cloud/installations/{installation_id}/heartbeat",
            json={"asset_count": 13, "center_version": "0.1.1", "enabled_features": ["collection"]},
            headers={"Authorization": f"Bearer {activated.json()['signed_license_token']}"},
        )
        assert heartbeat.status_code == 200

        with session_factory() as session:
            assert session.scalar(select(License.max_assets).where(License.license_id == license_id)) == 500
            assert session.scalar(select(Installation.asset_count).where(Installation.installation_id == installation_id)) == 13
            assert session.scalar(select(InstallationHeartbeat.asset_count).where(InstallationHeartbeat.installation_id == installation_id)) == 13

        dashboard = client.get("/api/cloud/dashboard")
        assert dashboard.status_code == 200
        body = dashboard.json()
        assert body["license_count"] == 1
        assert body["installation_count"] == 1
        assert body["active_installation_count"] == 1
        assert body["heartbeat_count"] == 1
        assert body["license_summary"] == {
            "total": 1,
            "by_status": {"active": 1},
            "total_asset_limit": 500,
        }
        assert body["installation_summary"]["total"] == 1
        assert body["installation_summary"]["by_version"] == {"0.1.1": 1}
        assert body["heartbeat_summary"]["active"] == 1
        assert body["asset_usage_summary"] == {
            "used_assets": 13,
            "max_assets": 500,
            "usage_percent": 3,
        }
        assert body["recent_audit_items"][0]["event_type"] == "installation_heartbeat"
        assert body["recent_audit_items"][0]["payload"]["installation_id"] == installation_id
    finally:
        app.dependency_overrides.clear()


def test_cloud_managed_ai_gateway_validates_installation_token_and_fails_without_assignment(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    state.licenses.clear()
    state.license_keys.clear()
    state.installations.clear()
    state.heartbeats.clear()
    monkeypatch.delenv("SMARTOPS_CLOUD_AI_ENDPOINT", raising=False)
    monkeypatch.delenv("SMARTOPS_CLOUD_AI_API_KEY", raising=False)
    monkeypatch.delenv("SMARTOPS_CLOUD_AI_MODEL", raising=False)

    try:
        client = TestClient(app)
        created = client.post(
            "/api/cloud/licenses",
            json={
                "customer_id": "cust_ai",
                "partner_id": "partner_ai",
                "max_assets": 100,
                "enabled_features": ["collection", "ai_analysis", "playbook_execution", "weekly_report"],
                "allowed_modes": ["playbook"],
                "expires_in_days": 30,
            },
        )
        license_key = created.json()["license_key"]
        activated = client.post(
            "/api/cloud/installations/activate",
            json={
                "license_key": license_key,
                "machine_fingerprint_hash": "fp_ai",
                "center_version": "0.1.0",
                "asset_count": 5,
            },
        )
        signed_token = activated.json()["signed_license_token"]

        no_auth = client.post("/api/cloud/ai/analyze", json={"context": {"incident_id": "inc_ai"}})
        assert no_auth.status_code == 401

        response = client.post(
            "/api/cloud/ai/analyze",
            headers={"Authorization": f"Bearer {signed_token}"},
            json={"context": {"incident_id": "inc_ai", "title": "Nginx 5xx", "raw_log_snippets": [{"message": "upstream timed out"}]}},
        )

        assert response.status_code == 503
        assert response.json()["detail"] == "许可证未授权可用托管模型"

        with session_factory() as session:
            audit = session.scalar(
                select(CloudAuditLog).where(CloudAuditLog.event_type == "managed_ai_analysis_requested").order_by(CloudAuditLog.audit_id.desc())
            )
            assert audit is not None
            assert audit.payload["result"] == "failed"
            assert audit.payload["status_category"] == "routing_unassigned"
            assert "provider_id" not in audit.payload
            assert "model_id" not in audit.payload
    finally:
        app.dependency_overrides.clear()


def test_cloud_managed_ai_provider_failure_commits_safe_audit_with_routing_ids(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        if '"provider_test": true' in payload["messages"][1]["content"]:
            return {"summary": "测试成功", "severity": "low", "confidence": 0.9}
        raise cloud_main.CloudAIProviderError("upstream body includes sk-provider-secret and https://provider.example/v1?token=hidden")

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: transport
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")
    monkeypatch.delenv("SMARTOPS_CLOUD_AI_ENDPOINT", raising=False)
    monkeypatch.delenv("SMARTOPS_CLOUD_AI_API_KEY", raising=False)
    monkeypatch.delenv("SMARTOPS_CLOUD_AI_MODEL", raising=False)
    try:
        client = TestClient(app)
        model = client.post(
            "/api/cloud/ai/models",
            json={"provider_name": "Provider", "endpoint": "https://provider.example/v1", "api_key": "sk-provider-secret", "upstream_model_id": "ops-model", "display_name": "运维模型"},
        ).json()
        assert client.post(f"/api/cloud/ai/models/{model['model_id']}/test").status_code == 200
        license_record = client.post(
            "/api/cloud/licenses",
            json={
                "customer_id": "cust_provider_failure",
                "partner_id": "partner_provider_failure",
                "max_assets": 10,
                "enabled_features": ["ai_analysis"],
                "allowed_modes": ["playbook"],
                "expires_in_days": 30,
            },
        ).json()
        assert client.put(
            f"/api/cloud/licenses/{license_record['license_id']}/models",
            json={"model_ids": [model["model_id"]], "default_model_id": model["model_id"]},
        ).status_code == 200
        installation = client.post(
            "/api/cloud/installations/activate",
            json={
                "license_key": license_record["license_key"],
                "machine_fingerprint_hash": "fp-provider-failure",
                "center_version": "0.1.0",
                "asset_count": 1,
            },
        ).json()

        response = client.post(
            "/api/cloud/ai/analyze",
            headers={"Authorization": f"Bearer {installation['signed_license_token']}"},
            json={"context": {"incident_id": "inc_provider_failure"}},
        )

        assert response.status_code == 502
        assert response.json()["detail"] == "托管模型调用失败"
        assert "sk-provider-secret" not in response.text
        assert "provider.example" not in response.text
        with session_factory() as session:
            audit = session.scalar(
                select(CloudAuditLog)
                .where(CloudAuditLog.event_type == "managed_ai_analysis_requested")
                .order_by(CloudAuditLog.audit_id.desc())
            )
            assert audit is not None
            assert audit.payload["result"] == "failed"
            assert audit.payload["status_category"] == "upstream_response_invalid"
            assert audit.payload["model_id"] == model["model_id"]
            assert "sk-provider-secret" not in str(audit.payload)
            assert "provider.example" not in str(audit.payload)
    finally:
        app.dependency_overrides.clear()


def test_cloud_managed_ai_gateway_never_uses_plaintext_environment_provider_fallback(monkeypatch) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    captured: dict[str, Any] = {}

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def fake_provider_transport(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        captured["url"] = url
        captured["headers"] = headers
        captured["payload"] = payload
        captured["timeout"] = timeout
        return {
            "choices": [
                {
                    "message": {
                        "content": (
                            '{"summary":"模型判断为上游超时","severity":"high","confidence":0.86,'
                            '"possible_causes":[{"name":"upstream timeout"}],'
                            '"evidence":[{"source":"nginx_error_log"}],'
                            '"suggested_actions":[{"title":"检查 upstream"}],'
                            '"recommended_playbooks":[{"playbook_id":"nginx_config_test"}],'
                            '"need_human_approval":true}'
                        )
                    }
                }
            ]
        }

    monkeypatch.setenv("SMARTOPS_CLOUD_AI_ENDPOINT", "https://provider.smartops.test/v1?secret=hidden")
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_API_KEY", "sk-cloud-provider-secret")
    monkeypatch.setenv("SMARTOPS_CLOUD_AI_MODEL", "ops-model")
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: fake_provider_transport
    state.licenses.clear()
    state.license_keys.clear()
    state.installations.clear()
    state.heartbeats.clear()

    try:
        client = TestClient(app)
        created = client.post(
            "/api/cloud/licenses",
            json={
                "customer_id": "cust_ai_provider",
                "partner_id": "partner_ai_provider",
                "max_assets": 100,
                "enabled_features": ["collection", "ai_analysis", "playbook_execution", "weekly_report"],
                "allowed_modes": ["playbook"],
                "expires_in_days": 30,
            },
        )
        activated = client.post(
            "/api/cloud/installations/activate",
            json={
                "license_key": created.json()["license_key"],
                "machine_fingerprint_hash": "fp_ai_provider",
                "center_version": "0.1.0",
                "asset_count": 5,
            },
        )
        signed_token = activated.json()["signed_license_token"]

        response = client.post(
            "/api/cloud/ai/analyze",
            headers={"Authorization": f"Bearer {signed_token}"},
            json={"context": {"incident_id": "inc_ai_provider", "title": "Nginx 5xx", "raw_log_snippets": [{"message": "upstream timed out"}]}},
        )

        assert response.status_code == 503
        assert response.json()["detail"] == "许可证未授权可用托管模型"
        assert "provider.smartops.test" not in response.text
        assert "sk-cloud-provider-secret" not in response.text
        assert not captured

        with session_factory() as session:
            audit = session.scalar(
                select(CloudAuditLog).where(CloudAuditLog.event_type == "managed_ai_analysis_requested").order_by(CloudAuditLog.audit_id.desc())
            )
            assert audit is not None
            assert audit.payload["result"] == "failed"
            assert audit.payload["status_category"] == "routing_unassigned"
            assert "provider_id" not in audit.payload
            assert "model_id" not in audit.payload
            assert "sk-cloud-provider-secret" not in str(audit.payload)
            assert "provider.smartops.test" not in str(audit.payload)
    finally:
        app.dependency_overrides.clear()
