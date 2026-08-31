from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims
from aiops_common.secret_envelope import open_secret, seal_secret
from center.backend.app import main as center_main
from center.backend.app.collector.runner import CommandOutput
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import Asset, AssetCredentialBinding, Credential, SystemAuditLog
from center.backend.app.services.credentials import encrypt_credential_secret
from center.backend.app.ssh.executor import resolve_ssh_connection_config
from center.backend.app.state import state


@pytest.fixture
def center_client() -> Iterator[tuple[TestClient, Any]]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    state.license_claims = LicenseClaims(
        license_id="lic_credentials",
        customer_id="customer_credentials",
        partner_id="partner_credentials",
        installation_id="inst_credentials",
        max_assets=100,
        enabled_features=["collection", "playbook_execution"],
        allowed_modes=["playbook"],
        issued_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        grace_period_days=7,
    )
    state.last_heartbeat_at = datetime.now(timezone.utc)
    try:
        yield TestClient(app), session_factory
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("auth_type", "secret"),
    [
        ("password", {"password": "password-secret"}),
        ("private_key", {"private_key": "private-key-secret", "passphrase": "private-key-passphrase"}),
        ("token", {"token": "token-secret"}),
        ("api_key", {"api_key": "api-key-secret"}),
        ("database", {"password": "database-secret", "database": "app"}),
        ("cloud_access_key", {"access_key_id": "access-key-id", "secret_access_key": "cloud-secret", "session_token": "session-token"}),
    ],
)
def test_typed_credentials_are_versioned_encrypted_and_only_return_safe_fields(center_client, auth_type: str, secret: dict[str, str]) -> None:
    client, session_factory = center_client

    response = client.post(
        "/api/credentials",
        json={"name": f"{auth_type} credential", "username": "ops" if auth_type in {"password", "private_key", "database"} else "", "auth_type": auth_type, "secret": secret},
    )

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"credential_id", "name", "username", "auth_type", "is_active", "is_configured", "secret_mask", "created_at", "updated_at", "binding_count"}
    assert body["auth_type"] == auth_type
    assert body["is_configured"] is True
    assert body["secret_mask"] == "********"
    assert all(value not in json.dumps(body) for value in secret.values())
    with session_factory() as session:
        encrypted = session.scalar(select(Credential.encrypted_secret).where(Credential.credential_id == body["credential_id"]))
        assert encrypted is not None
        assert all(value not in encrypted for value in secret.values())
        assert json.loads(open_secret(encrypted)) == {"version": 2, "credential_type": auth_type, "secret": secret}
        audit_payloads = [json.dumps(payload) for payload in session.scalars(select(SystemAuditLog.payload))]
        assert all(value not in "\n".join(audit_payloads) for value in secret.values())


def test_legacy_secret_rotation_rewrites_versioned_payload_without_leaking_secret(center_client) -> None:
    client, session_factory = center_client
    created = client.post(
        "/api/credentials",
        json={"name": "legacy", "username": "ops", "auth_type": "password", "secret_ref": "legacy-password"},
    )
    credential_id = created.json()["credential_id"]

    updated = client.patch(f"/api/credentials/{credential_id}", json={"secret": {"password": "rotated-password"}})

    assert updated.status_code == 200
    assert "rotated-password" not in json.dumps(updated.json())
    with session_factory() as session:
        credential = session.get(Credential, credential_id)
        assert credential is not None
        assert json.loads(open_secret(credential.encrypted_secret)) == {
            "version": 2,
            "credential_type": "password",
            "secret": {"password": "rotated-password"},
        }
        audit_payloads = "\n".join(json.dumps(payload) for payload in session.scalars(select(SystemAuditLog.payload)))
        assert "legacy-password" not in audit_payloads
        assert "rotated-password" not in audit_payloads


