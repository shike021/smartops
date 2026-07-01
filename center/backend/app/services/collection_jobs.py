from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from center.backend.app.models import Asset, CollectionJob, CollectionRun
from center.backend.app.schemas import CollectionJobCreate


class CollectionJobRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list(self) -> list[CollectionJob]:
        return list(self.session.scalars(select(CollectionJob).order_by(CollectionJob.created_at, CollectionJob.job_id)))

    def get(self, job_id: str) -> CollectionJob | None:
        return self.session.get(CollectionJob, job_id)

    def missing_asset_ids(self, asset_ids: list[str]) -> list[str]:
        if not asset_ids:
            return []
        existing = set(self.session.scalars(select(Asset.asset_id).where(Asset.asset_id.in_(asset_ids))))
        return [asset_id for asset_id in asset_ids if asset_id not in existing]

    def create(self, payload: CollectionJobCreate) -> CollectionJob:
        job = CollectionJob(
            job_id=self._next_job_id(),
            name=payload.name,
            asset_ids=payload.asset_ids,
            template_id=payload.template_id,
            schedule=payload.schedule,
            enabled=True,
        )
        self.session.add(job)
        self.session.commit()
        self.session.refresh(job)
        return job

    def _next_job_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(CollectionJob)) or 0)
        return f"job_{count + 1:06d}"


class CollectionRunRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create_queued(self, job_id: str) -> CollectionRun:
        run = CollectionRun(
            run_id=self._next_run_id(),
            job_id=job_id,
            status="queued",
            started_at=datetime.now(timezone.utc),
            ended_at=None,
        )
        self.session.add(run)
        self.session.commit()
        self.session.refresh(run)
        return run

    def _next_run_id(self) -> str:
        count = int(self.session.scalar(select(func.count()).select_from(CollectionRun)) or 0)
        return f"run_{count + 1:06d}"


def collection_job_to_dict(job: CollectionJob) -> dict[str, object]:
    return {
        "job_id": job.job_id,
        "name": job.name,
        "asset_ids": job.asset_ids or [],
        "template_id": job.template_id,
        "schedule": job.schedule,
        "enabled": job.enabled,
        "created_at": _iso(job.created_at),
    }


def collection_run_to_dict(run: CollectionRun) -> dict[str, object]:
    return {
        "run_id": run.run_id,
        "job_id": run.job_id,
        "status": run.status,
        "started_at": _iso(run.started_at),
        "ended_at": _iso(run.ended_at),
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
