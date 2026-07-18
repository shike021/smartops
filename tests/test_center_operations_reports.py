from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from threading import Barrier, local

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from aiops_common.license import LicenseClaims
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import (
    ActionRun,
    ApprovalRequest,
    CollectionRun,
    Incident,
    SystemAuditLog,
    WeeklyReport,
)
from center.backend.app.services import reports as report_service
from center.backend.app.services.reports import WeeklyReportRepository
from center.backend.app.scheduler import service as scheduler_service
from center.backend.app.state import state


def _client() -> tuple[TestClient, object]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    return TestClient(app), session_factory


def _enable_weekly_report() -> None:
    now = datetime.now(timezone.utc)
    state.license_claims = LicenseClaims(
        license_id="lic_reports",
        customer_id="cust_reports",
        partner_id="partner_reports",
        installation_id="inst_reports",
        max_assets=100,
        enabled_features=["weekly_report"],
        allowed_modes=["playbook"],
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=30),
        grace_period_days=7,
    )
    state.last_heartbeat_at = now


def test_request_context_uses_authenticated_actor_and_transport_ip(monkeypatch) -> None:
    client, session_factory = _client()
    monkeypatch.setenv("SMARTOPS_AUTH_DISABLED", "0")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_PASSWORD", "Center-Admin-2026!")
    try:
        assert client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "Center-Admin-2026!"},
        ).status_code == 200

        response = client.post(
            "/api/credentials",
            headers={
                "X-Request-ID": "req-trusted-001",
                "X-Actor-ID": "forged-user",
                "X-Actor-Role": "readonly_auditor",
                "X-Forwarded-For": "203.0.113.99",
            },
            json={
                "name": "prod ssh",
                "username": "ops",
                "auth_type": "password",
                "secret_ref": "never-audit-this-password",
            },
        )

        assert response.status_code == 201
        assert response.headers["x-request-id"] == "req-trusted-001"
        with session_factory() as session:
            audit = session.scalar(select(SystemAuditLog).where(SystemAuditLog.event_type == "credential_created"))
            assert audit is not None
            assert audit.actor_name == "admin"
            assert audit.actor_role == "system_admin"
            assert audit.actor_id != "forged-user"
            assert audit.source == "api"
            assert audit.request_id == "req-trusted-001"
            assert audit.source_ip == "testclient"
            assert "never-audit-this-password" not in str(audit.payload)
    finally:
        app.dependency_overrides.clear()


