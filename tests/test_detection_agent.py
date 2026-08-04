from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from center.backend.app.agents.detection import (
    DetectionAgent,
    DetectionRequest,
    DetectionResult,
    enqueue_detection_for_collection_run,
)
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.runtime import AgentDispatcher
from center.backend.app.agents.tool_registry import ToolExecutionError
from center.backend.app.agents.worker import get_agent_dispatcher, run_agent_task_worker
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import (
    AgentEvent,
    AgentSession,
    AgentStep,
    AgentTask,
    AgentToolCall,
    Asset,
    CollectionJob,
    CollectionRun,
    Incident,
    LogEvent,
)
from center.backend.app.services.collection_jobs import CollectionRunRepository


_POLICY = "agent_session_id != 'ags_global'"


def _seed_detection_assets(session) -> None:
    session.add(
        Asset(
            asset_id="asset_det_1",
            hostname="web01",
            ip="10.0.0.1",
            asset_type="nginx",
            os_type="linux",
        )
    )


def _seed_detection_session(session, *, runtime_mode: str = "diagnosis") -> AgentSession:
    _seed_detection_assets(session)
    repository = AgentRuntimeRepository(
        session,
        now=lambda: datetime(2026, 7, 30, tzinfo=timezone.utc),
    )
    runtime_session = repository.create_session(
        kind="manual_observation",
        goal="采集 Nginx 服务状态",
        trigger_source="scheduled",
        asset_ids=["asset_det_1"],
        runtime_mode=runtime_mode,
    )
    repository.update_session_status(
        runtime_session.session_id,
        "running",
        expected_version=runtime_session.version,
    )
    return runtime_session


def _seed_collection_run(session, *, run_id: str = "run_det_001", job_id: str = "job_det_001", agent_task_id: str | None = None, agent_event_id: str | None = None) -> CollectionRun:
    job = session.get(CollectionJob, job_id)
    if job is None:
        job = CollectionJob(
            job_id=job_id,
            name="检测测试任务",
            template_id="nginx_basic_collect",
            asset_ids=["asset_det_1"],
            schedule="manual",
        )
        session.add(job)
    run = CollectionRun(
        run_id=run_id,
        job_id=job_id,
        status="success",
        trigger_source="scheduled",
        agent_task_id=agent_task_id,
        agent_event_id=agent_event_id,
    )
    session.add(run)
    session.flush()
    return run


def _seed_log_event(session, *, run_id: str = "run_det_001", asset_id: str = "asset_det_1", source_type: str = "nginx_service_status", severity: str = "high", message: str = "inactive", fingerprint: str = "fp_nginx_inactive") -> LogEvent:
    event = LogEvent(
        event_id=f"evt_{run_id}_{source_type}",
        collection_run_id=run_id,
        asset_id=asset_id,
        source_type=source_type,
        timestamp=datetime(2026, 7, 30, tzinfo=timezone.utc),
        severity=severity,
        message=message,
        fingerprint=fingerprint,
    )
    session.add(event)
    session.flush()
    return event


def _seed_detection_task(session, *, collection_run_id: str = "run_det_001", session_id: str | None = None) -> AgentTask:
    if session_id is None:
        runtime_session = _seed_detection_session(session)
        session_id = runtime_session.session_id
    _seed_collection_run(session, run_id=collection_run_id)
    _seed_log_event(session, run_id=collection_run_id)
    repository = AgentRuntimeRepository(
        session,
        now=lambda: datetime(2026, 7, 30, tzinfo=timezone.utc),
    )
    return repository.enqueue_task(
        session_id,
        "detection",
        f"检测采集结果 {collection_run_id}",
        {
            "collection_run_id": collection_run_id,
            "purpose": "scheduled",
        },
        f"detection:collection_run:{collection_run_id}",
    )


class TestDetectionRequest:
    def test_rejects_unknown_fields(self) -> None:
        with pytest.raises(ValidationError):
            DetectionRequest.model_validate(
                {"collection_run_id": "run_1", "purpose": "scheduled", "unknown_field": True}
            )

    def test_default_purpose(self) -> None:
        request = DetectionRequest.model_validate({"collection_run_id": "run_1"})
        assert request.purpose == "scheduled"


