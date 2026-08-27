# SmartOps Agent Capability Runtime 设计

状态：方案 A 已确认，待文档评审
日期：2026-08-27
上游决策：`docs/research/dsh/decision-matrix.md`

## 1. 目标与范围

Task 7 建立 SmartOps 下一代 Agent Runtime 的能力装配内核，但不切换当前生产入口。交付内容包括：

- 代码拥有的 `CapabilityRegistry` 和严格能力描述符。
- 每个已领取任务独占的 `AgentInvocationContext` 与 `AgentInvocationScope`。
- 依赖解析、原子启动、部分失败回滚、取消传播、逆序关闭和总关闭期限。
- 通过同一构造根装配七个 Agent 的测试路径。
- 固定诊断样本和确定性状态转移的旧新路径行为对比。

当前 `get_agent_dispatcher()` 和 `execute_agent_task_message()` 仍是生产入口。Task 7 不新增运行模式、数据库表、迁移、队列、容器、外部 Provider、DSH 或 Node 依赖。Task 12 完成所有 Runtime 模块后再一次性切换并删除旧路径。

## 2. 采用方案

采用方案 A：新内核先作为生产代码中的封闭模块存在，只由测试装配和显式 `CapabilityAgentDispatcher` 使用。

拒绝两个替代方案：

- 不在 Task 7 直接切换 Worker。Tool、Prompt、Context 和在线不变量尚未完成，提前切换会形成长期兼容层。
- 不只包装现有 Dispatcher。简单 wrapper 无法拥有 Provider 依赖、启动事务、资源关闭和 Invocation 隔离。

## 3. 模块边界

### 3.1 `capabilities.py`

拥有静态定义和依赖计划，不了解 SQLAlchemy、AgentTask、Worker 或业务对象：

```python
@dataclass(frozen=True)
class CapabilityDescriptor:
    name: str
    version: str
    dependencies: tuple[str, ...] = ()

class CapabilityProvider(Protocol):
    descriptor: CapabilityDescriptor

    def start(
        self,
        context: AgentInvocationContext,
        dependencies: Mapping[str, object],
    ) -> CapabilityHandle: ...

class CapabilityHandle(Protocol):
    @property
    def value(self) -> object: ...

    def request_close(self, reason: str) -> None: ...

    def wait_closed(self, timeout_seconds: float) -> None: ...
```

`CapabilityRegistry` 只支持 `register(provider)`、`freeze()` 和 `resolve(required)`。注册后描述符和值不允许被外部修改。它不创建 Invocation；`invocation.py` 单向消费冻结的依赖计划，避免 Registry 反向依赖任务生命周期。

### 3.2 `invocation.py`

拥有单次调用身份、取消和资源所有权，不持久化任何状态：

```python
@dataclass(frozen=True)
class AgentInvocationContext:
    session_id: str
    task_id: str
    step_id: str
    agent_type: AgentType
    runtime_mode: str
    lease_token: str
    lease_expires_at: datetime
    deadline_at: datetime | None
    correlation_id: str
    causation_id: str | None
    allowed_capabilities: frozenset[str]
    cancellation: CancellationToken
```

`lease_token` 只存在当前进程内，用于提交前复验；Context 没有 `model_dump()`、JSON serializer 或审计投影。日志和错误禁止输出完整 Context。

`CancellationToken` 是线程安全、first-reason-wins 的只读观察对象。允许原因固定为 `user_cancelled`、`lease_lost`、`deadline_exceeded`、`worker_shutdown`、`provider_start_failed` 和 `invocation_close`。

`AgentInvocationScope` 保存已启动 Handle 的冻结映射，提供类型无关的 `get(name)` 和幂等 `close(reason, timeout_seconds)`。Scope 关闭后禁止再取能力或执行 Handler。

`AgentInvocationHost` 维护当前进程内的活动 Scope 集合和 accepting 状态。它提供 `open(registry, context, required)`、`cancel(task_id, reason)` 和 `shutdown(timeout_seconds)`；Host 只协调进程内生命周期，不领取任务、不续租、不写数据库。

### 3.3 `runtime.py`

保留 `AgentDispatchResult`、`AgentHandler` 和现有 `AgentDispatcher`。新增 `CapabilityAgentDispatcher`：

1. 根据 Agent 类型取得代码版 `AgentAssemblyPlan`。
2. 从 `ClaimedAgentTask` 和权威 AgentSession 构造 Context。
3. 打开 Invocation Scope。
4. 从 Scope 取得对应 `agent_handler:<type>` 并执行。
5. 在 Handler 返回或抛错后关闭 Scope。
6. 关闭失败覆盖普通成功，不能覆盖已有更严重的 uncertain 业务状态。

该类构造时显式接收 Registry、Context factory 和关闭期限，不读取全局单例。Task 7 的生产 `get_agent_dispatcher()` 仍返回旧 `AgentDispatcher`。

