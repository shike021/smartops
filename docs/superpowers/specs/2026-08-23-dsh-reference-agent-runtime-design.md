# DSH 参考下的 SmartOps 下一代 Agent Runtime 设计分析

状态：已确认研究范围  
日期：2026-08-23

## 1. 目标

将 DeepSeek Harness（DSH）作为 SmartOps 下一轮 Agent Runtime 的高质量参照物，先完成可复核的源码研究和差距分析，再以 SmartOps 现有 Python 技术栈重建面向最终产品的 Runtime。

本阶段不把 DSH 加入生产依赖，不运行 DSH Sidecar，也不复制 DSH 的通用开发 Agent 产品形态。SmartOps 必须保留持久任务、审批、执行和安全边界所代表的产品能力，但允许为最终架构重建其尚未发布的内部实现。

### 1.1 开发阶段前提

SmartOps 尚未正式发布，没有生产用户和必须兼容的历史生产数据。因此本轮不以“最小修改现有实现”为目标，而以“形成可以长期演进的最终架构”为目标：

- 允许重新划分 Agent Runtime 内部模块、接口和依赖方向。
- 允许调整尚未发布的内部 API、数据库 Schema 和迁移链。
- 允许删除过渡代码、旧构造路径、重复状态和没有接线的兼容层。
- 不建立长期运行的新旧双 Runtime，也不为旧内部实现保留永久开关。
- Demo 和测试数据可以通过受控重建验证；无需为无用户数据承担生产兼容成本。
- 重构完成时只能保留一条正式生产路径和一套权威状态模型。

“最终架构优先”不表示降低安全要求。客户本地数据和执行权、人工审批、风险门控、凭据隔离、持久恢复、幂等和审计仍是不可改变的产品约束。

研究和重构最终要回答以下问题：

1. SmartOps 的 Agent 能力如何通过稳定接口装配，而不是继续依赖分散的构造和条件注册。
2. Agent 工具如何形成统一、不可绕过、可观察的执行管线。
3. 七个 Agent 的 Prompt、上下文、工具和预算如何按作用域组合。
4. 长会话和大日志结果如何控制模型上下文，同时保留可审计的业务事实。
5. 哪些运行时不变量应在生产运行期间持续检查。
6. 将来引入其他 Agent Provider 时，如何不改变 SmartOps 的审批和执行权归属。

## 2. 研究基线

首轮研究固定在官方标签 `dsh-v0.1.1-rc.2`，完整 commit 为 `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e`。该版本要求 Node.js `^22.19.0 || >=24.0.0`，根项目采用 MIT 许可证。官方仍将其标记为 Developer Preview，并明确提示可能发生破坏性兼容变化。完整哈希、获取命令和许可证边界记录在 [`docs/research/dsh/baseline.md`](../../research/dsh/baseline.md)。

正式研究开始时必须记录以下不可变基线：

- DSH 仓库 URL、完整 Git commit SHA、提交时间和根包版本。
- 所有被研究 package 的路径、版本和直接依赖。
- `LICENSE` 与 `THIRD_PARTY_NOTICES.md` 的 SHA-256。
- 研究日期及研究者。

后续研究只针对该 commit。若要研究新版本，必须建立新的差异记录，不能静默更新基线。

主要官方资料：

- [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)
- [Architecture](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md)
- [Core](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/core.md)
- [Tools](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/tools.md)
- [Subagent](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/subagent.md)
- [Compaction](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/compaction.md)
- [Runtime Invariants](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/invariants.md)

## 3. SmartOps 当前基线

SmartOps 当前采用七个逻辑 Agent：

```text
Supervisor
Observation
Detection
Diagnosis
Approval
Execution Verification
Interaction
```

当前生产边界已经确定：

- PostgreSQL 是 Agent 和业务状态的事实来源。
- Redis/Dramatiq 只负责投递，数据库租约负责领取、心跳和恢复。
- `AgentSession`、`AgentTask`、`AgentStep`、`AgentEvent` 和 `AgentToolCall` 保存持久轨迹。
- `Incident`、`AIAnalysisRecord`、`ApprovalRequest`、`ActionRun` 和 `CollectionRun` 保存业务事实。
- `off`、`shadow`、`diagnosis`、`active` 控制 Agent 接管范围。
- 审批和执行 Agent 只允许在有效 `active` 模式产生业务副作用。
- 云端托管模型，供应商 API Key 不进入本地中心。
- 凭据、原始密钥和安装令牌不能进入 Prompt、Agent 状态、审计、缓存或 API 响应。

