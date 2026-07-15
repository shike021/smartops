from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier

import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateIndex, CreateTable

from center.backend.app.db import session as center_db_session

from center.backend.app.db.session import (
    CollectionRunActiveConflictMigrationError,
    create_sqlite_memory_session_factory as create_center_session_factory,
    initialize_database as initialize_center_database,
)
from center.backend.app.models import Asset, Base as CenterBase, CollectionJob, CollectionRun
from center.backend.app.services.collection_jobs import CollectionRunRepository
from cloud.backend.app.db.session import create_sqlite_memory_session_factory as create_cloud_session_factory
from cloud.backend.app.db.session import initialize_database as initialize_cloud_database
from cloud.backend.app.models import Base as CloudBase, License, PackageSignature


def test_center_database_metadata_contains_commercial_v1_core_tables() -> None:
    expected_tables = {
        "users",
        "roles",
        "assets",
        "credentials",
        "collection_jobs",
        "collection_runs",
        "log_events",
        "incidents",
        "ai_analysis_records",
        "approval_requests",
        "action_runs",
        "weekly_reports",
        "im_channels",
        "license_status",
        "system_audit_logs",
        "notification_outbox_events",
        "notification_outbox_deliveries",
    }

    assert expected_tables.issubset(set(CenterBase.metadata.tables))


def test_new_center_timestamp_columns_compile_with_timezone_on_postgresql() -> None:
    table_names = (
        "collection_jobs",
        "collection_runs",
        "notification_outbox_events",
        "notification_outbox_deliveries",
    )

    postgres_ddl = "\n".join(
        str(CreateTable(CenterBase.metadata.tables[name]).compile(dialect=postgresql.dialect()))
        for name in table_names
    )
    sqlite_ddl = "\n".join(
        str(CreateTable(CenterBase.metadata.tables[name]).compile(dialect=sqlite.dialect()))
        for name in table_names
    )

    assert "next_run_at TIMESTAMP WITH TIME ZONE" in postgres_ddl
    assert "last_run_at TIMESTAMP WITH TIME ZONE" in postgres_ddl
    assert "last_enqueued_at TIMESTAMP WITH TIME ZONE" in postgres_ddl
    assert "heartbeat_at TIMESTAMP WITH TIME ZONE" in postgres_ddl
    assert postgres_ddl.count("TIMESTAMP WITH TIME ZONE") >= 9
    assert "next_run_at DATETIME" in sqlite_ddl
    assert "last_run_at DATETIME" in sqlite_ddl
    assert "last_enqueued_at DATETIME" in sqlite_ddl
    assert "heartbeat_at DATETIME" in sqlite_ddl


def test_lightweight_migration_timestamp_type_contract_is_dialect_specific() -> None:
    assert center_db_session._timestamp_column_type("postgresql") == "TIMESTAMP WITH TIME ZONE"
    assert center_db_session._timestamp_column_type("sqlite") == "DATETIME"


def test_collection_run_active_unique_index_has_postgresql_and_sqlite_predicates() -> None:
    index = next(
        index
        for index in CollectionRun.__table__.indexes
        if index.name == "uq_collection_runs_one_active_per_job"
    )

    postgres_ddl = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    sqlite_ddl = str(CreateIndex(index).compile(dialect=sqlite.dialect()))

    assert "UNIQUE INDEX uq_collection_runs_one_active_per_job" in postgres_ddl
    assert "WHERE status IN ('queued', 'running')" in postgres_ddl
    assert "UNIQUE INDEX uq_collection_runs_one_active_per_job" in sqlite_ddl
    assert "WHERE status IN ('queued', 'running')" in sqlite_ddl


def test_collection_run_active_unique_index_migration_is_idempotent() -> None:
    engine, _ = create_center_session_factory()

    initialize_center_database(engine)
    initialize_center_database(engine)

    indexes = {index["name"]: index for index in inspect(engine).get_indexes("collection_runs")}
    assert indexes["uq_collection_runs_one_active_per_job"]["unique"] == 1