### 3.4 `worker.py`

Task 7 只增加能够被 Capability Dispatcher 消费的 Worker 生命周期信号，不切换默认 Dispatcher。`CapabilityAgentDispatcher` 暴露 `cancel_active(task_id, reason)`，并委托给 `AgentInvocationHost`：

- heartbeat 拒绝时先取消当前 Invocation，再禁止成功提交。
- Worker shutdown 停止接受新 Invocation，向活动 Scope 广播 `worker_shutdown`。
- `waiting_external` 在持久 defer 成功后关闭调用资源；Scope 不是等待审批或外部执行的持久容器。
- 关闭期限到达时任务按 `capability_close_timeout` 失败，不能提交成功。

heartbeat monitor 第一次失败时调用 dispatcher 的可选取消接口；没有该接口的旧 Dispatcher 保持现状。这些行为通过注入 Capability Dispatcher 的 Worker 测试覆盖；Task 7 只验证 Host shutdown，Dramatiq 进程信号与 shutdown 的正式接线留在 Task 12。旧 Dispatcher 行为保持兼容，直到 Task 12 删除。

## 4. 注册、解析和启动

### 4.1 名称与冲突

能力名只允许小写字母、数字、下划线、冒号和点，最长 128 字符。版本必须是非空代码版本字符串。重复名称立即抛 `CapabilityRegistrationError`，即使版本不同也不允许同一 Registry 并存。

Registry `freeze()` 后禁止注册。每个测试或 Worker Host 拥有独立 Registry，不提供模块级可变全局 Registry。

### 4.2 依赖解析

`resolve(required)` 先计算闭包，再以依赖优先、同层名称升序生成唯一计划。以下情况在任何 Provider 启动前失败：

- required 能力未注册。
- dependency 未注册。
- 自依赖或依赖环。
- required 不在 Context 的 `allowed_capabilities` 中。

错误只包含安全能力名称和稳定分类，不包含 Provider 对象、Context 或配置值。

### 4.3 原子启动

Provider 严格按计划启动，每个依赖只暴露其 `handle.value`。Provider 不能访问 Registry 或未声明能力。start 返回前 Handle 不发布到 Scope。

任一 start 失败时：

1. CancellationToken 记录 `provider_start_failed`。
2. 对已启动 Handle 逆序调用 `request_close()`。
3. 逆序等待关闭，共享一个总关闭期限。
4. 抛出包含启动错误和关闭错误分类的 `CapabilityStartupError`。

失败 Scope 永不发布，Handler 不执行。

## 5. 关闭、取消和故障语义

关闭采用两阶段协议：

1. 设置 CancellationToken，阻止新模型和工具工作。
2. 按逆序向所有 Handle 调用 `request_close()`，该方法必须快速且幂等。
3. 按逆序调用 `wait_closed(remaining_timeout)`，所有 Handle 共享一个 monotonic 总期限。
4. 一个 Handle 的 request/wait 异常不阻止其他 Handle 释放。
5. 聚合为 `CapabilityCloseError`，包含能力名和稳定错误类别，不包含原始配置或秘密。

超时表示“未证明静默”，任务不能成功。Runtime 不尝试杀死 Python 线程，也不假装超时资源已关闭；Provider 必须在自身设计中支持取消和有界等待。Task 7 的内置测试 Provider 都满足该契约，真实模型、工具和渠道 Provider 在后续任务分别接线。

Scope `close()` 幂等：第一次调用拥有关闭流程，其他调用等待同一结果。Scope 析构函数不做 I/O；未显式关闭由 invariant 测试判为泄漏。

## 6. 七个 Agent 的测试装配

每个 Agent 注册一个 `agent_handler:<agent_type>` 能力，依赖由代码版计划固定：

| Agent | Task 7 测试依赖 |
|---|---|
| Supervisor | `db_session`、`agent_availability` |
| Observation | `db_session`、`collection_enqueuer` |
| Detection | `db_session`、`agent_availability` |
| Diagnosis | `db_session`、`diagnosis_model_factory` |
| Approval | `db_session` |
| Execution Verification | `db_session` |
| Interaction | `db_session`、`interaction_model_factory`、`channel_outbox` |

依赖表只描述构造关系，不扩大业务能力。Diagnosis 缺 AI 许可证时不进入允许能力集合，Registry 不得以空模型或降级 Handler 代替。Approval 和 Execution Verification 仍只能在 `active` 模式运行。

测试装配必须证明七个 Handler 均由 Scope 取得共享基础设施，不在 Handler Provider 内创建数据库 Session、模型客户端、队列或全局 Registry。

## 7. 固定数据与行为对比

