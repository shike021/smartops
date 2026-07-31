from __future__ import annotations

import pytest

from cloud.backend.app.services.ai_gateway import (
    OpenAICompatibleCloudAIConfig,
    OpenAICompatibleCloudAIProvider,
    normalize_cloud_ai_analysis,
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
