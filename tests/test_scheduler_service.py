from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from typing import Any

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import sessionmaker

from aiops_common.license import LicenseClaims
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import (
    ActionRun,
    AgentSession,
    AgentTask,
    Asset,
    CollectionJob,
    CollectionRun,
    ExecutionTask,
    NotificationOutboxDelivery,
    SystemAuditLog,
)
from center.backend.app.scheduler import service as scheduler_service
from center.backend.app.scheduler import agents as agent_scheduler
from center.backend.app.scheduler import collection as collection_scheduler
from center.backend.app.scheduler.service import run_heartbeat_cycle
from center.backend.app.services.cloud_heartbeat import CloudHeartbeatResult
from center.backend.app.services.licenses import LicenseStatusRepository
from center.backend.app.services.collection_jobs import CollectionRunRepository
from center.backend.app.services import notification_outbox


def test_scheduler_heartbeat_uses_persisted_installation_token_and_asset_count() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    client = _RecordingHeartbeatClient()
    now = datetime.now(timezone.utc)
    claims = LicenseClaims(
        license_id="lic_scheduler",
        customer_id="cust_scheduler",
        partner_id="partner_scheduler",
        installation_id="inst_scheduler",
        max_assets=20,
        enabled_features=["collection", "weekly_report"],
        allowed_modes=["playbook"],
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=30),
        grace_period_days=7,
    )

    with session_factory() as session:
        LicenseStatusRepository(session).upsert(claims, "active", now, signed_license_token="signed-installation-token")
        session.add(Asset(asset_id="asset_000001", hostname="web-01", ip="10.0.0.10", asset_type="nginx", os_type="linux"))
        session.commit()

        result = run_heartbeat_cycle(session, client, center_version="0.2.0")

        assert result.status == "active"
        assert client.calls == [
            {
                "installation_id": "inst_scheduler",
                "signed_token": "signed-installation-token",
                "asset_count": 1,
                "center_version": "0.2.0",
                "enabled_features": ["collection", "weekly_report"],
            }
        ]


def test_due_collection_job_creates_queued_run_and_publishes_run_id() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        _add_collection_job(session, job_id="job_due", schedule="0 9 * * *", next_run_at=now)

        dispatched = _dispatch(session, now, enqueue)

        runs = list(session.scalars(select(CollectionRun)))
        assert len(runs) == 1
        assert re.fullmatch(r"run_[0-9a-f]{32}", runs[0].run_id)
        assert dispatched == [runs[0].run_id]
        assert enqueue.calls == [runs[0].run_id]
        assert runs[0].job_id == "job_due"
        assert runs[0].status == "queued"
        assert runs[0].trigger_source == "schedule"
        assert runs[0].last_enqueued_at == now.replace(tzinfo=None)


def test_dispatch_excludes_future_manual_and_disabled_jobs() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        _add_collection_job(session, job_id="job_future", schedule="0 9 * * *", next_run_at=now + timedelta(days=1))
        _add_collection_job(session, job_id="job_manual", schedule="manual", next_run_at=now)
        _add_collection_job(session, job_id="job_disabled", schedule="0 9 * * *", next_run_at=now, enabled=False)

        dispatched = _dispatch(session, now, enqueue)

        assert dispatched == []
        assert enqueue.calls == []
        assert list(session.scalars(select(CollectionRun))) == []


def test_dispatch_advances_next_run_using_cron_timezone() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)

    with session_factory() as session:
        _add_collection_job(
            session,
            job_id="job_shanghai",
            schedule="0 9 * * *",
            timezone_name="Asia/Shanghai",
            next_run_at=now,
        )
        _dispatch(session, now, _RecordingCollectionRunEnqueuer())

        job = session.get(CollectionJob, "job_shanghai")
        assert job is not None
        assert job.next_run_at == datetime(2026, 7, 16, 1, 0)


def test_due_job_query_uses_skip_locked_only_for_postgresql() -> None:
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    statement = collection_scheduler._due_jobs_statement(now, set(), dialect_name="postgresql")

    postgres_sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    sqlite_sql = str(statement.compile(dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}))

    assert "FOR UPDATE SKIP LOCKED" in postgres_sql
    assert "FOR UPDATE" not in sqlite_sql