新增 `tests/fixtures/agent_capability_runtime/diagnosis_cases.json`，包含 100 个安全、无秘密、无网络依赖的固定案例。前 96 个是 runtime mode 2 种、evidence revision 2 种、severity 4 种、actionability 3 种和 Playbook 为空或单个 2 种的完整笛卡尔积；最后 4 个分别覆盖四种 severity 下的多个 Playbook 边界。文件提交后不在测试运行时生成。

- runtime mode：`diagnosis`、`active`。
- evidence revision：当前、过期。
- severity：低、中、高、严重。
- actionability：无动作、需要动作、补充观测。
- playbook references：空、一个有效，以及 4 个多个有效的边界案例。

每条记录包含 case ID、结构化输入、固定模型响应、预期 result schema 和安全字段集合。测试同时通过旧 Dispatcher 和 Capability Dispatcher 运行同一 Handler fixture，比较状态、输出 schema、风险结论、对象引用和秘密字段集合，不比较随机 ID 或时间。

确定性 Agent 使用现有测试 fixture 覆盖全部状态转移；新路径必须与旧路径产生相同 `AgentDispatchResult` 和耐久副作用。对比适配器只能放在 `tests/`，不得进入发布包。

Task 7 不声称这 100 个案例评估模型质量；它们验证 Runtime 装配不改变结构化行为。模型质量继续由诊断 Prompt eval 负责。

## 8. 错误分类

| 分类 | 含义 | Worker 行为 |
|---|---|---|
| `capability_duplicate` | 重复能力名称 | Host 启动失败 |
| `capability_missing` | required 或 dependency 缺失 | 调用前失败，不执行 Handler |
| `capability_cycle` | 依赖环 | Host 启动失败 |
| `capability_not_allowed` | 计划超出 Invocation 允许集合 | 调用前安全阻断 |
| `capability_start_failed` | Provider 启动失败 | 回滚并按原错误重试策略失败 |
| `capability_close_failed` | 一个或多个 Handle 关闭异常 | 禁止普通成功提交 |
| `capability_close_timeout` | 总期限内未证明静默 | retryable 失败并告警 |
| `invocation_cancelled` | 用户、失租、deadline 或 shutdown 取消 | 禁止新工作和成功提交 |

错误响应和审计仅记录 capability 名称、任务 ID、阶段和分类。异常原文经过安全化后只进入服务日志；凭据、Provider 配置和 Context 不进入错误。

## 9. 测试矩阵

### 9.1 Registry

- 重复 Provider。
- freeze 后注册。
- 缺失 required、缺失 dependency、自依赖和多节点环。
- 确定性拓扑顺序和依赖只启动一次。
- 未允许能力在启动前失败。

### 9.2 Invocation 生命周期

- 正常启动与逆序关闭。
- 第 N 个 Provider 启动失败后只回滚已启动项。
- request_close 和 wait_closed 异常隔离并聚合。
- 多次 close 只执行一次。
- 取消 first-reason-wins。
- 关闭总期限和未静默错误。
- Context 和错误不能序列化或泄露 lease token。

### 9.3 Worker

- Handler 成功、异常和 `waiting_external` 均关闭 Scope。
- heartbeat 拒绝和失租先取消，再阻止成功提交。
- Worker shutdown 停止新调用、取消运行项并等待总期限。
- 关闭失败不能把任务写成 succeeded。

### 9.4 七 Agent 回归

- 七个 Agent 都通过统一构造根获得 Handler。
- 100 个诊断案例 schema 通过率不下降。
- Supervisor、Observation、Detection、Approval、Execution Verification 和 Interaction 的现有确定性测试全部通过。
- Runtime payload、错误、fixture 和输出不存在秘密字段。

## 10. 实施顺序与提交边界

1. 先为 Registry 写失败测试，再实现静态注册、冻结和拓扑解析。
2. 为 Invocation 写失败测试，再实现取消、启动事务和两阶段关闭。
3. 增加 Capability Dispatcher 和七 Agent 测试装配，不修改生产 factory。
4. 增加 100 个固定案例和旧新路径对比。
5. 扩展 Worker 生命周期测试，确保等待、失租和关闭语义。
6. 运行目标测试、现有 Agent 测试、完整不变量检查和秘密扫描。

Task 7 使用一个最终功能提交，设计文档先独立提交。若实现中需要修改数据库迁移、队列、生产默认 Dispatcher、Agent 数量或安全模式，立即停止并回到设计评审。

## 11. Task 7 验收

- 新模块无 DSH、Cordis、Node 或外部 Provider 依赖。
- Registry 在启动前发现冲突、缺失和依赖环。
- Provider 部分启动失败后无已发布 Scope，已启动资源逆序关闭。
- 取消和关闭覆盖成功、异常、等待外部、失租和 Worker shutdown。
- 七个 Agent 通过统一测试构造根装配。
- 固定数据对比无 schema、风险、秘密和确定性状态转移回归。
- 当前生产 `get_agent_dispatcher()` 行为不变。
