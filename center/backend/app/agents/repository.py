from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from center.backend.app.agents.contracts import AgentEventEnvelope, AgentType, new_agent_id
from center.backend.app.agents.modes import AGENT_RUNTIME_MODES
from center.backend.app.models import (
    AgentEvent,
    AgentSession,
    AgentStep,
    AgentTask,
    AgentToolCall,
    CollectionRun,
)


RUNTIME_MODES = AGENT_RUNTIME_MODES
TERMINAL_SESSION_STATUSES = frozenset({"completed", "blocked", "failed", "cancelled"})
RETRYABLE_SESSION_STATUSES = frozenset({"failed", "blocked", "cancelled"})
ACTIVE_TASK_STATUSES = frozenset({"queued", "claimed", "running", "waiting_external", "retryable"})
RESETTABLE_TASK_STATUSES = frozenset({"failed", "cancelled", "retryable"})


class AgentSessionTransitionError(RuntimeError):
    pass


@dataclass(frozen=True)
class ClaimedAgentTask:
    task_id: str
    session_id: str
    agent_type: str
    objective: str
    input_refs: dict[str, Any]
    priority: int
    attempts: int
    step_id: str
    lease_token: str
    lease_expires_at: datetime


class AgentRuntimeRepository:
    """Durable Agent Runtime state transitions; this layer never talks to Redis."""

    def __init__(self, session: Session, *, now: Callable[[], datetime] | None = None) -> None:
        self.session = session
        self._now = now or (lambda: datetime.now(timezone.utc))

    def create_session(
        self,
        *,
        kind: str,
        goal: str,
        trigger_source: str,
        incident_id: str | None = None,
        asset_ids: list[str] | None = None,
        evidence_revision: int | None = None,
        runtime_mode: str,
        actor_user_id: int | None = None,
    ) -> AgentSession:
        del actor_user_id  # Identity is audit-owned in the next API phase, never embedded in prompt state.
        if runtime_mode not in RUNTIME_MODES:
            raise ValueError(f"unsupported agent runtime mode: {runtime_mode}")
        record = AgentSession(
            session_id=new_agent_id("ags_"),
            kind=kind,
            goal=goal,
            trigger_source=trigger_source,
            incident_id=incident_id,
            asset_ids=asset_ids or [],
            evidence_revision=evidence_revision,
            runtime_mode=runtime_mode,
            status="created",
        )
        self.session.add(record)
        self.session.commit()
        self.session.refresh(record)
        return record

    def enqueue_task(
        self,
        session_id: str,
        agent_type: AgentType,
        objective: str,
        input_refs: dict[str, Any],
        idempotency_key: str,
        priority: int = 100,
        max_attempts: int = 3,
    ) -> AgentTask:
        existing = self.session.scalar(select(AgentTask).where(AgentTask.idempotency_key == idempotency_key))
        if existing is not None:
            return existing
        record = AgentTask(
            task_id=new_agent_id("agtask_"),
            session_id=session_id,
            agent_type=agent_type,
            objective=objective,
            input_refs=input_refs,
            priority=priority,
            idempotency_key=idempotency_key,
            status="queued",
            max_attempts=max_attempts,
            next_attempt_at=self._now(),
        )
        self.session.add(record)
        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            existing = self.session.scalar(select(AgentTask).where(AgentTask.idempotency_key == idempotency_key))
            if existing is not None:
                return existing
            raise
        self.session.refresh(record)
        return record

    def reserve_model_call(self, session_id: str, *, max_calls: int) -> bool:
        result = self.session.execute(
            update(AgentSession)
            .where(
                AgentSession.session_id == session_id,
                AgentSession.model_call_count < max_calls,
            )
            .values(model_call_count=AgentSession.model_call_count + 1)
            .execution_options(synchronize_session=False)
            .returning(AgentSession.session_id)
        )
        if result.scalar_one_or_none() is None:
            self.session.rollback()
            return False
        self.session.commit()
        return True

    def record_model_call_step(
        self,
        *,
        session_id: str,
        workload: str,
        request_id: str,
        context_hash: str,
        result: str,
        error_category: str,
        latency_ms: int,
    ) -> bool:
        step = self.session.scalar(
            select(AgentStep)
            .where(
                AgentStep.session_id == session_id,
                AgentStep.status == "running",
            )
            .order_by(AgentStep.created_at.desc(), AgentStep.step_id.desc())
            .limit(1)
        )
        if step is None:
            return False
        decision = dict(step.decision or {})
        model_calls = list(decision.get("model_calls") or [])
        model_calls.append(
            {
                "workload": workload,
                "request_id": request_id,
                "context_hash": context_hash,
                "result": result,
                "error_category": error_category,
                "latency_ms": latency_ms,
            }
        )
        decision["model_calls"] = model_calls[-4:]
        step.model_workload = workload
        step.decision = decision
        self.session.commit()
        return True

    def mark_task_enqueued(self, task_id: str, enqueued_at: datetime) -> bool:
        result = self.session.execute(
            update(AgentTask)
            .where(
                AgentTask.task_id == task_id,
                AgentTask.status.in_(("queued", "retryable")),
            )
            .values(last_enqueued_at=enqueued_at)
            .execution_options(synchronize_session=False)
            .returning(AgentTask.task_id)
        )
        if result.scalar_one_or_none() is None:
            self.session.rollback()
            return False
        self.session.commit()
        return True

    def terminally_fail_unleased_task(
        self,
        task_id: str,
        *,
        error_category: str,
        commit: bool = True,
    ) -> bool:
        task = self.session.get(AgentTask, task_id)
        if task is None:
            return False
        now = self._now()
        task.status = "failed"
        task.next_attempt_at = None
        task.last_enqueued_at = None
        task.lease_token = None
        task.lease_expires_at = None
        task.heartbeat_at = None
        task.error_category = error_category
        step = self.session.scalar(
            select(AgentStep)
            .where(
                AgentStep.task_id == task_id,
                AgentStep.status.in_(("running", "waiting_external")),
            )
            .order_by(AgentStep.created_at.desc(), AgentStep.step_id.desc())
            .limit(1)
        )
        if step is not None:
            step.status = "failed"
            step.output_summary = {"error_category": error_category}
            step.ended_at = now
        runtime_session = self._load_session_for_event(task.session_id)
        if runtime_session is None:
            self.session.rollback()
            return False
        linked_run = self.session.scalar(
            select(CollectionRun).where(CollectionRun.agent_task_id == task.task_id)
        )
        existing_event = self.session.scalar(
            select(AgentEvent.event_id).where(
                AgentEvent.session_id == task.session_id,
                AgentEvent.event_type == f"{task.agent_type}.failed",
                AgentEvent.causation_id == task.task_id,
            )
        )
        if existing_event is None:
            sequence = runtime_session.next_event_sequence
            runtime_session.next_event_sequence = sequence + 1
            self.session.add(
                AgentEvent(
                    event_id=(
                        linked_run.agent_event_id
                        if linked_run is not None and linked_run.agent_event_id is not None
                        else new_agent_id("agevt_")
                    ),
                    session_id=task.session_id,
                    sequence=sequence,
                    event_type=f"{task.agent_type}.failed",
                    producer=task.agent_type,
                    payload={
                        "task_id": task.task_id,
                        "error_category": error_category,
                    },
                    correlation_id=task.task_id,
                    causation_id=task.task_id,
                    created_at=now,
                )
            )
        if linked_run is not None and linked_run.status in {"queued", "running"}:
            linked_run.status = "failed"
            linked_run.error_summary = error_category
            linked_run.lease_token = None
            linked_run.heartbeat_at = None
            linked_run.ended_at = now
            linked_run.agent_event_published_at = now
        self.session.flush()
        aggregate_agent_session_status(
            self.session,
            runtime_session,
            now=now,
        )
        if commit:
            self.session.commit()
            self.session.expire_all()
        else:
            self.session.flush()
        return True

    def claim_task(self, task_id: str, lease_seconds: int = 300) -> ClaimedAgentTask | None:
        now = self._now()
        exhausted_statement = (
            select(AgentTask.task_id)
            .where(
                AgentTask.task_id == task_id,
                AgentTask.status.in_(("queued", "retryable")),
                AgentTask.attempts >= AgentTask.max_attempts,
            )
        )
        if self.session.get_bind().dialect.name == "postgresql":
            exhausted_statement = exhausted_statement.with_for_update()
        exhausted_task_id = self.session.scalar(exhausted_statement)
        if exhausted_task_id is not None:
            self.terminally_fail_unleased_task(
                exhausted_task_id,
                error_category="attempts_exhausted",
            )
            return None

        lease_token = new_agent_id("agtc_")
        lease_expires_at = now + timedelta(seconds=lease_seconds)
        result = self.session.execute(
            update(AgentTask)
            .where(
                AgentTask.task_id == task_id,
                (
                    (AgentTask.status == "queued")
                    | ((AgentTask.status == "retryable") & (AgentTask.next_attempt_at <= now))
                ),
                AgentTask.attempts < AgentTask.max_attempts,
            )
            .values(
                status="running",
                attempts=AgentTask.attempts + 1,
                lease_token=lease_token,
                lease_expires_at=lease_expires_at,
                heartbeat_at=now,
            )
            .execution_options(synchronize_session=False)
            .returning(AgentTask.task_id)
        )
        claimed_task_id = result.scalar_one_or_none()
        if claimed_task_id is None:
            self.session.rollback()
            return None
        self.session.expire_all()
        task = self.session.get(AgentTask, claimed_task_id)
        assert task is not None
        step = AgentStep(
            step_id=new_agent_id("agstep_"),
            session_id=task.session_id,
            task_id=task.task_id,
            agent_type=task.agent_type,
            status="running",
            input_summary=task.input_refs,
            started_at=now,
        )
        self.session.add(step)
        self.session.execute(
            update(AgentSession)
            .where(AgentSession.session_id == task.session_id)
            .values(
                step_count=AgentSession.step_count + 1,
                status="running",
                ended_at=None,
                version=AgentSession.version + 1,
            )
            .execution_options(synchronize_session=False)
        )
        self.session.commit()
        return _claimed_task(task, step.step_id)

    def heartbeat_task(self, task_id: str, lease_token: str, lease_seconds: int = 300) -> bool:
        now = self._now()
        result = self.session.execute(
            update(AgentTask)
            .where(
                AgentTask.task_id == task_id,
                AgentTask.status == "running",
                AgentTask.lease_token == lease_token,
                AgentTask.lease_expires_at >= now,
            )
            .values(heartbeat_at=now, lease_expires_at=now + timedelta(seconds=lease_seconds))
            .execution_options(synchronize_session=False)
            .returning(AgentTask.task_id)
        )
        task_id_result = result.scalar_one_or_none()
        if task_id_result is None:
            self.session.rollback()
            return False
        self.session.commit()
        return True

    def complete_task(self, task_id: str, lease_token: str, output_summary: dict[str, Any]) -> bool:
        now = self._now()
        result = self.session.execute(
            update(AgentTask)
            .where(
                AgentTask.task_id == task_id,
                AgentTask.status == "running",
                AgentTask.lease_token == lease_token,
                AgentTask.lease_expires_at >= now,
            )
            .values(status="succeeded", lease_token=None, lease_expires_at=None, heartbeat_at=None)
            .execution_options(synchronize_session=False)
            .returning(AgentTask.task_id)
        )
        task_id_result = result.scalar_one_or_none()
        if task_id_result is None:
            self.session.rollback()
            return False
        step = self.session.scalar(
            select(AgentStep)
            .where(AgentStep.task_id == task_id, AgentStep.status == "running")
            .order_by(AgentStep.created_at.desc(), AgentStep.step_id.desc())
            .limit(1)
        )
        if step is None:
            self.session.rollback()
            return False
        step.status = "succeeded"
        step.output_summary = output_summary
        step.ended_at = now
        task = self.session.get(AgentTask, task_id)
        if task is None:
            self.session.rollback()
            return False
        runtime_session = self._load_session_for_event(task.session_id)
        if runtime_session is None:
            self.session.rollback()
            return False
        self.session.flush()
        aggregate_agent_session_status(
            self.session,
            runtime_session,
            now=now,
        )
        self.session.commit()
        return True

    def defer_task(self, task_id: str, lease_token: str, output_summary: dict[str, Any]) -> bool:
        now = self._now()
        result = self.session.execute(
            update(AgentTask)
            .where(
                AgentTask.task_id == task_id,
                AgentTask.status == "running",
                AgentTask.lease_token == lease_token,
                AgentTask.lease_expires_at >= now,
            )
            .values(
                status="waiting_external",
                next_attempt_at=None,
                lease_token=None,
                lease_expires_at=None,
                heartbeat_at=None,
            )
            .execution_options(synchronize_session=False)
            .returning(AgentTask.task_id)
        )
        if result.scalar_one_or_none() is None:
            self.session.rollback()
            return False
        step = self.session.scalar(
            select(AgentStep)
            .where(AgentStep.task_id == task_id, AgentStep.status == "running")
            .order_by(AgentStep.created_at.desc(), AgentStep.step_id.desc())
            .limit(1)
        )
        if step is None:
            self.session.rollback()
            return False
        step.status = "waiting_external"
        step.output_summary = output_summary
        self.session.commit()
        self.session.expire_all()
        return True

    def finalize_external_task(
        self,
        task_id: str,
        *,
        succeeded: bool,
        output_summary: dict[str, Any],
        error_category: str | None = None,
        finalize_session: bool = False,
    ) -> bool:
        now = self._now()
        target_status = "succeeded" if succeeded else "failed"
        result = self.session.execute(
            update(AgentTask)
            .where(
                AgentTask.task_id == task_id,
                AgentTask.status == "waiting_external",
            )
            .values(
                status=target_status,
                error_category=None if succeeded else error_category,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
            .returning(AgentTask.task_id)
        )
        if result.scalar_one_or_none() is None:
            existing = self.session.get(AgentTask, task_id)
            self.session.rollback()
            return existing is not None and existing.status == target_status
        step = self.session.scalar(
            select(AgentStep)
            .where(AgentStep.task_id == task_id, AgentStep.status == "waiting_external")
            .order_by(AgentStep.created_at.desc(), AgentStep.step_id.desc())
            .limit(1)
        )
        if step is None:
            self.session.rollback()
            return False
        step.status = target_status
        step.output_summary = output_summary
        step.ended_at = now
        if finalize_session:
            task = self.session.get(AgentTask, task_id)
            if task is None:
                self.session.rollback()
                return False
            runtime_session = self._load_session_for_event(task.session_id)
            if runtime_session is None:
                self.session.rollback()
                return False
            self.session.flush()
            aggregate_agent_session_status(
                self.session,
                runtime_session,
                now=now,
            )
        self.session.commit()
        self.session.expire_all()
        return True

    def fail_task(
        self,
        task_id: str,
        lease_token: str,
        *,
        retryable: bool,
        error_category: str,
    ) -> AgentTask | None:
        task = self.session.get(AgentTask, task_id)
        now = self._now()
        if (
            task is None
            or task.status != "running"
            or task.lease_token != lease_token
            or task.lease_expires_at is None
            or _aware_utc(task.lease_expires_at) < _aware_utc(now)
        ):
            return None
        should_retry = retryable and task.attempts < task.max_attempts
        values: dict[str, Any] = {
            "status": "retryable" if should_retry else "failed",
            "error_category": error_category,
            "lease_token": None,
            "lease_expires_at": None,
            "heartbeat_at": None,
            "last_enqueued_at": None,
            "next_attempt_at": now + timedelta(seconds=2**task.attempts) if should_retry else None,
        }
        result = self.session.execute(
            update(AgentTask)
            .where(
                AgentTask.task_id == task_id,
                AgentTask.status == "running",
                AgentTask.lease_token == lease_token,
                AgentTask.lease_expires_at >= now,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
            .returning(AgentTask.task_id)
        )
        updated_task_id = result.scalar_one_or_none()
        if updated_task_id is None:
            self.session.rollback()
            return None
        step = self.session.scalar(
            select(AgentStep)
            .where(AgentStep.task_id == task_id, AgentStep.status == "running")
            .order_by(AgentStep.created_at.desc(), AgentStep.step_id.desc())
            .limit(1)
        )
        if step is None:
            self.session.rollback()
            return None
        step.status = "failed"
        step.output_summary = {"error_category": error_category}
        step.ended_at = now
        runtime_session = self._load_session_for_event(task.session_id)
        if runtime_session is None:
            self.session.rollback()
            return None
        sequence = runtime_session.next_event_sequence
        runtime_session.next_event_sequence = sequence + 1
        runtime_session.version += 1
        linked_run = self.session.scalar(
            select(CollectionRun).where(CollectionRun.agent_task_id == task.task_id)
        )
        self.session.add(
            AgentEvent(
                event_id=(
                    new_agent_id("agevt_")
                    if should_retry
                    else (
                        linked_run.agent_event_id
                        if linked_run is not None and linked_run.agent_event_id is not None
                        else new_agent_id("agevt_")
                    )
                ),
                session_id=task.session_id,
                sequence=sequence,
                event_type=f"{task.agent_type}.retryable" if should_retry else f"{task.agent_type}.failed",
                producer=task.agent_type,
                payload={
                    "task_id": task.task_id,
                    "error_category": error_category,
                },
                correlation_id=task.task_id,
                causation_id=task.task_id,
                created_at=now,
            )
        )
        if not should_retry and linked_run is not None and linked_run.status == "queued":
            linked_run.status = "failed"
            linked_run.error_summary = error_category
            linked_run.ended_at = now
            linked_run.agent_event_published_at = now
        self.session.flush()
        aggregate_agent_session_status(
            self.session,
            runtime_session,
            now=now,
        )
        self.session.commit()
        self.session.expire_all()
        return self.session.get(AgentTask, updated_task_id)

    def runtime_counts(self) -> tuple[dict[str, int], dict[str, int]]:
        session_counts = {
            str(status): int(count)
            for status, count in self.session.execute(
                select(AgentSession.status, func.count())
                .group_by(AgentSession.status)
                .order_by(AgentSession.status)
            )
        }
        task_counts = {
            str(status): int(count)
            for status, count in self.session.execute(
                select(AgentTask.status, func.count())
                .group_by(AgentTask.status)
                .order_by(AgentTask.status)
            )
        }
        return session_counts, task_counts

    def list_sessions(
        self,
        *,
        status: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[AgentSession], int]:
        filters = [AgentSession.status == status] if status is not None else []
        total = self.session.scalar(select(func.count()).select_from(AgentSession).where(*filters)) or 0
        items = list(
            self.session.scalars(
                select(AgentSession)
                .where(*filters)
                .order_by(AgentSession.created_at.desc(), AgentSession.session_id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        return items, int(total)

    def get_session(self, session_id: str) -> AgentSession | None:
        return self.session.get(AgentSession, session_id)

    def list_tasks(self, session_id: str) -> list[AgentTask]:
        return list(
            self.session.scalars(
                select(AgentTask)
                .where(AgentTask.session_id == session_id)
                .order_by(AgentTask.created_at, AgentTask.task_id)
            )
        )

    def session_timeline(
        self,
        session_id: str,
    ) -> tuple[list[AgentEvent], list[tuple[AgentStep, list[AgentToolCall]]]]:
        events = list(
            self.session.scalars(
                select(AgentEvent)
                .where(AgentEvent.session_id == session_id)
                .order_by(AgentEvent.sequence)
            )
        )
        steps = list(
            self.session.scalars(
                select(AgentStep)
                .where(AgentStep.session_id == session_id)
                .order_by(AgentStep.created_at, AgentStep.step_id)
            )
        )
        if not steps:
            return events, []
        tool_calls = list(
            self.session.scalars(
                select(AgentToolCall)
                .where(AgentToolCall.step_id.in_([step.step_id for step in steps]))
                .order_by(AgentToolCall.created_at, AgentToolCall.tool_call_id)
            )
        )
        calls_by_step: dict[str, list[AgentToolCall]] = {}
        for tool_call in tool_calls:
            calls_by_step.setdefault(tool_call.step_id, []).append(tool_call)
        return events, [(step, calls_by_step.get(step.step_id, [])) for step in steps]

    def cancel_session(self, session_id: str) -> AgentSession | None:
        runtime_session = self.session.scalar(
            _transition_session_statement(
                session_id,
                dialect_name=self.session.get_bind().dialect.name,
            )
        )
        if runtime_session is None:
            return None
        if runtime_session.status == "cancelled":
            return runtime_session
        if runtime_session.status == "completed":
            raise AgentSessionTransitionError("已完成的 Agent 会话不能取消")
        now = self._now()
        unpublished_runs = list(
            self.session.execute(
                select(CollectionRun, AgentTask)
                .join(AgentTask, AgentTask.task_id == CollectionRun.agent_task_id)
                .where(
                    AgentTask.session_id == session_id,
                    CollectionRun.agent_event_id.is_not(None),
                    CollectionRun.agent_event_published_at.is_(None),
                )
            )
        )
        next_sequence = runtime_session.next_event_sequence
        for run, task in unpublished_runs:
            if self.session.get(AgentEvent, run.agent_event_id) is None:
                self.session.add(
                    AgentEvent(
                        event_id=run.agent_event_id,
                        session_id=session_id,
                        sequence=next_sequence,
                        event_type="observation.cancelled",
                        producer="observation",
                        payload={"run_id": run.run_id, "status": run.status},
                        correlation_id=run.run_id,
                        causation_id=task.task_id,
                        created_at=now,
                    )
                )
                next_sequence += 1
        updated_session_id = self.session.execute(
            update(AgentSession)
            .where(
                AgentSession.session_id == session_id,
                AgentSession.version == runtime_session.version,
                AgentSession.status != "completed",
            )
            .values(
                status="cancelled",
                version=runtime_session.version + 1,
                next_event_sequence=next_sequence,
                updated_at=now,
                ended_at=now,
            )
            .execution_options(synchronize_session=False)
            .returning(AgentSession.session_id)
        ).scalar_one_or_none()
        if updated_session_id is None:
            self.session.rollback()
            raise AgentSessionTransitionError("Agent 会话状态已变化，请刷新后重试")
        self.session.execute(
            update(AgentTask)
            .where(
                AgentTask.session_id == session_id,
                AgentTask.status.in_(ACTIVE_TASK_STATUSES),
            )
            .values(
                status="cancelled",
                next_attempt_at=None,
                last_enqueued_at=None,
                lease_token=None,
                lease_expires_at=None,
                heartbeat_at=None,
                error_category="session_cancelled",
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        unpublished_run_ids = [run.run_id for run, _task in unpublished_runs]
        if unpublished_run_ids:
            self.session.execute(
                update(CollectionRun)
                .where(CollectionRun.run_id.in_(unpublished_run_ids))
                .values(agent_event_published_at=now)
                .execution_options(synchronize_session=False)
            )
        self.session.execute(
            update(AgentStep)
            .where(
                AgentStep.session_id == session_id,
                AgentStep.status.in_(("running", "waiting_external")),
            )
            .values(
                status="cancelled",
                output_summary={"error_category": "session_cancelled"},
                ended_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        self.session.execute(
            update(CollectionRun)
            .where(
                CollectionRun.agent_task_id.in_(
                    select(AgentTask.task_id).where(
                        AgentTask.session_id == session_id
                    )
                ),
                CollectionRun.status.in_(("queued", "running")),
            )
            .values(
                status="failed",
                error_summary="AgentSessionCancelled",
                lease_token=None,
                heartbeat_at=None,
                ended_at=now,
                agent_event_published_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        self.session.flush()
        self.session.expire_all()
        return self.session.get(AgentSession, updated_session_id)

    def retry_session(self, session_id: str) -> AgentSession | None:
        runtime_session = self.session.scalar(
            _transition_session_statement(
                session_id,
                dialect_name=self.session.get_bind().dialect.name,
            )
        )
        if runtime_session is None:
            return None
        if runtime_session.status == "completed":
            raise AgentSessionTransitionError("已完成的 Agent 会话不能重试")
        if runtime_session.status not in RETRYABLE_SESSION_STATUSES:
            raise AgentSessionTransitionError("当前 Agent 会话状态不允许重试")
        retryable_task_ids = list(
            self.session.scalars(
                _resettable_tasks_statement(
                    session_id,
                    dialect_name=self.session.get_bind().dialect.name,
                )
            )
        )
        if not retryable_task_ids:
            raise AgentSessionTransitionError("该 Agent 会话没有可重试任务")
        now = self._now()
        failed_runs = list(
            self.session.scalars(
                select(CollectionRun).where(
                    CollectionRun.agent_task_id.in_(retryable_task_ids),
                    CollectionRun.status == "failed",
                )
            )
        )
        shadow_retry = (
            runtime_session.runtime_mode == "shadow"
            and len(failed_runs) == len(retryable_task_ids)
        )
        updated_session_id = self.session.execute(
            update(AgentSession)
            .where(
                AgentSession.session_id == session_id,
                AgentSession.version == runtime_session.version,
                AgentSession.status.in_(RETRYABLE_SESSION_STATUSES),
            )
            .values(
                status="running" if shadow_retry else "waiting_retry",
                version=runtime_session.version + 1,
                updated_at=now,
                ended_at=None,
            )
            .execution_options(synchronize_session=False)
            .returning(AgentSession.session_id)
        ).scalar_one_or_none()
        if updated_session_id is None:
            self.session.rollback()
            raise AgentSessionTransitionError("Agent 会话状态已变化，请刷新后重试")
        for run in failed_runs:
            run.status = "queued"
            run.total_assets = 0
            run.success_assets = 0
            run.failed_assets = 0
            run.error_summary = None
            run.started_at = None
            run.ended_at = None
            run.last_enqueued_at = None
            run.lease_token = None
            run.heartbeat_at = None
            run.asset_results = []
            run.evidence_refs = []
            run.agent_event_id = new_agent_id("agevt_")
            run.agent_event_published_at = None
        reset_result = self.session.execute(
            update(AgentTask)
            .where(
                AgentTask.task_id.in_(retryable_task_ids),
                AgentTask.status.in_(RESETTABLE_TASK_STATUSES),
            )
            .values(
                status="waiting_external" if shadow_retry else "queued",
                attempts=0,
                next_attempt_at=None if shadow_retry else now,
                last_enqueued_at=None,
                lease_token=None,
                lease_expires_at=None,
                heartbeat_at=None,
                error_category=None,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        if reset_result.rowcount != len(retryable_task_ids):
            self.session.rollback()
            raise AgentSessionTransitionError("Agent 任务状态已变化，请刷新后重试")
        if shadow_retry:
            runs_by_task = {
                run.agent_task_id: run
                for run in failed_runs
                if run.agent_task_id is not None
            }
            for task_id in retryable_task_ids:
                run = runs_by_task.get(task_id)
                self.session.add(
                    AgentStep(
                        step_id=new_agent_id("agstep_"),
                        session_id=session_id,
                        task_id=task_id,
                        agent_type="observation",
                        status="waiting_external",
                        input_summary={},
                        output_summary={
                            "run_id": run.run_id if run is not None else "unavailable",
                            "status": "shadow_tracking",
                        },
                        started_at=now,
                    )
                )
            self.session.execute(
                update(AgentSession)
                .where(AgentSession.session_id == session_id)
                .values(step_count=AgentSession.step_count + len(retryable_task_ids))
                .execution_options(synchronize_session=False)
            )
        self.session.flush()
        self.session.expire_all()
        return self.session.get(AgentSession, updated_session_id)

    def update_session_status(
        self,
        session_id: str,
        status: str,
        *,
        expected_version: int,
    ) -> AgentSession | None:
        values: dict[str, Any] = {"status": status, "version": expected_version + 1}
        if status in TERMINAL_SESSION_STATUSES:
            values["ended_at"] = self._now()
        result = self.session.execute(
            update(AgentSession)
            .where(AgentSession.session_id == session_id, AgentSession.version == expected_version)
            .values(**values)
            .execution_options(synchronize_session=False)
            .returning(AgentSession.session_id)
        )
        updated_session_id = result.scalar_one_or_none()
        if updated_session_id is None:
            self.session.rollback()
            return None
        self.session.commit()
        self.session.expire_all()
        return self.session.get(AgentSession, updated_session_id)

    def append_event(self, envelope: AgentEventEnvelope) -> AgentEvent:
        existing = self.session.get(AgentEvent, envelope.event_id)
        if existing is not None:
            return existing

        for _ in range(3):
            session_record = self._load_session_for_event(envelope.session_id)
            if session_record is None:
                raise ValueError(f"agent session does not exist: {envelope.session_id}")
            sequence = session_record.next_event_sequence
            update_result = self.session.execute(
                update(AgentSession)
                .where(
                    AgentSession.session_id == envelope.session_id,
                    AgentSession.version == session_record.version,
                )
                .values(next_event_sequence=sequence + 1, version=session_record.version + 1)
                .execution_options(synchronize_session=False)
                .returning(AgentSession.session_id)
            )
            if update_result.scalar_one_or_none() is None:
                self.session.rollback()
                continue
            record = AgentEvent(
                event_id=envelope.event_id,
                session_id=envelope.session_id,
                sequence=sequence,
                event_type=envelope.event_type,
                producer=envelope.producer,
                payload=envelope.payload,
                correlation_id=envelope.correlation_id,
                causation_id=envelope.causation_id,
                created_at=envelope.occurred_at,
            )
            self.session.add(record)
            try:
                self.session.commit()
            except IntegrityError:
                self.session.rollback()
                replay = self.session.get(AgentEvent, envelope.event_id)
                if replay is not None:
                    return replay
                continue
            self.session.refresh(record)
            return record
        raise RuntimeError(f"could not append agent event after concurrent session updates: {envelope.session_id}")

    def _load_session_for_event(self, session_id: str) -> AgentSession | None:
        statement = select(AgentSession).where(AgentSession.session_id == session_id)
        if self.session.bind is not None and self.session.bind.dialect.name == "postgresql":
            statement = statement.with_for_update()
        return self.session.scalar(statement)


def _resettable_tasks_statement(session_id: str, *, dialect_name: str):
    statement = (
        select(AgentTask.task_id)
        .where(
            AgentTask.session_id == session_id,
            AgentTask.status.in_(RESETTABLE_TASK_STATUSES),
        )
        .order_by(AgentTask.task_id)
    )
    if dialect_name == "postgresql":
        statement = statement.with_for_update()
    return statement


def _transition_session_statement(session_id: str, *, dialect_name: str):
    statement = select(AgentSession).where(AgentSession.session_id == session_id)
    if dialect_name == "postgresql":
        statement = statement.with_for_update()
    return statement


def _claimed_task(task: AgentTask, step_id: str) -> ClaimedAgentTask:
    assert task.lease_token is not None
    assert task.lease_expires_at is not None
    return ClaimedAgentTask(
        task_id=task.task_id,
        session_id=task.session_id,
        agent_type=task.agent_type,
        objective=task.objective,
        input_refs=task.input_refs,
        priority=task.priority,
        attempts=task.attempts,
        step_id=step_id,
        lease_token=task.lease_token,
        lease_expires_at=task.lease_expires_at,
    )


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def aggregate_agent_session_status(
    session: Session,
    runtime_session: AgentSession,
    *,
    now: datetime,
) -> str:
    previous_status = runtime_session.status
    previous_ended_at = runtime_session.ended_at
    statuses = list(
        session.scalars(
            select(AgentTask.status).where(
                AgentTask.session_id == runtime_session.session_id
            )
        )
    )
    active_statuses = {"queued", "claimed", "running", "waiting_external", "retryable"}
    if any(status in active_statuses for status in statuses):
        target_status = "waiting_retry" if "retryable" in statuses else "running"
        runtime_session.ended_at = None
    elif "failed" in statuses:
        target_status = "failed"
        runtime_session.ended_at = now
    elif statuses and all(status == "cancelled" for status in statuses):
        target_status = "cancelled"
        runtime_session.ended_at = now
    else:
        target_status = "completed"
        runtime_session.ended_at = now
    runtime_session.status = target_status
    if (
        previous_status != runtime_session.status
        or previous_ended_at != runtime_session.ended_at
    ):
        runtime_session.version += 1
    return target_status
