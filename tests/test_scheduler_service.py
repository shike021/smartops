from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import select

from aiops_common.license import LicenseClaims
from center.backend.app.db.session import create_sqlite_memory_session_factory, initialize_database
from center.backend.app.models import Asset, CollectionJob, CollectionRun, SystemAuditLog
from center.backend.app.scheduler import service as scheduler_service
from center.backend.app.scheduler.service import run_heartbeat_cycle
from center.backend.app.services.cloud_heartbeat import CloudHeartbeatResult
from center.backend.app.services.licenses import LicenseStatusRepository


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
        assert dispatched == ["run_000001"]
        assert enqueue.calls == ["run_000001"]
        assert len(runs) == 1
        assert runs[0].job_id == "job_due"
        assert runs[0].status == "queued"
        assert runs[0].trigger_source == "schedule"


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
        failed_audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "collection_enqueue_failed"))
        assert failed_audit is not None
        run_id = queued_run.run_id

    recovered_enqueue = _RecordingCollectionRunEnqueuer()
    with session_factory() as restarted_session:
        dispatched = _dispatch(restarted_session, now + timedelta(seconds=30), recovered_enqueue)

        assert dispatched == [run_id]
        assert recovered_enqueue.calls == [run_id]
        assert list(restarted_session.scalars(select(CollectionRun.run_id))) == [run_id]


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


def test_one_publish_failure_does_not_block_other_due_jobs() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    now = datetime(2026, 7, 15, 1, 0, tzinfo=timezone.utc)
    enqueue = _SelectivelyFailingCollectionRunEnqueuer("run_000001", "broker unavailable")

    with session_factory() as session:
        _add_collection_job(session, job_id="job_first", schedule="0 9 * * *", next_run_at=now)
        _add_collection_job(session, job_id="job_second", schedule="0 9 * * *", next_run_at=now)

        dispatched = _dispatch(session, now, enqueue)

        assert dispatched == ["run_000002"]
        assert enqueue.calls == ["run_000001", "run_000002"]
        assert list(session.scalars(select(CollectionRun.run_id).order_by(CollectionRun.run_id))) == ["run_000001", "run_000002"]
        failed_audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "collection_enqueue_failed"))
        assert failed_audit is not None
        assert failed_audit.payload == {
            "job_id": "job_first",
            "run_id": "run_000001",
            "trigger_source": "schedule",
            "error": "broker unavailable",
        }


def test_scheduler_keeps_heartbeat_and_registers_collection_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    scheduler = _RecordingScheduler()
    monkeypatch.setattr(scheduler_service, "BlockingScheduler", lambda timezone: scheduler)

    scheduler_service.main()

    jobs = {job["id"]: job for job in scheduler.jobs}
    assert set(jobs) == {"smartops-cloud-heartbeat", "smartops-collection-dispatch"}
    assert jobs["smartops-cloud-heartbeat"]["func"] is scheduler_service._scheduled_heartbeat
    collection_job = jobs["smartops-collection-dispatch"]
    assert collection_job["func"] is scheduler_service._scheduled_collection
    assert collection_job["trigger"] == "interval"
    assert collection_job["seconds"] == 30
    assert collection_job["max_instances"] == 1
    assert collection_job["coalesce"] is True
    assert collection_job["next_run_time"].tzinfo is timezone.utc
    assert scheduler.started is True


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


class _SelectivelyFailingCollectionRunEnqueuer:
    def __init__(self, failing_run_id: str, message: str) -> None:
        self.failing_run_id = failing_run_id
        self.message = message
        self.calls: list[str] = []

    def __call__(self, run_id: str) -> None:
        self.calls.append(run_id)
        if run_id == self.failing_run_id:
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
