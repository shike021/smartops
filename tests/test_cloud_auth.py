from __future__ import annotations

from collections.abc import Iterator

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from cloud.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from cloud.backend.app.main import app


def _client(monkeypatch) -> tuple[TestClient, object]:
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    monkeypatch.setenv("SMARTOPS_AUTH_DISABLED", "0")
    monkeypatch.setenv("SMARTOPS_CLOUD_ADMIN_USERNAME", "cloud-admin")
    monkeypatch.setenv("SMARTOPS_CLOUD_ADMIN_PASSWORD", "Cloud-Admin-2026!")
    app.dependency_overrides[get_session] = override_session
    return TestClient(app), session_factory


def test_cloud_management_api_requires_internal_admin(monkeypatch) -> None:
    client, _ = _client(monkeypatch)
    try:
        response = client.get("/api/cloud/dashboard")
        assert response.status_code == 401
        assert response.json()["detail"] == "请先登录 SmartOps 云授权后台"

        machine_endpoint = client.post(
            "/api/cloud/installations/activate",
            json={
                "license_key": "missing",
                "machine_fingerprint_hash": "fp",
                "center_version": "0.1.0",
                "asset_count": 0,
            },
        )
        assert machine_endpoint.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_cloud_admin_login_manage_and_logout(monkeypatch) -> None:
    client, session_factory = _client(monkeypatch)
    try:
        assert client.post(
            "/api/auth/login",
            json={"username": "cloud-admin", "password": "wrong"},
        ).status_code == 401
        logged_in = client.post(
            "/api/auth/login",
            json={"username": "cloud-admin", "password": "Cloud-Admin-2026!"},
        )
        assert logged_in.status_code == 200
        assert logged_in.json() == {
            "username": "cloud-admin",
            "role": "cloud_admin",
            "role_label": "内部管理员",
        }
        assert client.cookies.get("smartops_cloud_session")
        assert client.get("/api/cloud/dashboard").status_code == 200

        with session_factory() as session:
            password_hash = session.execute(text("SELECT password_hash FROM cloud_admin_users")).scalar_one()
            assert password_hash.startswith("$argon2id$")

        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/cloud/dashboard").status_code == 401
    finally:
        app.dependency_overrides.clear()
