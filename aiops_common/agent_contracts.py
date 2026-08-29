"""Stage 3 模型输出合同 —— 云端和本地双重 Pydantic 校验。

这些 workload 对应总控、诊断、交互和执行任务规划：
- ops_supervisor: SupervisorDecision（委派/完成/阻断）
- incident_diagnosis: DiagnosisResult（根因分析、建议操作、推荐 Playbook）
- operator_interaction: InteractionDecision（回复/升级/澄清）
- execution_task_planning: ExecutionTaskPlan（选择资产和已注册 Playbook，生成任务草稿）

关键约束：
- 模型不能输出命令文本、审批结论或用户角色。
- 所有模型 extra="forbid"，防止注入未声明的字段。
- Supervisor 不能自委派（next_agent != supervisor）。
- 响应必须通过 Pydantic 校验，禁止正则修复。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from aiops_common.runtime_constants import AGENT_TYPES, SAFE_RUNTIME_METADATA_FIELD_NAMES

# ---------------------------------------------------------------------------
# Workload 类型
# ---------------------------------------------------------------------------

AgentWorkload = Literal[
    "ops_supervisor",
    "incident_diagnosis",
    "operator_interaction",
    "execution_task_planning",
    "execution_risk_assessment",
]

# ---------------------------------------------------------------------------
# ops_supervisor workload: SupervisorDecision
# ---------------------------------------------------------------------------


class SupervisorDecision(BaseModel):
    """总控 Agent 的模型决策输出。

    outcome=delegate 时 next_agent 必填且不能为 supervisor（禁止自循环）。
    outcome=complete/blocked 时 next_agent 必须为空。
    """

    model_config = ConfigDict(extra="forbid")

    outcome: Literal["delegate", "complete", "blocked"]
    next_agent: str | None = None
    objective: str = Field(max_length=500)
    input_refs: dict[str, str] = Field(default_factory=dict)
    reason: str = Field(max_length=1000)

    @field_validator("next_agent")
    @classmethod
    def _validate_next_agent(cls, value: str | None) -> str | None:
        if value is not None and value not in AGENT_TYPES:
            raise ValueError(f"unknown agent type: {value}")
        return value

    @model_validator(mode="after")
    def _validate_outcome_consistency(self) -> "SupervisorDecision":
        if self.outcome == "delegate":
            if self.next_agent is None:
                raise ValueError("delegate outcome requires next_agent")
            if self.next_agent == "supervisor":
                raise ValueError("supervisor cannot delegate to itself")
        else:
            if self.next_agent is not None:
                raise ValueError(
                    f"{self.outcome} outcome must not specify next_agent"
                )
        return self


# ---------------------------------------------------------------------------
# incident_diagnosis workload: DiagnosisResult 及其嵌套模型
# ---------------------------------------------------------------------------


class DiagnosisCause(BaseModel):
    """诊断出的一个可能原因。"""

    model_config = ConfigDict(extra="forbid")

    category: str = Field(max_length=100)
    summary: str = Field(max_length=500)
    confidence: float = Field(ge=0, le=1)


class DiagnosisEvidenceRef(BaseModel):
    """诊断引用的证据引用。"""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(max_length=64)
    summary: str = Field(max_length=500)


class SuggestedAction(BaseModel):
    """模型建议的后续操作。

    关键约束：没有 command、shell、url 或 credential 字段。
    模型不能输出可执行命令，只能建议操作类型。
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["observe", "review", "playbook"]
    summary: str = Field(max_length=500)
    reason: str = Field(max_length=500)
    playbook_id: str | None = None


class RequestedObservation(BaseModel):
    """模型请求的补充观测。

    这是模型建议合同，诊断 Agent 必须校验 template_id 在 Observation Agent
    白名单中，并将其转换为 ObservationRequest 后再委派。
    """

    model_config = ConfigDict(extra="forbid")

    template_id: str = Field(max_length=128)
    asset_ids: list[str] = Field(max_length=20)
    reason: str = Field(max_length=500)


class RecommendedPlaybook(BaseModel):
    """模型推荐的 Playbook。"""

    model_config = ConfigDict(extra="forbid")

    playbook_id: str = Field(max_length=128)
    reason: str = Field(max_length=500)
    params: dict[str, str] = Field(default_factory=dict)


class DiagnosisResult(BaseModel):
    """诊断 Agent 的模型输出。

    包含根因分析、严重级别、置信度、可能原因、证据引用、建议操作和推荐 Playbook。
    needs_action 指示是否需要创建审批和执行。
    """

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(max_length=1000)
    severity: Literal["low", "medium", "high", "critical"]
    confidence: float = Field(ge=0, le=1)
    possible_causes: list[DiagnosisCause] = Field(max_length=10)
    evidence: list[DiagnosisEvidenceRef] = Field(max_length=20)
    suggested_actions: list[SuggestedAction] = Field(max_length=10)
    recommended_playbooks: list[RecommendedPlaybook] = Field(max_length=10)
    needs_action: bool
    requested_observation: RequestedObservation | None = None


# ---------------------------------------------------------------------------
# operator_interaction workload: InteractionDecision
# ---------------------------------------------------------------------------