def test_agent_scheduler_keeps_task_queued_after_broker_failure_and_recovers_stale_delivery() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    failing_enqueue = _FailingCollectionRunEnqueuer("broker unavailable")

    with session_factory() as session:
        _add_agent_task(session, task_id="agtask_broker", status="queued")

        assert agent_scheduler.dispatch_agent_tasks(session, now, failing_enqueue) == []
        queued = session.get(AgentTask, "agtask_broker")
        assert queued is not None
        assert queued.status == "queued"
        assert queued.last_enqueued_at is None

        recovered_enqueue = _RecordingCollectionRunEnqueuer()
        recovered_at = now + timedelta(seconds=121)
        dispatched = agent_scheduler.dispatch_agent_tasks(session, recovered_at, recovered_enqueue)

        assert dispatched == ["agtask_broker"]
        assert recovered_enqueue.calls == ["agtask_broker"]
        assert session.get(AgentTask, "agtask_broker").last_enqueued_at == recovered_at.replace(tzinfo=None)


def test_agent_scheduler_dispatches_due_retryable_task_and_recovers_expired_running_lease() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        _add_agent_task(
            session,
            task_id="agtask_retryable",
            status="retryable",
            next_attempt_at=now,
        )
        _add_agent_task(
            session,
            task_id="agtask_stale_lease",
            status="running",
            lease_token="agtc_expired",
            lease_expires_at=now - timedelta(seconds=1),
        )

        dispatched = agent_scheduler.dispatch_agent_tasks(session, now, enqueue)

        assert dispatched == ["agtask_retryable", "agtask_stale_lease"]
        assert enqueue.calls == dispatched
        assert session.get(AgentTask, "agtask_retryable").status == "retryable"
        recovered = session.get(AgentTask, "agtask_stale_lease")
        assert recovered.status == "retryable"
        assert recovered.lease_token is None
        assert recovered.lease_expires_at is None
        assert recovered.next_attempt_at == now.replace(tzinfo=None)
        assert session.get(AgentSession, recovered.session_id).status == "waiting_retry"


def test_expired_stage_three_lease_is_uncertain_and_never_republished() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        runtime = AgentSession(
            session_id="ags_execution_expired",
            kind="operator_execution",
            goal="执行任务",
            trigger_source="console",
            asset_ids=[],
            runtime_mode="active",
            status="running",
        )
        execution_task = ExecutionTask(
            execution_task_id="optask_execution_expired",
            idempotency_key="execution-expired",
            description="执行任务",
            status="executing",
            current_phase="execution",
            active_plan_id="plan_execution_expired",
            agent_session_id=runtime.session_id,
        )
        session.add_all(
            [
                runtime,
                execution_task,
                AgentTask(
                    task_id="agtask_execution_expired",
                    session_id=runtime.session_id,
                    agent_type="execution_verification",
                    objective="执行并验证",
                    input_refs={
                        "workflow_kind": "operator_execution",
                        "execution_task_id": execution_task.execution_task_id,
                        "plan_id": execution_task.active_plan_id,
                        "grant_id": "grant_execution_expired",
                    },
                    idempotency_key="execution-expired-agent",
                    status="running",
                    attempts=1,
                    max_attempts=1,
                    lease_token="expired-write-lease",
                    lease_expires_at=now - timedelta(seconds=1),
                ),
                ActionRun(
                    action_run_id="act_execution_expired",
                    approval_request_id="apr_execution_expired",
                    session_id=runtime.session_id,
                    plan_id=execution_task.active_plan_id,
                    grant_id="grant_execution_expired",
                    agent_task_id="agtask_execution_expired",
                    status="queued",
                ),
            ]
        )
        session.commit()

        assert agent_scheduler.dispatch_agent_tasks(session, now, enqueue) == []
        assert enqueue.calls == []
        assert session.get(ExecutionTask, execution_task.execution_task_id).status == "uncertain"
        assert session.get(ActionRun, "act_execution_expired").status == "uncertain"


def test_agent_scheduler_dispatches_retry_when_backoff_is_due_despite_recent_delivery() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    retry_at = now + timedelta(seconds=2)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        _add_agent_task(
            session,
            task_id="agtask_backoff",
            status="retryable",
            next_attempt_at=retry_at,
            last_enqueued_at=now,
        )

        dispatched = agent_scheduler.dispatch_agent_tasks(session, retry_at, enqueue)

        assert dispatched == ["agtask_backoff"]
        assert enqueue.calls == dispatched