def test_collection_run_lease_columns_migration_is_idempotent() -> None:
    engine, _ = create_center_session_factory()
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE collection_runs (
                    run_id VARCHAR(64) PRIMARY KEY,
                    job_id VARCHAR(64) NOT NULL,
                    status VARCHAR(32) NOT NULL
                )
                """
            )
        )

    initialize_center_database(engine)
    initialize_center_database(engine)

    columns = {column["name"]: column for column in inspect(engine).get_columns("collection_runs")}
    assert "last_enqueued_at" in columns
    assert str(columns["last_enqueued_at"]["type"]).upper() == "DATETIME"
    assert "heartbeat_at" in columns
    assert str(columns["heartbeat_at"]["type"]).upper() == "DATETIME"
    assert "lease_token" in columns


def test_collection_run_active_unique_index_migration_reports_existing_conflicts_without_deleting() -> None:
    engine, _ = create_center_session_factory()
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE collection_runs (
                    run_id VARCHAR(64) PRIMARY KEY,
                    job_id VARCHAR(64) NOT NULL,
                    status VARCHAR(32) NOT NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO collection_runs (run_id, job_id, status)
                VALUES ('run_conflict_a', 'job_conflict', 'queued'),
                       ('run_conflict_b', 'job_conflict', 'running')
                """
            )
        )

    with pytest.raises(CollectionRunActiveConflictMigrationError, match=r"job_conflict.*2"):
        initialize_center_database(engine)

    with engine.connect() as connection:
        assert list(connection.scalars(text("SELECT run_id FROM collection_runs ORDER BY run_id"))) == [
            "run_conflict_a",
            "run_conflict_b",
        ]


def test_collection_run_partial_unique_index_allows_terminal_history_but_rejects_second_active_run() -> None:
    engine, session_factory = create_center_session_factory()
    initialize_center_database(engine)
    with session_factory() as session:
        session.add_all(
            [
                CollectionRun(run_id="run_success", job_id="job_unique", status="success"),
                CollectionRun(run_id="run_failed", job_id="job_unique", status="failed"),
                CollectionRun(run_id="run_queued", job_id="job_unique", status="queued"),
            ]
        )
        session.commit()
        session.add(CollectionRun(run_id="run_running", job_id="job_unique", status="running"))

        with pytest.raises(IntegrityError):
            session.commit()


def test_collection_run_repository_concurrent_sessions_create_only_one_active_run(tmp_path) -> None:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'active-run-race.db'}", future=True)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    initialize_center_database(engine)
    barrier = Barrier(2)

    def create_run() -> tuple[str, str]:
        with session_factory() as session:
            barrier.wait()
            try:
                run = CollectionRunRepository(session).create_queued("job_race", "manual")
            except Exception as exc:
                return type(exc).__name__, str(exc)
            return "created", run.run_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in [pool.submit(create_run), pool.submit(create_run)]]

    assert sorted(result[0] for result in results) == ["ActiveCollectionRunConflict", "created"]
    created_run_id = next(result[1] for result in results if result[0] == "created")
    assert re.fullmatch(r"run_[0-9a-f]{32}", created_run_id)
    with session_factory() as session:
        assert session.scalar(select(CollectionRun.run_id)) == created_run_id


def test_center_database_can_initialize_and_persist_asset_and_collection_job() -> None:
    engine, session_factory = create_center_session_factory()
    initialize_center_database(engine)

    assert {"assets", "collection_jobs", "collection_runs"}.issubset(set(inspect(engine).get_table_names()))

    with session_factory() as session:
        asset = Asset(asset_id="asset_001", hostname="web-gateway-01", ip="10.0.0.10", asset_type="nginx")
        job = CollectionJob(
            job_id="job_001",
            name="nginx collect",
            asset_ids=["asset_001"],
            template_id="nginx_basic_collect",
            schedule="*/5 * * * *",
            timezone="Asia/Shanghai",
            next_run_at=datetime(2026, 7, 15, 1, 5, tzinfo=timezone.utc),
            last_run_at=datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc),
        )
        run = CollectionRun(
            run_id="run_001",
            job_id="job_001",
            status="failed",
            trigger_source="scheduler",
            total_assets=3,
            success_assets=2,
            failed_assets=1,
            error_summary="1 assets failed",
            started_at=datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc),
            ended_at=datetime(2026, 7, 15, 1, 1, tzinfo=timezone.utc),
        )
        session.add_all([asset, job, run])
        session.commit()

    with session_factory() as session:
        assert session.scalar(select(Asset.hostname).where(Asset.asset_id == "asset_001")) == "web-gateway-01"
        assert session.scalar(select(CollectionJob.template_id).where(CollectionJob.job_id == "job_001")) == "nginx_basic_collect"
        stored_job = session.get(CollectionJob, "job_001")
        assert stored_job is not None
        assert stored_job.timezone == "Asia/Shanghai"
        assert stored_job.next_run_at == datetime(2026, 7, 15, 1, 5)
        assert stored_job.last_run_at == datetime(2026, 7, 15, 1, 0)
        stored_run = session.get(CollectionRun, "run_001")
        assert stored_run is not None
        assert stored_run.trigger_source == "scheduler"
        assert stored_run.total_assets == 3
        assert stored_run.success_assets == 2
        assert stored_run.failed_assets == 1
        assert stored_run.error_summary == "1 assets failed"


