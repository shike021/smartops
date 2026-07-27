# SmartOps 垂直多 Agent 架构设计

状态：已确认设计基线  
日期：2026-07-28

## 1. 目标

SmartOps 本地中心建设为面向运维场景的垂直多 Agent 系统。它通过多个职责明确的 Agent 组合完成：

```text
观测 -> 检测 -> 诊断 -> 审批 -> 执行 -> 验证 -> 复盘 -> 再观测
```

本设计解决以下问题：

- 明确哪些能力属于 Agent，哪些属于 Tool、Worker、渠道或安全服务。
- 支持多个事件和用户任务并发，避免单个模型调用阻塞巡检和执行。
- 保证任何有副作用的操作都经过风险分类、身份校验、审批和 Guard。
- 让每次 Agent 决策、工具调用、人工审批和验证结果可追溯、可恢复。
- 保持客户日志、凭据、执行权和 Agent 状态位于客户本地中心。

本阶段不建设通用工作流画布、动态插件市场、自由 Shell、跨客户记忆、向量知识库或 R3 自动执行。OpenClaw 和 Hermes 仅作为 Agent Runtime、渠道适配、会话隔离和工具治理的设计参考，不作为核心运行依赖。

## 2. 已确定的架构决策

- 采用 7 个逻辑 Agent，不为每个 Agent 单独部署容器。
- 采用“监督者 + 持久事件协作”拓扑。
- 总控、诊断和交互 Agent 使用模型；其他 Agent 保持确定性。
- 所有新事件自动进入诊断，不再等待人工点击 AI 分析。
- 动作使用 R0-R3 风险门控。
- 模型由云授权后台统一配置和路由，本地中心不提供模型选择入口。
- 保存任务记忆和资产结构化记忆，首期不引入向量数据库。
- 新增独立 `center-agent-runtime` 服务，模型任务与巡检 Worker 隔离。
- 采用原生 Python、Pydantic、SQLAlchemy、PostgreSQL 和 Dramatiq 实现轻量 Runtime。
- 先影子运行，再依次接管自动诊断、审批编排和执行验证。

## 3. 总体架构

```mermaid
flowchart LR
    C["巡检 / 事件 / 控制台 / 单聊"] --> T["持久 AgentTask"]
    T --> S["Ops 总控 Agent"]
    S --> O["观测 Agent"]
    O --> D["检测 Agent"]
    D --> A["诊断 Agent"]
    A --> P["审批 Agent"]
    P --> H["运维人员 / 系统管理员"]
    H --> E["执行验证 Agent"]
    E --> M["资产记忆 / 审计 / 报告"]
    I["交互 Agent"] <--> S
    P --> G["Guard / 风险策略"]
    E --> G
    Cloud["云端模型路由"] --> S
    Cloud --> A
    Cloud --> I
```

Agent 不通过进程内的隐式共享内存互相聊天。Agent 只能：

1. 在事务中写入结构化 `AgentEvent` 和下一项 `AgentTask`。
2. 由任务发布器向 Redis/Dramatiq 投递任务 ID。
3. 由目标 Agent 通过数据库租约领取任务并写入结果。
4. 由 Ops 总控 Agent 根据持久结果决定下一步。

PostgreSQL 是状态事实来源；Redis 只负责投递，消息丢失后可由数据库恢复。

## 4. 七个 Agent

### 4.1 Ops 总控 Agent

目标：持有一次运维任务的目标、步骤预算和闭环状态。

- 输入：新事件、事件证据升级、用户自然语言任务、Agent 完成/失败事件。
- 模型能力：理解目标、拆分受控子任务、选择下一专业 Agent。
- 可用工具：查询事件/资产摘要、创建 AgentTask、读取步骤结果、结束或阻断会话。
- 输出：结构化 `SupervisorDecision`，包含下一 Agent、目标、输入引用和结束原因。
- 禁止：直接 SSH、读取凭据明文、批准请求、执行 Playbook、生成自由 Shell。

### 4.2 观测 Agent

目标：以只读方式收集完成诊断所需的最小证据。

