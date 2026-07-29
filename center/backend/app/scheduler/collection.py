from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from center.backend.app.agents.observation import (
    create_manual_observation_task,
    recover_observation_events,
)
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.modes import (
    normalize_agent_runtime_mode,
    observation_agent_takes_over,
)
from center.backend.app.models import AgentTask, CollectionJob, CollectionRun
from center.backend.app.services.audit import record_audit
from center.backend.app.services.collection_jobs import ActiveCollectionRunConflict, CollectionRunRepository


ACTIVE_RUN_STATUSES = ("queued", "running")


def dispatch_due_collection_jobs(
    session: Session,
    now: datetime,
    enqueue: Callable[[str], None],
    *,
    agent_enqueue: Callable[[str], None] | None = None,
    runtime_mode: str = "off",
    recovery_after_seconds: int = 120,
    running_lease_seconds: int = 300,
) -> list[str]:
    now_utc = _as_utc(now)
    normalized_mode = normalize_agent_runtime_mode(runtime_mode)
    agent_takeover = observation_agent_takes_over(normalized_mode)
    recover_observation_events(session)
    _recover_stale_running_runs(session, now_utc, running_lease_seconds)
    recovery_cutoff = now_utc - timedelta(seconds=max(60, recovery_after_seconds))
    pending_publications = [
        (run.run_id, run.job_id, run.trigger_source)
        for run in session.scalars(
            select(CollectionRun)
            .outerjoin(AgentTask, AgentTask.task_id == CollectionRun.agent_task_id)
            .where(
                CollectionRun.status == "queued",
                (CollectionRun.last_enqueued_at.is_(None) | (CollectionRun.last_enqueued_at <= recovery_cutoff)),
                (
                    CollectionRun.agent_task_id.is_(None)
                    | (AgentTask.status == "waiting_external")
                ),
            )
            .order_by(CollectionRun.run_id)
        )
    ]
    session.commit()

    processed_job_ids: set[str] = set()
    pending_agent_publications: list[tuple[str, str]] = []
    while True:
        statement = _due_jobs_statement(
            now_utc,
            processed_job_ids,
            dialect_name=session.get_bind().dialect.name,
        )
        job = session.scalar(statement)
        if job is None:
            session.rollback()
            break
        job_id = job.job_id
        processed_job_ids.add(job_id)
        try:
            next_run_at = _next_run_at(job, now_utc)
            job.next_run_at = next_run_at
            if normalized_mode == "off":
                run = CollectionRunRepository(session).create_queued(job_id, "schedule")
            else:
                task, run = create_manual_observation_task(
                    session,
                    job,
                    runtime_mode=normalized_mode,
                    trigger_source="schedule",
                )
        except (ActiveCollectionRunConflict, IntegrityError):
            _record_schedule_skip(session, job_id, next_run_at)
        except Exception as exc:
            session.rollback()
            _record_job_failure(session, job_id, exc)
        else:
            if not agent_takeover:
                pending_publications.append((run.run_id, run.job_id, run.trigger_source))
            else:
                pending_agent_publications.append((task.task_id, run.run_id))

    dispatched_run_ids: list[str] = []
    for run_id, job_id, trigger_source in pending_publications:
        if not CollectionRunRepository(session).claim_enqueue(
            run_id,
            now_utc,
            stale_before=recovery_cutoff,
        ):
            continue
        try:
            enqueue(run_id)
        except Exception as exc:
            session.rollback()
            CollectionRunRepository(session).release_enqueue_claim(run_id, now_utc)
            record_audit(
                session,
                "collection_enqueue_failed",
                {
                    "job_id": job_id,
                    "run_id": run_id,
                    "trigger_source": trigger_source,
                    "error_type": type(exc).__name__,
                },
                source="scheduler",
                result="failed",
            )
            continue
        dispatched_run_ids.append(run_id)

    if agent_takeover and agent_enqueue is None:
        raise RuntimeError("agent enqueue is required when Agent Runtime is enabled")
    for task_id, run_id in pending_agent_publications:
        try:
            assert agent_enqueue is not None
            agent_enqueue(task_id)
            AgentRuntimeRepository(session).mark_task_enqueued(task_id, now_utc)
        except Exception as exc:
            session.rollback()
            record_audit(
                session,
                "agent_task_enqueue_failed",
                {"task_id": task_id, "run_id": run_id, "error_type": type(exc).__name__},
                source="scheduler",
                result="failed",
            )
            session.commit()
            continue
        dispatched_run_ids.append(run_id)

    session.commit()
    return dispatched_run_ids


