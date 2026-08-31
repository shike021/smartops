from __future__ import annotations

from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
import sqlalchemy as sa
from sqlalchemy import Column, Integer, Table, create_engine, inspect, text
from sqlalchemy.dialects import postgresql

from center.backend.app.models import Base as CenterBase
from scripts.migration_contracts import CURRENT_BASELINE_CONTRACTS, SchemaContract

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


def _downgrade_center_revision(database_url: str, revision: str) -> None:
    config = Config(str(ROOT / "center" / "backend" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "center" / "backend" / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.downgrade(config, revision)


def _head_revision(component: str) -> str:
    config = Config(str(ROOT / component / "backend" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / component / "backend" / "alembic"))
    return ScriptDirectory.from_config(config).get_current_head()


@pytest.mark.parametrize("component", ["center", "cloud"])
def test_each_component_has_exactly_one_alembic_head(component: str) -> None:
    config = Config(str(ROOT / component / "backend" / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / component / "backend" / "alembic"))
    heads = ScriptDirectory.from_config(config).get_heads()

    assert len(heads) == 1, f"{component} Alembic migration graph has multiple heads: {heads}"


def test_execution_tasks_migration_creates_durable_task_table(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'execution-tasks.db'}"

    _upgrade("center", database_url)

    inspector = inspect(create_engine(database_url))
    assert "execution_tasks" in inspector.get_table_names()
    assert {
        "execution_task_id",
        "idempotency_key",
        "description",
        "asset_id",
        "asset_resolution",
        "objective",
        "details",
        "playbook_id",
        "capability_id",
        "risk_level",
        "status",
        "approval_request_id",
        "agent_session_id",
        "created_at",
        "updated_at",
        "requested_by_user_id",
        "current_phase",
        "active_plan_id",
        "version",
        "last_event_sequence",
        "failure_category",
    } == {item["name"] for item in inspector.get_columns("execution_tasks")}


def test_asset_login_discovery_migration_is_linear_and_reversible(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'asset-login-discovery.db'}"

    _upgrade("center", database_url)

    engine = create_engine(database_url)
    inspector = inspect(engine)
    assert {"asset_discovery_jobs", "asset_endpoints"}.issubset(inspector.get_table_names())
    assert {
        "job_id",
        "batch_id",
        "asset_id",
        "credential_id",
        "binding_id",
        "requested_port",
        "status",
        "attempts",
        "max_attempts",
        "last_enqueued_at",
        "lease_token",
        "lease_expires_at",
        "detected_protocol",
        "detected_port",
        "detected_os_family",
        "detected_os_name",
        "detected_os_version",
        "failure_category",
        "attempt_summary",
        "created_at",
        "updated_at",
        "completed_at",
    } == {item["name"] for item in inspector.get_columns("asset_discovery_jobs")}
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM asset_platforms WHERE platform_id = 'routeros'")) == 1

    _downgrade_center_revision(database_url, "4f2a8c6d1b90")
    downgraded = inspect(create_engine(database_url))
    assert "asset_discovery_jobs" not in downgraded.get_table_names()
    assert "asset_endpoints" not in downgraded.get_table_names()


def test_firewall_ssh_migration_updates_existing_builtin_platform(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'firewall-ssh.db'}"
    _upgrade_center_revision(database_url, "f9c2e7b4a105")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO asset_platforms "
                "(platform_id, name, category, protocols, default_port, field_schema, "
                "capability_level, builtin, enabled, created_at, updated_at) VALUES "
                "('firewall', '防火墙', 'network', '[\"SNMP\"]', 161, '{}', "
                "'managed', 1, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )

    _upgrade("center", database_url)

    with engine.connect() as connection:
        protocols = connection.scalar(
            text("SELECT protocols FROM asset_platforms WHERE platform_id = 'firewall'")
        )
        assert protocols is not None
        assert '"SNMP"' in protocols
        assert '"SSH"' in protocols

    _downgrade_center_revision(database_url, "f9c2e7b4a105")
    with engine.connect() as connection:
        protocols = connection.scalar(
            text("SELECT protocols FROM asset_platforms WHERE platform_id = 'firewall'")
        )
        assert protocols is not None
        assert '"SNMP"' in protocols
        assert '"SSH"' not in protocols


def test_diagnosis_supervisor_migration_upgrades_and_downgrades(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'diagnosis-supervisor.db'}"
    _upgrade_center_revision(database_url, "a6c2e7f9d401")
    _upgrade("center", database_url)

    inspector = inspect(create_engine(database_url))
    assert "agent_supervisor_states" in inspector.get_table_names()
    assert {
        "session_id",
        "workflow_kind",
        "stage",
        "diagnosis_round",
        "max_diagnosis_rounds",
        "pending_task_id",
        "last_consumed_event_sequence",
        "version",
        "created_at",
        "updated_at",
    } == {item["name"] for item in inspector.get_columns("agent_supervisor_states")}
    assert {
        "agent_task_id",
        "evidence_revision",
        "diagnosis_round",
        "request_id",
        "is_final",
        "prompt_version",
    }.issubset({item["name"] for item in inspector.get_columns("ai_analysis_records")})
    assert any(
        item["name"] == "uq_ai_analysis_records_request_id" and item["unique"]
        for item in inspector.get_indexes("ai_analysis_records")
    )

    _downgrade_center_revision(database_url, "a6c2e7f9d401")
    downgraded = inspect(create_engine(database_url))
    assert "agent_supervisor_states" not in downgraded.get_table_names()
    assert "request_id" not in {
        item["name"] for item in downgraded.get_columns("ai_analysis_records")
    }


def _replace_table(connection, table_name: str, create_sql: str) -> None:
    connection.execute(text(f"DROP TABLE {table_name}"))
    connection.execute(text(create_sql))


def _reflected_type(type_name: str) -> sa.types.TypeEngine[object]:
    if type_name == "text":
        return sa.Text()
    if type_name.startswith("varchar:"):
        return sa.String(length=int(type_name.partition(":")[2]))
    if type_name == "integer":
        return sa.Integer()
    if type_name == "boolean":
        return sa.Boolean()
    if type_name.startswith("datetime"):
        return sa.DateTime(timezone=type_name == "datetime:timezone")
    if type_name == "json":
        return sa.JSON()
    raise AssertionError(f"unsupported contract type in test: {type_name}")


class _ContractInspector:
    def __init__(
        self,
        contract: SchemaContract,
        *,
        dialect_name: str,
        column_type_overrides: dict[tuple[str, str], sa.types.TypeEngine[object]] | None = None,
        index_predicate_overrides: dict[tuple[str, str], str] | None = None,
    ) -> None:
        self.contract = contract
        self.bind = SimpleNamespace(dialect=SimpleNamespace(name=dialect_name))
        self.column_type_overrides = column_type_overrides or {}
        self.index_predicate_overrides = index_predicate_overrides or {}

    def get_table_names(self) -> list[str]:
        return list(self.contract.tables)

    def get_columns(self, table_name: str) -> list[dict[str, object]]:
        return [
            {
                "name": column.name,
                "type": self.column_type_overrides.get(
                    (table_name, column.name), _reflected_type(column.type_name)
                ),
                "nullable": column.nullable,
            }
            for column in self.contract.tables[table_name].columns
        ]

    def get_pk_constraint(self, table_name: str) -> dict[str, object]:
        return {"constrained_columns": list(self.contract.tables[table_name].primary_key)}

    def get_foreign_keys(self, table_name: str) -> list[dict[str, object]]:
        return [
            {
                "constrained_columns": list(foreign_key.columns),
                "referred_table": foreign_key.referred_table,
                "referred_columns": list(foreign_key.referred_columns),
            }
            for foreign_key in self.contract.tables[table_name].foreign_keys
        ]

    def get_unique_constraints(self, table_name: str) -> list[dict[str, object]]:
        return [
            {"name": unique.name, "column_names": list(unique.columns)}
            for unique in self.contract.tables[table_name].unique_constraints
        ]

    def get_indexes(self, table_name: str) -> list[dict[str, object]]:
        return [
            {
                "name": index.name,
                "column_names": list(index.columns),
                "unique": index.unique,
                "dialect_options": {
                    f"{self.bind.dialect.name}_where": self.index_predicate_overrides.get(
                        (table_name, index.name), "status IN ('queued', 'running')"
                    )
                }
                if index.predicate
                else {},
            }
            for index in self.contract.tables[table_name].indexes
        ]


def test_center_and_cloud_revision_chains_create_empty_sqlite_databases(tmp_path: Path) -> None:
    for component, expected_table in (("center", "assets"), ("cloud", "licenses")):
        database_url = f"sqlite+pysqlite:///{tmp_path / f'{component}.db'}"

        _upgrade(component, database_url)

        table_names = set(inspect(create_engine(database_url)).get_table_names())
        assert expected_table in table_names
        assert f"{component}_alembic_version" in table_names


def test_agent_tool_idempotency_migration_upgrades_and_downgrades(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'agent-tool-idempotency.db'}"
    _upgrade_center_revision(database_url, "f2b7c3a9d104")
    engine = create_engine(database_url)

    _upgrade("center", database_url)

    columns = {column["name"] for column in inspect(engine).get_columns("agent_tool_calls")}
    indexes = {index["name"]: index for index in inspect(engine).get_indexes("agent_tool_calls")}
    assert "idempotency_key" in columns
    assert bool(indexes["uq_agent_tool_calls_idempotency_key"]["unique"]) is True

    _downgrade_center_revision(database_url, "f2b7c3a9d104")

    downgraded_columns = {column["name"] for column in inspect(engine).get_columns("agent_tool_calls")}
    assert "idempotency_key" not in downgraded_columns


def test_observation_agent_collection_link_migration_upgrades_and_downgrades(
    tmp_path: Path,
) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'observation-agent-link.db'}"
    _upgrade_center_revision(database_url, "6d9e4a1c2b70")
    engine = create_engine(database_url)

    _upgrade("center", database_url)

    inspector = inspect(engine)
    columns = {
        column["name"]
        for column in inspector.get_columns("collection_runs")
    }
    assert {
        "agent_task_id",
        "agent_event_id",
        "agent_event_published_at",
        "requested_checks",
        "asset_results",
        "evidence_refs",
    }.issubset(columns)
    indexes = {
        index["name"]: index
        for index in inspector.get_indexes("collection_runs")
    }
    assert bool(indexes["uq_collection_runs_agent_task_id"]["unique"]) is True
    assert bool(indexes["uq_collection_runs_agent_event_id"]["unique"]) is True
    foreign_keys = inspector.get_foreign_keys("collection_runs")
    assert any(
        item["referred_table"] == "agent_tasks"
        and item["constrained_columns"] == ["agent_task_id"]
        for item in foreign_keys
    )
    log_event_columns = {
        column["name"]
        for column in inspector.get_columns("log_events")
    }
    assert "collection_run_id" in log_event_columns
    log_event_indexes = {
        index["name"]
        for index in inspector.get_indexes("log_events")
    }
    assert "ix_log_events_collection_run_id" in log_event_indexes

    _downgrade_center_revision(database_url, "6d9e4a1c2b70")

    downgraded_columns = {
        column["name"]
        for column in inspect(engine).get_columns("collection_runs")
    }
    assert "agent_task_id" not in downgraded_columns
    assert "requested_checks" not in downgraded_columns
    assert "collection_run_id" not in {
        column["name"]
        for column in inspect(engine).get_columns("log_events")
    }


def test_center_role_migration_converts_readonly_auditors_to_operations_users(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'center-role-migration.db'}"
    _upgrade_center_revision(database_url, "9b1c7d4e2a60")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (username, password_hash, role, is_active, created_at) "
                "VALUES ('legacy-audit', 'hash', 'readonly_auditor', 1, CURRENT_TIMESTAMP)"
            )
        )

    _upgrade("center", database_url)

    with engine.connect() as connection:
        assert connection.scalar(text("SELECT role FROM users WHERE username = 'legacy-audit'")) == "operations_user"


