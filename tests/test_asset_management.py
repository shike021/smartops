from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims
from center.backend.app import main as center_main
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import ApprovalRequest, Asset, AssetCredentialBinding, CollectionJob, Credential, Incident, SystemAuditLog
from center.backend.app.state import state


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def asset_client() -> Iterator[tuple[TestClient, object]]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    previous_claims, previous_heartbeat = state.license_claims, state.last_heartbeat_at
    now = datetime.now(timezone.utc)
    state.license_claims = LicenseClaims(
        license_id="lic_assets",
        customer_id="cust_assets",
        partner_id="partner_assets",
        installation_id="inst_assets",
        max_assets=500,
        enabled_features=["collection"],
        allowed_modes=["playbook"],
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=1),
        grace_period_days=7,
    )
    state.last_heartbeat_at = now
    try:
        yield TestClient(app), session_factory
    finally:
        app.dependency_overrides.clear()
        state.license_claims, state.last_heartbeat_at = previous_claims, previous_heartbeat


def test_platforms_seed_builtin_capabilities_and_reject_custom_execution(asset_client) -> None:
    client, session_factory = asset_client

    platforms = client.get("/api/asset-platforms")
    assert platforms.status_code == 200
    linux = next(item for item in platforms.json()["items"] if item["platform_id"] == "host_linux")
    assert linux["name"] == "Linux 主机"
    assert linux["category"] == "host"
    assert linux["protocols"] == ["SSH"]
    assert linux["default_port"] == 22
    assert linux["capability_level"] == "execution"
    assert linux["builtin"] is True

    rejected = client.post(
        "/api/asset-platforms",
        json={"platform_id": "custom_router", "name": "自定义路由", "category": "network", "capability_level": "execution"},
    )
    assert rejected.status_code == 422

    created = client.post(
        "/api/asset-platforms",
        json={"platform_id": "custom_router", "name": "自定义路由", "category": "network"},
    )
    assert created.status_code == 201
    assert created.json()["capability_level"] == "inventory"
    assert created.json()["builtin"] is False
    assert client.patch("/api/asset-platforms/custom_router", json={"capability_level": "inspection"}).status_code == 422
    assert client.delete("/api/asset-platforms/nginx").status_code == 409

    with session_factory() as session:
        events = list(session.scalars(select(SystemAuditLog.event_type)))
    assert "asset_platform_created" in events
    assert "asset_platform_create_rejected" in events


def test_custom_platform_can_create_an_asset_using_its_platform_id(asset_client) -> None:
    client, _ = asset_client

    platform = client.post(
        "/api/asset-platforms",
        json={
            "platform_id": "custom_router",
            "name": "自定义路由",
            "category": "network",
            "protocols": ["snmp"],
            "field_schema": {},
            "capability_level": "inventory",
        },
    )
    assert platform.status_code == 201
    assert platform.json()["capability_level"] == "inventory"

    asset = client.post(
        "/api/assets",
        json={"hostname": "router-1", "ip": "192.0.2.10", "platform_id": "custom_router"},
    )

    assert asset.status_code == 201
    assert asset.json()["platform_id"] == "custom_router"
    assert asset.json()["asset_type"] == "custom_router"


def test_asset_delete_rejects_bound_credentials_without_mutating_asset_or_binding(asset_client) -> None:
    client, session_factory = asset_client

    credential = client.post(
        "/api/credentials",
        json={"name": "legacy ssh", "username": "ops", "auth_type": "password", "secret_ref": "legacy-password"},
    )
    assert credential.status_code == 201
    credential_id = credential.json()["credential_id"]
    asset = client.post(
        "/api/assets",
        json={"hostname": "legacy-credential", "ip": "192.0.2.11", "platform_id": "host_linux", "credential_id": credential_id},
    )
    assert asset.status_code == 201

    deleted = client.delete(f"/api/assets/{asset.json()['asset_id']}")

    assert deleted.status_code == 409
    assert deleted.json()["detail"] == "资产存在关联记录，无法删除"
    with session_factory() as session:
        persisted_asset = session.get(Asset, asset.json()["asset_id"])
        assert persisted_asset is not None
        assert persisted_asset.credential_id == credential_id
        assert session.get(Credential, credential_id) is not None
        binding = session.scalar(select(AssetCredentialBinding).where(AssetCredentialBinding.asset_id == asset.json()["asset_id"]))
        assert binding is not None
        assert binding.credential_id == credential_id
        event_types = list(session.scalars(select(SystemAuditLog.event_type)))
        assert "asset_delete_rejected" in event_types
        assert "asset_credential_bindings_removed_for_asset_deletion" not in event_types


