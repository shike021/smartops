from __future__ import annotations

import json

import pytest

from cloud.backend.app.services.ai_gateway import (
    CloudAIProviderError,
    OpenAICompatibleCloudAIConfig,
    OpenAICompatibleCloudAIProvider,
    normalize_cloud_ai_analysis,
)


def test_cloud_ai_prompt_plans_execution_task_without_commands() -> None:
    captured: dict[str, object] = {}

    def transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        captured["payload"] = payload
        return {
            "outcome": "planned",
            "asset_id": "asset_nginx_1",
            "objective": "验证生产区 Nginx 主站配置完整性",
            "details": ["读取配置状态", "运行受控配置检测", "记录验证结果"],
            "playbook_id": "nginx_config_test",
        }

    provider = OpenAICompatibleCloudAIProvider(
        OpenAICompatibleCloudAIConfig(endpoint="https://provider.example/v1", api_key="secret", model="ops-model"),
        transport=transport,
    )
    result = provider.analyze(
        {
            "task_description": "检查生产区 Nginx 主站配置",
            "resolved_asset_id": None,
            "asset_catalog": [{"asset_id": "asset_nginx_1", "asset_type": "nginx"}],
            "playbook_catalog": [{"playbook_id": "nginx_config_test", "asset_types": ["nginx"]}],
        },
        workload="execution_task_planning",
    )

    payload = captured["payload"]
    assert isinstance(payload, dict)
    messages = payload["messages"]
    assert isinstance(messages, list)
    assert "registered execution tool" in messages[0]["content"]
    assert "Never return shell commands" in messages[0]["content"]
    assert "unsupported" in messages[0]["content"]
    assert "For outcome=planned" in messages[0]["content"]
    assert "reason must be an empty string" in messages[0]["content"]
    assert "clarification_question must be null" in messages[0]["content"]
    assert "For outcome=clarification" in messages[0]["content"]
    assert "For outcome=unsupported" in messages[0]["content"]
    assert result["asset_id"] == "asset_nginx_1"


def test_openai_compatible_strict_planning_retries_with_schema_without_echoing_invalid_output() -> None:
    payloads: list[dict[str, object]] = []

    def transport(
        url: str,
        headers: dict[str, str],
        payload: dict[str, object],
        timeout: int,
    ) -> dict[str, object]:
        payloads.append(payload)
        if len(payloads) == 1:
            content = {
                "outcome": "planned",
                "asset_id": "asset_000001",
                "objective": "查看目标主机磁盘使用量",
                "details": ["读取文件系统容量和使用率"],
                "tool_name": "unknown.tool.v1",
                "playbook_id": None,
                "reason": "",
                "clarification_question": None,
                "diagnostic_marker": "invalid-output-must-not-be-echoed",
            }
            usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        else:
            content = {
                "outcome": "planned",
                "asset_id": "asset_000001",
                "objective": "查看目标主机磁盘使用量",
                "details": ["读取文件系统容量和使用率"],
                "tool_name": "codex.agent.v1",
                "playbook_id": None,
                "reason": "",
                "clarification_question": None,
            }
            usage = {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}
        return {
            "choices": [{"message": {"content": json.dumps(content)}}],
            "usage": usage,
        }

    provider = OpenAICompatibleCloudAIProvider(
        OpenAICompatibleCloudAIConfig(
            endpoint="https://openrouter.example/v1",
            api_key="secret",
            model="ops-model",
            structured_output_mode="json_object",
        ),
        transport=transport,
    )

    result, usage = provider.analyze_with_usage(
        {
            "task_description": "查看目标 Linux 主机硬盘容量和使用量",
            "resolved_asset_id": "asset_000001",
            "asset_catalog": [{"asset_id": "asset_000001", "asset_type": "linux"}],
            "capability_catalog": [
                {"tool_name": "codex.agent.v1", "asset_types": ["linux"]}
            ],
        },
        workload="execution_task_planning",
        strict_validation=True,
    )

    assert result["tool_name"] == "codex.agent.v1"
    assert usage == {"prompt_tokens": 30, "completion_tokens": 15, "total_tokens": 45}
    assert len(payloads) == 2
    first_system = payloads[0]["messages"][0]["content"]
    second_system = payloads[1]["messages"][0]["content"]
    assert "EXACT JSON SCHEMA" in first_system
    assert '"tool_name"' in first_system
    assert "Previous response failed" in second_system
    assert "invalid-output-must-not-be-echoed" not in second_system


