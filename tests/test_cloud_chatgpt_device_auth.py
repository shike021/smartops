from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from cloud.backend.app import main as cloud_main
from cloud.backend.app.services import codex_app_server as codex_app_server_service
from cloud.backend.app.db.session import create_sqlite_memory_session_factory, get_session, initialize_database
from cloud.backend.app.main import app
from cloud.backend.app.models import AIModel, CloudAuditLog
from cloud.backend.app.services.ai_gateway import CloudAIProviderError, CodexAppServerCloudAIProvider
from cloud.backend.app.services.codex_app_server import CodexAppServerError, CodexAppServerRuntime


class FakeCodexRuntime:
    def __init__(self) -> None:
        self.state = "signed_out"
        self.calls: list[dict[str, Any]] = []

    def status(self) -> dict[str, object]:
        return {
            "status": self.state,
            "runtime_available": True,
            "plan_type": "plus" if self.state == "authenticated" else None,
            "restart_requires_login": True,
        }

    def start_device_login(self) -> dict[str, object]:
        self.state = "pending"
        return {
            **self.status(),
            "verification_url": "https://auth.openai.com/codex/device",
            "user_code": "SAFE-CODE",
        }

    def logout(self) -> dict[str, object]:
        self.state = "signed_out"
        return self.status()

    def list_models(self) -> list[dict[str, object]]:
        return [
            {
                "model_id": "gpt-5.6-terra",
                "display_name": "GPT-5.6 Terra",
                "description": "平衡能力与速度",
                "is_default": True,
                "default_reasoning_effort": "medium",
                "reasoning_efforts": [
                    {"value": "low", "label": "更快响应"},
                    {"value": "medium", "label": "平衡"},
                    {"value": "high", "label": "深入推理"},
                ],
                "default_service_tier": "fast",
                "service_tiers": [
                    {"value": "fast", "label": "快速", "description": "更低延迟"},
                ],
            }
        ]

    def analyze(
        self,
        *,
        model: str,
        context: dict[str, Any],
        workload: str,
        output_schema: dict[str, Any],
        instructions: str,
        timeout_seconds: int,
        reasoning_effort: str | None = None,
        service_tier: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, int | None]]:
        self.calls.append(
            {
                "model": model,
                "context": context,
                "workload": workload,
                "output_schema": output_schema,
                "instructions": instructions,
                "timeout_seconds": timeout_seconds,
                "reasoning_effort": reasoning_effort,
                "service_tier": service_tier,
            }
        )
        if context.get("provider_test"):
            return {"summary": "设备登录模型可用"}, {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}
        if "payload_json" in output_schema.get("properties", {}):
            decision = {
                "summary": "网页验证模型分析完成",
                "severity": "medium",
                "confidence": 0.8,
                "possible_causes": [],
                "evidence": [],
                "suggested_actions": [],
                "recommended_playbooks": [],
                "needs_action": False,
                "requested_observation": None,
            }
            return {"payload_json": json.dumps(decision, ensure_ascii=False)}, {
                "prompt_tokens": 11,
                "completion_tokens": 7,
                "total_tokens": 18,
            }
        return (
            {"summary": "网页验证模型分析完成", "severity": "medium", "confidence": 0.8},
            {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
        )


def _client(monkeypatch, runtime: FakeCodexRuntime):
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_codex_app_server_runtime] = lambda: runtime
    monkeypatch.delenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", raising=False)
    return TestClient(app), session_factory


def test_device_login_returns_only_browser_challenge_and_keeps_audit_safe(monkeypatch) -> None:
    runtime = FakeCodexRuntime()
    client, session_factory = _client(monkeypatch, runtime)
    try:
        started = client.post("/api/cloud/ai/chatgpt/device-login")
        assert started.status_code == 200, started.text
        assert started.json() == {
            "status": "pending",
            "runtime_available": True,
            "plan_type": None,
            "restart_requires_login": True,
            "verification_url": "https://auth.openai.com/codex/device",
            "user_code": "SAFE-CODE",
        }
        assert "login_id" not in started.text
        assert "token" not in started.text.lower()

        status = client.get("/api/cloud/ai/chatgpt/status")
        assert status.status_code == 200
        assert status.json()["status"] == "pending"

        with session_factory() as session:
            audit = session.scalar(
                select(CloudAuditLog).where(CloudAuditLog.event_type == "chatgpt_device_login_started")
            )
            assert audit is not None
            assert audit.payload == {"status": "pending"}
            assert "SAFE-CODE" not in str(audit.payload)
            assert "auth.openai.com" not in str(audit.payload)
    finally:
        app.dependency_overrides.clear()


