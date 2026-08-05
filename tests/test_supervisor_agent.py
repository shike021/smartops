from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from center.backend.app.agents.contracts import AgentEventEnvelope, new_agent_id
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.supervisor import (
    SupervisorAgent,
    SupervisorTransitionError,
)
from center.backend.app.models import (
    AgentSession,
    AgentSupervisorState,
    AgentTask,
    ApprovalRequest,
    Asset,
    Base,
    Incident,
)


@pytest.fixture
def session() -> Session:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as database_session:
        database_session.add(
            Asset(
                asset_id="asset_web",
                hostname="web-01",
                ip="10.0.0.10",
                ssh_port=22,
                asset_type="nginx",
                os_type="linux",
                tags=[],
            )
        )
        database_session.add(
            Incident(
                incident_id="inc_sup",
                title="Nginx 配置检测失败",
                severity="high",
                status="open",
                asset_ids=["asset_web"],
                evidence={"event_ids": ["evt_1"]},
                evidence_revision=3,
            )
        )
        database_session.commit()
        yield database_session


def _runtime_session(session: Session, *, evidence_revision: int = 3) -> AgentSession:
    repository = AgentRuntimeRepository(session)
    runtime_session = repository.create_session(
        kind="incident_diagnosis",
        goal="诊断事件 inc_sup",
        trigger_source="incident",
        incident_id="inc_sup",
        asset_ids=["asset_web"],
        evidence_revision=evidence_revision,
        runtime_mode="diagnosis",
    )
    repository.update_session_status(
        runtime_session.session_id,
        "running",
        expected_version=runtime_session.version,
    )
    return runtime_session


def _append_event(
    session: Session,
    session_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> str:
    producer = {
        "detection.completed": "detection",
        "diagnosis.completed": "diagnosis",
        "diagnosis.observation_requested": "diagnosis",
        "diagnosis.blocked": "diagnosis",
        "diagnosis.stale": "diagnosis",
        "observation.completed": "observation",
        "observation.failed": "observation",
    }[event_type]
    envelope = AgentEventEnvelope(
        event_id=new_agent_id("agevt_"),
        session_id=session_id,
        event_type=event_type,
        producer=producer,
        correlation_id="inc_sup",
        payload=payload,
    )
    AgentRuntimeRepository(session).append_event(envelope)
    return envelope.event_id


def _run_supervisor(
    session: Session,
    event_id: str,
    *,
    session_id: str,
    diagnosis_available: Any = None,
) -> dict[str, Any]:
    repository = AgentRuntimeRepository(session)
    task = repository.enqueue_task(
        session_id,
        "supervisor",
        "推进诊断流程",
        {"event_id": event_id},
        f"supervisor:{session_id}:event:{event_id}",
    )
    claimed = repository.claim_task(task.task_id)
    assert claimed is not None
    return dict(SupervisorAgent(session, diagnosis_available=diagnosis_available).run(claimed).output_summary)


def _seed_state(
    session: Session,
    session_id: str,
    *,
    stage: str,
    diagnosis_round: int,
) -> AgentSupervisorState:
    state = session.get(AgentSupervisorState, session_id)
    if state is None:
        state = AgentSupervisorState(
            session_id=session_id,
            workflow_kind="incident_diagnosis",
            stage=stage,
            diagnosis_round=diagnosis_round,
            max_diagnosis_rounds=2,
            last_consumed_event_sequence=0,
            version=1,
        )
        session.add(state)
        session.commit()
        session.refresh(state)
        return state
    state.stage = stage
    state.diagnosis_round = diagnosis_round
    session.commit()
    session.refresh(state)
    return state


def _diagnosis_event_payload(
    *,
    outcome: str,
    needs_action: bool = False,
    diagnosis_round: int = 0,
    requested_observation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "incident_id": "inc_sup",
        "outcome": outcome,
        "needs_action": needs_action,
        "diagnosis_round": diagnosis_round,
        "evidence_revision": 3,
        "is_final": True,
    }
    if requested_observation is not None:
        payload["requested_observation"] = requested_observation
    return payload


def _detection_payload() -> dict[str, Any]:
    return {
        "incident_id": "inc_sup",
        "evidence_revision": 3,
        "severity": "high",
        "outcome": "created",
    }


def _observation_payload() -> dict[str, Any]:
    return {
        "run_id": "run_1",
        "asset_results": [
            {
                "asset_id": "asset_web",
                "status": "success",
                "event_count": 3,
                "command_count": 2,
                "failed_command_count": 0,
            }
        ],
        "completeness": "complete",
        "evidence_refs": ["evt_sup_1", "evt_sup_2"],
        "collected_at": "2026-08-04T10:00:00+08:00",
    }


def test_detection_completed_creates_first_diagnosis_round(session: Session) -> None:
    runtime_session = _runtime_session(session)
    event_id = _append_event(session, runtime_session.session_id, "detection.completed", _detection_payload())

    output = _run_supervisor(session, event_id, session_id=runtime_session.session_id)

    assert output["stage"] == "diagnosing"
    assert output["diagnosis_round"] == 0
    assert output["child_agent"] == "diagnosis"
    diagnosis_task = session.scalar(select(AgentTask).where(AgentTask.agent_type == "diagnosis"))
    assert diagnosis_task is not None
    assert diagnosis_task.idempotency_key == (
        f"session:{runtime_session.session_id}:incident:inc_sup:revision:3:diagnosis:0"
    )
    assert diagnosis_task.input_refs == {
        "incident_id": "inc_sup",
        "evidence_revision": 3,
        "diagnosis_round": 0,
    }
    state = session.get(AgentSupervisorState, runtime_session.session_id)
    assert state is not None
    assert state.stage == "diagnosing"
    assert state.pending_task_id == diagnosis_task.task_id
    assert state.last_consumed_event_sequence == 1


def test_final_actionable_moves_to_awaiting_operator(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id, stage="diagnosing", diagnosis_round=0)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "diagnosis.completed",
        _diagnosis_event_payload(outcome="final_actionable", needs_action=True, diagnosis_round=0),
    )

    output = _run_supervisor(session, event_id, session_id=runtime_session.session_id)

    assert output["stage"] == "awaiting_operator"
    assert output["child_agent"] is None
    state = session.get(AgentSupervisorState, runtime_session.session_id)
    assert state.stage == "awaiting_operator"


