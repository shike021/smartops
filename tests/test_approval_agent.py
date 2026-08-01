from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from center.backend.app.agents.approval import (
    ApprovalAgent,
    ApprovalAgentRequest,
    ApprovalAgentResult,
    finalize_approval_agent_task,
)
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.runtime import AgentDispatcher
from center.backend.app.agents.worker import get_agent_dispatcher
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import (
    AgentSession,
    AgentTask,
    ApprovalRequest as ApprovalRequestModel,
    Asset,
    CollectionJob,
    Incident,
    User,
)


def _seed_approval_assets(session) -> None:
    session.add(
        Asset(
            asset_id="asset_apr_1",
            hostname="web01",
            ip="10.0.0.1",
            asset_type="nginx",
            os_type="linux",
        )
    )


def _seed_approval_user(session, *, user_id: int = 1) -> User:
    user = User(
        id=user_id,
        username="admin",
        password_hash="hashed",
        role="system_admin",
        is_active=True,
    )
    session.add(user)
    session.flush()
    return user


def _seed_approval_session(session, *, runtime_mode: str = "active") -> AgentSession:
    _seed_approval_assets(session)
    repository = AgentRuntimeRepository(
        session,
        now=lambda: datetime(2026, 7, 30, tzinfo=timezone.utc),
    )
    runtime_session = repository.create_session(
        kind="incident_detected",
        goal="检测到事件需要审批",
        trigger_source="scheduled",
        asset_ids=["asset_apr_1"],
        runtime_mode=runtime_mode,
    )
    repository.update_session_status(
        runtime_session.session_id,
        "running",
        expected_version=runtime_session.version,
    )
    return runtime_session


def _seed_incident(session, *, incident_id: str = "inc_apr_test") -> Incident:
    incident = Incident(
        incident_id=incident_id,
        title="测试事件",
        severity="high",
        status="open",
        asset_ids=["asset_apr_1"],
        evidence={"collection_run_id": "run_apr_test"},
        evidence_revision=1,
    )
    session.add(incident)
    session.flush()
    return incident


def _seed_approval_task(
    session,
    *,
    session_id: str | None = None,
    incident_id: str = "inc_apr_test",
    risk_level: str = "R1",
    playbook_id: str = "nginx_config_test",
    channel_id: str = "ch_webhook_1",
    approval_group: str = "运维审批组",
    evidence_revision: int = 1,
    actor_user_id: int | None = None,
) -> AgentTask:
    if session_id is None:
        runtime_session = _seed_approval_session(session)
        session_id = runtime_session.session_id
    _seed_incident(session, incident_id=incident_id)
    repository = AgentRuntimeRepository(
        session,
        now=lambda: datetime(2026, 7, 30, tzinfo=timezone.utc),
    )
    return repository.enqueue_task(
        session_id,
        "approval",
        f"审批 {playbook_id}",
        {
            "incident_id": incident_id,
            "playbook_id": playbook_id,
            "risk_level": risk_level,
            "params": {"asset_id": "asset_apr_1"},
            "channel_id": channel_id,
            "approval_group": approval_group,
            "evidence_revision": evidence_revision,
            "actor_user_id": actor_user_id,
        },
        f"approval:{incident_id}:{playbook_id}:{evidence_revision}",
    )