def test_device_authenticated_model_needs_no_api_key_and_uses_codex_runtime(monkeypatch) -> None:
    runtime = FakeCodexRuntime()
    runtime.state = "authenticated"
    client, session_factory = _client(monkeypatch, runtime)
    try:
        created = client.post(
            "/api/cloud/ai/models",
            json={
                "provider_name": "OpenAI ChatGPT",
                "auth_type": "chatgpt_device_code",
                "adapter_type": "codex_app_server",
                "upstream_model_id": "gpt-5.6-terra",
                "display_name": "ChatGPT 事件分析模型",
                "reasoning_effort": "high",
                "service_tier": "fast",
                "capabilities": ["analysis"],
            },
        )
        assert created.status_code == 201, created.text
        model = created.json()
        assert model["auth_type"] == "chatgpt_device_code"
        assert model["adapter_type"] == "codex_app_server"
        assert model["endpoint"] == "codex://app-server"
        assert model["api_key_configured"] is False
        assert model["reasoning_effort"] == "high"
        assert model["service_tier"] == "fast"
        assert "token" not in created.text.lower()

        tested = client.post(f"/api/cloud/ai/models/{model['model_id']}/test")
        assert tested.status_code == 200, tested.text
        assert tested.json()["model"]["last_test_status"] == "healthy"
        assert runtime.calls[-1]["model"] == "gpt-5.6-terra"
        assert runtime.calls[-1]["context"] == {"provider_test": True}
        assert runtime.calls[-1]["reasoning_effort"] == "high"
        assert runtime.calls[-1]["service_tier"] == "fast"

        with session_factory() as session:
            stored = session.get(AIModel, model["model_id"])
            assert stored is not None
            assert stored.auth_type == "chatgpt_device_code"
            assert stored.encrypted_api_key == ""
    finally:
        app.dependency_overrides.clear()


def test_codex_provider_uses_compatible_json_envelope_and_keeps_strict_validation() -> None:
    class EnvelopeRuntime(FakeCodexRuntime):
        def analyze(self, **kwargs: Any) -> tuple[dict[str, Any], dict[str, int | None]]:
            self.calls.append(kwargs)
            decision = {
                "summary": "未提供真实证据，仅完成托管模型链路验收。",
                "severity": "low",
                "confidence": 0.1,
                "possible_causes": [],
                "evidence": [],
                "suggested_actions": [],
                "recommended_playbooks": [],
                "needs_action": False,
                "requested_observation": None,
            }
            return {"payload_json": json.dumps(decision, ensure_ascii=False)}, {
                "prompt_tokens": 11,
                "completion_tokens": 7,
                "total_tokens": 18,
            }

    runtime = EnvelopeRuntime()
    provider = CodexAppServerCloudAIProvider(runtime, "gpt-5.6-terra")

    result, usage = provider.analyze_with_usage(
        {"incident_id": "incident-envelope", "data_policy": "summary_only"},
        workload="incident_diagnosis",
        strict_validation=True,
    )

    assert runtime.calls[-1]["output_schema"] == {
        "type": "object",
        "properties": {"payload_json": {"type": "string"}},
        "required": ["payload_json"],
        "additionalProperties": False,
    }
    assert "payload_json" in runtime.calls[-1]["instructions"]
    assert '"additionalProperties":false' in runtime.calls[-1]["instructions"]
    assert '"requested_observation"' in runtime.calls[-1]["instructions"]
    assert '"incident_id"' not in runtime.calls[-1]["instructions"]
    assert result["summary"] == "未提供真实证据，仅完成托管模型链路验收。"
    assert result["requested_observation"] is None
    assert usage["total_tokens"] == 18


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"payload_json": "not-json"},
        {"payload_json": "[]"},
    ],
)
def test_codex_provider_rejects_invalid_compatibility_envelope(payload: dict[str, Any]) -> None:
    class InvalidEnvelopeRuntime(FakeCodexRuntime):
        def analyze(self, **kwargs: Any) -> tuple[dict[str, Any], dict[str, int | None]]:
            self.calls.append(kwargs)
            return payload, {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}

    provider = CodexAppServerCloudAIProvider(InvalidEnvelopeRuntime(), "gpt-5.6-terra")

    with pytest.raises(CloudAIProviderError) as captured:
        provider.analyze_with_usage(
            {"incident_id": "incident-invalid-envelope"},
            workload="incident_diagnosis",
            strict_validation=True,
        )

    assert captured.value.detail == "managed AI structured response envelope invalid"
    assert captured.value.category == "upstream_response_invalid"
    assert captured.value.retryable is False