def test_operations_filters_paginates_and_returns_safe_detail() -> None:
    client, session_factory = _client()
    try:
        with session_factory() as session:
            session.add_all(
                [
                    SystemAuditLog(
                        event_type="asset_updated",
                        payload={"fields": ["hostname"], "password": "legacy-secret"},
                        actor_name="alice",
                        source="api",
                        action="asset.update",
                        object_type="asset",
                        object_id="asset-1",
                        result="success",
                        risk_level="low",
                        summary="更新资产一",
                        created_at=datetime(2026, 7, 13, 1, 0),
                    ),
                    SystemAuditLog(
                        event_type="asset_updated",
                        payload={"fields": ["ip"]},
                        actor_name="alice",
                        source="api",
                        action="asset.update",
                        object_type="asset",
                        object_id="asset-2",
                        result="success",
                        risk_level="medium",
                        summary="更新资产二",
                        created_at=datetime(2026, 7, 14, 1, 0),
                    ),
                    SystemAuditLog(
                        event_type="credential_created",
                        payload={},
                        actor_name="bob",
                        source="console",
                        action="credential.create",
                        object_type="credential",
                        object_id="cred-1",
                        result="success",
                        created_at=datetime(2026, 7, 15, 1, 0),
                    ),
                ]
            )
            session.commit()

        response = client.get(
            "/api/operations",
            params={
                "start": "2026-07-13T00:00:00",
                "end": "2026-07-15T00:00:00",
                "actor": "alice",
                "object": "asset",
                "source": "api",
                "action": "asset.update",
                "result": "success",
                "page": 2,
                "page_size": 1,
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 2
        assert body["page"] == 2
        assert body["page_size"] == 1
        assert body["items"][0]["object_id"] == "asset-1"

        detail = client.get(f"/api/operations/{body['items'][0]['audit_id']}")
        assert detail.status_code == 200
        assert detail.json()["payload"]["password"] == "[REDACTED]"
        assert "legacy-secret" not in detail.text
    finally:
        app.dependency_overrides.clear()


def test_operations_csv_has_bom_blocks_formulas_and_never_exports_payload_secrets() -> None:
    client, session_factory = _client()
    try:
        with session_factory() as session:
            session.add(
                SystemAuditLog(
                    event_type="credential_rotated",
                    payload={
                        "token": "secret-token-value",
                        "encrypted_secret": "ciphertext-value",
                        "command": "curl -H 'Authorization: Bearer raw-command-token'",
                    },
                    actor_name="=2+2",
                    source="api",
                    action="credential.rotate",
                    object_type="credential",
                    object_id="+SUM(A1:A2)",
                    result="success",
                    summary="@危险公式",
                )
            )
            session.commit()

        response = client.get("/api/operations/export", params={"source": "api"})

        assert response.status_code == 200
        assert response.content.startswith(b"\xef\xbb\xbf")
        exported = response.content.decode("utf-8-sig")
        assert "'=2+2" in exported
        assert "'+SUM(A1:A2)" in exported
        assert "'@危险公式" in exported
        assert "secret-token-value" not in exported
        assert "ciphertext-value" not in exported
        assert "raw-command-token" not in exported
        assert "payload" not in exported.splitlines()[0].lower()
    finally:
        app.dependency_overrides.clear()


def test_weekly_report_uses_shanghai_natural_week_and_only_that_interval() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    week_start_utc = datetime(2026, 7, 12, 16, 0)
    week_end_utc = datetime(2026, 7, 19, 16, 0)

    with session_factory() as session:
        session.add_all(
            [
                CollectionRun(
                    run_id="run-inside-ok",
                    job_id="job-1",
                    status="success",
                    total_assets=2,
                    success_assets=2,
                    failed_assets=0,
                    created_at=week_start_utc,
                    started_at=week_start_utc,
                    ended_at=week_start_utc + timedelta(minutes=5),
                ),
                CollectionRun(
                    run_id="run-inside-failed",
                    job_id="job-2",
                    status="failed",
                    total_assets=1,
                    success_assets=0,
                    failed_assets=1,
                    error_summary="<script>alert(1)</script>",
                    created_at=week_end_utc - timedelta(seconds=1),
                    started_at=week_end_utc - timedelta(seconds=1),
                    ended_at=week_end_utc - timedelta(seconds=1),
                ),
                CollectionRun(
                    run_id="run-outside",
                    job_id="job-3",
                    status="failed",
                    total_assets=10,
                    failed_assets=10,
                    error_summary="outside week",
                    created_at=week_end_utc,
                    started_at=week_end_utc,
                ),
                Incident(
                    incident_id="inc-inside",
                    title="inside",
                    severity="high",
                    status="resolved",
                    created_at=week_start_utc,
                    resolved_at=week_start_utc + timedelta(hours=1),
                    updated_at=week_start_utc + timedelta(hours=1),
                ),
                Incident(
                    incident_id="inc-outside",
                    title="outside",
                    severity="high",
                    status="open",
                    created_at=week_end_utc,
                    updated_at=week_end_utc,
                ),
                ApprovalRequest(
                    approval_request_id="approval-inside",
                    incident_id="inc-inside",
                    playbook_id="restart",
                    risk_level="R1",
                    status="approved",
                    channel_id="console",
                    approval_group="ops",
                    created_at=week_start_utc,
                    decided_at=week_start_utc + timedelta(minutes=30),
                    updated_at=week_start_utc + timedelta(minutes=30),
                ),
                ActionRun(
                    action_run_id="action-ok",
                    approval_request_id="approval-inside",
                    status="success",
                    verification_result={"status": "success"},
                    created_at=week_start_utc,
                    started_at=week_start_utc,
                    ended_at=week_start_utc + timedelta(minutes=2),
                    updated_at=week_start_utc + timedelta(minutes=2),
                ),
                ActionRun(
                    action_run_id="action-failed",
                    approval_request_id="approval-inside",
                    status="failed",
                    exit_code=7,
                    verification_result={"status": "failed"},
                    created_at=week_end_utc - timedelta(seconds=1),
                    started_at=week_end_utc - timedelta(seconds=1),
                    ended_at=week_end_utc - timedelta(seconds=1),
                    updated_at=week_end_utc - timedelta(seconds=1),
                ),
            ]
        )
        session.commit()

        report = WeeklyReportRepository(session).generate(target_date=date(2026, 7, 15), source="manual")

        assert report.week_start == datetime(2026, 7, 13)
        assert report.week_end == datetime(2026, 7, 19, 23, 59, 59, 999999)
        assert report.stats["inspection_total_assets"] == 3
        assert report.stats["inspection_success_assets"] == 2
        assert report.stats["inspection_success_rate"] == 66.67
        assert report.stats["incidents_opened"] == 1
        assert report.stats["incidents_resolved"] == 1
        assert report.stats["approvals"] == 1
        assert report.stats["approval_average_decision_seconds"] == 1800
        assert report.stats["actions_total"] == 2
        assert report.stats["actions_successful"] == 1
        assert report.stats["actions_verified"] == 1
        assert report.stats["failure_reasons"]["执行退出码 7"] == 1
        assert "outside week" not in report.content_markdown
        assert "<script>" not in report.content_html
        assert "&lt;script&gt;" in report.content_html


def test_empty_week_is_truthful_and_scheduled_generation_is_idempotent() -> None:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    enqueued: list[str] = []

    with session_factory() as session:
        first = report_service.generate_scheduled_weekly_report(
            session,
            target_date=date(2026, 7, 6),
            email_enqueuer=enqueued.append,
        )
        second = report_service.generate_scheduled_weekly_report(
            session,
            target_date=date(2026, 7, 6),
            email_enqueuer=enqueued.append,
        )

        assert first.report_id == second.report_id
        assert session.query(WeeklyReport).count() == 1
        assert enqueued == [first.report_id]
        assert first.stats["has_data"] is False
        assert first.stats["inspection_success_rate"] is None
        assert first.stats["approval_average_decision_seconds"] is None
        assert "本周暂无可统计的运维活动" in first.content_markdown


def test_concurrent_scheduled_week_generation_returns_one_report(tmp_path, monkeypatch) -> None:
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'weekly-report-race.db'}",
        connect_args={"check_same_thread": False, "timeout": 5},
        future=True,
    )
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    initialize_database(engine)
    barrier = Barrier(2)
    thread_state = local()
    original = WeeklyReportRepository.scheduled_for_week

    def synchronized_lookup(repository, target_date):
        calls = getattr(thread_state, "calls", 0)
        thread_state.calls = calls + 1
        result = original(repository, target_date)
        if calls == 0:
            barrier.wait()
        return result

    monkeypatch.setattr(WeeklyReportRepository, "scheduled_for_week", synchronized_lookup)

    def generate() -> str:
        with session_factory() as session:
            return report_service.generate_scheduled_weekly_report(
                session,
                target_date=date(2026, 7, 6),
            ).report_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        report_ids = [future.result() for future in [pool.submit(generate), pool.submit(generate)]]

    assert report_ids[0] == report_ids[1]
    with session_factory() as session:
        assert session.query(WeeklyReport).count() == 1


