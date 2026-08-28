"""本地 Agent 模型调用客户端 —— 调用预算、双重 Pydantic 校验、安全审计。

每个 AgentSession 最多 4 次模型调用。Cloud 已验证响应（Pydantic），
本地再次使用 response_type 校验（纵深防御）。

错误分类将 Cloud/网络错误映射为中文提示，不泄露 token 或完整响应。
AgentStep 只记录 workload、request_id、context_hash、延迟和结果。
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
from typing import Any, Callable, Protocol

from pydantic import BaseModel

from aiops_common.agent_contracts import AgentModelResponse, AgentWorkload

# 每会话最大模型调用次数
MAX_CALLS_PER_SESSION = 4

# workload → response_type 映射（用于校验 Cloud 返回的类型是否匹配）
_WORKLOAD_RESPONSE_MAP: dict[str, str] = {
    "ops_supervisor": "SupervisorDecision",
    "incident_diagnosis": "DiagnosisResult",
    "operator_interaction": "InteractionDecision",
    "execution_task_planning": "ExecutionTaskPlan",
    "execution_risk_assessment": "RiskProposal",
}


class AgentModelError(Exception):
    """模型调用错误，携带分类标签供上层决策。"""

    def __init__(self, detail: str, *, category: str = "unknown", retryable: bool = False) -> None:
        super().__init__(detail)
        self.detail = detail
        self.category = category
        self.retryable = retryable


class AgentModelClient(Protocol):
    """Agent 模型客户端协议。"""

    def call(
        self,
        *,
        workload: AgentWorkload,
        request_id: str,
        context: dict[str, Any],
        response_type: type[BaseModel],
    ) -> BaseModel:
        ...


# Transport type: (url, headers, body_bytes, timeout_seconds) -> response_dict
_Transport = Callable[[str, dict[str, str], bytes, int], dict[str, Any]]


class ManagedAgentModelClient:
    """通过 Cloud 托管网关调用模型的客户端。

    职责：
    - 检查并递增 AgentSession.model_call_count（上限 4）
    - 向 Cloud POST workload-aware 请求
    - 解析 Cloud 响应并用 response_type 做本地二次校验
    - 安全审计：AgentStep 不保存完整 prompt/response/token
    """

    def __init__(
        self,
        *,
        cloud_url: str,
        installation_token: str,
        session_id: str,
        session_factory: Callable[[], Any],
        transport: _Transport | None = None,
    ) -> None:
        self._cloud_url = cloud_url.rstrip("/")
        self._installation_token = installation_token
        self._session_id = session_id
        self._session_factory = session_factory
        self._transport = transport or _default_transport
        self._repository: Any = None  # injected after init or set in tests

    def call(
        self,
        *,
        workload: AgentWorkload,
        request_id: str,
        context: dict[str, Any],
        response_type: type[BaseModel],
    ) -> BaseModel:
        if workload not in _WORKLOAD_RESPONSE_MAP:
            raise ValueError(f"Unknown workload: {workload}")

        # 1. 调用前原子预占预算，防止并发绕过上限。
        if not self._reserve_call_budget():
            raise AgentModelError(
                f"模型调用次数已达上限（{MAX_CALLS_PER_SESSION}次），请等待管理员手动恢复",
                category="budget_exhausted",
                retryable=False,
            )

        # 2. 构建请求并发送到 Cloud
        context_hash = _sha256_hex(json.dumps(context, sort_keys=True, ensure_ascii=False).encode())
        started = time.monotonic()
        try:
            response_payload = self._transport(
                f"{self._cloud_url}/api/cloud/ai/analyze",
                {
                    "Authorization": f"Bearer {self._installation_token}",
                    "Content-Type": "application/json",
                },
                json.dumps(
                    {
                        "workload": workload,
                        "request_id": request_id,
                        "schema_version": "v1",
                        "context": context,
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
                timeout=60,
            )
        except urllib.error.HTTPError as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            error = _classify_http_error(exc.code)
            self._record_step(workload, request_id, context_hash, "failed", error.category, latency_ms)
            raise error
        except AgentModelError as exc:
            # Pass through our own errors directly (don't wrap)
            latency_ms = int((time.monotonic() - started) * 1000)
            self._record_step(workload, request_id, context_hash, "failed", exc.category, latency_ms)
            # Sanitize: remove installation token from error message
            if self._installation_token and self._installation_token in exc.detail:
                exc = AgentModelError(
                    exc.detail.replace(self._installation_token, "***"),
                    category=exc.category,
                    retryable=exc.retryable,
                )
            raise exc
        except urllib.error.URLError as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            error = AgentModelError(
                f"无法连接模型服务：{exc.reason}", category="network_error", retryable=True
            )
            self._record_step(workload, request_id, context_hash, "failed", error.category, latency_ms)
            raise error
        except Exception as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            error = AgentModelError(
                f"模型服务暂时不可用", category="upstream_failed", retryable=True
            )
            self._record_step(workload, request_id, context_hash, "failed", error.category, latency_ms)
            raise error

        latency_ms = int((time.monotonic() - started) * 1000)

        # 3. 解析 Cloud 响应
        try:
            if not isinstance(response_payload.get("decision"), dict):
                raise AgentModelError(
                    "模型响应格式错误：缺少 decision 字段",
                    category="invalid_response",
                    retryable=False,
                )
            envelope = AgentModelResponse.model_validate(response_payload)
            if envelope.workload != workload:
                raise AgentModelError(
                    f"模型响应 workload 不匹配：期望 {workload}，实际 {envelope.workload}",
                    category="invalid_response",
                    retryable=False,
                )
            if envelope.request_id != request_id:
                raise AgentModelError(
                    "模型响应 request_id 不匹配",
                    category="invalid_response",
                    retryable=False,
                )
            self._record_codex_identifiers(request_id, envelope.thread_id, envelope.turn_id)
            decision_raw = envelope.decision.model_dump(mode="python")
        except AgentModelError:
            self._record_step(workload, request_id, context_hash, "failed", "invalid_response", latency_ms)
            raise
        except Exception as exc:
            self._record_step(workload, request_id, context_hash, "failed", "validation_error", latency_ms)
            raise AgentModelError(
                f"模型响应校验失败：{exc}",
                category="validation_error",
                retryable=False,
            ) from exc

        # 4. 本地二次 Pydantic 校验
        try:
            validated = response_type.model_validate(decision_raw)
        except Exception as exc:
            self._record_step(workload, request_id, context_hash, "failed", "validation_error", latency_ms)
            raise AgentModelError(
                f"模型响应校验失败：{exc}",
                category="validation_error",
                retryable=False,
            ) from exc

        # 5. 记录安全调用元数据
        self._record_step(workload, request_id, context_hash, "success", "success", latency_ms)
        return validated

    def _record_codex_identifiers(
        self,
        request_id: str,
        thread_id: str | None,
        turn_id: str | None,
    ) -> None:
        if not thread_id and not turn_id:
            return
        from center.backend.app.models import AgentCodexRun

        session = self._session_factory()
        try:
            record = session.get(AgentCodexRun, request_id)
            if record is None:
                return
            record.thread_id = thread_id
            record.turn_id = turn_id
            session.commit()
        finally:
            close = getattr(session, "close", None)
            if callable(close):
                close()

    def _reserve_call_budget(self) -> bool:
        repo = self._repository
        if repo is not None:
            return bool(
                repo.reserve_model_call(
                    self._session_id,
                    max_calls=MAX_CALLS_PER_SESSION,
                )
            )
        from center.backend.app.agents.repository import AgentRuntimeRepository

        session = self._session_factory()
        try:
            return AgentRuntimeRepository(session).reserve_model_call(
                self._session_id,
                max_calls=MAX_CALLS_PER_SESSION,
            )
        finally:
            close = getattr(session, "close", None)
            if callable(close):
                close()

    def _record_step(
        self,
        workload: str,
        request_id: str,
        context_hash: str,
        result: str,
        error_category: str,
        latency_ms: int,
    ) -> None:
        repo = self._repository
        if repo is not None:
            repo.record_model_call_step(
                session_id=self._session_id,
                workload=workload,
                request_id=request_id,
                context_hash=context_hash,
                result=result,
                error_category=error_category,
                latency_ms=latency_ms,
            )


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------


def _default_transport(url: str, headers: dict[str, str], body: bytes, timeout: int) -> dict[str, Any]:
    import urllib.request as _request

    http_request = _request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _request.urlopen(http_request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Try to read error body for more context
        try:
            error_body = exc.read().decode("utf-8")
        except Exception:
            error_body = ""
        raise  # re-raise so caller can classify by status code
    except json.JSONDecodeError as exc:
        raise AgentModelError(
            "模型响应格式错误：无法解析 JSON", category="invalid_response", retryable=False
        ) from exc


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------


def _classify_http_error(status_code: int) -> AgentModelError:
    if status_code == 402:
        return AgentModelError(
            "模型调用余额不足，请联系管理员充值", category="insufficient_balance", retryable=False
        )
    if status_code == 429:
        return AgentModelError(
            "模型服务暂时不可用（限流）", category="upstream_rate_limited", retryable=True
        )
    if status_code in (500, 502):
        return AgentModelError(
            "模型服务暂时不可用", category="upstream_failed", retryable=True
        )
    if status_code == 503:
        return AgentModelError(
            "模型路由不可用", category="routing_unavailable", retryable=True
        )
    if status_code >= 500:
        return AgentModelError(
            "模型服务暂时不可用", category="upstream_failed", retryable=True
        )
    if status_code in (401, 403):
        return AgentModelError(
            "模型服务授权失败", category="auth_error", retryable=False
        )
    return AgentModelError(
        f"模型服务请求失败（HTTP {status_code}）", category="upstream_request_rejected", retryable=False
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
