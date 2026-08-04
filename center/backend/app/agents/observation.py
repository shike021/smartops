from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Callable, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from center.backend.app.agents.contracts import new_agent_id
from center.backend.app.agents.repository import (
    ClaimedAgentTask,
    aggregate_agent_session_status,
)
from center.backend.app.agents.runtime import AgentDispatchResult
from center.backend.app.agents.tool_registry import ToolRegistry
from center.backend.app.agents.tools import (
    ToolDefinition,
    ToolExecutionContext,
    ToolResult,
)
from center.backend.app.collector.templates import default_collection_templates
from center.backend.app.models import (
    AgentSession,
    AgentStep,
    AgentTask,
    AgentEvent,
    Asset,
    CollectionJob,
    CollectionRun,
)
from center.backend.app.services.audit import record_audit
from center.backend.app.services.collection_jobs import CollectionRunRepository


Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
CheckIdentifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,127}$")]


class ObservationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_ids: list[Identifier] = Field(min_length=1, max_length=500)
    template_id: Identifier
    purpose: Literal["scheduled", "manual", "diagnosis_followup"]
    requested_checks: list[CheckIdentifier] = Field(default_factory=list, max_length=32)
    job_id: Identifier | None = None

    @field_validator("asset_ids", "requested_checks")
    @classmethod
    def _reject_duplicates(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("observation request contains duplicate identifiers")
        return value


class ObservationAssetResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: Identifier
    status: Literal["success", "partial_failure", "failed"]
    event_count: int = Field(ge=0)
    command_count: int = Field(ge=0)
    failed_command_count: int = Field(ge=0)


class ObservationBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: Identifier
    asset_results: list[ObservationAssetResult]
    completeness: Literal["complete", "partial", "failed"]
    evidence_refs: list[Identifier]
    collected_at: datetime

    @model_validator(mode="after")
    def _validate_collected_at(self) -> ObservationBundle:
        if self.collected_at.tzinfo is None:
            raise ValueError("collected_at must include timezone information")
        return self


class ObservationAgent:
    def __init__(
        self,
        session: Session,
        *,
        enqueue_collection: Callable[[str], None],
    ) -> None:
        self.session = session
        self.enqueue_collection = enqueue_collection
        self.tool_registry = ToolRegistry(session)
        self.tool_registry.register(
            ToolDefinition(
                name="collection.request",
                version="v1",
                description="提交受控的只读采集模板",
                risk_level="R0",
                side_effect=False,
                allowed_agents=frozenset({"observation"}),
                required_roles=frozenset(),
                timeout_seconds=30,
                idempotent=True,
                audit_category="agent.observation.collection",
            ),
            input_schema=ObservationRequest,
            handler=self._request_collection,
            safe_summary=lambda output: ToolResult(
                status="success",
                output_summary={
                    "run_id": output["run_id"],
                    "status": output["status"],
                },
                object_refs={"collection_run_id": output["run_id"]},
            ),
        )

    def run(self, task: ClaimedAgentTask) -> AgentDispatchResult:
        if task.agent_type != "observation":
            raise ValueError("observation agent received a task for another agent")
        runtime_session = self.session.get(AgentSession, task.session_id)
        if runtime_session is None or runtime_session.runtime_mode not in {
            "diagnosis",
            "active",
        }:
            raise ValueError("observation agent takeover is disabled for this runtime mode")
        result = self.tool_registry.invoke(
            "collection.request.v1",
            ToolExecutionContext(
                session_id=task.session_id,
                task_id=task.task_id,
                step_id=task.step_id,
                agent_type="observation",
                actor_user_id=None,
                actor_role=None,
                idempotency_key=task.task_id,
                expected_risk_level="R0",
            ),
            task.input_refs,
        )
        output_summary = dict(result.output_summary)
        return AgentDispatchResult.waiting_external(
            output_summary,
            after_state_commit=lambda: self._enqueue_collection_run(
                str(output_summary["run_id"])
            ),
        )

    def _request_collection(
        self,
        _context: ToolExecutionContext,
        request: ObservationRequest,
        _timeout_seconds: int,
    ) -> dict[str, str]:
        template = _validated_template(request)
        _validate_assets(self.session, request, template)
        task_id = _context.task_id
        job = _get_or_create_job(self.session, task_id, request)
        runs = CollectionRunRepository(self.session)
        run = runs.create_queued(
            job.job_id,
            request.purpose if request.purpose != "diagnosis_followup" else "agent",
            agent_task_id=task_id,
            agent_event_id=new_agent_id("agevt_"),
            requested_checks=request.requested_checks,
        )
        return {"run_id": run.run_id, "status": run.status}

    def _enqueue_collection_run(self, run_id: str) -> None:
        run = self.session.get(CollectionRun, run_id)
        if run is None or run.status != "queued" or run.last_enqueued_at is not None:
            return
        self.enqueue_collection(run_id)
        CollectionRunRepository(self.session).mark_enqueued(
            run_id,
            datetime.now(timezone.utc),
        )


def publish_observation_event(
    session: Session,
    run_id: str,
    *,
    now: datetime | None = None,
) -> bool:
    run = session.get(CollectionRun, run_id)
    if (
        run is None
        or run.agent_task_id is None
        or run.agent_event_id is None
        or run.agent_event_published_at is not None
        or run.status not in {"success", "partial_failure", "failed"}
    ):
        return False
    task = session.get(AgentTask, run.agent_task_id)
    if task is None:
        raise ValueError(f"observation agent task does not exist: {run.agent_task_id}")
    dialect_name = session.get_bind().dialect.name
    session_statement = select(AgentSession).where(
        AgentSession.session_id == task.session_id
    )
    task_statement = select(AgentTask).where(AgentTask.task_id == task.task_id)
    run_statement = select(CollectionRun).where(CollectionRun.run_id == run_id)
    if dialect_name == "postgresql":
        session_statement = session_statement.with_for_update()
        task_statement = task_statement.with_for_update()
        run_statement = run_statement.with_for_update()
    runtime_session = session.scalar(session_statement.execution_options(populate_existing=True))
    task = session.scalar(task_statement.execution_options(populate_existing=True))
    run = session.scalar(run_statement.execution_options(populate_existing=True))
    if runtime_session is None or task is None or run is None:
        session.rollback()
        raise ValueError(f"observation runtime state is incomplete: {run_id}")
    if run.agent_event_published_at is not None:
        session.rollback()
        return False
    existing_event = session.get(AgentEvent, run.agent_event_id)
    if task.status == "cancelled":
        if existing_event is None:
            sequence = runtime_session.next_event_sequence
            runtime_session.next_event_sequence = sequence + 1
            runtime_session.version += 1
            session.add(
                AgentEvent(
                    event_id=run.agent_event_id,
                    session_id=task.session_id,
                    sequence=sequence,
                    event_type="observation.cancelled",
                    producer="observation",
                    payload={"run_id": run.run_id, "status": run.status},
                    correlation_id=run.run_id,
                    causation_id=task.task_id,
                    created_at=_aware_utc(now or datetime.now(timezone.utc)),
                )
            )
        run.agent_event_published_at = _aware_utc(now or datetime.now(timezone.utc))
        session.commit()
        return False
    if task.status != "waiting_external":
        session.rollback()
        raise RuntimeError(f"observation agent task is not awaiting a result: {task.task_id}")
    ended_at = _aware_utc(run.ended_at or now or datetime.now(timezone.utc))
    bundle = ObservationBundle(
        run_id=run.run_id,
        asset_results=run.asset_results or [],
        completeness=_completeness(run.status),
        evidence_refs=run.evidence_refs or [],
        collected_at=ended_at,
    )
    event_type = "observation.failed" if run.status == "failed" else "observation.completed"
    if existing_event is None:
        sequence = runtime_session.next_event_sequence
        runtime_session.next_event_sequence = sequence + 1
        runtime_session.version += 1
        session.add(
            AgentEvent(
                event_id=run.agent_event_id,
                session_id=task.session_id,
                sequence=sequence,
                event_type=event_type,
                producer="observation",
                payload=bundle.model_dump(mode="json"),
                correlation_id=run.run_id,
                causation_id=task.task_id,
                created_at=ended_at,
            )
        )
    elif existing_event.event_type != event_type:
        session.rollback()
        raise RuntimeError(f"observation result event conflicts with persisted event: {run.agent_event_id}")
    succeeded = run.status in {"success", "partial_failure"}
    task.status = "succeeded" if succeeded else "failed"
    task.error_category = None if succeeded else "CollectionFailed"
    step = session.scalar(
        select(AgentStep)
        .where(
            AgentStep.task_id == task.task_id,
            AgentStep.status == "waiting_external",
        )
        .order_by(AgentStep.created_at.desc(), AgentStep.step_id.desc())
        .limit(1)
    )
    if step is None:
        session.rollback()
        raise RuntimeError(f"observation waiting step does not exist: {task.task_id}")
    step.status = task.status
    step.output_summary = {
        "run_id": run.run_id,
        "status": run.status,
        "completeness": bundle.completeness,
    }
    step.ended_at = ended_at
    session.flush()
    aggregate_agent_session_status(
        session,
        runtime_session,
        now=ended_at,
    )
    run.agent_event_published_at = _aware_utc(now or datetime.now(timezone.utc))
    session.commit()
    _route_observation_completion(session, run)
    return True


def _route_observation_completion(session: Session, run: CollectionRun) -> None:
    """Project an observation result into a Supervisor task when part of a
    diagnosis workflow. The reconciler's own state check keeps a plain
    scheduled observation (no Supervisor state) from being routed."""
    from center.backend.app.agents.supervisor_reconciler import route_supervisor_event

    if run.agent_event_id is None:
        return
    try:
        route_supervisor_event(session, run.agent_event_id)
    except Exception:
        session.rollback()
        record_audit(
            session,
            "supervisor_route_failed",
            {
                "run_id": run.run_id,
                "agent_event_id": run.agent_event_id,
            },
            source="worker",
            result="failed",
            summary="Supervisor 路由失败",
        )
        session.commit()


def recover_observation_events(session: Session) -> list[str]:
    run_ids = list(
        session.scalars(
            select(CollectionRun.run_id)
            .where(
                CollectionRun.agent_task_id.is_not(None),
                CollectionRun.agent_event_published_at.is_(None),
                CollectionRun.status.in_(("success", "partial_failure", "failed")),
            )
            .order_by(CollectionRun.run_id)
        )
    )
    published: list[str] = []
    for run_id in run_ids:
        try:
            if publish_observation_event(session, run_id):
                published.append(run_id)
        except Exception as exc:
            session.rollback()
            record_audit(
                session,
                "observation_event_recovery_failed",
                {
                    "run_id": run_id,
                    "error_type": type(exc).__name__,
                },
                source="scheduler",
                result="failed",
                summary="观测 Agent 结果事件恢复失败",
            )
            session.commit()
    return published


def create_manual_observation_task(
    session: Session,
    job: CollectionJob,
    *,
    runtime_mode: str,
    trigger_source: Literal["manual", "schedule"] = "manual",
) -> tuple[AgentTask, CollectionRun]:
    if runtime_mode not in {"shadow", "diagnosis", "active"}:
        raise ValueError("observation Agent requires an enabled runtime mode")
    runtime_session = AgentSession(
        session_id=new_agent_id("ags_"),
        kind=f"{trigger_source}_observation",
        goal="执行受控资产巡检",
        trigger_source="console" if trigger_source == "manual" else "scheduler",
        asset_ids=list(job.asset_ids or []),
        runtime_mode=runtime_mode,
        status="running",
    )
    run_id = f"run_{uuid4().hex}"
    shadow_mode = runtime_mode == "shadow"
    task = AgentTask(
        task_id=new_agent_id("agtask_"),
        session_id=runtime_session.session_id,
        agent_type="observation",
        objective="执行受控资产巡检",
        input_refs={
            "asset_ids": list(job.asset_ids or []),
            "template_id": job.template_id,
            "purpose": "scheduled" if trigger_source == "schedule" else "manual",
            "requested_checks": [],
            "job_id": job.job_id,
        },
        priority=100,
        idempotency_key=f"{trigger_source}-observation:{uuid4().hex}",
        status="waiting_external" if shadow_mode else "queued",
        max_attempts=3,
        next_attempt_at=None if shadow_mode else datetime.now(timezone.utc),
    )
    run = CollectionRun(
        run_id=run_id,
        job_id=job.job_id,
        status="queued",
        trigger_source=trigger_source,
        total_assets=0,
        success_assets=0,
        failed_assets=0,
        agent_task_id=task.task_id,
        agent_event_id=new_agent_id("agevt_"),
        requested_checks=[],
        asset_results=[],
        evidence_refs=[],
    )
    records: list[object] = [runtime_session, task, run]
    if shadow_mode:
        runtime_session.step_count = 1
        records.append(
            AgentStep(
                step_id=new_agent_id("agstep_"),
                session_id=runtime_session.session_id,
                task_id=task.task_id,
                agent_type="observation",
                status="waiting_external",
                input_summary=task.input_refs,
                output_summary={"run_id": run_id, "status": "shadow_tracking"},
                started_at=datetime.now(timezone.utc),
            )
        )
    session.add_all(records)
    try:
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(task)
    session.refresh(run)
    return task, run


def _validated_template(request: ObservationRequest) -> dict[str, object]:
    template = next(
        (
            item
            for item in default_collection_templates()
            if item["id"] == request.template_id
        ),
        None,
    )
    if template is None:
        raise ValueError(f"observation template is not registered: {request.template_id}")
    declared_checks = {
        str(command["id"])
        for command in list(template.get("commands") or [])
    }
    unknown = sorted(set(request.requested_checks) - declared_checks)
    if unknown:
        raise ValueError(
            f"observation requested check is not declared by template: {unknown[0]}"
        )
    return template


def _validate_assets(
    session: Session,
    request: ObservationRequest,
    template: dict[str, object],
) -> None:
    assets = {
        asset.asset_id: asset
        for asset in session.scalars(
            select(Asset).where(Asset.asset_id.in_(request.asset_ids))
        )
    }
    missing = [asset_id for asset_id in request.asset_ids if asset_id not in assets]
    if missing:
        raise ValueError(f"observation asset does not exist: {missing[0]}")
    allowed_types = set(template.get("target_asset_types") or [])
    unsupported = [
        asset_id
        for asset_id in request.asset_ids
        if assets[asset_id].asset_type not in allowed_types
    ]
    if unsupported:
        raise ValueError(
            f"observation template does not support asset type: {unsupported[0]}"
        )


def _get_or_create_job(
    session: Session,
    task_id: str,
    request: ObservationRequest,
) -> CollectionJob:
    if request.job_id is not None:
        existing_job = session.get(CollectionJob, request.job_id)
        if existing_job is None:
            raise ValueError(f"observation collection job does not exist: {request.job_id}")
        if (
            existing_job.asset_ids != request.asset_ids
            or existing_job.template_id != request.template_id
        ):
            raise ValueError("observation request conflicts with its collection job")
        return existing_job
    job_id = f"job_{task_id}"
    existing = session.get(CollectionJob, job_id)
    if existing is not None:
        if (
            existing.asset_ids != request.asset_ids
            or existing.template_id != request.template_id
        ):
            raise ValueError("observation task conflicts with its persisted collection job")
        return existing
    job = CollectionJob(
        job_id=job_id,
        name=f"Agent 观测 {task_id[-8:]}",
        asset_ids=request.asset_ids,
        template_id=request.template_id,
        schedule="manual",
        timezone="Asia/Shanghai",
        enabled=False,
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def _completeness(status: str) -> Literal["complete", "partial", "failed"]:
    if status == "success":
        return "complete"
    if status == "partial_failure":
        return "partial"
    return "failed"


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


__all__ = [
    "create_manual_observation_task",
    "ObservationAgent",
    "ObservationAssetResult",
    "ObservationBundle",
    "ObservationRequest",
    "publish_observation_event",
    "recover_observation_events",
]
