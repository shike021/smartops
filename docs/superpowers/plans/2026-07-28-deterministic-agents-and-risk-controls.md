# SmartOps Deterministic Agents and Risk Controls Implementation Plan

> **For Codex:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 将观测、检测、审批和执行验证能力包装为确定性 Agent，并建立模型无法绕过的 Tool Registry、R0-R3 风险策略、审批快照和资产写锁。

**Architecture:** Agent 只能请求 Tool Registry 中声明的类型化工具。Tool Registry 根据 Agent、角色、风险、许可证和 side_effect 做 fail-closed 校验；审批 Agent 保存动作快照；执行验证 Agent 在独立 Worker 中重验快照、Guard 和签名。

**Tech Stack:** Pydantic、SQLAlchemy、现有 Collector/RuleEngine/ApprovalRepository/PlaybookExecutor、Dramatiq、Rust Guard。

## Global Constraints

- 模型输出不是权限来源，也不能直接调用 Python handler。
- Tool 名称、版本、风险等级和允许 Agent 均为代码内常量。
- 客户自定义资产平台只能 `managed_only`，不能声明可执行 Tool。
- 所有写操作必须产生 ActionRun、SystemAuditLog 和 verification_result。
- 当前 R1 Playbook 保持兼容；新增 R2 只扩展签名 Playbook，R3 不可执行。

---

### Task 1: Tool Registry 与统一执行上下文

**Files:**
- Create: `center/backend/app/agents/tools.py`
- Create: `center/backend/app/agents/tool_registry.py`
- Test: `tests/test_agent_tool_registry.py`

**Interfaces:**
- Produces: `ToolDefinition`、`ToolExecutionContext`、`ToolResult`、`ToolRegistry`。

- [ ] **Step 1: 写未知 Tool、越权 Agent 和风险不匹配测试**

```python
def test_diagnosis_agent_cannot_call_playbook_execute() -> None:
    with pytest.raises(ToolPolicyError, match="not allowed"):
        registry.invoke(
            "playbook.execute.v1",
            ToolExecutionContext(agent_type="diagnosis", session_id="ags_1",
                                 actor_user_id=None, actor_role=None),
            {"approval_request_id": "apr_1"},
        )
```

覆盖未知 Tool、Schema 错误、R2 缺少管理员、R3、side_effect 工具没有幂等键、handler 抛错时秘密不进入错误摘要。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_agent_tool_registry.py`

- [ ] **Step 3: 定义 Tool 合同**

```python
class ToolDefinition(BaseModel):
    name: str
    version: str
    description: str
    risk_level: Literal["R0", "R1", "R2", "R3"]
    side_effect: bool
    allowed_agents: frozenset[AgentType]
    required_roles: frozenset[Literal["operations_user", "system_admin"]]
    timeout_seconds: int = Field(ge=1, le=300)
    idempotent: bool
    audit_category: str

class ToolExecutionContext(BaseModel):
    session_id: str
    task_id: str
    step_id: str
    agent_type: AgentType
    actor_user_id: int | None
    actor_role: str | None
    idempotency_key: str

class ToolResult(BaseModel):
    status: Literal["success", "failed", "blocked"]
    output_summary: dict[str, Any]
    object_refs: dict[str, str] = Field(default_factory=dict)
    error_category: str | None = None
