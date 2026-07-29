from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from center.backend.app.agents.observation import (
    ObservationAgent,
    ObservationRequest,
    create_manual_observation_task,
    recover_observation_events,
)
from center.backend.app.agents import observation as observation_module
from center.backend.app.agents.repository import AgentRuntimeRepository
from center.backend.app.agents.runtime import AgentDispatcher
from center.backend.app.agents.tool_registry import ToolExecutionError
from center.backend.app.agents.worker import get_agent_dispatcher, run_agent_task_worker
from center.backend.app.collector.runner import CommandOutput, FileRawLogStore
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
    LogEvent,
    SystemAuditLog,
)
from center.backend.app.services.collection_jobs import CollectionJobRepository
from center.backend.app.worker import collection as collection_worker
from center.backend.app.worker.collection import run_collection_job_worker


def _seed_observation_task(session) -> AgentTask:
    session.add(
        Asset(
            asset_id="asset_observation",
            hostname="observation",
            ip="10.0.0.20",
            asset_type="nginx",
            os_type="linux",
        )
    )
    repository = AgentRuntimeRepository(
        session,
        now=lambda: datetime(2026, 7, 29, tzinfo=timezone.utc),
    )
    runtime_session = repository.create_session(
        kind="manual_observation",
        goal="采集 Nginx 服务状态",
        trigger_source="console",
        asset_ids=["asset_observation"],
        runtime_mode="diagnosis",
    )
    repository.update_session_status(
        runtime_session.session_id,
        "running",
        expected_version=runtime_session.version,
    )
    return repository.enqueue_task(
        runtime_session.session_id,
        "observation",
        "采集 Nginx 服务状态",
        {
            "asset_ids": ["asset_observation"],
            "template_id": "nginx_basic_collect",
            "purpose": "manual",
            "requested_checks": ["check_nginx_service_status"],
        },
        "observation:asset_observation:nginx_service",
    )


def test_observation_request_rejects_unknown_fields_duplicate_assets_and_command_text() -> None:
    with pytest.raises(ValidationError):
        ObservationRequest.model_validate(
            {
                "asset_ids": ["asset_1", "asset_1"],
                "template_id": "nginx_basic_collect",
                "purpose": "manual",
            }
        )
    with pytest.raises(ValidationError):
        ObservationRequest.model_validate(
            {
                "asset_ids": ["asset_1"],
                "template_id": "nginx_basic_collect",
                "purpose": "diagnosis_followup",
                "requested_checks": ["rm -rf /"],
            }
        )
    with pytest.raises(ValidationError):
        ObservationRequest.model_validate(
            {
                "asset_ids": ["asset_1"],
                "template_id": "nginx_basic_collect",
                "purpose": "manual",
                "command": "uptime",
            }
        )


def test_observation_worker_rejects_direct_shadow_takeover() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        task = _seed_observation_task(session)
        runtime_session = session.get(AgentSession, task.session_id)
        runtime_session.runtime_mode = "shadow"
        session.commit()

        with pytest.raises(ValueError, match="takeover is disabled"):
            run_agent_task_worker(
                session,
                task.task_id,
                get_agent_dispatcher(
                    session,
                    collection_enqueuer=lambda _run_id: None,
                ),
            )

        assert list(session.scalars(select(CollectionRun))) == []