def test_agent_scheduler_recovers_lost_retryable_publication_after_stale_window() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        _add_agent_task(
            session,
            task_id="agtask_lost_retry",
            status="retryable",
            next_attempt_at=now,
        )

        assert agent_scheduler.dispatch_agent_tasks(session, now, enqueue) == ["agtask_lost_retry"]
        assert agent_scheduler.dispatch_agent_tasks(session, now + timedelta(seconds=119), enqueue) == []
        assert agent_scheduler.dispatch_agent_tasks(session, now + timedelta(seconds=121), enqueue) == [
            "agtask_lost_retry"
        ]
        assert enqueue.calls == ["agtask_lost_retry", "agtask_lost_retry"]


def test_agent_scheduler_terminally_fails_expired_exhausted_task() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        _add_agent_task(
            session,
            task_id="agtask_expired_exhausted",
            status="running",
            attempts=3,
            max_attempts=3,
            lease_token="agtc_expired",
            lease_expires_at=now - timedelta(seconds=1),
        )

        assert agent_scheduler.dispatch_agent_tasks(session, now, enqueue) == []
        recovered = session.get(AgentTask, "agtask_expired_exhausted")
        assert recovered is not None
        assert recovered.status == "failed"
        assert recovered.next_attempt_at is None
        assert recovered.lease_token is None


def test_agent_dispatch_query_uses_skip_locked_only_for_postgresql() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    statement = agent_scheduler._dispatchable_tasks_statement(now, now - timedelta(seconds=120), dialect_name="postgresql")

    postgres_sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    sqlite_sql = str(statement.compile(dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}))

    assert "FOR UPDATE SKIP LOCKED" in postgres_sql
    assert "FOR UPDATE" not in sqlite_sql


def test_agent_expired_lease_query_uses_skip_locked_only_for_postgresql() -> None:
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    statement = agent_scheduler._expired_leases_statement(now, dialect_name="postgresql")

    postgres_sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    sqlite_sql = str(statement.compile(dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}))

    assert "FOR UPDATE SKIP LOCKED" in postgres_sql
    assert "FOR UPDATE" not in sqlite_sql


@pytest.mark.parametrize("active_status", ["queued", "running"])
def test_dispatch_skips_overlapping_queued_or_running_job_and_audits(active_status: str) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        _add_collection_job(session, job_id="job_overlap", schedule="0 9 * * *", next_run_at=now)
        session.add(
            CollectionRun(
                run_id="run_active",
                job_id="job_overlap",
                status=active_status,
                trigger_source="schedule",
            )
        )
        session.commit()

        _dispatch(session, now, enqueue)

        runs = list(session.scalars(select(CollectionRun).where(CollectionRun.job_id == "job_overlap")))
        audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "collection_schedule_skipped"))
        job = session.get(CollectionJob, "job_overlap")
        assert [run.run_id for run in runs] == ["run_active"]
        assert audit is not None
        assert audit.payload["job_id"] == "job_overlap"
        assert audit.payload["active_run_id"] == "run_active"
        assert audit.payload["active_status"] == active_status
        assert job is not None
        assert job.next_run_at == datetime(2026, 7, 16, 1, 0)


def test_new_scheduler_session_recovers_queued_run_after_broker_outage() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)

    with session_factory() as session:
        _add_collection_job(session, job_id="job_restart", schedule="0 9 * * *", next_run_at=now)
        assert _dispatch(session, now, _FailingCollectionRunEnqueuer("broker unavailable")) == []
        queued_run = session.scalar(select(CollectionRun))
        assert queued_run is not None
        assert queued_run.status == "queued"
        assert queued_run.last_enqueued_at is None
        failed_audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "collection_enqueue_failed"))
        assert failed_audit is not None
        run_id = queued_run.run_id

    recovered_enqueue = _RecordingCollectionRunEnqueuer()
    with session_factory() as restarted_session:
        recovered_at = now + timedelta(seconds=30)
        dispatched = _dispatch(restarted_session, recovered_at, recovered_enqueue)

        assert dispatched == [run_id]
        assert recovered_enqueue.calls == [run_id]
        assert list(restarted_session.scalars(select(CollectionRun.run_id))) == [run_id]
        assert restarted_session.get(CollectionRun, run_id).last_enqueued_at == recovered_at.replace(tzinfo=None)


