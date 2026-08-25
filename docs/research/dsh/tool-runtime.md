# DSH Tool Runtime 与 SmartOps 安全策略研究

状态：Task 3 研究结论  
研究基线：`dsh-v0.1.1-rc.2` / `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e`  
研究日期：2026-08-25

## 1. SmartOps 目标流水线

SmartOps 下一代 Tool Runtime 固定为以下九个阶段，名称和顺序是生产契约：

1. `resolve`：从冻结的 Invocation 能力视图解析工具定义；不可见、未知、版本不匹配均失败关闭。
2. `freeze_validate`：对输入做无损 JSON 快照、Schema 校验和深冻结，生成规范输入哈希；后续阶段不得改写参数。
3. `policy`：执行可组合的前置策略，只能得到允许、拒绝或请求人工决策，人工决策不可替代 SmartOps 审批记录。
4. `monotonic_guard`：执行代码拥有的单调安全门；每个 Guard 只能拒绝或 abstain，任何扩展都不能强制放行。
5. `wrapper`：包裹超时、取消、指标和追踪；只能收紧截止时间，不能替换调用身份或解除原始取消信号。
6. `execute`：调用类型化工具主体；写操作只投递到独立 `agent-actions` 队列，不在 Agent Runtime 内直接执行。
7. `output_validate`：对规范结果做 Schema、JSON、大小和秘密检查，投影器失败转为安全错误。
8. `safe_projection`：从规范结果生成相互独立的模型投影和审计投影，UI 只消费安全派生视图。
9. `durable_result`：在当前任务租约仍有效时写入结果、对象引用和审计；写操作未知结果进入隔离态。

状态只能向前推进。拒绝、取消、超时、Schema 错误或秘密检查失败不能被后续阶段恢复成成功。

## 2. DSH 完整调用路径

所有证据均固定到基线 SHA。

| 能力 | 实现证据 | 测试证据 | 研究结论 |
|---|---|---|---|
| 工具注册与 Schema | `packages/core/tools/src/index.ts`、`json-schema.ts`、`schema.ts` | `packages/core/tools/tests/schema.spec.ts`、`json-schema.spec.ts` | 注册校验 output schema 和 timeout；模型只看到白名单 schema 字段，执行回调不进入请求 |
| 可见性与输入 | `packages/core/tools/src/index.ts::view,resolveExecution,prepareExecution` | `packages/core/tools/tests/scoped.spec.ts`、`tools.spec.ts` | Scope restriction 取交集；调用参数只物化一次并绑定不可变执行身份 |
| 前置决策 | `packages/core/tools/src/index.ts` 的 `tools/pre-execute` waterfall | `packages/core/tools/tests/tools.spec.ts` | allow、deny、ask 可组合；approval 缺失、不可回答或非一次性授权均转为拒绝 |
| 单调 Guard | `packages/core/tools/src/index.ts::guard,guardReason` | `packages/core/tools/tests/tools.spec.ts` | Guard 位于可扩展前置策略之后，任一拒绝即终止，没有 force allow |
| 超时与取消 | `packages/util/timeout/src/index.ts`、`packages/guard/timeout-policy/src/index.ts` | `packages/util/timeout/tests/timeout.spec.ts`、`packages/guard/timeout-policy/tests/timeout-policy.spec.ts` | wrapper 使用组合 AbortSignal；原调用取消不能被替换 signal 脱离，已开始工作仍等待静默 |
| 并发分类 | `packages/core/tools/src/index.ts::executionMode` | `packages/core/tools/tests/execution-mode.spec.ts` | 只有分类器精确返回 true 才并行，未知、隐藏、异常或未声明均 exclusive |
| 后置处理 | `packages/core/tools/src/index.ts` 的 `tools/post-execute` 和 `finalizeContent` | `packages/core/tools/tests/tools.spec.ts` | post-policy 可接受、阻断或替换；替换 canonical value 时重新校验并重做内容投影 |
| 最终结果 | `packages/core/tools/src/index.ts::finishScheduledExecution` | `packages/core/tools/tests/tools.spec.ts` | 最终结果做无损快照并冻结，observer 不能修改；失败也形成结构化结果而不终止整个 turn |
| UI 展示 | `packages/core/agent-tool-presentation/src/index.ts`、`packages/core/tools/src/presentation.ts` | `packages/core/agent-tool-presentation/tests/agent-tool-presentation.spec.ts` | UI render intent 与模型 content 分离，展示失败回退且不改变工具事实 |
| 用户批准 | `packages/interaction/user-approval/src/index.ts` | `packages/interaction/user-approval/tests/approval.spec.ts` | DSH approval 是单次交互能力，服务缺失、取消和无主体均失败关闭 |
| Sandbox | `packages/sandbox/sandbox/src/index.ts`、`packages/sandbox/sandbox-policy/src/index.ts` | `packages/sandbox/sandbox/tests/escalation.spec.ts`、`packages/sandbox/sandbox-policy/tests/policy.spec.ts` | Sandbox 是执行 Provider 和部署策略，不等同于业务授权、审批或资产租约 |

