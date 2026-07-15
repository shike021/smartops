from __future__ import annotations

import os
from datetime import datetime, timezone

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims
from center.backend.app.db.session import SessionLocal, engine, initialize_database
from center.backend.app.models import SystemAuditLog
from center.backend.app.scheduler.collection import dispatch_due_collection_jobs
from center.backend.app.services.assets import AssetRepository
from center.backend.app.services.cloud_heartbeat import (
    CloudHeartbeatClient,
    CloudHeartbeatError,
    CloudHeartbeatResult,
    HTTPCloudHeartbeatClient,
)
from center.backend.app.services.licenses import LicenseStatusRepository
from center.backend.app.worker.collection import enqueue_collection_run


class SchedulerHeartbeatError(RuntimeError):
    pass


def run_heartbeat_cycle(
    session: Session,
    client: CloudHeartbeatClient,
    center_version: str,
) -> CloudHeartbeatResult:
    repository = LicenseStatusRepository(session)
    record = repository.latest()
    if record is None:
        raise SchedulerHeartbeatError("本地中心尚未激活许可证")
    claims = LicenseClaims.from_payload(record.token_payload)
    signed_token = repository.get_signed_license_token(record.installation_id)
    if not signed_token:
        raise SchedulerHeartbeatError("本地安装令牌缺失，请重新激活许可证")

    result = client.send(
        installation_id=claims.installation_id,
        signed_token=signed_token,
        asset_count=AssetRepository(session).count(),
        center_version=center_version,
        enabled_features=list(claims.enabled_features),
    )
    repository.upsert(claims, result.status, _parse_cloud_time(result.last_heartbeat_at))
    return result


def _scheduled_heartbeat() -> None:
    initialize_database(engine)
    client = HTTPCloudHeartbeatClient(os.getenv("SMARTOPS_CLOUD_URL", "http://localhost:8001"))
    with SessionLocal() as session:
        try:
            run_heartbeat_cycle(session, client, os.getenv("SMARTOPS_CENTER_VERSION", "0.1.0"))
        except (CloudHeartbeatError, SchedulerHeartbeatError, ValueError) as exc:
            session.add(SystemAuditLog(event_type="license_heartbeat_failed", payload={"error": str(exc), "source": "scheduler"}))
            session.commit()


def _scheduled_collection() -> None:
    try:
        with SessionLocal() as session:
            try:
                initialize_database(engine)
                dispatch_due_collection_jobs(session, datetime.now(timezone.utc), enqueue_collection_run)
            except Exception as exc:
                session.rollback()
                try:
                    session.add(
                        SystemAuditLog(
                            event_type="collection_schedule_cycle_failed",
                            payload={"source": "scheduler", "error_type": type(exc).__name__},
                        )
                    )
                    session.commit()
                except Exception:
                    session.rollback()
    except Exception:
        return


def main() -> None:
    interval_seconds = max(60, int(os.getenv("SMARTOPS_HEARTBEAT_INTERVAL_SECONDS", "900")))
    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(
        _scheduled_heartbeat,
        "interval",
        seconds=interval_seconds,
        id="smartops-cloud-heartbeat",
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        _scheduled_collection,
        "interval",
        seconds=30,
        id="smartops-collection-dispatch",
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.start()


def _parse_cloud_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


if __name__ == "__main__":
    main()
