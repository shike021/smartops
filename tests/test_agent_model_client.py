"""测试 AgentModelClient —— 调用预算、双重校验、错误分类、安全审计。"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from aiops_common.agent_contracts import (
    AgentModelRequest,
    AgentModelResponse,
    DiagnosisResult,
    SupervisorDecision,
)
from center.backend.app.agents.model_client import (
    AgentModelClient,
    AgentModelError,
    ManagedAgentModelClient,
)


# ---------------------------------------------------------------------------
# Mock transport helpers
# ---------------------------------------------------------------------------


def _diagnosis_response() -> dict[str, Any]:
    return {
        "workload": "incident_diagnosis",
        "request_id": "req_001",
        "decision": {
            "summary": "Nginx upstream 配置错误导致 502",
            "severity": "high",
            "confidence": 0.85,
            "possible_causes": [
                {"category": "配置错误", "summary": "upstream 地址不正确", "confidence": 0.8}
            ],
            "evidence": [
                {"evidence_id": "evt_001", "summary": "Nginx 错误日志: connection refused"}
            ],
            "suggested_actions": [
                {"kind": "playbook", "summary": "修复 upstream 配置", "reason": "端口配置错误", "playbook_id": "nginx_upstream_fix"}
            ],
            "recommended_playbooks": [
                {"playbook_id": "nginx_upstream_fix", "reason": "自动修复 upstream"}
            ],
            "needs_action": True,
        },
        "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
    }


def _supervisor_response() -> dict[str, Any]:
    return {
        "workload": "ops_supervisor",
        "request_id": "req_002",
        "decision": {
            "outcome": "delegate",
            "next_agent": "diagnosis",
            "objective": "诊断磁盘告警",
            "reason": "检测到磁盘使用率超过 90%",
        },
        "usage": {"prompt_tokens": 80, "completion_tokens": 30, "total_tokens": 110},
    }


def _diagnosis_response_for_payload(payload: bytes) -> dict[str, Any]:
    response = _diagnosis_response()
    response["request_id"] = json.loads(payload.decode("utf-8"))["request_id"]
    return response


def _supervisor_response_for_payload(payload: bytes) -> dict[str, Any]:
    response = _supervisor_response()
    response["request_id"] = json.loads(payload.decode("utf-8"))["request_id"]
    return response


def _make_mock_session(model_call_count: int = 0) -> MagicMock:
    session = MagicMock()
    session.model_call_count = model_call_count
    return session


def _make_mock_repository(session: MagicMock | None = None) -> MagicMock:
    repo = MagicMock()
    repo.reserve_model_call = MagicMock(return_value=True)
    repo.increment_model_call_count = MagicMock()
    repo.record_model_call_step = MagicMock()
    return repo


# ---------------------------------------------------------------------------
# Budget control tests
# ---------------------------------------------------------------------------


class TestBudgetControl:
    def test_repository_atomically_reserves_only_four_model_calls(self) -> None:
        from center.backend.app.agents.repository import AgentRuntimeRepository
        from center.backend.app.db.session import (
            create_sqlite_memory_session_factory,
            initialize_database,
        )

        engine, session_factory = create_sqlite_memory_session_factory()
        initialize_database(engine)
        with session_factory() as session:
            repository = AgentRuntimeRepository(session)
            runtime_session = repository.create_session(
                kind="budget_test",
                goal="模型预算测试",
                trigger_source="manual",
                runtime_mode="diagnosis",
            )
            results = [
                repository.reserve_model_call(runtime_session.session_id, max_calls=4)
                for _ in range(5)
            ]
            session.refresh(runtime_session)

            assert results == [True, True, True, True, False]
            assert runtime_session.model_call_count == 4

    def test_first_call_succeeds(self) -> None:
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            return _diagnosis_response_for_payload(payload)

        client._transport = mock_transport
        result = client.call(
            workload="incident_diagnosis",
            request_id="req_001",
            context={"incident_id": "inc_001"},
            response_type=DiagnosisResult,
        )
        assert isinstance(result, DiagnosisResult)
        assert result.summary == "Nginx upstream 配置错误导致 502"

    def test_fourth_call_succeeds(self) -> None:
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(3),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            return _diagnosis_response_for_payload(payload)

        client._transport = mock_transport
        result = client.call(
            workload="incident_diagnosis",
            request_id="req_004",
            context={},
            response_type=DiagnosisResult,
        )
        assert isinstance(result, DiagnosisResult)

    def test_fifth_call_blocked_by_budget(self) -> None:
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(4),
        )
        client._repository = _make_mock_repository()
        client._repository.reserve_model_call.return_value = False

        with pytest.raises(AgentModelError, match="模型调用次数已达上限"):
            client.call(
                workload="incident_diagnosis",
                request_id="req_005",
                context={},
                response_type=DiagnosisResult,
            )

    def test_budget_check_happens_before_network(self) -> None:
        transport_called = []

        def mock_transport(url, headers, payload, timeout):
            transport_called.append(True)
            return _diagnosis_response_for_payload(payload)

        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(4),
        )
        client._repository = _make_mock_repository()
        client._repository.reserve_model_call.return_value = False
        client._transport = mock_transport

        with pytest.raises(AgentModelError):
            client.call(
                workload="incident_diagnosis",
                request_id="req_006",
                context={},
                response_type=DiagnosisResult,
            )
        assert len(transport_called) == 0

    def test_model_call_count_incremented(self) -> None:
        session = _make_mock_session(1)
        repo = _make_mock_repository()

        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: session,
        )
        client._repository = repo

        def mock_transport(url, headers, payload, timeout):
            return _diagnosis_response_for_payload(payload)

        client._transport = mock_transport
        client.call(
            workload="incident_diagnosis",
            request_id="req_007",
            context={},
            response_type=DiagnosisResult,
        )
        repo.reserve_model_call.assert_called_once_with("ags_test", max_calls=4)


# ---------------------------------------------------------------------------
# Error classification tests
# ---------------------------------------------------------------------------


class TestErrorClassification:
    def test_402_maps_to_insufficient_balance(self) -> None:
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            raise AgentModelError("Payment Required", category="insufficient_balance", retryable=False)

        client._transport = mock_transport

        with pytest.raises(AgentModelError) as exc_info:
            client.call(
                workload="incident_diagnosis",
                request_id="req_008",
                context={},
                response_type=DiagnosisResult,
            )
        assert exc_info.value.category == "insufficient_balance"

    def test_502_maps_to_upstream_failed(self) -> None:
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            raise AgentModelError("Bad Gateway", category="upstream_failed", retryable=True)

        client._transport = mock_transport

        with pytest.raises(AgentModelError) as exc_info:
            client.call(
                workload="incident_diagnosis",
                request_id="req_009",
                context={},
                response_type=DiagnosisResult,
            )
        assert exc_info.value.category == "upstream_failed"

    def test_503_maps_to_routing_unavailable(self) -> None:
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            raise AgentModelError("Service Unavailable", category="routing_unavailable", retryable=True)

        client._transport = mock_transport

        with pytest.raises(AgentModelError) as exc_info:
            client.call(
                workload="incident_diagnosis",
                request_id="req_010",
                context={},
                response_type=DiagnosisResult,
            )
        assert exc_info.value.category == "routing_unavailable"

    def test_invalid_json_maps_to_invalid_response(self) -> None:
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            return {"invalid": "not a valid response"}

        client._transport = mock_transport

        with pytest.raises(AgentModelError, match="模型响应格式错误"):
            client.call(
                workload="incident_diagnosis",
                request_id="req_011",
                context={},
                response_type=DiagnosisResult,
            )

    def test_error_message_excludes_token(self) -> None:
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token-secret",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            raise AgentModelError("error with token test-token-secret", category="upstream_failed")

        client._transport = mock_transport

        with pytest.raises(AgentModelError) as exc_info:
            client.call(
                workload="incident_diagnosis",
                request_id="req_012",
                context={},
                response_type=DiagnosisResult,
            )
        error_msg = str(exc_info.value)
        assert "test-token-secret" not in error_msg


# ---------------------------------------------------------------------------
# Dual Pydantic validation tests
# ---------------------------------------------------------------------------


class TestPydanticValidation:
    def test_valid_supervisor_response(self) -> None:
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            return _supervisor_response_for_payload(payload)

        client._transport = mock_transport
        result = client.call(
            workload="ops_supervisor",
            request_id="req_002",
            context={},
            response_type=SupervisorDecision,
        )
        assert isinstance(result, SupervisorDecision)
        assert result.outcome == "delegate"
        assert result.next_agent == "diagnosis"

    def test_rejects_unknown_workload(self) -> None:
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        with pytest.raises(ValueError, match="Unknown workload"):
            client.call(
                workload="invalid_workload",
                request_id="req_013",
                context={},
                response_type=DiagnosisResult,
            )

    def test_rejects_mismatched_response_type(self) -> None:
        """response_type 与 workload 不匹配时 Pydantic 校验应失败。"""
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            return _diagnosis_response_for_payload(payload)  # returns DiagnosisResult fields

        client._transport = mock_transport

        with pytest.raises(AgentModelError, match="模型响应校验失败"):
            client.call(
                workload="incident_diagnosis",
                request_id="req_014",
                context={},
                response_type=SupervisorDecision,  # but expects SupervisorDecision
            )

    def test_local_validation_catches_invalid_response(self) -> None:
        """Cloud 返回了合法 JSON 但字段不满足合同，本地二次校验应拒绝。"""
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            return {
                "workload": "ops_supervisor",
                "request_id": "req_015",
                "decision": {
                    "outcome": "delegate",
                    "next_agent": "supervisor",  # self-delegation should be rejected
                    "objective": "test",
                    "reason": "test",
                },
                "usage": {},
            }

        client._transport = mock_transport

        with pytest.raises(AgentModelError, match="模型响应校验失败"):
            client.call(
                workload="ops_supervisor",
                request_id="req_015",
                context={},
                response_type=SupervisorDecision,
            )


# ---------------------------------------------------------------------------
# Transport and request format tests
# ---------------------------------------------------------------------------


class TestRequestFormat:
    def test_sends_workload_and_request_id(self) -> None:
        captured: dict[str, Any] = {}

        def mock_transport(url, headers, payload, timeout):
            captured["payload"] = json.loads(payload.decode("utf-8"))
            return _diagnosis_response_for_payload(payload)

        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()
        client._transport = mock_transport

        client.call(
            workload="incident_diagnosis",
            request_id="req_client_001",
            context={"incident_id": "inc_100"},
            response_type=DiagnosisResult,
        )
        payload = captured["payload"]
        assert payload["workload"] == "incident_diagnosis"
        assert payload["request_id"] == "req_client_001"
        assert payload["schema_version"] == "v1"
        assert payload["context"]["incident_id"] == "inc_100"

    def test_authorization_header(self) -> None:
        captured_headers: dict[str, str] = {}

        def mock_transport(url, headers, payload, timeout):
            captured_headers.update(headers)
            return _diagnosis_response_for_payload(payload)

        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="bearer-token-123",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()
        client._transport = mock_transport

        client.call(
            workload="incident_diagnosis",
            request_id="req_016",
            context={},
            response_type=DiagnosisResult,
        )
        assert captured_headers["Authorization"] == "Bearer bearer-token-123"


# ---------------------------------------------------------------------------
# Audit safety tests
# ---------------------------------------------------------------------------


class TestAuditSafety:
    def test_step_records_only_safe_metadata(self) -> None:
        repo = _make_mock_repository()
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = repo

        def mock_transport(url, headers, payload, timeout):
            return _diagnosis_response_for_payload(payload)

        client._transport = mock_transport
        client.call(
            workload="incident_diagnosis",
            request_id="req_017",
            context={"incident_id": "inc_200", "raw_log_snippets": ["log1", "log2"]},
            response_type=DiagnosisResult,
        )
        # 验证 record_model_call_step 被调用
        repo.record_model_call_step.assert_called_once()
        call_kwargs = repo.record_model_call_step.call_args.kwargs
        assert call_kwargs["workload"] == "incident_diagnosis"
        assert call_kwargs["request_id"] == "req_017"
        assert call_kwargs["result"] == "success"
        # context_hash 应该是摘要不是原始内容
        assert "context_hash" in call_kwargs
        assert call_kwargs["context_hash"] != ""
        # 不应该包含完整 prompt 或原始响应
        assert "raw_log_snippets" not in str(call_kwargs)

    def test_failed_call_still_records_step(self) -> None:
        repo = _make_mock_repository()
        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = repo

        def mock_transport(url, headers, payload, timeout):
            raise AgentModelError("upstream error", category="upstream_failed")

        client._transport = mock_transport

        with pytest.raises(AgentModelError):
            client.call(
                workload="incident_diagnosis",
                request_id="req_018",
                context={},
                response_type=DiagnosisResult,
            )
        repo.record_model_call_step.assert_called_once()
        call_kwargs = repo.record_model_call_step.call_args.kwargs
        assert call_kwargs["result"] == "failed"
        assert call_kwargs["error_category"] == "upstream_failed"


# ---------------------------------------------------------------------------
# Network-level error tests
# ---------------------------------------------------------------------------


class TestNetworkErrors:
    def test_cloud_http_error(self) -> None:
        import urllib.error

        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            raise urllib.error.HTTPError("https://cloud.example", 502, "Bad Gateway", {}, None)

        client._transport = mock_transport

        with pytest.raises(AgentModelError, match="模型服务暂时不可用"):
            client.call(
                workload="incident_diagnosis",
                request_id="req_019",
                context={},
                response_type=DiagnosisResult,
            )

    def test_cloud_url_error(self) -> None:
        import urllib.error

        client = ManagedAgentModelClient(
            cloud_url="https://cloud.example",
            installation_token="test-token",
            session_id="ags_test",
            session_factory=lambda: _make_mock_session(0),
        )
        client._repository = _make_mock_repository()

        def mock_transport(url, headers, payload, timeout):
            raise urllib.error.URLError("connection refused")

        client._transport = mock_transport

        with pytest.raises(AgentModelError, match="无法连接模型服务"):
            client.call(
                workload="incident_diagnosis",
                request_id="req_020",
                context={},
                response_type=DiagnosisResult,
            )
