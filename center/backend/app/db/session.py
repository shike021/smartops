from __future__ import annotations

import os
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from center.backend.app.models import Base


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
                connection.execute(text("ALTER TABLE collection_jobs ADD COLUMN next_run_at DATETIME"))
        if "last_run_at" not in collection_job_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE collection_jobs ADD COLUMN last_run_at DATETIME"))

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


engine = create_engine_for_url()
SessionLocal = create_session_factory(engine)


def get_session() -> Iterator[Session]:
    initialize_database(engine)
    with SessionLocal() as session:
        yield session