def test_metadata_update_rewrites_legacy_scalar_secret_as_versioned_payload(center_client) -> None:
    client, session_factory = center_client
    with session_factory() as session:
        session.add(
            Credential(
                credential_id="cred_scalar_legacy",
                name="legacy scalar",
                username="ops",
                auth_type="password",
                encrypted_secret=seal_secret("legacy-scalar-password"),
                is_active=True,
            )
        )
        session.commit()

    updated = client.patch("/api/credentials/cred_scalar_legacy", json={"name": "upgraded scalar"})

    assert updated.status_code == 200
    assert "legacy-scalar-password" not in updated.text
    with session_factory() as session:
        credential = session.get(Credential, "cred_scalar_legacy")
        assert credential is not None
        assert json.loads(open_secret(credential.encrypted_secret)) == {
            "version": 2,
            "credential_type": "password",
            "secret": {"password": "legacy-scalar-password"},
        }


def test_default_ssh_binding_syncs_legacy_credential_and_blocks_credential_delete(center_client) -> None:
    client, session_factory = center_client
    credential_id = client.post(
        "/api/credentials",
        json={"name": "ssh", "username": "ops", "auth_type": "password", "secret": {"password": "binding-password"}},
    ).json()["credential_id"]
    with session_factory() as session:
        session.add(Asset(asset_id="asset_binding", hostname="binding", ip="10.0.0.10", asset_type="host_linux", os_type="linux"))
        session.commit()

    bound = client.post(
        "/api/assets/asset_binding/credential-bindings",
        json={"credential_id": credential_id, "protocol": "ssh", "purpose": "default", "is_default": True},
    )

    assert bound.status_code == 201
    binding = bound.json()
    assert binding["is_default"] is True
    with session_factory() as session:
        assert session.get(Asset, "asset_binding").credential_id == credential_id
    assert client.delete(f"/api/credentials/{credential_id}").status_code == 409
    removed = client.delete(f"/api/assets/asset_binding/credential-bindings/{binding['binding_id']}")
    assert removed.status_code == 204
    with session_factory() as session:
        assert session.get(Asset, "asset_binding").credential_id is None
    assert client.delete(f"/api/credentials/{credential_id}").status_code == 204


def test_credential_ids_are_not_reused_after_deletion(center_client) -> None:
    client, _ = center_client
    credential_ids = [
        client.post(
            "/api/credentials",
            json={"name": f"credential-{index}", "username": "ops", "auth_type": "password", "secret": {"password": f"secret-{index}"}},
        ).json()["credential_id"]
        for index in range(3)
    ]

    assert client.delete(f"/api/credentials/{credential_ids[1]}").status_code == 204
    replacement = client.post(
        "/api/credentials",
        json={"name": "replacement", "username": "ops", "auth_type": "password", "secret": {"password": "replacement-secret"}},
    )

    assert replacement.status_code == 201
    assert replacement.json()["credential_id"] not in credential_ids


def test_legacy_asset_reference_counts_as_binding_and_blocks_credential_delete(center_client) -> None:
    client, _ = center_client
    credential_id = client.post(
        "/api/credentials",
        json={"name": "legacy", "username": "ops", "auth_type": "password", "secret": {"password": "legacy-secret"}},
    ).json()["credential_id"]
    created = client.post(
        "/api/assets",
        json={"hostname": "legacy-asset", "ip": "10.0.0.31", "platform_id": "host_linux", "credential_id": credential_id},
    )

    assert created.status_code == 201
    assert client.get(f"/api/credentials/{credential_id}").json()["binding_count"] == 1
    assert client.delete(f"/api/credentials/{credential_id}").status_code == 409


