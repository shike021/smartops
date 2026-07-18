from __future__ import annotations

from importlib import import_module
from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, inspect, text

ROOT = Path(__file__).resolve().parents[1]


def _upgrade(component: str, database_url: str) -> None:
    config = Config(str(ROOT / component / "backend" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / component / "backend" / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")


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
