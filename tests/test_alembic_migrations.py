from __future__ import annotations

from importlib import import_module
from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import Column, Integer, Table, create_engine, inspect, text

from center.backend.app.models import Base as CenterBase

ROOT = Path(__file__).resolve().parents[1]


def _upgrade(component: str, database_url: str) -> None:
    config = Config(str(ROOT / component / "backend" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / component / "backend" / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")


def _upgrade_center_revision(database_url: str, revision: str) -> None:
    config = Config(str(ROOT / "center" / "backend" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "center" / "backend" / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, revision)


def test_center_and_cloud_revision_chains_create_empty_sqlite_databases(tmp_path: Path) -> None:
    for component, expected_table in (("center", "assets"), ("cloud", "licenses")):
        database_url = f"sqlite+pysqlite:///{tmp_path / f'{component}.db'}"

        _upgrade(component, database_url)

        table_names = set(inspect(create_engine(database_url)).get_table_names())
        assert expected_table in table_names
        assert f"{component}_alembic_version" in table_names


def test_unversioned_current_schema_is_stamped_without_losing_existing_data(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'legacy-center.db'}"
    _upgrade("center", database_url)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE center_alembic_version"))
        connection.execute(
            text(
                "INSERT INTO users (username, password_hash, role, is_active, created_at) "
                "VALUES ('legacy-admin', 'hash', 'system_admin', 1, CURRENT_TIMESTAMP)"
            )
        )

    upgrade_database = import_module("scripts.migrate_database").upgrade_database
    upgrade_database("center", database_url)

    with engine.connect() as connection:
        assert connection.scalar(text("SELECT username FROM users")) == "legacy-admin"
        assert connection.scalar(text("SELECT version_num FROM center_alembic_version"))


def test_current_baseline_stamps_when_future_orm_metadata_is_present(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'future-metadata-center.db'}"
    _upgrade("center", database_url)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE center_alembic_version"))

    future_table = Table("future_only_for_migration_test", CenterBase.metadata, Column("id", Integer, primary_key=True))
    try:
        import_module("scripts.migrate_database").upgrade_database("center", database_url)
    finally:
        CenterBase.metadata.remove(future_table)

    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM center_alembic_version")) == "54e9a15b0d3a"


def test_recognized_legacy_center_schema_is_normalized_without_data_loss(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'legacy-floor-center.db'}"
    _upgrade_center_revision(database_url, "7a38b0044507")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE center_alembic_version"))
        connection.execute(text("PRAGMA foreign_keys=OFF"))
        connection.execute(text("DROP TABLE assets"))
        connection.execute(
            text(
                """
                CREATE TABLE assets (
                    asset_id VARCHAR(64) PRIMARY KEY,
                    hostname VARCHAR(255) NOT NULL,
                    ip VARCHAR(64) NOT NULL,
                    asset_type VARCHAR(64) NOT NULL,
                    os_type VARCHAR(64) NOT NULL,
                    tags JSON NOT NULL,
                    health_status VARCHAR(32) NOT NULL,
                    created_at DATETIME NOT NULL
                )
                """
            )
        )
        for table_name, column_name in (
            ("users", "role"),
            ("approval_requests", "params"),
            ("action_runs", "verification_result"),
            ("license_status", "encrypted_license_token"),
            ("im_channels", "signing_secret_encrypted"),
            ("collection_jobs", "timezone"),
            ("collection_jobs", "next_run_at"),
            ("collection_jobs", "last_run_at"),
            ("collection_runs", "trigger_source"),
            ("collection_runs", "total_assets"),
            ("collection_runs", "success_assets"),
            ("collection_runs", "failed_assets"),
            ("collection_runs", "error_summary"),
            ("collection_runs", "last_enqueued_at"),
            ("collection_runs", "heartbeat_at"),
            ("collection_runs", "lease_token"),
        ):
            connection.execute(text(f"ALTER TABLE {table_name} DROP COLUMN {column_name}"))
        connection.execute(
            text(
                "INSERT INTO users (username, password_hash, is_active, created_at) "
                "VALUES ('legacy-admin', 'hash', 1, CURRENT_TIMESTAMP)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO assets (asset_id, hostname, ip, asset_type, os_type, tags, health_status, created_at) "
                "VALUES ('legacy-asset', 'legacy-host', '192.0.2.10', 'linux', 'linux', '[]', 'unknown', CURRENT_TIMESTAMP)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO collection_jobs (job_id, name, asset_ids, template_id, schedule, enabled, created_at) "
                "VALUES ('legacy-job', 'Legacy job', '[]', 'template', 'manual', 1, CURRENT_TIMESTAMP)"
            )
        )
        connection.execute(
            text("INSERT INTO collection_runs (run_id, job_id, status) VALUES ('legacy-run', 'legacy-job', 'queued')")
        )

    import_module("scripts.migrate_database").upgrade_database("center", database_url)

    with engine.connect() as connection:
        assert connection.scalar(text("SELECT username FROM users")) == "legacy-admin"
        assert connection.scalar(text("SELECT role FROM users")) == "system_admin"
        assert connection.scalar(text("SELECT timezone FROM collection_jobs")) == "Asia/Shanghai"
        assert connection.scalar(text("SELECT trigger_source FROM collection_runs")) == "manual"
        assert connection.scalar(text("SELECT total_assets FROM collection_runs")) == 0
        assert connection.scalar(text("SELECT ssh_port FROM assets")) == 22
        assert connection.scalar(text("SELECT hostname FROM assets")) == "legacy-host"
        assert connection.scalar(text("SELECT version_num FROM center_alembic_version")) == "54e9a15b0d3a"

    columns = {
        table_name: {column["name"] for column in inspect(engine).get_columns(table_name)}
        for table_name in ("users", "assets", "approval_requests", "action_runs", "license_status", "im_channels", "collection_jobs", "collection_runs")
    }
    assert {
        "role",
        "ssh_port",
        "credential_id",
        "params",
        "verification_result",
        "encrypted_license_token",
        "signing_secret_encrypted",
        "timezone",
        "next_run_at",
        "last_run_at",
        "trigger_source",
        "total_assets",
        "success_assets",
        "failed_assets",
        "error_summary",
        "last_enqueued_at",
        "heartbeat_at",
        "lease_token",
    }.issubset(set().union(*columns.values()))


def test_center_and_cloud_migrations_can_share_the_combined_postgres_database(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'combined.db'}"
    upgrade_database = import_module("scripts.migrate_database").upgrade_database

    upgrade_database("center", database_url)
    upgrade_database("cloud", database_url)

    table_names = set(inspect(create_engine(database_url)).get_table_names())
    assert {"assets", "licenses", "center_alembic_version", "cloud_alembic_version"}.issubset(table_names)


def test_unversioned_schema_without_a_required_index_is_not_stamped(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'incomplete-center.db'}"
    _upgrade("center", database_url)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE center_alembic_version"))
        connection.execute(text("DROP INDEX uq_collection_runs_one_active_per_job"))

    migration_module = import_module("scripts.migrate_database")
    with pytest.raises(migration_module.LegacySchemaError, match="missing indexes"):
        migration_module.upgrade_database("center", database_url)


def test_migration_script_supports_component_modes_and_postgres_backups() -> None:
    script = (ROOT / "scripts" / "migrate.sh").read_text()

    assert "center|cloud|all" in script
    assert "docker-compose.center.yaml" in script
    assert "docker-compose.cloud.yaml" in script
    assert "pg_dump" in script
    assert "SMARTOPS_MIGRATION_BACKUP_DIR" in script


def test_production_sessions_and_background_processes_do_not_initialize_schema() -> None:
    production_sources = (
        ROOT / "center/backend/app/db/session.py",
        ROOT / "cloud/backend/app/db/session.py",
        ROOT / "center/backend/app/scheduler/service.py",
        ROOT / "center/backend/app/worker/collection.py",
        ROOT / "center/backend/app/worker/notifications.py",
        ROOT / "scripts/migrate_secrets.py",
    )

    for source_path in production_sources:
        source = source_path.read_text()
        if source_path.name == "session.py":
            get_session_source = source[source.index("def get_session"):]
            assert "initialize_database" not in get_session_source
        else:
            assert "initialize_database" not in source