def test_unversioned_current_schema_is_stamped_without_losing_existing_data(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'legacy-center.db'}"
    _upgrade_center_revision(database_url, "54e9a15b0d3a")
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


def test_unversioned_center_schema_normalizes_nullable_verification_result(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'nullable-verification-center.db'}"
    _upgrade_center_revision(database_url, "54e9a15b0d3a")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE center_alembic_version"))
        _replace_table(
            connection,
            "action_runs",
            """
            CREATE TABLE action_runs (
                action_run_id VARCHAR(64) NOT NULL PRIMARY KEY,
                approval_request_id VARCHAR(64) NOT NULL,
                status VARCHAR(32) NOT NULL,
                stdout TEXT,
                stderr TEXT,
                exit_code INTEGER,
                verification_result JSON DEFAULT '{}'
            )
            """,
        )
        connection.execute(
            text(
                "INSERT INTO action_runs (action_run_id, approval_request_id, status, verification_result) "
                "VALUES ('legacy-action', 'legacy-approval', 'success', NULL)"
            )
        )

    import_module("scripts.migrate_database").upgrade_database("center", database_url)

    verification_column = next(
        column for column in inspect(engine).get_columns("action_runs") if column["name"] == "verification_result"
    )
    with engine.connect() as connection:
        assert verification_column["nullable"] is False
        assert connection.scalar(text("SELECT verification_result FROM action_runs")) == "{}"
        assert connection.scalar(text("SELECT version_num FROM center_alembic_version")) == _head_revision("center")