def test_existing_binding_can_be_promoted_to_default(center_client) -> None:
    client, session_factory = center_client
    first_id = client.post(
        "/api/credentials",
        json={"name": "first", "username": "first", "auth_type": "password", "secret": {"password": "first-secret"}},
    ).json()["credential_id"]
    second_id = client.post(
        "/api/credentials",
        json={"name": "second", "username": "second", "auth_type": "password", "secret": {"password": "second-secret"}},
    ).json()["credential_id"]
    asset_id = client.post(
        "/api/assets",
        json={"hostname": "promotion", "ip": "10.0.0.32", "platform_id": "host_linux"},
    ).json()["asset_id"]
    first = client.post(
        f"/api/assets/{asset_id}/credential-bindings",
        json={"credential_id": first_id, "protocol": "ssh", "purpose": "default", "is_default": True},
    ).json()
    second = client.post(
        f"/api/assets/{asset_id}/credential-bindings",
        json={"credential_id": second_id, "protocol": "ssh", "purpose": "operations", "is_default": False},
    ).json()

    promoted = client.patch(
        f"/api/assets/{asset_id}/credential-bindings/{second['binding_id']}",
        json={"is_default": True},
    )

    assert promoted.status_code == 200
    bindings = client.get(f"/api/assets/{asset_id}/credential-bindings").json()["items"]
    assert next(item for item in bindings if item["binding_id"] == first["binding_id"])["is_default"] is False
    assert next(item for item in bindings if item["binding_id"] == second["binding_id"])["is_default"] is True
    with session_factory() as session:
        assert session.get(Asset, asset_id).credential_id == second_id


def test_legacy_asset_credential_writes_keep_default_binding_synchronized(center_client) -> None:
    client, _ = center_client
    first_id = client.post(
        "/api/credentials",
        json={"name": "first legacy", "username": "first", "auth_type": "password", "secret": {"password": "first-legacy-secret"}},
    ).json()["credential_id"]
    second_id = client.post(
        "/api/credentials",
        json={"name": "second legacy", "username": "second", "auth_type": "password", "secret": {"password": "second-legacy-secret"}},
    ).json()["credential_id"]

    created = client.post(
        "/api/assets",
        json={"hostname": "legacy-sync", "ip": "10.0.0.34", "platform_id": "host_linux", "credential_id": first_id},
    )
    asset_id = created.json()["asset_id"]
    initial = client.get(f"/api/assets/{asset_id}/credential-bindings").json()["items"]

    assert len(initial) == 1
    assert initial[0]["credential_id"] == first_id
    assert initial[0]["is_default"] is True

    updated = client.patch(f"/api/assets/{asset_id}", json={"credential_id": second_id})
    bindings = client.get(f"/api/assets/{asset_id}/credential-bindings").json()["items"]

    assert updated.status_code == 200
    assert updated.json()["credential_id"] == second_id
    assert len([item for item in bindings if item["is_default"]]) == 1
    assert next(item for item in bindings if item["is_default"])["credential_id"] == second_id


def test_platform_without_declared_protocol_rejects_credential_binding(center_client) -> None:
    client, _ = center_client
    platform = client.post(
        "/api/asset-platforms",
        json={"platform_id": "inventory_only", "name": "仅纳管平台", "category": "host", "protocols": [], "capability_level": "inventory"},
    )
    assert platform.status_code == 201
    asset_id = client.post(
        "/api/assets",
        json={"hostname": "inventory-only", "ip": "10.0.0.35", "platform_id": "inventory_only"},
    ).json()["asset_id"]
    credential_id = client.post(
        "/api/credentials",
        json={"name": "ssh unsupported", "username": "ops", "auth_type": "password", "secret": {"password": "unsupported-secret"}},
    ).json()["credential_id"]

    bound = client.post(
        f"/api/assets/{asset_id}/credential-bindings",
        json={"credential_id": credential_id, "protocol": "ssh", "purpose": "default", "is_default": True},
    )

    assert bound.status_code == 422
    assert "不支持该协议" in bound.json()["detail"]