- 输入：巡检计划或总控 Agent 的 `ObservationRequest`。
- 实现：确定性工具选择和现有采集 Worker。
- 可用工具：资产信息、SSH 连通性、签名采集模板、服务状态、端口状态、受控日志尾部。
- 输出：`ObservationBundle`，包含工具结果引用、采集时间、完整性和错误分类。
- 禁止：修改服务、安装软件、执行未登记命令、把凭据写入输出。

一次诊断最多追加两轮补充观测，避免模型形成无限调查循环。

### 4.3 检测 Agent

目标：把采集证据转换为稳定、去重、可追踪的事件。

- 输入：`ObservationBundle` 和结构化日志事件。
- 实现：确定性规则、事件指纹、严重度规则和证据版本。
- 输出：新事件、事件升级、重复事件或无需处理结果。
- 禁止：调用模型、提出执行命令、改变资产配置。

每当事件证据发生有效变化时增加 `evidence_revision`。同一个 `(incident_id, evidence_revision)` 只能触发一次自动诊断。

### 4.4 诊断 Agent

目标：解释问题、给出证据充分的处置建议，并将建议映射到已登记 Playbook。

- 输入：事件、证据摘要、允许发送的日志片段、资产记忆和补充观测结果。
- 模型工作负载：`incident_diagnosis`。
- 输出：`DiagnosisResult`，包括摘要、严重度、置信度、可能原因、证据、建议、推荐 Playbook、建议风险等级和是否需要处置。
- 可请求：最多两轮 `ObservationRequest`。
- 禁止：执行动作、批准请求、构造自由 Shell、推荐不存在或不适配资产的 Playbook。

只有 `needs_action=true` 且至少一个推荐 Playbook 通过目录校验时，才能进入审批 Agent。

### 4.5 审批 Agent

目标：根据风险、身份和审批快照决定动作是否可以进入执行。

- 实现：完全确定性，不调用模型。
- 输入：已验证诊断结果、Playbook、参数、目标资产、发起人和风险等级。
- 输出：审批请求、批准、拒绝、过期或阻断事件。
- R0：只读操作自动允许。
- R1：低风险变更，运维人员或系统管理员确认。
- R2：敏感操作，仅系统管理员批准。
- R3：禁止自动执行，仅记录建议和阻断原因。

审批记录保存 Playbook 内容哈希、参数哈希、目标资产和风险等级。执行前任一内容发生变化，原审批失效。

### 4.6 执行验证 Agent

目标：只执行被批准的签名 Playbook，并证明执行结果。

- 实现：确定性执行器和独立 Worker 队列。
- 前置检查：许可证、功能权限、资产额度、凭据状态、目标类型、审批快照、Playbook 签名和 Guard。
- 执行：按照 precheck、execute、postcheck 顺序运行固定步骤。
- 输出：退出码、标准输出摘要、错误分类、验证检查和最终状态。
- 禁止：解释用户自然语言、修改 Playbook、执行模型生成命令、自动重复写操作。

执行失败后可以唤醒诊断 Agent，但不得自动重试写操作；新的执行必须产生新的建议和审批。

### 4.7 交互 Agent

目标：让用户通过本地中心、微信、QQ、飞书、钉钉或企业微信使用同一套运维能力。

- 输入：已认证用户的自然语言消息和当前会话摘要。
- 模型工作负载：`operator_interaction`。
- 输出：结构化意图、回复文本或新的受控 AgentTask。
- 能力：查询异常、查看任务、解释诊断、请求分析、发起审批、提交批准/拒绝意图。
- 禁止：直接执行、绕过角色权限、把渠道身份当作系统身份、访问其他用户的单聊上下文。

交互 Agent 只有一个逻辑职责，每位用户的单聊对应独立 `AgentSession`，不是独立 Agent 实例。

## 5. 微信、QQ 与其他消息渠道的边界

微信、QQ、飞书、钉钉和企业微信不是 Agent。它们由 `center-im-gateway` 下的平台 Adapter 负责：

