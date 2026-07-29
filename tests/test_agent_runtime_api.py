from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session, sessionmaker

from center.backend.app.agents import repository as agent_repository
from center.backend.app.agents.repository import (
    AgentRuntimeRepository,
    AgentSessionTransitionError,
    _resettable_tasks_statement,
)
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import AgentEvent, AgentSession, AgentStep, AgentTask, AgentToolCall, SystemAuditLog


def _client(monkeypatch) -> tuple[TestClient, object]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    monkeypatch.setenv("SMARTOPS_AUTH_DISABLED", "0")
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_MODE", "shadow")
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE", "shadow")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_PASSWORD", "Center-Admin-2026!")
    monkeypatch.setenv("SMARTOPS_CENTER_OPERATOR_USERNAME", "operator")
    monkeypatch.setenv("SMARTOPS_CENTER_OPERATOR_PASSWORD", "Center-Operator-2026!")
    app.dependency_overrides[get_session] = override_session
    return TestClient(app), session_factory


def _login(client: TestClient, username: str) -> None:
    password = "Center-Admin-2026!" if username == "admin" else "Center-Operator-2026!"
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200


def _seed_runtime(session: Session, *, status: str = "running", task_status: str = "running") -> str:
    now = datetime(2026, 7, 28, 8, 0, tzinfo=timezone.utc)
    runtime_session = AgentSession(
        session_id="ags_api",
        kind="incident_remediation",
        goal="处理数据库连接异常",
        trigger_source="incident",
        incident_id=None,
        asset_ids=["asset_db_1"],
        evidence_revision=2,
        runtime_mode="shadow",
        status=status,
        risk_level="R1",
        step_count=1,
        model_call_count=1,
        next_event_sequence=3,
        version=1,
        created_at=now,
        updated_at=now,
    )
    task = AgentTask(
        task_id="agtask_api",
        session_id=runtime_session.session_id,
        agent_type="diagnosis",
        objective="定位连接失败原因，password=must-not-leak",
        input_refs={"incident_ref": "inc_api"},
        priority=100,
        idempotency_key="api-test-task",
        status=task_status,
        attempts=3 if task_status == "failed" else 1,
        max_attempts=3,
        lease_token="agtc_api" if task_status == "running" else None,
        lease_expires_at=now if task_status == "running" else None,
        heartbeat_at=now if task_status == "running" else None,
        error_category="ConnectionError" if task_status == "failed" else None,
        created_at=now,
        updated_at=now,
    )
    session.add_all([runtime_session, task])
    session.commit()
    return runtime_session.session_id


def _seed_timeline(session: Session, session_id: str) -> None:
    now = datetime(2026, 7, 28, 8, 1, tzinfo=timezone.utc)
    session.add_all(
        [
            AgentEvent(
                event_id="agevt_second",
                session_id=session_id,
                sequence=2,
                event_type="diagnosis.completed",
                producer="diagnosis",
                payload={"summary": "分析完成"},
                correlation_id="corr_api",
                causation_id="agevt_first",
                created_at=now,
            ),
            AgentEvent(
                event_id="agevt_first",
                session_id=session_id,
                sequence=1,
                event_type="diagnosis.started",
                producer="supervisor",
                payload={"summary": "开始分析", "token_count": 7},
                correlation_id="corr_api",
                created_at=now,
            ),
            AgentStep(
                step_id="agstep_api",
                session_id=session_id,
                task_id="agtask_api",
                agent_type="diagnosis",
                status="succeeded",
                input_summary={"incident_ref": "inc_api"},
                decision={"summary": "检查数据库端口"},
                output_summary={"summary": "连接被拒绝"},
                model_workload="standard",
                started_at=now,
                ended_at=now,
                created_at=now,
            ),
            AgentToolCall(
                tool_call_id="agtc_tool_api",
                step_id="agstep_api",
                tool_name="tcp_probe",
                tool_version="v1",
                risk_level="R0",
                input_hash="a" * 64,
                output_summary={"summary": "端口关闭"},
                status="succeeded",
                duration_ms=12,
                created_at=now,
            ),
        ]
    )
    session.commit()
    unsafe_summary = {
        "raw_output": f"Authorization: Basic must-not-leak {'x' * 5000}",
        "api_key": "must-not-leak",
        "raw_prompt": "must-not-leak",
        "instruction": "must-not-leak",
    }
    session.execute(
        text("UPDATE agent_tool_calls SET output_summary = :payload WHERE tool_call_id = 'agtc_tool_api'"),
        {"payload": json.dumps(unsafe_summary)},
    )
    session.execute(
        text("UPDATE agent_events SET payload = :payload WHERE event_id = 'agevt_second'"),
        {"payload": json.dumps({"summary": "分析完成", "authorization": "must-not-leak"})},
    )
    session.commit()


