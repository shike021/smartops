from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from center.backend.app.models import (
    ACTIVE_COLLECTION_RUN_INDEX_NAME,
    AgentTask,
    Asset,
    CollectionJob,
    CollectionRun,
)

if TYPE_CHECKING:
    from center.backend.app.schemas import CollectionJobCreate


class InvalidCollectionScheduleError(ValueError):
    pass


class InvalidCollectionTimezoneError(ValueError):
    pass


class ActiveCollectionRunConflict(RuntimeError):
    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        super().__init__(f"collection job already has an active run: {job_id}")


DEFAULT_COLLECTION_TIMEZONE = "Asia/Shanghai"
TERMINAL_COLLECTION_RUN_STATUSES = {"success", "partial_failure", "failed", "cancelled"}


def validate_collection_schedule(schedule: str, timezone_name: str) -> datetime | None:
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise InvalidCollectionTimezoneError("采集计划时区无效") from exc

    if schedule == "manual":
        return None

    try:
        trigger = CronTrigger.from_crontab(schedule, timezone=zone)
    except ValueError as exc:
        raise InvalidCollectionScheduleError("采集计划格式无效") from exc

    next_run_at = trigger.get_next_fire_time(None, datetime.now(zone))
    if next_run_at is None:
        raise InvalidCollectionScheduleError("采集计划格式无效")
    return next_run_at.astimezone(timezone.utc)


class CollectionJobRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[CollectionJob]:
        return list(
            self.session.scalars(
                select(CollectionJob)
                .where(
                    CollectionJob.job_id.not_like(
                        r"job\_agtask\_%",
                        escape="\\",
                    )
                )
                .order_by(CollectionJob.created_at, CollectionJob.job_id)
            )
        )

    def get(self, job_id: str) -> CollectionJob | None:
        return self.session.get(CollectionJob, job_id)

    def missing_asset_ids(self, asset_ids: list[str]) -> list[str]:
        if not asset_ids:
            return []
        existing = set(self.session.scalars(select(Asset.asset_id).where(Asset.asset_id.in_(asset_ids))))
        return [asset_id for asset_id in asset_ids if asset_id not in existing]

    def create(self, payload: CollectionJobCreate) -> CollectionJob:
        next_run_at = validate_collection_schedule(payload.schedule, payload.timezone)
        job = CollectionJob(
            job_id=self._next_job_id(),
            name=payload.name,
            asset_ids=payload.asset_ids,
            template_id=payload.template_id,
            schedule=payload.schedule,
            timezone=payload.timezone,
            next_run_at=next_run_at,
            last_run_at=None,
            enabled=True,
        )
        self.session.add(job)
        self.session.commit()
        self.session.refresh(job)
        return job

    def set_enabled(self, job_id: str, enabled: bool) -> CollectionJob | None:
        if job_id.startswith("job_agtask_"):
            return None
        job = self.get(job_id)
        if job is None:
            return None
        job.enabled = enabled
        job.next_run_at = validate_collection_schedule(job.schedule, job.timezone) if enabled else None
        self.session.commit()
        self.session.refresh(job)
        return job

    def _next_job_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(CollectionJob)) or 0)
        return f"job_{count + 1:06d}"


class CollectionRunRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[CollectionRun]:
        return list(
            self.session.scalars(
                select(CollectionRun).order_by(
                    CollectionRun.started_at.desc().nullslast(),
                    CollectionRun.run_id.desc(),
                )
            )
        )

    def get(self, run_id: str) -> CollectionRun | None:
        return self.session.get(CollectionRun, run_id)

    def create_queued(
        self,
        job_id: str,
        trigger_source: str,
        *,
        agent_task_id: str | None = None,
        agent_event_id: str | None = None,
        requested_checks: list[str] | None = None,
    ) -> CollectionRun:
        if agent_task_id is not None:
            existing = self.session.scalar(
                select(CollectionRun).where(CollectionRun.agent_task_id == agent_task_id)
            )
            if existing is not None:
                return existing
        run = CollectionRun(
            run_id=self._next_run_id(),
            job_id=job_id,
            status="queued",
            trigger_source=trigger_source,
            total_assets=0,
            success_assets=0,
            failed_assets=0,
            error_summary=None,
            agent_task_id=agent_task_id,
            agent_event_id=agent_event_id,
            requested_checks=requested_checks or [],
            asset_results=[],
            evidence_refs=[],
            started_at=None,
            ended_at=None,
        )
        self.session.add(run)
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            if agent_task_id is not None:
                existing = self.session.scalar(
                    select(CollectionRun).where(CollectionRun.agent_task_id == agent_task_id)
                )
                if existing is not None:
                    return existing
            if _is_active_collection_run_conflict(exc):
                raise ActiveCollectionRunConflict(job_id) from exc
            raise
        self.session.refresh(run)
        return run

    def claim(self, run_id: str) -> CollectionRun | None:
        started_at = datetime.now(timezone.utc)
        lease_token = uuid4().hex
        agent_task_ready = (
            select(AgentTask.task_id)
            .where(
                AgentTask.task_id == CollectionRun.agent_task_id,
                AgentTask.status == "waiting_external",
            )
            .exists()
        )
        result = self.session.execute(
            update(CollectionRun)
            .where(
                CollectionRun.run_id == run_id,
                CollectionRun.status == "queued",
                CollectionRun.agent_task_id.is_(None) | agent_task_ready,
            )
            .values(
                status="running",
                started_at=started_at,
                heartbeat_at=started_at,
                lease_token=lease_token,
            )
            .returning(CollectionRun.run_id)
        )
        claimed_run_id = result.scalar_one_or_none()
        if claimed_run_id is None:
            self.session.rollback()
            return None
        self.session.commit()
        return self.session.get(CollectionRun, claimed_run_id)

    def heartbeat(self, run_id: str, lease_token: str) -> bool:
        heartbeat_at = datetime.now(timezone.utc)
        result = self.session.execute(
            update(CollectionRun)
            .where(
                CollectionRun.run_id == run_id,
                CollectionRun.status == "running",
                CollectionRun.lease_token == lease_token,
            )
            .values(heartbeat_at=heartbeat_at)
            .returning(CollectionRun.run_id)
        )
        heartbeat_run_id = result.scalar_one_or_none()
        if heartbeat_run_id is None:
            self.session.rollback()
            return False
        self.session.commit()
        return True

    def mark_enqueued(self, run_id: str, enqueued_at: datetime) -> bool:
        result = self.session.execute(
            update(CollectionRun)
            .where(CollectionRun.run_id == run_id, CollectionRun.status == "queued")
            .values(last_enqueued_at=enqueued_at)
            .returning(CollectionRun.run_id)
        )
        marked_run_id = result.scalar_one_or_none()
        self.session.commit()
        return marked_run_id is not None

    def claim_enqueue(self, run_id: str, enqueued_at: datetime, *, stale_before: datetime) -> bool:
        result = self.session.execute(
            update(CollectionRun)
            .where(
                CollectionRun.run_id == run_id,
                CollectionRun.status == "queued",
                (
                    CollectionRun.last_enqueued_at.is_(None)
                    | (CollectionRun.last_enqueued_at <= stale_before)
                ),
            )
            .values(last_enqueued_at=enqueued_at)
            .returning(CollectionRun.run_id)
        )
        claimed_run_id = result.scalar_one_or_none()
        if claimed_run_id is None:
            self.session.rollback()
            return False
        self.session.commit()
        return True

    def release_enqueue_claim(self, run_id: str, enqueued_at: datetime) -> None:
        self.session.execute(
            update(CollectionRun)
            .where(
                CollectionRun.run_id == run_id,
                CollectionRun.status == "queued",
                CollectionRun.last_enqueued_at == enqueued_at,
            )
            .values(last_enqueued_at=None)
        )
        self.session.commit()

    def finish(
        self,
        run_id: str,
        status: str,
        total_assets: int,
        success_assets: int,
        failed_assets: int,
        error_summary: str | None = None,
        lease_token: str | None = None,
        asset_results: list[dict[str, object]] | None = None,
        evidence_refs: list[str] | None = None,
    ) -> CollectionRun | None:
        if status not in TERMINAL_COLLECTION_RUN_STATUSES:
            return None
        ended_at = datetime.now(timezone.utc)
        statement = update(CollectionRun).where(
            CollectionRun.run_id == run_id,
            CollectionRun.status == "running",
        )
        if lease_token is not None:
            statement = statement.where(CollectionRun.lease_token == lease_token)
        result = self.session.execute(
            statement
            .values(
                status=status,
                total_assets=total_assets,
                success_assets=success_assets,
                failed_assets=failed_assets,
                error_summary=error_summary,
                asset_results=asset_results or [],
                evidence_refs=evidence_refs or [],
                ended_at=ended_at,
                heartbeat_at=ended_at,
                lease_token=None,
            )
            .returning(CollectionRun.run_id)
        )
        finished_run_id = result.scalar_one_or_none()
        if finished_run_id is None:
            self.session.rollback()
            return None
        self.session.commit()
        return self.session.get(CollectionRun, finished_run_id)

    def _next_run_id(self) -> str:
        return f"run_{uuid4().hex}"


def _is_active_collection_run_conflict(exc: IntegrityError) -> bool:
    original = getattr(exc, "orig", None)
    diagnostic = getattr(original, "diag", None)
    if getattr(diagnostic, "constraint_name", None) == ACTIVE_COLLECTION_RUN_INDEX_NAME:
        return True
    message = str(original or exc)
    return (
        ACTIVE_COLLECTION_RUN_INDEX_NAME in message
        or "UNIQUE constraint failed: collection_runs.job_id" in message
    )


def collection_job_to_dict(job: CollectionJob) -> dict[str, object]:
    return {
        "job_id": job.job_id,
        "name": job.name,
        "asset_ids": job.asset_ids or [],
        "template_id": job.template_id,
        "schedule": job.schedule,
        "timezone": job.timezone,
        "next_run_at": _iso(job.next_run_at),
        "last_run_at": _iso(job.last_run_at),
        "enabled": job.enabled,
        "created_at": _iso(job.created_at),
    }


def collection_run_to_dict(run: CollectionRun) -> dict[str, object]:
    return {
        "run_id": run.run_id,
        "job_id": run.job_id,
        "status": run.status,
        "trigger_source": run.trigger_source,
        "total_assets": run.total_assets,
        "success_assets": run.success_assets,
        "failed_assets": run.failed_assets,
        "started_at": _iso(run.started_at),
        "ended_at": _iso(run.ended_at),
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
