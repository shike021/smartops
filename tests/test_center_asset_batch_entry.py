from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import Asset, AssetCredentialBinding, Credential, SystemAuditLog
from center.backend.app.services.credentials import open_credential_secret
from center.backend.app.state import state


@pytest.fixture
def batch_client() -> Iterator[tuple[TestClient, object]]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    previous_claims, previous_heartbeat = state.license_claims, state.last_heartbeat_at
    now = datetime.now(timezone.utc)
    state.license_claims = LicenseClaims(
        license_id="lic_batch",
        customer_id="customer_batch",
        partner_id="partner_batch",
        installation_id="inst_batch",
        max_assets=10,
        enabled_features=["collection"],
        allowed_modes=["playbook"],
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=1),
        grace_period_days=7,
    )
    state.last_heartbeat_at = now
    app.dependency_overrides[get_session] = override_session
    try:
        yield TestClient(app), session_factory
    finally:
        app.dependency_overrides.clear()
        state.license_claims, state.last_heartbeat_at = previous_claims, previous_heartbeat


def _items() -> list[dict[str, str]]:
    return [
        {"hostname": "应用服务器一", "ip": "192.0.2.11", "username": "ops", "password": "batch-password-one"},
        {"hostname": "应用服务器二", "ip": "192.0.2.12", "username": "root", "password": "batch-password-two"},
    ]


def test_batch_entry_atomically_creates_assets_encrypted_credentials_and_default_bindings(batch_client) -> None:
    client, session_factory = batch_client

    response = client.post("/api/assets/batch", json={"items": _items()})

    assert response.status_code == 201, response.text
    assert response.json()["created"] == 2
    assert len(response.json()["asset_ids"]) == 2
    assert "password" not in response.text.lower()
    assert "batch-password" not in response.text
    with session_factory() as session:
        assets = list(session.scalars(select(Asset).order_by(Asset.hostname)))
        credentials = list(session.scalars(select(Credential).order_by(Credential.username)))
        bindings = list(session.scalars(select(AssetCredentialBinding).order_by(AssetCredentialBinding.asset_id)))
        assert [(item.hostname, item.ip, item.asset_type, item.ssh_port) for item in assets] == [
            ("应用服务器一", "192.0.2.11", "host_linux", 22),
            ("应用服务器二", "192.0.2.12", "host_linux", 22),
        ]
        assert [(item.username, item.auth_type) for item in credentials] == [("ops", "password"), ("root", "password")]
        assert all(binding.protocol == "ssh" and binding.is_default for binding in bindings)
        assert all(asset.credential_id for asset in assets)
        plaintexts = [open_credential_secret(item)["secret"]["password"] for item in credentials]
        assert sorted(plaintexts) == ["batch-password-one", "batch-password-two"]
        assert all("batch-password" not in item.encrypted_secret for item in credentials)
        audits = list(session.scalars(select(SystemAuditLog)))
        assert any(item.event_type == "asset_batch_created" for item in audits)
        assert "batch-password" not in str([item.payload for item in audits])


@pytest.mark.parametrize(
    "items, expected",
    [
        ([*_items(), {"hostname": "应用服务器一", "ip": "192.0.2.13", "username": "ops", "password": "secret"}], "资产名称重复"),
        ([*_items(), {"hostname": "应用服务器三", "ip": "192.0.2.12", "username": "ops", "password": "secret"}], "IP 地址重复"),
        ([*_items(), {"hostname": "应用服务器三", "ip": "not-an-ip", "username": "ops", "password": "secret"}], "IP 地址无效"),
    ],
)
def test_batch_entry_rejects_invalid_rows_without_partial_writes(batch_client, items, expected) -> None:
    client, session_factory = batch_client

    response = client.post("/api/assets/batch", json={"items": items})

    assert response.status_code == 422
    assert expected in response.text
    with session_factory() as session:
        assert session.query(Asset).count() == 0
        assert session.query(Credential).count() == 0
        assert session.query(AssetCredentialBinding).count() == 0


def test_batch_entry_rejects_database_duplicates_and_license_overflow_atomically(batch_client) -> None:
    client, session_factory = batch_client
    first = client.post("/api/assets", json={"hostname": "已有资产", "ip": "192.0.2.10", "platform_id": "host_linux"})
    assert first.status_code == 201

    duplicate = client.post("/api/assets/batch", json={"items": [
        {"hostname": "新资产", "ip": "192.0.2.20", "username": "ops", "password": "safe-one"},
        {"hostname": "已有资产", "ip": "192.0.2.21", "username": "ops", "password": "safe-two"},
    ]})
    assert duplicate.status_code == 422
    assert "资产名称已存在" in duplicate.text

    state.license_claims = replace(state.license_claims, max_assets=2)
    overflow = client.post("/api/assets/batch", json={"items": _items()})
    assert overflow.status_code == 403
    assert "资产额度不足" in overflow.text
    with session_factory() as session:
        assert session.query(Asset).count() == 1
        assert session.query(Credential).count() == 0


def test_batch_entry_schema_limits_rows_and_never_echoes_passwords(batch_client) -> None:
    client, _ = batch_client

    empty = client.post("/api/assets/batch", json={"items": []})
    too_many = client.post("/api/assets/batch", json={"items": [
        {"hostname": f"资产-{index}", "ip": f"198.51.{index // 250}.{index % 250 + 1}", "username": "ops", "password": "secret"}
        for index in range(501)
    ]})

    assert empty.status_code == 422
    assert too_many.status_code == 422
    schema = client.get("/openapi.json").json()
    assert "/api/assets/batch" in schema["paths"]
    serialized = str(schema["paths"]["/api/assets/batch"])
    assert "AssetBatchCreate" in serialized
