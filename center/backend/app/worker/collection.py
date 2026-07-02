from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from center.backend.app.collector.runner import CollectionResult, CommandOutput, FileRawLogStore, SSHCommandExecutor
from center.backend.app.db.session import SessionLocal, engine, initialize_database
from center.backend.app.services.collection_execution import CollectionExecutionError, execute_collection_job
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


def run_collection_job_worker(
    session: Session,
    job_id: str,
    raw_log_store: FileRawLogStore,
    executor: SSHCommandExecutor,
) -> dict[str, Any]:
    results = execute_collection_job(session, job_id=job_id, raw_log_store=raw_log_store, executor=executor)
    return {
        "job_id": job_id,
        "status": _aggregate_status(results),
        "runs": [_collection_result_to_dict(result) for result in results],
    }


def execute_collection_job_message(job_id: str) -> dict[str, Any]:
    initialize_database(engine)
    with SessionLocal() as session:
        return run_collection_job_worker(
            session=session,
            job_id=job_id,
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
    "get_raw_log_store",
    "run_collection_job_worker",
    "run_collection_job_task",
    "unavailable_ssh_executor",
]