def test_weekly_report_api_keeps_old_run_contract_and_adds_detail_and_exports() -> None:
    client, _ = _client()
    _enable_weekly_report()
    try:
        legacy = client.post("/api/reports/weekly/run")
        assert legacy.status_code == 201
        assert legacy.json()["report_id"].startswith("weekly_")

        generated = client.post("/api/reports/weekly/run", json={"target_date": "2026-07-15"})
        assert generated.status_code == 201
        report_id = generated.json()["report_id"]

        detail = client.get(f"/api/reports/weekly/{report_id}")
        assert detail.status_code == 200
        assert detail.json()["week_start"].startswith("2026-07-13")
        assert detail.json()["generation_source"] == "manual"

        markdown = client.get(f"/api/reports/weekly/{report_id}/export", params={"format": "markdown"})
        html = client.get(f"/api/reports/weekly/{report_id}/export", params={"format": "html"})
        assert markdown.status_code == 200
        assert markdown.headers["content-type"].startswith("text/markdown")
        assert "# SmartOps 周健康报告" in markdown.text
        assert html.status_code == 200
        assert html.headers["content-type"].startswith("text/html")
        assert "<script>" not in html.text
    finally:
        app.dependency_overrides.clear()
        state.license_claims = None
        state.last_heartbeat_at = None


def test_scheduler_registers_shanghai_weekly_job_and_targets_previous_week(monkeypatch) -> None:
    registered: list[tuple[object, str, dict[str, object]]] = []

    class RecordingScheduler:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def add_job(self, function: object, trigger: str, **kwargs: object) -> None:
            registered.append((function, trigger, kwargs))

        def start(self) -> None:
            pass

    monkeypatch.setattr(scheduler_service, "BlockingScheduler", RecordingScheduler)
    scheduler_service.main()

    weekly = next(item for item in registered if item[2]["id"] == "smartops-weekly-report")
    assert weekly[0] is scheduler_service._scheduled_weekly_report
    assert weekly[1] == "cron"
    assert weekly[2]["day_of_week"] == "mon"
    assert weekly[2]["hour"] == 9
    assert weekly[2]["minute"] == 0
    assert weekly[2]["timezone"] == "Asia/Shanghai"

    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        report = scheduler_service.run_weekly_report_cycle(
            session,
            now=datetime(2026, 7, 20, 1, 0, tzinfo=timezone.utc),
        )
        assert report.week_start == datetime(2026, 7, 13)
        assert report.generation_source == "scheduler"
