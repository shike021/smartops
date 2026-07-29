from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from center.backend.app.collector.runner import CollectionResult, FileRawLogStore, SSHCommandExecutor, StaticTemplateCollector
from center.backend.app.collector.templates import default_collection_templates
from center.backend.app.models import Asset, CollectionJob, CollectionRun
from center.backend.app.services.collection_results import persist_collection_result


class CollectionExecutionError(ValueError):
    pass


def execute_collection_job(
    session: Session,
    job_id: str,
    raw_log_store: FileRawLogStore,
    executor: SSHCommandExecutor,
) -> list[CollectionResult]:
    job = session.get(CollectionJob, job_id)
    if job is None:
        raise CollectionExecutionError(f"collection job not found: {job_id}")

    template = _template_by_id(job.template_id)
    collector = StaticTemplateCollector(raw_log_store=raw_log_store, executor=executor)
    results: list[CollectionResult] = []
    for asset_id in job.asset_ids or []:
        asset = session.get(Asset, asset_id)
        if asset is None:
            raise CollectionExecutionError(f"asset not found: {asset_id}")
        result = collector.run_template(
            collection_run_id=_next_run_id(session),
            asset_id=asset.asset_id,
            asset_type=asset.asset_type,
            template=template,
        )
        persist_collection_result(session, job_id=job.job_id, result=result)
        results.append(result)
    return results


def execute_claimed_collection_run(
    session: Session,
    run: CollectionRun,
    raw_log_store: FileRawLogStore,
    executor: SSHCommandExecutor,
    heartbeat: Callable[[], bool] | None = None,
) -> list[CollectionResult]:
    job = session.get(CollectionJob, run.job_id)
    if job is None:
        raise CollectionExecutionError(f"collection job not found: {run.job_id}")

    template = _template_by_id(job.template_id, run.requested_checks)
    collector = StaticTemplateCollector(raw_log_store=raw_log_store, executor=executor)
    results: list[CollectionResult] = []
    for asset_id in job.asset_ids or []:
        if heartbeat is not None and not heartbeat():
            raise CollectionExecutionError(f"collection run lease lost: {run.run_id}")
        asset = session.get(Asset, asset_id)
        if asset is None:
            results.append(
                CollectionResult(
                    collection_run_id=run.run_id,
                    asset_id=asset_id,
                    status="failed",
                    events=[],
                    command_count=0,
                    failed_command_count=0,
                    error_summary=f"{asset_id}: asset not found",
                )
            )
            continue
        result = collector.run_template(
            collection_run_id=run.run_id,
            asset_id=asset.asset_id,
            asset_type=asset.asset_type,
            template=template,
        )
        persist_collection_result(session, job_id=job.job_id, result=result)
        results.append(result)
    return results


def _template_by_id(
    template_id: str,
    requested_checks: list[str] | None = None,
) -> dict[str, object]:
    for template in default_collection_templates():
        if template["id"] == template_id:
            if not requested_checks:
                return template
            commands = list(template.get("commands") or [])
            commands_by_id = {str(command["id"]): command for command in commands}
            unknown = sorted(set(requested_checks) - set(commands_by_id))
            if unknown:
                raise CollectionExecutionError(
                    f"collection requested check is not declared by template: {unknown[0]}"
                )
            return {
                **template,
                "commands": [commands_by_id[check_id] for check_id in requested_checks],
            }
    raise CollectionExecutionError(f"collection template not found: {template_id}")


def _next_run_id(session: Session) -> str:
    count = int(session.scalar(select(func.count()).select_from(CollectionRun)) or 0)
    return f"run_{count + 1:06d}"
