# SmartOps DSH Runtime 研究决策矩阵

状态：研究阶段准入通过
固定基线：`dsh-v0.1.1-rc.2` / `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e`
研究范围：Task 1-5
研究日期：2026-08-26

## 1. 总体决策

SmartOps 不集成 DSH 运行时、不增加 Node Sidecar，也不复制 DSH 代码。下一代 Agent Runtime 使用 Python 原生实现，PostgreSQL 继续拥有全部业务和控制面事实。DSH 只作为 Capability 生命周期、Tool Pipeline、Prompt、Session 投影、Context Budget、Runtime Invariant 和 Provider 契约的高质量参照物。

`adopt` 仅表示吸收可独立验证的设计原则；`adapt` 表示按 SmartOps 的许可证、模式、身份、审批、租约、客户本地数据和交付约束重建；`reject` 是明确禁止进入当前生产架构；`defer` 必须重新设计评审后才能实施。

## 2. 唯一决策表

| 专题 | DSH 路径与 commit | SmartOps 路径 | 决策 | 价值 | 风险 | 前置条件 | 验收 | 回滚 | 目标阶段 |
|---|---|---|---|---|---|---|---|---|---|
| Capability seam | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/agent,packages/core/scope` | `center/backend/app/agents/capabilities.py` | adapt | 统一能力接口、依赖和生命周期 | 双 Registry 或能力泄漏 | Task 7 独立设计通过 | 重复注册、缺依赖、回滚和关闭测试 | 关闭新装配入口，恢复旧 Dispatcher | Task 7 |
| Invocation scope | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/scope` | `center/backend/app/agents/invocation.py` | adopt | 每 attempt 隔离取消、预算和资源 | 跨任务共享可变状态 | 冻结 Context 字段和所有权 | 七 Agent 使用同一测试构造根 | 删除新 Invocation 适配器 | Task 7 |
| 逆序关闭与取消 | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/agent-loop` | `center/backend/app/agents/worker.py` | adapt | Worker 停机和失租后资源静默 | 关闭超时遗留副作用 | 取消与任务租约语义对齐 | 取消、失租、停机和关闭异常测试 | 回退到当前 Worker 关闭路径 | Task 7 |
| Tool 九阶段流水线 | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools` | `center/backend/app/agents/tool_pipeline.py` | adapt | 统一输入、策略、Guard、执行和投影 | 普通扩展恢复拒绝或伪造成功 | Task 8 设计固定阶段类型 | 阶段顺序和单调属性测试 | 恢复旧 Registry invoke | Task 8 |
| 单调 Guard | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools/src/index.ts` | `center/backend/app/agents/execution.py,center/backend/app/worker/actions.py` | adopt | 许可证、模式、审批和租约不可被放宽 | Guard 顺序错误产生越权 | 九项业务安全门有权威来源 | 撤销任一安全门均不发送命令 | 保留现有双重执行校验 | Task 8 |
| 一次性 ask 审批 | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/interaction/user-approval` | `center/backend/app/agents/approval.py` | reject | 无 | 取代耐久审批、角色隔离和快照 | 不适用 | 制品与测试无 ask 授权入口 | 不适用 | 永久拒绝 |
| 通用 Sandbox 授权 | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/sandbox` | `center/backend/app/worker/actions.py` | reject | 技术隔离不能证明业务授权 | 对错误资产执行合法命令 | 不适用 | 安全测试只认可 SmartOps Guard | 不适用 | 永久拒绝 |
| 结果三视图 | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools,packages/core/agent-tool-presentation` | `center/backend/app/agents/tools.py` | adapt | 规范值、模型投影、审计投影边界清晰 | 投影复用泄露原文或秘密 | Task 8 固定 schema 与大小 | canonical 永不进入审计和 Cloud | 恢复现有 safe summary | Task 8 |
| 只读并发 | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools/src/index.ts` | `center/backend/app/agents/tools.py` | adapt | 降低多个观测工具等待 | 错误声明导致并发写或上下文竞态 | R0、无副作用、显式安全三条件 | 任一条件缺失均串行 | 全部工具强制串行 | Task 8 |
| Prompt sections | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/system-prompt` | `center/backend/app/agents/prompt_registry.py` | adapt | 固定顺序、严格变量和可测快照 | Agent 绕过 Registry 拼接 Prompt | 八级顺序和变量类型冻结 | 三个模型 Preset 快照测试 | 恢复结构化 context builder | Task 9 |
| Agent Preset | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/preset/agent-presets` | `center/backend/app/agents/prompt_registry.py` | adapt | Agent 指令、工具和响应版本统一 | 客户可编辑会注入指令和能力 | 只允许代码版、制品哈希 | 发布包无用户 Preset 根 | 禁用 Preset 选择，使用内置默认 | Task 9 |
| Skill discovery | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/skill` | `.agents/skills,center/backend/app/agents` | defer | 运维知识按需加载 | 未评审指令和资源路径进入模型 | 单独威胁建模和签名制品设计 | 禁止用户目录、网络和运行时注册 | 不发布模型 Skill catalog | 后续版本 |
| Session persistence | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/session/session-persistence` | `center/backend/app/models.py,center/backend/app/agents/repository.py` | adapt | 连续序号、revision、恢复和 checkpoint | 模型日志成为第二事实源 | PostgreSQL 投影 schema 评审 | 删除投影可从业务事实重建 | 停用投影，保留权威事实 | Task 10 |
| JSONL/SQLite 权威存储 | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/session/session-persistence-jsonl,session-persistence-sqlite` | `center/backend/app/models.py` | reject | 无 | 多 Worker 提交和备份不一致 | 不适用 | 生产迁移只使用 PostgreSQL | 不适用 | 永久拒绝 |
| Compaction | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/compaction/compaction-basic` | `center/backend/app/agents/context_budget.py` | adapt | 长会话在请求前有界 | 摘要漂移、配对破坏和无限重试 | 数据保留、token meter 和 generation 评审 | 75% 阈值、完整配对、一次重测 | 关闭压缩并保留容量阻断 | Task 10 |
| Spill | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/spill/spill-policy,spill-local` | `center/backend/app/agents/context_budget.py` | adapt | 大日志不占满模型上下文 | 文件泄露、磁盘耗尽、locator 越权 | 加密目录、TTL、配额和迁移设计 | 跨 Session 拒绝、磁盘满和秘密测试 | 关闭 Spill，返回容量错误 | Task 10 |
| Spill 失败保留 inline | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/spill/spill-policy` | `center/backend/app/agents/context_budget.py` | reject | 无 | 原始大文本或秘密进入模型和 Cloud | 不适用 | 后端或扫描失败均安全阻断 | 不适用 | 永久拒绝 |
| Package-owned invariant | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/runtime-diagnostics/invariants` | `center/backend/app/agents/runtime_invariants.py` | adapt | 每项规则有 owner、观察源和错误类别 | 请求内全量扫描拖慢数据库 | 九项目录和查询成本评审 | 事务阻断与周期隔离测试 | 关闭周期扫描，保留 P0 Guard | Task 11 |
| Subagent descriptor | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/subagent/subagent` | `center/backend/app/agents/providers.py` | adapt | Provider 能力调用前协商 | 动态 composition 扩大工具权 | 只实现 `smartops_native` | 不支持能力在调用前失败 | 固定直接 Handler 构造 | Task 12 |
| Codex/Claude/DSH Provider | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/subagent/subagent-codex,subagent-claude-code,subagent-dsh-sdk` | `center/backend/app/agents/providers.py` | reject | 当前无必要 | 取得生产 SSH、凭据、审批或执行能力 | 新设计审批和隔离产品需求 | 当前 Registry 只有 `smartops_native` | 不适用 | 当前版本拒绝 |
| Subagent continuation/depth | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/subagent/subagent/src/continuation.ts,depth.ts` | `center/backend/app/agents/providers.py` | reject | 七 Agent 已有耐久任务编排 | 绕过轮次、预算和恢复边界 | 新业务需求和状态机设计 | `continuation=False`、`max_depth=0` | 不适用 | 当前版本拒绝 |
| DSH Runtime/Node Sidecar | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:repository root` | `deploy,center/backend` | reject | 无法抵消双 Runtime 成本 | 增加依赖、故障模型和交付复杂度 | 新架构审批 | 发布镜像无 DSH 和 Node Runtime 依赖 | 不适用 | 永久拒绝 |