def test_collection_run_repository_claims_each_queued_run_once() -> None:
    engine, session_factory = create_center_session_factory()
    initialize_center_database(engine)

    with session_factory() as session:
        session.add(
            CollectionJob(
                job_id="job_001",
                name="nginx collect",
                asset_ids=[],
                template_id="nginx_basic_collect",
            )
        )
        session.commit()

    with session_factory() as session:
        repository = CollectionRunRepository(session)
        queued_run = repository.create_queued("job_001", "manual")

        assert queued_run.status == "queued"
        assert queued_run.trigger_source == "manual"
        assert queued_run.started_at is None

        claimed_run = repository.claim(queued_run.run_id)

        assert claimed_run is not None
        assert claimed_run.status == "running"
        assert claimed_run.started_at is not None
        assert claimed_run.heartbeat_at is not None
        assert claimed_run.lease_token is not None
        assert repository.claim(queued_run.run_id) is None


def test_collection_run_repository_rejects_stale_lease_heartbeat_and_finish() -> None:
    engine, session_factory = create_center_session_factory()
    initialize_center_database(engine)

    with session_factory() as session:
        session.add(
            CollectionJob(
                job_id="job_lease",
                name="lease collect",
                asset_ids=[],
                template_id="linux_basic_collect",
            )
        )
        session.commit()

        repository = CollectionRunRepository(session)
        queued_run = repository.create_queued("job_lease", "manual")
        claimed_run = repository.claim(queued_run.run_id)

        assert claimed_run is not None
        assert claimed_run.lease_token is not None
        assert repository.heartbeat(claimed_run.run_id, "stale-token") is False
        assert repository.finish(
            claimed_run.run_id,
            "success",
            total_assets=0,
            success_assets=0,
            failed_assets=0,
            lease_token="stale-token",
        ) is None
        assert repository.heartbeat(claimed_run.run_id, claimed_run.lease_token) is True
        assert repository.finish(
            claimed_run.run_id,
            "success",
            total_assets=0,
            success_assets=0,
            failed_assets=0,
            lease_token=claimed_run.lease_token,
        ) is not None


def test_collection_run_repository_finish_rejects_invalid_terminal_status() -> None:
    engine, session_factory = create_center_session_factory()
    initialize_center_database(engine)

    with session_factory() as session:
        session.add(
            CollectionJob(
                job_id="job_001",
                name="nginx collect",
                asset_ids=[],
                template_id="nginx_basic_collect",
            )
        )
        session.commit()

    with session_factory() as session:
        repository = CollectionRunRepository(session)
        queued_run = repository.create_queued("job_001", "manual")
        claimed_run = repository.claim(queued_run.run_id)

        assert claimed_run is not None
        assert repository.finish(
            claimed_run.run_id,
            "queued",
            total_assets=1,
            success_assets=1,
            failed_assets=0,
        ) is None

        stored_run = session.get(CollectionRun, claimed_run.run_id)
        assert stored_run is not None
        assert stored_run.status == "running"
        assert stored_run.ended_at is None