```

- [ ] **Step 4: 实现注册、调用和 AgentToolCall 审计**

Registry 启动时拒绝重复 `(name, version)`；调用前后写 AgentToolCall；输入只保存 canonical JSON SHA-256；输出使用 Tool 自己的安全摘要函数。

- [ ] **Step 5: 运行 Tool 和秘密扫描测试**

Run: `pytest -q tests/test_agent_tool_registry.py tests/test_secret_envelope.py`

- [ ] **Step 6: 提交**

```bash
git add center/backend/app/agents tests/test_agent_tool_registry.py
git commit -m "feat: add policy-gated agent tool registry"
```

### Task 2: 观测 Agent

**Files:**
- Create: `center/backend/app/agents/observation.py`
- Modify: `center/backend/app/services/collection_jobs.py`
- Modify: `center/backend/app/worker/collection.py`
- Test: `tests/test_observation_agent.py`
- Test: `tests/test_collection_pipeline.py`

**Interfaces:**
- Consumes: `ObservationRequest`。
- Produces: `ObservationBundle` 和 `observation.completed|failed` 事件。

- [ ] **Step 1: 写只读模板、幂等和部分失败测试**

```python
class ObservationRequest(BaseModel):
    asset_ids: list[str] = Field(min_length=1, max_length=500)
    template_id: str
    purpose: Literal["scheduled", "manual", "diagnosis_followup"]
    requested_checks: list[str] = Field(default_factory=list)

class ObservationBundle(BaseModel):
    run_id: str
    asset_results: list[dict[str, Any]]
    completeness: Literal["complete", "partial", "failed"]
    evidence_refs: list[str]
    collected_at: datetime
```

测试证明 diagnosis_followup 只能选择模板已声明的 R0 check，不能传入命令文本；相同 task 幂等键复用同一 CollectionRun。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_observation_agent.py tests/test_collection_pipeline.py -k observation`

- [ ] **Step 3: 实现 ObservationAgent**

ObservationAgent 创建现有 CollectionRun 并等待 Worker 结果，不直接 SSH。Collection Worker 完成后追加 AgentEvent；失败摘要只包含资产 ID、错误类别和失败命令计数。

- [ ] **Step 4: 注册只读 Tool**

初始 Tool：

- `asset.read.v1`
- `incident.read.v1`
- `collection.request.v1`
- `ssh.connection_test.v1`
- `service.status.read.v1`
- `port.status.read.v1`

- [ ] **Step 5: 运行采集回归**

Run: `pytest -q tests/test_observation_agent.py tests/test_collection_pipeline.py tests/test_scheduler_service.py`

- [ ] **Step 6: 提交**

```bash
git add center/backend/app/agents/observation.py center/backend/app/services/collection_jobs.py center/backend/app/worker/collection.py tests
git commit -m "feat: expose collection through observation agent"
```

### Task 3: 检测 Agent 和证据版本

**Files:**
- Create: `center/backend/app/agents/detection.py`
- Modify: `center/backend/app/models.py`
- Modify: `center/backend/app/services/collection_results.py`
- Create: `center/backend/alembic/versions/<revision>_add_incident_evidence_revision.py`
- Test: `tests/test_detection_agent.py`
- Test: `tests/test_playbooks_rules_ai.py`

**Interfaces:**
- Produces: `DetectionResult`、`incident.created|evidence_updated|duplicate|ignored`。

- [ ] **Step 1: 写证据版本和唯一诊断触发测试**

同一指纹和相同 evidence IDs 不增加 revision；新增有效 evidence 时 revision 加一；严重度升级也加一；并发写入最终只有一个 revision 值和一个 diagnosis task。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_detection_agent.py`

- [ ] **Step 3: 增加 `Incident.evidence_revision`**

默认值为 1；迁移为所有历史 Incident 回填 1。检测更新使用行锁或 version 条件更新，不使用先查询后无条件写入。

- [ ] **Step 4: 实现 DetectionAgent**

```python
class DetectionResult(BaseModel):
    outcome: Literal["created", "updated", "duplicate", "ignored"]
    incident_id: str | None
    evidence_revision: int | None
    severity: str | None
