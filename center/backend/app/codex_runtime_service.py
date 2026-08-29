from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Protocol
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import urlsplit, urlunsplit

from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from aiops_common.agent_contracts import (
    AgentModelRequest,
    AgentModelResponse,
    DiagnosisResult,
    ExecutionTaskPlan,
    InteractionDecision,
    RiskProposal,
    SupervisorDecision,
)
from aiops_common.agent_prompts import agent_system_prompt
from aiops_common.safe_text import assert_no_secret_material


_RESPONSE_TYPES = {
    "ops_supervisor": SupervisorDecision,
    "incident_diagnosis": DiagnosisResult,
    "operator_interaction": InteractionDecision,
    "execution_task_planning": ExecutionTaskPlan,
    "execution_risk_assessment": RiskProposal,
}
_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"payload_json": {"type": "string"}},
    "required": ["payload_json"],
    "additionalProperties": False,
}


class CodexRuntimeError(RuntimeError):
    def __init__(self, detail: str, *, category: str = "codex_runtime_error", retryable: bool = False) -> None:
        super().__init__(detail)
        self.detail = detail
        self.category = category
        self.retryable = retryable


class CodexRuntimeExecutor(Protocol):
    def analyze(
        self,
        request: AgentModelRequest,
        *,
        installation_token: str,
    ) -> tuple[dict[str, Any], dict[str, int], str, str]: ...

    def execute(
        self,
        request: "CodexExecutionRequest",
        *,
        installation_token: str,
        mcp_capability: str,
    ) -> tuple[dict[str, Any], dict[str, int], str, str]: ...


class CodexExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=64)
    execution_task_id: str = Field(min_length=1, max_length=128)
    plan_id: str = Field(min_length=1, max_length=128)
    grant_id: str = Field(min_length=1, max_length=128)
    objective: str = Field(min_length=1, max_length=1000)
    steps: list[dict[str, Any]] = Field(max_length=20)
    allowed_tools: list[str] = Field(min_length=1, max_length=10)
    verification_rules: list[dict[str, Any]] = Field(max_length=20)
    stop_conditions: list[str] = Field(max_length=20)