class TestApprovalAgentRequest:
    def test_rejects_unknown_fields(self) -> None:
        with pytest.raises(ValidationError):
            ApprovalAgentRequest.model_validate(
                {
                    "incident_id": "inc_1",
                    "playbook_id": "nginx_config_test",
                    "risk_level": "R1",
                    "channel_id": "ch_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                    "unknown_field": True,
                }
            )

    def test_rejects_invalid_risk_level(self) -> None:
        with pytest.raises(ValidationError):
            ApprovalAgentRequest.model_validate(
                {
                    "incident_id": "inc_1",
                    "playbook_id": "nginx_config_test",
                    "risk_level": "R99",
                    "channel_id": "ch_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                }
            )

    def test_rejects_missing_required_fields(self) -> None:
        with pytest.raises(ValidationError):
            ApprovalAgentRequest.model_validate({"risk_level": "R1"})


class TestApprovalAgent:
    def test_r0_auto_approves(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_r0")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "R0 审批",
                {
                    "incident_id": "inc_r0",
                    "playbook_id": "safe_check",
                    "risk_level": "R0",
                    "params": {},
                    "channel_id": "ch_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                },
                "approval:inc_r0:safe_check:1",
            )
            task = repository.claim_task(task.task_id)
            agent = ApprovalAgent(session)
            result = agent.run(task)
            assert result.state == "completed"
            assert result.output_summary["outcome"] == "auto_approved"
            assert result.output_summary["approval_request_id"] is None
            assert result.output_summary["risk_level"] == "R0"

    def test_r3_blocks(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_r3")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "R3 审批",
                {
                    "incident_id": "inc_r3",
                    "playbook_id": "dangerous_op",
                    "risk_level": "R3",
                    "params": {},
                    "channel_id": "ch_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                },
                "approval:inc_r3:dangerous_op:1",
            )
            task = repository.claim_task(task.task_id)
            agent = ApprovalAgent(session)
            result = agent.run(task)
            assert result.state == "completed"
            assert result.output_summary["outcome"] == "blocked"
            assert result.output_summary["approval_request_id"] is None
            assert result.output_summary["risk_level"] == "R3"

    def test_r1_creates_approval_and_waits(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_approval_user(session)
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_r1")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "R1 审批",
                {
                    "incident_id": "inc_r1",
                    "playbook_id": "nginx_config_test",
                    "risk_level": "R1",
                    "params": {"asset_id": "asset_apr_1"},
                    "channel_id": "ch_webhook_1",
                    "approval_group": "运维审批组",
                    "evidence_revision": 1,
                },
                "approval:inc_r1:nginx_config_test:1",
            )
            task = repository.claim_task(task.task_id)
            agent = ApprovalAgent(session)
            result = agent.run(task)
            assert result.state == "waiting_external"
            assert result.output_summary["outcome"] == "pending_approval"
            assert result.output_summary["approval_request_id"] is not None
            approval_id = result.output_summary["approval_request_id"]
            approval = session.get(ApprovalRequestModel, approval_id)
            assert approval is not None
            assert approval.incident_id == "inc_r1"
            assert approval.playbook_id == "nginx_config_test"
            assert approval.status == "pending"
            assert approval.agent_task_id == task.task_id
            assert approval.risk_level == "R1"

    def test_r2_creates_approval_and_waits(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_approval_user(session)
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_r2")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "R2 审批",
                {
                    "incident_id": "inc_r2",
                    "playbook_id": "admin_only_op",
                    "risk_level": "R2",
                    "params": {},
                    "channel_id": "ch_webhook_1",
                    "approval_group": "管理员审批组",
                    "evidence_revision": 1,
                },
                "approval:inc_r2:admin_only_op:1",
            )
            task = repository.claim_task(task.task_id)
            agent = ApprovalAgent(session)
            result = agent.run(task)
            assert result.state == "waiting_external"
            assert result.output_summary["outcome"] == "pending_approval"
            assert result.output_summary["approval_request_id"] is not None
            approval = session.get(
                ApprovalRequestModel, result.output_summary["approval_request_id"]
            )
            assert approval is not None
            assert approval.status == "pending"
            assert approval.agent_task_id == task.task_id
            assert approval.risk_level == "R2"

    def test_distinct_agent_tasks_create_distinct_approvals(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_approval_user(session)
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_idem")
            repository = AgentRuntimeRepository(session)
            input_refs = {
                "incident_id": "inc_idem",
                "playbook_id": "nginx_config_test",
                "risk_level": "R1",
                "params": {"asset_id": "asset_apr_1"},
                "channel_id": "ch_webhook_1",
                "approval_group": "运维审批组",
                "evidence_revision": 1,
            }
            task1 = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "审批 1",
                input_refs,
                "approval:inc_idem:nginx_config_test:1",
            )
            task1 = repository.claim_task(task1.task_id)
            result1 = ApprovalAgent(session).run(task1)
            assert result1.output_summary["outcome"] == "pending_approval"
            first_approval_id = result1.output_summary["approval_request_id"]

            # A distinct Agent task needs its own lifecycle link.
            session.flush()
            task2 = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "审批 2",
                input_refs,
                "approval:inc_idem:nginx_config_test:1:dup",
            )
            task2 = repository.claim_task(task2.task_id)
            result2 = ApprovalAgent(session).run(task2)
            assert result2.output_summary["outcome"] == "pending_approval"
            assert result2.output_summary["approval_request_id"] != first_approval_id

            approvals = session.scalars(
                select(ApprovalRequestModel).where(
                    ApprovalRequestModel.incident_id == "inc_idem",
                    ApprovalRequestModel.playbook_id == "nginx_config_test",
                )
            ).all()
            assert len(approvals) == 2

    def test_rejects_wrong_agent_type(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_approval_session(session)
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "采集任务",
                {"asset_ids": ["asset_apr_1"], "template_id": "nginx_basic_collect", "purpose": "scheduled"},
                "det:wrong_type",
            )
            task = repository.claim_task(task.task_id)
            agent = ApprovalAgent(session)
            with pytest.raises(ValueError, match="another agent"):
                agent.run(task)

    def test_off_mode_raises(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_approval_session(session, runtime_mode="off")
            _seed_incident(session, incident_id="inc_off")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "审批",
                {
                    "incident_id": "inc_off",
                    "playbook_id": "nginx_config_test",
                    "risk_level": "R1",
                    "params": {},
                    "channel_id": "ch_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                },
                "approval:inc_off:nginx:1",
            )
            task = repository.claim_task(task.task_id)
            agent = ApprovalAgent(session)
            with pytest.raises(ValueError, match="disabled"):
                agent.run(task)

    def test_shadow_mode_raises(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_approval_session(session, runtime_mode="shadow")
            _seed_incident(session, incident_id="inc_shadow")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "审批",
                {
                    "incident_id": "inc_shadow",
                    "playbook_id": "nginx_config_test",
                    "risk_level": "R1",
                    "params": {},
                    "channel_id": "ch_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                },
                "approval:inc_shadow:nginx:1",
            )
            task = repository.claim_task(task.task_id)
            agent = ApprovalAgent(session)
            with pytest.raises(ValueError, match="disabled"):
                agent.run(task)

    def test_diagnosis_mode_raises(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            task = _seed_approval_task(session, session_id=_seed_approval_session(session, runtime_mode="diagnosis").session_id)
            task = AgentRuntimeRepository(session).claim_task(task.task_id)

            with pytest.raises(ValueError, match="disabled"):
                ApprovalAgent(session).run(task)

    def test_missing_session_raises(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                "ags_nonexistent",
                "approval",
                "审批",
                {
                    "incident_id": "inc_1",
                    "playbook_id": "nginx_config_test",
                    "risk_level": "R1",
                    "params": {},
                    "channel_id": "ch_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                },
                "approval:nonexistent:nginx:1",
            )
            task = repository.claim_task(task.task_id)
            agent = ApprovalAgent(session)
            with pytest.raises(ValueError, match="does not exist"):
                agent.run(task)


class TestApprovalDispatcher:
    def test_dispatcher_registers_approval_agent(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_approval_user(session)
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_disp")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "审批",
                {
                    "incident_id": "inc_disp",
                    "playbook_id": "nginx_config_test",
                    "risk_level": "R1",
                    "params": {},
                    "channel_id": "ch_webhook_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                },
                "approval:inc_disp:nginx:1",
            )
            dispatcher = get_agent_dispatcher(session)
            assert "approval" in dispatcher._handlers
            task = repository.claim_task(task.task_id)
            result = dispatcher.dispatch(task)
            assert result.state == "waiting_external"
            assert result.output_summary["outcome"] == "pending_approval"

    def test_dispatcher_rejects_unknown_agent(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_approval_session(session)
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "diagnosis",
                "诊断",
                {"incident_id": "inc_1"},
                "diag:unknown",
            )
            dispatcher = get_agent_dispatcher(session)
            task = repository.claim_task(task.task_id)
            with pytest.raises(LookupError, match="not registered"):
                dispatcher.dispatch(task)


class TestApprovalFinalization:
    def test_finalize_on_approve(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_approval_user(session)
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_finalize")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "审批",
                {
                    "incident_id": "inc_finalize",
                    "playbook_id": "nginx_config_test",
                    "risk_level": "R1",
                    "params": {},
                    "channel_id": "ch_webhook_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                },
                "approval:inc_finalize:nginx:1",
            )
            task = repository.claim_task(task.task_id)
            result = ApprovalAgent(session).run(task)
            approval_id = result.output_summary["approval_request_id"]
            assert result.state == "waiting_external"

            # Worker would call defer_task to transition running -> waiting_external
            assert repository.defer_task(task.task_id, task.lease_token, result.output_summary)

            approval = session.get(ApprovalRequestModel, approval_id)
            assert approval is not None
            assert approval.agent_task_id == task.task_id

            # Simulate human approval via the finalize function
            finalize_approval_agent_task(session, approval_id, "approved")
            finalized_task = session.get(AgentTask, task.task_id)
            assert finalized_task is not None
            assert finalized_task.status == "succeeded"

    def test_finalize_on_reject(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_approval_user(session)
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_reject")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "审批",
                {
                    "incident_id": "inc_reject",
                    "playbook_id": "nginx_config_test",
                    "risk_level": "R1",
                    "params": {},
                    "channel_id": "ch_webhook_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                },
                "approval:inc_reject:nginx:1",
            )
            task = repository.claim_task(task.task_id)
            result = ApprovalAgent(session).run(task)
            approval_id = result.output_summary["approval_request_id"]
            assert result.state == "waiting_external"

            # Worker would call defer_task to transition running -> waiting_external
            assert repository.defer_task(task.task_id, task.lease_token, result.output_summary)

            approval = session.get(ApprovalRequestModel, approval_id)
            assert approval.agent_task_id == task.task_id

            finalize_approval_agent_task(session, approval_id, "rejected")
            finalized_task = session.get(AgentTask, task.task_id)
            assert finalized_task is not None
            assert finalized_task.status == "failed"

    def test_different_evidence_revision_does_not_reuse_pending_approval(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_approval_user(session)
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_revision")
            repository = AgentRuntimeRepository(session)
            base_refs = {
                "incident_id": "inc_revision",
                "playbook_id": "nginx_config_test",
                "risk_level": "R1",
                "params": {"asset_id": "asset_apr_1"},
                "channel_id": "ch_webhook_1",
                "approval_group": "运维审批组",
            }
            first = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "第一版审批",
                {**base_refs, "evidence_revision": 1},
                "approval:inc_revision:1",
            )
            first = repository.claim_task(first.task_id)
            first_result = ApprovalAgent(session).run(first)

            second = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "第二版审批",
                {**base_refs, "evidence_revision": 2},
                "approval:inc_revision:2",
            )
            second = repository.claim_task(second.task_id)
            second_result = ApprovalAgent(session).run(second)

            assert first_result.output_summary["approval_request_id"] != second_result.output_summary["approval_request_id"]

    def test_finalize_no_agent_task_is_noop(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_approval_user(session)
            approval = ApprovalRequestModel(
                approval_request_id="apr_no_agent",
                incident_id="inc_no_agent",
                playbook_id="nginx_config_test",
                risk_level="R1",
                status="pending",
                channel_id="ch_1",
                approval_group="test",
                agent_task_id=None,
                params={},
            )
            session.add(approval)
            session.commit()
            # Should not raise
            finalize_approval_agent_task(session, "apr_no_agent", "approved")


class TestApprovalObjectRefs:
    def test_object_refs_contains_approval_id_for_pending(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_approval_user(session)
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_refs")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "审批",
                {
                    "incident_id": "inc_refs",
                    "playbook_id": "nginx_config_test",
                    "risk_level": "R1",
                    "params": {},
                    "channel_id": "ch_webhook_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                },
                "approval:inc_refs:nginx:1",
            )
            task = repository.claim_task(task.task_id)
            result = ApprovalAgent(session).run(task)
            assert result.state == "waiting_external"
            assert "approval_request_id" in result.output_summary
            assert result.output_summary["approval_request_id"] is not None

    def test_object_refs_empty_for_auto_approved(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_approval_session(session)
            _seed_incident(session, incident_id="inc_refs_r0")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "approval",
                "R0 审批",
                {
                    "incident_id": "inc_refs_r0",
                    "playbook_id": "safe_check",
                    "risk_level": "R0",
                    "params": {},
                    "channel_id": "ch_1",
                    "approval_group": "运维组",
                    "evidence_revision": 1,
                },
                "approval:inc_refs_r0:safe:1",
            )
            task = repository.claim_task(task.task_id)
            result = ApprovalAgent(session).run(task)
            assert result.state == "completed"
            assert result.output_summary["approval_request_id"] is None
