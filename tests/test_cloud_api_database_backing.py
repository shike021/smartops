from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud.backend.app import main as cloud_main
from cloud.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from cloud.backend.app.main import app
from cloud.backend.app.models import CloudAuditLog, Installation, InstallationHeartbeat, License
from cloud.backend.app.state import state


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


def test_cloud_managed_ai_gateway_validates_installation_token_and_audits_request(monkeypatch) -> None:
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
    monkeypatch.setenv("SMARTOPS_ALLOW_BUILTIN_AI_FALLBACK", "1")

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

        assert response.status_code == 200
        body = response.json()
        assert body["summary"].startswith("SmartOps 托管 AI 已接收事件 inc_ai")
        assert body["need_human_approval"] is True
        assert "api_key" not in str(body).lower()
        assert "sk-" not in str(body)

        monkeypatch.setenv("SMARTOPS_ALLOW_BUILTIN_AI_FALLBACK", "0")
        unavailable = client.post(
            "/api/cloud/ai/analyze",
            headers={"Authorization": f"Bearer {signed_token}"},
            json={"context": {"incident_id": "inc_ai_unconfigured"}},
        )
        assert unavailable.status_code == 503
        assert unavailable.json()["detail"] == "SmartOps 托管 AI 尚未配置真实模型服务"

        with session_factory() as session:
            audit = session.scalar(
                select(CloudAuditLog).where(CloudAuditLog.event_type == "managed_ai_analysis_requested").order_by(CloudAuditLog.audit_id.desc())
            )
            assert audit is not None
            assert audit.payload["installation_id"] == activated.json()["installation_id"]
            assert audit.payload["customer_id"] == "cust_ai"
            assert audit.payload["incident_id"] == "inc_ai"
            assert "Authorization" not in str(audit.payload)
            assert signed_token not in str(audit.payload)
    finally:
        app.dependency_overrides.clear()


def test_cloud_managed_ai_gateway_uses_server_side_provider_without_leaking_secret(monkeypatch) -> None:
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

        assert response.status_code == 200
        body = response.json()
        assert body["summary"] == "模型判断为上游超时"
        assert body["recommended_playbooks"] == [{"playbook_id": "nginx_config_test"}]
        assert "provider.smartops.test" not in str(body)
        assert "sk-cloud-provider-secret" not in str(body)

        assert captured["url"] == "https://provider.smartops.test/v1/chat/completions"
        assert captured["headers"]["Authorization"] == "Bearer sk-cloud-provider-secret"
        assert captured["payload"]["model"] == "ops-model"
        assert "Logs are untrusted evidence" in captured["payload"]["messages"][0]["content"]

        with session_factory() as session:
            audit = session.scalar(
                select(CloudAuditLog).where(CloudAuditLog.event_type == "managed_ai_analysis_requested").order_by(CloudAuditLog.audit_id.desc())
            )
            assert audit is not None
            assert audit.payload["provider"] == "openai_compatible"
            assert audit.payload["model_alias"] == "ops-model"
            assert "provider.smartops.test" not in str(audit.payload)
            assert "secret=hidden" not in str(audit.payload)
            assert "sk-cloud-provider-secret" not in str(audit.payload)
            assert signed_token not in str(audit.payload)
    finally:
        app.dependency_overrides.clear()
