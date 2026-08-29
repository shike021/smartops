from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from collections.abc import Callable

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from aiops_common.agent_contracts import ExecutionTaskPlan
from aiops_common.crypto import canonical_json, sha256_hex
from aiops_common.safe_text import assert_no_secret_material
from center.backend.app.action.execution_capabilities import (
    codex_agent_baseline,
    get_execution_capability,
    is_codex_agent_tool,
    list_planning_capability_metadata,
    normalize_execution_tool_name,
)
from center.backend.app.agents.repository import AgentRuntimeRepository, ClaimedAgentTask
from center.backend.app.agents.runtime import AgentDispatchResult
from center.backend.app.models import AgentCodexRun, AgentSession, Asset, AssetMemory, ExecutionTask
from center.backend.app.services.execution_tasks import (
    ExecutionTaskError,
    ExecutionTaskPlanner,
    _derive_capability_params,
    _eligible_capabilities,
)
from center.backend.app.services.execution_workflow import (
    ExecutionWorkflowConflict,
    ExecutionWorkflowRepository,
)


MAX_ASSET_MEMORY_ITEMS = 10
MAX_ASSET_MEMORY_CHARACTERS = 8000


@dataclass(frozen=True)
class PhaseContext:
    context: dict[str, Any]
    context_hash: str


