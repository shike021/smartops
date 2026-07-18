from __future__ import annotations

from collections.abc import Iterator

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.models import SystemAuditLog, User


ADMIN_PASSWORD = "Center-Admin-2026!"
OPERATOR_PASSWORD = "Center-Operator-2026!"


def _client(monkeypatch) -> tuple[TestClient, object]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    monkeypatch.setenv("SMARTOPS_AUTH_DISABLED", "0")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("SMARTOPS_CENTER_ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setenv("SMARTOPS_CENTER_OPERATOR_USERNAME", "operator")
    monkeypatch.setenv("SMARTOPS_CENTER_OPERATOR_PASSWORD", OPERATOR_PASSWORD)
    app.dependency_overrides[get_session] = override_session
    return TestClient(app), session_factory


def _login(client: TestClient, username: str = "admin", password: str = ADMIN_PASSWORD) -> None:
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


def test_admin_lists_bootstrap_users_without_secret_fields(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        _login(client)
        response = client.get("/api/users")

        assert response.status_code == 200
        users = response.json()["items"]
        assert [item["username"] for item in users] == ["admin", "operator"]
        assert users[0]["role_label"] == "系统管理员"
        assert users[0]["is_builtin"] is True
        assert users[0]["is_current"] is True
        assert all("password" not in key and "hash" not in key for item in users for key in item)
    finally:
        app.dependency_overrides.clear()


def test_admin_can_create_database_user_and_new_user_can_login(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        _login(client)
        created = client.post(
            "/api/users",
            json={"username": "reviewer", "password": "Reviewer-2026!", "role": "operations_user"},
        )
        assert created.status_code == 201
        assert created.json()["username"] == "reviewer"
        assert created.json()["is_builtin"] is False

        reviewer = TestClient(app)
        _login(reviewer, "reviewer", "Reviewer-2026!")
        assert reviewer.get("/api/users").status_code == 403
        denied = reviewer.post(
            "/api/users",
            json={"username": "blocked", "password": "Blocked-2026!", "role": "operations_user"},
        )
        assert denied.status_code == 403

        with session_factory() as session:
            user = session.scalar(select(User).where(User.username == "reviewer"))
            assert user is not None
            assert user.password_hash.startswith("$argon2id$")
    finally:
        app.dependency_overrides.clear()


def test_removed_readonly_role_cannot_be_assigned(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        _login(client)
        response = client.post(
            "/api/users",
            json={"username": "legacy-role", "password": "Legacy-Role-2026!", "role": "readonly_auditor"},
        )
        assert response.status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_password_reset_revokes_sessions_and_never_audits_password(monkeypatch) -> None:
    admin, session_factory = _client(monkeypatch)
    try:
        _login(admin)
        created = admin.post(
            "/api/users",
            json={"username": "admin-two", "password": "Operator-2026!", "role": "system_admin"},
        ).json()

        operator = TestClient(app)
        _login(operator, "admin-two", "Operator-2026!")
        reset = admin.post(
            f"/api/users/{created['id']}/reset-password",
            json={"password": "Operator-New-2026!"},
        )
        assert reset.status_code == 200
        assert operator.get("/api/dashboard").status_code == 401
        assert operator.post(
            "/api/auth/login", json={"username": "admin-two", "password": "Operator-2026!"}
        ).status_code == 401
        _login(operator, "admin-two", "Operator-New-2026!")

        with session_factory() as session:
            audit = session.scalar(
                select(SystemAuditLog).where(SystemAuditLog.event_type == "user_password_reset")
            )
            assert audit is not None
            assert "Operator-New-2026!" not in str(audit.payload)
            assert "Operator-New-2026!" not in str(audit.summary)
    finally:
        app.dependency_overrides.clear()


def test_user_role_and_active_changes_take_effect_immediately(monkeypatch) -> None:
    admin, _ = _client(monkeypatch)
    try:
        _login(admin)
        created = admin.post(
            "/api/users",
            json={"username": "secondary", "password": "Secondary-2026!", "role": "system_admin"},
        ).json()

        secondary = TestClient(app)
        _login(secondary, "secondary", "Secondary-2026!")
        changed = admin.patch(
            f"/api/users/{created['id']}",
            json={"role": "operations_user"},
        )
        assert changed.status_code == 200
        assert changed.json()["role"] == "operations_user"
        assert secondary.get("/api/dashboard").status_code == 401

        _login(secondary, "secondary", "Secondary-2026!")
        assert secondary.post(
            "/api/users",
            json={"username": "blocked", "password": "Blocked-2026!", "role": "operations_user"},
        ).status_code == 403

        disabled = admin.patch(f"/api/users/{created['id']}", json={"is_active": False})
        assert disabled.status_code == 200
        assert disabled.json()["is_active"] is False
        assert secondary.get("/api/users").status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_protects_current_builtin_and_last_active_admin(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        _login(client)
        users = client.get("/api/users").json()["items"]
        admin = next(item for item in users if item["username"] == "admin")
        operator = next(item for item in users if item["username"] == "operator")

        assert client.patch(f"/api/users/{admin['id']}", json={"role": "operations_user"}).status_code == 409
        assert client.patch(f"/api/users/{admin['id']}", json={"is_active": False}).status_code == 409
        assert client.delete(f"/api/users/{admin['id']}").status_code == 409
        assert client.delete(f"/api/users/{operator['id']}").status_code == 409

        with session_factory() as session:
            assert session.scalar(select(User).where(User.username == "admin")) is not None
            assert session.scalar(select(User).where(User.username == "operator")) is not None
    finally:
        app.dependency_overrides.clear()


def test_admin_can_delete_ordinary_user(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        _login(client)
        created = client.post(
            "/api/users",
            json={"username": "temporary", "password": "Temporary-2026!", "role": "operations_user"},
        ).json()

        response = client.delete(f"/api/users/{created['id']}")
        assert response.status_code == 204
        with session_factory() as session:
            assert session.scalar(select(User).where(User.username == "temporary")) is None
    finally:
        app.dependency_overrides.clear()


def test_environment_accounts_do_not_overwrite_database_after_bootstrap(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        _login(client)
        users = client.get("/api/users").json()["items"]
        operator = next(item for item in users if item["username"] == "operator")
        assert client.patch(f"/api/users/{operator['id']}", json={"is_active": False}).status_code == 200

        monkeypatch.setenv("SMARTOPS_CENTER_OPERATOR_PASSWORD", "Changed-In-Environment-2026!")
        attempted = TestClient(app).post(
            "/api/auth/login",
            json={"username": "operator", "password": "Changed-In-Environment-2026!"},
        )
        assert attempted.status_code == 401

        listed = client.get("/api/users").json()["items"]
        assert next(item for item in listed if item["username"] == "operator")["is_active"] is False
    finally:
        app.dependency_overrides.clear()


def test_legacy_auditor_environment_bootstraps_as_operations_user(monkeypatch) -> None:
    monkeypatch.delenv("SMARTOPS_CENTER_OPERATOR_USERNAME", raising=False)
    monkeypatch.delenv("SMARTOPS_CENTER_OPERATOR_PASSWORD", raising=False)
    monkeypatch.setenv("SMARTOPS_CENTER_AUDITOR_USERNAME", "legacy-audit")
    monkeypatch.setenv("SMARTOPS_CENTER_AUDITOR_PASSWORD", "Legacy-Audit-2026!")
    client, _ = _client(monkeypatch)
    try:
        monkeypatch.delenv("SMARTOPS_CENTER_OPERATOR_USERNAME", raising=False)
        monkeypatch.delenv("SMARTOPS_CENTER_OPERATOR_PASSWORD", raising=False)
        logged_in = client.post(
            "/api/auth/login",
            json={"username": "legacy-audit", "password": "Legacy-Audit-2026!"},
        )
        assert logged_in.status_code == 200
        assert logged_in.json()["role"] == "operations_user"
    finally:
        app.dependency_overrides.clear()