def test_dispatch_does_not_republish_fresh_queued_run_but_recovers_stale_run() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    fresh_enqueued_at = now - timedelta(seconds=119)
    stale_enqueued_at = now - timedelta(seconds=121)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        session.add_all(
            [
                CollectionRun(
                    run_id="run_fresh",
                    job_id="job_fresh",
                    status="queued",
                    trigger_source="manual",
                    last_enqueued_at=fresh_enqueued_at,
                ),
                CollectionRun(
                    run_id="run_stale",
                    job_id="job_stale",
                    status="queued",
                    trigger_source="manual",
                    last_enqueued_at=stale_enqueued_at,
                ),
            ]
        )
        session.commit()

        dispatched = _dispatch(session, now, enqueue)

        assert dispatched == ["run_stale"]
        assert enqueue.calls == ["run_stale"]
        assert session.get(CollectionRun, "run_fresh").last_enqueued_at == fresh_enqueued_at.replace(tzinfo=None)
        assert session.get(CollectionRun, "run_stale").last_enqueued_at == now.replace(tzinfo=None)


def test_dispatch_recovers_preexisting_manual_queued_run() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        session.add(CollectionRun(run_id="run_manual", job_id="job_manual", status="queued", trigger_source="manual"))
        session.commit()

        dispatched = _dispatch(session, datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc), enqueue)

        assert dispatched == ["run_manual"]
        assert enqueue.calls == ["run_manual"]


def test_bad_cron_job_does_not_rollback_or_block_other_due_job() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        _add_collection_job(session, job_id="job_bad", schedule="not-a-cron", next_run_at=now)
        _add_collection_job(session, job_id="job_good", schedule="0 9 * * *", next_run_at=now)

        dispatched = _dispatch(session, now, enqueue)

        good_run = session.scalar(select(CollectionRun).where(CollectionRun.job_id == "job_good"))
        assert good_run is not None
        assert dispatched == [good_run.run_id]
        assert enqueue.calls == [good_run.run_id]
        assert session.scalar(select(CollectionRun).where(CollectionRun.job_id == "job_bad")) is None
        failure = session.scalar(
            select(SystemAuditLog).where(SystemAuditLog.event_type == "collection_schedule_job_failed")
        )
        assert failure is not None
        assert failure.payload == {"job_id": "job_bad", "error_type": "ValueError"}


def test_two_scheduler_sessions_create_only_one_active_run_for_same_due_job(tmp_path) -> None:
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'scheduler-race.db'}",
        connect_args={"check_same_thread": False, "timeout": 5},
        future=True,
    )
    with engine.begin() as connection:
        connection.execute(text("PRAGMA journal_mode=WAL"))
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    with session_factory() as session:
        _add_collection_job(session, job_id="job_race", schedule="0 9 * * *", next_run_at=now)
    barrier = Barrier(2)

    def dispatch() -> list[str]:
        with session_factory() as session:
            barrier.wait()
            return _dispatch(session, now, _RecordingCollectionRunEnqueuer())

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in [pool.submit(dispatch), pool.submit(dispatch)]]

    with session_factory() as session:
        runs = list(
            session.scalars(
                select(CollectionRun).where(
                    CollectionRun.job_id == "job_race",
                    CollectionRun.status.in_(("queued", "running")),
                )
            )
        )
        assert len(runs) == 1
        assert sum(len(result) for result in results) <= 1
        job = session.get(CollectionJob, "job_race")
        assert job is not None
        assert job.next_run_at == datetime(2026, 7, 16, 1, 0)


def test_only_one_scheduler_can_claim_the_same_queued_run_for_publication() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    with session_factory() as session:
        session.add(CollectionRun(run_id="run_claim_once", job_id="job_claim_once", status="queued"))
        session.commit()

    with session_factory() as first, session_factory() as second:
        assert CollectionRunRepository(first).claim_enqueue(
            "run_claim_once", now, stale_before=now - timedelta(seconds=120)
        ) is True
        assert CollectionRunRepository(second).claim_enqueue(
            "run_claim_once", now, stale_before=now - timedelta(seconds=120)
        ) is False


