# SmartOps Codex 三阶段执行与记忆系统实施方案

> 状态：实施中；三阶段主体与 Codex Agent 通用执行工具链已实现，P7 真实资产验收进行中
> 确认日期：2026-08-29  
> 适用范围：SmartOps commercial v1 之后的受控 Agentic Execution Mode  
> 基线提交：`main@630f08a`（`feat: add managed conversational execution center`）

当前实施状态（2026-08-29）：执行中心的新任务已不再依赖 Playbook 或固定能力目录，阶段 1
统一生成 `codex.agent.v1` 不可变计划；阶段 2 冻结计划、资产、权限、风险策略和审批结果；
阶段 3 由隔离的 Codex Runtime 通过一次性 MCP capability 使用完整执行工具集。
通用远程 Shell 由 Center 持有资产凭据，R0 只允许确定性只读命令，R1/R2 必须先完成相应审批，R3 不签发 Grant。
旧事件中心的历史 Playbook 审批只保留兼容处理和存量任务收尾，不进入新执行中心链路。

## 1. 目标

在现有 SmartOps 本地中心基础上，将“托管式对话执行中心”升级为以下三阶段受控工作流：

1. Codex 分析用户任务、匹配资产、拆解步骤并生成不可变执行计划。
2. Codex 分析风险，SmartOps 确定性风险策略作最终裁决，并按风险等级自动授权、等待人工审批或阻断。
3. Codex 在批准范围内调用 SmartOps 工具执行任务、验证结果并将结果流式反馈到执行中心。

同时建设四层记忆系统，保证 Agent、Worker、容器或 Codex Thread 重启后，任务仍可恢复，审批和执行不会依赖模型上下文。

## 2. 冻结的架构边界

### 2.1 Center 与 Cloud

- **Center**：资产、凭据、用户身份、资产权限、任务状态、记忆、风险裁决、审批、工具注册、执行、验证和审计。
- **Cloud**：许可证、安装心跳、模型目录、额度、上游 API Key 注入、Responses API 中转和安全使用量元数据。
- Center 通过 Cloud 模型代理访问 OpenAI；上游 API Key 不进入 Center、浏览器、Agent 状态或任务记忆。
- Cloud 不运行客户任务执行 Agent，不连接客户资产，不保存客户任务记忆和完整提示词。
- Guard 继续作为本地许可证和动作能力准入边界，不承担 Agent 编排。

### 2.2 复用现有 7 Agent 模型

三阶段是工作流阶段，不新增第 8 种 Agent：

| 阶段 | 复用的现有 Agent | 新职责 |
|---|---|---|
| 阶段 1：计划 | `supervisor` | 增加 `operator_execution` 工作流，调用 Codex 生成计划快照 |
| 阶段 2：风险与审批 | `approval` | 增加 Codex 风险建议；最终风险和审批策略仍由确定性代码裁决 |
| 阶段 3：执行与验证 | `execution_verification` | 增加受控 Codex 工具循环；所有真实操作仍经 Tool Registry、Command Gate、Guard 和 `agent-actions` |

`interaction` 负责接收页面或消息渠道输入并绑定本地用户身份；它不审批、不执行。

### 2.3 commercial v1 兼容性

- 本方案属于 commercial v1 之后的 Agentic Mode 演进，不修改 v1 已交付承诺。
- `off` 模式保留当前同步兼容路径。
- `shadow` 只记录新系统的计划和风险判断，不创建新审批、不执行。
- `diagnosis` 允许计划、风险分析和 R0 只读观测，不允许写操作。
- `active` 才允许审批 Agent 和执行验证 Agent 接管完整流程。
- 新执行中心不再创建 Playbook 任务；旧事件审批路径仅作存量兼容，后续按独立迁移窗口下线。

## 3. 目标拓扑

```text
SmartOps 执行中心页面
  -> Center Backend（API、状态机、SSE）
  -> PostgreSQL（业务事实与安全记忆）
  -> agent-runtime 队列
  -> center-agent-runtime
       -> Codex Runtime Adapter
       -> Codex App Server
       -> SmartOps MCP Adapter
       -> Tool Registry / Command Gate
  -> agent-actions 队列
  -> center-agent-actions
  -> SSH/API/设备适配器
  -> 本地资产

Codex App Server
  -> Cloud Responses Proxy
  -> OpenAI API
```

### 3.1 Center Codex Runtime