def test_codex_provider_retries_one_invalid_structured_response_and_counts_usage() -> None:
    class RetryRuntime(FakeCodexRuntime):
        def analyze(self, **kwargs: Any) -> tuple[dict[str, Any], dict[str, int | None]]:
            self.calls.append(kwargs)
            if len(self.calls) == 1:
                return {"payload_json": "not-json"}, {
                    "prompt_tokens": 3,
                    "completion_tokens": 2,
                    "total_tokens": 5,
                }
            decision = {
                "summary": "重试后返回有效结构",
                "severity": "medium",
                "confidence": 0.8,
                "possible_causes": [],
                "evidence": [],
                "suggested_actions": [],
                "recommended_playbooks": [],
                "needs_action": False,
                "requested_observation": None,
            }
            return {"payload_json": json.dumps(decision, ensure_ascii=False)}, {
                "prompt_tokens": 11,
                "completion_tokens": 7,
                "total_tokens": 18,
            }

    runtime = RetryRuntime()
    provider = CodexAppServerCloudAIProvider(runtime, "gpt-5.6-terra")

    result, usage = provider.analyze_with_usage(
        {"incident_id": "incident-retry"},
        workload="incident_diagnosis",
        strict_validation=True,
    )

    assert len(runtime.calls) == 2
    assert result["summary"] == "重试后返回有效结构"
    assert usage == {"prompt_tokens": 14, "completion_tokens": 9, "total_tokens": 23}


