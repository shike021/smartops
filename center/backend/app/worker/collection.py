from __future__ import annotations

import os
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from aiops_common.crypto import sha256_hex
from center.backend.app.collector.runner import CollectionResult, FileRawLogStore, SSHCommandExecutor
from center.backend.app.models import CollectionJob, CollectionRun
from center.backend.app.agents.detection import enqueue_detection_for_collection_run
from center.backend.app.agents.observation import publish_observation_event
from center.backend.app.db.session import SessionLocal
from center.backend.app.services.collection_execution import CollectionExecutionError, execute_claimed_collection_run
from center.backend.app.services.collection_jobs import CollectionRunRepository
from center.backend.app.services.collection_results import (
    defer_collection_result_commits,
)
from center.backend.app.services.audit import record_audit
from center.backend.app.services.asset_discovery import run_asset_discovery_job
from center.backend.app.services.notification_outbox import (
    DeliveryPublisher,
    delivery_ids_for_run,
    publish_notification_deliveries,
)
from center.backend.app.ssh.executor import AsyncSSHRemoteRunner, DatabaseSSHCommandExecutor

try:
    import dramatiq
    from dramatiq.brokers.redis import RedisBroker
except ModuleNotFoundError:  # pragma: no cover - local unit tests do not require worker deps.
    dramatiq = None
    RedisBroker = None


RAW_LOG_CLEANUP_INTERVAL_SECONDS = 3_600
_raw_log_cleanup_lock = threading.Lock()
_raw_log_cleanup_times: dict[str, float] = {}


def configure_collection_broker(
    *,
    dramatiq_module: Any | None = None,
    redis_broker_type: Any | None = None,
) -> Any | None:
    broker_module = dramatiq if dramatiq_module is None else dramatiq_module
    broker_type = RedisBroker if redis_broker_type is None else redis_broker_type
    if broker_module is None or broker_type is None:
        return None

    broker = broker_type(url=os.getenv("REDIS_URL", "redis://localhost:6379/0"))
    broker_module.set_broker(broker)
    return broker


def get_raw_log_store() -> FileRawLogStore:
    root = Path(os.getenv("SMARTOPS_RAW_LOG_ROOT", str(Path(tempfile.gettempdir()) / "smartops-raw-logs")))
    return FileRawLogStore(root=root)


def get_collection_executor(session: Session) -> SSHCommandExecutor:
    return DatabaseSSHCommandExecutor(session, AsyncSSHRemoteRunner())


def cleanup_raw_logs_if_due(
    session: Session,
    raw_log_store: FileRawLogStore,
    *,
    now: datetime | None = None,
    monotonic_seconds: float | None = None,
) -> None:
    root_key = str(raw_log_store.root.absolute())
    current_monotonic = time.monotonic() if monotonic_seconds is None else monotonic_seconds
    with _raw_log_cleanup_lock:
        last_cleanup = _raw_log_cleanup_times.get(root_key)
        if last_cleanup is not None and current_monotonic - last_cleanup < RAW_LOG_CLEANUP_INTERVAL_SECONDS:
            return
        _raw_log_cleanup_times[root_key] = current_monotonic

    retention_days = _raw_log_retention_days()
    try:
        raw_log_store.cleanup_expired(retention_days=retention_days, now=now)
    except Exception as exc:
        session.rollback()
        try:
            record_audit(
                session,
                "raw_log_cleanup_failed",
                {
                    "error_type": type(exc).__name__,
                    "retention_days": retention_days,
                    "root_hash": sha256_hex(root_key),
                },
                source="worker",
                result="failed",
                summary="原始日志清理失败",
            )
            session.commit()
        except Exception:
            session.rollback()


def _raw_log_retention_days() -> int:
    try:
        configured = int(os.getenv("SMARTOPS_RAW_LOG_RETENTION_DAYS", "30"))
    except ValueError:
        return 30
    return configured if configured > 0 else 30


def enqueue_collection_run(run_id: str) -> None:
    send = getattr(run_collection_job_task, "send", None)
    if send is None:
        raise RuntimeError("collection queue is not configured")
    send(run_id)


def enqueue_asset_discovery(job_id: str) -> None:
    send = getattr(run_asset_discovery_task, "send", None)
    if send is None:
        raise RuntimeError("asset discovery queue is not configured")
    send(job_id)


