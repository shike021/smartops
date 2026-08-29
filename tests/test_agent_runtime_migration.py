from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect


ROOT = Path(__file__).resolve().parents[1]
RUNTIME_TABLES = {
    "agent_sessions",
    "agent_tasks",
    "agent_steps",
    "agent_events",
    "agent_tool_calls",
}


def _config(database_url: str) -> Config:
    config = Config(str(ROOT / "center/backend/alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "center/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_agent_runtime_migration_creates_tables_indexes_and_foreign_keys(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'agent-runtime.db'}"
    config = _config(database_url)
    command.upgrade(config, "head")

    engine = create_engine(database_url)
    inspector = inspect(engine)
    assert RUNTIME_TABLES.issubset(inspector.get_table_names())

    scripts = ScriptDirectory.from_config(config)
    foundation_revision = scripts.get_revision("f2b7c3a9d104")
    assert foundation_revision is not None
    assert foundation_revision.down_revision == "d6f4b2a9c803"
    assert scripts.get_current_head() == "4f2a8c6d1b90"

    task_indexes = {index["name"] for index in inspector.get_indexes("agent_tasks")}
    assert "ix_agent_tasks_dispatch" in task_indexes
    task_unique_constraints = {item["name"] for item in inspector.get_unique_constraints("agent_tasks")}
    assert "uq_agent_tasks_task_session" in task_unique_constraints
    session_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("agent_sessions")}
    assert "substr(session_id, 1, 4)" in session_checks["ck_agent_sessions_id_prefix"].lower()
    task_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("agent_tasks")}
    assert "substr(task_id, 1, 7)" in task_checks["ck_agent_tasks_id_prefix"].lower()
    step_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("agent_steps")}
    assert "substr(step_id, 1, 7)" in step_checks["ck_agent_steps_id_prefix"].lower()
    event_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("agent_events")}
    assert "substr(event_id, 1, 6)" in event_checks["ck_agent_events_id_prefix"].lower()
    tool_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("agent_tool_calls")}
    assert "substr(tool_call_id, 1, 5)" in tool_checks["ck_agent_tool_calls_id_prefix"].lower()
    tool_indexes = {index["name"] for index in inspector.get_indexes("agent_tool_calls")}
    assert "uq_agent_tool_calls_idempotency_key" in tool_indexes
    event_unique_constraints = {item["name"] for item in inspector.get_unique_constraints("agent_events")}
    assert "uq_agent_events_session_sequence" in event_unique_constraints

    task_foreign_keys = inspector.get_foreign_keys("agent_tasks")
    assert any(item["referred_table"] == "agent_sessions" for item in task_foreign_keys)
    step_foreign_keys = inspector.get_foreign_keys("agent_steps")
    assert any(
        item["referred_table"] == "agent_tasks" and item["constrained_columns"] == ["task_id", "session_id"]
        for item in step_foreign_keys
    )
    tool_call_foreign_keys = inspector.get_foreign_keys("agent_tool_calls")
    assert any(item["referred_table"] == "agent_steps" for item in tool_call_foreign_keys)


def test_agent_runtime_migration_downgrades_cleanly(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'agent-runtime-downgrade.db'}"
    config = _config(database_url)
    command.upgrade(config, "head")
    command.downgrade(config, "d6f4b2a9c803")

    assert RUNTIME_TABLES.isdisjoint(inspect(create_engine(database_url)).get_table_names())