DSH 值得直接吸收的工程特征包括：可见性与执行共用同一解析结果、输入身份不可改写、Guard 单调、原始取消信号不可脱离、结果先快照再冻结、模型投影和 UI 投影分离、并发默认串行。

不直接吸收的部分包括：通用 ask 不等于 SmartOps 的耐久审批；通用 post-policy 不得重写安全终态；任意工具自行声明并发安全不足以批准运维并发；Sandbox 不能证明许可证、身份、审批或目标资产合法。

## 3. SmartOps 当前链路与差距

当前 `ToolRegistry.invoke()` 已有良好基础：

1. 使用 `qualified_name` 解析代码注册工具，并对未知名称写安全审计。
2. 从数据库重新校验本地 Actor、运行中的 Session、Task 和 Step，而非信任模型参数。
3. 校验允许 Agent、风险等级、角色和写操作幂等键。
4. Pydantic 校验输入后计算规范哈希；写操作使用数据库唯一幂等键防并发重复。
5. Handler 结果经 `safe_summary` 和 `ToolResult` 二次校验，只持久化安全摘要及对象引用。
6. Execution Agent 重验审批快照和许可证，再创建 ActionRun 并投递独立队列。
7. Actions Worker 再次重验快照、许可证并领取资产写租约；远端写结果未知时保留 uncertain 租约且不自动重试。

主要差距：

- 工具解析、策略、执行、投影和持久化仍在单一方法内，尚无可测试阶段接口。
- 没有 Invocation 取消令牌贯穿 Handler，当前 timeout 参数主要由具体执行器自行落实。
- `safe_summary` 同时承担模型输出和持久摘要，尚未形成明确的结果三视图。
- `ToolDefinition` 尚无 `concurrency_safe`，Agent Loop 也没有统一只读并发调度器。
- 前置策略和不可放宽 Guard 尚未在类型层分开。
- UI 没有独立工具展示契约，当前主要读取持久业务对象。
- `execution.py::_verify_approval_snapshot()` 与 `worker/actions.py::_reverify_snapshot_before_execution()` 对旧记录缺失快照仍兼容放行。SmartOps 尚未发布，最终重构必须删除该路径并失败关闭。

## 4. 不可被模型或 DSH 通用策略替代的安全门

以下九项必须在 `monotonic_guard` 和写 Worker 中由 SmartOps 代码从权威数据源复验：

| 安全门 | 权威来源 | 阻断点 | 失败规则 |
|---|---|---|---|
| 有效许可证 | 本地持久许可证、签名 claims、心跳与 Cloud 能力 | Agent 领取后、ActionRun 创建前、远端执行前 | 任一时点无授权即阻断；模型不能降级放行 |
| 运行模式 | 持久 AgentSession 与批准阶段计算出的有效模式 | 工具解析与副作用创建前 | `off/shadow/diagnosis` 均不能创建审批或写执行 |
| Actor 身份 | `local_user_id` 对应的启用本地用户 | 审批决策与 ToolCall claim 前锁定复验 | 不接受消息昵称、模型输出或请求体自报身份 |
| 角色 | 数据库用户角色与风险策略 | 审批 CAS 和工具 policy | 申请人不能自批；权限不足直接拒绝 |
| 审批快照 | ApprovalRequest 的不可变 action snapshot | ActionRun 创建前和 actions worker 执行前 | 缺失、过期或不一致全部失败关闭 |
| 当前租约 | AgentTask lease token 与到期时间 | ToolCall claim、结果提交 | 失租 Worker 不能执行新调用或提交成功 |
| Playbook 哈希 | 审批时冻结的 Playbook ID、版本和内容 SHA-256 | 两次快照复验 | 文件缺失或哈希变化阻断，不允许重新解释审批 |
| 资产写租约 | PostgreSQL `AssetActionLease` 与 fence token | 远端写命令发送前 | 领取失败不执行；租约不匹配不释放其他执行者锁 |
| uncertain 隔离 | ActionRun 状态与资产租约状态 | 传输异常和执行后结果不明时 | 不自动重试、不释放隔离租约，等待管理员处置 |