def test_current_baseline_stamps_when_future_orm_metadata_is_present(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'future-metadata-center.db'}"
    _upgrade_center_revision(database_url, "54e9a15b0d3a")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE center_alembic_version"))

    future_table = Table("future_only_for_migration_test", CenterBase.metadata, Column("id", Integer, primary_key=True))
    try:
        import_module("scripts.migrate_database").upgrade_database("center", database_url)
    finally:
        CenterBase.metadata.remove(future_table)

    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM center_alembic_version")) == _head_revision("center")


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
                    asset_id VARCHAR(64) NOT NULL PRIMARY KEY,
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
        assert connection.scalar(text("SELECT version_num FROM center_alembic_version")) == _head_revision("center")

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
    assert any(
        foreign_key["constrained_columns"] == ["credential_id"]
        and foreign_key["referred_table"] == "credentials"
        and foreign_key["referred_columns"] == ["credential_id"]
        for foreign_key in inspect(engine).get_foreign_keys("assets")
    )


def test_legacy_normalization_emits_postgresql_assets_foreign_key(monkeypatch: pytest.MonkeyPatch) -> None:
    revision = import_module(
        "center.backend.alembic.versions.54e9a15b0d3a_normalize_legacy_center_schema"
    )
    operations: list[tuple[str, tuple[object, ...]]] = []

    class FakeInspector:
        @staticmethod
        def get_columns(_table_name: str) -> list[dict[str, str]]:
            return [{"name": "asset_id"}]

        @staticmethod
        def get_foreign_keys(_table_name: str) -> list[dict[str, object]]:
            return []

    fake_op = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        add_column=lambda *args: operations.append(("add_column", args)),
        create_foreign_key=lambda *args: operations.append(("create_foreign_key", args)),
    )
    monkeypatch.setattr(revision, "inspect", lambda _bind: FakeInspector())
    monkeypatch.setattr(revision, "op", fake_op)

    revision._normalize_assets_credential_foreign_key()

    assert operations[0][0] == "add_column"
    assert operations[0][1][0] == "assets"
    assert operations[0][1][1].name == "credential_id"
    assert operations[1] == (
        "create_foreign_key",
        (
            "fk_assets_credential_id_credentials",
            "assets",
            "credentials",
            ["credential_id"],
            ["credential_id"],
        ),
    )


