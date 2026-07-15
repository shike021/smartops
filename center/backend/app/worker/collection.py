from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from center.backend.app.collector.runner import CollectionResult, CommandOutput, FileRawLogStore, SSHCommandExecutor
from center.backend.app.models import CollectionJob, CollectionRun
from center.backend.app.db.session import SessionLocal, engine, initialize_database
from center.backend.app.services.collection_execution import CollectionExecutionError
from center.backend.app.services.collection_jobs import CollectionRunRepository
from center.backend.app.services.collection_results import persist_collection_result
from center.backend.app.ssh.executor import AsyncSSHRemoteRunner, DatabaseSSHCommandExecutor, SSHRemoteRunner

try:
    import dramatiq
except ModuleNotFoundError:  # pragma: no cover - local unit tests do not require worker deps.
    dramatiq = None


def get_raw_log_store() -> FileRawLogStore:
    root = Path(os.getenv("SMARTOPS_RAW_LOG_ROOT", str(Path(tempfile.gettempdir()) / "smartops-raw-logs")))
    return FileRawLogStore(root=root)


def get_collection_executor(session: Session | None = None, runner: SSHRemoteRunner | None = None) -> SSHCommandExecutor:
    if session is None:
        return unavailable_ssh_executor
    return DatabaseSSHCommandExecutor(session, runner or AsyncSSHRemoteRunner())


def unavailable_ssh_executor(asset_id: str, command: str, timeout: int) -> CommandOutput:
    return CommandOutput(
        stdout="",
        stderr=f"SSH executor is not configured for asset {asset_id}: {command}",
        exit_code=1,
    )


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
        raise CollectionExecutionError(f"collection run not available: {run_id}")

    try:
        results = _execute_claimed_run(session, claimed_run, raw_log_store, executor)
    except CollectionExecutionError as exc:
        claimed_run.status = "failed"
        claimed_run.total_assets = 0
        claimed_run.success_assets = 0
        claimed_run.failed_assets = 0
        claimed_run.error_summary = str(exc)
        claimed_run.ended_at = datetime.now(timezone.utc)
        session.commit()
        raise

    claimed_run.total_assets = len(results)
    claimed_run.success_assets = sum(1 for result in results if result.status == "success")
    claimed_run.failed_assets = len(results) - claimed_run.success_assets
    claimed_run.error_summary = _error_summary(results)
    claimed_run.status = _aggregate_status(results)
    claimed_run.ended_at = datetime.now(timezone.utc)
    session.commit()
    return {
        "run_id": run_id,
        "job_id": claimed_run.job_id,
        "status": claimed_run.status,
        "runs": [_collection_result_to_dict(result) for result in results],
    }


def execute_collection_job_message(run_id: str) -> dict[str, Any]:
    initialize_database(engine)
    with SessionLocal() as session:
        return run_collection_job_worker(
            session=session,
            run_id=run_id,
            raw_log_store=get_raw_log_store(),
            executor=get_collection_executor(session),
        )


if dramatiq is not None:
    run_collection_job_task = dramatiq.actor(execute_collection_job_message)
else:
    run_collection_job_task = execute_collection_job_message


def _aggregate_status(results: list[CollectionResult]) -> str:
    if not results:
        return "empty"
    if all(result.status == "success" for result in results):
        return "success"
    if any(result.status == "success" for result in results):
        return "partial_failure"
    return "failed"


def _error_summary(results: list[CollectionResult]) -> str | None:
    failed_results = [result for result in results if result.status != "success"]
    if not failed_results:
        return None
    return f"{len(failed_results)} asset(s) failed collection"


def _execute_claimed_run(
    session: Session,
    run: CollectionRun,
    raw_log_store: FileRawLogStore,
    executor: SSHCommandExecutor,
) -> list[CollectionResult]:
    job = session.get(CollectionJob, run.job_id)
    if job is None:
        raise CollectionExecutionError(f"collection job not found: {run.job_id}")

    from center.backend.app.collector.runner import StaticTemplateCollector
    from center.backend.app.collector.templates import default_collection_templates
    from center.backend.app.models import Asset

    template = next((item for item in default_collection_templates() if item["id"] == job.template_id), None)
    if template is None:
        raise CollectionExecutionError(f"collection template not found: {job.template_id}")

    collector = StaticTemplateCollector(raw_log_store=raw_log_store, executor=executor)
    results: list[CollectionResult] = []
    for asset_id in job.asset_ids or []:
        asset = session.get(Asset, asset_id)
        if asset is None:
            raise CollectionExecutionError(f"asset not found: {asset_id}")
        result = collector.run_template(
            collection_run_id=run.run_id,
            asset_id=asset.asset_id,
            asset_type=asset.asset_type,
            template=template,
        )
        persist_collection_result(session, job_id=job.job_id, result=result)
        results.append(result)
    return results


def _collection_result_to_dict(result: CollectionResult) -> dict[str, Any]:
    return {
        "run_id": result.collection_run_id,
        "asset_id": result.asset_id,
        "status": result.status,
        "event_count": len(result.events),
        "command_count": result.command_count,
        "failed_command_count": result.failed_command_count,
    }


__all__ = [
    "CollectionExecutionError",
    "get_collection_executor",
    "enqueue_collection_run",
    "get_raw_log_store",
    "run_collection_job_worker",
    "run_collection_job_task",
    "unavailable_ssh_executor",
]
