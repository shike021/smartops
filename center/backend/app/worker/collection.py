from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from center.backend.app.collector.runner import CollectionResult, FileRawLogStore, SSHCommandExecutor
from center.backend.app.models import CollectionJob, CollectionRun
from center.backend.app.db.session import SessionLocal, engine, initialize_database
from center.backend.app.services.collection_execution import CollectionExecutionError, execute_claimed_collection_run
from center.backend.app.services.collection_jobs import CollectionRunRepository
from center.backend.app.services.collection_results import (
    defer_collection_result_commits,
    discard_pending_incident_notifications,
    publish_pending_incident_notifications,
)
from center.backend.app.ssh.executor import AsyncSSHRemoteRunner, DatabaseSSHCommandExecutor

try:
    import dramatiq
    from dramatiq.brokers.redis import RedisBroker
except ModuleNotFoundError:  # pragma: no cover - local unit tests do not require worker deps.
    dramatiq = None
    RedisBroker = None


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


def enqueue_collection_run(run_id: str) -> None:
    send = getattr(run_collection_job_task, "send", None)
    if send is None:
        raise RuntimeError("collection queue is not configured")
    send(run_id)


def run_collection_job_worker(
    session: Session,
    run_id: str,
    raw_log_store: FileRawLogStore,
    executor: SSHCommandExecutor,
) -> dict[str, Any]:
    repository = CollectionRunRepository(session)
    claimed_run = repository.claim(run_id)
    if claimed_run is None:
        return {"run_id": run_id, "status": "ignored"}

    try:
        with defer_collection_result_commits(session):
            results = execute_claimed_collection_run(session, claimed_run, raw_log_store, executor)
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
        )
        if finished_run is None:
            raise CollectionExecutionError(f"collection run could not be finished: {run_id}")
        publish_pending_incident_notifications(session)
    except Exception as exc:
        session.rollback()
        discard_pending_incident_notifications(session)
        total_assets = _run_asset_count(session, run_id)
        repository.finish(
            run_id=run_id,
            status="failed",
            total_assets=total_assets,
            success_assets=0,
            failed_assets=total_assets,
            error_summary=f"{type(exc).__name__}: {exc}",
        )
        raise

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
    initialize_database(engine)
    with SessionLocal() as session:
        return run_collection_job_worker(
            session=session,
            run_id=run_id,
            raw_log_store=get_raw_log_store(),
            executor=get_collection_executor(session),
        )


collection_broker = configure_collection_broker()

# Import after broker configuration so both actors use the configured Redis broker.
from center.backend.app.worker.notifications import send_incident_notification_task  # noqa: E402


if dramatiq is not None:
    run_collection_job_task = dramatiq.actor(execute_collection_run_message)
else:
    run_collection_job_task = execute_collection_run_message


def _aggregate_status(results: list[CollectionResult]) -> str:
    if not results:
        return "failed"
    if all(result.status == "success" for result in results):
        return "success"
    if any(result.status == "success" for result in results):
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


__all__ = [
    "CollectionExecutionError",
    "configure_collection_broker",
    "execute_collection_run_message",
    "get_collection_executor",
    "enqueue_collection_run",
    "get_raw_log_store",
    "run_collection_job_worker",
    "run_collection_job_task",
]
