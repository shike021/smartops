from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from aiops_common.agent_contracts import ExecutionTaskPlan
from center.backend.app.agents.execution_planning import (
    ExecutionPlanningAgent,
    PhaseContextBuilder,
)
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.worker import run_agent_task_worker
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import (
    AgentEvent,
    AgentTask,
    Asset,
    AssetMemory,
    ExecutionPlanSnapshot,
    ExecutionTask,
)
from center.backend.app.services.execution_tasks import ExecutionTaskService
from center.backend.app.schemas import ExecutionTaskCreate


class _Planner:
    def __init__(self, result: ExecutionTaskPlan) -> None:
        self.result = result
        self.calls: list[dict] = []

    def plan(self, *, request_id: str, context: dict) -> ExecutionTaskPlan:
        self.calls.append({"request_id": request_id, "context": context})
        return self.result


def test_active_create_returns_queued_task_and_worker_persists_plan_and_events() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    planner = _Planner(
        ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_000001",
            objective="检查目标主机到 8.8.8.8 的网络延时",
            details=["执行受控网络探测", "确认丢包率和往返延时"],
            tool_name="codex.agent.v1",
        )
    )
    with factory() as session:
        session.add(
            Asset(
                asset_id="asset_000001",
                hostname="ops-01",
                ip="192.168.88.10",
                asset_type="host_linux",
                os_type="linux",
                tags=["测试"],
            )
        )
        session.commit()
        record, created = ExecutionTaskService(
            session,
            planner,
            runtime_mode="active",
            task_enqueuer=enqueued.append,
        ).create(
            ExecutionTaskCreate(
                idempotency_key="async-plan-1",
                asset_ref="asset_000001",
                description="ping 8.8.8.8 的延时",
            )
        )

        assert created is True
        assert record.status == "planning_queued"
        assert record.agent_session_id is not None
        planning_task = session.scalar(select(AgentTask))
        assert planning_task is not None
        assert planning_task.agent_type == "supervisor"
        assert planning_task.input_refs == {
            "workflow_kind": "operator_execution",
            "execution_task_id": record.execution_task_id,
        }
        assert enqueued == [planning_task.task_id]
        assert planner.calls == []

        claimed = AgentRuntimeRepository(session).claim_task(planning_task.task_id)
        assert claimed is not None
        result = ExecutionPlanningAgent(session, planner=planner).run(claimed)
        assert result.output_summary["status"] == "planned"
        assert AgentRuntimeRepository(session).complete_task(
            claimed.task_id,
            claimed.lease_token,
            result.output_summary,
        )

        session.expire_all()
        persisted = session.get(ExecutionTask, record.execution_task_id)
        assert persisted is not None
        assert persisted.status == "planned"
        assert persisted.asset_id == "asset_000001"
        assert persisted.active_plan_id is not None
        plan = session.get(ExecutionPlanSnapshot, persisted.active_plan_id)
        assert plan is not None
        assert plan.plan_version == 1
        assert persisted.playbook_id is None
        assert persisted.capability_id == "codex.agent.v1"
        assert plan.tool_intents == [{"tool_name": "codex.agent.v1"}]
        assert plan.command_scope["execution_mode"] == "codex_agent"
        events = list(
            session.scalars(
                select(AgentEvent)
                .where(AgentEvent.session_id == persisted.agent_session_id)
                .order_by(AgentEvent.sequence)
            )
        )
        assert [event.event_type for event in events] == [
            "execution.task.created",
            "planning.started",
            "planning.completed",
        ]
        assert persisted.last_event_sequence == events[-1].sequence


def test_phase_context_uses_only_live_bounded_asset_memory_and_is_deterministic() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime.now(timezone.utc)
    with factory() as session:
        session.add(
            Asset(
                asset_id="asset_000001",
                hostname="ops-01",
                ip="192.168.88.10",
                asset_type="host_linux",
                os_type="linux",
                tags=[],
            )
        )
        runtime = AgentRuntimeRepository(session).create_session(
            kind="operator_execution",
            goal="检查主机",
            trigger_source="console",
            asset_ids=["asset_000001"],
            runtime_mode="active",
        )
        task = ExecutionTask(
            execution_task_id="optask_context",
            idempotency_key="context-1",
            description="查看硬盘使用量",
            asset_id="asset_000001",
            asset_resolution="input_match",
            status="planning_queued",
            current_phase="planning",
            version=1,
            last_event_sequence=0,
            agent_session_id=runtime.session_id,
        )
        session.add(task)
        for index in range(14):
            session.add(
                AssetMemory(
                    memory_id=f"agmem_{index}",
                    asset_id="asset_000001",
                    category="verified_fact",
                    summary=f"安全事实 {index}",
                    confidence=0.9,
                    source_session_id=runtime.session_id,
                    source_object_type="test",
                    source_object_id=f"source_{index}",
                    verified=True,
                    valid_until=(now - timedelta(days=1) if index == 0 else now + timedelta(days=1)),
                    superseded_at=(now if index == 1 else None),
                    created_at=now + timedelta(seconds=index),
                )
            )
        session.commit()

        first = PhaseContextBuilder(session).build(task.execution_task_id)
        second = PhaseContextBuilder(session).build(task.execution_task_id)

        assert first.context_hash == second.context_hash
        memories = first.context["asset_memory"]
        assert len(memories) == 10
        assert all(item["summary"] not in {"安全事实 0", "安全事实 1"} for item in memories)
        assert sum(len(item["summary"]) for item in memories) <= 8000
        assert "credentials" not in first.context