新增 `center-codex-runtime` 运行单元，生产设计要求：

- SmartOps Wrapper 在容器内部通过 `stdio` 管理固定版本 Codex App Server。
- 不直接暴露 Codex App Server 的实验性 WebSocket 端口。
- 不挂载 Docker Socket、宿主根目录、资产凭据目录或 Center 加密密钥。
- App Server 工作目录使用 `tmpfs`；Codex Thread 只承担阶段内临时上下文。
- 容器不能直接访问客户资产网络；资产操作只能调用 SmartOps MCP 工具。
- 内置 Shell 即使被误调用，也只能看到隔离容器，不能访问资产或 Center 凭据。
- 只允许访问 Cloud 模型代理和 Center 内部 MCP/Tool Gateway。

如果 P0 证明固定版本 Codex App Server 无法通过自定义 Cloud Responses 代理稳定运行，则只替换 Runtime Adapter：Center 改用 Responses SDK 驱动同一 Agent 循环。状态机、记忆、审批、Tool Registry、MCP 和执行链路保持不变。

## 4. 端到端状态机

```text
created
  -> planning_queued
  -> planning
  -> waiting_clarification | planned | unsupported | planning_failed
  -> risk_assessing
  -> auto_authorized | pending_approval | blocked
  -> authorized | rejected
  -> execution_queued
  -> executing
  -> verifying
  -> completed | failed | uncertain | cancelled
```

状态规则：

- 所有迁移均使用持久化版本号和 compare-and-set。
- 所有队列投递均有幂等键，重复消息不得重复创建审批或执行。
- 用户修改任务、资产、参数或操作范围后，必须创建新计划版本。
- 原计划哈希变化后，旧风险评估、审批和执行授权立即失效。
- 写操作不自动重试。
- 命令已经发出但连接中断时，结果必须标记为 `uncertain`，资产租约保持隔离，等待管理员确认。

## 5. 阶段 1：任务分析与计划

### 5.1 输入

- 用户任务描述。
- 可选资产输入。
- `requested_by_user_id` 对应的本地身份和资产权限。
- 匹配后的资产目录子集。
- 有界 Asset Memory。
- 可用 Playbook 和 Tool Registry 安全目录。
- 当前许可证、运行模式和模型能力。

### 5.2 执行流程

1. `POST /api/execution-tasks` 创建 `ExecutionTask` 和 `AgentSession`，立即返回任务 ID。
2. 投递 `supervisor/operator_execution` 任务到 `agent-runtime`。
3. 确定性代码先完成用户身份、资产权限、资产候选和能力目录过滤。
4. `PhaseContextBuilder` 生成无秘密的计划上下文并计算 `context_hash`。
5. Codex 只能从 Center 提供的资产和工具目录中选择能力。
6. Center 对模型结构化输出执行 Pydantic 校验、资产归属校验、工具存在性校验和秘密扫描。
7. 生成不可变 `ExecutionPlanSnapshot`。

### 5.3 计划快照

```text
plan_id
execution_task_id
plan_version
plan_hash
objective
asset_ids
steps
tool_intents
command_scope
required_privilege
expected_results
verification_rules
stop_conditions
evidence_revision
context_hash
created_by_run_id
created_at
```

约束：

- 不保存 Codex 私有思考过程。
- 只保存结论、依据引用、假设、计划、验证方法和待澄清问题。
- 模型不能输出审批决定、用户角色、凭据或可直接绕过 Tool Registry 的执行载荷。
- 资产或任务不明确时进入 `waiting_clarification`，用户补充后生成计划 v2。

## 6. 阶段 2：风险分析与审批

### 6.1 Codex 风险建议

Codex 输出 `RiskProposal`：

```text
suggested_risk
risk_reasons
affected_assets
change_scope
possible_failures
required_approval_role
uncertainties
```

Codex 只负责语义分析和解释，不能最终决定风险等级或审批结果。

### 6.2 确定性风险引擎

新增 `RiskPolicyEngine`，最终风险为：

```text
effective_risk = max(
    codex_suggested_risk,
    tool_registry_risk,
    playbook_risk,
    command_policy_risk,
    asset_criticality_risk,
    actor_permission_risk
)
```

模型只能提高风险，不能降低 Tool、Playbook 或策略定义的基础风险。

默认策略：

