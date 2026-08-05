from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from center.backend.app.agents.contracts import AgentEventEnvelope
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.supervisor import (
    SupervisorTransition,
    SupervisorTransitionError,
    transition_for,
)
from center.backend.app.collector.templates import default_collection_templates
from center.backend.app.models import AgentEvent, AgentSession, AgentSupervisorState, AgentTask, Asset, Incident


class SupervisorStateRepository:
    """Durable projection of the incident-diagnosis workflow state.

    ``consume_event`` applies the pure transition table with an optimistic
    concurrency version so two Workers cannot advance the same stage. Child
    tasks are idempotent by key, so repeated Redis delivery or Scheduler
    reconciliation never duplicates a business result.
    """

    def __init__(self, session: Session, *, now: Callable[[], datetime] | None = None) -> None:
        self.session = session
        self.repository = AgentRuntimeRepository(session, now=now)
        self._now = now or (lambda: datetime.now(timezone.utc))

    def consume_event(
        self,
        event_id: str,
        *,
        diagnosis_available: Callable[[], bool] | None = None,
    ) -> SupervisorTransition:
        event = self.session.get(AgentEvent, event_id)
        if event is None:
            raise SupervisorTransitionError(f"supervisor event does not exist: {event_id}")
        for _ in range(3):
            state = self._load_or_create_state(event.session_id)
            if event.sequence <= state.last_consumed_event_sequence:
                return SupervisorTransition(
                    stage=state.stage,
                    diagnosis_round=state.diagnosis_round,
                    child_task_id=state.pending_task_id,
                )
            runtime_session = self.session.get(AgentSession, event.session_id)
            if runtime_session is None:
                raise SupervisorTransitionError(f"supervisor session does not exist: {event.session_id}")
            if (
                event.event_type == "detection.completed"
                and state.stage == "observing"
                and state.pending_task_id
            ):
                self._cancel_pending_observation(state.pending_task_id)
            transition = transition_for(state, event)
            if (
                transition.child == "diagnosis"
                and diagnosis_available is not None
                and not diagnosis_available()
            ):
                transition = replace(transition, stage="blocked", child=None)
            child_task = None
            if transition.child == "diagnosis":
                child_task = self._enqueue_diagnosis(runtime_session, event, transition.diagnosis_round)
            elif transition.child == "observation":
                child_task = self._enqueue_observation(runtime_session, event, state.diagnosis_round + 1)
            transition = replace(
                transition,
                child_task_id=child_task.task_id if child_task is not None else None,
            )
            if self._try_apply_state(state, transition, event):
                self._append_transitioned_event(runtime_session, event, transition, child_task)
                return transition
            # Another Worker advanced the state first; loop and re-check idempotency.
        raise SupervisorTransitionError(
            f"supervisor state could not be advanced for event: {event.event_id}"
        )

    def _load_or_create_state(self, session_id: str) -> AgentSupervisorState:
        state = self.session.get(AgentSupervisorState, session_id)
        if state is not None:
            return state
        state = AgentSupervisorState(
            session_id=session_id,
            workflow_kind="incident_diagnosis",
            stage="detected",
            diagnosis_round=0,
            max_diagnosis_rounds=2,
            last_consumed_event_sequence=0,
            version=1,
        )
        self.session.add(state)
        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            state = self.session.get(AgentSupervisorState, session_id)
            if state is None:
                raise
        self.session.refresh(state)
        return state

    def _try_apply_state(
        self,
        state: AgentSupervisorState,
        transition: SupervisorTransition,
        event: AgentEvent,
    ) -> bool:
        result = self.session.execute(
            update(AgentSupervisorState)
            .where(
                AgentSupervisorState.session_id == state.session_id,
                AgentSupervisorState.version == state.version,
            )
            .values(
                stage=transition.stage,
                diagnosis_round=transition.diagnosis_round,
                pending_task_id=transition.child_task_id,
                last_consumed_event_sequence=event.sequence,
                version=state.version + 1,
                updated_at=self._now(),
            )
            .execution_options(synchronize_session=False)
            .returning(AgentSupervisorState.session_id)
        )
        if result.scalar_one_or_none() is None:
            self.session.rollback()
            return False
        self.session.commit()
        self.session.expire_all()
        return True

    def _cancel_pending_observation(self, task_id: str) -> None:
        """Cancel a not-yet-claimed observation task superseded by new evidence.

        Only queued/retryable tasks are cancelled; a running observation worker
        still completes and its late result is tolerated as a no-op by the
        transition table. The update rides the same transaction as the state
        transition that follows.
        """
        self.session.execute(
            update(AgentTask)
            .where(
                AgentTask.task_id == task_id,
                AgentTask.status.in_(("queued", "retryable")),
            )
            .values(
                status="cancelled",
                next_attempt_at=None,
                last_enqueued_at=None,
                lease_token=None,
                lease_expires_at=None,
                heartbeat_at=None,
                error_category="evidence_reset",
                updated_at=self._now(),
            )
            .execution_options(synchronize_session=False)
        )

    def _enqueue_diagnosis(
        self,
        runtime_session: AgentSession,
        event: AgentEvent,
        diagnosis_round: int,
    ) -> Any:
        incident_id = runtime_session.incident_id or ""
        evidence_revision = runtime_session.evidence_revision or 0
        if not incident_id:
            raise SupervisorTransitionError("supervisor diagnosis requires an incident session")
        input_refs: dict[str, Any] = {
            "incident_id": incident_id,
            "evidence_revision": evidence_revision,
            "diagnosis_round": diagnosis_round,
        }
        if event.event_type in {"observation.completed", "observation.failed"}:
            input_refs["prior_observation_event_id"] = event.event_id
        return self.repository.enqueue_task(
            session_id=runtime_session.session_id,
            agent_type="diagnosis",
            objective=f"诊断事件 {incident_id}",
            input_refs=input_refs,
            idempotency_key=(
                f"session:{runtime_session.session_id}:incident:{incident_id}:"
                f"revision:{evidence_revision}:diagnosis:{diagnosis_round}"
            ),
        )

    def _enqueue_observation(
        self,
        runtime_session: AgentSession,
        event: AgentEvent,
        observation_round: int,
    ) -> Any:
        incident_id = runtime_session.incident_id or ""
        evidence_revision = runtime_session.evidence_revision or 0
        requested = event.payload.get("requested_observation") or {}
        template_id = str(requested.get("template_id") or "")
        asset_ids = [str(asset_id) for asset_id in (requested.get("asset_ids") or [])]
        if not template_id or not asset_ids:
            raise SupervisorTransitionError("observation request is missing template or asset identifiers")
        if len(asset_ids) != len(set(asset_ids)):
            raise SupervisorTransitionError("observation request contains duplicate assets")
        template = next(
            (item for item in default_collection_templates() if item["id"] == template_id),
            None,
        )
        if template is None:
            raise SupervisorTransitionError(f"observation template is not registered: {template_id}")
        allowed_types = set(template.get("target_asset_types") or [])
        scoped_assets = set(runtime_session.asset_ids or [])
        if incident_id:
            incident = self.session.get(Incident, incident_id)
            if incident is not None:
                scoped_assets |= set(incident.asset_ids or [])
        if not set(asset_ids).issubset(scoped_assets):
            raise SupervisorTransitionError("observation requested assets outside the incident scope")
        assets = {
            asset.asset_id: asset
            for asset in self.session.scalars(select(Asset).where(Asset.asset_id.in_(asset_ids)))
        }
        unsupported = [
            asset_id
            for asset_id in asset_ids
            if assets.get(asset_id) is None or assets[asset_id].asset_type not in allowed_types
        ]
        if unsupported:
            raise SupervisorTransitionError("observation template does not support a requested asset")
        return self.repository.enqueue_task(
            session_id=runtime_session.session_id,
            agent_type="observation",
            objective=f"补充观测 {incident_id}",
            input_refs={
                "asset_ids": asset_ids,
                "template_id": template_id,
                "purpose": "diagnosis_followup",
                "requested_checks": [],
            },
            idempotency_key=(
                f"session:{runtime_session.session_id}:incident:{incident_id}:"
                f"revision:{evidence_revision}:observation:{observation_round}"
            ),
        )

    def _append_transitioned_event(
        self,
        runtime_session: AgentSession,
        event: AgentEvent,
        transition: SupervisorTransition,
        child_task: Any,
    ) -> None:
        event_key = (
            f"{runtime_session.session_id}:{event.event_id}:{transition.stage}".encode("utf-8")
        )
        self.repository.append_event(
            AgentEventEnvelope(
                event_id=f"agevt_{sha256(event_key).hexdigest()[:32]}",
                session_id=runtime_session.session_id,
                event_type="supervisor.transitioned",
                producer="supervisor",
                correlation_id=runtime_session.incident_id or event.correlation_id,
                causation_id=event.event_id,
                payload={
                    "source_event_id": event.event_id,
                    "stage": transition.stage,
                    "diagnosis_round": transition.diagnosis_round,
                    "child_agent": transition.child,
                    "child_task_id": child_task.task_id if child_task is not None else None,
                },
            )
        )


def ensure_supervisor_state(
    session: Session,
    session_id: str,
    *,
    stage: str = "diagnosing",
) -> AgentSupervisorState:
    """Get-or-create the diagnosis Supervisor projection for a session.

    Manual/IM diagnosis wake seeds a ``diagnosing`` state so the Scheduler's
    reconciler routes subsequent diagnosis/observation events (in particular a
    supplementary observation request) instead of dropping them for lacking a
    state.
    """
    state = session.get(AgentSupervisorState, session_id)
    if state is not None:
        return state
    state = AgentSupervisorState(
        session_id=session_id,
        workflow_kind="incident_diagnosis",
        stage=stage,
        diagnosis_round=0,
        max_diagnosis_rounds=2,
        last_consumed_event_sequence=0,
        version=1,
    )
    session.add(state)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        state = session.get(AgentSupervisorState, session_id)
        if state is None:
            raise
    session.refresh(state)
    return state


__all__ = ["SupervisorStateRepository", "ensure_supervisor_state"]