def test_two_agent_schedulers_publish_due_retryable_task_once(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'agent-scheduler-race.db'}",
        connect_args={"check_same_thread": False, "timeout": 5},
        future=True,
    )
    with engine.begin() as connection:
        connection.execute(text("PRAGMA journal_mode=WAL"))
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    initialize_database(engine)
    now = datetime(2026, 7, 28, tzinfo=timezone.utc)
    with session_factory() as session:
        _add_agent_task(
            session,
            task_id="agtask_publish_race",
            status="retryable",
            next_attempt_at=now,
            last_enqueued_at=now - timedelta(seconds=1),
        )

    barrier = Barrier(2)
    original_claim = agent_scheduler._claim_publication

    def claim_after_both_schedulers_select(session, task_id, current, stale_before):
        barrier.wait()
        return original_claim(session, task_id, current, stale_before)

    monkeypatch.setattr(agent_scheduler, "_claim_publication", claim_after_both_schedulers_select)
    enqueue = _RecordingCollectionRunEnqueuer()

    def dispatch() -> list[str]:
        with session_factory() as session:
            return agent_scheduler.dispatch_agent_tasks(session, now, enqueue)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in (pool.submit(dispatch), pool.submit(dispatch))]

    assert sum(len(result) for result in results) == 1
    assert enqueue.calls == ["agtask_publish_race"]
    with session_factory() as session:
        task = session.get(AgentTask, "agtask_publish_race")
        assert task is not None
        assert task.last_enqueued_at == now.replace(tzinfo=None)


def test_one_publish_failure_does_not_block_other_due_jobs() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    enqueue = _FailFirstCollectionRunEnqueuer("broker unavailable")

    with session_factory() as session:
        _add_collection_job(session, job_id="job_first", schedule="0 9 * * *", next_run_at=now)
        _add_collection_job(session, job_id="job_second", schedule="0 9 * * *", next_run_at=now)

        dispatched = _dispatch(session, now, enqueue)

        run_ids = list(session.scalars(select(CollectionRun.run_id).order_by(CollectionRun.job_id)))
        assert len(run_ids) == 2
        assert all(re.fullmatch(r"run_[0-9a-f]{32}", run_id) for run_id in run_ids)
        assert dispatched == [run_ids[1]]
        assert enqueue.calls == run_ids
        assert session.get(CollectionRun, run_ids[0]).last_enqueued_at is None
        assert session.get(CollectionRun, run_ids[1]).last_enqueued_at == now.replace(tzinfo=None)
        failed_audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "collection_enqueue_failed"))
        assert failed_audit is not None
        assert failed_audit.payload == {
            "job_id": "job_first",
            "run_id": run_ids[0],
            "trigger_source": "schedule",
            "error_type": "RuntimeError",
        }


def test_scheduler_recovers_stale_running_collection_run_with_new_lease() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        _add_collection_job(session, job_id="job_stale_running", schedule="manual", next_run_at=None)
        session.add(
            CollectionRun(
                run_id="run_stale_running",
                job_id="job_stale_running",
                status="running",
                trigger_source="manual",
                started_at=now - timedelta(minutes=10),
                heartbeat_at=now - timedelta(seconds=301),
                lease_token="old-lease",
                last_enqueued_at=now - timedelta(minutes=10),
            )
        )
        session.commit()

        dispatched = collection_scheduler.dispatch_due_collection_jobs(
            session,
            now,
            enqueue,
            running_lease_seconds=300,
        )

        assert dispatched == ["run_stale_running"]
        assert enqueue.calls == ["run_stale_running"]
        run = session.get(CollectionRun, "run_stale_running")
        assert run.status == "queued"
        assert run.started_at is None
        assert run.heartbeat_at is None
        assert run.lease_token is None
        assert run.last_enqueued_at == now.replace(tzinfo=None)
        audit = session.scalar(
            select(SystemAuditLog).where(SystemAuditLog.event_type == "collection_running_lease_recovered")
        )
        assert audit is not None
        assert audit.payload == {"job_id": "job_stale_running", "run_id": "run_stale_running"}