def test_runtime_api_requires_login(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        response = client.get("/api/agent/runtime/status")
        assert response.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_operator_can_inspect_runtime_status_sessions_and_timeline(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        with session_factory() as session:
            session_id = _seed_runtime(session)
            _seed_timeline(session, session_id)
        _login(client, "operator")

        status_response = client.get("/api/agent/runtime/status")
        assert status_response.status_code == 200
        assert status_response.json()["runtime_mode"] == "shadow"
        assert status_response.json()["session_counts"] == {"running": 1}
        assert status_response.json()["task_counts"] == {"running": 1}

        list_response = client.get("/api/agent/sessions")
        assert list_response.status_code == 200
        assert list_response.json()["total"] == 1
        assert list_response.json()["items"][0]["session_id"] == session_id

        detail_response = client.get(f"/api/agent/sessions/{session_id}")
        assert detail_response.status_code == 200
        assert detail_response.json()["goal"] == "处理数据库连接异常"
        assert detail_response.json()["tasks"][0]["task_id"] == "agtask_api"
        assert "lease_token" not in detail_response.text
        assert "idempotency_key" not in detail_response.text
        assert "must-not-leak" not in detail_response.text

        timeline_response = client.get(f"/api/agent/sessions/{session_id}/timeline")
        assert timeline_response.status_code == 200
        timeline = timeline_response.json()
        assert [item["sequence"] for item in timeline["events"]] == [1, 2]
        assert timeline["events"][0]["payload"]["token_count"] == 7
        assert "authorization" not in timeline_response.text
        assert "must-not-leak" not in timeline_response.text
        output = timeline["steps"][0]["tool_calls"][0]["output_summary"]["raw_output"]
        assert len(output) < 1200
        assert output.endswith("...[已截断]")
        assert "instruction" not in timeline["steps"][0]["tool_calls"][0]["output_summary"]
    finally:
        app.dependency_overrides.clear()


def test_operator_cannot_cancel_or_retry_runtime_session(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        with session_factory() as session:
            session_id = _seed_runtime(session)
        _login(client, "operator")

        assert client.post(f"/api/agent/sessions/{session_id}/cancel").status_code == 403
        assert client.post(f"/api/agent/sessions/{session_id}/retry").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_admin_can_cancel_session_and_revoke_running_task_lease(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        with session_factory() as session:
            session_id = _seed_runtime(session)
        _login(client, "admin")

        response = client.post(f"/api/agent/sessions/{session_id}/cancel")

        assert response.status_code == 200
        assert response.json()["status"] == "cancelled"
        with session_factory() as session:
            runtime_session = session.get(AgentSession, session_id)
            task = session.get(AgentTask, "agtask_api")
            assert runtime_session is not None
            assert runtime_session.status == "cancelled"
            assert task is not None
            assert task.status == "cancelled"
            assert task.lease_token is None
            assert task.lease_expires_at is None
            audit = session.scalar(
                select(SystemAuditLog).where(SystemAuditLog.event_type == "agent_session_cancelled")
            )
            assert audit is not None
            assert audit.object_id == session_id
    finally:
        app.dependency_overrides.clear()


def test_admin_can_retry_failed_session_but_not_completed_session(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        with session_factory() as session:
            session_id = _seed_runtime(session, status="failed", task_status="failed")
        _login(client, "admin")

        response = client.post(f"/api/agent/sessions/{session_id}/retry")

        assert response.status_code == 200
        assert response.json()["status"] == "waiting_retry"
        with session_factory() as session:
            task = session.scalar(select(AgentTask).where(AgentTask.session_id == session_id))
            assert task is not None
            assert task.status == "queued"
            assert task.attempts == 0
            assert task.next_attempt_at is not None
            assert task.error_category is None

        with session_factory() as session:
            runtime_session = session.get(AgentSession, session_id)
            assert runtime_session is not None
            runtime_session.status = "completed"
            session.commit()
        denied = client.post(f"/api/agent/sessions/{session_id}/retry")
        assert denied.status_code == 409
        assert denied.json()["detail"] == "已完成的 Agent 会话不能重试"
    finally:
        app.dependency_overrides.clear()


def test_runtime_session_endpoints_return_404_for_unknown_session(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        _login(client, "admin")

        for method, path in (
            ("get", "/api/agent/sessions/ags_missing"),
            ("get", "/api/agent/sessions/ags_missing/timeline"),
            ("post", "/api/agent/sessions/ags_missing/cancel"),
            ("post", "/api/agent/sessions/ags_missing/retry"),
        ):
            response = getattr(client, method)(path)
            assert response.status_code == 404
            assert response.json()["detail"] == "Agent 会话不存在"
    finally:
        app.dependency_overrides.clear()


def test_cancel_rolls_back_when_audit_recording_fails(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        with session_factory() as session:
            session_id = _seed_runtime(session)
        _login(client, "admin")

        def fail_audit(*args, **kwargs):
            raise RuntimeError("audit unavailable")

        monkeypatch.setattr("center.backend.app.agents.api.record_audit", fail_audit)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            client.post(f"/api/agent/sessions/{session_id}/cancel")

        with session_factory() as session:
            runtime_session = session.get(AgentSession, session_id)
            task = session.get(AgentTask, "agtask_api")
            assert runtime_session is not None
            assert runtime_session.status == "running"
            assert task is not None
            assert task.status == "running"
            assert task.lease_token == "agtc_api"
    finally:
        app.dependency_overrides.clear()


def test_retry_rejects_task_claimed_during_transition(tmp_path) -> None:
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'agent-retry-race.db'}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    initialize_database(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    with session_factory() as session:
        session_id = _seed_runtime(session, status="failed", task_status="failed")

    race_injected = False

    def claim_task_before_session_update(conn, cursor, statement, parameters, context, executemany) -> None:
        nonlocal race_injected
        del conn, cursor, parameters, context, executemany
        if race_injected or not statement.lstrip().startswith("UPDATE agent_sessions"):
            return
        race_injected = True
        with session_factory() as competing_session:
            competing_session.execute(
                text(
                    "UPDATE agent_tasks SET status = 'running', lease_token = 'agtc_race' "
                    "WHERE task_id = 'agtask_api'"
                )
            )
            competing_session.commit()

    event.listen(engine, "before_cursor_execute", claim_task_before_session_update)
    try:
        with session_factory() as session:
            with pytest.raises(AgentSessionTransitionError, match="任务状态已变化"):
                AgentRuntimeRepository(session).retry_session(session_id)
    finally:
        event.remove(engine, "before_cursor_execute", claim_task_before_session_update)

    with session_factory() as session:
        runtime_session = session.get(AgentSession, session_id)
        task = session.get(AgentTask, "agtask_api")
        assert runtime_session is not None
        assert runtime_session.status == "failed"
        assert task is not None
        assert task.status == "running"
        assert task.lease_token == "agtc_race"


def test_retry_task_selection_locks_rows_on_postgresql() -> None:
    statement = _resettable_tasks_statement("ags_api", dialect_name="postgresql")

    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))

    assert "FOR UPDATE" in sql


def test_runtime_transitions_lock_session_before_tasks(monkeypatch) -> None:
    session_statement = agent_repository._transition_session_statement
    task_statement = agent_repository._resettable_tasks_statement
    calls: list[str] = []

    def record_session_statement(*args, **kwargs):
        calls.append("session")
        return session_statement(*args, **kwargs)

    def record_task_statement(*args, **kwargs):
        calls.append("tasks")
        return task_statement(*args, **kwargs)

    monkeypatch.setattr(agent_repository, "_transition_session_statement", record_session_statement)
    monkeypatch.setattr(agent_repository, "_resettable_tasks_statement", record_task_statement)
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    with session_factory() as session:
        session_id = _seed_runtime(session, status="failed", task_status="failed")
        AgentRuntimeRepository(session).retry_session(session_id)
        session.rollback()

    assert calls[:2] == ["session", "tasks"]


def test_transition_session_selection_locks_row_on_postgresql() -> None:
    statement = agent_repository._transition_session_statement("ags_api", dialect_name="postgresql")

    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))

    assert "FROM agent_sessions" in sql
    assert "FOR UPDATE" in sql


def test_transition_conflict_is_returned_as_http_409(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        with session_factory() as session:
            session_id = _seed_runtime(session, status="failed", task_status="failed")
        _login(client, "admin")

        def fail_retry(self, requested_session_id: str):
            del self, requested_session_id
            raise AgentSessionTransitionError("Agent 会话状态已变化，请刷新后重试")

        monkeypatch.setattr(AgentRuntimeRepository, "retry_session", fail_retry)
        response = client.post(f"/api/agent/sessions/{session_id}/retry")

        assert response.status_code == 409
        assert response.json()["detail"] == "Agent 会话状态已变化，请刷新后重试"
    finally:
        app.dependency_overrides.clear()
