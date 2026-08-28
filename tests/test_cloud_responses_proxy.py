from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud.backend.app import main as cloud_main
from cloud.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from cloud.backend.app.main import app
from cloud.backend.app.models import AIUsageRecord, CloudAuditLog
from cloud.backend.app.services.responses_proxy import ResponsesProxyUpstream


ENCRYPTION_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"


class CapturingResponsesTransport:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def open(self, url, headers, payload, timeout):
        self.calls.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
        completed = {
            "type": "response.completed",
            "response": {
                "id": "resp_cloud_proxy",
                "usage": {"input_tokens": 12, "output_tokens": 5, "total_tokens": 17},
            },
        }
        chunks = [
            b'event: response.created\ndata: {"type":"response.created","response":{"id":"resp_cloud_proxy"}}\n\n',
            f"event: response.completed\ndata: {json.dumps(completed)}\n\n".encode(),
        ]
        return ResponsesProxyUpstream(status_code=200, headers={"content-type": "text/event-stream"}, chunks=iter(chunks))


def _client(monkeypatch):
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def model_test_transport(_url, _headers, _payload, _timeout):
        return {"summary": "测试成功", "severity": "low", "confidence": 0.9}

    responses_transport = CapturingResponsesTransport()
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: model_test_transport
    app.dependency_overrides[cloud_main.get_responses_proxy_transport] = lambda: responses_transport
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", ENCRYPTION_KEY)
    return TestClient(app), session_factory, responses_transport


def _licensed_token(client: TestClient) -> tuple[str, str]:
    model = client.post(
        "/api/cloud/ai/models",
        json={
            "provider_name": "OpenAI",
            "endpoint": "https://provider.example/v1",
            "api_key": "sk-provider-secret",
            "upstream_model_id": "gpt-upstream",
            "display_name": "托管模型",
        },
    ).json()
    assert client.post(f"/api/cloud/ai/models/{model['model_id']}/test").status_code == 200
    license_record = client.post(
        "/api/cloud/licenses",
        json={
            "customer_id": "cust-proxy",
            "partner_id": "partner-proxy",
            "max_assets": 10,
            "enabled_features": ["ai_analysis"],
            "allowed_modes": ["active"],
            "expires_in_days": 30,
        },
    ).json()
    assert client.put(
        f"/api/cloud/licenses/{license_record['license_id']}/models",
        json={"model_ids": [model["model_id"]], "default_model_id": model["model_id"]},
    ).status_code == 200
    activation = client.post(
        "/api/cloud/installations/activate",
        json={
            "license_key": license_record["license_key"],
            "machine_fingerprint_hash": "responses-proxy-fingerprint",
            "center_version": "0.1.0",
            "asset_count": 1,
        },
    ).json()
    return activation["signed_license_token"], license_record["license_id"]


def test_responses_proxy_injects_authorized_model_and_streams_without_persisting_prompt_or_key(monkeypatch) -> None:
    client, session_factory, transport = _client(monkeypatch)
    prompt = "检查资产 asset_000001 的磁盘使用量"
    try:
        token, license_id = _licensed_token(client)
        with client.stream(
            "POST",
            "/v1/responses",
            headers={"Authorization": f"Bearer {token}", "X-Request-ID": "resp_req_001"},
            json={"model": "center-managed", "stream": True, "input": prompt},
        ) as response:
            body = b"".join(response.iter_bytes()).decode()

        assert response.status_code == 200, body
        assert "response.completed" in body
        assert len(transport.calls) == 1
        call = transport.calls[0]
        assert call["url"] == "https://provider.example/v1/responses"
        assert call["headers"]["Authorization"] == "Bearer sk-provider-secret"
        assert call["payload"]["model"] == "gpt-upstream"
        assert call["payload"]["input"] == prompt

        with session_factory() as session:
            usage = session.scalar(select(AIUsageRecord).where(AIUsageRecord.request_id == "resp_req_001"))
            audit = session.scalar(select(CloudAuditLog).where(CloudAuditLog.event_type == "responses_proxy_requested"))
            assert usage is not None
            assert usage.license_id == license_id
            assert usage.workload == "codex_responses"
            assert usage.result == "success"
            assert usage.total_tokens == 17
            persisted = f"{usage.__dict__} {audit.payload if audit else {}}"
            assert prompt not in persisted
            assert "sk-provider-secret" not in persisted
            assert "provider.example" not in persisted
    finally:
        app.dependency_overrides.clear()


def test_responses_proxy_requires_installation_bearer_token(monkeypatch) -> None:
    client, _, transport = _client(monkeypatch)
    try:
        response = client.post("/v1/responses", json={"model": "center-managed", "input": "hello"})
        assert response.status_code == 401
        assert transport.calls == []
    finally:
        app.dependency_overrides.clear()


def test_cloud_frontend_streams_v1_responses_to_cloud_backend_without_buffering() -> None:
    config = (Path(__file__).resolve().parents[1] / "cloud/frontend/nginx.conf").read_text()
    assert "location /v1/" in config
    assert "proxy_buffering off" in config
    assert "proxy_request_buffering off" in config