DSH 的 allow/deny/ask 可以承载提示、部署策略和可选交互，但只能位于上述 Guard 之前。一次 allow 或 allowed-once 不表示获得了 SmartOps 执行权。

## 5. 结果三视图

### 5.1 `canonical_value`

- 内容：类型化工具主体返回的完整规范业务值，如检查项、退出码、结构化诊断和对象 ID。
- 生命周期：仅存在于当前 Invocation 内，从执行返回持续到安全投影完成；不得写入 Agent 状态、事件、缓存、审计、日志或 Cloud。
- 大小：默认软上限 1 MiB；超过后不直接投影，交给 Task 4 的本地 Spill 协议。硬上限由 Tool Runtime 控制，不能由工具提高。
- 秘密：禁止把凭据作为输出；投影前进行秘密和高风险内容扫描。发现疑似秘密时丢弃值并生成稳定安全错误，不记录命中内容。

### 5.2 `model_projection`

- 内容：模型继续推理所需的有限状态、中文摘要、检查结论和安全对象引用；不得包含凭据、原始命令、完整 stdout/stderr、安装 token 或内部路径。
- 生命周期：可以进入本地 Agent 的耐久模型可见事件；需要发往 Cloud 模型时仍经过托管 AI 请求边界检查。
- 大小：每次工具结果默认不超过 32 KiB，按字符和编码后字节双重计量；截断必须显式标记并提供本地对象引用。
- 秘密：使用结构化字段白名单加秘密扫描；扫描失败或投影器异常时只返回安全错误类别。

### 5.3 `audit_projection`

- 内容：工具名与版本、风险、状态、错误类别、输入哈希、对象引用、耗时、Actor ID、任务与步骤 ID、幂等键哈希或引用；不保存明文参数。
- 生命周期：写入 AgentToolCall 和统一审计，可按产品保留策略长期保存。
- 大小：单条默认不超过 8 KiB；自由文本只允许受控中文摘要，详情通过本地域对象 ID 关联。
- 秘密：字段白名单、秘密扫描和安全 JSON 校验全部通过后才能提交；失败时以最小错误投影替代。

只有 `model_projection` 和 `audit_projection` 可以进入持久层，且分别进入模型可见事件和审计事实，不能互相复用。UI 展示从这两个投影或业务事实 API 派生，不新增第四个权威结果，也不能回写改变工具终态。

## 6. 并发与写操作规则

只有同时满足 `risk_level == "R0"`、`side_effect is False` 且工具显式声明 `concurrency_safe=True` 时允许并发。并发判断还必须通过当前 Invocation 的能力、预算和目标资源限制；分类器异常或字段缺失一律串行。

其他工具均按提交顺序串行：

- R1、R2 和全部副作用工具不在 Agent Runtime 内并行。
- R3 永久阻断。
- 相互依赖的 R0 调用由 Agent 明确串行，不能依赖完成时序猜测。
- 写操作继续由 `agent-actions` 独立队列处理，Dramatiq `max_retries=0`，数据库 ActionRun 和资产写租约决定恢复策略。
- 同一资产上的写操作即使来自不同会话也受 fence token 和 uncertain 隔离约束。

## 7. 双侧证据与采用决策

