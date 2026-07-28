from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import AgentEvent, AgentSession, AgentStep, AgentTask, AgentToolCall


def _client(monkeypatch) -> tuple[TestClient, object]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    monkeypatch.setenv("SMARTOPS_AUTH_DISABLED", "0")
    monkeypatch.setenv("SMARTOPS_AGENT_RUNTIME_MODE", "shadow")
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
        "raw_output": f"Bearer must-not-leak {'x' * 5000}",
        "api_key": "must-not-leak",
        "raw_prompt": "must-not-leak",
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
