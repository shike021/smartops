from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from center.backend.app.models import Asset, AssetDiscoveryJob
from center.backend.app.services.audit import record_audit


def dispatch_asset_discovery_jobs(
    session: Session,
    now: datetime,
    enqueue: Callable[[str], None],
    *,
    job_ids: Collection[str] | None = None,
    recovery_after_seconds: int = 120,
) -> list[str]:
    current = _as_utc(now)
    stale_before = current - timedelta(seconds=max(60, recovery_after_seconds))
    _recover_expired_leases(session, current)

    predicate = (AssetDiscoveryJob.status == "queued") & (
        AssetDiscoveryJob.last_enqueued_at.is_(None)
        | (AssetDiscoveryJob.last_enqueued_at <= stale_before)
    )
    statement = select(AssetDiscoveryJob.job_id).where(predicate)
    if job_ids is not None:
        statement = statement.where(AssetDiscoveryJob.job_id.in_(set(job_ids)))
    statement = statement.order_by(AssetDiscoveryJob.created_at, AssetDiscoveryJob.job_id)
    if session.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    candidates = list(session.scalars(statement))
    session.commit()

    dispatched: list[str] = []
    for job_id in candidates:
        claimed = session.execute(
            update(AssetDiscoveryJob)
            .where(AssetDiscoveryJob.job_id == job_id, predicate)
            .values(last_enqueued_at=current, updated_at=current)
            .execution_options(synchronize_session=False)
            .returning(AssetDiscoveryJob.job_id)
        ).scalar_one_or_none()
        if claimed is None:
            session.rollback()
            continue
        session.commit()
        session.expire_all()
        try:
            enqueue(job_id)
        except Exception as exc:
            session.rollback()
            session.execute(
                update(AssetDiscoveryJob)
                .where(
                    AssetDiscoveryJob.job_id == job_id,
                    AssetDiscoveryJob.status == "queued",
                    AssetDiscoveryJob.last_enqueued_at == current,
                )
                .values(last_enqueued_at=None, updated_at=current)
                .execution_options(synchronize_session=False)
            )
            record_audit(
                session,
                "asset_discovery_enqueue_failed",
                {"job_id": job_id, "error_type": type(exc).__name__},
                source="scheduler",
                action="asset.discovery.publish",
                object_type="asset_discovery_job",
                object_id=job_id,
                result="failed",
                summary="资产登录探测任务发布失败，等待自动恢复",
            )
            session.commit()
            session.expire_all()
            continue
        dispatched.append(job_id)
    return dispatched


def _recover_expired_leases(session: Session, now: datetime) -> None:
    statement = (
        select(AssetDiscoveryJob)
        .where(
            AssetDiscoveryJob.status == "running",
            AssetDiscoveryJob.lease_expires_at.is_not(None),
            AssetDiscoveryJob.lease_expires_at < now,
        )
        .order_by(AssetDiscoveryJob.created_at, AssetDiscoveryJob.job_id)
    )
    if session.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    for job in session.scalars(statement):
        job.lease_token = None
        job.lease_expires_at = None
        job.last_enqueued_at = None
        job.updated_at = now
        job.failure_category = "worker_lease_expired"
        if job.attempts < job.max_attempts:
            job.status = "queued"
        else:
            job.status = "failed"
            job.completed_at = now
            asset = session.get(Asset, job.asset_id)
            if asset is not None:
                asset.health_status = "unreachable"
    session.commit()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = ["dispatch_asset_discovery_jobs"]