<!-- evidence-matrix:start -->
| dsh_source | smartops_source | decision | reason | risk | verification |
|---|---|---|---|---|---|
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools/src/index.ts,packages/core/tools/tests/tools.spec.ts` | `center/backend/app/agents/tool_registry.py::invoke` | adapt | 采用分阶段流水线、冻结输入和结构化失败，但用 Python 类型及数据库控制面实现 | 扩展 waterfall 可改写安全结果或绕过持久租约 | 阶段顺序测试与故障注入证明拒绝后不能恢复，失租后不能提交 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools/src/index.ts::guard,packages/core/tools/tests/tools.spec.ts` | `center/backend/app/agents/execution.py,center/backend/app/worker/actions.py` | adopt | 单调 Guard 正好承载许可证、模式、身份、审批和租约的不可放宽检查 | 把安全门放入普通 policy 会被重排或替换 | 每个 Guard 单独失败测试，并做任意扩展组合的属性测试 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/interaction/user-approval/src/index.ts,packages/interaction/user-approval/tests/approval.spec.ts` | `center/backend/app/agents/approval.py,center/backend/app/agents/command_gate.py` | reject | DSH 一次性 ask 不能替代 SmartOps 耐久审批、角色隔离和审批快照 | 将聊天确认当审批会产生越权、自批和不可审计执行 | 审批测试只接受数据库 pending CAS 和已绑定本地身份 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/util/timeout/src/index.ts,packages/util/timeout/tests/timeout.spec.ts` | `center/backend/app/agents/worker.py,center/backend/app/agents/tool_registry.py` | adapt | 将超时和取消做成不可脱离 wrapper，并等待工具静默 | 仅抛 TimeoutError 可能让后台写操作继续并被误重试 | 取消竞态测试覆盖执行前、发送前、发送后和关闭超时 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools/src/index.ts::executionMode,packages/core/tools/tests/execution-mode.spec.ts` | `center/backend/app/agents/tools.py::ToolDefinition,center/backend/app/worker/actions.py` | adapt | 保留默认 exclusive，但并发资格收紧为 R0、无副作用和显式安全声明三条件 | 错误并发会污染检查上下文或同时操作同一资产 | 调度属性测试证明任一条件不满足、异常或未知工具均串行 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:docs/subsystems/tools.md,packages/core/tools/src/index.ts` | `center/backend/app/agents/tools.py::ToolResult,center/backend/app/agents/tool_registry.py::_finish_call` | adapt | 用 canonical、model、audit 三视图取代单一 safe summary | 投影复用会把原始输出或秘密写入事件和审计 | 数据流测试扫描三类输出并断言 canonical 从不持久化 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/agent-tool-presentation/src/index.ts,packages/core/agent-tool-presentation/tests/agent-tool-presentation.spec.ts` | `center/frontend,center/backend/app/agents/api.py` | defer | UI render intent 有价值，但应在 Tool Runtime 与三视图生产契约完成后实现 | 先做 UI 会形成第四套结果结构和语义漂移 | 后续 UI contract test 只允许消费安全投影或业务事实 API |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/sandbox/sandbox-policy/src/index.ts,packages/sandbox/sandbox-policy/tests/policy.spec.ts` | `center/backend/app/worker/actions.py::_acquire_asset_leases,center/backend/app/agents/execution.py::_verify_approval_snapshot` | reject | Sandbox 不能替代 SmartOps 业务授权、审批快照、写租约和 uncertain 隔离 | 受限进程仍可能对错误资产执行已授权命令 | 端到端安全测试逐项撤销业务授权并确认命令未发送 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools/src/index.ts::tools/post-execute,packages/core/tools/tests/tools.spec.ts` | `center/backend/app/agents/tool_registry.py` | adapt | 后置扩展可补充安全上下文和展示，但不能改变 Guard 拒绝、写操作状态或错误类别 | 可替换结果会伪造成功或隐藏 uncertain | 类型契约限制后置扩展只能缩减投影，终态由 Runtime 创建并冻结 |
<!-- evidence-matrix:end -->

## 8. 后续生产重构约束

Task 3 只确定最终契约。实施 Tool Runtime 时必须先为阶段接口、取消传播、三视图和并发分类分别建立失败测试；迁移完成后删除旧 `safe_summary` 双重职责和缺失审批快照的兼容放行路径，只保留一个生产调用入口。