- **R0**：只读，无副作用，自动授权。
- **R1**：低风险写操作；第一阶段默认仍需审批。只有系统管理员显式启用具体工具的自动执行策略后才可自动授权。
- **R2**：敏感变更，必须由系统管理员或配置的权责人审批。
- **R3**：禁止 Agent 自动执行；后续如需扩展，采用双人审批或专门人工流程。

### 6.3 不可变执行授权

无论自动授权还是人工审批，都必须生成一次性 `ExecutionGrant`：

```text
grant_id
plan_id
plan_hash
asset_ids
allowed_tools
allowed_commands
allowed_paths
allowed_network_targets
max_privilege
max_tool_calls
timeout_seconds
expires_at
issued_by
approval_request_id
grant_hash
status
```

授权必须绑定：

- 用户身份与当前用户状态。
- 资产权限。
- 许可证能力。
- 计划 ID、计划版本和计划哈希。
- 风险策略版本和哈希。
- Tool/Playbook 版本和参数哈希。
- 审批人、审批角色和审批时间。

任何一项不匹配均拒绝进入阶段 3。

## 7. 阶段 3：Codex 执行与验证

### 7.1 执行 Agent 输入

执行阶段只接收：

- 已批准的 `ExecutionPlanSnapshot`。
- 有效的 `ExecutionGrant`。
- 最新的安全资产事实摘要。
- 获批工具的类型化 Schema。
- 验证要求和停止条件。

不接收：

- 完整用户历史对话。
- 其他阶段的原始工具输出。
- 密码、Token、API Key、私钥或连接串。
- 未授权工具定义。

### 7.2 Agent 工具循环

```text
读取授权计划
  -> 调用只读工具确认当前状态
  -> 调用已授权执行工具
  -> 检查安全摘要
  -> 调用验证工具
  -> 生成任务结果
```

每个工具调用必须经过：

```text
MCP Adapter
  -> Tool Registry
  -> Command Gate
  -> 当前许可证检查
  -> 本地用户与资产权限检查
  -> ExecutionGrant 范围检查
  -> AgentSession/Task/Step 持久化上下文检查
  -> 资产写租约
  -> agent-actions
  -> Center 执行器
```

如果需要未授权命令、资产、路径、网络目标或权限：

```text
approval_scope_exceeded
  -> 立即停止
  -> 生成计划 v+1
  -> 重新风险判断和审批
```

### 7.3 Shell 工具

不得把无限制 Shell 直接注册给 Codex。建议注册：

```text
smartops.asset.observe.v1
smartops.playbook.execute.v1
smartops.shell.readonly.v1
smartops.shell.approved.v1
smartops.action.verify.v1
```

`smartops.shell.approved.v1` 第一版使用结构化命令：

```json
{
  "asset_id": "asset_000001",
  "executable": "df",
  "args": ["-h"],
  "cwd": "/",
  "timeout_seconds": 30
}
```

第一版禁止：

- 任意 `/bin/sh -c`、`bash -c`。
- 未审批的管道、重定向、命令替换和后台进程。
- 任意提权。
- 未授权网络访问。
- 读取凭据目录、密钥和敏感配置。
- 修改 Tool Registry、审批记录、风险策略或 Agent 自身运行环境。

复杂操作优先封装为 Playbook 或专用 Tool。确实需要 Shell 表达式时，必须按 R2 处理并冻结完整命令哈希。

## 8. 四层记忆系统

### 8.1 对话记忆

页面对话由 `AgentEvent` 顺序事件重建，事件至少包括：

```text
execution.task.created
planning.started
planning.clarification_requested
planning.completed
risk.started
risk.completed
approval.requested
approval.decided
execution.started
tool.started
tool.completed
verification.completed
execution.completed
execution.failed
execution.uncertain
```

事件只保存安全摘要和对象引用，不保存完整原始输出。

### 8.2 任务记忆

PostgreSQL 是任务事实来源：

```text
ExecutionTask
AgentSession
AgentTask
AgentStep
AgentEvent
ExecutionPlanSnapshot
RiskAssessment
ApprovalRequest
ExecutionGrant
ActionRun
TaskSummary
```

必须贯通：

```text
execution_task_id
session_id
task_id
step_id
plan_id
risk_assessment_id
approval_request_id
grant_id
action_run_id
idempotency_key
```

### 8.3 资产记忆

复用现有 `AssetMemory`：