def test_device_model_allows_distinct_reasoning_and_service_tier_variants(monkeypatch) -> None:
    runtime = FakeCodexRuntime()
    runtime.state = "authenticated"
    client, _ = _client(monkeypatch, runtime)
    common = {
        "provider_name": "OpenAI ChatGPT",
        "auth_type": "chatgpt_device_code",
        "adapter_type": "codex_app_server",
        "upstream_model_id": "gpt-5.6-sol",
        "capabilities": ["analysis"],
    }
    try:
        high = client.post(
            "/api/cloud/ai/models",
            json={**common, "display_name": "GPT-5.6-Sol 高", "reasoning_effort": "high"},
        )
        maximum = client.post(
            "/api/cloud/ai/models",
            json={**common, "display_name": "GPT-5.6-Sol 最大", "reasoning_effort": "max"},
        )
        priority = client.post(
            "/api/cloud/ai/models",
            json={
                **common,
                "display_name": "GPT-5.6-Sol 最大优先",
                "reasoning_effort": "max",
                "service_tier": "priority",
            },
        )

        assert high.status_code == 201, high.text
        assert maximum.status_code == 201, maximum.text
        assert priority.status_code == 201, priority.text

        duplicate = client.post(
            "/api/cloud/ai/models",
            json={
                **common,
                "display_name": "重复配置",
                "reasoning_effort": "max",
                "service_tier": "priority",
            },
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["detail"] == "同一接口地址下，相同上游模型、推理强度和服务速度档位的配置已存在"

        update_collision = client.patch(
            f"/api/cloud/ai/models/{priority.json()['model_id']}",
            json={"reasoning_effort": "high", "service_tier": None},
        )
        assert update_collision.status_code == 409
        assert update_collision.json()["detail"] == "同一接口地址下，相同上游模型、推理强度和服务速度档位的配置已存在"
    finally:
        app.dependency_overrides.clear()


def test_authenticated_chatgpt_model_catalog_is_returned_without_runtime_secrets(monkeypatch) -> None:
    runtime = FakeCodexRuntime()
    runtime.state = "authenticated"
    client, _ = _client(monkeypatch, runtime)
    try:
        response = client.get("/api/cloud/ai/chatgpt/models")

        assert response.status_code == 200, response.text
        assert response.json() == {"items": runtime.list_models()}
        assert "token" not in response.text.lower()
        assert "credential" not in response.text.lower()
    finally:
        app.dependency_overrides.clear()


def test_codex_runtime_model_catalog_whitelists_supported_options(monkeypatch) -> None:
    runtime = CodexAppServerRuntime()
    monkeypatch.setattr(
        runtime,
        "status",
        lambda: {
            "status": "authenticated",
            "runtime_available": True,
            "plan_type": "plus",
            "restart_requires_login": True,
        },
    )
    responses = iter(
        [
            {
                "data": [
                    {
                        "id": "internal-model-id",
                        "model": "gpt-5.6-terra",
                        "displayName": "GPT-5.6 Terra",
                        "description": "平衡能力与速度",
                        "isDefault": True,
                        "hidden": False,
                        "defaultReasoningEffort": "medium",
                        "supportedReasoningEfforts": [
                            {"reasoningEffort": "low", "description": "更快响应"},
                            {"reasoningEffort": "medium", "description": "平衡"},
                        ],
                        "defaultServiceTier": "fast",
                        "serviceTiers": [
                            {"id": "fast", "name": "快速", "description": "更低延迟"},
                        ],
                        "accessToken": "must-not-leak",
                    }
                ],
                "nextCursor": None,
            }
        ]
    )

    def request(method: str, params: dict[str, object], *, timeout: int) -> dict[str, object]:
        assert method == "model/list"
        assert params == {"includeHidden": False, "limit": 100}
        assert timeout == 20
        return next(responses)

    monkeypatch.setattr(runtime, "_request", request)

    assert runtime.list_models() == [
        {
            "model_id": "gpt-5.6-terra",
            "display_name": "GPT-5.6 Terra",
            "description": "平衡能力与速度",
            "is_default": True,
            "default_reasoning_effort": "medium",
            "reasoning_efforts": [
                {"value": "low", "label": "更快响应"},
                {"value": "medium", "label": "平衡"},
            ],
            "default_service_tier": "fast",
            "service_tiers": [
                {"value": "fast", "label": "快速", "description": "更低延迟"},
            ],
        }
    ]


def test_codex_runtime_applies_reasoning_effort_and_service_tier_to_turn(monkeypatch, tmp_path: Path) -> None:
    runtime = CodexAppServerRuntime()
    monkeypatch.setenv("SMARTOPS_CLOUD_CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setattr(
        runtime,
        "status",
        lambda: {
            "status": "authenticated",
            "runtime_available": True,
            "plan_type": "plus",
            "restart_requires_login": True,
        },
    )
    captured_thread: dict[str, object] = {}
    captured_turn: dict[str, object] = {}

    def request(method: str, params: dict[str, object], *, timeout: int) -> dict[str, object]:
        assert timeout == 20
        if method == "thread/start":
            captured_thread.update(params)
            return {"thread": {"id": "thread-options"}}
        assert method == "turn/start"
        captured_turn.update(params)
        state = runtime._turn_state("turn-options")
        state.messages.append('{"summary":"ok"}')
        state.status = "completed"
        state.completed.set()
        return {"turn": {"id": "turn-options"}}

    monkeypatch.setattr(runtime, "_request", request)

    payload, _ = runtime.analyze(
        model="gpt-5.6-terra",
        context={"provider_test": True},
        workload="incident_diagnosis",
        output_schema={"type": "object"},
        instructions="只返回 JSON",
        timeout_seconds=5,
        reasoning_effort="high",
        service_tier="fast",
    )

    assert payload == {"summary": "ok"}
    assert "multiAgentMode" not in captured_thread
    assert captured_turn["effort"] == "high"
    assert captured_turn["serviceTier"] == "fast"


def test_codex_runtime_projects_protocol_errors_without_upstream_message(monkeypatch) -> None:
    runtime = CodexAppServerRuntime()
    logged: list[tuple[object, ...]] = []

    def write(payload: dict[str, object]) -> None:
        request_id = payload["id"]
        runtime._pending[request_id].put(
            {
                "id": request_id,
                "error": {
                    "code": -32600,
                    "message": "request contains sk-sensitive-upstream-message",
                },
            }
        )

    monkeypatch.setattr(runtime, "_ensure_started", lambda: None)
    monkeypatch.setattr(runtime, "_write", write)
    monkeypatch.setattr(
        codex_app_server_service.logger,
        "warning",
        lambda *values: logged.append(values),
    )

    with pytest.raises(CodexAppServerError) as captured:
        runtime._request("thread/start", {"model": "gpt-5.6-sol"}, timeout=1)

    assert captured.value.detail == "Codex App Server 协议不兼容"
    assert captured.value.category == "codex_protocol_error"
    assert logged == [
        (
            "Codex App Server request failed method=%s code=%s category=%s",
            "thread/start",
            -32600,
            "codex_protocol_error",
        )
    ]
    assert "sk-sensitive-upstream-message" not in str(logged)


def test_device_model_test_records_safe_codex_failure_category(monkeypatch) -> None:
    runtime = FakeCodexRuntime()
    runtime.state = "authenticated"

    def fail_analysis(**_kwargs):
        raise CodexAppServerError(
            "Codex App Server 协议不兼容",
            category="codex_protocol_error",
        )

    monkeypatch.setattr(runtime, "analyze", fail_analysis)
    client, session_factory = _client(monkeypatch, runtime)
    try:
        created = client.post(
            "/api/cloud/ai/models",
            json={
                "provider_name": "OpenAI ChatGPT",
                "auth_type": "chatgpt_device_code",
                "adapter_type": "codex_app_server",
                "upstream_model_id": "gpt-5.6-sol",
                "display_name": "ChatGPT 测试模型",
                "capabilities": ["analysis"],
            },
        )
        model_id = created.json()["model_id"]

        tested = client.post(f"/api/cloud/ai/models/{model_id}/test")

        assert tested.status_code == 502
        assert tested.json() == {"detail": "模型连通性测试失败"}
        with session_factory() as session:
            stored = session.get(AIModel, model_id)
            assert stored is not None
            assert stored.last_test_error_category == "codex_protocol_error"
    finally:
        app.dependency_overrides.clear()


def test_api_key_auth_still_requires_api_key(monkeypatch) -> None:
    client, _ = _client(monkeypatch, FakeCodexRuntime())
    try:
        response = client.post(
            "/api/cloud/ai/models",
            json={
                "provider_name": "OpenAI 兼容服务",
                "endpoint": "https://provider.example/v1",
                "upstream_model_id": "ops-model",
                "display_name": "运维模型",
            },
        )
        assert response.status_code == 422
        assert "API Key" in response.text
    finally:
        app.dependency_overrides.clear()


def test_center_managed_ai_contract_routes_through_device_authenticated_model(monkeypatch) -> None:
    runtime = FakeCodexRuntime()
    runtime.state = "authenticated"
    client, _ = _client(monkeypatch, runtime)
    try:
        model = client.post(
            "/api/cloud/ai/models",
            json={
                "provider_name": "OpenAI ChatGPT",
                "auth_type": "chatgpt_device_code",
                "adapter_type": "codex_app_server",
                "upstream_model_id": "gpt-5.6-terra",
                "display_name": "ChatGPT 事件分析模型",
            },
        ).json()
        assert client.post(f"/api/cloud/ai/models/{model['model_id']}/test").status_code == 200
        route = client.post("/api/cloud/ai/routes", json={"name": "ChatGPT 分析路由"}).json()
        assert client.put(
            f"/api/cloud/ai/routes/{route['route_id']}/targets",
            json={"targets": [{"model_id": model["model_id"], "priority": 1}]},
        ).status_code == 200
        license_record = client.post(
            "/api/cloud/licenses",
            json={
                "customer_id": "cust-device",
                "partner_id": "partner-device",
                "max_assets": 10,
                "enabled_features": ["ai_analysis"],
                "allowed_modes": ["playbook"],
                "expires_in_days": 30,
            },
        ).json()
        assert client.put(
            f"/api/cloud/licenses/{license_record['license_id']}/ai-routes",
            json={"route_ids": [route["route_id"]], "default_route_id": route["route_id"]},
        ).status_code == 200
        activated = client.post(
            "/api/cloud/installations/activate",
            json={
                "license_key": license_record["license_key"],
                "machine_fingerprint_hash": "device-center",
                "center_version": "0.1.0",
                "asset_count": 1,
            },
        ).json()

        analyzed = client.post(
            "/api/cloud/ai/analyze",
            headers={"Authorization": f"Bearer {activated['signed_license_token']}"},
            json={"context": {"incident_id": "inc-device", "raw_log_snippets": []}},
        )

        assert analyzed.status_code == 200, analyzed.text
        assert analyzed.json()["summary"] == "网页验证模型分析完成"
        assert runtime.calls[-1]["context"]["incident_id"] == "inc-device"
        assert runtime.calls[-1]["model"] == "gpt-5.6-terra"
    finally:
        app.dependency_overrides.clear()


def test_device_auth_migration_preserves_existing_models(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    database_url = f"sqlite+pysqlite:///{tmp_path / 'device-auth.db'}"
    config = Config(str(root / "cloud/backend/alembic.ini"))
    config.set_main_option("script_location", str(root / "cloud/backend/alembic"))
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "a4f8c1d6e9b2")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO ai_models "
                "(model_id, provider_name, endpoint, encrypted_api_key, adapter_type, upstream_model_id, "
                "display_name, capabilities, enabled, is_global_default, created_at, updated_at, "
                "last_test_status, consecutive_retryable_failures, structured_output_mode) "
                "VALUES ('existing', '兼容服务', 'https://provider.example/v1', 'encrypted', "
                "'openai_compatible', 'ops', '原有模型', '[]', 1, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, "
                "'unknown', 0, 'json_object')"
            )
        )

    command.upgrade(config, "head")

    assert any(column["name"] == "auth_type" for column in inspect(engine).get_columns("ai_models"))
    assert any(column["name"] == "reasoning_effort" for column in inspect(engine).get_columns("ai_models"))
    assert any(column["name"] == "service_tier" for column in inspect(engine).get_columns("ai_models"))
    with engine.connect() as connection:
        assert connection.execute(text("SELECT auth_type FROM ai_models WHERE model_id = 'existing'" )).scalar_one() == "api_key"
        assert connection.execute(text("SELECT reasoning_effort FROM ai_models WHERE model_id = 'existing'" )).scalar_one() is None
        assert connection.execute(text("SELECT service_tier FROM ai_models WHERE model_id = 'existing'" )).scalar_one() is None


