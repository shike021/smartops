from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from center.backend.app.agents.contracts import AgentSessionStatus
from center.backend.app.agents.repository import (
    RUNTIME_MODES,
    AgentRuntimeRepository,
    AgentSessionTransitionError,
)
from center.backend.app.agents.schemas import (
    AgentEventResponse,
    AgentRuntimeStatusResponse,
    AgentSessionDetailResponse,
    AgentSessionListResponse,
    AgentSessionResponse,
    AgentStepResponse,
    AgentTaskResponse,
    AgentTimelineResponse,
    AgentToolCallResponse,
    sanitize_runtime_summary,
    sanitize_runtime_text,
)
from center.backend.app.auth.service import AuthenticatedCenterUser, require_system_admin
from center.backend.app.db.session import get_session
from center.backend.app.models import AgentEvent, AgentSession, AgentStep, AgentTask, AgentToolCall
from center.backend.app.services.audit import record_audit


router = APIRouter(prefix="/api/agent", tags=["Agent Runtime"])


@router.get("/runtime/status", response_model=AgentRuntimeStatusResponse)
def runtime_status(session: Session = Depends(get_session)) -> AgentRuntimeStatusResponse:
    session_counts, task_counts = AgentRuntimeRepository(session).runtime_counts()
    runtime_mode = os.getenv("SMARTOPS_AGENT_RUNTIME_MODE", "off")
    if runtime_mode not in RUNTIME_MODES:
        runtime_mode = "off"
    return AgentRuntimeStatusResponse(
        runtime_mode=runtime_mode,
        enabled=runtime_mode != "off",
        session_counts=session_counts,
        task_counts=task_counts,
    )


