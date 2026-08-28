from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from center.backend.app.models import ActionRun, AgentSession, AgentStep, AgentTask, ExecutionTask
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.services.audit import record_audit


def dispatch_agent_tasks(
    session: Session,
    now: datetime,
    enqueue: Callable[[str], None],
    *,
    recovery_after_seconds: int = 120,
) -> list[str]:
    now_utc = _as_utc(now)
    stale_before = now_utc - timedelta(seconds=max(60, recovery_after_seconds))
    _recover_expired_leases(session, now_utc)

    statement = _dispatchable_tasks_statement(
        now_utc,
        stale_before,
        dialect_name=session.get_bind().dialect.name,
    )
    task_ids = list(session.scalars(statement))
    session.commit()

    dispatched: list[str] = []
    for task_id in task_ids:
        if not _claim_publication(session, task_id, now_utc, stale_before):
            continue
        try:
            enqueue(task_id)
        except Exception as exc:
            session.rollback()
            _release_publication(session, task_id, now_utc)
            record_audit(
                session,
                "agent_task_enqueue_failed",
                {"task_id": task_id, "error_type": type(exc).__name__},
                source="scheduler",
                result="failed",
            )
            session.commit()
            continue
        dispatched.append(task_id)
    return dispatched


def _dispatchable_tasks_statement(now: datetime, stale_before: datetime, *, dialect_name: str):
    statement = (
        select(AgentTask.task_id)
        .where(
            _dispatchable_task_predicate(now, stale_before),
        )
        .order_by(AgentTask.priority, AgentTask.created_at, AgentTask.task_id)
    )
    if dialect_name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    return statement


def _dispatchable_task_predicate(now: datetime, stale_before: datetime):
    queued_publication_due = AgentTask.last_enqueued_at.is_(None) | (AgentTask.last_enqueued_at <= stale_before)
    retry_publication_due = (
        AgentTask.last_enqueued_at.is_(None)
        | (AgentTask.last_enqueued_at < AgentTask.next_attempt_at)
        | (AgentTask.last_enqueued_at <= stale_before)
    )
    return ((AgentTask.status == "queued") & queued_publication_due) | (
        (AgentTask.status == "retryable")
        & (AgentTask.next_attempt_at <= now)
        & retry_publication_due
    )


def _expired_leases_statement(now: datetime, *, dialect_name: str):
    statement = (
        select(
            AgentTask.task_id,
            AgentTask.attempts,
            AgentTask.max_attempts,
            AgentTask.agent_type,
            AgentTask.input_refs,
        )
        .where(
            AgentTask.status.in_(("claimed", "running")),
            AgentTask.lease_expires_at.is_not(None),
            AgentTask.lease_expires_at < now,
        )
        .order_by(AgentTask.priority, AgentTask.created_at, AgentTask.task_id)
    )
    if dialect_name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    return statement


def _recover_expired_leases(session: Session, now: datetime) -> None:
    expired_rows = list(
        session.execute(
            _expired_leases_statement(now, dialect_name=session.get_bind().dialect.name)
        )
    )
    retryable_task_ids = [row.task_id for row in expired_rows if row.attempts < row.max_attempts]
    exhausted_task_ids = [row.task_id for row in expired_rows if row.attempts >= row.max_attempts]
    _recover_expired_task_ids(session, retryable_task_ids, now, status="retryable", next_attempt_at=now)
    for task_id in exhausted_task_ids:
        AgentRuntimeRepository(session, now=lambda: now).terminally_fail_unleased_task(
            task_id,
            error_category="lease_expired",
            commit=False,
        )
    uncertain_execution_ids = [
        _mark_expired_execution_uncertain(session, row, now)
        for row in expired_rows
        if row.attempts >= row.max_attempts
        and row.agent_type == "execution_verification"
        and isinstance(row.input_refs, dict)
        and row.input_refs.get("workflow_kind") == "operator_execution"
    ]
    session.commit()
    session.expire_all()
    if any(uncertain_execution_ids):
        from center.backend.app.services.execution_workflow import ExecutionWorkflowRepository

        workflow = ExecutionWorkflowRepository(session)
        for execution_task_id in [value for value in uncertain_execution_ids if value]:
            workflow.append_event(
                execution_task_id,
                producer="execution_verification",
                event_type="execution.uncertain",
                payload={"error_category": "execution_lease_expired"},
                correlation_id=execution_task_id,
            )