- 每资产最多 10 条有效事实和 5 条已验证操作结果。
- 模型上下文总字符数不超过 8000。
- 支持过期、替代、来源引用和置信度。
- 只有验证成功的结果才能写为 `verified_fact` 或 `verified_action`。
- 模型推测只能写为有期限的 `diagnosis_summary`，不能伪装成事实。

### 8.4 知识记忆

第一版不引入 Hindsight、OpenViking 或向量数据库。知识来源为：

- Tool Registry。
- Playbook 目录。
- 风险策略。
- 资产类型规则。
- 经过审核的运维知识文档。

知识必须版本化并带哈希；风险和执行只能依赖当次快照引用的版本。

### 8.5 Codex Thread 与持久化记忆

- 一个用户任务对应一个 `AgentSession`。
- 三阶段使用独立、短生命周期的 Codex Thread。
- 不把完整主对话直接 fork 给执行 Agent。
- 每阶段通过 `PhaseContextBuilder` 生成无秘密的结构化上下文包。
- `AgentCodexRun` 只保存 Thread/Turn 标识、阶段、模型别名、上下文哈希、状态和 Token 元数据。
- Codex Thread 丢失时，从 PostgreSQL 快照创建新 Thread 继续。
- Thread 压缩只用于降低模型上下文，不作为授权、审批或执行事实。

## 9. 数据库变更

### 9.1 新表

```text
execution_plan_snapshots
risk_assessments
execution_grants
agent_codex_runs
```

### 9.2 扩展 execution_tasks

```text
requested_by_user_id
current_phase
active_plan_id
version
last_event_sequence
failure_category
```

### 9.3 扩展 approval_requests

```text
plan_id
plan_hash
policy_version
policy_hash
decided_by_user_id
```

### 9.4 扩展 action_runs

```text
session_id
plan_id
grant_id
agent_task_id
result_summary
output_redacted
```

要求：

- Center 和 Cloud 各自保持一个线性 Alembic head。
- PostgreSQL 生产和 SQLite 测试均可迁移。
- 新 JSON 字段使用 `RuntimeSafeJSON`。
- 所有输出在持久化前完成秘密扫描、脱敏和长度限制。
- 保留现有字段和 API 字段，旧任务可继续读取。

## 10. API 与页面

### 10.1 保留接口

```text
POST /api/execution-tasks
GET  /api/execution-tasks
POST /api/approvals/{id}/approve
POST /api/approvals/{id}/reject
GET  /api/action-runs
```

`POST /api/execution-tasks` 改为创建任务后快速返回，规划在 `agent-runtime` 异步执行；响应字段保持向后兼容。

### 10.2 新接口

```text
GET  /api/execution-tasks/{id}
GET  /api/execution-tasks/{id}/events?after_sequence=
GET  /api/execution-tasks/{id}/stream
POST /api/execution-tasks/{id}/messages
POST /api/execution-tasks/{id}/cancel
POST /api/action-runs/{id}/reconcile
```

### 10.3 页面行为

- 使用 SSE 代替每 3 秒轮询三个列表接口。
- 显示任务分析、资产匹配、计划 vN、风险原因、审批卡片、工具进度、验证结果和最终总结。
- SSE 重连通过 `after_sequence` 恢复，不丢事件、不重复展示。
- 用户补充任务要求后生成新计划版本；已存在的旧审批和 Grant 自动失效。
- `uncertain` 状态显示资产隔离原因和管理员确认入口。

## 11. 队列、恢复与并发

继续使用现有队列：

| 队列 | 用途 | 重试策略 |
|---|---|---|
| `default` | 采集任务 | 现有采集策略 |
| `agent-runtime` | 三阶段 Agent 编排 | 任务租约恢复；模型调用只按安全上下文幂等 |
| `agent-actions` | 真实写操作 | 不自动重试 |

不为三阶段流程新增第四条队列。

恢复规则：

- Scheduler 扫描无活动租约的非终态任务并重新投递。
- 同一 `idempotency_key + context_hash` 才允许复用模型结果。
- 同一幂等键配不同上下文必须拒绝。
- Agent Runtime 重启后从持久化任务状态恢复，不依赖旧 Thread。
- Action Worker 重启时，已发出但无法确认的写操作进入 `uncertain`，不得重放。

## 12. Cloud Responses 代理

Cloud 增加 OpenAI Responses 兼容的流式代理：

```text
Center Codex Runtime
  -> Cloud 许可证与额度检查
  -> 原子预算预留
  -> 注入上游 API Key
  -> OpenAI Responses API
  -> 流式返回 Center
```