class PhaseContextBuilder:
    """Build a bounded, deterministic and secret-free phase input from PostgreSQL facts."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def build(self, execution_task_id: str) -> PhaseContext:
        task = self.session.get(ExecutionTask, execution_task_id)
        if task is None:
            raise ExecutionTaskError("执行任务不存在", 404)
        assets = list(self.session.scalars(select(Asset).order_by(Asset.asset_id)))
        if task.asset_id:
            assets = [asset for asset in assets if asset.asset_id == task.asset_id]
        if not assets:
            raise ExecutionTaskError("当前没有可用于任务规划的资产", 409)

        capabilities = _eligible_capabilities(
            task.description,
            list_planning_capability_metadata(),
        )
        if not capabilities:
            raise ExecutionTaskError("当前没有与任务匹配的已注册执行工具", 409)
        resolved_asset_types = sorted(
            {str(asset.asset_type) for asset in assets if asset.asset_type}
        )

        context = {
            "execution_task_id": task.execution_task_id,
            "task_version": task.version,
            "task_description": task.description,
            "replanning_reason": task.failure_category,
            "previous_plan_id": task.active_plan_id,
            "resolved_asset_id": task.asset_id,
            "asset_catalog": [
                {
                    "asset_id": asset.asset_id,
                    "hostname": asset.hostname,
                    "ip": asset.ip,
                    "asset_type": asset.asset_type,
                    "tags": [str(tag) for tag in (asset.tags or [])],
                }
                for asset in assets
            ],
            "asset_memory": self._asset_memory([asset.asset_id for asset in assets]),
            "execution_mode": "three_phase_codex_agent",
            "capability_catalog": [
                {
                    "tool_name": str(item["tool_name"]),
                    "name": str(item["name"]),
                    "description": str(item["description"]),
                    "asset_types": [str(value) for value in (item.get("asset_types") or [])],
                    "risk_level": str(item["risk_level"]),
                    "is_read_only": bool(item.get("is_read_only")),
                    "required_privilege": str(item["required_privilege"]),
                }
                for item in capabilities
            ],
            "tool_catalog": [
                {
                    "tool_name": str(item["tool_name"]),
                    "risk_level": str(item["risk_level"]),
                    "description": str(item["description"]),
                }
                for item in capabilities
            ],
            # 兼容尚未升级的 Cloud 规划端。这里的值已经是注册工具名，
            # Center 收到 legacy playbook_id 后会立即规范化为 tool_name。
            "playbook_catalog": [
                {
                    "playbook_id": str(item["tool_name"]),
                    "name": str(item["name"]),
                    "asset_types": (
                        resolved_asset_types
                        if "*" in {str(value) for value in (item.get("asset_types") or [])}
                        else [str(value) for value in (item.get("asset_types") or [])]
                    ),
                    "risk_level": str(item["risk_level"]),
                    "is_read_only": bool(item.get("is_read_only")),
                }
                for item in capabilities
            ],
        }
        assert_no_secret_material(context, path="planning_phase_context")
        return PhaseContext(
            context=context,
            context_hash=sha256_hex(canonical_json(context)),
        )

    def _asset_memory(self, asset_ids: list[str]) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        records = list(
            self.session.scalars(
                select(AssetMemory)
                .where(
                    AssetMemory.asset_id.in_(asset_ids),
                    AssetMemory.superseded_at.is_(None),
                    or_(AssetMemory.valid_until.is_(None), AssetMemory.valid_until > now),
                )
                .order_by(AssetMemory.created_at.desc(), AssetMemory.memory_id.desc())
                .limit(MAX_ASSET_MEMORY_ITEMS)
            )
        )
        result: list[dict[str, Any]] = []
        used_characters = 0
        for record in records:
            remaining = MAX_ASSET_MEMORY_CHARACTERS - used_characters
            if remaining <= 0:
                break
            summary = record.summary[:remaining]
            result.append(
                {
                    "memory_id": record.memory_id,
                    "asset_id": record.asset_id,
                    "category": record.category,
                    "summary": summary,
                    "confidence": record.confidence,
                    "verified": record.verified,
                    "source_object_type": record.source_object_type,
                    "source_object_id": record.source_object_id,
                }
            )
            used_characters += len(summary)
        return result


class ExecutionPlanningAgent:
    """Phase 1 handler used by the existing Supervisor agent type."""

    def __init__(
        self,
        session: Session,
        *,
        planner: ExecutionTaskPlanner,
        model_alias: str = "smartops-managed-planner-v1",
        task_enqueuer: Callable[[str], None] | None = None,
    ) -> None:
        self.session = session
        self.planner = planner
        self.model_alias = model_alias
        self.task_enqueuer = task_enqueuer

    def run(self, task: ClaimedAgentTask) -> AgentDispatchResult:
        if task.agent_type != "supervisor":
            raise ValueError("execution planning requires the supervisor agent type")
        runtime_session = self.session.get(AgentSession, task.session_id)
        if runtime_session is None or runtime_session.runtime_mode not in {
            "shadow",
            "diagnosis",
            "active",
        }:
            raise ValueError("execution planning is disabled for this runtime mode")
        execution_task_id = str(task.input_refs.get("execution_task_id") or "")
        if task.input_refs.get("workflow_kind") != "operator_execution" or not execution_task_id:
            raise ValueError("execution planning task inputs are incomplete")

        repository = ExecutionWorkflowRepository(self.session)
        record = self.session.get(ExecutionTask, execution_task_id)
        if record is None:
            raise ExecutionTaskError("执行任务不存在", 404)
        if record.status == "planned" and record.active_plan_id:
            return AgentDispatchResult.completed(
                {"execution_task_id": execution_task_id, "status": "planned", "replayed": True}
            )
        if record.status != "planning_queued":
            raise ExecutionWorkflowConflict("execution task is not ready for planning")

        record = repository.transition_task(
            execution_task_id,
            expected_version=record.version,
            from_statuses=("planning_queued",),
            target_status="planning",
            current_phase="planning",
        )
        repository.append_event(
            execution_task_id,
            producer="supervisor",
            event_type="planning.started",
            payload={"execution_task_id": execution_task_id},
            correlation_id=execution_task_id,
            causation_id=task.task_id,
        )

        phase_context = PhaseContextBuilder(self.session).build(execution_task_id)
        codex_run, _ = repository.start_codex_run(
            execution_task_id,
            phase="planning",
            model_alias=self.model_alias,
            context_hash=phase_context.context_hash,
            agent_task_id=task.task_id,
        )
        codex_run.status = "running"
        codex_run.started_at = datetime.now(timezone.utc)
        self.session.commit()

        try:
            plan = self.planner.plan(
                request_id=codex_run.codex_run_id,
                context=phase_context.context,
            )
            assert_no_secret_material(plan, path="planning_result")
            if plan.outcome == "clarification":
                return self._clarification(record, task, codex_run, plan)
            if plan.outcome == "unsupported":
                return self._unsupported(record, task, codex_run, plan)
            return self._persist_plan(record, task, codex_run, phase_context, plan)
        except Exception as exc:
            self.session.rollback()
            persisted = self.session.get(ExecutionTask, execution_task_id)
            if persisted is not None and persisted.status == "planning":
                persisted.status = "planning_failed"
                persisted.current_phase = "planning"
                persisted.failure_category = str(getattr(exc, "category", type(exc).__name__))[:64]
                persisted.version += 1
            run = self.session.get(AgentCodexRun, codex_run.codex_run_id)
            if run is not None:
                run.status = "failed"
                run.error_category = str(getattr(exc, "category", type(exc).__name__))[:64]
                run.ended_at = datetime.now(timezone.utc)
            self.session.commit()
            repository.append_event(
                execution_task_id,
                producer="supervisor",
                event_type="planning.failed",
                payload={"error_category": str(getattr(exc, "category", type(exc).__name__))[:64]},
                correlation_id=execution_task_id,
                causation_id=task.task_id,
            )
            raise

    def _persist_plan(
        self,
        record: ExecutionTask,
        task: ClaimedAgentTask,
        codex_run: AgentCodexRun,
        phase_context: PhaseContext,
        plan: ExecutionTaskPlan,
    ) -> AgentDispatchResult:
        assert plan.asset_id and plan.selected_tool_name
        assets = {item["asset_id"]: item for item in phase_context.context["asset_catalog"]}
        capabilities = {
            item["tool_name"]: item for item in phase_context.context["capability_catalog"]
        }
        tool_name = normalize_execution_tool_name(plan.selected_tool_name)
        selected_asset = assets.get(plan.asset_id)
        selected_capability = capabilities.get(tool_name)
        if selected_asset is None:
            raise ExecutionTaskError("AI 返回了资产目录之外的资产", 502)
        if record.asset_id and record.asset_id != plan.asset_id:
            raise ExecutionTaskError("AI 返回的资产与输入匹配结果不一致", 502)
        if selected_capability is None:
            raise ExecutionTaskError("AI 返回了未注册的执行工具", 502)
        supported_types = set(selected_capability["asset_types"])
        if "*" not in supported_types and selected_asset["asset_type"] not in supported_types:
            raise ExecutionTaskError("AI 返回的执行工具与目标资产类型不兼容", 502)
        if is_codex_agent_tool(tool_name):
            params: dict[str, str] = {}
            baseline_risk, required_privilege = codex_agent_baseline(record.description)
            command_scope = {
                "execution_mode": "codex_agent",
                "task_description_hash": sha256_hex(record.description),
                "validated_params": {},
            }
            verification_rules = [{"kind": "codex_result"}]
        else:
            params = _derive_capability_params(record.description, tool_name)
            get_execution_capability(tool_name).render_commands(params)
            baseline_risk = str(selected_capability["risk_level"])
            required_privilege = str(selected_capability["required_privilege"])
            command_scope = {"capability_id": tool_name, "validated_params": params}
            verification_rules = [{"kind": "tool_result", "tool_name": tool_name}]

        record.asset_id = plan.asset_id
        record.asset_resolution = record.asset_resolution or "ai_description"
        record.objective = plan.objective
        record.details = list(plan.details)
        record.playbook_id = None
        record.capability_id = tool_name
        record.risk_level = baseline_risk
        snapshot, _ = ExecutionWorkflowRepository(self.session).create_plan(
            record.execution_task_id,
            expected_task_version=record.version,
            context_hash=phase_context.context_hash,
            objective=plan.objective,
            asset_ids=[plan.asset_id],
            steps=[{"sequence": index + 1, "summary": detail} for index, detail in enumerate(plan.details)],
            tool_intents=[
                {
                    "tool_name": tool_name,
                }
            ],
            command_scope=command_scope,
            required_privilege=required_privilege,
            expected_results=list(plan.details),
            verification_rules=verification_rules,
            stop_conditions=["tool_failed", "approval_scope_exceeded", "execution_uncertain"],
            created_by_run_id=codex_run.codex_run_id,
        )
        run = self.session.get(AgentCodexRun, codex_run.codex_run_id)
        assert run is not None
        run.status = "completed"
        run.ended_at = datetime.now(timezone.utc)
        self.session.commit()
        ExecutionWorkflowRepository(self.session).append_event(
            record.execution_task_id,
            producer="supervisor",
            event_type="planning.completed",
            payload={
                "plan_id": snapshot.plan_id,
                "plan_version": snapshot.plan_version,
                "asset_ids": list(snapshot.asset_ids),
            },
            correlation_id=record.execution_task_id,
            causation_id=task.task_id,
        )
        risk_task = AgentRuntimeRepository(self.session).enqueue_task(
            task.session_id,
            "approval",
            "评估计划风险并执行审批策略",
            {
                "workflow_kind": "operator_execution",
                "execution_task_id": record.execution_task_id,
                "plan_id": snapshot.plan_id,
            },
            f"execution-risk:{record.execution_task_id}:{snapshot.plan_hash}",
            max_attempts=2,
        )
        if self.task_enqueuer is not None:
            self.task_enqueuer(risk_task.task_id)
        return AgentDispatchResult.completed(
            {
                "execution_task_id": record.execution_task_id,
                "status": "planned",
                "plan_id": snapshot.plan_id,
                "risk_agent_task_id": risk_task.task_id,
            }
        )

    def _clarification(
        self,
        record: ExecutionTask,
        task: ClaimedAgentTask,
        codex_run: AgentCodexRun,
        plan: ExecutionTaskPlan,
    ) -> AgentDispatchResult:
        record.objective = plan.objective
        record.details = list(plan.details)
        record.status = "waiting_clarification"
        record.version += 1
        codex_run.status = "completed"
        codex_run.ended_at = datetime.now(timezone.utc)
        self.session.commit()
        ExecutionWorkflowRepository(self.session).append_event(
            record.execution_task_id,
            producer="supervisor",
            event_type="planning.clarification_requested",
            payload={"question": str(plan.clarification_question)},
            correlation_id=record.execution_task_id,
            causation_id=task.task_id,
        )
        return AgentDispatchResult.completed(
            {"execution_task_id": record.execution_task_id, "status": "waiting_clarification"}
        )

    def _unsupported(
        self,
        record: ExecutionTask,
        task: ClaimedAgentTask,
        codex_run: AgentCodexRun,
        plan: ExecutionTaskPlan,
    ) -> AgentDispatchResult:
        record.asset_id = plan.asset_id or record.asset_id
        record.asset_resolution = record.asset_resolution or (
            "ai_description" if plan.asset_id else None
        )
        record.objective = plan.objective
        record.details = list(plan.details)
        record.status = "unsupported"
        record.current_phase = "planning"
        record.version += 1
        codex_run.status = "completed"
        codex_run.ended_at = datetime.now(timezone.utc)
        self.session.commit()
        ExecutionWorkflowRepository(self.session).append_event(
            record.execution_task_id,
            producer="supervisor",
            event_type="planning.unsupported",
            payload={"reason": plan.reason},
            correlation_id=record.execution_task_id,
            causation_id=task.task_id,
        )
        return AgentDispatchResult.completed(
            {"execution_task_id": record.execution_task_id, "status": "unsupported"}
        )


__all__ = ["ExecutionPlanningAgent", "PhaseContext", "PhaseContextBuilder"]
