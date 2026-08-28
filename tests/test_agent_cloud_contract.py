from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from aiops_common.agent_contracts import AgentModelResponse, DiagnosisResult, ExecutionTaskPlan
from center.backend.app.agents.model_client import ManagedAgentModelClient
from cloud.backend.app import main as cloud_main
from cloud.backend.app.db.session import (
    create_sqlite_memory_session_factory,
    get_session,
    initialize_database,
)
from cloud.backend.app.main import app


ENCRYPTION_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"


def _diagnosis_decision(summary: str = "Nginx 配置存在异常") -> dict[str, Any]:
    return {
        "summary": summary,
        "severity": "high",
        "confidence": 0.9,
        "possible_causes": [
            {"category": "configuration", "summary": "Nginx 配置检测失败", "confidence": 0.85}
        ],
        "evidence": [
            {"evidence_id": "evt_contract", "summary": "nginx -t 返回失败"}
        ],
        "suggested_actions": [
            {"kind": "review", "summary": "检查 Nginx 配置", "reason": "配置检测未通过"}
        ],
        "recommended_playbooks": [],
        "needs_action": True,
    }


def _cloud_client(monkeypatch, *, invalid_agent_response: bool = False):
    calls: list[dict[str, Any]] = []
    engine, session_factory = create_sqlite_memory_session_factory()
    initialize_database(engine)

    def transport(_url, _headers, payload, _timeout):
        context = payload["messages"][1]["content"]
        if "provider_test" in context:
            return {"summary": "测试成功", "severity": "low", "confidence": 0.9}
        calls.append(payload)
        if "You plan one controlled SmartOps execution task" in payload["messages"][0]["content"]:
            decision = {
                "outcome": "planned",
                "asset_id": "asset_caddy",
                "objective": "验证 Caddy 配置完整性",
                "details": ["运行受控配置检测", "记录验证结果"],
                "playbook_id": "caddy_config_test",
            }
        else:
            decision = {"summary": "缺少必要字段"} if invalid_agent_response else _diagnosis_decision()
        return {
            "choices": [{"message": {"content": decision}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        }

    def override_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[cloud_main.get_cloud_ai_transport] = lambda: transport
    monkeypatch.setenv("SMARTOPS_CLOUD_ENCRYPTION_KEY", ENCRYPTION_KEY)
    client = TestClient(app)
    model = client.post(
        "/api/cloud/ai/models",
        json={
            "provider_name": "合同测试供应商",
            "endpoint": "https://contract.example/v1",
            "api_key": "sk-contract-secret",
            "upstream_model_id": "ops-contract-model",
            "display_name": "运维合同模型",
        },
    ).json()
    assert client.post(f"/api/cloud/ai/models/{model['model_id']}/test").status_code == 200
    route = client.post(
        "/api/cloud/ai/routes",
        json={"name": "Agent 合同路由", "enabled": True},
    ).json()
    assert client.put(
        f"/api/cloud/ai/routes/{route['route_id']}/targets",
        json={"targets": [{"model_id": model["model_id"], "priority": 1}]},
    ).status_code == 200
    license_record = client.post(
        "/api/cloud/licenses",
        json={
            "customer_id": "cust-contract",
            "partner_id": "partner-contract",
            "max_assets": 10,
            "enabled_features": ["ai_analysis"],
            "allowed_modes": ["playbook"],
            "expires_in_days": 30,
        },
    ).json()
    assert client.put(
        f"/api/cloud/licenses/{license_record['license_id']}/ai-routes",
        json={
            "route_ids": [route["route_id"]],
            "default_route_id": route["route_id"],
        },
    ).status_code == 200
    installation = client.post(
        "/api/cloud/installations/activate",
        json={
            "license_key": license_record["license_key"],
            "machine_fingerprint_hash": "contract-machine",
            "center_version": "0.1.0",
            "asset_count": 1,
        },
    ).json()
    return client, installation["signed_license_token"], calls


def test_agent_request_round_trips_through_cloud_typed_contract(monkeypatch) -> None:
    client, token, _calls = _cloud_client(monkeypatch)
    request_payload = {
        "workload": "incident_diagnosis",
        "request_id": "req_contract_1",
        "schema_version": "v1",
        "context": {"incident_id": "inc_contract", "evidence_revision": 1},
    }

    response = client.post(
        "/api/cloud/ai/analyze",
        headers={"Authorization": f"Bearer {token}"},
        json=request_payload,
    )

    assert response.status_code == 200, response.text
    envelope = AgentModelResponse.model_validate(response.json())
    assert envelope.request_id == "req_contract_1"
    assert envelope.usage["total_tokens"] == 20

    repository = MagicMock()
    repository.reserve_model_call.return_value = True
    local_client = ManagedAgentModelClient(
        cloud_url="https://cloud.contract",
        installation_token=token,
        session_id="ags_contract",
        session_factory=lambda: MagicMock(),
        transport=lambda *_args, **_kwargs: response.json(),
    )
    local_client._repository = repository
    decision = local_client.call(
        workload="incident_diagnosis",
        request_id="req_contract_1",
        context=request_payload["context"],
        response_type=DiagnosisResult,
    )
    assert decision.summary == "Nginx 配置存在异常"


def test_execution_task_plan_round_trips_through_cloud_typed_contract(monkeypatch) -> None:
    client, token, _calls = _cloud_client(monkeypatch)
    response = client.post(
        "/api/cloud/ai/analyze",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "workload": "execution_task_planning",
            "request_id": "req_execution_plan_1",
            "schema_version": "v1",
            "context": {
                "task_description": "检查 Caddy 配置",
                "resolved_asset_id": "asset_caddy",
                "asset_catalog": [{"asset_id": "asset_caddy", "asset_type": "caddy"}],
                "playbook_catalog": [{"playbook_id": "caddy_config_test", "asset_types": ["caddy"]}],
            },
        },
    )

    assert response.status_code == 200, response.text
    envelope = AgentModelResponse.model_validate(response.json())
    plan = ExecutionTaskPlan.model_validate(envelope.decision.model_dump(mode="python"))
    assert plan.asset_id == "asset_caddy"
    assert plan.playbook_id == "caddy_config_test"


def test_agent_request_id_cannot_be_replayed_with_different_context(monkeypatch) -> None:
    client, token, calls = _cloud_client(monkeypatch)
    headers = {"Authorization": f"Bearer {token}"}
    first = client.post(
        "/api/cloud/ai/analyze",
        headers=headers,
        json={
            "workload": "incident_diagnosis",
            "request_id": "req_context_lock",
            "context": {"incident_id": "inc_a"},
        },
    )
    replay = client.post(
        "/api/cloud/ai/analyze",
        headers=headers,
        json={
            "workload": "incident_diagnosis",
            "request_id": "req_context_lock",
            "context": {"incident_id": "inc_b"},
        },
    )

    assert first.status_code == 200
    assert replay.status_code == 409
    assert len(calls) == 1


def test_agent_request_rejects_invalid_structured_upstream_output(monkeypatch) -> None:
    client, token, _calls = _cloud_client(monkeypatch, invalid_agent_response=True)
    response = client.post(
        "/api/cloud/ai/analyze",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "workload": "incident_diagnosis",
            "request_id": "req_invalid_contract",
            "context": {"incident_id": "inc_invalid"},
        },
    )
    assert response.status_code == 502
    assert response.json()["detail"] == "托管模型调用失败"
