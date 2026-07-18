from __future__ import annotations

from datetime import datetime, timedelta, timezone
from collections.abc import Iterator

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims, sign_license_token
from center.backend.app.main import app as center_app
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.models import AIAnalysisRecord, Incident
from center.backend.app.state import state as center_state
from cloud.backend.app.main import app as cloud_app


def test_cloud_license_activation_and_heartbeat_contract() -> None:
    client = TestClient(cloud_app)

    created = client.post(
        "/api/cloud/licenses",
        json={
            "customer_id": "cust_001",
            "partner_id": "partner_001",
            "max_assets": 500,
            "enabled_features": ["collection", "ai_analysis", "playbook_execution", "weekly_report"],
            "allowed_modes": ["playbook"],
            "expires_in_days": 30,
        },
    )
    assert created.status_code == 201
    license_key = created.json()["license_key"]

    activated = client.post(
        "/api/cloud/installations/activate",
        json={
            "license_key": license_key,
            "machine_fingerprint_hash": "fp_hash",
            "center_version": "0.1.0",
            "asset_count": 0,
        },
    )
    assert activated.status_code == 200
    body = activated.json()
    assert body["installation_id"].startswith("inst_")
    assert body["signed_license_token"].count(".") == 2
    assert body["max_assets"] == 500

    heartbeat = client.post(
        f"/api/cloud/installations/{body['installation_id']}/heartbeat",
        json={"asset_count": 12, "center_version": "0.1.0", "enabled_features": ["collection"]},
        headers={"Authorization": f"Bearer {body['signed_license_token']}"},
    )
    assert heartbeat.status_code == 200
    assert heartbeat.json()["heartbeat_status"] == "active"


def test_center_activation_assets_and_public_approval_contract() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    previous_claims, previous_heartbeat = center_state.license_claims, center_state.last_heartbeat_at
    center_app.dependency_overrides[get_session] = override_session
    client = TestClient(center_app)
    now = datetime(2026, 7, 2, tzinfo=timezone.utc)
    token = sign_license_token(
        LicenseClaims(
            license_id="lic_001",
            customer_id="cust_001",
            partner_id="partner_001",
            installation_id="inst_001",
            max_assets=500,
            enabled_features=["collection", "ai_analysis", "playbook_execution", "weekly_report"],
            allowed_modes=["playbook"],
            issued_at=now - timedelta(minutes=5),
            expires_at=now + timedelta(days=30),
            grace_period_days=7,
        ),
        secret="dev-cloud-signing-secret",
    )

    try:
        activated = client.post("/api/license/activate", json={"signed_license_token": token})
        assert activated.status_code == 200
        assert activated.json()["status"] == "active"

        asset = client.post(
            "/api/assets",
            json={
                "hostname": "web-gateway-01",
                "ip": "10.0.0.10",
                "asset_type": "nginx",
                "os_type": "linux",
                "tags": ["prod", "gateway"],
            },
        )
        assert asset.status_code == 201
        assert asset.json()["asset_id"].startswith("asset_")
        assert client.get("/api/assets").json()["items"][0]["hostname"] == "web-gateway-01"

        caddy_asset = client.post(
            "/api/assets",
            json={
                "hostname": "caddy-edge-01",
                "ip": "10.0.0.11",
                "asset_type": "caddy",
                "os_type": "linux",
                "tags": ["prod", "edge"],
            },
        )
        assert caddy_asset.status_code == 201
        assert caddy_asset.json()["asset_type"] == "caddy"

        with session_factory() as session:
            session.add(
                Incident(
                    incident_id="inc_001",
                    title="需要处理的测试事件",
                    severity="high",
                    status="open",
                    asset_ids=[],
                    evidence={"items": []},
                )
            )
            session.add(
                AIAnalysisRecord(
                    analysis_id="analysis_contract_001",
                    incident_id="inc_001",
                    data_policy="controlled_raw",
                    request_audit={"provider": "fixture"},
                    response_payload={
                        "summary": "发现需要处理的异常。",
                        "severity": "high",
                        "confidence": 0.9,
                        "possible_causes": ["测试异常"],
                        "evidence": [{"message": "测试证据"}],
                        "suggested_actions": ["执行推荐的处理动作。"],
                        "recommended_playbooks": [{"playbook_id": "nginx_reload", "risk_level": "R1"}],
                        "need_human_approval": True,
                    },
                )
            )
            session.commit()

        approval = client.post(
            "/api/incidents/inc_001/approval-requests",
            json={
                "playbook_id": "nginx_reload",
                "risk_level": "R1",
                "channel_id": "feishu_ops",
                "approval_group": "ops-oncall",
            },
        )
        assert approval.status_code == 201
        approval_token = approval.json()["public_approval_token"]

        approved = client.post(
            f"/api/public/approvals/{approval_token}",
            json={"action": "approve"},
            headers={"user-agent": "FeishuBot"},
        )
        assert approved.status_code == 200
        assert approved.json()["status"] == "approved"

        reused = client.post(f"/api/public/approvals/{approval_token}", json={"action": "approve"})
        assert reused.status_code == 400
        assert "used" in reused.json()["detail"]
    finally:
        center_app.dependency_overrides.pop(get_session, None)
        center_state.license_claims, center_state.last_heartbeat_at = previous_claims, previous_heartbeat


def test_center_collection_templates_endpoint_exposes_linux_nginx_and_caddy_defaults() -> None:
    client = TestClient(center_app)

    response = client.get("/api/collection/templates")

    assert response.status_code == 200
    template_ids = {item["id"] for item in response.json()["items"]}
    assert template_ids == {"linux_basic_collect", "nginx_basic_collect", "caddy_basic_collect"}