已有实现的优势：

1. 业务状态和 Agent 状态分离，Agent 记录通过 ID 引用业务事实。
2. 数据库租约、任务心跳、过期恢复和幂等键适合生产运维。
3. 审批快照、风险等级、角色和 Playbook 验证属于代码控制，不交给模型。
4. Tool Registry 已具备代码白名单、Pydantic 输入校验、身份校验、安全摘要和独立审计事务。
5. 模型调用具有持久预算、双重 Schema 校验和安全错误分类。

主要差距：

1. `AgentDispatcher` 只解决 Handler 映射，尚未形成完整的能力作用域和生命周期。
2. Tool Registry 的策略、超时、指标、执行和结果投影仍耦合在单一调用流程中。
3. Prompt 主要由各 Agent 自行构建，缺少有序、可测试的统一 section 装配。
4. 工具可见性主要通过 Agent 类型白名单控制，缺少会话级和任务级作用域叠加。
5. 缺少统一的上下文容量测量、压缩策略和大结果 Spill 协议。
6. 当前 invariant checker 主要检查静态拓扑，在线跨事件不变量仍不完整。
7. 将来接入其他 Agent 实现时缺少明确的 Provider 能力协商契约。

## 4. DSH 借鉴矩阵

### 4.1 直接吸收设计思想

| DSH 能力 | SmartOps 借鉴方式 | 目的 |
|---|---|---|
| Capability Seam | Python `Protocol` 加 Provider Registry | 稳定接口与可替换实现 |
| Agent Scope | 每次任务建立不可变 Invocation Context | 隔离工具、预算、身份和取消信号 |
| Prompt Sections | 有序 section registry 和严格变量解析 | 消除 Prompt 拼接漂移 |
| Tool Pipeline | pre-policy、单调 Guard、wrapper、execute、post-policy、projection | 安全策略不可被后续扩展放宽 |
| Typed Tool Output | Pydantic 输入与规范输出双校验 | 防止工具结果污染模型和状态 |
| Runtime Invariants | 包/模块拥有在线不变量检查器 | 发现不可能的跨事件状态 |
| Capability Descriptor | Provider 显式声明能力 | 不支持时失败，不静默降级 |
| Compaction/Spill | 本地持久摘要和受控结果引用 | 控制长会话和日志 Token |
| Reversible Effects | 显式注册句柄和释放顺序 | Worker 停机、取消和测试隔离 |

### 4.2 适配后再吸收

| DSH 能力 | 必须适配的 SmartOps 约束 |
|---|---|
| Session Event Log | 只能作为模型可见轨迹投影，不能替代业务事实表 |
| Agent Loop | 必须受最大步骤、最大模型调用、截止时间和允许转移约束 |
| Skills | 只能是经过版本控制的运维知识和指令，不能动态获得执行权 |
| Subagent Provider | 子 Agent 只能返回结构化建议，不能取得审批或执行能力 |
| Parallel Tool Calls | 只有声明为只读且并发安全的工具可以并行 |
| Context Compaction | 原始证据留在本地事实存储，摘要必须带来源和版本 |

### 4.3 明确拒绝

- 不引入通用自由 Shell、文件编辑、包安装或开发工作区工具。
- 不用进程内 Agent 状态或 Job Registry 替代数据库任务和租约。
- 不用 JSONL 作为审批、执行、事件或操作历史的权威存储。
- 不用单次工具确认替代 SmartOps 的角色、风险和上级审批。
- 不允许模型生成命令后直接进入生产执行。
- 不允许客户通过动态插件声明新的可执行资产能力。
- 不允许子 Agent、外部 Agent 或渠道 Adapter 绕过本地 Tool Registry。

## 5. 目标架构

下一代 Runtime 分成持久控制层和单次调用层。

```mermaid
flowchart TB
    Trigger[事件 / 巡检 / 单聊 / 控制台] --> Durable[持久控制层]
    Durable --> Task[AgentTask + Lease]
    Task --> Invocation[单次 Agent 调用层]
    Invocation --> Scope[Invocation Scope]
    Scope --> Prompt[Prompt Section Registry]
    Scope --> Capability[Capability Registry]
    Scope --> Tools[Tool Pipeline]
    Scope --> Context[Context Budget + Spill]
    Invocation --> Result[Typed Agent Result]
    Result --> Durable
    Durable --> Domain[业务事实 / 审批 / 执行 / 审计]
```

