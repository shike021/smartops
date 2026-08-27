"""Minimal, secret-safe Codex App Server client for ChatGPT device authentication."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
from typing import Any


logger = logging.getLogger(__name__)


class CodexAppServerError(Exception):
    def __init__(
        self,
        detail: str,
        *,
        retryable: bool = False,
        category: str = "codex_runtime_error",
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.retryable = retryable
        self.category = category


class _TurnState:
    def __init__(self) -> None:
        self.completed = threading.Event()
        self.messages: list[str] = []
        self.usage: dict[str, int | None] = {
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
        }
        self.status = "inProgress"


class CodexAppServerRuntime:
    """Owns one long-lived app-server process and exposes only safe auth state."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._start_lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._turns: dict[str, _TurnState] = {}
        self._next_id = 1
        self._login_status = "signed_out"
        self._plan_type: str | None = None

    def status(self) -> dict[str, object]:
        try:
            result = self._request("account/read", {"refreshToken": False}, timeout=10)
        except CodexAppServerError:
            return self._safe_status("unavailable", runtime_available=False)
        account = result.get("account") if isinstance(result, dict) else None
        if isinstance(account, dict) and account.get("type") == "chatgpt":
            with self._state_lock:
                self._login_status = "authenticated"
                plan = account.get("planType")
                self._plan_type = str(plan) if plan else None
        else:
            with self._state_lock:
                if self._login_status == "authenticated":
                    self._login_status = "signed_out"
                self._plan_type = None
        return self._safe_status()

    def start_device_login(self) -> dict[str, object]:
        result = self._request("account/login/start", {"type": "chatgptDeviceCode"}, timeout=20)
        if result.get("type") != "chatgptDeviceCode":
            raise CodexAppServerError("ChatGPT 设备码登录未能启动")
        verification_url = result.get("verificationUrl")
        user_code = result.get("userCode")
        if not isinstance(verification_url, str) or not isinstance(user_code, str):
            raise CodexAppServerError("ChatGPT 设备码登录返回无效")
        with self._state_lock:
            self._login_status = "pending"
            self._plan_type = None
        return {
            **self._safe_status(),
            "verification_url": verification_url,
            "user_code": user_code,
        }

    def logout(self) -> dict[str, object]:
        self._request("account/logout", {}, timeout=10)
        with self._state_lock:
            self._login_status = "signed_out"
            self._plan_type = None
        return self._safe_status()

    def list_models(self) -> list[dict[str, object]]:
        account = self.status()
        if account["status"] != "authenticated":
            raise CodexAppServerError("ChatGPT 尚未完成网页验证登录")

        models: list[dict[str, object]] = []
        model_ids: set[str] = set()
        seen_cursors: set[str] = set()
        cursor: str | None = None
        for _ in range(10):
            params: dict[str, object] = {"includeHidden": False, "limit": 100}
            if cursor is not None:
                params["cursor"] = cursor
            result = self._request("model/list", params, timeout=20)
            data = result.get("data")
            if not isinstance(data, list):
                raise CodexAppServerError("Codex 模型目录返回无效", retryable=True)
            for item in data:
                safe_model = _safe_model_catalog_entry(item)
                if safe_model is None or safe_model["model_id"] in model_ids:
                    continue
                model_ids.add(str(safe_model["model_id"]))
                models.append(safe_model)
            next_cursor = result.get("nextCursor")
            if next_cursor is None:
                return models
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                raise CodexAppServerError("Codex 模型目录分页返回无效", retryable=True)
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        raise CodexAppServerError("Codex 模型目录分页过多", retryable=True)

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
        account = self.status()
        if account["status"] != "authenticated":
            raise CodexAppServerError("ChatGPT 尚未完成网页验证登录")

        workspace = self._workspace_dir()
        thread_result = self._request(
            "thread/start",
            {
                "model": model,
                "cwd": str(workspace),
                "sandbox": "read-only",
                "approvalPolicy": "never",
                "baseInstructions": instructions,
                "ephemeral": True,
            },
            timeout=20,
        )
        thread = thread_result.get("thread")
        thread_id = thread.get("id") if isinstance(thread, dict) else None
        if not isinstance(thread_id, str):
            raise CodexAppServerError("Codex 分析会话创建失败", retryable=True)

        turn_params: dict[str, Any] = {
            "threadId": thread_id,
            "model": model,
            "input": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {"workload": workload, "context": context},
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                }
            ],
            "outputSchema": output_schema,
        }
        if reasoning_effort:
            turn_params["effort"] = reasoning_effort
        if service_tier:
            turn_params["serviceTier"] = service_tier
        turn_result = self._request("turn/start", turn_params, timeout=20)
        turn = turn_result.get("turn")
        turn_id = turn.get("id") if isinstance(turn, dict) else None
        if not isinstance(turn_id, str):
            raise CodexAppServerError("Codex 分析任务创建失败", retryable=True)
        state = self._turn_state(turn_id)
        if not state.completed.wait(timeout=max(1, timeout_seconds)):
            try:
                self._request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=5)
            except CodexAppServerError:
                pass
            self._drop_turn(turn_id)
            raise CodexAppServerError("Codex 分析超时", retryable=True)
        self._drop_turn(turn_id)
        if state.status != "completed":
            raise CodexAppServerError("Codex 分析失败", retryable=state.status == "interrupted")
        if not state.messages:
            raise CodexAppServerError("Codex 未返回结构化分析结果")
        try:
            payload = json.loads(state.messages[-1])
        except json.JSONDecodeError as exc:
            raise CodexAppServerError("Codex 返回内容不是有效 JSON") from exc
        if not isinstance(payload, dict):
            raise CodexAppServerError("Codex 返回内容不是 JSON 对象")
        return payload, state.usage

    def _safe_status(self, status: str | None = None, *, runtime_available: bool = True) -> dict[str, object]:
        with self._state_lock:
            current = status or self._login_status
            plan_type = self._plan_type if current == "authenticated" else None
        return {
            "status": current,
            "runtime_available": runtime_available,
            "plan_type": plan_type,
            "restart_requires_login": True,
        }

    def _workspace_dir(self) -> Path:
        root = Path(os.getenv("SMARTOPS_CLOUD_CODEX_HOME", "/run/smartops-codex"))
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            root.chmod(0o700)
        except OSError:
            pass
        workspace = root / "workspace"
        workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
        return workspace

    def _ensure_started(self) -> None:
        with self._start_lock:
            if self._process is not None and self._process.poll() is None:
                return
            binary = os.getenv("SMARTOPS_CODEX_BINARY", "codex")
            if shutil.which(binary) is None:
                raise CodexAppServerError("Codex App Server 运行时不可用")
            home = self._workspace_dir().parent
            environment = os.environ.copy()
            environment["CODEX_HOME"] = str(home)
            try:
                self._process = subprocess.Popen(
                    [binary, "-c", 'cli_auth_credentials_store="file"', "app-server", "--stdio"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                    env=environment,
                    cwd=str(self._workspace_dir()),
                )
            except OSError as exc:
                raise CodexAppServerError("Codex App Server 启动失败") from exc
            self._reader = threading.Thread(target=self._read_loop, name="smartops-codex-app-server", daemon=True)
            self._reader.start()
            self._request_started(
                "initialize",
                {"clientInfo": {"name": "smartops-cloud", "title": "SmartOps Cloud", "version": "0.1.0"}},
                timeout=10,
            )
            self._notify("initialized", {})

    def _request(self, method: str, params: dict[str, Any], *, timeout: int) -> dict[str, Any]:
        self._ensure_started()
        return self._request_started(method, params, timeout=timeout)

    def _request_started(self, method: str, params: dict[str, Any], *, timeout: int) -> dict[str, Any]:
        with self._state_lock:
            request_id = self._next_id
            self._next_id += 1
            response_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
            self._pending[request_id] = response_queue
        try:
            self._write({"id": request_id, "method": method, "params": params})
            try:
                response = response_queue.get(timeout=max(1, timeout))
            except queue.Empty as exc:
                raise CodexAppServerError("Codex App Server 响应超时", retryable=True) from exc
        finally:
            with self._state_lock:
                self._pending.pop(request_id, None)
        error = response.get("error")
        if error is not None:
            code = error.get("code") if isinstance(error, dict) and isinstance(error.get("code"), int) else None
            if code in {-32600, -32601, -32602}:
                detail = "Codex App Server 协议不兼容"
                category = "codex_protocol_error"
            else:
                detail = "Codex App Server 请求失败"
                category = "codex_request_failed"
            logger.warning(
                "Codex App Server request failed method=%s code=%s category=%s",
                method,
                code if code is not None else "unknown",
                category,
            )
            raise CodexAppServerError(detail, category=category)
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        self._write({"method": method, "params": params})

    def _write(self, payload: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None or process.poll() is not None:
            raise CodexAppServerError("Codex App Server 未运行", retryable=True)
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        try:
            with self._write_lock:
                process.stdin.write(encoded + "\n")
                process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise CodexAppServerError("Codex App Server 连接中断", retryable=True) from exc

    def _read_loop(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        for raw_line in process.stdout:
            try:
                message = json.loads(raw_line)
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(message, dict):
                continue
            request_id = message.get("id")
            if isinstance(request_id, int):
                with self._state_lock:
                    target = self._pending.get(request_id)
                if target is not None:
                    try:
                        target.put_nowait(message)
                    except queue.Full:
                        pass
                continue
            method = message.get("method")
            params = message.get("params")
            if isinstance(method, str) and isinstance(params, dict):
                self._handle_notification(method, params)
        self._mark_process_unavailable()

    def _handle_notification(self, method: str, params: dict[str, Any]) -> None:
        if method == "account/login/completed":
            with self._state_lock:
                self._login_status = "authenticated" if params.get("success") is True else "failed"
            return
        turn_id = params.get("turnId")
        if not isinstance(turn_id, str):
            turn = params.get("turn")
            turn_id = turn.get("id") if isinstance(turn, dict) else None
        if not isinstance(turn_id, str):
            return
        state = self._turn_state(turn_id)
        if method == "item/completed":
            item = params.get("item")
            if isinstance(item, dict) and item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                state.messages.append(item["text"])
        elif method == "thread/tokenUsage/updated":
            token_usage = params.get("tokenUsage")
            last = token_usage.get("last") if isinstance(token_usage, dict) else None
            if isinstance(last, dict):
                state.usage = {
                    "prompt_tokens": _int_or_none(last.get("inputTokens")),
                    "completion_tokens": _int_or_none(last.get("outputTokens")),
                    "total_tokens": _int_or_none(last.get("totalTokens")),
                }
        elif method == "turn/completed":
            turn = params.get("turn")
            state.status = str(turn.get("status") or "failed") if isinstance(turn, dict) else "failed"
            state.completed.set()

    def _turn_state(self, turn_id: str) -> _TurnState:
        with self._state_lock:
            return self._turns.setdefault(turn_id, _TurnState())

    def _drop_turn(self, turn_id: str) -> None:
        with self._state_lock:
            self._turns.pop(turn_id, None)

    def _mark_process_unavailable(self) -> None:
        with self._state_lock:
            pending = list(self._pending.values())
            turns = list(self._turns.values())
            self._login_status = "signed_out"
            self._plan_type = None
        for target in pending:
            try:
                target.put_nowait({"error": {"message": "runtime unavailable"}})
            except queue.Full:
                pass
        for state in turns:
            state.status = "failed"
            state.completed.set()


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _safe_model_catalog_entry(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict) or value.get("hidden") is True:
        return None
    model_id = _nonempty_string(value.get("model"))
    if model_id is None:
        return None
    display_name = _nonempty_string(value.get("displayName")) or model_id
    description = _nonempty_string(value.get("description")) or ""
    reasoning_efforts = _safe_reasoning_efforts(value.get("supportedReasoningEfforts"))
    service_tiers = _safe_service_tiers(value.get("serviceTiers"))
    if not service_tiers:
        service_tiers = [
            {"value": tier, "label": tier, "description": ""}
            for tier in _safe_string_list(value.get("additionalSpeedTiers"))
        ]
    return {
        "model_id": model_id,
        "display_name": display_name,
        "description": description,
        "is_default": value.get("isDefault") is True,
        "default_reasoning_effort": _nonempty_string(value.get("defaultReasoningEffort")),
        "reasoning_efforts": reasoning_efforts,
        "default_service_tier": _nonempty_string(value.get("defaultServiceTier")),
        "service_tiers": service_tiers,
    }


def _safe_reasoning_efforts(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        effort = _nonempty_string(item.get("reasoningEffort"))
        if effort is None or effort in seen:
            continue
        seen.add(effort)
        result.append({"value": effort, "label": _nonempty_string(item.get("description")) or effort})
    return result


def _safe_service_tiers(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        tier_id = _nonempty_string(item.get("id"))
        if tier_id is None or tier_id in seen:
            continue
        seen.add(tier_id)
        result.append(
            {
                "value": tier_id,
                "label": _nonempty_string(item.get("name")) or tier_id,
                "description": _nonempty_string(item.get("description")) or "",
            }
        )
    return result


def _safe_string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        safe = _nonempty_string(item)
        if safe is not None and safe not in result:
            result.append(safe)
    return result


def _nonempty_string(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


default_codex_app_server_runtime = CodexAppServerRuntime()
