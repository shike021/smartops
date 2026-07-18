from __future__ import annotations

import os
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from cloud.backend.app.models import Base


def database_url_from_env(default: str = "sqlite+pysqlite:///./smartops-cloud.db") -> str:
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
    if engine.dialect.name != "sqlite":
        raise ValueError("initialize_database is a SQLite test helper; use Alembic for production databases")
    Base.metadata.create_all(bind=engine)


engine = create_engine_for_url()
SessionLocal = create_session_factory(engine)


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session