class InteractionDecision(BaseModel):
    """交互 Agent 的模型输出。

    关键约束：不能包含 command、approval_decision 或 user_role 字段。
    模型只能控制回复/升级/澄清，不能越权审批或执行。
    """

    model_config = ConfigDict(extra="forbid")

    action: Literal["reply", "ask_clarification", "escalate"]
    message: str = Field(max_length=2000)
    escalate: bool = False
    escalate_reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _validate_escalate_consistency(self) -> "InteractionDecision":
        if self.escalate and not self.escalate_reason:
            raise ValueError("escalate requires escalate_reason")
        return self


# ---------------------------------------------------------------------------
# execution_task_planning workload: ExecutionTaskPlan
# ---------------------------------------------------------------------------


TaskDetail = Annotated[str, Field(min_length=1, max_length=500)]


class ExecutionTaskPlan(BaseModel):
    """AI 生成的只读任务草稿。

    模型只能从 Center 提供的资产和执行工具目录中选择标识，不能输出命令、
    参数、审批结论或凭据；Center 会再次验证目录归属和资产类型兼容性。

    playbook_id 仅用于兼容尚未升级的 Cloud 规划响应；Center 会把它规范化为
    tool_name，新任务不会再创建 Playbook 执行记录。
    """

    model_config = ConfigDict(extra="forbid")

    outcome: Literal["planned", "unsupported", "clarification"]
    asset_id: str | None = Field(default=None, min_length=1, max_length=128)
    objective: str = Field(min_length=1, max_length=1000)
    details: list[TaskDetail] = Field(min_length=1, max_length=10)
    tool_name: str | None = Field(default=None, min_length=1, max_length=128)
    playbook_id: str | None = Field(default=None, min_length=1, max_length=128)
    reason: str = Field(default="", max_length=500)
    clarification_question: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def _validate_outcome(self) -> "ExecutionTaskPlan":
        if self.outcome == "planned":
            if not self.asset_id or not (self.tool_name or self.playbook_id):
                raise ValueError("planned execution task requires asset_id and tool_name")
            if self.tool_name and self.playbook_id and self.tool_name != self.playbook_id:
                raise ValueError("tool_name and legacy playbook_id must identify the same tool")
            if self.reason:
                raise ValueError("planned execution task must not include reason")
            if self.clarification_question is not None:
                raise ValueError("planned execution task must not request clarification")
            return self
        if self.outcome == "clarification":
            if self.tool_name is not None or self.playbook_id is not None:
                raise ValueError("clarification must not select an execution tool")
            if not self.reason or not self.clarification_question:
                raise ValueError("clarification requires reason and clarification_question")
            return self
        if self.tool_name is not None or self.playbook_id is not None:
            raise ValueError("unsupported execution task must not select an execution tool")
        if not self.reason:
            raise ValueError("unsupported execution task requires reason")
        if self.clarification_question is not None:
            raise ValueError("unsupported execution task must not request clarification")
        return self

    @property
    def selected_tool_name(self) -> str | None:
        return self.tool_name or self.playbook_id


class RiskProposal(BaseModel):
    """Semantic risk advice. Deterministic Center policy remains authoritative."""

    model_config = ConfigDict(extra="forbid")

    suggested_risk: Literal["R0", "R1", "R2", "R3"]
    risk_reasons: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        min_length=1,
        max_length=10,
    )
    affected_assets: list[str] = Field(
        max_length=20,
        description=(
            "Exact asset IDs copied unchanged from the immutable plan.asset_ids; "
            "never append hostnames, labels, explanations, or parentheses."
        ),
    )
    change_scope: str = Field(min_length=1, max_length=500)
    possible_failures: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        max_length=10
    )
    required_approval_role: Literal["operations_user", "system_admin"] | None = None
    uncertainties: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list,
        max_length=10,
    )


# ---------------------------------------------------------------------------
# AgentModelRequest / AgentModelResponse 包装
# ---------------------------------------------------------------------------


class AgentModelRequest(BaseModel):
    """本地发送到 Cloud 的模型请求合同。

    context 内容由各 Agent 的数据策略决定，不含凭据或完整 raw log。
    """

    model_config = ConfigDict(extra="forbid")

    workload: AgentWorkload
    request_id: str = Field(max_length=64)
    schema_version: Literal["v1"] = "v1"
    context: dict[str, Any]


class AgentModelResponse(BaseModel):
    """Cloud 返回的模型响应合同。

    usage 只允许安全的元数据字段（token 计数），不允许 api_key/token 等秘密字段。
    decision 根据 workload 类型为对应的 Pydantic 模型，
    调用方通过 workload 字段判断具体类型后再进行 Pydantic 校验。
    """

    model_config = ConfigDict(extra="forbid")

    workload: AgentWorkload
    request_id: str = Field(max_length=64)
    decision: (
        SupervisorDecision
        | DiagnosisResult
        | InteractionDecision
        | ExecutionTaskPlan
        | RiskProposal
    )
    usage: dict[str, int] = Field(default_factory=dict)
    thread_id: str | None = Field(default=None, max_length=128)
    turn_id: str | None = Field(default=None, max_length=128)

    @field_validator("usage")
    @classmethod
    def _validate_usage_fields(cls, value: dict[str, int]) -> dict[str, int]:
        for key in value:
            if key not in SAFE_RUNTIME_METADATA_FIELD_NAMES:
                raise ValueError(
                    f"usage field '{key}' is not allowed; "
                    f"only safe metadata fields are permitted: {SAFE_RUNTIME_METADATA_FIELD_NAMES}"
                )
        return value