def test_final_no_action_moves_to_completed_no_action(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id, stage="diagnosing", diagnosis_round=0)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "diagnosis.completed",
        _diagnosis_event_payload(outcome="final_no_action", needs_action=False, diagnosis_round=0),
    )

    output = _run_supervisor(session, event_id, session_id=runtime_session.session_id)

    assert output["stage"] == "completed_no_action"
    child_count = session.scalar(
        select(func.count()).select_from(AgentTask).where(AgentTask.agent_type != "supervisor")
    )
    assert child_count == 0


def test_observation_request_creates_observation_task(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id, stage="diagnosing", diagnosis_round=0)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "diagnosis.observation_requested",
        _diagnosis_event_payload(
            outcome="observation_requested",
            needs_action=False,
            diagnosis_round=0,
            requested_observation={"template_id": "nginx_basic_collect", "asset_ids": ["asset_web"]},
        ),
    )

    output = _run_supervisor(session, event_id, session_id=runtime_session.session_id)

    assert output["stage"] == "observing"
    assert output["child_agent"] == "observation"
    observation_task = session.scalar(select(AgentTask).where(AgentTask.agent_type == "observation"))
    assert observation_task is not None
    assert observation_task.idempotency_key == (
        f"session:{runtime_session.session_id}:incident:inc_sup:revision:3:observation:1"
    )
    assert observation_task.input_refs == {
        "asset_ids": ["asset_web"],
        "template_id": "nginx_basic_collect",
        "purpose": "diagnosis_followup",
        "requested_checks": [],
    }
    state = session.get(AgentSupervisorState, runtime_session.session_id)
    assert state.stage == "observing"
    assert state.pending_task_id == observation_task.task_id


def test_third_observation_request_becomes_evidence_insufficient(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id, stage="diagnosing", diagnosis_round=2)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "diagnosis.observation_requested",
        _diagnosis_event_payload(
            outcome="observation_requested",
            needs_action=False,
            diagnosis_round=2,
            requested_observation={"template_id": "nginx_basic_collect", "asset_ids": ["asset_web"]},
        ),
    )

    output = _run_supervisor(session, event_id, session_id=runtime_session.session_id)

    assert output["stage"] == "blocked"
    assert output["child_agent"] is None
    child_count = session.scalar(
        select(func.count()).select_from(AgentTask).where(AgentTask.agent_type != "supervisor")
    )
    assert child_count == 0
    state = session.get(AgentSupervisorState, runtime_session.session_id)
    assert state.stage == "blocked"


