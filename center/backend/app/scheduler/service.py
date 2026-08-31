from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims
from center.backend.app.db.session import SessionLocal
from center.backend.app.scheduler.agents import dispatch_agent_tasks
from center.backend.app.scheduler.asset_discovery import dispatch_asset_discovery_jobs
from center.backend.app.scheduler.collection import dispatch_due_collection_jobs
from center.backend.app.services.assets import AssetRepository
from center.backend.app.services.cloud_heartbeat import (
    CloudHeartbeatClient,
    CloudHeartbeatError,
    CloudHeartbeatResult,
    HTTPCloudHeartbeatClient,
)
from center.backend.app.services.licenses import LicenseStatusRepository
from center.backend.app.services.notification_outbox import dispatch_notification_outbox
from center.backend.app.services.audit import record_audit
from center.backend.app.services.reports import WeeklyReportEmailEnqueuer, generate_scheduled_weekly_report
from center.backend.app.services.smtp_notifications import process_due_email_deliveries
from center.backend.app.worker.collection import enqueue_asset_discovery, enqueue_collection_run
from center.backend.app.agents.worker import enqueue_agent_task
from center.backend.app.agents.modes import configured_agent_runtime_mode
from center.backend.app.worker.notifications import enqueue_incident_notification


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
    client = HTTPCloudHeartbeatClient(os.getenv("SMARTOPS_CLOUD_URL", "http://localhost:8001"))
    with SessionLocal() as session:
        try:
            run_heartbeat_cycle(session, client, os.getenv("SMARTOPS_CENTER_VERSION", "0.1.0"))
        except (CloudHeartbeatError, SchedulerHeartbeatError, ValueError) as exc:
            record_audit(session, "license_heartbeat_failed", {"error": str(exc)}, source="scheduler", result="failed")
            session.commit()


def _scheduled_collection() -> None:
    try:
        with SessionLocal() as session:
            try:
                dispatch_due_collection_jobs(
                    session,
                    datetime.now(timezone.utc),
                    enqueue_collection_run,
                    agent_enqueue=enqueue_agent_task,
                    runtime_mode=configured_agent_runtime_mode(),
                    recovery_after_seconds=collection_reenqueue_after_seconds(),
                    running_lease_seconds=collection_running_lease_seconds(),
                )
            except Exception as exc:
                session.rollback()
                try:
                    record_audit(
                        session,
                        "collection_schedule_cycle_failed",
                        {"source": "scheduler", "error_type": type(exc).__name__},
                        source="scheduler",
                        result="failed",
                    )
                    session.commit()
                except Exception:
                    session.rollback()
    except Exception:
        return


def _scheduled_asset_discovery() -> None:
    try:
        with SessionLocal() as session:
            try:
                dispatch_asset_discovery_jobs(
                    session,
                    datetime.now(timezone.utc),
                    enqueue_asset_discovery,
                )
            except Exception as exc:
                session.rollback()
                record_audit(
                    session,
                    "asset_discovery_schedule_cycle_failed",
                    {"source": "scheduler", "error_type": type(exc).__name__},
                    source="scheduler",
                    result="failed",
                    summary="资产登录探测调度周期失败",
                )
                session.commit()
    except Exception:
        return


def _scheduled_agent_runtime() -> None:
    try:
        with SessionLocal() as session:
            try:
                from center.backend.app.agents.supervisor_reconciler import (
                    reconcile_supervisor_events,
                )

                reconcile_supervisor_events(session)
                dispatch_agent_tasks(session, datetime.now(timezone.utc), enqueue_agent_task)
            except Exception as exc:
                session.rollback()
                try:
                    record_audit(
                        session,
                        "agent_runtime_schedule_cycle_failed",
                        {"source": "scheduler", "error_type": type(exc).__name__},
                        source="scheduler",
                        result="failed",
                    )
                    session.commit()
                except Exception:
                    session.rollback()
    except Exception:
        return


def _scheduled_notification_outbox() -> None:
    try:
        with SessionLocal() as session:
            try:
                dispatch_notification_outbox(
                    session,
                    datetime.now(timezone.utc),
                    enqueue_incident_notification,
                )
            except Exception as exc:
                session.rollback()
                try:
                    record_audit(
                        session,
                        "notification_outbox_schedule_cycle_failed",
                        {"source": "scheduler", "error_type": type(exc).__name__},
                        source="scheduler",
                        result="failed",
                    )
                    session.commit()
                except Exception:
                    session.rollback()
    except Exception:
        return


def _scheduled_email_outbox() -> None:
    try:
        process_due_email_deliveries(SessionLocal)
    except Exception:
        return


def run_weekly_report_cycle(
    session: Session,
    *,
    now: datetime | None = None,
    email_enqueuer: WeeklyReportEmailEnqueuer | None = None,
):
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    target_date = (current.astimezone(ZoneInfo("Asia/Shanghai")) - timedelta(days=7)).date()
    return generate_scheduled_weekly_report(
        session,
        target_date=target_date,
        email_enqueuer=email_enqueuer,
    )


def _scheduled_weekly_report() -> None:
    try:
        with SessionLocal() as session:
            try:
                run_weekly_report_cycle(session)
            except Exception as exc:
                session.rollback()
                record_audit(
                    session,
                    "weekly_report_schedule_failed",
                    {"error_type": type(exc).__name__},
                    source="scheduler",
                    action="weekly_report.generate",
                    result="failed",
                    summary="定时生成周报失败",
                )
                session.commit()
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
    scheduler.add_job(
        _scheduled_asset_discovery,
        "interval",
        seconds=30,
        id="smartops-asset-discovery-dispatch",
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        _scheduled_agent_runtime,
        "interval",
        seconds=30,
        id="smartops-agent-runtime-dispatch",
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        _scheduled_notification_outbox,
        "interval",
        seconds=30,
        id="smartops-notification-outbox",
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        _scheduled_email_outbox,
        "interval",
        seconds=60,
        id="smartops-email-outbox",
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        _scheduled_weekly_report,
        "cron",
        day_of_week="mon",
        hour=9,
        minute=0,
        timezone="Asia/Shanghai",
        id="smartops-weekly-report",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()


def collection_reenqueue_after_seconds() -> int:
    try:
        configured = int(os.getenv("SMARTOPS_COLLECTION_REENQUEUE_AFTER_SECONDS", "120"))
    except ValueError:
        return 120
    return max(60, configured)


def collection_running_lease_seconds() -> int:
    try:
        configured = int(os.getenv("SMARTOPS_COLLECTION_RUNNING_LEASE_SECONDS", "300"))
    except ValueError:
        return 300
    return max(60, configured)


def _parse_cloud_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


if __name__ == "__main__":
    main()