def test_asset_nodes_build_paths_reject_cycles_and_protect_nonempty_nodes(asset_client) -> None:
    client, _ = asset_client

    root = client.get("/api/asset-nodes").json()["items"]
    assert root == [{"node_id": "node_default", "name": "默认组织", "parent_id": None, "path": "默认组织", "asset_count": 0}]

    region = client.post("/api/asset-nodes", json={"node_id": "node_east", "name": "华东", "parent_id": "node_default"})
    assert region.status_code == 201
    assert region.json()["path"] == "默认组织/华东"
    site = client.post("/api/asset-nodes", json={"node_id": "node_shanghai", "name": "上海", "parent_id": "node_east"})
    assert site.status_code == 201
    assert site.json()["path"] == "默认组织/华东/上海"
    assert client.patch("/api/asset-nodes/node_east", json={"parent_id": "node_shanghai"}).status_code == 422
    assert client.delete("/api/asset-nodes/node_east").status_code == 409

    asset = client.post(
        "/api/assets",
        json={"hostname": "node-bound", "ip": "192.0.2.20", "asset_type": "nginx", "node_id": "node_shanghai"},
    )
    assert asset.status_code == 201
    assert client.delete("/api/asset-nodes/node_shanghai").status_code == 409


def test_assets_preserve_legacy_post_and_validate_updates_and_references(asset_client) -> None:
    client, session_factory = asset_client

    created = client.post(
        "/api/assets",
        json={"hostname": "legacy-nginx", "ip": "192.0.2.30", "asset_type": "nginx", "tags": ["legacy"]},
    )
    assert created.status_code == 201
    asset = created.json()
    assert asset["asset_type"] == "nginx"
    assert asset["platform_id"] == "nginx"
    assert asset["platform_name"] == "Nginx"
    assert asset["node_id"] == "node_default"
    assert asset["node_path"] == "默认组织"

    mismatch = client.post(
        "/api/assets",
        json={"hostname": "bad-platform", "ip": "192.0.2.31", "asset_type": "nginx", "platform_id": "caddy"},
    )
    assert mismatch.status_code == 422
    with session_factory() as session:
        assert "asset_create_rejected" in list(session.scalars(select(SystemAuditLog.event_type)))

    patched = client.patch(f"/api/assets/{asset['asset_id']}", json={"tags": ["patched"], "platform_id": "caddy"})
    assert patched.status_code == 200
    assert patched.json()["asset_type"] == "caddy"
    assert patched.json()["tags"] == ["patched"]

    with session_factory() as session:
        session.add(CollectionJob(job_id="job_bound", name="绑定任务", asset_ids=[asset["asset_id"]], template_id="caddy_basic_collect"))
        session.commit()
    assert client.delete(f"/api/assets/{asset['asset_id']}").status_code == 409

    with session_factory() as session:
        session.get(CollectionJob, "job_bound")
        session.delete(session.get(CollectionJob, "job_bound"))
        session.add(Incident(incident_id="inc_bound", title="关联事件", severity="high", status="open", asset_ids=[asset["asset_id"]]))
        session.commit()
    assert client.delete(f"/api/assets/{asset['asset_id']}").status_code == 409

    with session_factory() as session:
        session.delete(session.get(Incident, "inc_bound"))
        session.add(
            ApprovalRequest(
                approval_request_id="apr_bound",
                incident_id="inc_other",
                playbook_id="nginx_reload",
                risk_level="R1",
                status="pending",
                channel_id="channel",
                approval_group="ops",
                params={"asset_id": asset["asset_id"]},
            )
        )
        session.commit()
    assert client.delete(f"/api/assets/{asset['asset_id']}").status_code == 409

    with session_factory() as session:
        session.delete(session.get(ApprovalRequest, "apr_bound"))
        session.commit()
    deleted = client.delete(f"/api/assets/{asset['asset_id']}")
    assert deleted.status_code == 204
    with session_factory() as session:
        assert session.get(Asset, asset["asset_id"]) is None
        assert "asset_deleted" in list(session.scalars(select(SystemAuditLog.event_type)))


def test_asset_platform_migration_seeds_and_backfills_known_and_unknown_asset_types(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'asset-platform-backfill.db'}"
    config = Config(str(ROOT / "center/backend/alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "center/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "54e9a15b0d3a")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO assets (asset_id, hostname, ip, ssh_port, asset_type, os_type, tags, health_status, created_at) "
                "VALUES ('asset_known', 'known', '192.0.2.40', 22, 'caddy', 'linux', '[]', 'unknown', CURRENT_TIMESTAMP), "
                "('asset_unknown', 'unknown', '192.0.2.41', 22, 'legacy-proxy', 'linux', '[]', 'unknown', CURRENT_TIMESTAMP)"
            )
        )

    import_module("scripts.migrate_database").upgrade_database("center", database_url)

    with engine.connect() as connection:
        assert connection.scalar(text("SELECT name FROM asset_nodes WHERE node_id = 'node_default'")) == "默认组织"
        assert connection.scalar(text("SELECT platform_id FROM assets WHERE asset_id = 'asset_known'")) == "caddy"
        unknown_platform = connection.scalar(text("SELECT platform_id FROM assets WHERE asset_id = 'asset_unknown'"))
        assert unknown_platform.startswith("legacy_")
        assert connection.scalar(text("SELECT asset_type FROM assets WHERE asset_id = 'asset_unknown'")) == "legacy-proxy"
        assert connection.scalar(
            text("SELECT capability_level FROM asset_platforms WHERE platform_id = :platform_id"),
            {"platform_id": unknown_platform},
        ) == "inventory"