def test_observation_completion_creates_next_diagnosis_round(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id, stage="observing", diagnosis_round=0)
    event_id = _append_event(session, runtime_session.session_id, "observation.completed", _observation_payload())

    output = _run_supervisor(session, event_id, session_id=runtime_session.session_id)

    assert output["stage"] == "diagnosing"
    assert output["diagnosis_round"] == 1
    assert output["child_agent"] == "diagnosis"
    diagnosis_task = session.scalar(select(AgentTask).where(AgentTask.agent_type == "diagnosis"))
    assert diagnosis_task is not None
    assert diagnosis_task.idempotency_key == (
        f"session:{runtime_session.session_id}:incident:inc_sup:revision:3:diagnosis:1"
    )
    assert diagnosis_task.input_refs["prior_observation_event_id"] == event_id


def test_observation_failure_also_feeds_next_diagnosis_round(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id, stage="observing", diagnosis_round=1)
    failed = {**_observation_payload(), "completeness": "failed"}
    event_id = _append_event(session, runtime_session.session_id, "observation.failed", failed)

    output = _run_supervisor(session, event_id, session_id=runtime_session.session_id)

    assert output["stage"] == "diagnosing"
    assert output["diagnosis_round"] == 2
    diagnosis_task = session.scalar(select(AgentTask).where(AgentTask.agent_type == "diagnosis"))
    assert diagnosis_task is not None
    assert diagnosis_task.idempotency_key == (
        f"session:{runtime_session.session_id}:incident:inc_sup:revision:3:diagnosis:2"
    )


def test_duplicate_event_is_idempotent(session: Session) -> None:
    runtime_session = _runtime_session(session)
    event_id = _append_event(session, runtime_session.session_id, "detection.completed", _detection_payload())
    first = _run_supervisor(session, event_id, session_id=runtime_session.session_id)
    assert first["stage"] == "diagnosing"

    # A second consumer advancing the same event must be a no-op.
    from center.backend.app.agents.supervisor_repository import SupervisorStateRepository

    session.expire_all()
    second = SupervisorStateRepository(session).consume_event(event_id)
    assert second.stage == "diagnosing"
    assert second.child_task_id == first["child_task_id"]
    child_count = session.scalar(
        select(func.count()).select_from(AgentTask).where(AgentTask.agent_type != "supervisor")
    )
    assert child_count == 1
    assert session.scalar(select(func.count()).select_from(AgentTask).where(AgentTask.agent_type == "diagnosis")) == 1


def test_repeated_consume_after_reload_does_not_duplicate_child(session: Session) -> None:
    runtime_session = _runtime_session(session)
    event_id = _append_event(session, runtime_session.session_id, "detection.completed", _detection_payload())
    _run_supervisor(session, event_id, session_id=runtime_session.session_id)

    # A fresh session simulates the second worker observing already-committed state.
    session.expire_all()
    state = session.get(AgentSupervisorState, runtime_session.session_id)
    assert state is not None and state.stage == "diagnosing"
    child_count = session.scalar(
        select(func.count()).select_from(AgentTask).where(AgentTask.agent_type != "supervisor")
    )
    assert child_count == 1


def test_supervisor_never_creates_approval_or_execution_tasks(session: Session) -> None:
    runtime_session = _runtime_session(session)
    event_id = _append_event(session, runtime_session.session_id, "detection.completed", _detection_payload())
    _run_supervisor(session, event_id, session_id=runtime_session.session_id)
    _seed_state(session, runtime_session.session_id, stage="diagnosing", diagnosis_round=0)
    obs_event = _append_event(
        session,
        runtime_session.session_id,
        "diagnosis.observation_requested",
        _diagnosis_event_payload(
            outcome="observation_requested",
            needs_action=False,
            diagnosis_round=0,
            requested_observation={"template_id": "nginx_basic_collect", "asset_ids": ["asset_web"]},
        ),
    )
    _run_supervisor(session, obs_event, session_id=runtime_session.session_id)
    _seed_state(session, runtime_session.session_id, stage="observing", diagnosis_round=0)
    completed = _append_event(session, runtime_session.session_id, "observation.completed", _observation_payload())
    _run_supervisor(session, completed, session_id=runtime_session.session_id)

    agent_types = set(session.scalars(select(AgentTask.agent_type)))
    assert agent_types <= {"supervisor", "diagnosis", "observation"}
    assert session.scalar(select(func.count()).select_from(ApprovalRequest)) == 0


