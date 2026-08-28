from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aiops_common.crypto import canonical_json, sha256_hex
from center.backend.app.agents.contracts import AgentType, ensure_safe_runtime_payload, new_agent_id
from center.backend.app.models import (
    AgentCodexRun,
    AgentEvent,
    AgentSession,
    ExecutionPlanSnapshot,
    ExecutionTask,
    User,
)


class ExecutionWorkflowError(RuntimeError):
    pass


class ExecutionWorkflowConflict(ExecutionWorkflowError):
    pass


class ExecutionWorkflowNotFound(ExecutionWorkflowError):
    pass


class ExecutionWorkflowPermissionError(ExecutionWorkflowError):
    pass


class ExecutionWorkflowRepository:
    """Durable task facts shared by the three execution phases."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def create_plan(
        self,
        execution_task_id: str,
        *,
        expected_task_version: int,
        context_hash: str,
        objective: str,
        asset_ids: list[str],
        steps: list[dict[str, Any]],
        tool_intents: list[dict[str, Any]],
        command_scope: dict[str, Any],
        required_privilege: str,
        expected_results: list[Any],
        verification_rules: list[dict[str, Any]],
        stop_conditions: list[str],
        evidence_revision: int | None = None,
        created_by_run_id: str | None = None,
    ) -> tuple[ExecutionPlanSnapshot, bool]:
        plan_payload = {
            "execution_task_id": execution_task_id,
            "objective": objective,
            "asset_ids": asset_ids,
            "steps": steps,
            "tool_intents": tool_intents,
            "command_scope": command_scope,
            "required_privilege": required_privilege,
            "expected_results": expected_results,
            "verification_rules": verification_rules,
            "stop_conditions": stop_conditions,
            "evidence_revision": evidence_revision,
            "context_hash": context_hash,
        }
        ensure_safe_runtime_payload(plan_payload, path="execution_plan")
        plan_hash = sha256_hex(canonical_json(plan_payload))
        existing = self.session.scalar(
            select(ExecutionPlanSnapshot).where(
                ExecutionPlanSnapshot.execution_task_id == execution_task_id,
                ExecutionPlanSnapshot.context_hash == context_hash,
            )
        )
        if existing is not None:
            if existing.plan_hash != plan_hash:
                raise ExecutionWorkflowConflict(
                    "the same context hash cannot be reused with different plan content"
                )
            return existing, False

        task = self._task(execution_task_id)
        self._validate_requester(task)
        plan_version = int(
            self.session.scalar(
                select(func.max(ExecutionPlanSnapshot.plan_version)).where(
                    ExecutionPlanSnapshot.execution_task_id == execution_task_id
                )
            )
            or 0
        ) + 1
        plan_id = f"plan_{uuid4().hex}"
        transitioned = self.session.execute(
            update(ExecutionTask)
            .where(
                ExecutionTask.execution_task_id == execution_task_id,
                ExecutionTask.version == expected_task_version,
                ExecutionTask.status.in_(
                    ("planning", "planning_queued", "waiting_clarification")
                ),
            )
            .values(
                active_plan_id=plan_id,
                version=ExecutionTask.version + 1,
                current_phase="risk",
                status="planned",
                failure_category=None,
                updated_at=datetime.now(timezone.utc),
            )
            .execution_options(synchronize_session=False)
            .returning(ExecutionTask.execution_task_id)
        ).scalar_one_or_none()
        if transitioned is None:
            self.session.rollback()
            raise ExecutionWorkflowConflict(
                "execution task version or state changed while creating the plan"
            )

        record = ExecutionPlanSnapshot(
            plan_id=plan_id,
            execution_task_id=execution_task_id,
            plan_version=plan_version,
            plan_hash=plan_hash,
            objective=objective,
            asset_ids=asset_ids,
            steps=steps,
            tool_intents=tool_intents,
            command_scope=command_scope,
            required_privilege=required_privilege,
            expected_results=expected_results,
            verification_rules=verification_rules,
            stop_conditions=stop_conditions,
            evidence_revision=evidence_revision,
            context_hash=context_hash,
            created_by_run_id=created_by_run_id,
        )
        self.session.add(record)
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            replay = self.session.scalar(
                select(ExecutionPlanSnapshot).where(
                    ExecutionPlanSnapshot.execution_task_id == execution_task_id,
                    ExecutionPlanSnapshot.context_hash == context_hash,
                )
            )
            if replay is not None and replay.plan_hash == plan_hash:
                return replay, False
            raise ExecutionWorkflowConflict("plan creation conflicted with another writer") from exc
        self.session.refresh(record)
        return record, True

    def append_event(
        self,
        execution_task_id: str,
        *,
        producer: AgentType,
        event_type: str,
        payload: dict[str, Any],
        correlation_id: str,
        causation_id: str | None = None,
    ) -> AgentEvent:
        ensure_safe_runtime_payload(payload, path="execution_event")
        task = self._task(execution_task_id)
        if task.agent_session_id is None:
            raise ExecutionWorkflowConflict("execution task has no AgentSession")
        session_query = select(AgentSession).where(
            AgentSession.session_id == task.agent_session_id
        )
        task_query = select(ExecutionTask).where(
            ExecutionTask.execution_task_id == execution_task_id
        )
        if self.session.get_bind().dialect.name == "postgresql":
            session_query = session_query.with_for_update()
            task_query = task_query.with_for_update()
        runtime_session = self.session.scalar(session_query)
        locked_task = self.session.scalar(task_query)
        if runtime_session is None or locked_task is None:
            raise ExecutionWorkflowNotFound("execution task runtime state not found")
        sequence = runtime_session.next_event_sequence
        runtime_session.next_event_sequence = sequence + 1
        locked_task.last_event_sequence = sequence
        event = AgentEvent(
            event_id=new_agent_id("agevt_"),
            session_id=runtime_session.session_id,
            sequence=sequence,
            event_type=event_type,
            producer=producer,
            payload=payload,
            correlation_id=correlation_id,
            causation_id=causation_id,
        )
        self.session.add(event)
        self.session.commit()
        self.session.refresh(event)
        return event

    def start_codex_run(
        self,
        execution_task_id: str,
        *,
        phase: str,
        model_alias: str,
        context_hash: str,
        agent_task_id: str | None = None,
    ) -> tuple[AgentCodexRun, bool]:
        task = self._task(execution_task_id)
        self._validate_requester(task)
        existing = self.session.scalar(
            select(AgentCodexRun).where(
                AgentCodexRun.execution_task_id == execution_task_id,
                AgentCodexRun.phase == phase,
                AgentCodexRun.context_hash == context_hash,
            )
        )
        if existing is not None:
            return existing, False
        record = AgentCodexRun(
            codex_run_id=f"agcr_{uuid4().hex}",
            execution_task_id=execution_task_id,
            session_id=task.agent_session_id,
            agent_task_id=agent_task_id,
            phase=phase,
            model_alias=model_alias,
            context_hash=context_hash,
            status="created",
            token_usage={},
        )
        self.session.add(record)
        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            replay = self.session.scalar(
                select(AgentCodexRun).where(
                    AgentCodexRun.execution_task_id == execution_task_id,
                    AgentCodexRun.phase == phase,
                    AgentCodexRun.context_hash == context_hash,
                )
            )
            if replay is not None:
                return replay, False
            raise
        self.session.refresh(record)
        return record, True

    def transition_task(
        self,
        execution_task_id: str,
        *,
        expected_version: int,
        from_statuses: Iterable[str],
        target_status: str,
        current_phase: str,
        failure_category: str | None = None,
    ) -> ExecutionTask:
        transitioned = self.session.execute(
            update(ExecutionTask)
            .where(
                ExecutionTask.execution_task_id == execution_task_id,
                ExecutionTask.version == expected_version,
                ExecutionTask.status.in_(tuple(from_statuses)),
            )
            .values(
                version=ExecutionTask.version + 1,
                status=target_status,
                current_phase=current_phase,
                failure_category=failure_category,
                updated_at=datetime.now(timezone.utc),
            )
            .execution_options(synchronize_session=False)
            .returning(ExecutionTask.execution_task_id)
        ).scalar_one_or_none()
        if transitioned is None:
            self.session.rollback()
            raise ExecutionWorkflowConflict("execution task version or state changed")
        self.session.commit()
        self.session.expire_all()
        return self._task(execution_task_id)

    def _task(self, execution_task_id: str) -> ExecutionTask:
        task = self.session.get(ExecutionTask, execution_task_id)
        if task is None:
            raise ExecutionWorkflowNotFound("execution task not found")
        return task

    def _validate_requester(self, task: ExecutionTask) -> None:
        if task.requested_by_user_id is None:
            return
        requester = self.session.get(User, task.requested_by_user_id)
        if requester is None or not requester.is_active:
            raise ExecutionWorkflowPermissionError("execution task requester is not active")


__all__ = [
    "ExecutionWorkflowConflict",
    "ExecutionWorkflowError",
    "ExecutionWorkflowNotFound",
    "ExecutionWorkflowPermissionError",
    "ExecutionWorkflowRepository",
]