def test_builtin_firewall_accepts_ssh_password_credential_binding(center_client) -> None:
    client, _ = center_client
    asset_id = client.post(
        "/api/assets",
        json={"hostname": "managed-firewall", "ip": "10.0.0.36", "platform_id": "firewall"},
    ).json()["asset_id"]
    credential_id = client.post(
        "/api/credentials",
        json={
            "name": "firewall ssh",
            "username": "admin",
            "auth_type": "password",
            "secret": {"password": "firewall-binding-secret"},
        },
    ).json()["credential_id"]

    bound = client.post(
        f"/api/assets/{asset_id}/credential-bindings",
        json={"credential_id": credential_id, "protocol": "ssh", "purpose": "default", "is_default": True},
    )

    assert bound.status_code == 201
    assert bound.json()["protocol"] == "ssh"
    assert bound.json()["is_default"] is True


def test_asset_delete_is_rejected_when_any_credential_binding_exists(center_client) -> None:
    client, _ = center_client
    credential_id = client.post(
        "/api/credentials",
        json={"name": "non-default", "username": "ops", "auth_type": "password", "secret": {"password": "binding-secret"}},
    ).json()["credential_id"]
    asset_id = client.post(
        "/api/assets",
        json={"hostname": "bound-asset", "ip": "10.0.0.33", "platform_id": "host_linux"},
    ).json()["asset_id"]
    bound = client.post(
        f"/api/assets/{asset_id}/credential-bindings",
        json={"credential_id": credential_id, "protocol": "ssh", "purpose": "operations", "is_default": False},
    )

    assert bound.status_code == 201
    deleted = client.delete(f"/api/assets/{asset_id}")
    assert deleted.status_code == 409
    assert deleted.json()["detail"] == "资产存在关联记录，无法删除"


def test_connection_test_uses_default_ssh_binding_and_rejects_unsupported_protocol(center_client) -> None:
    client, session_factory = center_client
    runner = _RecordingRunner()
    app.dependency_overrides[center_main.get_ssh_runner] = lambda: runner
    credential_id = client.post(
        "/api/credentials",
        json={"name": "ssh", "username": "bound-user", "auth_type": "password", "secret": {"password": "ssh-password"}},
    ).json()["credential_id"]
    with session_factory() as session:
        session.add(Asset(asset_id="asset_connection", hostname="connection", ip="10.0.0.11", ssh_port=2222, asset_type="host_linux", os_type="linux"))
        session.commit()
    binding_id = client.post(
        "/api/assets/asset_connection/credential-bindings",
        json={"credential_id": credential_id, "protocol": "ssh", "purpose": "default", "is_default": True},
    ).json()["binding_id"]

    tested = client.post("/api/assets/asset_connection/connection-tests", json={"binding_id": binding_id, "protocol": "ssh"})

    assert tested.status_code == 200
    assert tested.json()["status"] == "success"
    assert tested.json()["stdout"] == "smartops-connection-ok\n"
    assert runner.calls == [{"host": "10.0.0.11", "port": 2222, "username": "bound-user", "auth_type": "password", "secret": "ssh-password", "command": "echo smartops-connection-ok", "timeout": 10}]
    with session_factory() as session:
        audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "asset_connection_tested"))
        assert audit is not None
        assert isinstance(audit.payload["duration_ms"], int)
        assert audit.payload["duration_ms"] >= 0
    unsupported = client.post("/api/assets/asset_connection/connection-tests", json={"binding_id": binding_id, "protocol": "winrm"})
    assert unsupported.status_code == 422
    assert "ssh-password" not in json.dumps(unsupported.json())


def test_legacy_test_ssh_endpoint_redacts_runner_output(center_client) -> None:
    client, session_factory = center_client
    runner = _LeakingRunner()
    app.dependency_overrides[center_main.get_ssh_runner] = lambda: runner
    credential_id = client.post(
        "/api/credentials",
        json={"name": "legacy route", "username": "ops", "auth_type": "password", "secret": {"password": "route-secret"}},
    ).json()["credential_id"]
    with session_factory() as session:
        session.add(Asset(asset_id="asset_legacy_route", hostname="legacy-route", ip="10.0.0.36", ssh_port=22, asset_type="host_linux", platform_id="host_linux", os_type="linux"))
        session.commit()
    client.post(
        "/api/assets/asset_legacy_route/credential-bindings",
        json={"credential_id": credential_id, "protocol": "ssh", "purpose": "default", "is_default": True},
    )

    tested = client.post("/api/assets/asset_legacy_route/test-ssh")

    assert tested.status_code == 200
    assert "route-secret" not in tested.text
    assert "***" in tested.json()["stdout"]
    assert "***" in tested.json()["stderr"]


