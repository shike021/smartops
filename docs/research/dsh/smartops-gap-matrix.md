# SmartOps 与 DSH Runtime 差距矩阵

状态：Task 6 研究阶段准入通过
固定基线：`b150a551b8d465e31e418e1b2eaf5e79bbb7d28e`

## 1. 评估原则

本矩阵以 SmartOps 的最终架构为目标，不为尚未发布的内部实现保留长期兼容层。判断标准按优先级排序：执行安全、可恢复性、客户本地数据边界、架构清晰度、可测试性、扩展成本。

`adopt` 表示可直接吸收设计；`adapt` 表示保留思想并按 SmartOps 控制面重建；`reject` 表示与产品约束冲突；`defer` 表示结论成立但由后续任务实现。

## 2. 当前差距摘要

| 优先级 | 差距 | 最终目标 |
|---|---|---|
| P0 | Handler 映射没有 Provider 生命周期 | 代码拥有的 Capability Registry，启动原子、关闭逆序、失败关闭 |
| P0 | 会话取消未传播到正在运行的 Handler | 用户取消、租约丢失、截止时间和进程停机统一为 Invocation 取消令牌 |
| P0 | Worker 停机没有调用级静默边界 | 停止接收、取消调用、等待关闭期限、未完成任务由租约恢复 |
| P1 | 模型、Prompt 和工具按 Agent 分散构造 | 每个 attempt 只拥有一个冻结的 Invocation Scope |
| P1 | Provider 缺失主要表现为 Handler 未注册或运行时返回空 | 启动前检查必需能力并产生稳定错误分类 |
| P1 | Prompt 缺少统一 section 和严格变量层 | Scope 感知的有序 Prompt Registry |
| P1 | 模型上下文没有统一容量计量和可追溯压缩 | 75% 阈值、只压缩模型投影、完整工具配对和一次重测 |
| P1 | 大型工具结果没有本地 Spill 契约 | 客户本地加密存储、opaque 引用、TTL、配额和秘密失败关闭 |
| P1 | 模型可见 Session 与业务事实边界未显式建模 | PostgreSQL 权威事实加可重建的模型投影 generation |
| P2 | 当前只有静态拓扑 invariant | Provider 生命周期、Scope 泄漏、租约与取消在线 invariant |
| P1 | Provider 能力没有调用前协商契约 | `smartops_native` 显式声明结构化输出、工具过滤、取消和截止时间 |
| P1 | 九项跨事件安全规则缺少统一目录 | 模块拥有、事务阻断、周期隔离和稳定安全错误 |

## 3. 最终形态

目标结构不是把 SmartOps 变成通用 Harness，而是把七个垂直 Agent 装配到同一套受控 Runtime：

```text
Dramatiq message
  -> durable claim and Step
  -> create AgentInvocationContext
  -> start required CapabilityProviders as unpublished transaction
  -> freeze capability view
  -> construct Agent Handler
  -> run with cancellation and budget
  -> close handles in reverse order
  -> commit waiting_external, success, retryable, failed or uncertain
```

能力集合由代码、许可证、有效模式、身份和风险策略求交集得到。Provider 只能实现这个集合，不能扩大它。数据库任务状态机是跨进程事实来源，Invocation Scope 只负责当前 attempt。

## 4. 双侧证据矩阵