def test_strict_planning_accepts_wildcard_codex_agent_capability() -> None:
    def transport(
        url: str,
        headers: dict[str, str],
        payload: dict[str, object],
        timeout: int,
    ) -> dict[str, object]:
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "outcome": "planned",
                                "asset_id": "asset_000001",
                                "objective": "查看目标主机磁盘使用量",
                                "details": ["读取文件系统容量和使用率"],
                                "tool_name": "codex.agent.v1",
                                "playbook_id": None,
                                "reason": "",
                                "clarification_question": None,
                            }
                        )
                    }
                }
            ]
        }

    provider = OpenAICompatibleCloudAIProvider(
        OpenAICompatibleCloudAIConfig(
            endpoint="https://openrouter.example/v1",
            api_key="secret",
            model="ops-model",
            structured_output_mode="json_object",
        ),
        transport=transport,
    )

    result = provider.analyze_with_usage(
        {
            "task_description": "查看目标 Linux 主机硬盘容量和使用量",
            "resolved_asset_id": "asset_000001",
            "asset_catalog": [{"asset_id": "asset_000001", "asset_type": "linux"}],
            "capability_catalog": [
                {"tool_name": "codex.agent.v1", "asset_types": ["*"]}
            ],
        },
        workload="execution_task_planning",
        strict_validation=True,
    )[0]

    assert result["tool_name"] == "codex.agent.v1"


def test_cloud_ai_risk_prompt_requires_exact_plan_asset_ids() -> None:
    captured: dict[str, object] = {}

    def transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        captured["payload"] = payload
        return {
            "suggested_risk": "R0",
            "risk_reasons": ["仅执行只读磁盘使用量检查"],
            "affected_assets": ["asset_000001"],
            "change_scope": "读取文件系统使用量",
            "possible_failures": ["目标主机不可达"],
            "required_approval_role": None,
            "uncertainties": [],
        }

    provider = OpenAICompatibleCloudAIProvider(
        OpenAICompatibleCloudAIConfig(endpoint="https://provider.example/v1", api_key="secret", model="ops-model"),
        transport=transport,
    )
    result = provider.analyze(
        {"plan": {"asset_ids": ["asset_000001"]}},
        workload="execution_risk_assessment",
    )

    payload = captured["payload"]
    assert isinstance(payload, dict)
    messages = payload["messages"]
    assert isinstance(messages, list)
    assert "affected_assets" in messages[0]["content"]
    assert "exact asset IDs from plan.asset_ids" in messages[0]["content"]
    assert "without hostnames, labels, explanations, or parentheses" in messages[0]["content"]
    assert result["affected_assets"] == ["asset_000001"]


def test_cloud_ai_strict_risk_validation_rejects_decorated_asset_ids() -> None:
    def transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        return {
            "suggested_risk": "R0",
            "risk_reasons": ["仅执行只读磁盘使用量检查"],
            "affected_assets": ["asset_000001（wings-97）"],
            "change_scope": "读取文件系统使用量",
            "possible_failures": ["目标主机不可达"],
            "required_approval_role": None,
            "uncertainties": [],
        }

    provider = OpenAICompatibleCloudAIProvider(
        OpenAICompatibleCloudAIConfig(endpoint="https://provider.example/v1", api_key="secret", model="ops-model"),
        transport=transport,
    )

    with pytest.raises(CloudAIProviderError, match="outside the immutable plan"):
        provider.analyze_with_usage(
            {"plan": {"asset_ids": ["asset_000001"]}},
            workload="execution_risk_assessment",
            strict_validation=True,
        )


@pytest.mark.parametrize(
    ("confidence", "expected"),
    [
        (0.86, 0.86),
        ("0.72", 0.72),
        ("low", 0.35),
        ("medium", 0.65),
        ("high", 0.9),
        ("unknown", 0.0),
        (1.5, 1.0),
        (-0.2, 0.0),
    ],
)
def test_normalize_cloud_ai_analysis_accepts_provider_confidence_variants(
    confidence: object,
    expected: float,
) -> None:
    normalized = normalize_cloud_ai_analysis(
        {
            "summary": "测试分析",
            "severity": "medium",
            "confidence": confidence,
        }
    )

    assert normalized["confidence"] == expected


def test_cloud_ai_prompt_keeps_operator_chat_read_only_and_chinese() -> None:
    captured: dict[str, object] = {}

    def transport(url: str, headers: dict[str, str], payload: dict[str, object], timeout: int) -> dict[str, object]:
        captured["payload"] = payload
        return {"summary": "证据不足", "severity": "unknown", "confidence": "low"}

    provider = OpenAICompatibleCloudAIProvider(
        OpenAICompatibleCloudAIConfig(endpoint="https://provider.example/v1", api_key="secret", model="ops-model"),
        transport=transport,
    )
    provider.analyze({"task": "operator_chat", "user_message": "介绍 SmartOps"}, workload="operator_interaction", skip_validation=True)

    payload = captured["payload"]
    assert isinstance(payload, dict)
    messages = payload["messages"]
    assert isinstance(messages, list)
    assert "read-only" in messages[0]["content"]
    assert "never claim an action was performed" in messages[0]["content"].lower()
    assert "Simplified Chinese" in messages[0]["content"]