```

created/updated 在同一事务中写 AgentEvent 和唯一 idempotency key：

```text
incident:{incident_id}:revision:{revision}:diagnosis
```

- [ ] **Step 5: 运行规则、采集和并发回归**

Run: `pytest -q tests/test_detection_agent.py tests/test_playbooks_rules_ai.py tests/test_collection_pipeline.py`

- [ ] **Step 6: 提交**

```bash
git add center/backend/app/agents/detection.py center/backend/app/models.py center/backend/app/services/collection_results.py center/backend/alembic tests
git commit -m "feat: version incident evidence for agent diagnosis"
```

### Task 4: R0-R3 风险策略和审批快照

**Files:**
- Create: `center/backend/app/agents/risk_policy.py`
- Create: `center/backend/app/agents/approval.py`
- Modify: `center/backend/app/models.py`
- Modify: `center/backend/app/services/incidents.py`
- Modify: `aiops_common/playbooks.py`
- Create: `center/backend/alembic/versions/<revision>_add_approval_action_snapshot.py`
- Test: `tests/test_agent_approval_policy.py`
- Test: `tests/test_license_and_approval.py`

**Interfaces:**
- Produces: `RiskDecision`、`ApprovalSnapshot`、`ApprovalAgent`。

- [ ] **Step 1: 写完整风险矩阵测试**

```python
@pytest.mark.parametrize(
    ("risk", "requester_role", "request_allowed", "approver_roles"),
    [
        ("R0", "operations_user", True, set()),
        ("R1", "operations_user", True, {"operations_user", "system_admin"}),
        ("R1", "system_admin", True, {"operations_user", "system_admin"}),
        ("R2", "operations_user", True, {"system_admin"}),
        ("R2", "system_admin", True, {"system_admin"}),
        ("R3", "system_admin", False, set()),
    ],
)
def test_risk_matrix(risk, requester_role, request_allowed, approver_roles): ...
```

同时测试：诊断无 `needs_action`、无有效 Playbook、Playbook 风险与建议风险不一致、资产类型不匹配、审批内容改变、申请人不能审批自己的 R1/R2 请求、运维人员不能审批 R2。

`RiskDecision` 必须分别表达 `request_allowed`、`approval_required`、`allowed_approver_roles` 和 `self_approval_allowed=false`，不能用一个 role 字段混合申请权限与审批权限。普通运维人员可以发起 R2 敏感操作请求，由系统管理员审批。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_agent_approval_policy.py tests/test_license_and_approval.py`

- [ ] **Step 3: 定义审批快照**

```python
class ApprovalSnapshot(BaseModel):
    incident_id: str
    evidence_revision: int
    playbook_id: str
    playbook_sha256: str
    validated_params: dict[str, Any]
    params_sha256: str
    asset_ids: list[str]
    risk_level: Literal["R0", "R1", "R2", "R3"]
```

`validated_params` 必须先通过签名 Playbook 的参数 Schema，转为 canonical JSON 后计算 `params_sha256`，并拒绝 password、private_key、token 等秘密字段。执行时直接使用快照中的规范参数并重新计算哈希，不再从模型结果或当前事件文本重建参数。

ApprovalRequest 新增 `action_snapshot` JSON、`expires_at`、`requested_by_user_id` 和 `decided_by_user_id`。历史记录允许 snapshot 为空，但 Agent Runtime 不得执行空 snapshot 的审批。

- [ ] **Step 4: 扩展签名 Playbook 风险**

`load_playbook()` 接受 R1 和 R2；R3 只可显示建议，不可加载为可执行 Playbook。保留现有 R1 公共审批兼容，公共 token 不允许 R2。

- [ ] **Step 5: 实现 pending-only 决策**

批准/拒绝使用：

```sql
UPDATE approval_requests
SET status = :decision, decided_at = :now, decided_by_user_id = :user
WHERE approval_request_id = :id
  AND status = 'pending'
  AND snapshot_version = :expected_version
  AND requested_by_user_id <> :user
```

条件更新前校验当前用户启用状态和 `allowed_approver_roles`。更新行数不是 1 时重新读取最新状态并返回，不创建重复 ActionRun。

- [ ] **Step 6: 运行审批、安全和迁移测试**

Run: `pytest -q tests/test_agent_approval_policy.py tests/test_license_and_approval.py tests/test_center_auth.py tests/test_alembic_migrations.py`