def test_diagnosis_available_false_maps_to_blocked(session: Session) -> None:
    runtime_session = _runtime_session(session)
    event_id = _append_event(session, runtime_session.session_id, "detection.completed", _detection_payload())

    output = _run_supervisor(
        session,
        event_id,
        session_id=runtime_session.session_id,
        diagnosis_available=lambda: False,
    )

    assert output["stage"] == "blocked"
    assert output["child_agent"] is None
    child_count = session.scalar(
        select(func.count()).select_from(AgentTask).where(AgentTask.agent_type != "supervisor")
    )
    assert child_count == 0


def test_concurrent_consume_only_one_worker_advances_state() -> None:
    from center.backend.app.agents.supervisor_repository import SupervisorStateRepository

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as seed:
        seed.add(
            Asset(
                asset_id="asset_web",
                hostname="web-01",
                ip="10.0.0.10",
                ssh_port=22,
                asset_type="nginx",
                os_type="linux",
                tags=[],
            )
        )
        seed.add(
            Incident(
                incident_id="inc_sup",
                title="Nginx 配置检测失败",
                severity="high",
                status="open",
                asset_ids=["asset_web"],
                evidence={"event_ids": ["evt_1"]},
                evidence_revision=3,
            )
        )
        seed.commit()
    first = Session(engine)
    second = Session(engine)
    try:
        runtime_session = _runtime_session(first)
        event_id = _append_event(first, runtime_session.session_id, "detection.completed", _detection_payload())
        # Both workers observe the same starting version.
        first.expire_all()
        second.expire_all()
        t1 = SupervisorStateRepository(first).consume_event(event_id)
        t2 = SupervisorStateRepository(second).consume_event(event_id)
        assert t1.stage == "diagnosing"
        assert t2.stage == "diagnosing"
        state = first.get(AgentSupervisorState, runtime_session.session_id)
        assert state is not None
        assert state.last_consumed_event_sequence == 1
        child_count = first.scalar(
            select(func.count()).select_from(AgentTask).where(AgentTask.agent_type == "diagnosis")
        )
        assert child_count == 1
    finally:
        first.close()
        second.close()


def test_supervisor_rejects_observation_outside_incident_scope(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id, stage="diagnosing", diagnosis_round=0)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "diagnosis.observation_requested",
        _diagnosis_event_payload(
            outcome="observation_requested",
            needs_action=False,
            diagnosis_round=0,
            requested_observation={"template_id": "nginx_basic_collect", "asset_ids": ["asset_other"]},
        ),
    )

    with pytest.raises(SupervisorTransitionError):
        _run_supervisor(session, event_id, session_id=runtime_session.session_id)


def test_supervisor_rejects_unregistered_observation_template(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id, stage="diagnosing", diagnosis_round=0)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "diagnosis.observation_requested",
        _diagnosis_event_payload(
            outcome="observation_requested",
            needs_action=False,
            diagnosis_round=0,
            requested_observation={"template_id": "invented_template", "asset_ids": ["asset_web"]},
        ),
    )

    with pytest.raises(SupervisorTransitionError):
        _run_supervisor(session, event_id, session_id=runtime_session.session_id)


def test_supervisor_rejects_event_invalid_for_stage(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id, stage="detected", diagnosis_round=0)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "diagnosis.completed",
        _diagnosis_event_payload(outcome="final_no_action", needs_action=False, diagnosis_round=0),
    )

    with pytest.raises(SupervisorTransitionError):
        _run_supervisor(session, event_id, session_id=runtime_session.session_id)


