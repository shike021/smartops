from __future__ import annotations

import os
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, event, inspect, text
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
    return _create_configured_engine(url, connect_args=connect_args, enforce_sqlite_foreign_keys=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def create_sqlite_memory_session_factory(
    *, enforce_foreign_keys: bool = False
) -> tuple[Engine, sessionmaker[Session]]:
    """Create the legacy SQLite test helper, optionally with production FK semantics."""

    engine = _create_configured_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        enforce_sqlite_foreign_keys=enforce_foreign_keys,
    )
    return engine, create_session_factory(engine)


def _create_configured_engine(
    database_url: str,
    *,
    enforce_sqlite_foreign_keys: bool = False,
    **kwargs: object,
) -> Engine:
    engine = create_engine(database_url, future=True, **kwargs)
    if enforce_sqlite_foreign_keys and engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _enable_sqlite_foreign_keys)
    return engine


def _enable_sqlite_foreign_keys(dbapi_connection, connection_record) -> None:
    del connection_record
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def initialize_database(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        raise ValueError("initialize_database is a SQLite test helper; use Alembic for production databases")
    Base.metadata.create_all(bind=engine)
    _ensure_collection_run_active_unique_index(engine)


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
    with SessionLocal() as session:
        yield session