def test_ssh_resolution_prefers_active_default_binding_and_only_falls_back_when_unbound() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        legacy = Credential(
            credential_id="cred_legacy",
            name="legacy",
            username="legacy-user",
            auth_type="password",
            encrypted_secret=encrypt_credential_secret("password", {"password": "legacy-secret"}),
            is_active=True,
        )
        bound = Credential(
            credential_id="cred_bound",
            name="bound",
            username="bound-user",
            auth_type="password",
            encrypted_secret=encrypt_credential_secret("password", {"password": "bound-secret"}),
            is_active=True,
        )
        asset = Asset(asset_id="asset_resolution", hostname="resolution", ip="10.0.0.12", asset_type="host_linux", os_type="linux", credential_id=legacy.credential_id)
        binding = AssetCredentialBinding(
            binding_id="binding_resolution",
            asset_id=asset.asset_id,
            credential_id=bound.credential_id,
            protocol="ssh",
            purpose="default",
            is_default=True,
        )
        session.add_all([legacy, bound, asset, binding])
        session.commit()

        resolved = resolve_ssh_connection_config(session, asset.asset_id)
        assert resolved.username == "bound-user"
        assert resolved.secret == "bound-secret"

        session.delete(binding)
        session.commit()
        fallback = resolve_ssh_connection_config(session, asset.asset_id)
        assert fallback.username == "legacy-user"
        assert fallback.secret == "legacy-secret"

        session.add(
            AssetCredentialBinding(
                binding_id="binding_http",
                asset_id=asset.asset_id,
                credential_id=bound.credential_id,
                protocol="http",
                purpose="default",
                is_default=True,
            )
        )
        session.commit()
        unavailable = resolve_ssh_connection_config(session, asset.asset_id)
        assert unavailable.exit_code == 1
        assert "default SSH credential binding" in unavailable.stderr


def test_inactive_default_credential_is_unavailable_for_ssh_resolution() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        credential = Credential(
            credential_id="cred_inactive",
            name="inactive",
            username="ops",
            auth_type="password",
            encrypted_secret=encrypt_credential_secret("password", {"password": "inactive-secret"}),
            is_active=False,
        )
        asset = Asset(asset_id="asset_inactive", hostname="inactive", ip="10.0.0.13", asset_type="host_linux", os_type="linux")
        session.add_all(
            [
                credential,
                asset,
                AssetCredentialBinding(
                    binding_id="binding_inactive",
                    asset_id=asset.asset_id,
                    credential_id=credential.credential_id,
                    protocol="ssh",
                    purpose="default",
                    is_default=True,
                ),
            ]
        )
        session.commit()

        unavailable = resolve_ssh_connection_config(session, asset.asset_id)

        assert unavailable.exit_code == 1
        assert unavailable.stderr == "SSH credential is inactive"


class _RecordingRunner:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def run(self, config, command: str, timeout: int) -> CommandOutput:
        self.calls.append(
            {
                "host": config.host,
                "port": config.port,
                "username": config.username,
                "auth_type": config.auth_type,
                "secret": config.secret,
                "command": command,
                "timeout": timeout,
            }
        )
        return CommandOutput(stdout="smartops-connection-ok\n", stderr="", exit_code=0)


class _LeakingRunner:
    def run(self, config, command: str, timeout: int) -> CommandOutput:
        return CommandOutput(
            stdout=f"connected with {config.secret}\n",
            stderr=f"debug secret={config.secret}\n",
            exit_code=0,
        )
