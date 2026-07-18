from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text


ROOT = Path(__file__).resolve().parents[1]


def _config(database_url: str) -> Config:
    config = Config(str(ROOT / "center/backend/alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "center/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_task5_revision_follows_task4_and_backfills_only_neutral_legacy_identity(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'center-task5.db'}"
    config = _config(database_url)
    command.upgrade(config, "e1f4d2c9b705")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO system_audit_logs (event_type, payload, created_at) "
                "VALUES ('legacy_event', '{}', '2026-07-01 00:00:00')"
            )
        )

    command.upgrade(config, "head")

    scripts = ScriptDirectory.from_config(config)
    task5_revision = scripts.get_revision("f24a8c1d9e70")
    assert task5_revision is not None
    assert task5_revision.down_revision == "e1f4d2c9b705"

    audit_columns = {column["name"] for column in inspect(engine).get_columns("system_audit_logs")}
    assert {
        "actor_id",
        "actor_name",
        "actor_role",
        "source",
        "request_id",
        "action",
        "object_type",
        "object_id",
        "result",
        "risk_level",
        "source_ip",
        "summary",
    }.issubset(audit_columns)

    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT event_type, payload, actor_id, actor_name, actor_role, source, result "
                "FROM system_audit_logs WHERE event_type = 'legacy_event'"
            )
        ).mappings().one()
        assert row["event_type"] == "legacy_event"
        assert row["payload"] == "{}"
        assert row["actor_id"] is None
        assert row["actor_name"] == "系统"
        assert row["actor_role"] is None
        assert row["source"] == "legacy"
        assert row["result"] == "neutral"


def test_task5_revision_adds_reporting_timestamps_and_weekly_report_contract(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'center-task5-columns.db'}"
    config = _config(database_url)
    command.upgrade(config, "head")
    inspector = inspect(create_engine(database_url))

    expected = {
        "incidents": {"created_at", "updated_at", "resolved_at"},
        "approval_requests": {"created_at", "updated_at", "decided_at"},
        "action_runs": {"created_at", "updated_at", "started_at", "ended_at"},
        "collection_jobs": {"created_at", "updated_at"},
        "collection_runs": {"created_at", "updated_at", "started_at", "ended_at"},
        "weekly_reports": {
            "week_start",
            "week_end",
            "health_score",
            "content_markdown",
            "content_html",
            "stats",
            "generation_status",
            "generation_source",
            "created_at",
            "updated_at",
        },
    }
    for table_name, columns in expected.items():
        actual = {column["name"] for column in inspector.get_columns(table_name)}
        assert columns.issubset(actual), f"{table_name}: missing {columns - actual}"

    weekly_indexes = {index["name"]: index for index in inspector.get_indexes("weekly_reports")}
    assert bool(weekly_indexes["uq_weekly_reports_scheduled_week"]["unique"]) is True