def test_scheduler_routes_due_job_through_observation_agent_when_runtime_enabled() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    collection_enqueue = _RecordingCollectionRunEnqueuer()
    agent_enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        session.add(
            Asset(
                asset_id="asset_agent_schedule",
                hostname="agent-schedule",
                ip="10.0.0.44",
                asset_type="host_linux",
                os_type="linux",
            )
        )
        session.commit()
        _add_collection_job(
            session,
            job_id="job_agent_schedule",
            schedule="*/5 * * * *",
            next_run_at=now,
        )
        job = session.get(CollectionJob, "job_agent_schedule")
        assert job is not None
        job.asset_ids = ["asset_agent_schedule"]
        session.commit()

        dispatched = collection_scheduler.dispatch_due_collection_jobs(
            session,
            now,
            collection_enqueue,
            agent_enqueue=agent_enqueue,
            runtime_mode="diagnosis",
        )

        run = session.scalar(
            select(CollectionRun).where(CollectionRun.job_id == "job_agent_schedule")
        )
        assert run is not None
        assert dispatched == [run.run_id]
        assert collection_enqueue.calls == []
        assert agent_enqueue.calls == [run.agent_task_id]
        task = session.get(AgentTask, run.agent_task_id)
        assert task is not None
        assert task.agent_type == "observation"
        assert task.input_refs["purpose"] == "scheduled"

        second = collection_scheduler.dispatch_due_collection_jobs(
            session,
            now + timedelta(seconds=1),
            collection_enqueue,
            agent_enqueue=agent_enqueue,
            runtime_mode="diagnosis",
        )
        assert second == []
        assert collection_enqueue.calls == []

        from center.backend.app.agents.worker import get_agent_dispatcher, run_agent_task_worker

        result = run_agent_task_worker(
            session,
            task.task_id,
            get_agent_dispatcher(
                session,
                collection_enqueuer=collection_enqueue,
            ),
        )
        assert result["status"] == "waiting_external"
        assert collection_enqueue.calls == [run.run_id]


def test_scheduler_does_not_recover_fresh_running_collection_run() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        _add_collection_job(session, job_id="job_fresh_running", schedule="manual", next_run_at=None)
        session.add(
            CollectionRun(
                run_id="run_fresh_running",
                job_id="job_fresh_running",
                status="running",
                trigger_source="manual",
                started_at=now - timedelta(minutes=10),
                heartbeat_at=now - timedelta(seconds=299),
                lease_token="current-lease",
                last_enqueued_at=now - timedelta(minutes=10),
            )
        )
        session.commit()

        dispatched = collection_scheduler.dispatch_due_collection_jobs(
            session,
            now,
            enqueue,
            running_lease_seconds=300,
        )

        assert dispatched == []
        assert enqueue.calls == []
        run = session.get(CollectionRun, "run_fresh_running")
        assert run.status == "running"
        assert run.lease_token == "current-lease"


def test_scheduler_outbox_recovers_pending_retryable_and_stale_queued_without_collection_run() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    enqueue = _RecordingCollectionRunEnqueuer()

    with session_factory() as session:
        stale_sending = _outbox_delivery("delivery_sending_stale", "sending", now - timedelta(seconds=121))
        stale_sending.attempts = 1
        session.add_all(
            [
                _outbox_delivery("delivery_pending", "pending", now),
                _outbox_delivery("delivery_retryable", "retryable", now),
                _outbox_delivery("delivery_queued_fresh", "queued", now - timedelta(seconds=119)),
                _outbox_delivery("delivery_queued_stale", "queued", now - timedelta(seconds=121)),
                stale_sending,
                _outbox_delivery("delivery_delivered", "delivered", now - timedelta(days=1)),
                _outbox_delivery("delivery_failed", "failed", now - timedelta(days=1)),
            ]
        )
        session.commit()

        dispatched = notification_outbox.dispatch_notification_outbox(
            session,
            now,
            enqueue,
            recovery_after_seconds=120,
        )

        assert dispatched == [
            "delivery_pending",
            "delivery_queued_stale",
            "delivery_retryable",
            "delivery_sending_stale",
        ]
        assert enqueue.calls == dispatched
        assert session.get(NotificationOutboxDelivery, "delivery_queued_fresh").updated_at == (
            now - timedelta(seconds=119)
        ).replace(tzinfo=None)
        for delivery_id in dispatched:
            delivery = session.get(NotificationOutboxDelivery, delivery_id)
            assert delivery.status == "queued"
            assert delivery.updated_at.replace(tzinfo=timezone.utc) == now