@router.get("/sessions", response_model=AgentSessionListResponse)
def list_agent_sessions(
    session_status: AgentSessionStatus | None = Query(default=None, alias="status"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    session: Session = Depends(get_session),
) -> AgentSessionListResponse:
    items, total = AgentRuntimeRepository(session).list_sessions(
        status=session_status,
        offset=offset,
        limit=limit,
    )
    return AgentSessionListResponse(
        items=[_session_response(item) for item in items],
        total=total,
        offset=offset,
        limit=limit,
    )


@router.get("/sessions/{session_id}", response_model=AgentSessionDetailResponse)
def get_agent_session(
    session_id: str,
    session: Session = Depends(get_session),
) -> AgentSessionDetailResponse:
    repository = AgentRuntimeRepository(session)
    runtime_session = _require_runtime_session(repository, session_id)
    return AgentSessionDetailResponse(
        **_session_response(runtime_session).model_dump(),
        tasks=[_task_response(task) for task in repository.list_tasks(session_id)],
    )


@router.get("/sessions/{session_id}/timeline", response_model=AgentTimelineResponse)
def get_agent_session_timeline(
    session_id: str,
    session: Session = Depends(get_session),
) -> AgentTimelineResponse:
    repository = AgentRuntimeRepository(session)
    _require_runtime_session(repository, session_id)
    events, steps = repository.session_timeline(session_id)
    return AgentTimelineResponse(
        session_id=session_id,
        events=[_event_response(event) for event in events],
        steps=[_step_response(step, tool_calls) for step, tool_calls in steps],
    )


@router.post("/sessions/{session_id}/cancel", response_model=AgentSessionResponse)
def cancel_agent_session(
    session_id: str,
    _: AuthenticatedCenterUser = Depends(require_system_admin),
    session: Session = Depends(get_session),
) -> AgentSessionResponse:
    repository = AgentRuntimeRepository(session)
    try:
        runtime_session = repository.cancel_session(session_id)
    except AgentSessionTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if runtime_session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent 会话不存在")
    record_audit(
        session,
        "agent_session_cancelled",
        {"session_id": session_id, "status": runtime_session.status},
        source="center_api",
        action="agent_session.cancel",
        object_type="agent_session",
        object_id=session_id,
        result="success",
        risk_level="R1",
        summary="已取消 Agent 会话",
    )
    session.commit()
    return _session_response(runtime_session)


@router.post("/sessions/{session_id}/retry", response_model=AgentSessionResponse)
def retry_agent_session(
    session_id: str,
    _: AuthenticatedCenterUser = Depends(require_system_admin),
    session: Session = Depends(get_session),
) -> AgentSessionResponse:
    repository = AgentRuntimeRepository(session)
    try:
        runtime_session = repository.retry_session(session_id)
    except AgentSessionTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if runtime_session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent 会话不存在")
    record_audit(
        session,
        "agent_session_retry_requested",
        {"session_id": session_id, "status": runtime_session.status},
        source="center_api",
        action="agent_session.retry",
        object_type="agent_session",
        object_id=session_id,
        result="success",
        risk_level="R1",
        summary="已重新排队 Agent 会话",
    )
    session.commit()
    return _session_response(runtime_session)


def _require_runtime_session(repository: AgentRuntimeRepository, session_id: str) -> AgentSession:
    runtime_session = repository.get_session(session_id)
    if runtime_session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent 会话不存在")
    return runtime_session


def _session_response(record: AgentSession) -> AgentSessionResponse:
    return AgentSessionResponse(
        session_id=record.session_id,
        kind=record.kind,
        goal=sanitize_runtime_text(record.goal),
        trigger_source=record.trigger_source,
        incident_id=record.incident_id,
        asset_ids=[str(asset_id) for asset_id in record.asset_ids],
        evidence_revision=record.evidence_revision,
        runtime_mode=record.runtime_mode,
        status=record.status,
        risk_level=record.risk_level,
        step_count=record.step_count,
        model_call_count=record.model_call_count,
        deadline_at=record.deadline_at,
        version=record.version,
        created_at=record.created_at,
        updated_at=record.updated_at,
        ended_at=record.ended_at,
    )


def _task_response(record: AgentTask) -> AgentTaskResponse:
    return AgentTaskResponse(
        task_id=record.task_id,
        agent_type=record.agent_type,
        objective=sanitize_runtime_text(record.objective),
        status=record.status,
        priority=record.priority,
        attempts=record.attempts,
        max_attempts=record.max_attempts,
        next_attempt_at=record.next_attempt_at,
        heartbeat_at=record.heartbeat_at,
        error_category=record.error_category,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _event_response(record: AgentEvent) -> AgentEventResponse:
    return AgentEventResponse(
        event_id=record.event_id,
        sequence=record.sequence,
        event_type=record.event_type,
        producer=record.producer,
        payload=sanitize_runtime_summary(record.payload),
        correlation_id=record.correlation_id,
        causation_id=record.causation_id,
        created_at=record.created_at,
    )


def _step_response(record: AgentStep, tool_calls: list[AgentToolCall]) -> AgentStepResponse:
    return AgentStepResponse(
        step_id=record.step_id,
        task_id=record.task_id,
        agent_type=record.agent_type,
        status=record.status,
        input_summary=sanitize_runtime_summary(record.input_summary),
        decision=sanitize_runtime_summary(record.decision),
        output_summary=sanitize_runtime_summary(record.output_summary),
        model_workload=record.model_workload,
        started_at=record.started_at,
        ended_at=record.ended_at,
        created_at=record.created_at,
        tool_calls=[_tool_call_response(tool_call) for tool_call in tool_calls],
    )


def _tool_call_response(record: AgentToolCall) -> AgentToolCallResponse:
    return AgentToolCallResponse(
        tool_call_id=record.tool_call_id,
        tool_name=record.tool_name,
        tool_version=record.tool_version,
        risk_level=record.risk_level,
        output_summary=sanitize_runtime_summary(record.output_summary),
        status=record.status,
        duration_ms=record.duration_ms,
        audit_id=record.audit_id,
        created_at=record.created_at,
    )


__all__ = ["router"]
