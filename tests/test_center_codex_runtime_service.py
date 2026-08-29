from __future__ import annotations

from fastapi.testclient import TestClient

from aiops_common.agent_contracts import AgentModelRequest, ExecutionTaskPlan
from center.backend.app.codex_runtime_service import (
    CodexExecutionRequest,
    StdioCodexRuntimeExecutor,
    _responses_base_url,
    get_runtime_executor,
    runtime_app,
)


class FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[tuple[AgentModelRequest, str]] = []

    def analyze(self, request: AgentModelRequest, *, installation_token: str):
        self.calls.append((request, installation_token))
        return (
            ExecutionTaskPlan(
                outcome="planned",
                asset_id="asset_000001",
                objective="查看磁盘使用量",
                details=["执行只读磁盘用量检查"],
                playbook_id="host_disk_usage",
            ).model_dump(mode="json"),
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "thread_test_001",
            "turn_test_001",
        )


def test_runtime_facade_keeps_codex_local_and_returns_cloud_contract() -> None:
    runtime = FakeRuntime()
    runtime_app.dependency_overrides[get_runtime_executor] = lambda: runtime
    try:
        response = TestClient(runtime_app).post(
            "/api/cloud/ai/analyze",
            headers={"Authorization": "Bearer installation-license-token"},
            json={
                "workload": "execution_task_planning",
                "request_id": "codex_run_001",
                "schema_version": "v1",
                "context": {"task_description": "查看磁盘使用量"},
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["decision"]["playbook_id"] == "host_disk_usage"
        assert response.json()["usage"]["total_tokens"] == 15
        assert response.json()["thread_id"] == "thread_test_001"
        assert response.json()["turn_id"] == "turn_test_001"
        assert runtime.calls[0][1] == "installation-license-token"
    finally:
        runtime_app.dependency_overrides.clear()


def test_runtime_facade_rejects_missing_installation_token() -> None:
    runtime = FakeRuntime()
    runtime_app.dependency_overrides[get_runtime_executor] = lambda: runtime
    try:
        response = TestClient(runtime_app).post(
            "/api/cloud/ai/analyze",
            json={
                "workload": "execution_task_planning",
                "request_id": "codex_run_002",
                "context": {},
            },
        )
        assert response.status_code == 401
        assert runtime.calls == []
    finally:
        runtime_app.dependency_overrides.clear()


def test_runtime_uses_cloud_responses_base_url() -> None:
    assert _responses_base_url("https://ops-cs.jswangsu.com") == "https://ops-cs.jswangsu.com/v1"
    assert _responses_base_url("https://cloud.example/prefix/v1") == "https://cloud.example/prefix/v1"


def test_execution_accepts_valid_object_payload_from_compatible_responses_provider(monkeypatch) -> None:
    runtime = StdioCodexRuntimeExecutor()
    monkeypatch.setattr(
        runtime,
        "_run_turn",
        lambda **_kwargs: (
            {"payload_json": {"summary": "磁盘使用量检查完成"}},
            {"total_tokens": 42},
            1,
            "thread-compatible",
            "turn-compatible",
        ),
    )

    result, usage, thread_id, turn_id = runtime.execute(
        CodexExecutionRequest(
            request_id="exec_compatible",
            execution_task_id="optask_compatible",
            plan_id="plan_compatible",
            grant_id="grant_compatible",
            objective="查看磁盘使用量",
            steps=[],
            allowed_tools=["host.shell.v1"],
            verification_rules=[],
            stop_conditions=[],
        ),
        installation_token="installation-token",
        mcp_capability="mcp-capability",
    )

    assert result == {"summary": "磁盘使用量检查完成", "tool_call_count": 1}
    assert usage == {"total_tokens": 42}
    assert thread_id == "thread-compatible"
    assert turn_id == "turn-compatible"


def test_center_compose_isolates_codex_from_external_network_and_routes_responses_through_center() -> None:
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    for filename in ("docker-compose.center.yaml", "docker-compose.yaml"):
        compose = yaml.safe_load((root / "deploy/docker-compose" / filename).read_text())
        runtime = compose["services"]["center-codex-runtime"]
        assert compose["networks"]["codex-runtime"]["internal"] is True
        assert runtime["networks"] == ["codex-runtime"]
        assert runtime["environment"]["SMARTOPS_CODEX_RESPONSES_BASE_URL"] == (
            "http://center-backend:8000/api/internal/codex-cloud/v1"
        )
        assert "SMARTOPS_CLOUD_URL" not in runtime["environment"]
