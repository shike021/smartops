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
from center.backend.app.main import app, get_asset_discovery_enqueuer
from center.backend.app.models import (
    Asset,
    AssetCredentialBinding,
    AssetDiscoveryJob,
    AssetEndpoint,
    Credential,
    SystemAuditLog,
)
from center.backend.app.scheduler.asset_discovery import dispatch_asset_discovery_jobs
from center.backend.app.services.asset_discovery import ProbeResult, run_asset_discovery_job
from center.backend.app.services.credentials import open_credential_secret
from center.backend.app.state import state


@pytest.fixture
def batch_client() -> Iterator[tuple[TestClient, object, list[str]]]:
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
    published: list[str] = []
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_asset_discovery_enqueuer] = lambda: published.append
    try:
        yield TestClient(app), session_factory, published
    finally:
        app.dependency_overrides.clear()
        state.license_claims, state.last_heartbeat_at = previous_claims, previous_heartbeat


def _items() -> list[dict[str, object]]:
    return [
        {"hostname": "应用服务器一", "ip": "192.0.2.11", "login_port": 2222, "username": "ops", "password": "batch-password-one"},
        {"hostname": "应用服务器二", "ip": "192.0.2.12", "login_port": 22, "username": "root", "password": "batch-password-two"},
    ]


def test_batch_entry_atomically_creates_assets_encrypted_credentials_and_discovery_jobs(batch_client) -> None:
    client, session_factory, published = batch_client

    response = client.post("/api/assets/batch", json={"items": _items()})

    assert response.status_code == 201, response.text
    assert response.json()["created"] == 2
    assert len(response.json()["asset_ids"]) == 2
    assert len(response.json()["discovery_job_ids"]) == 2
    assert response.json()["batch_id"].startswith("batch_")
    assert sorted(published) == sorted(response.json()["discovery_job_ids"])
    assert "password" not in response.text.lower()
    assert "batch-password" not in response.text
    with session_factory() as session:
        assets = list(session.scalars(select(Asset).order_by(Asset.hostname)))
        credentials = list(session.scalars(select(Credential).order_by(Credential.username)))
        bindings = list(session.scalars(select(AssetCredentialBinding).order_by(AssetCredentialBinding.asset_id)))
        jobs = list(session.scalars(select(AssetDiscoveryJob).order_by(AssetDiscoveryJob.asset_id)))
        assert [(item.hostname, item.ip, item.asset_type, item.ssh_port) for item in assets] == [
            ("应用服务器一", "192.0.2.11", "unknown", 2222),
            ("应用服务器二", "192.0.2.12", "unknown", 22),
        ]
        assert [(item.username, item.auth_type) for item in credentials] == [("ops", "password"), ("root", "password")]
        assert all(binding.protocol == "discovery" and binding.purpose == "discovery" and not binding.is_default for binding in bindings)
        assert all(asset.credential_id is None for asset in assets)
        assert sorted((item.requested_port, item.status, item.attempts) for item in jobs) == [(22, "queued", 0), (2222, "queued", 0)]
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
    client, session_factory, published = batch_client

    response = client.post("/api/assets/batch", json={"items": items})

    assert response.status_code == 422
    assert expected in response.text
    with session_factory() as session:
        assert session.query(Asset).count() == 0
        assert session.query(Credential).count() == 0
        assert session.query(AssetCredentialBinding).count() == 0
        assert session.query(AssetDiscoveryJob).count() == 0
    assert published == []


def test_batch_entry_rejects_database_duplicates_and_license_overflow_atomically(batch_client) -> None:
    client, session_factory, _ = batch_client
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
    client, _, _ = batch_client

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
    assert "login_port" in str(schema["components"]["schemas"]["AssetBatchItem"])


def test_batch_entry_rejects_invalid_login_port_atomically(batch_client) -> None:
    client, session_factory, published = batch_client
    items = _items()
    items[0]["login_port"] = 70000

    response = client.post("/api/assets/batch", json={"items": items})

    assert response.status_code == 422
    with session_factory() as session:
        assert session.query(Asset).count() == 0
        assert session.query(Credential).count() == 0
        assert session.query(AssetDiscoveryJob).count() == 0
    assert published == []


