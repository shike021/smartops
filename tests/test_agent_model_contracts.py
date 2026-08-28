"""测试 aiops_common/agent_contracts.py 的 Pydantic 模型合同。

验证：
- SupervisorDecision 拒绝 self-delegation 和未知 agent
- DiagnosisResult 不能包含 shell 命令
- InteractionDecision 不能包含审批结论
- 所有模型 extra="forbid"
- JSON Schema 生成不包含秘密字段
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from aiops_common.agent_contracts import (
    AgentModelRequest,
    AgentModelResponse,
    AgentWorkload,
    DiagnosisCause,
    DiagnosisEvidenceRef,
    DiagnosisResult,
    ExecutionTaskPlan,
    InteractionDecision,
    RecommendedPlaybook,
    RequestedObservation,
    SuggestedAction,
    SupervisorDecision,
)


class TestExecutionTaskPlan:
    def test_accepts_safe_planning_result(self) -> None:
        result = ExecutionTaskPlan(
            outcome="planned",
            asset_id="asset_000001",
            objective="验证生产区 Nginx 主站配置是否正确",
            details=["读取当前配置状态", "运行受控配置检测", "记录检查结果"],
            playbook_id="nginx_config_test",
        )

        assert result.asset_id == "asset_000001"
        assert result.playbook_id == "nginx_config_test"

    def test_accepts_unsupported_result_without_playbook(self) -> None:
        result = ExecutionTaskPlan(
            outcome="unsupported",
            objective="当前没有可执行的受控能力",
            details=["未找到与任务语义匹配的已注册 Playbook"],
            reason="当前能力目录不支持该任务",
        )

        assert result.asset_id is None
        assert result.playbook_id is None

    def test_rejects_unsupported_result_with_playbook(self) -> None:
        with pytest.raises(ValidationError):
            ExecutionTaskPlan(
                outcome="unsupported",
                asset_id="asset_000001",
                objective="不应执行",
                details=["不应生成审批"],
                playbook_id="nginx_reload",
                reason="没有匹配能力",
            )

    def test_rejects_model_supplied_command(self) -> None:
        with pytest.raises(ValidationError):
            ExecutionTaskPlan.model_validate(
                {
                    "outcome": "planned",
                    "asset_id": "asset_000001",
                    "objective": "检查配置",
                    "details": ["检查 Nginx 配置"],
                    "playbook_id": "nginx_config_test",
                    "command": "nginx -t",
                }
            )


# ---------------------------------------------------------------------------
# SupervisorDecision 测试
# ---------------------------------------------------------------------------


class TestSupervisorDecision:
    def test_valid_delegate_to_diagnosis(self) -> None:
        decision = SupervisorDecision(
            outcome="delegate",
            next_agent="diagnosis",
            objective="诊断磁盘使用率告警",
            reason="检测到磁盘使用率超过阈值",
        )
        assert decision.outcome == "delegate"
        assert decision.next_agent == "diagnosis"

    def test_valid_complete(self) -> None:
        decision = SupervisorDecision(
            outcome="complete",
            objective="所有检查通过，无需进一步操作",
            reason="事件已解决",
        )
        assert decision.outcome == "complete"
        assert decision.next_agent is None

    def test_valid_blocked(self) -> None:
        decision = SupervisorDecision(
            outcome="blocked",
            objective="步骤预算耗尽",
            reason="已执行 20 步，达到上限",
        )
        assert decision.outcome == "blocked"
        assert decision.next_agent is None

    def test_rejects_self_delegation(self) -> None:
        with pytest.raises(ValidationError):
            SupervisorDecision(
                outcome="delegate",
                next_agent="supervisor",
                objective="委派给自己",
                reason="不应该允许",
            )

    def test_rejects_unknown_agent(self) -> None:
        with pytest.raises(ValidationError):
            SupervisorDecision(
                outcome="delegate",
                next_agent="shell_agent",
                objective="run command",
                input_refs={},
                reason="不应该存在",
            )

    def test_complete_requires_no_next_agent(self) -> None:
        with pytest.raises(ValidationError):
            SupervisorDecision(
                outcome="complete",
                next_agent="observation",
                objective="完成但不应该有 next_agent",
                reason="矛盾的状态",
            )

    def test_blocked_requires_no_next_agent(self) -> None:
        with pytest.raises(ValidationError):
            SupervisorDecision(
                outcome="blocked",
                next_agent="diagnosis",
                objective="阻断但不应该有 next_agent",
                reason="矛盾的状态",
            )

    def test_delegate_requires_next_agent(self) -> None:
        with pytest.raises(ValidationError):
            SupervisorDecision(
                outcome="delegate",
                next_agent=None,
                objective="委派但无 next_agent",
                reason="缺少目标",
            )

    def test_extra_fields_forbidden(self) -> None:
        with pytest.raises(ValidationError):
            SupervisorDecision(
                outcome="delegate",
                next_agent="diagnosis",
                objective="测试",
                reason="测试",
                unknown_field="不应该存在",
            )

    def test_objective_max_length(self) -> None:
        with pytest.raises(ValidationError):
            SupervisorDecision(
                outcome="complete",
                objective="x" * 501,
                reason="ok",
            )

    def test_input_refs_default(self) -> None:
        decision = SupervisorDecision(
            outcome="delegate",
            next_agent="observation",
            objective="采集数据",
            reason="需要更多信息",
        )
        assert decision.input_refs == {}


# ---------------------------------------------------------------------------
# DiagnosisResult 测试
# ---------------------------------------------------------------------------


class TestDiagnosisResult:
    def test_valid_diagnosis(self) -> None:
        result = DiagnosisResult(
            summary="Nginx 配置错误导致 502",
            severity="high",
            confidence=0.85,
            possible_causes=[
                DiagnosisCause(
                    category="配置错误",
                    summary="upstream 地址配置不正确",
                    confidence=0.8,
                )
            ],
            evidence=[
                DiagnosisEvidenceRef(
                    evidence_id="evt_001",
                    summary="Nginx 错误日志显示连接拒绝",
                )
            ],
            suggested_actions=[
                SuggestedAction(
                    kind="playbook",
                    summary="修复 Nginx upstream 配置",
                    reason="当前配置指向错误的端口",
                    playbook_id="nginx_config_fix",
                )
            ],
            recommended_playbooks=[
                RecommendedPlaybook(
                    playbook_id="nginx_config_fix",
                    reason="自动修复 upstream 配置",
                )
            ],
            needs_action=True,
        )
        assert result.severity == "high"

    def test_diagnosis_without_action(self) -> None:
        result = DiagnosisResult(
            summary="临时网络抖动，已自动恢复",
            severity="low",
            confidence=0.6,
            possible_causes=[
                DiagnosisCause(
                    category="网络",
                    summary="短暂网络延迟",
                    confidence=0.5,
                )
            ],
            evidence=[],
            suggested_actions=[
                SuggestedAction(
                    kind="observe",
                    summary="继续监控网络延迟",
                    reason="确认是否为持续性故障",
                )
            ],
            recommended_playbooks=[],
            needs_action=False,
        )
        assert result.needs_action is False
        assert result.requested_observation is None

    def test_with_observation_request(self) -> None:
        result = DiagnosisResult(
            summary="需要更多信息",
            severity="medium",
            confidence=0.5,
            possible_causes=[],
            evidence=[],
            suggested_actions=[],
            recommended_playbooks=[],
            needs_action=False,
            requested_observation=RequestedObservation(
                template_id="nginx_status",
                asset_ids=["asset_001"],
                reason="需要确认 Nginx 当前状态",
            ),
        )
        assert result.requested_observation is not None
        assert result.requested_observation.template_id == "nginx_status"

    def test_cannot_return_shell_command_in_suggested_action(self) -> None:
        """SuggestedAction 没有 command/shell/url/credential 字段，禁止注入命令。"""
        with pytest.raises(ValidationError):
            SuggestedAction(
                kind="playbook",
                summary="fix",
                reason="test",
                playbook_id="nginx_fix",
                command="rm -rf /",  # type: ignore[call-arg]
            )

    def test_severity_must_be_valid(self) -> None:
        with pytest.raises(ValidationError):
            DiagnosisResult(
                summary="test",
                severity="unknown_level",
                confidence=0.5,
                possible_causes=[],
                evidence=[],
                suggested_actions=[],
                recommended_playbooks=[],
                needs_action=False,
            )

    def test_confidence_range(self) -> None:
        with pytest.raises(ValidationError):
            DiagnosisResult(
                summary="test",
                severity="low",
                confidence=1.5,
                possible_causes=[],
                evidence=[],
                suggested_actions=[],
                recommended_playbooks=[],
                needs_action=False,
            )

    def test_possible_causes_max_length(self) -> None:
        causes = [
            DiagnosisCause(category="test", summary=f"cause {i}", confidence=0.5)
            for i in range(11)
        ]
        with pytest.raises(ValidationError):
            DiagnosisResult(
                summary="test",
                severity="low",
                confidence=0.5,
                possible_causes=causes,
                evidence=[],
                suggested_actions=[],
                recommended_playbooks=[],
                needs_action=False,
            )

    def test_evidence_max_length(self) -> None:
        evidence = [
            DiagnosisEvidenceRef(evidence_id=f"evt_{i}", summary=f"evidence {i}")
            for i in range(21)
        ]
        with pytest.raises(ValidationError):
            DiagnosisResult(
                summary="test",
                severity="low",
                confidence=0.5,
                possible_causes=[],
                evidence=evidence,
                suggested_actions=[],
                recommended_playbooks=[],
                needs_action=False,
            )

    def test_suggested_actions_max_length(self) -> None:
        actions = [
            SuggestedAction(kind="observe", summary=f"action {i}", reason="test")
            for i in range(11)
        ]
        with pytest.raises(ValidationError):
            DiagnosisResult(
                summary="test",
                severity="low",
                confidence=0.5,
                possible_causes=[],
                evidence=[],
                suggested_actions=actions,
                recommended_playbooks=[],
                needs_action=False,
            )

    def test_extra_fields_forbidden(self) -> None:
        with pytest.raises(ValidationError):
            DiagnosisResult(
                summary="test",
                severity="low",
                confidence=0.5,
                possible_causes=[],
                evidence=[],
                suggested_actions=[],
                recommended_playbooks=[],
                needs_action=False,
                shell_command="rm -rf /",  # type: ignore[call-arg]
            )


# ---------------------------------------------------------------------------
# InteractionDecision 测试
# ---------------------------------------------------------------------------


class TestInteractionDecision:
    def test_valid_reply(self) -> None:
        decision = InteractionDecision(
            action="reply",
            message="正在为您诊断问题，请稍候...",
        )
        assert decision.action == "reply"
        assert decision.escalate is False

    def test_valid_escalate(self) -> None:
        decision = InteractionDecision(
            action="escalate",
            message="此问题需要运维人员介入处理",
            escalate=True,
            escalate_reason="磁盘故障需要现场更换",
        )
        assert decision.action == "escalate"
        assert decision.escalate is True

    def test_rejects_command_field(self) -> None:
        """InteractionDecision 不能输出命令文本。"""
        with pytest.raises(ValidationError):
            InteractionDecision(
                action="reply",
                message="ok",
                command="systemctl restart nginx",  # type: ignore[call-arg]
            )

    def test_rejects_approval_decision(self) -> None:
        """InteractionDecision 不能包含审批结论。"""
        with pytest.raises(ValidationError):
            InteractionDecision(
                action="reply",
                message="ok",
                approval_decision="approved",  # type: ignore[call-arg]
            )

    def test_rejects_user_role_assignment(self) -> None:
        """InteractionDecision 不能输出用户角色。"""
        with pytest.raises(ValidationError):
            InteractionDecision(
                action="reply",
                message="ok",
                user_role="admin",  # type: ignore[call-arg]
            )

    def test_action_must_be_valid(self) -> None:
        with pytest.raises(ValidationError):
            InteractionDecision(
                action="execute_command",
                message="invalid action",
            )

    def test_escalate_requires_reason(self) -> None:
        with pytest.raises(ValidationError):
            InteractionDecision(
                action="escalate",
                message="需要升级",
                escalate=True,
                escalate_reason="",
            )

    def test_message_max_length(self) -> None:
        with pytest.raises(ValidationError):
            InteractionDecision(
                action="reply",
                message="x" * 2001,
            )

    def test_extra_fields_forbidden(self) -> None:
        with pytest.raises(ValidationError):
            InteractionDecision(
                action="reply",
                message="ok",
                unknown="should not exist",
            )


# ---------------------------------------------------------------------------
# AgentModelRequest / AgentModelResponse 测试
# ---------------------------------------------------------------------------


class TestAgentModelRequest:
    def test_valid_request(self) -> None:
        req = AgentModelRequest(
            workload="incident_diagnosis",
            request_id="req_001",
            schema_version="v1",
            context={"incident_id": "inc_001"},
        )
        assert req.workload == "incident_diagnosis"

    def test_invalid_workload(self) -> None:
        with pytest.raises(ValidationError):
            AgentModelRequest(
                workload="invalid_workload",
                request_id="req_001",
                schema_version="v1",
                context={},
            )


class TestAgentModelResponse:
    def test_valid_supervisor_response(self) -> None:
        decision = SupervisorDecision(
            outcome="delegate",
            next_agent="diagnosis",
            objective="诊断问题",
            reason="需要分析",
        )
        resp = AgentModelResponse(
            workload="ops_supervisor",
            request_id="req_001",
            decision=decision,
            usage={"total_tokens": 100},
        )
        assert resp.workload == "ops_supervisor"
        assert isinstance(resp.decision, SupervisorDecision)

    def test_valid_diagnosis_response(self) -> None:
        result = DiagnosisResult(
            summary="test",
            severity="low",
            confidence=0.5,
            possible_causes=[],
            evidence=[],
            suggested_actions=[],
            recommended_playbooks=[],
            needs_action=False,
        )
        resp = AgentModelResponse(
            workload="incident_diagnosis",
            request_id="req_002",
            decision=result,
            usage={"total_tokens": 200},
        )
        assert isinstance(resp.decision, DiagnosisResult)

    def test_valid_interaction_response(self) -> None:
        decision = InteractionDecision(
            action="reply",
            message="已收到您的请求",
        )
        resp = AgentModelResponse(
            workload="operator_interaction",
            request_id="req_003",
            decision=decision,
            usage={"total_tokens": 50},
        )
        assert isinstance(resp.decision, InteractionDecision)

    def test_usage_only_allows_safe_fields(self) -> None:
        """usage 中不能包含 token 等秘密字段。"""
        decision = InteractionDecision(action="reply", message="ok")
        with pytest.raises(ValidationError):
            AgentModelResponse(
                workload="operator_interaction",
                request_id="req_004",
                decision=decision,
                usage={"api_key": "sk-secret"},
            )


# ---------------------------------------------------------------------------
# JSON Schema 生成测试
# ---------------------------------------------------------------------------


def _collect_property_names(schema: dict[str, Any]) -> set[str]:
    """递归收集 JSON Schema 中的所有属性名（字段名）。"""
    names: set[str] = set()
    if isinstance(schema, dict):
        if "properties" in schema:
            names.update(schema["properties"].keys())
        for value in schema.values():
            names.update(_collect_property_names(value))
    elif isinstance(schema, list):
        for item in schema:
            names.update(_collect_property_names(item))
    return names


class TestJsonSchemaGeneration:
    def test_supervisor_schema_excludes_secrets(self) -> None:
        schema = SupervisorDecision.model_json_schema()
        field_names = _collect_property_names(schema)
        for secret_term in ("credential", "secret", "shell_command", "approval_decision"):
            assert secret_term not in field_names, f"schema contains field: {secret_term}"

    def test_diagnosis_schema_excludes_secrets(self) -> None:
        schema = DiagnosisResult.model_json_schema()
        field_names = _collect_property_names(schema)
        for secret_term in ("credential", "secret", "shell_command", "approval_decision", "command"):
            assert secret_term not in field_names, f"schema contains field: {secret_term}"

    def test_interaction_schema_excludes_secrets(self) -> None:
        schema = InteractionDecision.model_json_schema()
        field_names = _collect_property_names(schema)
        for secret_term in ("credential", "secret", "shell_command", "approval_decision", "command", "user_role"):
            assert secret_term not in field_names, f"schema contains field: {secret_term}"

    def test_all_schemas_serializable(self) -> None:
        for model_cls in (SupervisorDecision, DiagnosisResult, InteractionDecision):
            schema = model_cls.model_json_schema()
            # 确保可以序列化为 JSON
            serialized = json.dumps(schema)
            assert len(serialized) > 0
            # 确保可以反序列化
            parsed = json.loads(serialized)
            assert isinstance(parsed, dict)


# ---------------------------------------------------------------------------
# AgentWorkload 常量测试
# ---------------------------------------------------------------------------


class TestAgentWorkload:
    def test_workload_values(self) -> None:
        """验证受支持的 workload 值正确。"""
        from aiops_common.agent_contracts import AgentWorkload
        from typing import get_args

        workloads = set(get_args(AgentWorkload))
        assert workloads == {
            "ops_supervisor",
            "incident_diagnosis",
            "operator_interaction",
            "execution_task_planning",
            "execution_risk_assessment",
        }


# ---------------------------------------------------------------------------
# SuggestedAction 详细测试
# ---------------------------------------------------------------------------


class TestSuggestedAction:
    def test_valid_observe_action(self) -> None:
        action = SuggestedAction(
            kind="observe",
            summary="采集 Nginx 状态",
            reason="确认服务是否正常运行",
        )
        assert action.kind == "observe"
        assert action.playbook_id is None

    def test_valid_review_action(self) -> None:
        action = SuggestedAction(
            kind="review",
            summary="人工检查配置文件",
            reason="配置变更需要人工确认",
        )
        assert action.kind == "review"

    def test_valid_playbook_action(self) -> None:
        action = SuggestedAction(
            kind="playbook",
            summary="重启 Nginx",
            reason="配置变更后需要重载",
            playbook_id="nginx_reload",
        )
        assert action.kind == "playbook"
        assert action.playbook_id == "nginx_reload"

    def test_invalid_kind(self) -> None:
        with pytest.raises(ValidationError):
            SuggestedAction(
                kind="execute",
                summary="run command",
                reason="test",
            )

    def test_playbook_kind_requires_playbook_id(self) -> None:
        """kind=playbook 时建议指定 playbook_id，但非必填（模型可能只建议类别）。"""
        action = SuggestedAction(
            kind="playbook",
            summary="修复 Nginx 配置",
            reason="检测到配置错误",
        )
        assert action.playbook_id is None