Cloud 只保存：

- 安装标识。
- 模型别名。
- 请求状态和安全错误类别。
- Token 用量。
- 安全上下文哈希。
- 延迟和额度记录。

Cloud 不保存：

- 完整任务描述和提示词。
- 资产目录和资产凭据。
- Agent 任务记忆。
- Shell 输出。
- OpenAI API Key 明文。

## 13. 分批实施清单

### P0：协议验证，1–2 天

- [x] 固定 Codex 版本并生成对应 App Server Schema。
- [x] 验证 App Server 通过自定义 Cloud Responses 代理访问模型。
- [x] 验证 `thread/start`、`turn/start`、事件流和结构化输出。
- [x] 验证独立阶段 Thread 创建、终止和恢复策略。
- [x] 验证 SmartOps MCP 工具调用。
- [x] 验证内置 Shell 无法访问资产、Center 数据库和凭据。
- [x] 验证超时、取消、401、403、429、5xx 和流中断分类。
- [x] 形成 App Server 或 Responses SDK 的正式选择记录。

**P0 通过门槛**：模型、事件流、MCP和工具隔离同时成立。任一不成立，不进入数据库和业务改造。

### P1：持久化基础与状态机，3–4 天

- [x] 先编写迁移和状态机失败测试。
- [x] 增加计划、风险、Grant 和 Codex Run 数据表。
- [x] 扩展 `ExecutionTask`、`ApprovalRequest` 和 `ActionRun` 链接字段。
- [x] 增加 `requested_by_user_id` 和资产权限校验。
- [x] 增加任务版本 CAS、事件顺序和上下文幂等。
- [x] 保持 PostgreSQL/SQLite 迁移和一个 Alembic head。

### P2：阶段 1 Planning，4–5 天

- [x] 将同步规划改为 `supervisor/operator_execution` 异步任务。
- [x] 建设 `PhaseContextBuilder` 和 `ExecutionPlanSnapshot`。
- [x] 接入资产目录、Asset Memory 和工具目录。
- [x] 实现澄清、暂不支持和规划失败状态。
- [x] 保持当前固定 Playbook 选择路径兼容。
- [ ] 在 `shadow` 模式与当前规划结果对比。

### P3：记忆系统，3–4 天

- [x] AgentEvent 支持完整三阶段事件合同。
- [x] 增加任务记忆读取和阶段上下文重建。
- [x] 阶段 3 验证成功后写入 Asset Memory。
- [x] 增加过期、替代、截断、秘密扫描和来源追踪测试。
- [x] 验证 Thread 丢失和 Worker 重启后从 PostgreSQL 快照恢复。

### P4：阶段 2 Risk/Approval，4–5 天

- [x] 增加 Codex `RiskProposal` 合同。
- [x] 实现确定性 `RiskPolicyEngine`。
- [x] 实现 R0/R1/R2/R3 策略和本地用户权限。
- [x] 生成不可变、一次性、可过期的 `ExecutionGrant`。
- [x] 审批绑定计划、策略、工具和参数哈希。
- [x] 验证模型不能降低基础风险。

### P5：阶段 3 Execution，6–8 天

- [x] 实现 SmartOps MCP Adapter。
- [x] 将执行类 MCP 调用接入现有 Tool Registry 和 AgentToolCall 审计。
- [x] 注册 Codex Agent 通用远程 Shell 和验证工具；旧注册工具仅保留兼容。
- [x] 实现 Command Gate 与 ExecutionGrant 校验。
- [x] 复用 Guard、资产写租约、`agent-actions` 和 `uncertain` 隔离。
- [x] 增加超出授权后撤销 Grant、生成计划 v+1 并重新风险审批的流程。
- [x] 保证 Codex Runtime 不持有资产凭据。

说明：通用 Shell 仅在阶段 2 完成后开放。它绑定一次性 Grant、目标资产、最大权限、调用次数和超时；
R0 命令还必须通过只读命令门。资产凭据始终留在 Center，Codex Runtime 不可读取。

### P6：执行中心页面，3–4 天

- [x] 增加任务详情和事件查询接口。
- [x] 增加 SSE 事件流和断线恢复。
- [x] 页面展示计划、风险、审批、工具进度和验证结果。
- [x] 增加取消、澄清和 `uncertain` 管理员确认入口。
- [x] 保持所有客户可见文案为简体中文。

