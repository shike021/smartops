from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select
from sqlalchemy.orm import Session

from center.backend.app.models import CollectionJob, CollectionRun, SystemAuditLog


ACTIVE_RUN_STATUSES = ("queued", "running")


def dispatch_due_collection_jobs(
    session: Session,
    now: datetime,
    enqueue: Callable[[str], None],
) -> list[str]:
    now_utc = _as_utc(now)
    pending_publications = [
        (run.run_id, run.job_id, run.trigger_source)
        for run in session.scalars(
            select(CollectionRun).where(CollectionRun.status == "queued").order_by(CollectionRun.run_id)
        )
    ]
    due_jobs = list(
        session.scalars(
            select(CollectionJob)
            .where(
                CollectionJob.enabled.is_(True),
                CollectionJob.schedule != "manual",
                CollectionJob.next_run_at.is_not(None),
                CollectionJob.next_run_at <= now_utc,
            )
            .order_by(CollectionJob.next_run_at, CollectionJob.job_id)
        )
    )
    existing_run_ids = set(session.scalars(select(CollectionRun.run_id)))
    next_run_number = len(existing_run_ids) + 1

    for job in due_jobs:
        active_run = session.scalar(
            select(CollectionRun)
            .where(CollectionRun.job_id == job.job_id, CollectionRun.status.in_(ACTIVE_RUN_STATUSES))
            .order_by(CollectionRun.run_id)
            .limit(1)
        )
        job.next_run_at = _next_run_at(job, now_utc)
        if active_run is not None:
            session.add(
                SystemAuditLog(
                    event_type="collection_schedule_skipped",
                    payload={
                        "job_id": job.job_id,
                        "active_run_id": active_run.run_id,
                        "active_status": active_run.status,
                        "reason": "active_collection_run",
                    },
                )
            )
            continue

        run_id, next_run_number = _next_run_id(existing_run_ids, next_run_number)
        run = CollectionRun(
            run_id=run_id,
            job_id=job.job_id,
            status="queued",
            trigger_source="schedule",
            total_assets=0,
            success_assets=0,
            failed_assets=0,
            error_summary=None,
            started_at=None,
            ended_at=None,
        )
        session.add(run)
        pending_publications.append((run.run_id, run.job_id, run.trigger_source))

    session.commit()

    dispatched_run_ids: list[str] = []
    for run_id, job_id, trigger_source in pending_publications:
        try:
            enqueue(run_id)
        except Exception as exc:
            session.add(
                SystemAuditLog(
                    event_type="collection_enqueue_failed",
                    payload={
                        "job_id": job_id,
                        "run_id": run_id,
                        "trigger_source": trigger_source,
                        "error": str(exc),
                    },
                )
            )
            continue
        dispatched_run_ids.append(run_id)

    session.commit()
    return dispatched_run_ids


def _next_run_at(job: CollectionJob, now: datetime) -> datetime:
    zone = ZoneInfo(job.timezone)
    trigger = CronTrigger.from_crontab(job.schedule, timezone=zone)
    local_now = now.astimezone(zone)
    next_fire = trigger.get_next_fire_time(None, local_now + timedelta(microseconds=1))
    if next_fire is None:
        raise ValueError(f"collection schedule has no next fire time: {job.job_id}")
    return next_fire.astimezone(timezone.utc)


def _next_run_id(existing_run_ids: set[str], next_run_number: int) -> tuple[str, int]:
    while True:
        run_id = f"run_{next_run_number:06d}"
        next_run_number += 1
        if run_id not in existing_run_ids:
            existing_run_ids.add(run_id)
            return run_id, next_run_number


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = ["dispatch_due_collection_jobs"]