### 5.1 持久控制层

继续由现有 Python Runtime 负责：

- Agent 会话、任务、步骤和事件状态机。
- PostgreSQL 条件领取、租约、心跳和恢复。
- Dramatiq 队列投递。
- 幂等键、模型预算、截止时间和重试策略。
- 业务事实、人工审批、执行验证和审计。

该层不依赖 DSH，也不因内部调用层重构改变 API 或数据库事实归属。

### 5.2 单次 Agent 调用层

每次领取任务后创建 `AgentInvocationContext`，包含：

```text
session_id, task_id, step_id, agent_type
runtime_mode, actor_identity, license_snapshot
deadline, cancellation, budgets
allowed_capabilities, allowed_tools
correlation_id, causation_id
```

调用层只在当前任务生命周期内存在。任何需要跨重启保存的数据必须通过 Repository 写入持久控制层，不能依赖进程内对象。

### 5.3 Capability Registry

初始能力接口：

```text
ModelProvider
PromptSectionProvider
ToolProvider
ContextProvider
MemoryProvider
ChannelProvider
InvariantProvider
AgentProvider
```

Provider 注册必须返回可释放句柄。重复名称、缺失依赖、不兼容版本或能力不足都要在 Worker 启动时失败，不能运行中静默跳过。

### 5.4 Tool Pipeline

统一执行顺序：

```text
resolve
-> freeze and validate input
-> identity/mode/license policy
-> monotonic guards
-> timeout/metrics wrapper
-> execute
-> validate canonical output
-> safe projection
-> durable result and audit
```

单调 Guard 只能返回拒绝理由，不能返回允许。即使前置扩展已允许，Guard 仍可拒绝；任何后置处理都不能恢复被拒绝的调用。

工具结果分成三个视图：

- `canonical_value`：当前执行中的完整规范值，不默认持久化。
- `model_projection`：限制大小、去除秘密、可发送给模型的内容。
- `audit_projection`：可持久审计的安全摘要和对象引用。

### 5.5 Prompt 和上下文

Prompt 按以下固定层级组装：

```text
-100 平台安全基线
-80  SmartOps 产品和数据边界
-60  当前 Agent 职责与禁止事项
-40  运行模式、身份、预算和截止时间
-20  可用 Tool 与输出 Schema
0    任务目标
20   事件、资产和记忆上下文
40   本轮补充上下文
```

所有变量必须显式声明。缺少变量、重复 section ID 或顺序冲突时任务失败并进入安全错误分类。

### 5.6 Compaction 和 Spill

- 模型请求前测量系统 Prompt、工具 Schema、历史和当前上下文。
- 达到目标模型上下文窗口的 75% 时开始压缩；不得等到上游拒绝后才处理。
- 原始业务事实不被压缩或删除，只压缩模型可见投影。
- 大于配置阈值的日志和工具文本写入客户本地 Spill Store，模型只接收摘要、对象引用和读取提示。
- Spill 内容有租户边界、TTL、大小限制和访问审计，不包含解密凭据。
- 压缩摘要包含来源事件序号、证据版本、摘要模型和内容哈希。

### 5.7 Runtime Invariants

在线检查至少覆盖：

- 终态任务不能再次领取或写入结果。
- 没有 `running` Step 的 ToolCall 不能执行。
- 失去租约的 Worker 不能提交成功。
- `diagnosis` 模式不能创建审批或 ActionRun。
- `waiting_approval` 会话必须关联有效审批。
- 审批快照与执行 Playbook、参数、资产和证据版本一致。
- 一个资产不能同时存在两个有效写租约。
- 模型调用预算不能超过会话上限。
- 终态事件必须存在对应开始事件和正确 causation 链。

在线不变量失败时应阻止当前副作用、记录安全错误分类并告警，不在错误中记录原始输入或密钥。

## 6. 七个 Agent 的影响

七个逻辑 Agent 数量和职责保持不变。

| Agent | 下一轮主要改造 |
|---|---|
| Supervisor | 使用受限 Agent Provider 和统一 Prompt；状态转移仍由代码拥有 |
| Observation | 使用只读 Tool Scope、并发安全声明和 Spill |
| Detection | 保持确定性；补充运行时不变量和统一事件投影 |
| Diagnosis | 使用 Prompt Registry、上下文预算、结构化输出和补充观测 Tool Scope |
| Approval | 保持确定性；接入单调 Guard 和审批快照不变量 |
| Execution Verification | 保持独立队列；接入取消、租约和不可确定结果不变量 |
| Interaction | 使用会话级 Scope、Prompt Registry、Compaction 和渠道身份上下文 |