def test_directory_task_plans_registered_tool_and_freezes_path_without_playbook() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    planner = _Planner(
        ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_000001",
            objective="查看 root 目录内容",
            details=["列出 /root 目录中的一级文件和子目录"],
            tool_name="codex.agent.v1",
        )
    )
    with factory() as session:
        session.add(
            Asset(
                asset_id="asset_000001",
                hostname="ops-01",
                ip="192.168.88.10",
                asset_type="host_linux",
                os_type="linux",
                tags=[],
            )
        )
        session.commit()
        record, _ = ExecutionTaskService(
            session,
            planner,
            runtime_mode="active",
            task_enqueuer=lambda _task_id: None,
        ).create(
            ExecutionTaskCreate(
                idempotency_key="directory-plan-1",
                asset_ref="asset_000001",
                description="查看 /root 目录有什么文件",
            )
        )
        planning_task = session.scalar(select(AgentTask))
        assert planning_task is not None
        claimed = AgentRuntimeRepository(session).claim_task(planning_task.task_id)
        assert claimed is not None

        ExecutionPlanningAgent(session, planner=planner).run(claimed)

        session.expire_all()
        persisted = session.get(ExecutionTask, record.execution_task_id)
        assert persisted is not None
        assert persisted.capability_id == "codex.agent.v1"
        assert persisted.playbook_id is None
        plan = session.get(ExecutionPlanSnapshot, persisted.active_plan_id)
        assert plan is not None
        assert plan.command_scope["execution_mode"] == "codex_agent"


def test_unregistered_operation_is_planned_for_codex_agent_instead_of_unsupported() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    planner = _Planner(
        ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_000001",
            objective="查看目标主机上的 sdwnet 运行状态",
            details=["识别 sdwnet 的运行方式", "读取进程、服务与状态信息"],
            tool_name="codex.agent.v1",
        )
    )
    with factory() as session:
        session.add(
            Asset(
                asset_id="asset_000001",
                hostname="wings-97",
                ip="192.168.88.97",
                asset_type="host_linux",
                os_type="linux",
                tags=[],
            )
        )
        session.commit()
        record, _ = ExecutionTaskService(
            session,
            planner,
            runtime_mode="active",
            task_enqueuer=lambda _task_id: None,
        ).create(
            ExecutionTaskCreate(
                idempotency_key="codex-agent-plan-1",
                asset_ref="asset_000001",
                description="查看下 sdwnet 运行状态",
            )
        )
        planning_task = session.scalar(select(AgentTask))
        assert planning_task is not None
        claimed = AgentRuntimeRepository(session).claim_task(planning_task.task_id)
        assert claimed is not None

        result = ExecutionPlanningAgent(session, planner=planner).run(claimed)

        assert result.output_summary["status"] == "planned"
        assert planner.calls[0]["context"]["execution_mode"] == "three_phase_codex_agent"
        assert any(
            item["tool_name"] == "codex.agent.v1"
            for item in planner.calls[0]["context"]["capability_catalog"]
        )
        legacy_entry = next(
            item
            for item in planner.calls[0]["context"]["playbook_catalog"]
            if item["playbook_id"] == "codex.agent.v1"
        )
        assert legacy_entry["asset_types"] == ["host_linux"]
        session.expire_all()
        persisted = session.get(ExecutionTask, record.execution_task_id)
        assert persisted is not None
        assert persisted.status == "planned"
        assert persisted.capability_id == "codex.agent.v1"
        assert persisted.risk_level == "R0"
        plan = session.get(ExecutionPlanSnapshot, persisted.active_plan_id)
        assert plan is not None
        assert plan.tool_intents == [{"tool_name": "codex.agent.v1"}]
        assert plan.command_scope["execution_mode"] == "codex_agent"
        assert plan.required_privilege == "read"


def test_planning_can_request_clarification_without_creating_plan() -> None:
    engine, factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    planner = _Planner(
        ExecutionTaskPlan(
            outcome="clarification",
            objective="需要确认目标资产",
            details=["当前描述无法唯一定位资产"],
            reason="存在多个候选资产",
            clarification_question="请选择需要检查的目标资产。",
        )
    )
    with factory() as session:
        session.add_all(
            [
                Asset(asset_id="asset_a", hostname="ops-a", ip="10.0.0.1", asset_type="linux", os_type="linux", tags=[]),
                Asset(asset_id="asset_b", hostname="ops-b", ip="10.0.0.2", asset_type="linux", os_type="linux", tags=[]),
            ]
        )
        session.commit()
        record, _ = ExecutionTaskService(
            session,
            planner,
            runtime_mode="diagnosis",
            task_enqueuer=lambda _task_id: None,
        ).create(
            ExecutionTaskCreate(
                idempotency_key="clarify-1",
                description="检查服务器",
            )
        )
        agent_task = session.scalar(select(AgentTask))
        assert agent_task is not None
        claimed = AgentRuntimeRepository(session).claim_task(agent_task.task_id)
        assert claimed is not None
        result = ExecutionPlanningAgent(session, planner=planner).run(claimed)
        assert result.output_summary["status"] == "waiting_clarification"
        session.expire_all()
        persisted = session.get(ExecutionTask, record.execution_task_id)
        assert persisted is not None
        assert persisted.status == "waiting_clarification"
        assert persisted.active_plan_id is None
        event = session.scalar(
            select(AgentEvent).where(AgentEvent.event_type == "planning.clarification_requested")
        )
        assert event is not None
        assert event.payload["question"] == "请选择需要检查的目标资产。"