def test_cloud_ui_and_container_restore_device_login_without_persistent_credentials() -> None:
    root = Path(__file__).resolve().parents[1]
    ui = (root / "cloud/frontend/src/ModelManagement.tsx").read_text()
    dockerfile = (root / "cloud/backend/Dockerfile").read_text()
    cloud_composes = [
        (root / "deploy/docker-compose/docker-compose.cloud.yaml").read_text(),
        (root / "deploy/docker-compose/docker-compose.yaml").read_text(),
    ]

    assert "测试兼容模式" in ui
    assert "ChatGPT 网页验证（设备码）" in ui
    assert "/api/cloud/ai/chatgpt/device-login" in ui
    assert "/api/cloud/ai/chatgpt/status" in ui
    assert "/api/cloud/ai/chatgpt/models" in ui
    assert "推理强度" in ui
    assert "服务速度档位" in ui
    assert "refreshOnFailure: true" in ui
    assert "Codex 协议不兼容" in ui
    assert "const [testingModelId, setTestingModelId] = useState<string | null>(null);" in ui
    assert "setTestingModelId(model.model_id);" in ui
    assert "loading={testingModelId === row.model_id}" in ui
    assert "working && testingModelId !== row.model_id" in ui
    assert "loading={working} disabled={!row.enabled}" not in ui
    assert "@openai/codex@0.150.1" in dockerfile
    for cloud_compose in cloud_composes:
        assert "SMARTOPS_CLOUD_CODEX_HOME" in cloud_compose
        assert "SMARTOPS_CODEX_BINARY" in cloud_compose
        assert "/run/smartops-codex" in cloud_compose
        assert "tmpfs:" in cloud_compose
        assert "shutil.which('codex')" in cloud_compose