- [ ] **Step 7: 提交**

```bash
git add center/backend/app/agents center/backend/app/models.py center/backend/app/services/incidents.py aiops_common/playbooks.py center/backend/alembic tests
git commit -m "feat: enforce tiered agent approval policy"
```

### Task 5: 资产写锁与执行验证 Agent

**Files:**
- Create: `center/backend/app/agents/execution.py`
- Create: `center/backend/app/worker/actions.py`
- Modify: `center/backend/app/action/playbook_executor.py`
- Modify: `center/backend/app/license/guard_client.py`
- Modify: `center/backend/app/models.py`
- Create: `center/backend/alembic/versions/<revision>_add_asset_action_leases.py`
- Test: `tests/test_execution_verification_agent.py`
- Test: `tests/test_playbooks_rules_ai.py`

**Interfaces:**
- Produces: `AssetActionLease`、`ExecutionRequest`、`ExecutionVerificationAgent`、`run_action_task_message()`。

- [ ] **Step 1: 写执行前重验和并发测试**

必须覆盖：审批后 Playbook 内容变化、参数变化、资产变化、凭据停用、许可证失效、Guard 拒绝、R2 审批人角色错误、审批人被停用、两个资产写任务竞争、执行成功后数据库确认失败。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_execution_verification_agent.py`

- [ ] **Step 3: 实现资产写租约**

`AssetActionLease` 以 asset_id 为主键，保存 action_run_id、lease_token、单调递增 fence_token、expires_at、heartbeat_at 和 state。多资产动作按 asset_id 排序领取；任一领取失败则释放本次已领取租约，避免死锁。

租约过期且关联 ActionRun 仍是 running 时，不允许新任务自动抢占，资产进入 `uncertain` 隔离态。管理员必须先确认远端实际状态并完成恢复流程，才能释放或替换租约。这样即使 Worker 在远端执行成功后失去数据库连接，也不会因 Scheduler 重投递而再次写入。

- [ ] **Step 4: 实现执行请求和 Worker**

```python
class ExecutionRequest(BaseModel):
    approval_request_id: str
    action_run_id: str
    snapshot: ApprovalSnapshot

@dramatiq.actor(queue_name="agent-actions", max_retries=0)
def run_action_task_message(action_run_id: str) -> dict[str, Any]: ...
```

执行顺序固定为：

1. 领取资产写租约。
2. 重验审批快照。
3. 调用 Guard。
4. 校验签名并执行 precheck。
5. 执行 execute。
6. 执行 postcheck。
7. 在同一事务中持久化 verification_result、ActionRun 终态和待发送 AgentEvent。
8. 释放租约并追加 `execution.completed|failed`。

- [ ] **Step 5: 禁止自动写重试**

执行前明确失败可将 ActionRun 置为 failed；一旦进入 execute 步骤后无法确认远端结果，则置为 `uncertain` 并锁定资产，不得自动重投。只有系统管理员完成状态核验后，才可结束 uncertain 记录或创建新的 ActionRun。

- [ ] **Step 6: 运行执行、Guard、审批和并发测试**

Run: `pytest -q tests/test_execution_verification_agent.py tests/test_playbooks_rules_ai.py tests/test_license_and_approval.py`

- [ ] **Step 7: 提交**

```bash
git add center/backend/app/agents/execution.py center/backend/app/worker/actions.py center/backend/app/action center/backend/app/license center/backend/app/models.py center/backend/alembic tests
git commit -m "feat: execute approved agent actions with verification"
```

## Phase Acceptance

- 未注册 Tool、错误 Agent、错误角色和 R3 全部 fail-closed。
- 相同采集和检测结果不会重复创建诊断任务。
- R1/R2 审批并发只能决定一次并创建一个 ActionRun。
- 执行时完整重验快照、许可证、Guard 和签名。
- 同一资产写操作严格串行。
- 执行失败不会自动重复写操作。
- 所有测试输出和审计均不包含凭据。