class TestDetectionAgent:
    def test_ignored_when_no_collection_run(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session)
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "检测不存在的采集",
                {"collection_run_id": "run_nonexistent", "purpose": "scheduled"},
                "detection:nonexistent",
            )
            task = repository.claim_task(task.task_id)
            agent = DetectionAgent(session)
            result = agent.run(task)
            assert result.state == "completed"
            assert result.output_summary["outcome"] == "ignored"

    def test_ignored_when_no_log_events(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session)
            _seed_collection_run(session, run_id="run_empty")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "检测空采集",
                {"collection_run_id": "run_empty", "purpose": "scheduled"},
                "detection:empty",
            )
            task = repository.claim_task(task.task_id)
            agent = DetectionAgent(session)
            result = agent.run(task)
            assert result.state == "completed"
            assert result.output_summary["outcome"] == "ignored"

    def test_creates_new_incident_with_evidence_revision(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session)
            _seed_collection_run(session, run_id="run_new_inc")
            _seed_log_event(
                session,
                run_id="run_new_inc",
                source_type="nginx_service_status",
                message="inactive",
            )
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "检测新事件",
                {"collection_run_id": "run_new_inc", "purpose": "scheduled"},
                "detection:new_inc",
            )
            task = repository.claim_task(task.task_id)
            agent = DetectionAgent(session)
            result = agent.run(task)
            assert result.state == "completed"
            assert result.output_summary["outcome"] == "created"
            incident_id = result.output_summary["incident_id"]
            assert incident_id is not None
            assert result.output_summary["evidence_revision"] == 1
            incident = session.get(Incident, incident_id)
            assert incident is not None
            assert incident.evidence_revision == 1

    def test_duplicate_evidence_does_not_bump_revision(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session)
            run_id = "run_dup_ev"
            _seed_collection_run(session, run_id=run_id)
            _seed_log_event(
                session,
                run_id=run_id,
                source_type="nginx_service_status",
                message="inactive",
            )
            repository = AgentRuntimeRepository(session)
            # First run: creates incident
            task1 = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "第一次检测",
                {"collection_run_id": run_id, "purpose": "scheduled"},
                "detection:dup:1",
            )
            task1 = repository.claim_task(task1.task_id)
            agent1 = DetectionAgent(session)
            result1 = agent1.run(task1)
            assert result1.output_summary["outcome"] == "created"
            incident_id = result1.output_summary["incident_id"]
            # Second run: same evidence, should be duplicate
            session.flush()
            task2 = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "第二次检测",
                {"collection_run_id": run_id, "purpose": "scheduled"},
                "detection:dup:2",
            )
            task2 = repository.claim_task(task2.task_id)
            agent2 = DetectionAgent(session)
            result2 = agent2.run(task2)
            assert result2.output_summary["outcome"] == "duplicate"
            assert result2.output_summary["evidence_revision"] == 1
            assert result2.output_summary["supervisor_task_id"] is None
            incident = session.get(Incident, incident_id)
            assert incident.evidence_revision == 1

    def test_evidence_change_bumps_revision_and_creates_diagnosis_task(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session)
            run_id_1 = "run_ev_change_1"
            _seed_collection_run(session, run_id=run_id_1)
            _seed_log_event(
                session,
                run_id=run_id_1,
                source_type="nginx_service_status",
                message="inactive",
                fingerprint="fp_original",
            )
            repository = AgentRuntimeRepository(session)
            task1 = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "第一次检测",
                {"collection_run_id": run_id_1, "purpose": "scheduled"},
                "detection:ev_change:1",
            )
            task1 = repository.claim_task(task1.task_id)
            result1 = DetectionAgent(
                session,
                supervisor_enabled=lambda: True,
            ).run(task1)
            assert result1.output_summary["outcome"] == "created"
            incident_id = result1.output_summary["incident_id"]
            assert result1.output_summary["evidence_revision"] == 1
            # Now run with different evidence
            run_id_2 = "run_ev_change_2"
            _seed_collection_run(session, run_id=run_id_2)
            _seed_log_event(
                session,
                run_id=run_id_2,
                source_type="nginx_service_status",
                message="failed",
                fingerprint="fp_new_failure",
            )
            task2 = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "第二次检测",
                {"collection_run_id": run_id_2, "purpose": "scheduled"},
                "detection:ev_change:2",
            )
            task2 = repository.claim_task(task2.task_id)
            result2 = DetectionAgent(
                session,
                supervisor_enabled=lambda: True,
            ).run(task2)
            assert result2.output_summary["outcome"] == "updated"
            assert result2.output_summary["evidence_revision"] == 2
            assert result2.output_summary["supervisor_task_id"] is not None
            incident = session.get(Incident, incident_id)
            assert incident.evidence_revision == 2

    def test_severity_upgrade_bumps_revision(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session)
            run_id = "run_sev_up"
            _seed_collection_run(session, run_id=run_id)
            _seed_log_event(
                session,
                run_id=run_id,
                source_type="nginx_service_status",
                message="inactive",
                severity="medium",
            )
            repository = AgentRuntimeRepository(session)
            task1 = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "第一次检测",
                {"collection_run_id": run_id, "purpose": "scheduled"},
                "detection:sev_up:1",
            )
            task1 = repository.claim_task(task1.task_id)
            result1 = DetectionAgent(
                session,
                supervisor_enabled=lambda: True,
            ).run(task1)
            assert result1.output_summary["outcome"] == "created"
            incident_id = result1.output_summary["incident_id"]
            # Manually change severity to low (detection creates as "high" per rule,
            # so we need to downgrade it to test upgrade)
            session.query(Incident).filter(
                Incident.incident_id == incident_id
            ).update({"severity": "low", "evidence_revision": 1})
            session.flush()
            session.expire_all()
            # Now re-detect - rule says "high", current is "low", severity upgrade
            run_id_2 = "run_sev_up_2"
            _seed_collection_run(session, run_id=run_id_2)
            _seed_log_event(
                session,
                run_id=run_id_2,
                source_type="nginx_service_status",
                message="inactive",
                severity="high",
                fingerprint="fp_sev_up",
            )
            task2 = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "第二次检测",
                {"collection_run_id": run_id_2, "purpose": "scheduled"},
                "detection:sev_up:2",
            )
            task2 = repository.claim_task(task2.task_id)
            result2 = DetectionAgent(session).run(task2)
            assert result2.output_summary["outcome"] == "updated"
            assert result2.output_summary["evidence_revision"] == 2

    def test_single_diagnosis_task_per_evidence_revision(self) -> None:
        from center.backend.app.agents.supervisor import SupervisorAgent

        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session)
            run_id = "run_one_diag"
            _seed_collection_run(session, run_id=run_id)
            _seed_log_event(
                session,
                run_id=run_id,
                source_type="nginx_service_status",
                message="inactive",
            )
            repository = AgentRuntimeRepository(session)
            task1 = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "检测",
                {"collection_run_id": run_id, "purpose": "scheduled"},
                "detection:one_diag:1",
            )
            task1 = repository.claim_task(task1.task_id)
            detection_agent = DetectionAgent(
                session,
                supervisor_enabled=lambda: True,
            )
            result1 = detection_agent.run(task1)
            assert result1.output_summary["outcome"] == "created"
            supervisor_task_id = result1.output_summary["supervisor_task_id"]
            assert supervisor_task_id is not None
            # The Supervisor creates the first diagnosis task for revision 1.
            supervisor_task = session.get(AgentTask, supervisor_task_id)
            claimed_supervisor = repository.claim_task(supervisor_task.task_id)
            assert claimed_supervisor is not None
            SupervisorAgent(session).run(claimed_supervisor)
            diagnosis_tasks = session.scalars(
                select(AgentTask).where(AgentTask.agent_type == "diagnosis")
            ).all()
            assert len(diagnosis_tasks) == 1
            diag_task_id_1 = diagnosis_tasks[0].task_id
            assert diagnosis_tasks[0].idempotency_key == (
                f"session:{runtime_session.session_id}:incident:"
                f"{result1.output_summary['incident_id']}:revision:1:diagnosis:0"
            )
            # Second detection with same evidence should create no new diagnosis task
            session.flush()
            task2 = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "再次检测",
                {"collection_run_id": run_id, "purpose": "scheduled"},
                "detection:one_diag:2",
            )
            task2 = repository.claim_task(task2.task_id)
            result2 = detection_agent.run(task2)
            assert result2.output_summary["outcome"] == "duplicate"
            assert result2.output_summary["supervisor_task_id"] is None
            # Verify still only one diagnosis task exists
            diagnosis_tasks = session.scalars(
                select(AgentTask).where(
                    AgentTask.agent_type == "diagnosis"
                )
            ).all()
            assert len(diagnosis_tasks) == 1
            assert diagnosis_tasks[0].task_id == diag_task_id_1

    def test_rejects_wrong_agent_type(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session)
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "observation",
                "采集任务",
                {"asset_ids": ["asset_det_1"], "template_id": "nginx_basic_collect", "purpose": "scheduled"},
                "obs:wrong_type_test",
            )
            task = repository.claim_task(task.task_id)
            agent = DetectionAgent(session)
            with pytest.raises(ValueError, match="another agent"):
                agent.run(task)

    def test_shadow_mode_does_not_create_diagnosis_task(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session, runtime_mode="shadow")
            run_id = "run_shadow"
            _seed_collection_run(session, run_id=run_id)
            _seed_log_event(
                session,
                run_id=run_id,
                source_type="nginx_service_status",
                message="inactive",
            )
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "检测",
                {"collection_run_id": run_id, "purpose": "scheduled"},
                "detection:shadow",
            )
            task = repository.claim_task(task.task_id)
            result = DetectionAgent(session).run(task)
            # Incident should be created, but no diagnosis task
            assert result.output_summary["outcome"] == "created"
            assert result.output_summary["supervisor_task_id"] is None

    def test_off_mode_does_not_create_diagnosis_task(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session, runtime_mode="off")
            run_id = "run_off"
            _seed_collection_run(session, run_id=run_id)
            _seed_log_event(
                session,
                run_id=run_id,
                source_type="nginx_service_status",
                message="inactive",
            )
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "检测",
                {"collection_run_id": run_id, "purpose": "scheduled"},
                "detection:off",
            )
            task = repository.claim_task(task.task_id)
            result = DetectionAgent(session).run(task)
            assert result.output_summary["supervisor_task_id"] is None

    def test_registered_runtime_without_diagnosis_handler_does_not_enqueue_orphan_task(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session, runtime_mode="diagnosis")
            _seed_collection_run(session, run_id="run_no_diagnosis_handler")
            _seed_log_event(session, run_id="run_no_diagnosis_handler")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "检测但不产生无消费者任务",
                {
                    "collection_run_id": "run_no_diagnosis_handler",
                    "purpose": "scheduled",
                },
                "detection:no-diagnosis-handler",
            )
            task = repository.claim_task(task.task_id)

            result = get_agent_dispatcher(session).dispatch(task)

            assert result.output_summary["outcome"] == "created"
            assert result.output_summary["supervisor_task_id"] is None
            assert session.scalars(
                select(AgentTask).where(AgentTask.agent_type == "diagnosis")
            ).all() == []

    def test_supervisor_enqueue_failure_is_persisted_in_tool_audit(self, monkeypatch) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session, runtime_mode="diagnosis")
            _seed_collection_run(session, run_id="run_diagnosis_enqueue_failure")
            _seed_log_event(session, run_id="run_diagnosis_enqueue_failure")
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "检测投递失败",
                {
                    "collection_run_id": "run_diagnosis_enqueue_failure",
                    "purpose": "scheduled",
                },
                "detection:diagnosis-enqueue-failure",
            )
            task = repository.claim_task(task.task_id)
            original_enqueue = AgentRuntimeRepository.enqueue_task

            def fail_supervisor_enqueue(self, *args, **kwargs):
                agent_type = kwargs.get("agent_type") or args[1]
                if agent_type == "supervisor":
                    raise RuntimeError("supervisor queue unavailable")
                return original_enqueue(self, *args, **kwargs)

            monkeypatch.setattr(AgentRuntimeRepository, "enqueue_task", fail_supervisor_enqueue)

            with pytest.raises(ToolExecutionError, match="tool handler failed"):
                DetectionAgent(
                    session,
                    supervisor_enabled=lambda: True,
                ).run(task)

            audit = session.scalar(
                select(AgentToolCall).where(AgentToolCall.step_id == task.step_id)
            )
            assert audit is not None
            assert audit.status == "failed"
            assert audit.output_summary["error_category"] == "RuntimeError"