def _mark_expired_execution_uncertain(session: Session, row, now: datetime) -> str | None:
    execution_task_id = str(row.input_refs.get("execution_task_id") or "")
    if not execution_task_id:
        return None
    record = session.get(ExecutionTask, execution_task_id)
    if record is None or record.status in {"completed", "failed", "uncertain", "cancelled"}:
        return None
    record.status = "uncertain"
    record.current_phase = "completed"
    record.failure_category = "execution_lease_expired"
    record.version += 1
    action = session.scalar(
        select(ActionRun)
        .where(ActionRun.agent_task_id == row.task_id)
        .order_by(ActionRun.created_at.desc())
        .limit(1)
    )
    if action is not None and action.status in {"queued", "running"}:
        action.status = "uncertain"
        action.ended_at = now
        action.result_summary = {
            "status": "uncertain",
            "error_category": "execution_lease_expired",
        }
        action.output_redacted = True
    return execution_task_id


def _recover_expired_task_ids(
    session: Session,
    task_ids: list[str],
    now: datetime,
    *,
    status: str,
    next_attempt_at: datetime | None,
) -> None:
    if not task_ids:
        return
    session.execute(
        update(AgentTask)
        .where(
            AgentTask.task_id.in_(task_ids),
            AgentTask.status.in_(("claimed", "running")),
            AgentTask.lease_expires_at.is_not(None),
            AgentTask.lease_expires_at < now,
        )
        .values(
            status=status,
            next_attempt_at=next_attempt_at,
            last_enqueued_at=None,
            lease_token=None,
            lease_expires_at=None,
            heartbeat_at=None,
            error_category="lease_expired",
        )
        .execution_options(synchronize_session=False)
    )
    session.execute(
        update(AgentStep)
        .where(
            AgentStep.task_id.in_(task_ids),
            AgentStep.status == "running",
        )
        .values(
            status="failed",
            output_summary={"error_category": "lease_expired"},
            ended_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if status == "retryable":
        session.execute(
            update(AgentSession)
            .where(
                AgentSession.session_id.in_(
                    select(AgentTask.session_id).where(AgentTask.task_id.in_(task_ids))
                ),
                AgentSession.status.not_in(
                    ("completed", "blocked", "failed", "cancelled")
                ),
            )
            .values(
                status="waiting_retry",
                ended_at=None,
                version=AgentSession.version + 1,
            )
            .execution_options(synchronize_session=False)
        )
    if status == "failed":
        session.execute(
            update(AgentSession)
            .where(
                AgentSession.session_id.in_(
                    select(AgentTask.session_id).where(AgentTask.task_id.in_(task_ids))
                ),
                AgentSession.status.not_in(
                    ("completed", "blocked", "failed", "cancelled")
                ),
            )
            .values(
                status="failed",
                ended_at=now,
                version=AgentSession.version + 1,
            )
            .execution_options(synchronize_session=False)
        )


def _claim_publication(session: Session, task_id: str, now: datetime, stale_before: datetime) -> bool:
    result = session.execute(
        update(AgentTask)
        .where(
            AgentTask.task_id == task_id,
            _dispatchable_task_predicate(now, stale_before),
        )
        .values(last_enqueued_at=now)
        .execution_options(synchronize_session=False)
        .returning(AgentTask.task_id)
    )
    claimed = result.scalar_one_or_none() is not None
    if claimed:
        session.commit()
        session.expire_all()
    else:
        session.rollback()
    return claimed


def _release_publication(session: Session, task_id: str, enqueued_at: datetime) -> None:
    session.execute(
        update(AgentTask)
        .where(AgentTask.task_id == task_id, AgentTask.last_enqueued_at == enqueued_at)
        .values(last_enqueued_at=None)
        .execution_options(synchronize_session=False)
    )
    session.commit()
    session.expire_all()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = ["dispatch_agent_tasks"]
