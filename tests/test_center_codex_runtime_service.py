from __future__ import annotations

from fastapi.testclient import TestClient

from aiops_common.agent_contracts import AgentModelRequest, ExecutionTaskPlan
from center.backend.app.codex_runtime_service import (
    CodexExecutionRequest,
    StdioCodexRuntimeExecutor,
    _MCPDynamicToolBridge,
    _is_completed_tool_call,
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
    captured: dict[str, object] = {}

    def run_turn(**kwargs):
        captured.update(kwargs)
        return (
            {"payload_json": {"summary": "磁盘使用量检查完成"}},
            {"total_tokens": 42},
            1,
            "thread-compatible",
            "turn-compatible",
        )

    monkeypatch.setattr(
        runtime,
        "_run_turn",
        run_turn,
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
    assert captured["allowed_tools"] == ["host.shell.v1"]


def test_execution_bridge_exposes_only_grant_scoped_mcp_tools_as_direct_tools(monkeypatch) -> None:
    bridge = _MCPDynamicToolBridge(
        "http://center-backend:8000/api/internal/codex-mcp",
        "capability-token",
        allowed_tools=["host.shell.v1", "execution.verify.v1"],
    )
    calls: list[str] = []

    def post(method: str, _params: dict[str, object]) -> dict[str, object]:
        calls.append(method)
        if method == "initialize":
            return {"protocolVersion": "2025-06-18"}
        return {
            "tools": [
                {
                    "name": "host_shell_v1",
                    "description": "执行授权范围内的远程命令",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"command": {"type": "string"}},
                        "required": ["command"],
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "execution_verify_v1",
                    "description": "读取安全验证结果",
                    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                },
            ]
        }

    monkeypatch.setattr(bridge, "_post", post)
    monkeypatch.setattr(bridge, "_notify", lambda *_args: None)

    tools = bridge.dynamic_tools()

    assert calls == ["initialize", "tools/list"]
    assert [tool["name"] for tool in tools] == ["host_shell_v1", "execution_verify_v1"]
    assert all(tool["type"] == "function" and tool["deferLoading"] is False for tool in tools)


def test_execution_bridge_returns_mcp_structured_content_to_codex(monkeypatch) -> None:
    bridge = _MCPDynamicToolBridge(
        "http://center-backend:8000/api/internal/codex-mcp",
        "capability-token",
        allowed_tools=["host.shell.v1"],
    )
    monkeypatch.setattr(
        bridge,
        "_post",
        lambda method, params: {
            "structuredContent": {"stdout": "filesystem usage", "exit_code": 0},
            "isError": False,
        },
    )

    result = bridge.call({"tool": "host_shell_v1", "arguments": {"command": "df -h"}})

    assert result["success"] is True
    assert "filesystem usage" in result["contentItems"][0]["text"]


def test_dynamic_tool_completion_without_optional_success_field_counts_as_completed() -> None:
    assert _is_completed_tool_call({"type": "dynamicToolCall", "status": "completed"}) is True
    assert _is_completed_tool_call(
        {"type": "dynamicToolCall", "status": "completed", "success": False}
    ) is False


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
