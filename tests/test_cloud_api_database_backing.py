from __future__ import annotations

from collections.abc import Iterator

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from cloud.backend.app.main import app
from cloud.backend.app.models import Installation, InstallationHeartbeat, License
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

        heartbeat = client.post(
            f"/api/cloud/installations/{installation_id}/heartbeat",
            json={"asset_count": 13, "center_version": "0.1.1", "enabled_features": ["collection"]},
        )
        assert heartbeat.status_code == 200

        with session_factory() as session:
            assert session.scalar(select(License.max_assets).where(License.license_id == license_id)) == 500
            assert session.scalar(select(Installation.asset_count).where(Installation.installation_id == installation_id)) == 13
            assert session.scalar(select(InstallationHeartbeat.asset_count).where(InstallationHeartbeat.installation_id == installation_id)) == 13
    finally:
        app.dependency_overrides.clear()