def test_single_asset_entry_reuses_existing_password_credential_and_preserves_selected_catalog(batch_client) -> None:
    client, session_factory, published = batch_client
    node = client.post(
        "/api/asset-nodes",
        json={"node_id": "node_shanghai", "name": "上海", "parent_id": "node_default"},
    )
    assert node.status_code == 201
    credential = client.post(
        "/api/credentials",
        json={
            "name": "共享运维账号",
            "username": "ops",
            "auth_type": "password",
            "secret": {"password": "existing-secret"},
        },
    )
    assert credential.status_code == 201

    response = client.post(
        "/api/assets/batch",
        json={
            "items": [
                {
                    "hostname": "路由器一",
                    "ip": "192.0.2.80",
                    "login_port": 2222,
                    "credential_id": credential.json()["credential_id"],
                    "platform_id": "routeros",
                    "node_id": "node_shanghai",
                    "tags": ["边缘", "生产"],
                }
            ]
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["created"] == 1
    assert published == response.json()["discovery_job_ids"]
    assert "existing-secret" not in response.text
    with session_factory() as session:
        assert session.query(Credential).count() == 1
        asset = session.get(Asset, response.json()["asset_ids"][0])
        job = session.get(AssetDiscoveryJob, response.json()["discovery_job_ids"][0])
        binding = session.get(AssetCredentialBinding, job.binding_id)
        assert asset is not None
        assert (asset.platform_id, asset.asset_type, asset.node_id, asset.os_type, asset.tags) == (
            "routeros",
            "routeros",
            "node_shanghai",
            "unknown",
            ["边缘", "生产"],
        )
        assert asset.credential_id is None
        assert job.credential_id == credential.json()["credential_id"]
        assert binding.credential_id == credential.json()["credential_id"]
        assert (binding.protocol, binding.purpose, binding.is_default) == ("discovery", "discovery", False)


def test_batch_entry_requires_exactly_one_manual_or_saved_credential_source(batch_client) -> None:
    client, session_factory, published = batch_client
    credential = client.post(
        "/api/credentials",
        json={
            "name": "共享运维账号",
            "username": "ops",
            "auth_type": "password",
            "secret": {"password": "existing-secret"},
        },
    ).json()

    missing = client.post(
        "/api/assets/batch",
        json={"items": [{"hostname": "缺少凭据", "ip": "192.0.2.81"}]},
    )
    conflicting = client.post(
        "/api/assets/batch",
        json={
            "items": [
                {
                    "hostname": "重复凭据来源",
                    "ip": "192.0.2.82",
                    "credential_id": credential["credential_id"],
                    "username": "root",
                    "password": "manual-secret",
                }
            ]
        },
    )

    assert missing.status_code == 422
    assert conflicting.status_code == 422
    with session_factory() as session:
        assert session.query(Asset).count() == 0
        assert session.query(AssetDiscoveryJob).count() == 0
    assert published == []


class _ProbeAdapter:
    def __init__(self, protocol: str, port: int, result: ProbeResult) -> None:
        self.protocol = protocol
        self.port = port
        self.result = result
        self.calls: list[tuple[str, int, str]] = []

    def probe(self, context):
        self.calls.append((context.host, context.port, context.username))
        return self.result


def _create_one(batch_client) -> tuple[object, str, str, str]:
    client, session_factory, _ = batch_client
    response = client.post("/api/assets/batch", json={"items": [_items()[0]]})
    assert response.status_code == 201, response.text
    body = response.json()
    return session_factory, body["asset_ids"][0], body["discovery_job_ids"][0], "batch-password-one"


def test_discovery_uses_ssh_first_and_promotes_valid_binding_without_persisting_secret(batch_client) -> None:
    session_factory, asset_id, job_id, password = _create_one(batch_client)
    ssh = _ProbeAdapter(
        "ssh",
        0,
        ProbeResult.authenticated("ssh", 2222, os_family="linux", os_name="ubuntu", os_version="24.04"),
    )
    fallback = _ProbeAdapter("routeros_api_tls", 8729, ProbeResult.failed("routeros_api_tls", 8729, "not_reached"))

    with session_factory() as session:
        result = run_asset_discovery_job(session, job_id, adapters=[ssh, fallback])

        assert result["status"] == "succeeded"
        asset = session.get(Asset, asset_id)
        job = session.get(AssetDiscoveryJob, job_id)
        binding = session.get(AssetCredentialBinding, job.binding_id)
        endpoint = session.scalar(select(AssetEndpoint).where(AssetEndpoint.asset_id == asset_id))
        assert (asset.asset_type, asset.platform_id, asset.os_type, asset.ssh_port, asset.health_status) == (
            "host_linux", "host_linux", "ubuntu", 2222, "healthy"
        )
        assert asset.credential_id == job.credential_id
        assert (binding.protocol, binding.purpose, binding.is_default) == ("ssh", "default", True)
        assert (endpoint.protocol, endpoint.port, endpoint.tls, endpoint.status) == ("ssh", 2222, False, "verified")
        assert fallback.calls == []
        serialized = str({"job": job.attempt_summary, "result": result})
        assert password not in serialized
        assert "password" not in serialized.lower()


def test_discovery_falls_back_to_registered_encrypted_protocol_and_detects_routeros(batch_client) -> None:
    session_factory, asset_id, job_id, _ = _create_one(batch_client)
    ssh = _ProbeAdapter("ssh", 0, ProbeResult.failed("ssh", 2222, "connection_refused"))
    routeros = _ProbeAdapter(
        "routeros_api_tls",
        8729,
        ProbeResult.authenticated("routeros_api_tls", 8729, os_family="routeros", os_name="routeros", os_version="7.16", tls=True),
    )

    with session_factory() as session:
        result = run_asset_discovery_job(session, job_id, adapters=[ssh, routeros])

        job = session.get(AssetDiscoveryJob, job_id)
        asset = session.get(Asset, asset_id)
        binding = session.get(AssetCredentialBinding, job.binding_id)
        assert result["status"] == "succeeded"
        assert (asset.asset_type, asset.platform_id, asset.os_type) == ("routeros", "routeros", "routeros")
        assert (binding.protocol, binding.is_default) == ("routeros_api_tls", True)
        assert ssh.calls == [("192.0.2.11", 2222, "ops")]
        assert routeros.calls == [("192.0.2.11", 8729, "ops")]


def test_discovery_marks_partial_when_login_succeeds_but_system_fingerprint_fails(batch_client) -> None:
    session_factory, asset_id, job_id, _ = _create_one(batch_client)
    ssh = _ProbeAdapter("ssh", 0, ProbeResult.authenticated("ssh", 2222, failure_category="fingerprint_failed"))

    with session_factory() as session:
        result = run_asset_discovery_job(session, job_id, adapters=[ssh])

        job = session.get(AssetDiscoveryJob, job_id)
        asset = session.get(Asset, asset_id)
        binding = session.get(AssetCredentialBinding, job.binding_id)
        assert result["status"] == "partial"
        assert job.status == "partial"
        assert asset.health_status == "warning"
        assert (binding.protocol, binding.is_default) == ("ssh", True)


def test_discovery_marks_failed_after_all_registered_methods_fail(batch_client) -> None:
    session_factory, asset_id, job_id, _ = _create_one(batch_client)
    adapters = [
        _ProbeAdapter("ssh", 0, ProbeResult.failed("ssh", 2222, "auth_failed")),
        _ProbeAdapter("routeros_api_tls", 8729, ProbeResult.failed("routeros_api_tls", 8729, "auth_failed")),
        _ProbeAdapter("winrm_https", 5986, ProbeResult.failed("winrm_https", 5986, "connection_refused", tls=True)),
    ]

    with session_factory() as session:
        result = run_asset_discovery_job(session, job_id, adapters=adapters)

        job = session.get(AssetDiscoveryJob, job_id)
        asset = session.get(Asset, asset_id)
        binding = session.get(AssetCredentialBinding, job.binding_id)
        assert result["status"] == "failed"
        assert job.status == "failed"
        assert asset.health_status == "unreachable"
        assert (binding.protocol, binding.purpose, binding.is_default) == ("discovery", "discovery", False)
        assert session.query(AssetEndpoint).count() == 0


def test_discovery_publication_failure_remains_recoverable(batch_client) -> None:
    client, session_factory, published = batch_client
    def fail_enqueue(_: str) -> None:
        raise RuntimeError("broker unavailable")

    app.dependency_overrides[get_asset_discovery_enqueuer] = lambda: fail_enqueue
    response = client.post("/api/assets/batch", json={"items": [_items()[0]]})
    assert response.status_code == 201, response.text
    job_id = response.json()["discovery_job_ids"][0]

    recovered: list[str] = []
    with session_factory() as session:
        job = session.get(AssetDiscoveryJob, job_id)
        assert (job.status, job.last_enqueued_at) == ("queued", None)
        assert dispatch_asset_discovery_jobs(session, datetime.now(timezone.utc), recovered.append) == [job_id]
        assert recovered == [job_id]
        assert session.get(AssetDiscoveryJob, job_id).last_enqueued_at is not None
    assert published == []