### P7：灰度与交付，2–3 天

- [x] `off` 验证旧路径。
- [ ] `shadow` 对比新旧规划和风险结果。
- [ ] `diagnosis` 验证只读阶段无写副作用。
- [ ] `active` 先开放 R0，再开放需审批的 R1/R2。
- [ ] 完成压力、故障恢复、秘密扫描和端到端测试。
- [x] 更新架构、部署、升级和商业版本文档。
- [ ] 部署到明确授权的测试目标后完成真实验收。

## 14. 端到端验收场景

1. “查看硬盘使用量”：匹配资产，R0 自动授权，调用只读工具并返回验证结果。
2. “检查 Nginx 配置”：只读执行，无人工审批。
3. “重载 Nginx”：R2 或策略定义风险，审批后执行。
4. 用户修改目标资产或任务描述后，旧审批不能执行。
5. Codex 提出未授权命令时，Command Gate 在建立 SSH 连接前阻断。
6. 非资产权责用户不能审批或执行。
7. Planning/Risk/Execution 任一阶段 Worker 重启后均可恢复。
8. 同一幂等键不会创建重复计划、审批或执行。
9. SSH 在命令发送后断开时，结果为 `uncertain`，不自动重试。
10. 密码、API Key、Token、私钥不能进入模型上下文、计划、事件、记忆、审计、日志或 API 响应。
11. SSE 重连不丢事件、不重复执行。
12. 计划、策略、Tool 或参数哈希变化后，旧 Grant 失效。
13. 现有固定 Playbook 审批执行链路继续兼容。
14. Codex 内置工具不能绕过 SmartOps Tool Registry。

## 15. 开发与交付验收命令

每个批次必须先有失败测试，再进行实现。批次完成前至少执行：

```bash
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
pytest -q <本批次目标测试>
git diff --check
```

发布影响批次还必须执行：

```bash
pytest -q
python -m compileall aiops_common center/backend cloud/backend
cd center/frontend && pnpm build
cd cloud/frontend && pnpm build
docker compose -f deploy/docker-compose/docker-compose.center.yaml config
docker compose -f deploy/docker-compose/docker-compose.cloud.yaml config
```

同时验证：

- Center 和 Cloud 各自只有一个 Alembic head。
- 所有新增队列生产者都有已部署消费者。
- `diagnosis` 模式不能创建审批或执行副作用。
- 写操作具备当前许可证、有效 Grant、审批身份、资产租约和超时。
- 结果不确定的写操作不自动重试。

## 16. 停止条件

出现以下任一情况，停止扩大开发范围并先修复边界：

- P0 无法证明 Cloud Responses 代理、MCP调用和工具隔离可用。
- Codex 内置 Shell 能接触资产网络、数据库或凭据。
- 模型可以绕过 Tool Registry、Command Gate、审批或 Guard。
- 计划、审批、Grant 和 ActionRun 无法通过持久化 ID 完整关联。
- 同一幂等键可以在不同上下文中复用。
- 写操作存在自动重试或无法正确进入 `uncertain`。
- Agent 状态、记忆、日志、审计、缓存、提示词或 API 响应可能包含秘密。
- Center 或 Cloud 出现多个 Alembic head。
- 队列生产者没有打包和部署对应消费者。
- 旧执行中心和固定 Playbook 路径出现兼容性回归。

## 17. 测试机与生产部署边界

- `192.168.88.98` 是用户明确指定的 SmartOps 测试中心；仅对该目标可按既定例外省略部署备份和回滚准备。
- 即使在 `192.168.88.98`，仍必须验证目标身份、数据库迁移、服务健康、Cloud链路和完整端到端任务。
- 生产环境或其他服务器必须重新确认目标、备份和回滚方案，不能套用测试机例外。
- Cloud 正式域名按 `https://ops-cs.jswangsu.com` 设计；实施前必须重新验证 HTTPS、许可证接口和 Responses 代理的实时可用性。

## 18. 完成定义

本方案不以“代码已写”“本地测试通过”“服务健康 200”或“已提交 Commit”作为最终完成。

最终完成必须同时满足：

1. P0–P7 全部通过。
2. 三阶段状态、四层记忆、审批、Grant、工具调用和执行结果在页面完整可见。
3. 所有安全和恢复场景通过。
4. 测试中心真实端到端任务通过。
5. 相关代码、迁移、Compose、文档和测试进入正式 `main`。