def test_scheduler_outbox_enqueue_failure_does_not_block_other_deliveries_or_leak_secret() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    enqueue = _FailFirstCollectionRunEnqueuer("redis://user:outbox-secret@redis")

    with session_factory() as session:
        session.add_all(
            [
                _outbox_delivery("delivery_a", "pending", now),
                _outbox_delivery("delivery_b", "retryable", now),
            ]
        )
        session.commit()

        dispatched = notification_outbox.dispatch_notification_outbox(session, now, enqueue)

        assert dispatched == ["delivery_b"]
        assert enqueue.calls == ["delivery_a", "delivery_b"]
        assert session.get(NotificationOutboxDelivery, "delivery_a").status == "pending"
        assert session.get(NotificationOutboxDelivery, "delivery_b").status == "queued"
        audit = session.scalar(
            select(SystemAuditLog).where(SystemAuditLog.event_type == "incident_notification_enqueue_failed")
        )
        assert audit is not None
        assert audit.payload["error_type"] == "RuntimeError"
        assert "outbox-secret" not in str(audit.payload)


def test_scheduler_keeps_heartbeat_and_registers_collection_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    scheduler = _RecordingScheduler()
    monkeypatch.setattr(scheduler_service, "BlockingScheduler", lambda timezone: scheduler)

    scheduler_service.main()

    jobs = {job["id"]: job for job in scheduler.jobs}
    assert set(jobs) == {
        "smartops-cloud-heartbeat",
        "smartops-collection-dispatch",
        "smartops-asset-discovery-dispatch",
        "smartops-agent-runtime-dispatch",
        "smartops-notification-outbox",
        "smartops-email-outbox",
        "smartops-weekly-report",
    }
    assert jobs["smartops-cloud-heartbeat"]["func"] is scheduler_service._scheduled_heartbeat
    collection_job = jobs["smartops-collection-dispatch"]
    assert collection_job["func"] is scheduler_service._scheduled_collection
    assert collection_job["trigger"] == "interval"
    assert collection_job["seconds"] == 30
    assert collection_job["max_instances"] == 1
    assert collection_job["coalesce"] is True
    assert collection_job["next_run_time"].tzinfo is timezone.utc
    asset_discovery_job = jobs["smartops-asset-discovery-dispatch"]
    assert asset_discovery_job["func"] is scheduler_service._scheduled_asset_discovery
    assert asset_discovery_job["trigger"] == "interval"
    assert asset_discovery_job["seconds"] == 30
    assert asset_discovery_job["max_instances"] == 1
    assert asset_discovery_job["coalesce"] is True
    assert asset_discovery_job["next_run_time"].tzinfo is timezone.utc
    agent_runtime_job = jobs["smartops-agent-runtime-dispatch"]
    assert agent_runtime_job["func"] is scheduler_service._scheduled_agent_runtime
    assert agent_runtime_job["trigger"] == "interval"
    assert agent_runtime_job["seconds"] == 30
    assert agent_runtime_job["max_instances"] == 1
    assert agent_runtime_job["coalesce"] is True
    assert agent_runtime_job["next_run_time"].tzinfo is timezone.utc
    outbox_job = jobs["smartops-notification-outbox"]
    assert outbox_job["func"] is scheduler_service._scheduled_notification_outbox
    assert outbox_job["trigger"] == "interval"
    assert outbox_job["seconds"] == 30
    assert outbox_job["max_instances"] == 1
    assert outbox_job["coalesce"] is True
    email_job = jobs["smartops-email-outbox"]
    assert email_job["func"] is scheduler_service._scheduled_email_outbox
    assert email_job["trigger"] == "interval"
    assert email_job["seconds"] == 60
    assert email_job["max_instances"] == 1
    assert email_job["coalesce"] is True
    assert scheduler.started is True


@pytest.mark.parametrize(
    ("configured", "expected"),
    [("15", 60), ("180", 180), ("invalid", 120)],
)
def test_collection_reenqueue_interval_has_safe_default_and_minimum(monkeypatch, configured, expected) -> None:
    monkeypatch.setenv("SMARTOPS_COLLECTION_REENQUEUE_AFTER_SECONDS", configured)

    assert scheduler_service.collection_reenqueue_after_seconds() == expected


