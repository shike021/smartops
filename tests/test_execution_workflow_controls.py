from __future__ import annotations

from center.backend.app import main as center_main
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import ActionRun, ExecutionTask


def test_cancelled_task_prevents_already_queued_action_from_executing() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with factory() as session:
        _seed_task_action(session, action_status="queued")

        result = center_main.cancel_execution_task("optask_cancel", session=session)

        assert result["status"] == "cancelled"
        assert session.get(ActionRun, "act_cancel").status == "cancelled"


def test_cancel_during_running_action_becomes_uncertain_instead_of_claiming_successful_cancel() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with factory() as session:
        _seed_task_action(session, action_status="running")

        result = center_main.cancel_execution_task("optask_cancel", session=session)

        assert result["status"] == "uncertain"
        action = session.get(ActionRun, "act_cancel")
        assert action.status == "uncertain"
        assert action.result_summary["error_category"] == "cancel_requested_while_running"


def _seed_task_action(session, *, action_status: str) -> None:
    runtime = AgentRuntimeRepository(session).create_session(
        kind="operator_execution",
        goal="执行任务",
        trigger_source="console",
        asset_ids=[],
        runtime_mode="active",
    )
    session.add(
        ExecutionTask(
            execution_task_id="optask_cancel",
            idempotency_key=f"cancel-{action_status}",
            description="执行任务",
            status="executing" if action_status == "running" else "execution_queued",
            current_phase="execution",
            active_plan_id="plan_cancel",
            agent_session_id=runtime.session_id,
        )
    )
    session.add(
        ActionRun(
            action_run_id="act_cancel",
            approval_request_id="apr_cancel",
            plan_id="plan_cancel",
            status=action_status,
        )
    )
    session.commit()
