from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


ROOT = Path(__file__).resolve().parents[1]


def _config(database_url: str) -> Config:
    config = Config(str(ROOT / "center/backend/alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "center/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_risk_policy_migration_creates_versioned_policy_table(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'risk-policy.db'}"
    command.upgrade(_config(database_url), "head")

    inspector = inspect(create_engine(database_url))
    assert "risk_policy_versions" in inspector.get_table_names()
    columns = {item["name"] for item in inspector.get_columns("risk_policy_versions")}
    assert {
        "policy_version",
        "version_number",
        "status",
        "document",
        "policy_hash",
        "created_by_user_id",
        "published_by_user_id",
        "published_at",
    }.issubset(columns)
    indexes = {item["name"] for item in inspector.get_indexes("risk_policy_versions")}
    assert "uq_risk_policy_versions_one_draft" in indexes
    assert "uq_risk_policy_versions_one_published" in indexes
