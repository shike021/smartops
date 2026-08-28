from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from center.backend.app.agents.repository import ClaimedAgentTask
from center.backend.app.agents.runtime import AgentDispatchResult
from center.backend.app.models import AgentSession


class SupervisorTransitionError(RuntimeError):
    category = "supervisor_transition_error"
    retryable = False


@dataclass(frozen=True)
class SupervisorTransition:
    """Result of the deterministic transition table for one consumed event.

    `child` names the single bounded child task the Supervisor may create
    (diagnosis or observation). The Supervisor never creates approval or
    execution tasks, and never calls a model.
    """

    stage: str
    diagnosis_round: int
    child: Literal["diagnosis", "observation"] | None = None
    child_task_id: str | None = None


def transition_for(state: Any, event: Any) -> SupervisorTransition:
    """Pure transition table for the incident-diagnosis workflow.

    Deterministic and side-effect free: no model, network, Redis, or session
    access. `state` is an ``AgentSupervisorState``-like object exposing
    ``stage``, ``diagnosis_round`` and ``max_diagnosis_rounds``; ``event`` is an
    ``AgentEvent`` exposing ``event_type`` and ``payload``.
    """
    stage = state.stage
    event_type = event.event_type
    if event_type == "detection.completed":
        # A detection completion always (re)starts a diagnosis round for the
        # current incident evidence revision; a newer revision resets an
        # in-flight workflow to a fresh round zero.
        return SupervisorTransition(stage="diagnosing", diagnosis_round=0, child="diagnosis")
    # An observation result arriving outside the observing stage belongs to a
    # superseded evidence round (a detection reset already cancelled it). Treat
    # it as a no-op so a late result is consumed without failing the workflow.
    if event_type in {"observation.completed", "observation.failed"} and stage != "observing":
        return SupervisorTransition(stage=stage, diagnosis_round=state.diagnosis_round)
    if stage == "detected":
        raise SupervisorTransitionError(
            f"event is not valid for the current supervisor stage: {event_type} in {stage}"
        )
    if stage == "diagnosing":
        if event_type == "diagnosis.completed":
            if event.payload.get("needs_action"):
                return SupervisorTransition(stage="awaiting_operator", diagnosis_round=state.diagnosis_round)
            return SupervisorTransition(stage="completed_no_action", diagnosis_round=state.diagnosis_round)
        if event_type == "diagnosis.observation_requested":
            if state.diagnosis_round < state.max_diagnosis_rounds:
                return SupervisorTransition(stage="observing", diagnosis_round=state.diagnosis_round, child="observation")
            return SupervisorTransition(stage="blocked", diagnosis_round=state.diagnosis_round)
        if event_type in {"diagnosis.blocked", "diagnosis.stale"}:
            return SupervisorTransition(stage="blocked", diagnosis_round=state.diagnosis_round)
        raise SupervisorTransitionError(
            f"event is not valid for the current supervisor stage: {event_type} in {stage}"
        )
    if stage == "observing":
        if event_type in {"observation.completed", "observation.failed"}:
            next_round = state.diagnosis_round + 1
            return SupervisorTransition(stage="diagnosing", diagnosis_round=next_round, child="diagnosis")
        raise SupervisorTransitionError(
            f"event is not valid for the current supervisor stage: {event_type} in {stage}"
        )
    raise SupervisorTransitionError(f"unknown supervisor stage: {stage}")


class SupervisorAgent:
    """Deterministic supervisor for the incident-diagnosis workflow.

    Consumes a persisted domain event and advances the code-owned
    ``AgentSupervisorState`` projection. The Supervisor only creates
    observation or diagnosis child tasks and never calls a model.
    """

    def __init__(
        self,
        session: Any,
        *,
        diagnosis_available: Callable[[], bool] | None = None,
        execution_planner: Any | None = None,
        task_enqueuer: Callable[[str], None] | None = None,
    ) -> None:
        self.session = session
        self.diagnosis_available = diagnosis_available
        self.execution_planner = execution_planner
        self.task_enqueuer = task_enqueuer

    def run(self, task: ClaimedAgentTask) -> AgentDispatchResult:
        if task.agent_type != "supervisor":
            raise ValueError("supervisor agent received a task for another agent")
        if task.input_refs.get("workflow_kind") == "operator_execution":
            if self.execution_planner is None:
                raise ValueError("managed execution planning is unavailable")
            from center.backend.app.agents.execution_planning import ExecutionPlanningAgent

            return ExecutionPlanningAgent(
                self.session,
                planner=self.execution_planner,
                task_enqueuer=self.task_enqueuer,
            ).run(task)
        runtime_session = self.session.get(AgentSession, task.session_id)
        if runtime_session is None or runtime_session.runtime_mode not in {
            "diagnosis",
            "active",
        }:
            raise ValueError("supervisor takeover is disabled for this runtime mode")
        event_id = str(task.input_refs.get("event_id") or "")
        if not event_id:
            raise ValueError("supervisor task is missing the event_id input")

        from center.backend.app.agents.supervisor_repository import SupervisorStateRepository

        transition = SupervisorStateRepository(self.session).consume_event(
            event_id,
            diagnosis_available=self.diagnosis_available,
        )
        return AgentDispatchResult.completed(
            {
                "event_id": event_id,
                "stage": transition.stage,
                "diagnosis_round": transition.diagnosis_round,
                "child_agent": transition.child,
                "child_task_id": transition.child_task_id,
            }
        )


__all__ = [
    "SupervisorAgent",
    "SupervisorTransition",
    "SupervisorTransitionError",
    "transition_for",
]
