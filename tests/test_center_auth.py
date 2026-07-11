from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import User


def _client(monkeypatch) -> tuple[TestClient, object]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    monkeypatch.setenv("SMARTOPS_AUTH_DISABLED", "0")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_PASSWORD", "Center-Admin-2026!")
    monkeypatch.setenv("SMARTOPS_CENTER_AUDITOR_USERNAME", "audit")
    monkeypatch.setenv("SMARTOPS_CENTER_AUDITOR_PASSWORD", "Center-Audit-2026!")
    app.dependency_overrides[get_session] = override_session
    return TestClient(app), session_factory


def test_center_management_api_requires_login(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        response = client.get("/api/dashboard")
        assert response.status_code == 401
        assert response.json()["detail"] == "请先登录 SmartOps 本地中心"
    finally:
        app.dependency_overrides.clear()


def test_center_admin_login_logout_and_argon2_password(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        denied = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
        assert denied.status_code == 401

        logged_in = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "Center-Admin-2026!"},
        )
        assert logged_in.status_code == 200
        assert logged_in.json() == {
            "username": "admin",
            "role": "system_admin",
            "role_label": "系统管理员",
        }
        assert client.cookies.get("smartops_center_session")
        assert client.get("/api/dashboard").status_code == 200

        with session_factory() as session:
            user = session.scalar(select(User).where(User.username == "admin"))
            assert user is not None
            assert user.password_hash.startswith("$argon2id$")

        logged_out = client.post("/api/auth/logout")
        assert logged_out.status_code == 200
        assert client.get("/api/dashboard").status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_center_auditor_can_read_but_cannot_write(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        logged_in = client.post(
            "/api/auth/login",
            json={"username": "audit", "password": "Center-Audit-2026!"},
        )
        assert logged_in.status_code == 200
        assert logged_in.json()["role"] == "readonly_auditor"
        assert client.get("/api/assets").status_code == 200

        denied = client.post(
            "/api/credentials",
            json={"name": "blocked", "username": "root", "auth_type": "password", "secret_ref": "secret"},
        )
        assert denied.status_code == 403
        assert denied.json()["detail"] == "当前账号为只读审计员，无权执行此操作"
    finally:
        app.dependency_overrides.clear()


def test_center_expired_session_is_rejected(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        assert client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "Center-Admin-2026!"},
        ).status_code == 200
        with session_factory() as session:
            session.execute(
                text("UPDATE auth_sessions SET expires_at = :expired"),
                {"expired": datetime.utcnow() - timedelta(minutes=1)},
            )
            session.commit()
        assert client.get("/api/dashboard").status_code == 401
    finally:
        app.dependency_overrides.clear()