def test_collection_run_repository_finish_rejects_non_running_source_state() -> None:
    engine, session_factory = create_center_session_factory()
    initialize_center_database(engine)

    with session_factory() as session:
        session.add(
            CollectionJob(
                job_id="job_001",
                name="nginx collect",
                asset_ids=[],
                template_id="nginx_basic_collect",
            )
        )
        session.commit()

    with session_factory() as session:
        repository = CollectionRunRepository(session)
        queued_run = repository.create_queued("job_001", "manual")

        assert repository.finish(
            queued_run.run_id,
            "success",
            total_assets=1,
            success_assets=1,
            failed_assets=0,
        ) is None

        stored_run = session.get(CollectionRun, queued_run.run_id)
        assert stored_run is not None
        assert stored_run.status == "queued"
        assert stored_run.ended_at is None


@pytest.mark.parametrize(
    "terminal_status",
    ["success", "partial_failure", "failed", "cancelled"],
)
def test_collection_run_repository_finishes_running_run_with_each_allowed_terminal_status(
    terminal_status: str,
) -> None:
    engine, session_factory = create_center_session_factory()
    initialize_center_database(engine)

    with session_factory() as session:
        session.add(
            CollectionJob(
                job_id="job_001",
                name="nginx collect",
                asset_ids=[],
                template_id="nginx_basic_collect",
            )
        )
        session.commit()

    with session_factory() as session:
        repository = CollectionRunRepository(session)
        queued_run = repository.create_queued("job_001", "manual")
        claimed_run = repository.claim(queued_run.run_id)

        assert claimed_run is not None
        assert claimed_run.status == "running"
        assert claimed_run.started_at is not None

        finished_run = repository.finish(
            claimed_run.run_id,
            terminal_status,
            total_assets=3,
            success_assets=1,
            failed_assets=2,
            error_summary=f"run ended with {terminal_status}",
        )

        assert finished_run is not None
        assert finished_run.status == terminal_status
        assert finished_run.total_assets == 3
        assert finished_run.success_assets == 1
        assert finished_run.failed_assets == 2
        assert finished_run.error_summary == f"run ended with {terminal_status}"
        assert finished_run.ended_at is not None
        assert finished_run.ended_at >= claimed_run.started_at


def test_lightweight_migration_backfills_collection_job_timezone_to_asia_shanghai() -> None:
    engine, session_factory = create_center_session_factory()

    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE collection_jobs (
                    job_id VARCHAR(64) PRIMARY KEY,
                    name VARCHAR(255) NOT NULL,
                    asset_ids JSON,
                    template_id VARCHAR(128) NOT NULL,
                    schedule VARCHAR(128) DEFAULT 'manual',
                    enabled BOOLEAN DEFAULT 1,
                    created_at DATETIME
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO collection_jobs (job_id, name, asset_ids, template_id, schedule, enabled, created_at)
                VALUES ('job_legacy', 'legacy job', '[]', 'nginx_basic_collect', 'manual', 1, '2026-07-15 00:00:00')
                """
            )
        )

    initialize_center_database(engine)

    with session_factory() as session:
        stored_job = session.get(CollectionJob, "job_legacy")
        assert stored_job is not None
        assert stored_job.timezone == "Asia/Shanghai"


def test_cloud_database_metadata_contains_authorization_core_tables() -> None:
    expected_tables = {
        "customers",
        "partners",
        "licenses",
        "installations",
        "installation_heartbeats",
        "package_signatures",
        "cloud_audit_logs",
    }

    assert expected_tables.issubset(set(CloudBase.metadata.tables))


def test_cloud_database_can_initialize_and_persist_license_and_package_signature() -> None:
    engine, session_factory = create_cloud_session_factory()
    initialize_cloud_database(engine)

    assert {"licenses", "package_signatures"}.issubset(set(inspect(engine).get_table_names()))

    with session_factory() as session:
        license_record = License(
            license_id="lic_001",
            customer_id="cust_001",
            partner_id="partner_001",
            license_key_hash="hash",
            max_assets=500,
            enabled_features=["collection"],
            allowed_modes=["playbook"],
            status="active",
            expires_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        )
        package_signature = PackageSignature(
            package_id="pkg_001",
            package_type="playbook",
            version="0.1.0",
            signature="dev-release-signature",
        )
        session.add_all([license_record, package_signature])
        session.commit()

    with session_factory() as session:
        assert session.scalar(select(License.max_assets).where(License.license_id == "lic_001")) == 500
        assert session.scalar(select(PackageSignature.package_type).where(PackageSignature.package_id == "pkg_001")) == "playbook"