<!-- evidence-matrix:start -->
| dsh_source | smartops_source | decision | reason | risk | verification |
|---|---|---|---|---|---|
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:docs/architecture.md,docs/cordis-primer.md` | `center/backend/app/agents/runtime.py,center/backend/app/agents/worker.py` | adapt | SmartOps 需要 seam 和 reversible effect，但实现应留在 Python Runtime | 引入 Cordis 或 Node Sidecar 会形成双 Runtime 和两套故障模型 | 架构测试断言生产镜像不依赖 DSH，Provider 契约由 Python 测试覆盖 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/agent/src/index.ts,packages/core/agent/tests/agent.spec.ts` | `center/backend/app/agents/runtime.py::AgentDispatcher,center/backend/app/agents/model_factory.py` | adapt | 分离稳定能力接口和具体 Handler，模型能力按许可证与模式注册 | 条件注册若静默会让任务长期等待或错误降级 | 能力计划测试在领取前报告缺失能力，并区分配置错误与瞬时不可用 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/agent-loop/src/index.ts,packages/core/agent-loop/tests/cancel.spec.ts` | `center/backend/app/agents/worker.py::_start_periodic_heartbeat,center/backend/app/agents/repository.py::cancel_session` | adapt | 把取消从数据库终态传播到当前执行和 Provider，而不是只清理记录 | 已取消 Handler 可能继续调用模型或工具，写操作可能变成未知结果 | 并发测试取消 running task，断言新调用停止、Handle 关闭、失租结果拒绝提交 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/agent-loop/src/index.ts,packages/core/agent-loop/tests/scope-lifecycle.spec.ts` | `center/backend/app/agents/worker.py::_stop_periodic_heartbeat,deploy/docker-compose/docker-compose.center.yaml` | adopt | 关闭需等待调用资源静默，并设置总期限 | 无界关闭会阻止容器退出，立即退出会遗留副作用 | Worker 停机集成测试发送终止信号并检查取消、关闭期限和租约恢复 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/scope/src/index.ts,packages/core/scope/tests/store.spec.ts` | `center/backend/app/agents/runtime.py::AgentDispatcher` | adopt | 注册可见性与资源所有权必须来自同一 Invocation | 分散 disposer 会造成测试污染和跨任务能力泄漏 | 重复运行与故障注入后 Registry 为空，所有 Handle 恰好关闭一次 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/scope/README.md` | `center/backend/app/agents/model_factory.py,center/backend/app/agents/tool_registry.py` | reject | 不把 Scope 或依赖注入容器当作授权机制 | 同进程受信代码仍可访问容器中的高权限服务 | 权限测试只认可不可变 Context 中的能力交集和 Tool Pipeline 决策 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/system-prompt/src/index.ts,packages/core/system-prompt/tests/system-prompt.spec.ts` | `center/backend/app/agents/diagnosis.py,center/backend/app/agents/interaction.py` | defer | Prompt Registry 在 Task 4 随 Context Budget 一并设计 | 单独迁移 Prompt 可能在工具 schema 和压缩契约确定后返工 | Task 4 产出严格 section、变量、工具 schema 和容量测试 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/agent-loop/README.md` | `center/backend/app/agents/repository.py,center/backend/app/scheduler/agents.py` | reject | DSH live Agent 和 session resume 不能替代数据库租约与等待外部状态 | 进程内权威状态无法承受 Worker 崩溃和多副本竞争 | PostgreSQL 集成测试覆盖多 Worker 领取、租约过期、幂等终结和次数耗尽 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:docs/capability-seams.md` | `.agents/skills/smartops-development/references/architecture-checklist.md` | reject | 不开放客户 Provider、动态 Agent 插件或通用执行能力 | 系统集成商配置可能绕过资产适配器、审批和审计 | 制品测试确认无动态插件入口，自定义资产平台仍保持仅纳管 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools/src/index.ts,packages/core/tools/tests/tools.spec.ts` | `center/backend/app/agents/tool_registry.py` | adapt | 将当前单一 invoke 拆成冻结输入、策略、单调 Guard、wrapper、执行、投影和持久结果阶段 | 普通扩展若能恢复拒绝会绕过 SmartOps 安全门 | 阶段契约和属性测试证明拒绝只能保持或收紧 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools/src/index.ts::executionMode,packages/core/tools/tests/execution-mode.spec.ts` | `center/backend/app/agents/tools.py,center/backend/app/worker/actions.py` | adapt | 并发资格收紧为 R0、无副作用和显式 concurrency safe，写操作保持独立队列 | 工具自报安全可能错误并发运维操作 | 任一条件缺失、异常、未知和写操作均验证为串行 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/interaction/user-approval/src/index.ts,packages/interaction/user-approval/tests/approval.spec.ts` | `center/backend/app/agents/approval.py,center/backend/app/agents/command_gate.py` | reject | 通用单次 ask 不能替代数据库审批状态机、角色和不可变执行快照 | 聊天确认可能被误当为生产执行授权 | 只有本地身份和 pending CAS 能产生审批决策 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:docs/subsystems/tools.md,packages/core/agent-tool-presentation/src/index.ts` | `center/backend/app/agents/tools.py::ToolResult,center/backend/app/agents/api.py` | adapt | 结果拆分为调用内规范值、模型投影和审计投影，UI 只做派生展示 | 共用摘要会泄露原始输出或形成第四权威状态 | 数据流与秘密扫描测试验证每个投影的字段和去向 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/sandbox/sandbox-policy/src/index.ts,packages/sandbox/sandbox-policy/tests/policy.spec.ts` | `center/backend/app/agents/execution.py,center/backend/app/worker/actions.py` | reject | Sandbox 不替代许可证、模式、Actor、审批、任务租约、Playbook 哈希、资产写租约和 uncertain | 技术隔离成功仍可能是业务越权执行 | 撤销任一业务安全门均不得发送远端命令 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/system-prompt/src/index.ts,packages/core/system-prompt/tests/system-prompt.spec.ts` | `center/backend/app/agents/diagnosis_context.py,center/backend/app/agents/interaction.py::InteractionContextBuilder` | adapt | 将分散 context builder 收敛为八级 Prompt Registry、严格变量和冻结工具 schema | Agent 自行拼接会遗漏安全 section、产生顺序漂移和不可测容量 | 最终 Prompt 快照固定 section、变量、工具清单、版本和哈希 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/preset/agent-presets/src/index.ts,packages/skill/skill/src/index.ts` | `.agents/skills,center/backend/app/agents/runtime.py` | adapt | 采用发布前验证、目录发现和正文按需加载，但只允许代码版 Preset 与签名制品 Skill | 客户可写 Preset 或 Skill 会注入指令并扩大工具能力 | 制品测试禁止用户目录、网络来源、动态插件和未列入 Agent 白名单的 Skill |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/session/session-persistence/src/index.ts,packages/session/session-persistence-jsonl/src/index.ts` | `center/backend/app/models.py::AgentEvent,center/backend/app/agents/repository.py` | adapt | 模型 Session 采用连续序号、revision 和 torn-tail 恢复，但只作为 PostgreSQL 权威事实的可重建投影 | 将模型摘要或本地日志作为事实会绕过业务状态机和多 Worker 租约 | 删除投影后可由业务事实重建，中部损坏隔离且不跳过 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/compaction/compaction-basic/src/config.ts,packages/compaction/compaction-basic/src/region.ts` | `center/backend/app/agents/model_client.py,center/backend/app/agents/memory.py` | adapt | 使用目标模型容量、完整配对和保留尾部，SmartOps 将默认阈值收紧为 75% 且原始事实不压缩 | 漏算 schema、摘要漂移或无限压缩会丢失因果并重复计费 | token fixture、generation hash、一次重测上限和源事实重建测试 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/spill/spill-policy/src/index.ts,packages/spill/spill-local/src/store.ts` | `center/backend/app/collector/runner.py::FileRawLogStore,center/backend/app/agents/tool_registry.py` | adapt | 大结果进入客户本地加密 Spill，模型只见有界预览和 opaque 引用 | 路径泄露、磁盘耗尽、跨 Session 访问或秘密回退会暴露客户数据 | 权限、TTL、配额、秘密扫描、故障关闭和跨 Session 拒绝测试 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/runtime-diagnostics/invariants/src/index.ts,packages/core/tools/src/invariant.ts` | `.agents/skills/smartops-development/scripts/check_agent_invariants.py,center/backend/app/agents/repository.py` | adapt | 让模块拥有在线不变量，按静态、事务内和周期检查选择执行位置 | 只做静态检查无法阻止运行中副作用，重扫描又可能拖垮数据库 | 九项目录分别固定查询、阻断点、错误分类和边界测试 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/subagent/subagent/src/descriptor.ts,packages/subagent/subagent/src/lifecycle.ts` | `center/backend/app/agents/contracts.py,center/backend/app/agents/worker.py` | adapt | 采用版本化 Provider descriptor、能力协商、取消和 start/end 配对 | 动态 composition 或隐式降级会扩大工具权并伪造成功 | `smartops_native` 能力契约和不支持功能的调用前拒绝测试 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/subagent/subagent-codex/src/run.ts,packages/subagent/subagent-claude-code/src/run.ts` | `center/backend/app/agents/tool_registry.py,center/backend/app/worker/actions.py` | reject | 不把通用开发 Agent 接入生产 SSH、凭据、审批或执行链 | 外部 Runtime 无法证明本地授权、租约和 uncertain 隔离 | 制品与 Registry 测试确认只有 `smartops_native` 且 depth 为零 |
<!-- evidence-matrix:end -->

## 5. Task 3-5 输入

- Task 3 已在 Invocation Scope 内定义 Tool Pipeline，审批、租约和风险仍由耐久控制面提供。
- Task 4 已固定八级 Prompt、代码版 Preset/Skill、PostgreSQL 权威 Session 投影、75% Compaction 和本地 Spill 边界。
- Task 5 已固定九项在线不变量和 `smartops_native` 最小能力，明确拒绝外部 Subagent 的生产执行权。
- 后续生产重构应删除旧的每消息临时 Dispatcher 构造路径，只保留一个 Capability Registry 生产入口。

## 6. 研究阶段结论

唯一采用决策已收敛到 `docs/research/dsh/decision-matrix.md`。后续 Task 7-12 只能实现该矩阵中已批准的目标；标记为 reject 的 DSH Runtime、Node Sidecar、外部 Provider、通用执行工具、JSONL/SQLite 权威存储和动态客户插件不得进入生产代码。