class TestDetectionDispatcher:
    def test_handler_availability_is_explicit(self) -> None:
        dispatcher = AgentDispatcher({})
        assert dispatcher.has_handler("diagnosis") is False

    def test_dispatcher_registers_detection_agent(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session)
            _seed_collection_run(session, run_id="run_disp")
            _seed_log_event(
                session,
                run_id="run_disp",
                source_type="nginx_service_status",
                message="inactive",
            )
            repository = AgentRuntimeRepository(session)
            task = repository.enqueue_task(
                runtime_session.session_id,
                "detection",
                "检测",
                {"collection_run_id": "run_disp", "purpose": "scheduled"},
                "detection:dispatcher",
            )
            dispatcher = get_agent_dispatcher(session)
            assert "detection" in dispatcher._handlers
            task = repository.claim_task(task.task_id)
            result = dispatcher.dispatch(task)
            assert result.state == "completed"
            assert result.output_summary["outcome"] == "created"

    def test_dispatcher_rejects_unknown_agent(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session)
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


class TestEnqueueDetectionForCollectionRun:
    def test_enqueues_in_diagnosis_mode(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session, runtime_mode="diagnosis")
            repository = AgentRuntimeRepository(session)
            obs_task = repository.enqueue_task(
                runtime_session.session_id,
                "observation",
                "采集",
                {"asset_ids": ["asset_det_1"], "template_id": "nginx_basic_collect", "purpose": "scheduled"},
                "obs:enqueue_test",
            )
            _seed_collection_run(
                session,
                run_id="run_enq",
                agent_task_id=obs_task.task_id,
                agent_event_id="agevt_test",
            )
            task_id = enqueue_detection_for_collection_run(session, "run_enq")
            assert task_id is not None
            task = session.get(AgentTask, task_id)
            assert task is not None
            assert task.agent_type == "detection"

    def test_no_enqueue_without_agent_task(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            _seed_collection_run(session, run_id="run_no_agent")
            task_id = enqueue_detection_for_collection_run(session, "run_no_agent")
            assert task_id is None

    def test_no_enqueue_in_shadow_mode(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session, runtime_mode="shadow")
            repository = AgentRuntimeRepository(session)
            obs_task = repository.enqueue_task(
                runtime_session.session_id,
                "observation",
                "采集",
                {"asset_ids": ["asset_det_1"], "template_id": "nginx_basic_collect", "purpose": "scheduled"},
                "obs:shadow_enq",
            )
            _seed_collection_run(
                session,
                run_id="run_shadow_enq",
                agent_task_id=obs_task.task_id,
            )
            task_id = enqueue_detection_for_collection_run(session, "run_shadow_enq")
            assert task_id is None

    def test_no_enqueue_in_off_mode(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session, runtime_mode="off")
            repository = AgentRuntimeRepository(session)
            obs_task = repository.enqueue_task(
                runtime_session.session_id,
                "observation",
                "采集",
                {"asset_ids": ["asset_det_1"], "template_id": "nginx_basic_collect", "purpose": "scheduled"},
                "obs:off_enq",
            )
            _seed_collection_run(
                session,
                run_id="run_off_enq",
                agent_task_id=obs_task.task_id,
            )
            task_id = enqueue_detection_for_collection_run(session, "run_off_enq")
            assert task_id is None

    def test_idempotent_enqueue(self) -> None:
        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            runtime_session = _seed_detection_session(session, runtime_mode="diagnosis")
            repository = AgentRuntimeRepository(session)
            obs_task = repository.enqueue_task(
                runtime_session.session_id,
                "observation",
                "采集",
                {"asset_ids": ["asset_det_1"], "template_id": "nginx_basic_collect", "purpose": "scheduled"},
                "obs:idempotent_enq",
            )
            _seed_collection_run(
                session,
                run_id="run_idem",
                agent_task_id=obs_task.task_id,
            )
            task_id_1 = enqueue_detection_for_collection_run(session, "run_idem")
            task_id_2 = enqueue_detection_for_collection_run(session, "run_idem")
            assert task_id_1 is not None
            assert task_id_1 == task_id_2
            detection_tasks = session.scalars(
                select(AgentTask).where(AgentTask.idempotency_key == "detection:collection_run:run_idem")
            ).all()
            assert len(detection_tasks) == 1