逐项源码与测试证据见同目录 `baseline.md`、`capability-seams.md`、`tool-runtime.md`、`prompt-context.md`、`persistence-recovery.md` 和 `invariants-subagents.md`。

## 3. 阶段准入

研究阶段准许进入 Task 7，条件如下：

1. Task 7-12 每项先形成独立设计和实施计划，再以失败测试驱动。
2. 不新增 DSH、Cordis、Node、外部 Agent CLI 或动态插件生产依赖。
3. 不改变 PostgreSQL 权威事实、三队列拓扑、运行模式和人工审批执行链。
4. 新 Registry 必须先以测试装配运行；最终切换前不得形成两个生产入口。
5. 任何秘密边界、租约、审批快照或 uncertain 语义失败立即停止重构。

## 4. 冲突消解规则

- DSH 的通用性与 SmartOps 的垂直安全边界冲突时，以 SmartOps 为准。
- DSH 的进程内 Session/Jobs 与 SmartOps PostgreSQL 租约冲突时，以 PostgreSQL 为准。
- DSH 的 best-effort 可用性与秘密失败关闭冲突时，以失败关闭为准。
- DSH 的动态 Provider/Skill 与发布制品可审计性冲突时，以代码版和签名制品为准。
- 本矩阵与专题文档冲突时，先停止实现并修订本矩阵，不能由实现者自行选择。
