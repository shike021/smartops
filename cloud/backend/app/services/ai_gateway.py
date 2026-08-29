"""Cloud AI Gateway —— 按 workload 生成 Prompt、调用上游、Pydantic 校验响应。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Protocol
from urllib import request
from urllib.error import HTTPError, URLError

from aiops_common.agent_contracts import (
    AgentWorkload,
    DiagnosisResult,
    ExecutionTaskPlan,
    InteractionDecision,
    RiskProposal,
    SupervisorDecision,
)
from aiops_common.agent_prompts import agent_system_prompt
from aiops_common.diagnosis_instructions import diagnosis_system_prompt


CloudAITransport = Callable[[str, dict[str, str], dict[str, Any], int], dict[str, Any]]

# 每个 workload 对应的 Pydantic 校验模型
_WORKLOAD_RESPONSE_TYPE: dict[AgentWorkload, type[SupervisorDecision | DiagnosisResult | InteractionDecision | ExecutionTaskPlan | RiskProposal]] = {
    "ops_supervisor": SupervisorDecision,
    "incident_diagnosis": DiagnosisResult,
    "operator_interaction": InteractionDecision,
    "execution_task_planning": ExecutionTaskPlan,
    "execution_risk_assessment": RiskProposal,
}

_CODEX_PAYLOAD_FIELD = "payload_json"
_CODEX_OUTPUT_ENVELOPE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {_CODEX_PAYLOAD_FIELD: {"type": "string"}},
    "required": [_CODEX_PAYLOAD_FIELD],
    "additionalProperties": False,
}
_CODEX_OUTPUT_ENVELOPE_INSTRUCTIONS = (
    "\n\nCODEX APP SERVER OUTPUT ENVELOPE\n"
    "The transport schema is a compatibility envelope. Do not return the workload object directly. "
    "Serialize the complete workload JSON object described above as the string value of payload_json. "
    "The outer response must contain only payload_json, without Markdown or surrounding prose."
)
_JSON_OBJECT_SCHEMA_INSTRUCTIONS = (
    "\n\nEXACT JSON SCHEMA\n"
    "Return one JSON object that validates exactly against the schema below. "
    "Do not add undeclared fields and satisfy all required fields and value constraints:\n"
)
_STRUCTURED_OUTPUT_RETRY_INSTRUCTIONS = (
    "\n\nPrevious response failed SmartOps structured-output validation. "
    "Generate a new response from the original task context and follow the required schema exactly. "
    "Do not quote, explain, or repeat the previous response."
)


class CloudAIProviderError(Exception):
    def __init__(
        self,
        detail: str,
        *,
        status_code: int | None = None,
        retryable: bool | None = None,
        category: str | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.retryable = retryable if retryable is not None else status_code in {408, 429, 500, 502, 503, 504}
        self._category = category

    @property
    def category(self) -> str:
        if self._category is not None:
            return self._category
        if self.status_code == 429:
            return "upstream_rate_limited"
        if self.status_code == 402:
            return "insufficient_balance"
        if self.status_code and self.status_code >= 500:
            return "upstream_server_error"
        if self.status_code and self.status_code >= 400:
            return "upstream_request_rejected"
        if self.retryable:
            return "upstream_network_error"
        return "upstream_response_invalid"


class CloudAIProvider(Protocol):
    def analyze(self, context: dict[str, Any]) -> dict[str, Any]:
        ...

    def audit_metadata(self) -> dict[str, str]:
        ...


@dataclass(frozen=True)
class OpenAICompatibleCloudAIConfig:
    endpoint: str
    api_key: str
    model: str = "default"
    timeout_seconds: int = 30
    structured_output_mode: str = "json_object"


class OpenAICompatibleCloudAIProvider:
    def __init__(self, config: OpenAICompatibleCloudAIConfig, transport: CloudAITransport | None = None) -> None:
        self.config = config
        self.transport = transport or default_cloud_ai_transport

    def analyze(self, context: dict[str, Any], *, workload: AgentWorkload = "incident_diagnosis", skip_validation: bool = False) -> dict[str, Any]:
        return self.analyze_with_usage(context, workload=workload, skip_validation=skip_validation)[0]

    def analyze_with_usage(
        self,
        context: dict[str, Any],
        *,
        workload: AgentWorkload = "incident_diagnosis",
        skip_validation: bool = False,
        strict_validation: bool = False,
    ) -> tuple[dict[str, Any], dict[str, int | None]]:
        aggregate_usage: dict[str, int | None] = {
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
        }
        max_attempts = 2 if strict_validation and not skip_validation else 1
        for attempt in range(max_attempts):
            response_payload = self.transport(
                _chat_completion_url(self.config.endpoint),
                {
                    "Authorization": f"Bearer {self.config.api_key}",
                    "Content-Type": "application/json",
                },
                self._build_request(
                    context,
                    workload,
                    include_contract_schema=not skip_validation,
                    contract_retry=attempt > 0,
                ),
                self.config.timeout_seconds,
            )
            aggregate_usage = _sum_usage(aggregate_usage, _usage(response_payload))
            if skip_validation:
                return normalize_cloud_ai_analysis(response_payload), aggregate_usage
            try:
                parsed = _parse_and_validate(
                    response_payload,
                    workload,
                    strict_validation=strict_validation,
                    context=context,
                )
                return parsed, aggregate_usage
            except CloudAIProviderError as exc:
                if attempt == 0 and exc.category == "upstream_response_invalid":
                    continue
                raise
        raise AssertionError("unreachable structured response retry state")

    def audit_metadata(self) -> dict[str, str]:
        return {
            "provider": "openai_compatible",
            "model_alias": self.config.model,
        }

    def _build_request(
        self,
        context: dict[str, Any],
        workload: AgentWorkload,
        *,
        include_contract_schema: bool = False,
        contract_retry: bool = False,
    ) -> dict[str, Any]:
        system_prompt = _system_prompt(workload)
        if include_contract_schema and self.config.structured_output_mode == "json_object":
            system_prompt += _JSON_OBJECT_SCHEMA_INSTRUCTIONS + json.dumps(
                _WORKLOAD_RESPONSE_TYPE[workload].model_json_schema(),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        if contract_retry:
            system_prompt += _STRUCTURED_OUTPUT_RETRY_INSTRUCTIONS
        req: dict[str, Any] = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False, sort_keys=True)},
            ],
        }
        if self.config.structured_output_mode == "json_schema":
            schema = _WORKLOAD_RESPONSE_TYPE[workload].model_json_schema()
            req["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": workload, "strict": True, "schema": schema},
            }
        else:
            req["response_format"] = {"type": "json_object"}
        return req


class CodexAppServerCloudAIProvider:
    """Structured-output provider backed by a ChatGPT-authenticated App Server."""

    def __init__(
        self,
        runtime: Any,
        model: str,
        *,
        reasoning_effort: str | None = None,
        service_tier: str | None = None,
        timeout_seconds: int = 90,
    ) -> None:
        self.runtime = runtime
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.service_tier = service_tier
        self.timeout_seconds = timeout_seconds

    def analyze(self, context: dict[str, Any], *, workload: AgentWorkload = "incident_diagnosis", skip_validation: bool = False) -> dict[str, Any]:
        return self.analyze_with_usage(context, workload=workload, skip_validation=skip_validation)[0]

    def analyze_with_usage(
        self,
        context: dict[str, Any],
        *,
        workload: AgentWorkload = "incident_diagnosis",
        skip_validation: bool = False,
        strict_validation: bool = False,
    ) -> tuple[dict[str, Any], dict[str, int | None]]:
        from cloud.backend.app.services.codex_app_server import CodexAppServerError

        if skip_validation:
            response_schema = {
                "type": "object",
                "properties": {"summary": {"type": "string"}},
                "required": ["summary"],
                "additionalProperties": False,
            }
            instructions = _system_prompt(workload)
        else:
            # Codex App Server currently rejects the nested Pydantic schema used
            # by DiagnosisResult (refs, nullable branches and bounded mappings).
            # Keep transport structured with a minimal envelope, then apply the
            # unchanged workload Pydantic contract below so validation remains
            # fail-closed before any response reaches Center.
            response_schema = _CODEX_OUTPUT_ENVELOPE_SCHEMA
            workload_schema = json.dumps(
                _WORKLOAD_RESPONSE_TYPE[workload].model_json_schema(),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            instructions = (
                _system_prompt(workload)
                + _CODEX_OUTPUT_ENVELOPE_INSTRUCTIONS
                + "\nThe decoded payload_json must validate exactly against this JSON Schema; "
                + "do not add fields that are not declared by the schema:\n"
                + workload_schema
            )
        aggregate_usage: dict[str, int | None] = {
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
        }
        for attempt in range(2):
            try:
                payload, usage = self.runtime.analyze(
                    model=self.model,
                    context=context,
                    workload=workload,
                    output_schema=response_schema,
                    instructions=instructions,
                    timeout_seconds=self.timeout_seconds,
                    reasoning_effort=self.reasoning_effort,
                    service_tier=self.service_tier,
                )
            except CodexAppServerError as exc:
                raise CloudAIProviderError(
                    exc.detail,
                    retryable=exc.retryable,
                    category=exc.category,
                ) from exc
            aggregate_usage = _sum_usage(aggregate_usage, usage)
            if skip_validation:
                return normalize_cloud_ai_analysis(payload), aggregate_usage
            try:
                decision = _parse_and_validate(
                    _unwrap_codex_output_envelope(payload),
                    workload,
                    strict_validation=strict_validation,
                    context=context,
                )
                return decision, aggregate_usage
            except CloudAIProviderError as exc:
                if attempt == 0 and exc.category == "upstream_response_invalid":
                    continue
                raise
        raise AssertionError("unreachable structured response retry state")

    def audit_metadata(self) -> dict[str, str]:
        return {"provider": "codex_app_server", "model_alias": self.model}


def _sum_usage(
    aggregate: dict[str, int | None],
    current: dict[str, int | None],
) -> dict[str, int | None]:
    summed: dict[str, int | None] = {}
    for key in aggregate:
        value = current.get(key)
        summed[key] = (
            (aggregate.get(key) or 0) + value
            if isinstance(value, int) and not isinstance(value, bool)
            else aggregate.get(key)
        )
    return summed


def _unwrap_codex_output_envelope(payload: dict[str, Any]) -> dict[str, Any]:
    serialized = payload.get(_CODEX_PAYLOAD_FIELD)
    if not isinstance(serialized, str) or not serialized or len(serialized) > 1_000_000:
        raise CloudAIProviderError(
            "managed AI structured response envelope invalid",
            retryable=False,
            category="upstream_response_invalid",
        )
    try:
        decoded = json.loads(serialized)
    except json.JSONDecodeError as exc:
        raise CloudAIProviderError(
            "managed AI structured response envelope invalid",
            retryable=False,
            category="upstream_response_invalid",
        ) from exc
    if not isinstance(decoded, dict):
        raise CloudAIProviderError(
            "managed AI structured response envelope invalid",
            retryable=False,
            category="upstream_response_invalid",
        )
    return decoded


# ---------------------------------------------------------------------------
# Per-workload system prompts
# ---------------------------------------------------------------------------


def _system_prompt(workload: AgentWorkload) -> str:
    return agent_system_prompt(workload)


# ---------------------------------------------------------------------------
# Response parsing and Pydantic validation
# ---------------------------------------------------------------------------


def _parse_and_validate(
    payload: dict[str, Any],
    workload: AgentWorkload,
    *,
    strict_validation: bool = False,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """从上游响应中提取 JSON 并用对应 Pydantic 模型校验。

    校验失败时回退到旧的 normalize_cloud_ai_analysis 以保证向后兼容；
    strict 校验（Agent 请求）失败即失败关闭，不回退。
    """
    content_obj = _extract_content(payload)
    response_type = _WORKLOAD_RESPONSE_TYPE.get(workload)
    if response_type is not None:
        try:
            validated = response_type.model_validate(content_obj)
            result = validated.model_dump()
        except Exception as exc:
            if strict_validation:
                raise CloudAIProviderError(
                    "managed AI structured response validation failed",
                    retryable=False,
                ) from exc
            return normalize_cloud_ai_analysis(payload)
        if strict_validation and workload == "incident_diagnosis":
            try:
                _validate_diagnosis_quality(result, context or {})
            except CloudAIProviderError:
                raise
            except Exception as exc:
                raise CloudAIProviderError(
                    "managed AI diagnosis quality validation failed",
                    retryable=False,
                ) from exc
        if strict_validation and workload == "execution_task_planning":
            try:
                _validate_execution_task_plan(result, context or {})
            except CloudAIProviderError:
                raise
            except Exception as exc:
                raise CloudAIProviderError(
                    "managed AI execution task quality validation failed",
                    retryable=False,
                ) from exc
        if strict_validation and workload == "execution_risk_assessment":
            try:
                _validate_execution_risk_proposal(result, context or {})
            except CloudAIProviderError:
                raise
            except Exception as exc:
                raise CloudAIProviderError(
                    "managed AI execution risk quality validation failed",
                    retryable=False,
                ) from exc
        return result
    return normalize_cloud_ai_analysis(payload)


def _validate_execution_task_plan(decision: dict[str, Any], context: dict[str, Any]) -> None:
    from aiops_common.safe_text import assert_no_secret_material

    assert_no_secret_material(decision, path="execution_task_plan")
    assets = {
        str(item.get("asset_id")): item
        for item in (context.get("asset_catalog") or [])
        if isinstance(item, dict) and item.get("asset_id")
    }
    capabilities = {
        str(item.get("tool_name")): item
        for item in (context.get("capability_catalog") or context.get("tool_catalog") or [])
        if isinstance(item, dict) and item.get("tool_name")
    }
    legacy_playbooks = {
        str(item.get("playbook_id")): item
        for item in (context.get("playbook_catalog") or [])
        if isinstance(item, dict) and item.get("playbook_id")
    }
    asset_id = str(decision.get("asset_id") or "")
    playbook_id = str(decision.get("playbook_id") or "")
    tool_name = str(decision.get("tool_name") or playbook_id)
    outcome = str(decision.get("outcome") or "")
    asset = assets.get(asset_id) if asset_id else None
    capability = capabilities.get(tool_name) or legacy_playbooks.get(tool_name)
    if asset_id and asset is None:
        raise CloudAIProviderError("execution task selected an unknown asset", retryable=False)
    resolved_asset_id = context.get("resolved_asset_id")
    if resolved_asset_id and asset_id and asset_id != str(resolved_asset_id):
        raise CloudAIProviderError("execution task replaced the resolved asset", retryable=False)
    if outcome == "unsupported":
        if tool_name:
            raise CloudAIProviderError("unsupported execution task selected an execution tool", retryable=False)
        return
    if outcome == "clarification":
        if tool_name:
            raise CloudAIProviderError("clarification execution task selected an execution tool", retryable=False)
        return
    if asset is None:
        raise CloudAIProviderError("execution task selected an unknown asset", retryable=False)
    if capability is None:
        raise CloudAIProviderError("execution task selected an unknown execution tool", retryable=False)
    supported_types = {str(value) for value in (capability.get("asset_types") or [])}
    if "*" not in supported_types and str(asset.get("asset_type") or "") not in supported_types:
        raise CloudAIProviderError("execution task selected an incompatible execution tool", retryable=False)


def _validate_execution_risk_proposal(decision: dict[str, Any], context: dict[str, Any]) -> None:
    from aiops_common.safe_text import assert_no_secret_material

    assert_no_secret_material(decision, path="execution_risk_proposal")
    plan = context.get("plan")
    if not isinstance(plan, dict):
        raise CloudAIProviderError(
            "execution risk context is missing the immutable plan",
            retryable=False,
        )
    allowed_asset_ids = {
        str(asset_id)
        for asset_id in (plan.get("asset_ids") or [])
        if isinstance(asset_id, str) and asset_id
    }
    affected_asset_ids = {
        str(asset_id)
        for asset_id in (decision.get("affected_assets") or [])
        if isinstance(asset_id, str) and asset_id
    }
    if not affected_asset_ids.issubset(allowed_asset_ids):
        raise CloudAIProviderError(
            "execution risk proposal referenced assets outside the immutable plan",
            retryable=False,
        )


def _validate_diagnosis_quality(decision: dict[str, Any], context: dict[str, Any]) -> None:
    """Deterministic response-quality checks for ``incident_diagnosis``.

    Runs under strict validation for agent-originated requests and only when the
    sent context is a real ``DiagnosisContext`` (carries ``dynamic_evidence``).
    Rejects credential echo, fabricated evidence references, and observation
    requests outside the incident scope or unknown templates.
    """
    from aiops_common.safe_text import assert_no_secret_material

    assert_no_secret_material(decision, path="diagnosis_result")
    dynamic = context.get("dynamic_evidence")
    if not isinstance(dynamic, dict) or "events" not in dynamic:
        return
    events = dynamic.get("events") or []
    allowed_evidence = {
        str(item.get("evidence_id"))
        for item in events
        if isinstance(item, dict) and item.get("evidence_id")
    }
    assets = dynamic.get("assets") or []
    asset_types = {
        str(item.get("asset_id")): str(item.get("asset_type"))
        for item in assets
        if isinstance(item, dict) and item.get("asset_id")
    }
    cited = [
        str(item.get("evidence_id"))
        for item in (decision.get("evidence") or [])
        if isinstance(item, dict) and item.get("evidence_id")
    ]
    unknown = sorted(set(cited) - allowed_evidence)
    if unknown:
        raise CloudAIProviderError(
            "diagnosis cited evidence outside the supplied context",
            retryable=False,
        )
    capabilities = context.get("capabilities")
    if not isinstance(capabilities, dict):
        return
    templates = {
        str(item.get("template_id")): item
        for item in (capabilities.get("observation_templates") or [])
        if isinstance(item, dict) and item.get("template_id")
    }
    requested = decision.get("requested_observation")
    if not isinstance(requested, dict):
        return
    template_id = str(requested.get("template_id") or "")
    template = templates.get(template_id)
    if template is None:
        raise CloudAIProviderError(
            "diagnosis requested an unregistered observation template",
            retryable=False,
        )
    requested_assets = [str(asset_id) for asset_id in (requested.get("asset_ids") or [])]
    if not requested_assets or not set(requested_assets).issubset(set(asset_types)):
        raise CloudAIProviderError(
            "diagnosis requested observation outside the incident asset scope",
            retryable=False,
        )
    target_types = {
        str(target_type)
        for target_type in (template.get("target_asset_types") or [])
    }
    if any(asset_types.get(asset_id) not in target_types for asset_id in requested_assets):
        raise CloudAIProviderError(
            "observation template is incompatible with a requested asset",
            retryable=False,
        )


def _extract_content(payload: dict[str, Any]) -> dict[str, Any]:
    """从 OpenAI 兼容响应中提取 message content。"""
    if "choices" not in payload:
        return _ensure_dict(payload)

    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise CloudAIProviderError("managed AI response does not contain choices")

    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        raise CloudAIProviderError("managed AI response choice does not contain a message")

    content = message.get("content")
    if isinstance(content, dict):
        return content
    if not isinstance(content, str):
        raise CloudAIProviderError("managed AI response message content is not JSON text")

    try:
        return _ensure_dict(json.loads(content))
    except json.JSONDecodeError as exc:
        raise CloudAIProviderError("managed AI response message content is not valid JSON") from exc


def _ensure_dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CloudAIProviderError("managed AI analysis payload must be an object")
    return value


# ---------------------------------------------------------------------------
# Legacy normalization (kept for backward compatibility)
# ---------------------------------------------------------------------------


def normalize_cloud_ai_analysis(payload: dict[str, Any]) -> dict[str, Any]:
    """旧版标准化函数，用于非结构化模型响应和测试兼容。"""
    if "choices" not in payload:
        return _analysis_object(payload)

    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise CloudAIProviderError("managed AI response does not contain choices")

    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        raise CloudAIProviderError("managed AI response choice does not contain a message")

    content = message.get("content")
    if isinstance(content, dict):
        return _analysis_object(content)
    if not isinstance(content, str):
        raise CloudAIProviderError("managed AI response message content is not JSON text")

    try:
        return _analysis_object(json.loads(content))
    except json.JSONDecodeError as exc:
        raise CloudAIProviderError("managed AI response message content is not valid JSON") from exc


def _analysis_object(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise CloudAIProviderError("managed AI analysis payload must be an object")
    return {
        "summary": str(payload.get("summary") or ""),
        "severity": str(payload.get("severity") or "medium"),
        "confidence": _confidence_value(payload.get("confidence")),
        "possible_causes": _list_value(payload.get("possible_causes")),
        "evidence": _list_value(payload.get("evidence")),
        "suggested_actions": _list_value(payload.get("suggested_actions")),
        "recommended_playbooks": _list_value(payload.get("recommended_playbooks")),
        "need_human_approval": bool(payload.get("need_human_approval")),
    }


def _confidence_value(value: Any) -> float:
    labels = {"low": 0.35, "medium": 0.65, "high": 0.9}
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in labels:
            return labels[normalized]
        try:
            numeric = float(normalized)
        except ValueError:
            return 0.0
    else:
        try:
            numeric = float(value or 0)
        except (TypeError, ValueError):
            return 0.0
    return max(0.0, min(1.0, numeric))


def _list_value(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if value is None:
        return []
    return [value]


# ---------------------------------------------------------------------------
# Transport and helpers
# ---------------------------------------------------------------------------


def default_cloud_ai_transport(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    http_request = request.Request(url, data=body, headers=headers, method="POST")
    try:
        with request.urlopen(http_request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise CloudAIProviderError(f"managed AI provider returned HTTP {exc.code}", status_code=exc.code) from exc
    except URLError as exc:
        raise CloudAIProviderError(f"managed AI provider request failed: {exc.reason}", retryable=True) from exc
    except json.JSONDecodeError as exc:
        raise CloudAIProviderError("managed AI provider returned invalid JSON", retryable=False) from exc


def _chat_completion_url(endpoint: str) -> str:
    normalized = endpoint.split("?", maxsplit=1)[0].rstrip("/")
    if normalized.endswith("/chat/completions"):
        return normalized
    return f"{normalized}/chat/completions"


def _usage(payload: dict[str, Any]) -> dict[str, int | None]:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}

    def as_int(value: Any) -> int | None:
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return None

    return {
        "prompt_tokens": as_int(usage.get("prompt_tokens")),
        "completion_tokens": as_int(usage.get("completion_tokens")),
        "total_tokens": as_int(usage.get("total_tokens")),
    }
