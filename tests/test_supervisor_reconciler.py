from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from center.backend.app.agents.contracts import AgentEventEnvelope, new_agent_id
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.supervisor_reconciler import (
    reconcile_supervisor_events,
    route_supervisor_event,
)
from center.backend.app.models import (
    AgentEvent,
    AgentSession,
    AgentSupervisorState,
    AgentTask,
    Asset,
    Base,
    Incident,
)


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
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
                incident_id="inc_rec",
                title="Nginx 故障",
                severity="high",
                status="open",
                asset_ids=["asset_web"],
                evidence={"event_ids": ["evt_1"]},
                evidence_revision=1,
            )
        )
        database_session.commit()
        yield database_session


def _runtime_session(session: Session) -> AgentSession:
    repository = AgentRuntimeRepository(session)
    runtime_session = repository.create_session(
        kind="incident_diagnosis",
        goal="诊断事件 inc_rec",
        trigger_source="incident",
        incident_id="inc_rec",
        asset_ids=["asset_web"],
        evidence_revision=1,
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
        "observation.completed": "observation",
    }[event_type]
    envelope = AgentEventEnvelope(
        event_id=new_agent_id("agevt_"),
        session_id=session_id,
        event_type=event_type,
        producer=producer,
        correlation_id="inc_rec",
        payload=payload,
    )
    AgentRuntimeRepository(session).append_event(envelope)
    return envelope.event_id


def _seed_state(session: Session, session_id: str) -> AgentSupervisorState:
    state = AgentSupervisorState(
        session_id=session_id,
        workflow_kind="incident_diagnosis",
        stage="detected",
        diagnosis_round=0,
        max_diagnosis_rounds=2,
        last_consumed_event_sequence=0,
        version=1,
    )
    session.add(state)
    session.commit()
    session.refresh(state)
    return state


def test_reconciler_recovers_event_committed_before_supervisor_task(session: Session) -> None:
    runtime_session = _runtime_session(session)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "detection.completed",
        {
            "incident_id": "inc_rec",
            "evidence_revision": 1,
            "severity": "high",
            "outcome": "created",
        },
    )

    routed = reconcile_supervisor_events(session)

    assert routed == [event_id]
    supervisor_tasks = list(
        session.scalars(select(AgentTask).where(AgentTask.agent_type == "supervisor"))
    )
    assert len(supervisor_tasks) == 1
    assert supervisor_tasks[0].input_refs == {"event_id": event_id}


def test_reconciler_is_idempotent_across_passes(session: Session) -> None:
    runtime_session = _runtime_session(session)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "detection.completed",
        {"incident_id": "inc_rec", "evidence_revision": 1, "severity": "high", "outcome": "created"},
    )
    reconcile_supervisor_events(session)

    routed_again = reconcile_supervisor_events(session)

    assert routed_again == []
    assert session.scalar(select(func.count()).select_from(AgentTask)) == 1


def test_supervisor_generated_events_are_excluded(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id)
    AgentRuntimeRepository(session).append_event(
        AgentEventEnvelope(
            event_id=new_agent_id("agevt_"),
            session_id=runtime_session.session_id,
            event_type="supervisor.transitioned",
            producer="supervisor",
            correlation_id="inc_rec",
            payload={"source_event_id": "agevt_x", "stage": "diagnosing", "diagnosis_round": 0},
        )
    )

    routed = reconcile_supervisor_events(session)

    assert routed == []
    assert session.scalar(select(func.count()).select_from(AgentTask)) == 0


def test_non_detection_event_without_state_is_skipped(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _append_event(
        session,
        runtime_session.session_id,
        "diagnosis.completed",
        {"incident_id": "inc_rec", "needs_action": False, "diagnosis_round": 0},
    )

    routed = reconcile_supervisor_events(session)

    assert routed == []
    assert session.scalar(select(func.count()).select_from(AgentTask)) == 0


def test_observation_completion_routes_when_state_exists(session: Session) -> None:
    runtime_session = _runtime_session(session)
    _seed_state(session, runtime_session.session_id)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "observation.completed",
        {
            "run_id": "run_1",
            "asset_results": [],
            "completeness": "complete",
            "evidence_refs": [],
            "collected_at": "2026-08-04T10:00:00+08:00",
        },
    )

    routed = reconcile_supervisor_events(session)

    assert routed == [event_id]
    supervisor_tasks = list(
        session.scalars(select(AgentTask).where(AgentTask.agent_type == "supervisor"))
    )
    assert len(supervisor_tasks) == 1
    assert supervisor_tasks[0].idempotency_key == (
        f"supervisor:{runtime_session.session_id}:event:{event_id}"
    )


def test_route_supervisor_event_is_idempotent(session: Session) -> None:
    runtime_session = _runtime_session(session)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "detection.completed",
        {"incident_id": "inc_rec", "evidence_revision": 1, "severity": "high", "outcome": "created"},
    )

    task_1 = route_supervisor_event(session, event_id)
    task_2 = route_supervisor_event(session, event_id)

    assert task_1 is not None and task_2 is None
    assert session.scalar(select(func.count()).select_from(AgentTask)) == 1


def test_reconciler_recovers_detection_for_existing_incident_revision(session: Session) -> None:
    runtime_session = _runtime_session(session)
    event_id = _append_event(
        session,
        runtime_session.session_id,
        "detection.completed",
        {"incident_id": "inc_rec", "evidence_revision": 2, "severity": "high", "outcome": "updated"},
    )

    routed = reconcile_supervisor_events(session)

    assert routed == [event_id]
    supervisor_task = session.scalar(select(AgentTask).where(AgentTask.agent_type == "supervisor"))
    assert supervisor_task is not None