def _recover_stale_running_runs(session: Session, now: datetime, lease_seconds: int) -> None:
    cutoff = now - timedelta(seconds=max(60, lease_seconds))
    stale_predicate = (
        (CollectionRun.heartbeat_at.is_not(None) & (CollectionRun.heartbeat_at <= cutoff))
        | (
            CollectionRun.heartbeat_at.is_(None)
            & CollectionRun.started_at.is_not(None)
            & (CollectionRun.started_at <= cutoff)
        )
    )
    recovered = list(
        session.execute(
            update(CollectionRun)
            .where(CollectionRun.status == "running", stale_predicate)
            .values(
                status="queued",
                started_at=None,
                heartbeat_at=None,
                lease_token=None,
                last_enqueued_at=None,
                error_summary=None,
            )
            .returning(CollectionRun.run_id, CollectionRun.job_id)
        )
    )
    for run_id, job_id in recovered:
        record_audit(session, "collection_running_lease_recovered", {"job_id": job_id, "run_id": run_id}, source="scheduler")
    session.commit()


def _due_jobs_statement(
    now: datetime,
    processed_job_ids: set[str],
    *,
    dialect_name: str,
):
    statement = (
        select(CollectionJob)
        .where(
            CollectionJob.enabled.is_(True),
            CollectionJob.schedule != "manual",
            CollectionJob.next_run_at.is_not(None),
            CollectionJob.next_run_at <= now,
        )
        .order_by(CollectionJob.next_run_at, CollectionJob.job_id)
        .limit(1)
    )
    if processed_job_ids:
        statement = statement.where(CollectionJob.job_id.not_in(sorted(processed_job_ids)))
    if dialect_name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    return statement


def _record_schedule_skip(session: Session, job_id: str, next_run_at: datetime) -> None:
    job = session.get(CollectionJob, job_id)
    if job is not None:
        job.next_run_at = next_run_at
    active_run = session.scalar(
        select(CollectionRun)
        .where(CollectionRun.job_id == job_id, CollectionRun.status.in_(ACTIVE_RUN_STATUSES))
        .order_by(CollectionRun.run_id)
        .limit(1)
    )
    payload: dict[str, str] = {
        "job_id": job_id,
        "reason": "active_collection_run",
    }
    if active_run is not None:
        payload.update(active_run_id=active_run.run_id, active_status=active_run.status)
    record_audit(session, "collection_schedule_skipped", payload, source="scheduler", result="skipped")
    session.commit()


def _record_job_failure(session: Session, job_id: str, exc: Exception) -> None:
    record_audit(
        session,
        "collection_schedule_job_failed",
        {"job_id": job_id, "error_type": type(exc).__name__},
        source="scheduler",
        result="failed",
    )
    session.commit()


def _next_run_at(job: CollectionJob, now: datetime) -> datetime:
    zone = ZoneInfo(job.timezone)
    trigger = CronTrigger.from_crontab(job.schedule, timezone=zone)
    local_now = now.astimezone(zone)
    next_fire = trigger.get_next_fire_time(None, local_now + timedelta(microseconds=1))
    if next_fire is None:
        raise ValueError(f"collection schedule has no next fire time: {job.job_id}")
    return next_fire.astimezone(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = ["dispatch_due_collection_jobs"]
