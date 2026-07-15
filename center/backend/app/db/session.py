from __future__ import annotations

import os
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from center.backend.app.models import (
    ACTIVE_COLLECTION_RUN_INDEX_NAME,
    ACTIVE_COLLECTION_RUN_INDEX_PREDICATE,
    Base,
)


class CollectionRunActiveConflictMigrationError(RuntimeError):
    pass


def database_url_from_env(default: str = "sqlite+pysqlite:///./smartops-center.db") -> str:
    return os.getenv("DATABASE_URL", default)


def create_engine_for_url(database_url: str | None = None) -> Engine:
    url = database_url or database_url_from_env()
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    return create_engine(url, connect_args=connect_args, future=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def create_sqlite_memory_session_factory() -> tuple[Engine, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    return engine, create_session_factory(engine)


def initialize_database(engine: Engine) -> None:
    Base.metadata.create_all(bind=engine)
    _apply_lightweight_migrations(engine)
    _ensure_collection_run_active_unique_index(engine)


def _apply_lightweight_migrations(engine: Engine) -> None:
    inspector = inspect(engine)
    if "users" in inspector.get_table_names():
        user_columns = {column["name"] for column in inspector.get_columns("users")}
        if "role" not in user_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE users ADD COLUMN role VARCHAR(32) NOT NULL DEFAULT 'system_admin'"))

    if "assets" not in inspector.get_table_names():
        return
    asset_columns = {column["name"] for column in inspector.get_columns("assets")}
    if "credential_id" not in asset_columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE assets ADD COLUMN credential_id VARCHAR(64)"))
    if "ssh_port" not in asset_columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE assets ADD COLUMN ssh_port INTEGER NOT NULL DEFAULT 22"))

    if "approval_requests" not in inspector.get_table_names():
        return
    approval_columns = {column["name"] for column in inspector.get_columns("approval_requests")}
    if "params" not in approval_columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE approval_requests ADD COLUMN params JSON DEFAULT '{}'"))

    if "action_runs" not in inspector.get_table_names():
        return
    action_run_columns = {column["name"] for column in inspector.get_columns("action_runs")}
    if "verification_result" not in action_run_columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE action_runs ADD COLUMN verification_result JSON DEFAULT '{}'"))

    if "license_status" not in inspector.get_table_names():
        return
    license_columns = {column["name"] for column in inspector.get_columns("license_status")}
    if "encrypted_license_token" not in license_columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE license_status ADD COLUMN encrypted_license_token TEXT"))

    if "im_channels" not in inspector.get_table_names():
        return
    im_channel_columns = {column["name"] for column in inspector.get_columns("im_channels")}
    if "signing_secret_encrypted" not in im_channel_columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE im_channels ADD COLUMN signing_secret_encrypted TEXT"))

    if "collection_jobs" in inspector.get_table_names():
        collection_job_columns = {column["name"] for column in inspector.get_columns("collection_jobs")}
        if "timezone" not in collection_job_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE collection_jobs ADD COLUMN timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Shanghai'"))
        if "next_run_at" not in collection_job_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(f"ALTER TABLE collection_jobs ADD COLUMN next_run_at {_timestamp_column_type(engine.dialect.name)}")
                )
        if "last_run_at" not in collection_job_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(f"ALTER TABLE collection_jobs ADD COLUMN last_run_at {_timestamp_column_type(engine.dialect.name)}")
                )

    if "collection_runs" in inspector.get_table_names():
        collection_run_columns = {column["name"] for column in inspector.get_columns("collection_runs")}
        if "trigger_source" not in collection_run_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE collection_runs ADD COLUMN trigger_source VARCHAR(32) NOT NULL DEFAULT 'manual'"))
        if "total_assets" not in collection_run_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE collection_runs ADD COLUMN total_assets INTEGER NOT NULL DEFAULT 0"))
        if "success_assets" not in collection_run_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE collection_runs ADD COLUMN success_assets INTEGER NOT NULL DEFAULT 0"))
        if "failed_assets" not in collection_run_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE collection_runs ADD COLUMN failed_assets INTEGER NOT NULL DEFAULT 0"))
        if "error_summary" not in collection_run_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE collection_runs ADD COLUMN error_summary TEXT"))
        if "last_enqueued_at" not in collection_run_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE collection_runs ADD COLUMN last_enqueued_at "
                        f"{_timestamp_column_type(engine.dialect.name)}"
                    )
                )
        if "heartbeat_at" not in collection_run_columns:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE collection_runs ADD COLUMN heartbeat_at "
                        f"{_timestamp_column_type(engine.dialect.name)}"
                    )
                )
        if "lease_token" not in collection_run_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE collection_runs ADD COLUMN lease_token VARCHAR(64)"))


def _timestamp_column_type(dialect_name: str) -> str:
    return "TIMESTAMP WITH TIME ZONE" if dialect_name == "postgresql" else "DATETIME"


def _ensure_collection_run_active_unique_index(engine: Engine) -> None:
    if "collection_runs" not in inspect(engine).get_table_names():
        return
    conflicts = _active_collection_run_conflicts(engine)
    if conflicts:
        raise CollectionRunActiveConflictMigrationError(_active_conflict_message(conflicts))

    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    f"CREATE UNIQUE INDEX IF NOT EXISTS {ACTIVE_COLLECTION_RUN_INDEX_NAME} "
                    f"ON collection_runs (job_id) WHERE {ACTIVE_COLLECTION_RUN_INDEX_PREDICATE}"
                )
            )
    except IntegrityError as exc:
        conflicts = _active_collection_run_conflicts(engine)
        if conflicts:
            raise CollectionRunActiveConflictMigrationError(_active_conflict_message(conflicts)) from exc
        raise


def _active_collection_run_conflicts(engine: Engine) -> list[tuple[str, int]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT job_id, COUNT(*) AS active_count "
                "FROM collection_runs "
                f"WHERE {ACTIVE_COLLECTION_RUN_INDEX_PREDICATE} "
                "GROUP BY job_id HAVING COUNT(*) > 1 ORDER BY job_id"
            )
        )
        return [(str(row.job_id), int(row.active_count)) for row in rows]


def _active_conflict_message(conflicts: list[tuple[str, int]]) -> str:
    details = ", ".join(f"{job_id} ({count} active runs)" for job_id, count in conflicts)
    return f"cannot create {ACTIVE_COLLECTION_RUN_INDEX_NAME}; resolve existing conflicts: {details}"


engine = create_engine_for_url()
SessionLocal = create_session_factory(engine)


def get_session() -> Iterator[Session]:
    initialize_database(engine)
    with SessionLocal() as session:
        yield session