def run_collection_job_worker(
    session: Session,
    run_id: str,
    raw_log_store: FileRawLogStore,
    executor: SSHCommandExecutor,
    notification_publisher: DeliveryPublisher | None = None,
    heartbeat: Callable[[str, str], bool] | None = None,
) -> dict[str, Any]:
    cleanup_raw_logs_if_due(session, raw_log_store)
    repository = CollectionRunRepository(session)
    claimed_run = repository.claim(run_id)
    if claimed_run is None:
        return {"run_id": run_id, "status": "ignored"}
    lease_token = claimed_run.lease_token
    if not lease_token:
        raise CollectionExecutionError(f"collection run lease missing: {run_id}")

    try:
        with defer_collection_result_commits(session):
            results = execute_claimed_collection_run(
                session,
                claimed_run,
                raw_log_store,
                executor,
                heartbeat=(lambda: heartbeat(run_id, lease_token)) if heartbeat is not None else None,
            )
        status = _aggregate_status(results)
        success_assets = sum(1 for result in results if result.status == "success")
        failed_assets = len(results) - success_assets
        finished_run = repository.finish(
            run_id=run_id,
            status=status,
            total_assets=len(results),
            success_assets=success_assets,
            failed_assets=failed_assets,
            error_summary=_error_summary(results),
            lease_token=lease_token,
            asset_results=_asset_result_summaries(results),
            evidence_refs=_evidence_refs(results),
        )
        if finished_run is None:
            raise CollectionExecutionError(f"collection run could not be finished: {run_id}")
    except Exception as exc:
        session.rollback()
        total_assets = _run_asset_count(session, run_id)
        failed_run = repository.finish(
            run_id=run_id,
            status="failed",
            total_assets=total_assets,
            success_assets=0,
            failed_assets=total_assets,
            error_summary=type(exc).__name__,
            lease_token=lease_token,
            asset_results=[],
            evidence_refs=[],
        )
        if failed_run is not None:
            _publish_observation_event_safely(session, failed_run.run_id)
        raise

    _publish_observation_event_safely(session, finished_run.run_id)
    _enqueue_detection_safely(session, finished_run.run_id)
    publish_notification_deliveries(
        session,
        delivery_ids_for_run(session, run_id),
        publish=notification_publisher,
    )

    return {
        "run_id": run_id,
        "job_id": finished_run.job_id,
        "status": finished_run.status,
        "total_assets": finished_run.total_assets,
        "success_assets": finished_run.success_assets,
        "failed_assets": finished_run.failed_assets,
        "error_summary": finished_run.error_summary,
        "runs": [_collection_result_to_dict(result) for result in results],
    }


def execute_collection_run_message(run_id: str) -> dict[str, Any]:
    with SessionLocal() as session:
        return run_collection_job_worker(
            session=session,
            run_id=run_id,
            raw_log_store=get_raw_log_store(),
            executor=get_collection_executor(session),
            heartbeat=_heartbeat_collection_run,
        )


def execute_asset_discovery_message(job_id: str) -> dict[str, object]:
    with SessionLocal() as session:
        return run_asset_discovery_job(session, job_id)


def _heartbeat_collection_run(run_id: str, lease_token: str) -> bool:
    with SessionLocal() as heartbeat_session:
        return CollectionRunRepository(heartbeat_session).heartbeat(run_id, lease_token)


collection_broker = configure_collection_broker()

# Import after broker configuration so both actors use the configured Redis broker.
from center.backend.app.worker.notifications import send_incident_notification_task  # noqa: E402


if dramatiq is not None:
    run_collection_job_task = dramatiq.actor(execute_collection_run_message)
    run_asset_discovery_task = dramatiq.actor(execute_asset_discovery_message)
else:
    run_collection_job_task = execute_collection_run_message
    run_asset_discovery_task = execute_asset_discovery_message


def _aggregate_status(results: list[CollectionResult]) -> str:
    if not results:
        return "failed"
    if all(result.status == "success" for result in results):
        return "success"
    if any(result.status != "failed" for result in results):
        return "partial_failure"
    return "failed"


def _error_summary(results: list[CollectionResult]) -> str | None:
    failed_results = [result for result in results if result.status != "success"]
    if not failed_results:
        return None
    return "; ".join(
        result.error_summary or f"{result.asset_id}: collection failed"
        for result in failed_results
    )


def _run_asset_count(session: Session, run_id: str) -> int:
    run = session.get(CollectionRun, run_id)
    if run is None:
        return 0
    job = session.get(CollectionJob, run.job_id)
    return len(job.asset_ids or []) if job is not None else 0


def _collection_result_to_dict(result: CollectionResult) -> dict[str, Any]:
    return {
        "run_id": result.collection_run_id,
        "asset_id": result.asset_id,
        "status": result.status,
        "event_count": len(result.events),
        "command_count": result.command_count,
        "failed_command_count": result.failed_command_count,
        "error_summary": result.error_summary,
    }


def _asset_result_summaries(results: list[CollectionResult]) -> list[dict[str, object]]:
    return [
        {
            "asset_id": result.asset_id,
            "status": result.status,
            "event_count": len(result.events),
            "command_count": result.command_count,
            "failed_command_count": result.failed_command_count,
        }
        for result in results
    ]


def _evidence_refs(results: list[CollectionResult]) -> list[str]:
    return sorted(
        {
            f"collection_run:{result.collection_run_id}"
            for result in results
        }
    )


def _publish_observation_event_safely(session: Session, run_id: str) -> None:
    try:
        publish_observation_event(session, run_id)
    except Exception as exc:
        session.rollback()
        record_audit(
            session,
            "observation_event_publish_failed",
            {
                "run_id": run_id,
                "error_type": type(exc).__name__,
            },
            source="worker",
            result="failed",
            summary="观测 Agent 结果事件发布失败",
        )
        session.commit()


def _enqueue_detection_safely(session: Session, run_id: str) -> None:
    try:
        task_id = enqueue_detection_for_collection_run(session, run_id)
        if task_id is not None:
            from center.backend.app.agents.worker import enqueue_agent_task
            enqueue_agent_task(task_id)
    except Exception as exc:
        session.rollback()
        record_audit(
            session,
            "detection_enqueue_failed",
            {
                "run_id": run_id,
                "error_type": type(exc).__name__,
            },
            source="worker",
            result="failed",
            summary="检测 Agent 任务入队失败",
        )
        session.commit()


__all__ = [
    "CollectionExecutionError",
    "configure_collection_broker",
    "cleanup_raw_logs_if_due",
    "execute_collection_run_message",
    "get_collection_executor",
    "enqueue_collection_run",
    "get_raw_log_store",
    "run_collection_job_worker",
    "run_collection_job_task",
]