def test_credential_binding_migration_uses_native_postgresql_boolean_expression() -> None:
    revision = import_module(
        "center.backend.alembic.versions.c8e6f1a4d903_add_typed_credentials_and_asset_bindings"
    )

    statement = revision._default_ssh_bindings_query()
    compiled = str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    ).lower()

    assert "is_default is true" in compiled
    assert "is_default = 1" not in compiled


@pytest.mark.parametrize(
    ("component", "revision"),
    (("center", "54e9a15b0d3a"), ("cloud", "ceb23b0084cb")),
)
def test_immutable_contracts_cover_every_baseline_table_and_signature(
    tmp_path: Path,
    component: str,
    revision: str,
) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / f'{component}-contract.db'}"
    if component == "center":
        _upgrade_center_revision(database_url, revision)
    else:
        config = Config(str(ROOT / "cloud/backend/alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "cloud/backend/alembic"))
        config.set_main_option("sqlalchemy.url", database_url)
        command.upgrade(config, revision)

    inspector = inspect(create_engine(database_url))
    contract = CURRENT_BASELINE_CONTRACTS[component]
    actual_tables = set(inspector.get_table_names()) - {f"{component}_alembic_version"}

    assert set(contract.tables) == actual_tables
    assert contract.mismatch_details(inspector) == []


def test_timezone_aware_baseline_column_rejects_naive_postgresql_timestamp() -> None:
    contract = CURRENT_BASELINE_CONTRACTS["center"]
    next_run_at = next(
        column for column in contract.tables["collection_jobs"].columns if column.name == "next_run_at"
    )
    inspector = _ContractInspector(
        contract,
        dialect_name="postgresql",
        column_type_overrides={
            ("collection_jobs", "next_run_at"): sa.DateTime(timezone=False),
        },
    )

    assert next_run_at.type_name == "datetime:timezone"
    assert contract.mismatch_details(inspector) == [
        "incompatible column types: collection_jobs.next_run_at"
    ]


def test_partial_index_contract_rejects_logically_broader_status_predicate() -> None:
    contract = CURRENT_BASELINE_CONTRACTS["center"]
    inspector = _ContractInspector(
        contract,
        dialect_name="postgresql",
        index_predicate_overrides={
            ("collection_runs", "uq_collection_runs_one_active_per_job"): (
                "status IN ('queued', 'running', 'failed')"
            )
        },
    )

    assert contract.mismatch_details(inspector) == ["incompatible indexes: collection_runs"]


def test_partial_index_contract_accepts_equivalent_postgresql_any_predicate() -> None:
    contract = CURRENT_BASELINE_CONTRACTS["center"]
    inspector = _ContractInspector(
        contract,
        dialect_name="postgresql",
        index_predicate_overrides={
            ("collection_runs", "uq_collection_runs_one_active_per_job"): (
                "(status)::text = ANY ((ARRAY['queued'::character varying, "
                "'running'::character varying])::text[])"
            )
        },
    )

    assert contract.mismatch_details(inspector) == []


def test_partial_index_contract_accepts_reflected_postgresql_outer_parentheses() -> None:
    contract = CURRENT_BASELINE_CONTRACTS["center"]
    inspector = _ContractInspector(
        contract,
        dialect_name="postgresql",
        index_predicate_overrides={
            ("collection_runs", "uq_collection_runs_one_active_per_job"): (
                "((status)::text = ANY ((ARRAY['queued'::character varying, "
                "'running'::character varying])::text[]))"
            )
        },
    )

    assert contract.mismatch_details(inspector) == []


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    (
        ("type", "column types"),
        ("nullability", "nullability"),
        ("primary_key", "primary keys"),
        ("foreign_key", "foreign keys"),
        ("unique", "unique constraints"),
        ("index", "indexes"),
    ),
)
def test_unversioned_baseline_with_incompatible_structural_signature_fails_closed(
    tmp_path: Path,
    mutation: str,
    expected_error: str,
) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / f'incompatible-{mutation}.db'}"
    _upgrade_center_revision(database_url, "54e9a15b0d3a")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE center_alembic_version"))
        connection.execute(text("PRAGMA foreign_keys=OFF"))
        if mutation in {"type", "nullability", "primary_key"}:
            health_score = {
                "type": "VARCHAR(32) NOT NULL",
                "nullability": "INTEGER",
                "primary_key": "INTEGER NOT NULL",
            }[mutation]
            report_id = "VARCHAR(64) NOT NULL" if mutation == "primary_key" else "VARCHAR(64) NOT NULL PRIMARY KEY"
            _replace_table(
                connection,
                "weekly_reports",
                f"""
                CREATE TABLE weekly_reports (
                    report_id {report_id},
                    week_start DATETIME NOT NULL,
                    health_score {health_score},
                    content_markdown TEXT NOT NULL
                )
                """,
            )
        elif mutation == "foreign_key":
            _replace_table(
                connection,
                "ai_analysis_records",
                """
                CREATE TABLE ai_analysis_records (
                    analysis_id VARCHAR(64) NOT NULL PRIMARY KEY,
                    incident_id VARCHAR(64) NOT NULL,
                    data_policy VARCHAR(64) NOT NULL,
                    request_audit JSON NOT NULL,
                    response_payload JSON NOT NULL,
                    created_at DATETIME NOT NULL
                )
                """,
            )
        elif mutation == "unique":
            _replace_table(
                connection,
                "roles",
                """
                CREATE TABLE roles (
                    id INTEGER NOT NULL PRIMARY KEY,
                    name VARCHAR(128) NOT NULL,
                    permissions JSON NOT NULL
                )
                """,
            )
        else:
            connection.execute(text("DROP INDEX uq_collection_runs_one_active_per_job"))
            connection.execute(
                text("CREATE INDEX uq_collection_runs_one_active_per_job ON collection_runs (status)")
            )

    migration_module = import_module("scripts.migrate_database")
    with pytest.raises(migration_module.LegacySchemaError, match=expected_error):
        migration_module.upgrade_database("center", database_url)


def test_center_and_cloud_migrations_can_share_the_combined_postgres_database(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'combined.db'}"
    upgrade_database = import_module("scripts.migrate_database").upgrade_database

    upgrade_database("center", database_url)
    upgrade_database("cloud", database_url)

    table_names = set(inspect(create_engine(database_url)).get_table_names())
    assert {"assets", "licenses", "center_alembic_version", "cloud_alembic_version"}.issubset(table_names)


def test_unversioned_schema_without_a_required_index_is_not_stamped(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'incomplete-center.db'}"
    _upgrade_center_revision(database_url, "54e9a15b0d3a")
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
