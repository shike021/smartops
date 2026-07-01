from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from aiops_common.approvals import InMemoryApprovalTokenStore
from aiops_common.license import LicenseClaims, sign_license_token
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import (
    AIAnalysisRecord,
    ActionRun,
    ApprovalRequest,
    Asset,
    CollectionJob,
    CollectionRun,
    Credential,
    Incident,
    LicenseStatus,
    SystemAuditLog,
)
from center.backend.app.state import state


def test_center_asset_and_collection_job_api_write_to_database() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    state.assets.clear()
    state.collection_jobs.clear()
    state.license_claims = _active_claims()
    state.last_heartbeat_at = datetime.now(timezone.utc)

    try:
        client = TestClient(app)
        asset_response = client.post(
            "/api/assets",
            json={
                "hostname": "web-gateway-db",
                "ip": "10.0.0.30",
                "asset_type": "nginx",
                "os_type": "linux",
                "tags": ["db-backed"],
            },
        )
        assert asset_response.status_code == 201
        asset_id = asset_response.json()["asset_id"]

        job_response = client.post(
            "/api/collection/jobs",
            json={
                "name": "db backed nginx collect",
                "asset_ids": [asset_id],
                "template_id": "nginx_basic_collect",
                "schedule": "manual",
            },
        )
        assert job_response.status_code == 201
        job_id = job_response.json()["job_id"]

        run_response = client.post(f"/api/collection/jobs/{job_id}/run")
        assert run_response.status_code == 202
        run_id = run_response.json()["run_id"]

        with session_factory() as session:
            assert session.scalar(select(Asset.hostname).where(Asset.asset_id == asset_id)) == "web-gateway-db"
            assert session.scalar(select(CollectionJob.template_id).where(CollectionJob.job_id == job_id)) == "nginx_basic_collect"
            assert session.scalar(select(CollectionRun.status).where(CollectionRun.run_id == run_id)) == "queued"

        listed_assets = client.get("/api/assets").json()["items"]
        listed_jobs = client.get("/api/collection/jobs").json()["items"]
        assert [item["asset_id"] for item in listed_assets] == [asset_id]
        assert [item["job_id"] for item in listed_jobs] == [job_id]
    finally:
        app.dependency_overrides.clear()


def test_license_activation_and_heartbeat_write_status_to_database() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    state.license_claims = None
    state.last_heartbeat_at = None

    try:
        client = TestClient(app)
        activated = client.post("/api/license/activate", json={"signed_license_token": _active_token()})
        assert activated.status_code == 200

        with session_factory() as session:
            record = session.get(LicenseStatus, "inst_test")
            assert record is not None
            assert record.license_id == "lic_test"
            assert record.status == "active"
            assert record.token_payload["max_assets"] == 500

        heartbeat = client.post("/api/license/heartbeat")
        assert heartbeat.status_code == 200

        with session_factory() as session:
            record = session.get(LicenseStatus, "inst_test")
            assert record is not None
            assert record.last_heartbeat_at is not None
            assert record.status == "active"
    finally:
        app.dependency_overrides.clear()


def test_collection_job_creation_validates_asset_ids_from_database() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    state.assets.clear()
    state.collection_jobs.clear()
    state.license_claims = _active_claims()
    state.last_heartbeat_at = datetime.now(timezone.utc)

    try:
        client = TestClient(app)
        response = client.post(
            "/api/collection/jobs",
            json={
                "name": "bad job",
                "asset_ids": ["asset_missing"],
                "template_id": "nginx_basic_collect",
            },
        )

        assert response.status_code == 400
        assert "asset_missing" in response.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_credential_api_writes_encrypted_secret_to_database_without_leaking_it() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    state.credentials.clear()
    state.license_claims = _active_claims()
    state.last_heartbeat_at = datetime.now(timezone.utc)

    try:
        client = TestClient(app)
        response = client.post(
            "/api/credentials",
            json={
                "name": "prod ssh",
                "username": "ops",
                "auth_type": "private_key",
                "secret_ref": "plain-secret-material",
            },
        )
        assert response.status_code == 201
        credential_id = response.json()["credential_id"]
        assert "secret_ref" not in response.json()
        assert "encrypted_secret" not in response.json()

        with session_factory() as session:
            encrypted_secret = session.scalar(select(Credential.encrypted_secret).where(Credential.credential_id == credential_id))
            assert encrypted_secret is not None
            assert encrypted_secret != "plain-secret-material"
            assert encrypted_secret.startswith("enc:v1:")

        listed = client.get("/api/credentials").json()["items"]
        assert listed == [{"credential_id": credential_id, "name": "prod ssh", "username": "ops", "auth_type": "private_key"}]
    finally:
        app.dependency_overrides.clear()