def test_diagnosis_idempotency_key_is_session_scoped(session: Session) -> None:
    runtime_a = _runtime_session(session)
    runtime_b = _runtime_session(session)
    # A manually woken diagnosis in session A uses the unscoped legacy key.
    manual_task = AgentRuntimeRepository(session).enqueue_task(
        runtime_a.session_id,
        "diagnosis",
        "手动诊断",
        {"incident_id": "inc_sup", "evidence_revision": 3, "diagnosis_round": 0},
        "incident:inc_sup:revision:3:diagnosis:0",
    )
    event_id = _append_event(
        session,
        runtime_b.session_id,
        "detection.completed",
        _detection_payload(),
    )

    output = _run_supervisor(session, event_id, session_id=runtime_b.session_id)

    assert output["stage"] == "diagnosing"
    diagnosis_tasks = list(
        session.scalars(select(AgentTask).where(AgentTask.agent_type == "diagnosis"))
    )
    assert len(diagnosis_tasks) == 2
    supervisor_diag = next(
        task for task in diagnosis_tasks if task.session_id == runtime_b.session_id
    )
    assert supervisor_diag.idempotency_key == (
        f"session:{runtime_b.session_id}:incident:inc_sup:revision:3:diagnosis:0"
    )
    assert manual_task.task_id != supervisor_diag.task_id


def test_new_evidence_revision_resets_in_flight_workflow(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id, stage="awaiting_operator", diagnosis_round=0)
    # Detection binds the new revision onto the session before routing.
    runtime_session.evidence_revision = 4
    session.commit()
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "detection.completed",
        {
            "incident_id": "inc_sup",
            "evidence_revision": 4,
            "severity": "critical",
            "outcome": "updated",
        },
    )

    output = _run_supervisor(session, event_id, session_id=runtime_session.session_id)

    assert output["stage"] == "diagnosing"
    assert output["diagnosis_round"] == 0
    diagnosis_task = session.scalar(select(AgentTask).where(AgentTask.agent_type == "diagnosis"))
    assert diagnosis_task is not None
    assert diagnosis_task.idempotency_key == (
        f"session:{runtime_session.session_id}:incident:inc_sup:revision:4:diagnosis:0"
    )


def test_evidence_reset_cancels_pending_observation_and_tolerates_stale_result(session: Session) -> None:
    runtime_session = _runtime_session(session)
    state = _seed_state(session, runtime_session.session_id, stage="observing", diagnosis_round=0)
    repository = AgentRuntimeRepository(session)
    pending = repository.enqueue_task(
        runtime_session.session_id,
        "observation",
        "补充观测 inc_sup",
        {
            "asset_ids": ["asset_web"],
            "template_id": "nginx_basic_collect",
            "purpose": "diagnosis_followup",
        },
        f"session:{runtime_session.session_id}:incident:inc_sup:revision:2:observation:1",
    )
    state.pending_task_id = pending.task_id
    session.commit()
    runtime_session.evidence_revision = 4
    session.commit()

    reset_event = _append_event(
        session,
        runtime_session.session_id,
        "detection.completed",
        {
            "incident_id": "inc_sup",
            "evidence_revision": 4,
            "severity": "critical",
            "outcome": "updated",
        },
    )
    reset = _run_supervisor(session, reset_event, session_id=runtime_session.session_id)

    assert reset["stage"] == "diagnosing"
    assert reset["diagnosis_round"] == 0
    assert session.get(AgentTask, pending.task_id).status == "cancelled"

    # A late observation result from the superseded round is a no-op.
    stale_event = _append_event(session, runtime_session.session_id, "observation.completed", _observation_payload())
    stale = _run_supervisor(session, stale_event, session_id=runtime_session.session_id)

    assert stale["stage"] == "diagnosing"
    assert stale["diagnosis_round"] == 0
    assert session.get(AgentTask, pending.task_id).status == "cancelled"


def test_supervisor_publishes_transitioned_event(session: Session) -> None:
    runtime_session = _runtime_session(session)
    event_id = _append_event(session, runtime_session.session_id, "detection.completed", _detection_payload())
    _run_supervisor(session, event_id, session_id=runtime_session.session_id)

    from center.backend.app.models import AgentEvent

    events = list(
        session.scalars(select(AgentEvent).where(AgentEvent.producer == "supervisor"))
    )
    assert len(events) == 1
    assert events[0].event_type == "supervisor.transitioned"
    assert events[0].payload["stage"] == "diagnosing"
    assert events[0].payload["child_agent"] == "diagnosis"
    assert events[0].causation_id == event_id