DSH 的借鉴目标是改善七个 Agent 的共同 Runtime，而不是增加第八个“DSH Agent”。

## 7. 研究方法和证据要求

每个专题必须同时阅读：

1. DSH subsystem 文档和 package README。
2. Service Definition、至少一个 Provider 和至少一个 Consumer 的源码。
3. 对应测试、Agent Note 和运行时 invariant。
4. SmartOps 对应生产路径和测试。

每项结论必须分类：

```text
adopt       原样吸收设计原则
adapt       结合 SmartOps 边界改造
reject      明确不采用
defer       有价值但当前没有业务需求
```

每条结论必须包含 DSH 文件与 commit、SmartOps 文件、适用原因、风险、验证方式和决策负责人。只阅读 README 得出的结论不能进入重构计划。

## 8. 实施策略

采用“专题研究 + Python 原生最终架构重建”：

```text
固定 DSH 基线
-> 专题源码研究
-> SmartOps 差距矩阵
-> 阶段 ADR 和详细设计
-> 失败测试
-> Python 原生实现
-> 隔离测试和无副作用验证
-> 一次正式切换
-> 删除旧实现
-> 接管门槛评审
```

六个专题按顺序推进：

1. Capability Seam 与生命周期。
2. Tool Pipeline、作用域和单调安全门。
3. Prompt、Preset、Skill 与上下文组装。
4. Session 投影、Memory、Compaction 与 Spill。
5. Runtime Invariant、追踪和故障恢复。
6. Agent Provider、Subagent 能力协商与多模型并发。

每个专题单独形成 ADR、设计文档和实施计划。专题可以分别研究，但生产代码按目标模块边界重建，不保留长期双轨。前一专题没有通过目标架构测试和架构检查时，不开始下一专题的代码改造。

最终切换前允许短期测试适配器用于行为对照，但该适配器不能进入发布镜像。切换完成后必须删除旧 Dispatcher 构造、旧 Tool 调用、旧 Prompt 拼装和其他被替代路径，再运行完整验收。

## 9. 成功标准

- DSH 研究结论全部具有源码和测试证据，不依赖宣传描述。
- DSH 不出现在 SmartOps 生产依赖和交付镜像中。
- 七个 Agent 的职责、审批权和执行权没有扩张。
- Agent Handler 可通过统一 Invocation Context 获得能力，不再自行拼装基础设施。
- 所有 Agent Tool 经过同一安全管线，拒绝不能被后续扩展放宽。
- Prompt section、工具可见范围和 Provider 能力都有独立契约测试。
- 长会话和大日志不会因上下文溢出造成不可恢复失败。
- Runtime 重启、Redis 丢消息、租约过期和模型超时后仍可恢复。
- `off`、`shadow`、`diagnosis`、`active` 继续作为最终产品的运行安全模式，而不是新旧 Runtime 兼容开关。
- 发布代码中不存在新旧 Runtime 双轨、废弃 Handler 构造或旧工具调用旁路。
- Runtime 内部依赖只能朝向契约层，七个 Agent 不直接构造共享基础设施。
- 所有秘密边界和现有 Agent invariant checker 继续通过。

## 10. 停止条件

出现以下任一情况，停止当前重构并回到设计评审：

- 需要把 DSH 或 Node.js 加入正式中心安装包才能完成当前阶段。
- 需要把 PostgreSQL 之外的存储变成 Agent 或业务状态事实来源。
- 新能力允许模型、子 Agent 或渠道绕过审批执行链路。
- Provider 生命周期无法与数据库任务生命周期和 Worker 停机语义对齐。
- Prompt、Tool、Spill 或审计可能保存凭据或原始密钥。
- 新增队列没有部署消费者、迁移、健康检查和恢复处理。
- 最终架构无法通过隔离测试或无副作用模式验证。

## 11. 非目标

- 不建设通用 Agent 插件市场。
- 不建设客户可编辑的 Agent 工作流画布。
- 不引入自由 Shell 或模型生成命令执行。
- 不改变客户只能通过本地中心访问运维 Agent 的产品边界。
- 不在本轮增加新的资产执行适配器。
- 不因为研究 DSH 而重写前端、消息渠道或云模型中转站。