def test_scheduled_collection_rolls_back_and_audits_sanitized_cycle_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    events: list[str] = []
    session = session_factory()
    original_rollback = session.rollback
    original_commit = session.commit

    def recording_rollback() -> None:
        events.append("rollback")
        original_rollback()

    def recording_commit() -> None:
        events.append("commit")
        original_commit()

    session.rollback = recording_rollback  # type: ignore[method-assign]
    session.commit = recording_commit  # type: ignore[method-assign]
    monkeypatch.setattr(scheduler_service, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        scheduler_service,
        "dispatch_due_collection_jobs",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("postgresql://admin:secret@database")),
    )

    scheduler_service._scheduled_collection()

    assert events[:2] == ["rollback", "commit"]
    with session_factory() as verification_session:
        audit = verification_session.scalar(
            select(SystemAuditLog).where(SystemAuditLog.event_type == "collection_schedule_cycle_failed")
        )
        assert audit is not None
        assert audit.payload == {"source": "scheduler", "error_type": "RuntimeError"}
        assert "secret" not in str(audit.payload)


class _RecordingHeartbeatClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def send(self, **payload: Any) -> CloudHeartbeatResult:
        self.calls.append(payload)
        return CloudHeartbeatResult(status="active", last_heartbeat_at="2026-07-10T12:00:00+00:00")


class _RecordingCollectionRunEnqueuer:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, run_id: str) -> None:
        self.calls.append(run_id)


class _FailingCollectionRunEnqueuer:
    def __init__(self, message: str) -> None:
        self.message = message

    def __call__(self, run_id: str) -> None:
        raise RuntimeError(self.message)


class _FailFirstCollectionRunEnqueuer:
    def __init__(self, message: str) -> None:
        self.message = message
        self.calls: list[str] = []

    def __call__(self, run_id: str) -> None:
        self.calls.append(run_id)
        if len(self.calls) == 1:
            raise RuntimeError(self.message)


class _RecordingScheduler:
    def __init__(self) -> None:
        self.jobs: list[dict[str, Any]] = []
        self.started = False

    def add_job(self, func: Any, trigger: str, **kwargs: Any) -> None:
        self.jobs.append({"func": func, "trigger": trigger, **kwargs})

    def start(self) -> None:
        self.started = True


def _dispatch(session: Any, now: datetime, enqueue: Any) -> list[str]:
    from center.backend.app.scheduler.collection import dispatch_due_collection_jobs

    return dispatch_due_collection_jobs(session, now, enqueue)


def _add_collection_job(
    session: Any,
    *,
    job_id: str,
    schedule: str,
    next_run_at: datetime | None,
    timezone_name: str = "Asia/Shanghai",
    enabled: bool = True,
) -> None:
    session.add(
        CollectionJob(
            job_id=job_id,
            name=job_id,
            asset_ids=[],
            template_id="linux_basic_collect",
            schedule=schedule,
            timezone=timezone_name,
            next_run_at=next_run_at,
            last_run_at=None,
            enabled=enabled,
        )
    )
    session.commit()


def _add_agent_task(
    session: Any,
    *,
    task_id: str,
    status: str,
    next_attempt_at: datetime | None = None,
    last_enqueued_at: datetime | None = None,
    lease_token: str | None = None,
    lease_expires_at: datetime | None = None,
    attempts: int = 0,
    max_attempts: int = 3,
) -> None:
    session_id = f"ags_{task_id.removeprefix('agtask_')}"
    session.add(
        AgentSession(
            session_id=session_id,
            kind="incident_remediation",
            goal="Diagnose incident",
            trigger_source="incident",
            asset_ids=[],
            runtime_mode="shadow",
            status="running",
        )
    )
    session.add(
        AgentTask(
            task_id=task_id,
            session_id=session_id,
            agent_type="diagnosis",
            objective="Diagnose incident",
            input_refs={"incident_ref": "inc_1"},
            idempotency_key=f"idempotency:{task_id}",
            status=status,
            attempts=attempts,
            max_attempts=max_attempts,
            next_attempt_at=next_attempt_at,
            last_enqueued_at=last_enqueued_at,
            lease_token=lease_token,
            lease_expires_at=lease_expires_at,
        )
    )
    session.commit()


def _outbox_delivery(delivery_id: str, status: str, updated_at: datetime) -> NotificationOutboxDelivery:
    return NotificationOutboxDelivery(
        delivery_id=delivery_id,
        event_id=f"event_{delivery_id}",
        channel_id=f"channel_{delivery_id}",
        status=status,
        updated_at=updated_at,
    )
