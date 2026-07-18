from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text

alembic = pytest.importorskip("alembic")
from alembic import command
from alembic.config import Config


ROOT = Path(__file__).resolve().parents[1]


def test_typed_credential_revision_backfills_legacy_asset_ssh_binding(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'center-credentials.db'}"
    config = Config(str(ROOT / "center/backend/alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "center/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "b3a5d7e9f102")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO credentials (credential_id, name, username, auth_type, encrypted_secret) "
                "VALUES ('cred_legacy', 'Legacy SSH', 'ops', 'password', 'enc:v2:placeholder')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO assets (asset_id, hostname, ip, ssh_port, asset_type, os_type, credential_id, platform_id, node_id, tags, health_status, created_at) "
                "VALUES ('asset_legacy', 'legacy-host', '10.0.0.15', 22, 'host_linux', 'linux', 'cred_legacy', 'host_linux', 'node_default', '[]', 'unknown', CURRENT_TIMESTAMP)"
            )
        )

    command.upgrade(config, "c8e6f1a4d903")

    inspector = inspect(engine)
    assert {"is_active", "created_at", "updated_at"}.issubset({column["name"] for column in inspector.get_columns("credentials")})
    with engine.connect() as connection:
        binding = connection.execute(
            text(
                "SELECT asset_id, credential_id, protocol, purpose, is_default "
                "FROM asset_credential_bindings WHERE asset_id = 'asset_legacy'"
            )
        ).one()
    assert tuple(binding) == ("asset_legacy", "cred_legacy", "ssh", "default", 1)