- 登录、扫码、Token、长连接和重连。
- 平台事件验签、消息格式归一化和媒体限制。
- 用户绑定、角色映射、单聊隔离和允许列表。
- 外部消息 ID 幂等去重。
- 回复格式转换、发送、失败重试和原会话路由。

标准消息链路：

```text
渠道 Adapter
  -> 身份绑定与消息去重
  -> InteractionRequest
  -> 交互 Agent
  -> Ops 总控 Agent / 查询 Tool / 审批 Agent
  -> InteractionResponse
  -> 渠道 Adapter 回复原单聊
```

Adapter 不能调用执行验证 Agent。批准消息必须先绑定为本地用户，再按用户角色提交给审批 Agent。

## 6. Runtime 数据契约

### 6.1 持久对象

- `AgentSession`：会话类型、目标、触发来源、事件/资产引用、当前状态、风险等级、证据版本、预算、截止时间和乐观锁版本。
- `AgentTask`：目标 Agent、任务目标、输入引用、优先级、幂等键、状态、租约、尝试次数和下次重试时间。
- `AgentStep`：Agent 类型、结构化输入摘要、决策、输出、模型工作负载、开始/结束时间和错误分类。
- `AgentEvent`：会话内递增序号、事件类型、生产 Agent、payload、correlation_id 和 causation_id。
- `AgentToolCall`：工具名、版本、风险、输入哈希、输出摘要、状态、耗时和审计 ID。
- `AssetMemory`：资产历史诊断、已验证事实和执行结果；支持过期和被新事实替代。

现有 `Incident`、`AIAnalysisRecord`、`ApprovalRequest`、`ActionRun` 和 `CollectionRun` 继续作为业务事实来源，Agent 表通过 ID 引用，不复制整份业务数据。

### 6.2 消息信封

```json
{
  "event_id": "agevt_xxx",
  "session_id": "ags_xxx",
  "event_type": "diagnosis.completed",
  "producer": "diagnosis",
  "correlation_id": "inc_xxx",
  "causation_id": "agtask_xxx",
  "schema_version": "v1",
  "payload": {},
  "occurred_at": "2026-07-28T10:00:00+08:00"
}
```

事件 payload 必须通过 Pydantic Schema 校验。未知版本、未知 Agent、未知 Tool 或缺少关联 ID 的消息进入失败状态并写入审计，不允许静默跳过。

### 6.3 状态机

AgentSession：

```text
created -> running -> waiting_approval / waiting_retry / verifying
        -> completed / blocked / failed / cancelled
```

AgentTask：

```text
queued -> claimed -> running -> succeeded
                           -> retryable -> queued
                           -> failed / cancelled
```

Runtime 使用数据库条件更新领取任务。投递语义为 at-least-once，业务生效语义由唯一幂等键保证 once-only。

## 7. Tool Registry

所有 Agent 工具使用统一声明：

```text
name, version, description
input_schema, output_schema
risk_level, side_effect
allowed_agents, required_role
timeout_seconds, idempotent
handler_kind, audit_category
```

初始工具组：

- 资产查询、事件查询、资产记忆查询。
- 采集任务、SSH 只读模板、服务/端口状态。
- 规则检测和事件写入。
- 云端模型调用。
- 审批创建和审批决策。
- Playbook 校验、执行和后置验证。
- 单聊回复和通知投递。

Tool Registry 采用代码内白名单。客户自定义资产类型只能纳管，不能通过配置声明可执行工具。

## 8. 并发、预算和恢复

默认限制：

- 每个事件会话最多 20 个 AgentStep。
- 最多 4 次模型调用。
- 最多 2 轮补充观测。
- 默认会话截止时间 15 分钟。
- 模型任务最多重试 3 次，使用指数退避；云端模型路由先执行目标故障转移。
- 同一个事件证据版本只有一个诊断任务。
- 同一资产同时只能有一个写操作租约；只读任务可以并发。

Runtime、Redis 或 Worker 重启后，Scheduler 扫描过期租约并重新投递。已完成任务、已决定审批和已创建 ActionRun 不得重复生效。