def test_shadow_mode_tracks_legacy_collection_without_agent_dispatch(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add(
            Asset(
                asset_id="asset_shadow",
                hostname="shadow",
                ip="10.0.0.45",
                asset_type="host_linux",
                os_type="linux",
            )
        )
        job = CollectionJob(
            job_id="job_shadow",
            name="shadow legacy collection",
            asset_ids=["asset_shadow"],
            template_id="linux_basic_collect",
            schedule="manual",
        )
        session.add(job)
        session.commit()

        task, run = create_manual_observation_task(
            session,
            job,
            runtime_mode="shadow",
        )

        assert task.status == "waiting_external"
        assert session.scalar(
            select(AgentStep.status).where(AgentStep.task_id == task.task_id)
        ) == "waiting_external"
        result = run_collection_job_worker(
            session=session,
            run_id=run.run_id,
            raw_log_store=FileRawLogStore(tmp_path),
            executor=lambda _asset_id, _command, _timeout: CommandOutput(
                stdout="ok\n",
                stderr="",
                exit_code=0,
            ),
        )
        assert result["status"] == "success"
        assert session.get(AgentTask, task.task_id).status == "succeeded"
        assert session.get(AgentSession, task.session_id).status == "completed"


def test_observation_result_does_not_complete_session_with_another_active_task(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    with session_factory() as session:
        first_task = _seed_observation_task(session)
        repository = AgentRuntimeRepository(session)
        second_task = repository.enqueue_task(
            first_task.session_id,
            "observation",
            "second observation",
            {
                "asset_ids": ["asset_observation"],
                "template_id": "nginx_basic_collect",
                "purpose": "manual",
                "requested_checks": [],
            },
            "observation:second-active-task",
        )
        second_claim = repository.claim_task(second_task.task_id)
        assert second_claim is not None
        assert repository.defer_task(
            second_task.task_id,
            second_claim.lease_token,
            {"run_id": "run_second_pending"},
        )
        run_agent_task_worker(
            session,
            first_task.task_id,
            get_agent_dispatcher(session, collection_enqueuer=enqueued.append),
        )
        run_collection_job_worker(
            session=session,
            run_id=enqueued[0],
            raw_log_store=FileRawLogStore(tmp_path),
            executor=lambda _asset_id, _command, _timeout: CommandOutput(
                stdout="ok\n",
                stderr="",
                exit_code=0,
            ),
        )

        assert session.get(AgentTask, first_task.task_id).status == "succeeded"
        assert session.get(AgentTask, second_task.task_id).status == "waiting_external"
        assert session.get(AgentSession, first_task.session_id).status == "running"


def test_collection_worker_rejects_stale_message_until_agent_is_waiting(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    executed: list[str] = []
    with session_factory() as session:
        session.add(
            Asset(
                asset_id="asset_stale_message",
                hostname="stale-message",
                ip="10.0.0.48",
                asset_type="host_linux",
                os_type="linux",
            )
        )
        job = CollectionJob(
            job_id="job_stale_message",
            name="stale message",
            asset_ids=["asset_stale_message"],
            template_id="linux_basic_collect",
            schedule="manual",
        )
        session.add(job)
        session.commit()
        task, run = create_manual_observation_task(
            session,
            job,
            runtime_mode="diagnosis",
        )

        ignored = run_collection_job_worker(
            session=session,
            run_id=run.run_id,
            raw_log_store=FileRawLogStore(tmp_path),
            executor=lambda _asset_id, command, _timeout: (
                executed.append(command)
                or CommandOutput(stdout="ok\n", stderr="", exit_code=0)
            ),
        )
        assert ignored == {"run_id": run.run_id, "status": "ignored"}
        assert executed == []
        assert session.get(CollectionRun, run.run_id).status == "queued"

        run_agent_task_worker(
            session,
            task.task_id,
            get_agent_dispatcher(session, collection_enqueuer=enqueued.append),
        )
        completed = run_collection_job_worker(
            session=session,
            run_id=run.run_id,
            raw_log_store=FileRawLogStore(tmp_path),
            executor=lambda _asset_id, command, _timeout: (
                executed.append(command)
                or CommandOutput(stdout="ok\n", stderr="", exit_code=0)
            ),
        )
        assert completed["status"] == "success"
        assert executed


def test_production_dispatcher_runs_observation_once_and_persists_step() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    with session_factory() as session:
        task = _seed_observation_task(session)
        dispatcher = get_agent_dispatcher(
            session,
            collection_enqueuer=enqueued.append,
        )

        first = run_agent_task_worker(session, task.task_id, dispatcher)
        duplicate = run_agent_task_worker(session, task.task_id, dispatcher)

        assert first == {"task_id": task.task_id, "status": "waiting_external"}
        assert duplicate == {"task_id": task.task_id, "status": "ignored"}
        assert len(enqueued) == 1
        runs = list(session.scalars(select(CollectionRun)))
        assert len(runs) == 1
        run = runs[0]
        assert run.agent_task_id == task.task_id
        assert run.requested_checks == ["check_nginx_service_status"]
        assert run.status == "queued"
        assert session.scalar(select(CollectionJob).where(CollectionJob.job_id == run.job_id)) is not None
        assert CollectionJobRepository(session).list() == []

        step = session.scalar(select(AgentStep).where(AgentStep.task_id == task.task_id))
        assert step is not None
        assert step.status == "waiting_external"
        assert step.output_summary == {
            "run_id": run.run_id,
            "status": "queued",
        }
        runtime_session = session.get(AgentSession, task.session_id)
        assert runtime_session is not None
        assert runtime_session.step_count == 1
        tool_call = session.scalar(
            select(AgentToolCall).where(AgentToolCall.step_id == step.step_id)
        )
        assert tool_call is not None
        assert tool_call.tool_name == "collection.request"
        assert tool_call.tool_version == "v1"
        assert tool_call.risk_level == "R0"
        assert tool_call.status == "succeeded"


def test_observation_agent_reuses_collection_run_for_same_agent_task() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    with session_factory() as session:
        task = _seed_observation_task(session)
        repository = AgentRuntimeRepository(session)
        claimed = repository.claim_task(task.task_id)
        assert claimed is not None
        agent = ObservationAgent(session, enqueue_collection=enqueued.append)

        first = agent.run(claimed)
        replay = agent.run(claimed)

        assert first.state == replay.state == "waiting_external"
        assert len(list(session.scalars(select(CollectionRun)))) == 1
        assert enqueued == []
        assert first.output_summary == replay.output_summary


def test_collection_worker_filters_requested_checks_and_publishes_observation_bundle(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    executed: list[str] = []
    with session_factory() as session:
        task = _seed_observation_task(session)
        dispatcher = get_agent_dispatcher(
            session,
            collection_enqueuer=enqueued.append,
        )
        run_agent_task_worker(session, task.task_id, dispatcher)
        run_id = enqueued[0]

        result = run_collection_job_worker(
            session=session,
            run_id=run_id,
            raw_log_store=FileRawLogStore(tmp_path),
            executor=lambda _asset_id, command, _timeout: (
                executed.append(command)
                or CommandOutput(stdout="active\n", stderr="", exit_code=0)
            ),
        )

        assert result["status"] == "success"
        assert len(executed) == 1
        assert "systemctl is-active nginx" in executed[0]
        run = session.get(CollectionRun, run_id)
        assert run is not None
        assert run.agent_event_published_at is not None
        assert run.asset_results == [
            {
                "asset_id": "asset_observation",
                "status": "success",
                "event_count": 1,
                "command_count": 1,
                "failed_command_count": 0,
            }
        ]
        event = session.scalar(
            select(AgentEvent).where(
                AgentEvent.session_id == task.session_id,
                AgentEvent.event_type == "observation.completed",
            )
        )
        assert event is not None
        assert event.producer == "observation"
        assert event.causation_id == task.task_id
        assert event.payload["run_id"] == run_id
        assert event.payload["completeness"] == "complete"
        assert event.payload["asset_results"] == run.asset_results
        assert event.payload["evidence_refs"] == [f"collection_run:{run_id}"]
        assert {
            item.collection_run_id
            for item in session.scalars(
                select(LogEvent).where(LogEvent.collection_run_id == run_id)
            )
        } == {run_id}
        assert "active" not in str(event.payload)
        assert session.get(AgentTask, task.task_id).status == "succeeded"
        assert session.scalar(
            select(AgentStep.status).where(AgentStep.task_id == task.task_id)
        ) == "succeeded"
        assert session.get(AgentSession, task.session_id).status == "completed"


def test_observation_agent_rejects_check_not_declared_by_template() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        task = _seed_observation_task(session)
        task.input_refs = {
            **task.input_refs,
            "requested_checks": ["check_caddy_service_status"],
        }
        session.commit()
        claimed = AgentRuntimeRepository(session).claim_task(task.task_id)
        assert claimed is not None

        with pytest.raises(ToolExecutionError, match="tool handler failed"):
            ObservationAgent(session, enqueue_collection=lambda _run_id: None).run(claimed)


def test_observation_agent_rejects_asset_type_not_supported_by_template() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        task = _seed_observation_task(session)
        session.get(Asset, "asset_observation").asset_type = "caddy"
        session.commit()
        claimed = AgentRuntimeRepository(session).claim_task(task.task_id)
        assert claimed is not None

        with pytest.raises(ToolExecutionError, match="tool handler failed"):
            ObservationAgent(session, enqueue_collection=lambda _run_id: None).run(claimed)


def test_partial_observation_publishes_completed_event_without_raw_error(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    with session_factory() as session:
        task = _seed_observation_task(session)
        task.input_refs = {
            **task.input_refs,
            "requested_checks": [
                "check_nginx_service_status",
                "check_nginx_config_status",
            ],
        }
        session.commit()
        run_agent_task_worker(
            session,
            task.task_id,
            get_agent_dispatcher(session, collection_enqueuer=enqueued.append),
        )

        result = run_collection_job_worker(
            session=session,
            run_id=enqueued[0],
            raw_log_store=FileRawLogStore(tmp_path),
            executor=lambda _asset_id, command, _timeout: (
                CommandOutput(stdout="", stderr="sensitive remote failure", exit_code=1)
                if "nginx -t" in command
                else CommandOutput(stdout="active\n", stderr="", exit_code=0)
            ),
        )

        assert result["status"] == "partial_failure"
        event = session.scalar(
            select(AgentEvent).where(
                AgentEvent.session_id == task.session_id,
                AgentEvent.event_type == "observation.completed",
            )
        )
        assert event is not None
        assert event.payload["completeness"] == "partial"
        assert "sensitive remote failure" not in str(event.payload)


def test_observation_event_publish_failure_is_recoverable(
    tmp_path,
    monkeypatch,
) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    with session_factory() as session:
        task = _seed_observation_task(session)
        run_agent_task_worker(
            session,
            task.task_id,
            get_agent_dispatcher(session, collection_enqueuer=enqueued.append),
        )
        run_id = enqueued[0]
        real_publish = collection_worker.publish_observation_event
        monkeypatch.setattr(
            collection_worker,
            "publish_observation_event",
            lambda _session, _run_id: (_ for _ in ()).throw(
                RuntimeError("temporary database failure")
            ),
        )

        result = run_collection_job_worker(
            session=session,
            run_id=run_id,
            raw_log_store=FileRawLogStore(tmp_path),
            executor=lambda _asset_id, _command, _timeout: CommandOutput(
                stdout="active\n",
                stderr="",
                exit_code=0,
            ),
        )

        assert result["status"] == "success"
        assert session.get(CollectionRun, run_id).agent_event_published_at is None
        assert list(session.scalars(select(AgentEvent))) == []

        monkeypatch.setattr(
            collection_worker,
            "publish_observation_event",
            real_publish,
        )
        assert recover_observation_events(session) == [run_id]
        assert session.get(CollectionRun, run_id).agent_event_published_at is not None
        assert session.scalar(
            select(AgentEvent).where(AgentEvent.event_type == "observation.completed")
        ) is not None


def test_unexpected_collection_failure_publishes_safe_failed_event(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    with session_factory() as session:
        task = _seed_observation_task(session)
        run_agent_task_worker(
            session,
            task.task_id,
            get_agent_dispatcher(session, collection_enqueuer=enqueued.append),
        )
        secret = "ssh-password-must-not-enter-agent-event"

        with pytest.raises(RuntimeError, match="ssh-password"):
            run_collection_job_worker(
                session=session,
                run_id=enqueued[0],
                raw_log_store=FileRawLogStore(tmp_path),
                executor=lambda _asset_id, _command, _timeout: (
                    _raise_runtime_error(secret)
                ),
            )

        event = session.scalar(
            select(AgentEvent).where(
                AgentEvent.session_id == task.session_id,
                AgentEvent.event_type == "observation.failed",
            )
        )
        assert event is not None
        assert event.payload["completeness"] == "failed"
        assert secret not in str(event.payload)
        failed_task = session.get(AgentTask, task.task_id)
        assert failed_task is not None
        assert failed_task.status == "failed"
        assert failed_task.error_category == "CollectionFailed"
        assert session.scalar(
            select(AgentStep.status).where(AgentStep.task_id == task.task_id)
        ) == "failed"
        assert session.get(AgentSession, task.session_id).status == "failed"


def test_observation_event_recovery_failure_is_audited_without_stopping_scan(
    tmp_path,
    monkeypatch,
) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    with session_factory() as session:
        task = _seed_observation_task(session)
        run_agent_task_worker(
            session,
            task.task_id,
            get_agent_dispatcher(session, collection_enqueuer=enqueued.append),
        )
        run_id = enqueued[0]
        monkeypatch.setattr(collection_worker, "publish_observation_event", lambda *_args: None)
        run_collection_job_worker(
            session=session,
            run_id=run_id,
            raw_log_store=FileRawLogStore(tmp_path),
            executor=lambda _asset_id, _command, _timeout: CommandOutput(
                stdout="active\n",
                stderr="",
                exit_code=0,
            ),
        )
        monkeypatch.setattr(
            observation_module,
            "publish_observation_event",
            lambda *_args: (_ for _ in ()).throw(
                RuntimeError("database-password-must-not-be-audited")
            ),
        )

        assert recover_observation_events(session) == []
        audit = session.scalar(
            select(SystemAuditLog).where(
                SystemAuditLog.event_type == "observation_event_recovery_failed"
            )
        )
        assert audit is not None
        assert audit.payload == {
            "run_id": run_id,
            "error_type": "RuntimeError",
        }
        assert "database-password" not in str(audit.payload)


def test_invalid_observation_request_fails_without_retry() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        task = _seed_observation_task(session)
        task.input_refs = {
            **task.input_refs,
            "requested_checks": ["check_caddy_service_status"],
        }
        session.commit()

        with pytest.raises(ToolExecutionError):
            run_agent_task_worker(
                session,
                task.task_id,
                get_agent_dispatcher(
                    session,
                    collection_enqueuer=lambda _run_id: None,
                ),
            )

        failed = session.get(AgentTask, task.task_id)
        assert failed is not None
        assert failed.status == "failed"
        assert failed.error_category == "ValueError"
        assert failed.next_attempt_at is None
        assert session.get(AgentSession, task.session_id).status == "failed"
        failure_event = session.scalar(
            select(AgentEvent).where(
                AgentEvent.session_id == task.session_id,
                AgentEvent.event_type == "observation.failed",
            )
        )
        assert failure_event is not None
        assert failure_event.payload["error_category"] == "ValueError"


def test_observation_schema_policy_failure_fails_without_retry() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        task = _seed_observation_task(session)
        task.input_refs = {
            **task.input_refs,
            "command": "uptime",
        }
        session.commit()

        with pytest.raises(Exception, match="input schema"):
            run_agent_task_worker(
                session,
                task.task_id,
                get_agent_dispatcher(
                    session,
                    collection_enqueuer=lambda _run_id: None,
                ),
            )

        failed = session.get(AgentTask, task.task_id)
        assert failed is not None
        assert failed.status == "failed"
        assert failed.error_category == "invalid_input"
        assert failed.next_attempt_at is None
        assert session.get(AgentSession, task.session_id).status == "failed"


def test_collection_enqueue_failure_leaves_recoverable_waiting_state() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        task = _seed_observation_task(session)

        with pytest.raises(RuntimeError, match="queue unavailable"):
            run_agent_task_worker(
                session,
                task.task_id,
                get_agent_dispatcher(
                    session,
                    collection_enqueuer=lambda _run_id: (_ for _ in ()).throw(
                        RuntimeError("queue unavailable")
                    ),
                ),
            )

        assert session.get(AgentTask, task.task_id).status == "waiting_external"
        run = session.scalar(
            select(CollectionRun).where(CollectionRun.agent_task_id == task.task_id)
        )
        assert run is not None
        assert run.status == "queued"
        assert run.last_enqueued_at is None


def test_retry_failed_observation_resets_collection_run_before_requeue() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []
    with session_factory() as session:
        task = _seed_observation_task(session)
        run_agent_task_worker(
            session,
            task.task_id,
            get_agent_dispatcher(session, collection_enqueuer=enqueued.append),
        )
        run = session.scalar(
            select(CollectionRun).where(CollectionRun.agent_task_id == task.task_id)
        )
        assert run is not None
        run.status = "failed"
        run.error_summary = "CollectionFailed"
        run.agent_event_published_at = datetime.now(timezone.utc)
        task.status = "failed"
        runtime_session = session.get(AgentSession, task.session_id)
        runtime_session.status = "failed"
        step = session.scalar(select(AgentStep).where(AgentStep.task_id == task.task_id))
        step.status = "failed"
        session.commit()

        AgentRuntimeRepository(session).retry_session(task.session_id)
        retried_run = session.get(CollectionRun, run.run_id)
        assert retried_run.status == "queued"
        assert retried_run.agent_event_published_at is None

        result = run_agent_task_worker(
            session,
            task.task_id,
            get_agent_dispatcher(session, collection_enqueuer=enqueued.append),
        )

        assert result["status"] == "waiting_external"
        assert enqueued == [run.run_id, run.run_id]


def test_retry_failed_shadow_observation_returns_to_legacy_tracking() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add(
            Asset(
                asset_id="asset_shadow_retry",
                hostname="shadow-retry",
                ip="10.0.0.46",
                asset_type="host_linux",
                os_type="linux",
            )
        )
        job = CollectionJob(
            job_id="job_shadow_retry",
            name="shadow retry",
            asset_ids=["asset_shadow_retry"],
            template_id="linux_basic_collect",
            schedule="manual",
        )
        session.add(job)
        session.commit()
        task, run = create_manual_observation_task(
            session,
            job,
            runtime_mode="shadow",
        )
        task.status = "failed"
        runtime_session = session.get(AgentSession, task.session_id)
        runtime_session.status = "failed"
        run.status = "failed"
        run.agent_event_published_at = datetime.now(timezone.utc)
        step = session.scalar(select(AgentStep).where(AgentStep.task_id == task.task_id))
        step.status = "failed"
        session.commit()

        AgentRuntimeRepository(session).retry_session(task.session_id)

        assert session.get(AgentTask, task.task_id).status == "waiting_external"
        assert session.get(AgentSession, task.session_id).status == "running"
        retried_run = session.get(CollectionRun, run.run_id)
        assert retried_run.status == "queued"
        assert retried_run.agent_event_published_at is None


def test_retryable_process_event_does_not_consume_final_run_event_id(tmp_path) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session.add(
            Asset(
                asset_id="asset_retry_event",
                hostname="retry-event",
                ip="10.0.0.47",
                asset_type="host_linux",
                os_type="linux",
            )
        )
        job = CollectionJob(
            job_id="job_retry_event",
            name="retry event",
            asset_ids=["asset_retry_event"],
            template_id="linux_basic_collect",
            schedule="manual",
        )
        session.add(job)
        session.commit()
        task, run = create_manual_observation_task(
            session,
            job,
            runtime_mode="diagnosis",
        )

        class RetryableFailure:
            def run(self, _task):
                raise RuntimeError("temporary failure")

        with pytest.raises(RuntimeError, match="temporary failure"):
            run_agent_task_worker(
                session,
                task.task_id,
                AgentDispatcher({"observation": RetryableFailure()}),
            )
        retry_event = session.scalar(
            select(AgentEvent).where(AgentEvent.event_type == "observation.retryable")
        )
        assert retry_event is not None
        assert retry_event.event_id != run.agent_event_id
        task = session.get(AgentTask, task.task_id)
        task.next_attempt_at = datetime.now(timezone.utc)
        session.commit()

        enqueued: list[str] = []
        run_agent_task_worker(
            session,
            task.task_id,
            get_agent_dispatcher(session, collection_enqueuer=enqueued.append),
        )
        run_collection_job_worker(
            session=session,
            run_id=run.run_id,
            raw_log_store=FileRawLogStore(tmp_path),
            executor=lambda _asset_id, _command, _timeout: CommandOutput(
                stdout="ok\n",
                stderr="",
                exit_code=0,
            ),
        )

        final_event = session.get(AgentEvent, run.agent_event_id)
        assert final_event is not None
        assert final_event.event_type == "observation.completed"


def _raise_runtime_error(message: str) -> CommandOutput:
    raise RuntimeError(message)
