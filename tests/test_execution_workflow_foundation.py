from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import StatementError

from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.db.session import (
    create_sqlite_memory_session_factory,
    initialize_database,
)
from center.backend.app.models import (
    AgentCodexRun,
    AgentEvent,
    ExecutionGrant,
    ExecutionPlanSnapshot,
    ExecutionTask,
    RiskAssessment,
    User,
)
from center.backend.app.services.execution_workflow import (
    ExecutionWorkflowConflict,
    ExecutionWorkflowRepository,
)


ROOT = Path(__file__).resolve().parents[1]
NEW_TABLES = {
    "execution_plan_snapshots",
    "risk_assessments",
    "execution_grants",
    "agent_codex_runs",
}


def _config(database_url: str) -> Config:
    config = Config(str(ROOT / "center/backend/alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "center/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _seed_task():
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        user = User(
            username="planner",
            password_hash="not-a-secret-hash",
            role="system_admin",
            is_active=True,
        )
        session.add(user)
        session.commit()
        runtime_session = AgentRuntimeRepository(session).create_session(
            kind="operator_execution",
            goal="检查目标资产磁盘使用量",
            trigger_source="console",
            asset_ids=["asset_000001"],
            runtime_mode="active",
            actor_user_id=user.id,
        )
        task = ExecutionTask(
            execution_task_id="optask_foundation",
            idempotency_key="foundation-task-001",
            description="检查目标资产磁盘使用量",
            status="planning",
            current_phase="planning",
            requested_by_user_id=user.id,
            agent_session_id=runtime_session.session_id,
            version=1,
            last_event_sequence=0,
        )
        session.add(task)
        session.commit()
    return engine, session_factory


def _create_plan(repository: ExecutionWorkflowRepository, *, expected_version: int, context_hash: str):
    return repository.create_plan(
        "optask_foundation",
        expected_task_version=expected_version,
        context_hash=context_hash,
        objective="读取并汇总文件系统使用率",
        asset_ids=["asset_000001"],
        steps=[{"index": 1, "summary": "读取文件系统使用率", "tool": "smartops.shell.readonly.v1"}],
        tool_intents=[{"tool": "smartops.shell.readonly.v1", "risk": "R0"}],
        command_scope={"executables": ["df"], "arguments": ["-h"]},
        required_privilege="user",
        expected_results=["返回各文件系统容量和使用率"],
        verification_rules=[{"type": "exit_code", "equals": 0}],
        stop_conditions=["工具返回非零退出码"],
        evidence_revision=1,
    )


def test_plan_snapshot_is_immutable_idempotent_and_updates_task_with_cas() -> None:
    _, session_factory = _seed_task()
    with session_factory() as session:
        repository = ExecutionWorkflowRepository(session)
        plan, created = _create_plan(repository, expected_version=1, context_hash="a" * 64)

        assert created is True
        assert plan.plan_version == 1
        assert plan.plan_hash
        persisted = session.get(ExecutionTask, "optask_foundation")
        assert persisted is not None
        assert persisted.active_plan_id == plan.plan_id
        assert persisted.version == 2
        assert persisted.current_phase == "risk"
        assert persisted.status == "planned"

        replay, replay_created = _create_plan(
            repository,
            expected_version=2,
            context_hash="a" * 64,
        )
        assert replay_created is False
        assert replay.plan_id == plan.plan_id

        with pytest.raises(ExecutionWorkflowConflict, match="version"):
            _create_plan(repository, expected_version=1, context_hash="b" * 64)


def test_execution_task_events_are_strictly_ordered_and_secret_safe() -> None:
    _, session_factory = _seed_task()
    with session_factory() as session:
        repository = ExecutionWorkflowRepository(session)
        first = repository.append_event(
            "optask_foundation",
            producer="supervisor",
            event_type="planning.started",
            payload={"phase": "planning"},
            correlation_id="optask_foundation",
        )
        second = repository.append_event(
            "optask_foundation",
            producer="supervisor",
            event_type="planning.completed",
            payload={"plan_version": 1},
            correlation_id="optask_foundation",
            causation_id=first.event_id,
        )

        assert (first.sequence, second.sequence) == (1, 2)
        task = session.get(ExecutionTask, "optask_foundation")
        assert task is not None and task.last_event_sequence == 2
        assert session.query(AgentEvent).count() == 2

        with pytest.raises(ValueError, match="secret-like field"):
            repository.append_event(
                "optask_foundation",
                producer="supervisor",
                event_type="planning.failed",
                payload={"api_key": "must-never-be-stored"},
                correlation_id="optask_foundation",
            )


def test_codex_run_reuse_requires_the_same_phase_and_context_hash() -> None:
    _, session_factory = _seed_task()
    with session_factory() as session:
        repository = ExecutionWorkflowRepository(session)
        run, created = repository.start_codex_run(
            "optask_foundation",
            phase="planning",
            model_alias="smartops-default",
            context_hash="c" * 64,
        )
        replay, replay_created = repository.start_codex_run(
            "optask_foundation",
            phase="planning",
            model_alias="smartops-default",
            context_hash="c" * 64,
        )

        assert created is True
        assert replay_created is False
        assert replay.codex_run_id == run.codex_run_id
        assert session.query(AgentCodexRun).count() == 1


def test_workflow_models_reject_secret_bearing_runtime_json() -> None:
    _, session_factory = _seed_task()
    with session_factory() as session:
        session.add(
            ExecutionGrant(
                grant_id="grant_secret_probe",
                execution_task_id="optask_foundation",
                plan_id="plan_missing",
                plan_hash="d" * 64,
                asset_ids=["asset_000001"],
                allowed_tools=[{"tool": "smartops.shell.approved.v1", "token": "forbidden"}],
                allowed_commands=[],
                allowed_paths=[],
                allowed_network_targets=[],
                max_privilege="user",
                max_tool_calls=1,
                timeout_seconds=30,
                issued_by="policy",
                grant_hash="e" * 64,
                status="active",
            )
        )
        with pytest.raises(StatementError, match="secret-like field"):
            session.commit()


def test_execution_workflow_migration_creates_tables_links_and_single_head(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'execution-workflow.db'}"
    config = _config(database_url)
    command.upgrade(config, "head")

    inspector = inspect(create_engine(database_url))
    assert NEW_TABLES.issubset(inspector.get_table_names())
    assert {
        "requested_by_user_id",
        "current_phase",
        "active_plan_id",
        "version",
        "last_event_sequence",
        "failure_category",
    }.issubset({item["name"] for item in inspector.get_columns("execution_tasks")})
    assert {
        "plan_id",
        "plan_hash",
        "policy_version",
        "policy_hash",
        "decided_by_user_id",
    }.issubset({item["name"] for item in inspector.get_columns("approval_requests")})
    assert {
        "session_id",
        "plan_id",
        "grant_id",
        "agent_task_id",
        "result_summary",
        "output_redacted",
    }.issubset({item["name"] for item in inspector.get_columns("action_runs")})
    assert {"max_tool_calls", "tool_call_count"}.issubset(
        {item["name"] for item in inspector.get_columns("execution_grants")}
    )

    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_current_head() == "b8e2d4f6a901"
    assert len(scripts.get_heads()) == 1

    assert ExecutionPlanSnapshot.__tablename__ in inspector.get_table_names()
    assert RiskAssessment.__tablename__ in inspector.get_table_names()