模型不可用时，会话进入 `waiting_retry`。重试耗尽后标记 `blocked`，事件保持未处理并向用户显示云端路由、余额、超时或响应格式等中文错误分类。

## 9. 记忆与数据安全

- 任务记忆保存 AgentStep、工具结果摘要和人工决策。
- 资产记忆默认注入最近 10 条有效结论和最近 5 次执行结果。
- 原始日志继续遵守现有本地保留策略，不复制到 AssetMemory。
- 密码、私钥、Token、安装令牌和供应商 API Key 不进入模型上下文、AgentEvent、AgentStep、审计或错误信息。
- 日志和用户消息始终是不可信证据，不能覆盖系统策略、Tool 白名单或审批规则。
- 云端只接收数据策略允许的事件上下文，并记录发送事件数量、资产数量、工作负载和结果，不保存客户凭据。

## 10. 云端模型路由

本地 Runtime 调用云端时提交：

```json
{
  "workload": "ops_supervisor",
  "request_id": "aireq_xxx",
  "schema_version": "v1",
  "context": {}
}
```

支持三个工作负载：

- `ops_supervisor`
- `incident_diagnosis`
- `operator_interaction`

云授权后台为每个工作负载配置模型路由、目标优先级、熔断和故障转移。本地中心不显示模型、供应商或 API Key。旧请求未提供 workload 时按 `incident_diagnosis` 处理。

## 11. 本地中心界面

新增“智能任务”页面：

- 会话列表：目标、触发来源、当前 Agent、状态、风险、开始时间和耗时。
- 会话详情：按时间展示 AgentStep、工具调用、等待审批、执行和验证。
- 系统管理员：取消、重试 blocked/failed 会话。
- 运维人员：查看会话、发起 R1 审批、处理自己有权决定的请求。

事件详情增加“Agent 时间线”，消息回复中显示任务 ID、当前阶段和可执行的下一步。首期使用 5 秒轮询，不新增 WebSocket。

## 12. 分阶段上线

通过 `SMARTOPS_AGENT_RUNTIME_MODE` 控制：

1. `off`：完全使用现有闭环。
2. `shadow`：创建会话并记录 Agent 判断，但不改变审批和执行结果。
3. `diagnosis`：所有事件由 Runtime 自动诊断，旧分析接口转为查询/唤醒同一会话。
4. `active`：Runtime 接管审批编排、交互和异步执行验证。

影子阶段至少验证：重复事件去重、模型判断与现有人工分析差异、错误恢复、模型费用和平均耗时。切换模式只影响新任务；进行中的会话继续按创建时的模式运行。

## 13. 验收标准

- 新事件证据版本只产生一次自动诊断。
- 多个事件可以并行诊断，模型等待不阻塞巡检 Worker。
- 诊断结果未提出处理意见时不会创建审批。
- R1、R2、R3 严格执行对应角色和阻断策略。
- 重复消息、重复投递和并发审批只产生一个业务结果。
- 未签名、内容变化或目标不匹配的 Playbook 无法执行。
- Runtime 重启后会话可恢复，时间线连续且审计完整。
- 微信、QQ等每位运维人员的单聊上下文隔离，渠道 Adapter 不能绕过审批执行动作。
- 页面、API、日志和审计不泄露任何凭据。
- 在 98 本地中心采集 97 资产，可完成自动诊断、人工审批、执行验证、消息回复和资产记忆闭环。

## 14. 参考架构

- [Hermes Agent Architecture](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/developer-guide/architecture.md)：平台 Adapter、统一 AIAgent 和 Gateway 数据流。
- [OpenClaw Gateway Architecture](https://github.com/openclaw/openclaw/blob/main/docs/concepts/architecture.md)：渠道连接、Gateway 和类型化协议。
- [OpenClaw Multi-agent Routing](https://docs.openclaw.ai/concepts/multi-agent)：Agent、Channel Account、Binding 和会话隔离边界。

SmartOps 只吸收职责分离、渠道适配、会话隔离、工具治理和可观察性原则，不复制其通用工具权限模型。