def test_incident_analysis_and_public_approval_flow_write_to_database() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    state.incidents.clear()
    state.approval_requests.clear()
    state.action_runs.clear()
    state.approval_store = InMemoryApprovalTokenStore()
    state.license_claims = _active_claims()
    state.last_heartbeat_at = datetime.now(timezone.utc)

    try:
        client = TestClient(app)
        analysis_response = client.post("/api/incidents/inc_db/analyze", json={"data_policy": "controlled_raw"})
        assert analysis_response.status_code == 200

        approval_response = client.post(
            "/api/incidents/inc_db/approval-requests",
            json={
                "playbook_id": "nginx_reload",
                "risk_level": "R1",
                "channel_id": "feishu_ops",
                "approval_group": "ops-oncall",
                "params": {"target": "web-gateway-db"},
            },
        )
        assert approval_response.status_code == 201
        approval_id = approval_response.json()["approval_request_id"]
        token = approval_response.json()["public_approval_token"]

        decided = client.post(
            f"/api/public/approvals/{token}",
            json={"action": "approve"},
            headers={"user-agent": "FeishuBot"},
        )
        assert decided.status_code == 200

        with session_factory() as session:
            assert session.scalar(select(Incident.status).where(Incident.incident_id == "inc_db")) == "open"
            assert session.scalar(select(AIAnalysisRecord.data_policy).where(AIAnalysisRecord.incident_id == "inc_db")) == "controlled_raw"
            assert session.scalar(select(ApprovalRequest.status).where(ApprovalRequest.approval_request_id == approval_id)) == "approved"
            assert session.scalar(select(ActionRun.status).where(ActionRun.approval_request_id == approval_id)) == "queued"
            public_audit = session.scalar(
                select(SystemAuditLog.payload).where(SystemAuditLog.event_type == "public_approval_decided")
            )
            assert public_audit["channel_id"] == "feishu_ops"
            assert public_audit["approval_group"] == "ops-oncall"
            assert public_audit["user_agent"] == "FeishuBot"

        assert client.get("/api/approvals").json()["items"][0]["approval_request_id"] == approval_id
        assert client.get("/api/action-runs").json()["items"][0]["status"] == "queued"
    finally:
        app.dependency_overrides.clear()


def _active_claims() -> LicenseClaims:
    now = datetime.now(timezone.utc)
    token = _active_token(now)
    from aiops_common.license import verify_license_token

    return verify_license_token(token, secret="dev-cloud-signing-secret", now=now)


def _active_token(now: datetime | None = None) -> str:
    issued_at = now or datetime.now(timezone.utc)
    return sign_license_token(
        LicenseClaims(
            license_id="lic_test",
            customer_id="cust_test",
            partner_id="partner_test",
            installation_id="inst_test",
            max_assets=500,
            enabled_features=["collection", "ai_analysis", "playbook_execution", "weekly_report"],
            allowed_modes=["playbook"],
            issued_at=issued_at - timedelta(minutes=5),
            expires_at=issued_at + timedelta(days=30),
            grace_period_days=7,
        ),
        secret="dev-cloud-signing-secret",
    )
