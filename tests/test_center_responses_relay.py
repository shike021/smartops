from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from aiops_common.license import LicenseClaims, sign_license_token
from center.backend.app import main as center_main
from center.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from center.backend.app.main import app
from center.backend.app.services.licenses import LicenseStatusRepository
from center.backend.app.services.responses_relay import ResponsesRelayUpstream
from center.backend.app.state import CLOUD_SIGNING_SECRET, state


ENCRYPTION_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"


class CapturingRelayTransport:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def open(self, url, headers, payload, timeout):
        self.calls.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
        return ResponsesRelayUpstream(
            status_code=200,
            headers={"content-type": "text/event-stream"},
            chunks=iter([b'event: response.completed\ndata: {"type":"response.completed"}\n\n']),
        )


def _configured_client(monkeypatch):
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)
    monkeypatch.setenv("SMARTOPS_CENTER_ENCRYPTION_KEY", ENCRYPTION_KEY)
    monkeypatch.setenv("SMARTOPS_CLOUD_URL", "https://ops-cs.example")
    claims = LicenseClaims(
        license_id="lic_relay",
        customer_id="customer_relay",
        partner_id="partner_relay",
        installation_id="installation_relay",
        max_assets=10,
        enabled_features=["ai_analysis"],
        allowed_modes=["active"],
        issued_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
        grace_period_days=3,
    )
    token = sign_license_token(claims, CLOUD_SIGNING_SECRET)
    with session_factory() as session:
        LicenseStatusRepository(session).upsert(
            claims,
            "active",
            datetime.now(timezone.utc),
            signed_license_token=token,
        )

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    transport = CapturingRelayTransport()
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[center_main.get_responses_relay_transport] = lambda: transport
    state.license_claims = None
    state.last_heartbeat_at = None
    return TestClient(app), token, transport


def test_center_responses_relay_validates_persisted_installation_token_and_streams(monkeypatch) -> None:
    client, token, transport = _configured_client(monkeypatch)
    try:
        with client.stream(
            "POST",
            "/api/internal/codex-cloud/v1/responses",
            headers={"Authorization": f"Bearer {token}", "X-Request-ID": "relay_req_001"},
            json={"model": "center-managed", "stream": True, "input": "safe task context"},
        ) as response:
            body = b"".join(response.iter_bytes()).decode()

        assert response.status_code == 200, body
        assert "response.completed" in body
        assert len(transport.calls) == 1
        assert transport.calls[0]["url"] == "https://ops-cs.example/v1/responses"
        assert transport.calls[0]["headers"]["Authorization"] == f"Bearer {token}"
        assert transport.calls[0]["headers"]["X-Request-ID"] == "relay_req_001"
        assert transport.calls[0]["payload"]["input"] == "safe task context"
    finally:
        app.dependency_overrides.clear()


def test_center_responses_relay_rejects_unpersisted_token(monkeypatch) -> None:
    client, _token, transport = _configured_client(monkeypatch)
    try:
        response = client.post(
            "/api/internal/codex-cloud/v1/responses",
            headers={"Authorization": "Bearer invalid"},
            json={"model": "center-managed", "input": "safe task context"},
        )
        assert response.status_code == 401
        assert transport.calls == []
    finally:
        app.dependency_overrides.clear()
