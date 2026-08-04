from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.models import AgentEvent, AgentSupervisorState, AgentTask


SUPERVISOR_RELEVANT_EVENTS = frozenset(
    {
        "detection.completed",
        "diagnosis.completed",
        "diagnosis.observation_requested",
        "diagnosis.blocked",
        "diagnosis.stale",
        "observation.completed",
        "observation.failed",
    }
)

SUPERVISOR_TASK_OBJECTIVE = "推进诊断流程"


def route_supervisor_event(session: Session, event_id: str) -> AgentTask | None:
    """Project one domain event into an idempotent Supervisor task.

    Only creates a task; it never chooses a workflow transition. Non-detection
    events require an existing ``AgentSupervisorState`` for their session so a
    plain scheduled observation is never routed.
    """
    event = session.get(AgentEvent, event_id)
    if event is None or event.event_type not in SUPERVISOR_RELEVANT_EVENTS:
        return None
    if event.event_type != "detection.completed":
        state = session.get(AgentSupervisorState, event.session_id)
        if state is None:
            return None
    idempotency_key = f"supervisor:{event.session_id}:event:{event.event_id}"
    existing = session.scalar(
        select(AgentTask).where(AgentTask.idempotency_key == idempotency_key)
    )
    if existing is not None:
        return None
    return AgentRuntimeRepository(session).enqueue_task(
        session_id=event.session_id,
        agent_type="supervisor",
        objective=SUPERVISOR_TASK_OBJECTIVE,
        input_refs={"event_id": event.event_id},
        idempotency_key=idempotency_key,
    )


def reconcile_supervisor_events(session: Session) -> list[str]:
    """Project unconsumed diagnosis-relevant events into Supervisor tasks.

    Runs before agent dispatch each Scheduler cycle. Supervisor-generated
    events are excluded so the Supervisor cannot trigger itself indefinitely.
    Safe to repeat after process termination: routing is idempotent by key.
    """
    events = list(
        session.scalars(
            select(AgentEvent)
            .where(
                AgentEvent.event_type.in_(SUPERVISOR_RELEVANT_EVENTS),
                AgentEvent.producer != "supervisor",
            )
            .order_by(AgentEvent.session_id, AgentEvent.sequence)
        )
    )
    routed: list[str] = []
    for event in events:
        try:
            if route_supervisor_event(session, event.event_id) is not None:
                routed.append(event.event_id)
        except Exception:
            session.rollback()
    session.commit()
    return routed


__all__ = [
    "SUPERVISOR_RELEVANT_EVENTS",
    "route_supervisor_event",
    "reconcile_supervisor_events",
]