class StdioCodexRuntimeExecutor:
    """Stateless App Server wrapper; PostgreSQL remains the canonical recovery state."""

    def analyze(
        self,
        request: AgentModelRequest,
        *,
        installation_token: str,
    ) -> tuple[dict[str, Any], dict[str, int], str, str]:
        assert_no_secret_material(request.context, path="codex_runtime_context")
        response_type = _RESPONSE_TYPES[request.workload]
        schema = response_type.model_json_schema()
        instructions = (
            f"{agent_system_prompt(request.workload)}\n\n"
            "The transport output schema is an envelope. Serialize the complete workload JSON object as the string "
            "value of payload_json and return no other fields. The workload JSON must match this schema exactly:\n"
            f"{json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(',', ':'))}"
        )
        context_json = json.dumps(
            {"workload": request.workload, "context": request.context},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        if len(context_json.encode("utf-8")) > 512 * 1024:
            raise CodexRuntimeError("Codex 阶段上下文超过限制", category="context_too_large")
        envelope, usage, _, thread_id, turn_id = self._run_turn(
            instructions=instructions,
            input_text=context_json,
            installation_token=installation_token,
        )
        serialized = envelope.get("payload_json")
        if not isinstance(serialized, str):
            raise CodexRuntimeError("Codex 返回缺少结构化结果", category="invalid_response")
        try:
            decoded = json.loads(serialized)
            validated = response_type.model_validate(decoded)
        except Exception as exc:
            raise CodexRuntimeError("Codex 返回结果校验失败", category="invalid_response") from exc
        decision = validated.model_dump(mode="json")
        assert_no_secret_material(decision, path="codex_runtime_result")
        return decision, usage, thread_id, turn_id

    def execute(
        self,
        request: CodexExecutionRequest,
        *,
        installation_token: str,
        mcp_capability: str,
    ) -> tuple[dict[str, Any], dict[str, int], str, str]:
        safe_input = request.model_dump(mode="json")
        assert_no_secret_material(safe_input, path="codex_execution_context")
        instructions = (
            "You perform phase three of the SmartOps workflow. Requirement analysis and risk assessment are complete, "
            "and the immutable plan has already passed the required authorization. You may use any tool exposed by the "
            "smartops MCP server, including multiple calls when needed to complete and verify the task. The MCP grant "
            "enforces the approved asset, privilege, call budget, timeout and risk boundary. Do not use local built-in shell, "
            "file editing or web tools because they do not operate on the authorized asset. Call at least one SmartOps MCP "
            "execution tool before calling execution_verify_v1. For R0, submit exactly one read-only shell command per tool "
            "call; do not combine commands with shell operators. Stop on scope rejection or uncertain state, and report the "
            "safe result in Simplified Chinese. "
            "Return an envelope with payload_json containing exactly a JSON object with one string field named summary."
        )
        envelope, usage, tool_calls, thread_id, turn_id = self._run_turn(
            instructions=instructions,
            input_text=json.dumps(safe_input, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            installation_token=installation_token,
            mcp_capability=mcp_capability,
            allowed_tools=request.allowed_tools,
        )
        if tool_calls < 1:
            raise CodexRuntimeError("Codex 未调用已授权工具", category="required_tool_not_called")
        serialized = envelope.get("payload_json")
        try:
            payload = json.loads(serialized) if isinstance(serialized, str) else serialized
        except json.JSONDecodeError as exc:
            raise CodexRuntimeError("Codex 执行摘要无效", category="invalid_response") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("summary"), str):
            raise CodexRuntimeError("Codex 执行摘要无效", category="invalid_response")
        safe_result = {"summary": payload["summary"][:1000], "tool_call_count": tool_calls}
        assert_no_secret_material(safe_result, path="codex_execution_result")
        return safe_result, usage, thread_id, turn_id

    def _run_turn(
        self,
        *,
        instructions: str,
        input_text: str,
        installation_token: str,
        mcp_capability: str | None = None,
        allowed_tools: list[str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, int], int, str, str]:
        binary = os.getenv("SMARTOPS_CODEX_BINARY", "codex")
        if shutil.which(binary) is None:
            raise CodexRuntimeError("Codex App Server 运行时不可用", category="runtime_unavailable")
        runtime_root = Path(os.getenv("SMARTOPS_CODEX_RUNTIME_HOME", "/run/smartops-codex"))
        runtime_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        cloud_base = _responses_base_url(
            os.getenv("SMARTOPS_CODEX_RESPONSES_BASE_URL", "http://center-backend:8000/api/internal/codex-cloud/v1")
        )
        with tempfile.TemporaryDirectory(prefix="turn-", dir=runtime_root) as temporary:
            home = Path(temporary)
            workspace = home / "workspace"
            workspace.mkdir(mode=0o700)
            environment = os.environ.copy()
            environment["CODEX_HOME"] = str(home)
            environment["SMARTOPS_CODEX_PROVIDER_TOKEN"] = installation_token
            dynamic_bridge: _MCPDynamicToolBridge | None = None
            dynamic_tools: list[dict[str, Any]] | None = None
            if mcp_capability is not None:
                if not allowed_tools:
                    raise CodexRuntimeError("Codex 执行缺少授权工具", category="invalid_execution_grant")
                mcp_url = os.getenv("SMARTOPS_CENTER_MCP_URL", "http://center-backend:8000/api/internal/codex-mcp")
                dynamic_bridge = _MCPDynamicToolBridge(
                    mcp_url,
                    mcp_capability,
                    allowed_tools=allowed_tools,
                )
                dynamic_tools = dynamic_bridge.dynamic_tools()
            args = [
                binary,
                "-c",
                'model_provider="smartops"',
                "-c",
                'model_providers.smartops.name="SmartOps Cloud"',
                "-c",
                f"model_providers.smartops.base_url={json.dumps(cloud_base)}",
                "-c",
                'model_providers.smartops.env_key="SMARTOPS_CODEX_PROVIDER_TOKEN"',
                "-c",
                'model_providers.smartops.wire_api="responses"',
                "-c",
                "model_providers.smartops.requires_openai_auth=false",
            ]
            args.extend(["app-server", "--stdio"])
            try:
                process = subprocess.Popen(
                    args,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                    cwd=workspace,
                    env=environment,
                )
            except OSError as exc:
                raise CodexRuntimeError("Codex App Server 启动失败", category="runtime_unavailable") from exc
            protocol = _AppServerProtocol(
                process,
                server_request_handler=dynamic_bridge.call if dynamic_bridge is not None else None,
            )
            try:
                protocol.request(
                    "initialize",
                    {
                        "clientInfo": {"name": "smartops-center", "title": "SmartOps Center", "version": "0.1.0"},
                        "capabilities": {"experimentalApi": True},
                    },
                    timeout=15,
                )
                protocol.notify("initialized", {})
                thread_params: dict[str, Any] = {
                    "model": os.getenv("SMARTOPS_CODEX_MODEL", "gpt-5.4"),
                    "cwd": str(workspace),
                    "sandbox": "read-only",
                    "approvalPolicy": "never",
                    "baseInstructions": instructions,
                    "ephemeral": False,
                }
                if dynamic_tools is not None:
                    thread_params["dynamicTools"] = dynamic_tools
                thread_result = protocol.request(
                    "thread/start",
                    thread_params,
                    timeout=20,
                )
                thread = thread_result.get("thread")
                thread_id = thread.get("id") if isinstance(thread, dict) else None
                if not isinstance(thread_id, str):
                    raise CodexRuntimeError("Codex Thread 创建失败", category="codex_protocol_error", retryable=True)
                turn_result = protocol.request(
                    "turn/start",
                    {
                        "threadId": thread_id,
                        "input": [{"type": "text", "text": input_text}],
                        "outputSchema": _OUTPUT_SCHEMA,
                    },
                    timeout=20,
                )
                turn = turn_result.get("turn")
                turn_id = turn.get("id") if isinstance(turn, dict) else None
                if not isinstance(turn_id, str):
                    raise CodexRuntimeError("Codex Turn 创建失败", category="codex_protocol_error", retryable=True)
                envelope, usage, tool_calls = protocol.wait_turn(
                    turn_id,
                    timeout=int(os.getenv("SMARTOPS_CODEX_TURN_TIMEOUT_SECONDS", "180")),
                )
                return envelope, usage, tool_calls, thread_id, turn_id
            finally:
                protocol.close()


class _MCPDynamicToolBridge:
    """Expose grant-scoped MCP tools as direct App Server dynamic tools.

    Codex 0.150.x can defer HTTP MCP tools behind tool search for some model
    metadata combinations. The bridge keeps MCP as the authoritative registry
    and executor while presenting only the current ExecutionGrant's tools as
    non-deferred dynamic tools to the model.
    """

    def __init__(self, url: str, capability: str, *, allowed_tools: list[str]) -> None:
        self.url = url
        self.capability = capability
        self.allowed_names = tuple(dict.fromkeys(_qualified_to_mcp_name(item) for item in allowed_tools))
        self.next_id = 1

    def dynamic_tools(self) -> list[dict[str, Any]]:
        self._post(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "smartops-codex-runtime", "version": "0.1.0"},
            },
        )
        self._notify("notifications/initialized", {})
        listed = self._post("tools/list", {})
        raw_tools = listed.get("tools")
        if not isinstance(raw_tools, list):
            raise CodexRuntimeError("SmartOps MCP 工具清单无效", category="mcp_protocol_error")
        by_name = {
            str(item.get("name")): item
            for item in raw_tools
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }
        if set(by_name) != set(self.allowed_names):
            raise CodexRuntimeError("SmartOps MCP 工具与执行授权不一致", category="mcp_scope_mismatch")
        result: list[dict[str, Any]] = []
        for name in self.allowed_names:
            item = by_name[name]
            description = item.get("description")
            input_schema = item.get("inputSchema")
            if not isinstance(description, str) or not isinstance(input_schema, dict):
                raise CodexRuntimeError("SmartOps MCP 工具定义无效", category="mcp_protocol_error")
            result.append(
                {
                    "type": "function",
                    "name": name,
                    "description": description,
                    "inputSchema": input_schema,
                    "deferLoading": False,
                }
            )
        return result

    def call(self, params: dict[str, Any]) -> dict[str, Any]:
        tool = params.get("tool")
        arguments = params.get("arguments")
        if not isinstance(tool, str) or tool not in self.allowed_names or not isinstance(arguments, dict):
            return self._failed_result()
        try:
            result = self._post("tools/call", {"name": tool, "arguments": arguments})
            structured = result.get("structuredContent")
            if structured is not None:
                text = json.dumps(structured, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            else:
                content = result.get("content")
                text = "\n".join(
                    str(item.get("text"))
                    for item in content if isinstance(item, dict) and isinstance(item.get("text"), str)
                ) if isinstance(content, list) else ""
            if not text:
                text = "SmartOps 工具未返回可展示结果"
            assert_no_secret_material(text, path="codex_dynamic_tool_result")
            return {
                "contentItems": [{"type": "inputText", "text": text[:65536]}],
                "success": result.get("isError") is not True,
            }
        except Exception:
            return self._failed_result()

    def _post(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        request_id = self.next_id
        self.next_id += 1
        payload = json.dumps(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        request = urllib_request.Request(
            self.url,
            data=payload,
            headers={
                "Authorization": f"Bearer {self.capability}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib_request.urlopen(request, timeout=190) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
        except (OSError, urllib_error.URLError, json.JSONDecodeError) as exc:
            raise CodexRuntimeError("SmartOps MCP 请求失败", category="mcp_unavailable", retryable=True) from exc
        if not isinstance(response_payload, dict) or response_payload.get("error") is not None:
            raise CodexRuntimeError("SmartOps MCP 请求被拒绝", category="mcp_request_rejected")
        result = response_payload.get("result")
        if not isinstance(result, dict):
            raise CodexRuntimeError("SmartOps MCP 响应无效", category="mcp_protocol_error")
        return result

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        payload = json.dumps(
            {"jsonrpc": "2.0", "method": method, "params": params},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        request = urllib_request.Request(
            self.url,
            data=payload,
            headers={
                "Authorization": f"Bearer {self.capability}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib_request.urlopen(request, timeout=15):
                return
        except urllib_error.HTTPError as exc:
            if exc.code == 202:
                return
            raise CodexRuntimeError("SmartOps MCP 初始化失败", category="mcp_unavailable", retryable=True) from exc
        except (OSError, urllib_error.URLError) as exc:
            raise CodexRuntimeError("SmartOps MCP 初始化失败", category="mcp_unavailable", retryable=True) from exc

    @staticmethod
    def _failed_result() -> dict[str, Any]:
        return {
            "contentItems": [{"type": "inputText", "text": "SmartOps MCP 工具调用失败"}],
            "success": False,
        }


def _qualified_to_mcp_name(qualified_name: str) -> str:
    return str(qualified_name).replace(".", "_")


def _is_completed_tool_call(item: dict[str, Any]) -> bool:
    if item.get("status") != "completed":
        return False
    if item.get("type") == "mcpToolCall":
        return True
    return item.get("type") == "dynamicToolCall" and item.get("success") is not False


class _AppServerProtocol:
    def __init__(
        self,
        process: subprocess.Popen[str],
        *,
        server_request_handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.process = process
        self.server_request_handler = server_request_handler
        self.messages: queue.Queue[dict[str, Any]] = queue.Queue()
        self.next_id = 1
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        if self.process.stdout is None:
            return
        for line in self.process.stdout:
            try:
                value = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(value, dict):
                self.messages.put(value)

    def request(self, method: str, params: dict[str, Any], *, timeout: int) -> dict[str, Any]:
        request_id = self.next_id
        self.next_id += 1
        self._write({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = self._next(deadline)
            if message.get("id") != request_id:
                if "id" in message and "method" in message:
                    self._handle_server_request(message)
                continue
            if message.get("error") is not None:
                raise CodexRuntimeError("Codex App Server 请求失败", category="codex_request_failed")
            result = message.get("result")
            return result if isinstance(result, dict) else {}
        raise CodexRuntimeError("Codex App Server 响应超时", category="codex_timeout", retryable=True)

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._write({"method": method, "params": params})

    def wait_turn(
        self,
        turn_id: str,
        *,
        timeout: int,
    ) -> tuple[dict[str, Any], dict[str, int], int]:
        deadline = time.monotonic() + max(1, timeout)
        messages: list[str] = []
        usage: dict[str, int] = {}
        tool_calls = 0
        while time.monotonic() < deadline:
            message = self._next(deadline)
            if "id" in message and "method" in message:
                self._handle_server_request(message)
                continue
            method = message.get("method")
            params = message.get("params")
            if not isinstance(params, dict):
                continue
            message_turn_id = params.get("turnId")
            nested_turn = params.get("turn")
            if not isinstance(message_turn_id, str) and isinstance(nested_turn, dict):
                message_turn_id = nested_turn.get("id")
            if message_turn_id != turn_id:
                continue
            if method == "item/completed":
                item = params.get("item")
                if isinstance(item, dict) and item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                    messages.append(item["text"])
                elif isinstance(item, dict) and item.get("type") == "mcpToolCall" and item.get("status") == "completed":
                    tool_calls += 1
                elif isinstance(item, dict) and _is_completed_tool_call(item):
                    tool_calls += 1
            elif method == "thread/tokenUsage/updated":
                token_usage = params.get("tokenUsage")
                last = token_usage.get("last") if isinstance(token_usage, dict) else None
                if isinstance(last, dict):
                    values = {
                        "prompt_tokens": last.get("inputTokens"),
                        "completion_tokens": last.get("outputTokens"),
                        "total_tokens": last.get("totalTokens"),
                    }
                    usage = {key: value for key, value in values.items() if isinstance(value, int)}
            elif method == "turn/completed":
                status_value = nested_turn.get("status") if isinstance(nested_turn, dict) else None
                if status_value != "completed" or not messages:
                    raise CodexRuntimeError("Codex Turn 未成功完成", category="codex_turn_failed")
                try:
                    envelope = json.loads(messages[-1])
                except json.JSONDecodeError as exc:
                    raise CodexRuntimeError("Codex 结构化输出无效", category="invalid_response") from exc
                if not isinstance(envelope, dict):
                    raise CodexRuntimeError("Codex 结构化输出无效", category="invalid_response")
                return envelope, usage, tool_calls
        raise CodexRuntimeError("Codex Turn 超时", category="codex_turn_timeout", retryable=True)

    def _handle_server_request(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        params = message.get("params")
        if (
            message.get("method") == "item/tool/call"
            and self.server_request_handler is not None
            and isinstance(params, dict)
        ):
            result = self.server_request_handler(params)
            self._write({"id": request_id, "result": result})
            return
        self._write({"id": request_id, "error": {"code": -32000, "message": "client request not allowed"}})

    def _next(self, deadline: float) -> dict[str, Any]:
        try:
            return self.messages.get(timeout=max(0.1, deadline - time.monotonic()))
        except queue.Empty as exc:
            raise CodexRuntimeError("Codex App Server 响应超时", category="codex_timeout", retryable=True) from exc

    def _write(self, payload: dict[str, Any]) -> None:
        if self.process.stdin is None or self.process.poll() is not None:
            raise CodexRuntimeError("Codex App Server 连接中断", category="codex_disconnected", retryable=True)
        try:
            self.process.stdin.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise CodexRuntimeError("Codex App Server 连接中断", category="codex_disconnected", retryable=True) from exc

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)


def _responses_base_url(cloud_url: str) -> str:
    parsed = urlsplit(cloud_url.rstrip("/"))
    path = parsed.path.rstrip("/")
    if not path.endswith("/v1"):
        path = f"{path}/v1"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


runtime_app = FastAPI(title="SmartOps Center Codex Runtime", version="0.1.0")
default_runtime_executor = StdioCodexRuntimeExecutor()


def get_runtime_executor() -> CodexRuntimeExecutor:
    return default_runtime_executor


@runtime_app.get("/health")
def health() -> dict[str, object]:
    return {"status": "ok", "service": "center-codex-runtime", "codex_available": shutil.which(os.getenv("SMARTOPS_CODEX_BINARY", "codex")) is not None}


@runtime_app.post("/api/cloud/ai/analyze")
def analyze(
    payload: AgentModelRequest,
    authorization: str | None = Header(default=None),
    executor: CodexRuntimeExecutor = Depends(get_runtime_executor),
) -> dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Codex Runtime authorization missing")
    installation_token = authorization.removeprefix("Bearer ").strip()
    if not installation_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Codex Runtime authorization invalid")
    try:
        decision, usage, thread_id, turn_id = executor.analyze(
            payload,
            installation_token=installation_token,
        )
    except CodexRuntimeError as exc:
        code = status.HTTP_503_SERVICE_UNAVAILABLE if exc.retryable else status.HTTP_502_BAD_GATEWAY
        raise HTTPException(status_code=code, detail="Codex Runtime 执行失败") from exc
    return AgentModelResponse(
        workload=payload.workload,
        request_id=payload.request_id,
        decision=decision,
        usage=usage,
        thread_id=thread_id,
        turn_id=turn_id,
    ).model_dump(mode="json")


@runtime_app.post("/api/codex/execute")
def execute(
    payload: CodexExecutionRequest,
    authorization: str | None = Header(default=None),
    x_smartops_mcp_capability: str | None = Header(default=None, alias="X-SmartOps-MCP-Capability"),
    executor: CodexRuntimeExecutor = Depends(get_runtime_executor),
) -> dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Codex Runtime authorization missing")
    installation_token = authorization.removeprefix("Bearer ").strip()
    if not installation_token or not x_smartops_mcp_capability:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Codex Runtime execution authorization invalid")
    try:
        result, usage, thread_id, turn_id = executor.execute(
            payload,
            installation_token=installation_token,
            mcp_capability=x_smartops_mcp_capability,
        )
    except CodexRuntimeError as exc:
        code = status.HTTP_503_SERVICE_UNAVAILABLE if exc.retryable else status.HTTP_502_BAD_GATEWAY
        raise HTTPException(status_code=code, detail="Codex Runtime 执行失败") from exc
    return {
        "request_id": payload.request_id,
        "result": result,
        "usage": usage,
        "thread_id": thread_id,
        "turn_id": turn_id,
    }


__all__ = ["CodexRuntimeError", "StdioCodexRuntimeExecutor", "runtime_app"]
