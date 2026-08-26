# DSH Prompt、Preset、Skill 与 SmartOps 上下文装配研究

状态：Task 4 研究结论
研究基线：`dsh-v0.1.1-rc.2` / `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e`
研究日期：2026-08-26

## 1. 结论

SmartOps 应吸收 DSH 的“注册、分层、装配、冻结”思想，但不引入 Cordis、Node Sidecar、客户自定义 Preset 或任意 Skill。最终由 Python `PromptRegistry` 按一次 Agent Invocation 装配唯一模型请求，Agent 只能提交结构化业务上下文，不能自行拼接 system prompt。

当前只有 Diagnosis 和 Interaction 会调用模型；Supervisor 是代码拥有的确定性状态机。设计中预留 Supervisor 的模型理解 Preset，但它不能取得状态迁移权、审批权或执行权。

## 2. DSH 装配机制

DSH `system-prompt` 将 section、context、variable 和 tool schema 放在同一作用域视图中。相同名称由最近作用域覆盖，同一层重复注册失败；装配后再排序、解析变量并输出快照。未知变量、重复变量、多个 complete section、未注册的工具顺序项都会明确失败，不静默删除错误配置。

Persona 是普通有序 section。Agent Preset 在 Agent 发布前挂载一次 standing scope，统一拥有插件、工具、Prompt section 和 Skill catalog；挂载失败回滚，当前 Agent 保持已冻结 generation，新 Agent 才读取后续文件变更。Preset discovery 按根目录优先级 first-root-wins。

DSH Skill registry 将“发现目录”和“加载正文”分离：目录只暴露名称、说明、调用策略和来源；实际调用时才加载正文。最近 scope 优先，同层再按 rank 和注册顺序决胜；不完整发现不缓存，避免把瞬时失败固化。模型可调用和用户可调用是两个显式布尔策略。

这些机制适合通用 Harness。SmartOps 的安全边界更窄：Prompt、Agent persona 和 Skill 都由代码版本拥有，客户配置只能选择已发布能力，不能上传指令、插件、工具或覆盖安全 section。

## 3. SmartOps Prompt Registry

### 3.1 八级顺序

以下顺序是稳定协议，同一 order 下按唯一 `section_id` 升序；相同 `section_id` 在同一 Invocation 内重复注册直接失败：

| order | section | 内容 | 所有者 |
|---|---|---|---|
| `-100` | `platform_safety` | 秘密禁止、数据边界、模型非权威、工具结果不可信 | Runtime 核心 |
| `-80` | `product_boundary` | SmartOps 垂直运维范围、许可证、审批和执行约束 | 产品策略 |
| `-60` | `agent_persona` | Agent 职责、禁止事项、结构化输出契约 | 代码版 Preset |
| `-40` | `invocation_runtime` | 运行模式、身份引用、预算、截止时间、诊断轮次 | Invocation Context |
| `-20` | `tool_contracts` | 当前可见工具、用途、风险和输出 Schema | Tool Pipeline |
| `0` | `task_objective` | 当前任务目标、业务对象引用和验收条件 | Handler |
| `20` | `durable_context` | 事件投影、资产事实、受控 Memory、历史摘要 | Context Builder |
| `40` | `turn_context` | 本轮安全补充观测、工具结果投影和纠错信息 | Agent Loop |

安全 section 不允许作用域覆盖。Agent 专属 section 只能替换同 Agent 的代码版内容；运行时 section 只能由类型化 builder 生成。装配结果包含 section ID、版本、order、内容哈希、工具清单哈希和总 token 估算，冻结后才能发起模型请求。

### 3.2 严格变量解析

严格变量解析采用显式注册表：变量名只允许小写字母、数字和下划线；未知变量、重复注册、必填变量无值、值类型不符均在模型调用前失败。变量值必须是已经过数据策略和秘密扫描的标量或有界结构，禁止从 `.env`、凭据对象、任意 ORM 对象或异常字符串自动插值。

错误返回稳定分类 `prompt_config_error` 或 `unsafe_prompt_context`，审计只记录 section ID、变量名和错误类别，不记录变量值。

### 3.3 工具 Schema 顺序

工具 Schema 顺序必须与 `-20` section 描述一致，并来自 Invocation 冻结后的有效能力集合。默认按 Agent 代码清单排序；配置引用未知、被许可证禁用或当前 scope 不可见的工具时失败关闭。模型请求中的 schema 只包含名称、说明、输入 schema 和安全输出说明，不包含执行函数、凭据、内部路径或审批数据。

工具可见性不是授权。即使 schema 对模型可见，调用仍需经过 Tool Pipeline 的许可证、模式、Actor、角色、审批、租约和风险 Guard。

## 4. Preset、Skill discovery 与运行时上下文注入

SmartOps 用代码版 `AgentPromptPreset` 取代用户可编辑 Preset。每个 Preset 固定 Agent 类型、Prompt 版本、允许的 section、必需能力、工具顺序、结构化响应 Schema 和允许的 Skill 名称。启动时验证全部 Preset，任一必需能力缺失则该 Agent 不可领取任务。

Skill discovery 只扫描随镜像发布且进入制品清单的 `.agents/skills` 或内部 Python skill catalog。目录元数据与正文按需加载可以采用；客户目录、用户 Home、网络 URL 和运行时注册一律拒绝。Skill 正文视为受信代码制品，必须有版本、哈希和 Agent 白名单，升级后只影响新 Invocation。

运行时上下文注入必须经过类型化 builder：

1. 从 PostgreSQL 读取业务事实和当前版本，构造对象引用。
2. 应用数据分类、字段白名单、长度限制和秘密扫描。
3. 将不可信日志显式标记为 evidence，不得作为指令解释。
4. 对同一 evidence revision 生成稳定排序和内容哈希。
5. 在预算测量后注入；超限转交 Context Budget，不允许 builder 自行无痕截断。

当前 `DiagnosisContextBuilder` 已有证据上限、日志摘录、Memory 上限和秘密扫描；`InteractionContextBuilder` 已隔离单聊用户上下文。差距在于两者仍直接构造发送给 Cloud 的 context，尚无统一 section 注册、变量校验、工具 schema 装配和整体 token 测量。

## 5. 失败与恢复规则

| 故障 | 行为 | 是否重试 |
|---|---|---|
| Prompt/Preset 配置错误 | 启动或领取前失败，禁止模型调用 | 修复版本后重试 |
| 未知变量或 section 冲突 | 当前 attempt 失败为 `prompt_config_error` | 不自动重试 |
| 上下文含疑似秘密 | 阻断并记录 `unsafe_prompt_context` | 不自动重试 |
| 工具 schema 与冻结能力不一致 | 阻断，标记 Runtime invariant 失败 | 不自动重试 |
| Skill 目录暂时读取失败 | 使用进程内最后一个已验证版本；没有安全版本则阻断 | 有界重试 |
| 上下文超过容量 | 交给 Task 10 的 75% 压缩与 Spill 协议 | 最多一次重测 |
| 模型网关失败 | 保留同一 Prompt 哈希和 request lineage | 按现有稳定错误分类处理 |

任何重试都必须重新校验业务事实版本、许可证和运行模式。证据版本变化时创建新 attempt 和新幂等上下文，不能复用旧 request ID。

## 6. 双侧证据与采用决策

<!-- evidence-matrix:start -->
| dsh_source | smartops_source | decision | reason | risk | verification |
|---|---|---|---|---|---|
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/system-prompt/src/index.ts,packages/core/system-prompt/tests/system-prompt.spec.ts` | `center/backend/app/agents/diagnosis_context.py,center/backend/app/agents/interaction.py::InteractionContextBuilder` | adapt | 采用有序 section、严格变量、冻结快照和统一工具 schema，但由 Python Invocation 实现 | Agent 继续自行拼接会造成顺序漂移、遗漏安全条款和不可测 token | Prompt 快照测试固定八级顺序、变量失败和每 Agent 最终请求哈希 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/system-prompt/tests/scoped.spec.ts,packages/core/system-prompt/tests/tool-order.spec.ts` | `center/backend/app/agents/tool_registry.py,center/backend/app/agents/model_client.py` | adopt | Scope 可见工具与模型 schema 必须来自同一冻结视图，未知顺序项失败关闭 | 模型看到不可执行工具会反复调用，隐藏工具被误报又会导致错误降级 | 能力交集测试逐项禁用许可证、模式和工具并比对 schema 与执行解析 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/preset/agent-presets/src/index.ts,packages/preset/agent-presets/src/mount.ts` | `center/backend/app/agents/runtime.py,center/backend/app/agents/worker.py` | adapt | 采用发布前原子验证和 Invocation generation，拒绝客户可编辑组合 | 动态 Preset 可注入指令或工具并形成跨会话状态泄漏 | 制品测试只允许代码版 Preset，挂载故障时任务不得发布或领取 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/preset/agent-presets/src/discovery.ts` | `deploy/release/manifest.yaml,.agents/skills` | reject | 不扫描客户 Home 或可写目录中的 Agent Preset | 同名覆盖和文件热更新会绕过发布评审 | 安装包测试确认仅包含签名制品目录且无客户 Preset 入口 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/skill/skill/src/index.ts,packages/skill/skill-filesystem/src/index.ts` | `.agents/skills/smartops-development/SKILL.md,center/backend/app/agents` | adapt | 采用摘要发现、正文按需加载、版本和 Agent 白名单 | 通用 Skill 可能向模型注入未评审指令或资源路径 | Skill catalog 测试校验哈希、调用策略、Agent 白名单和禁止外部根目录 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/system-prompt/src/index.ts::context,packages/core/system-prompt/tests/system-prompt.spec.ts` | `center/backend/app/agents/diagnosis_context.py::DiagnosisContextBuilder,center/backend/app/agents/memory.py::build_context` | adapt | 运行时上下文注入保持独立快照，业务事实按 revision 和对象 ID 引用 | 把日志当指令或无版本拼接会产生提示注入和过期诊断 | 恶意日志、证据更新、秘密材料和稳定排序测试覆盖最终 Prompt |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/preset/agent-presets/tests/mount.spec.ts` | `center/backend/app/agents/supervisor.py,center/backend/app/agents/diagnosis.py` | reject | Supervisor 状态迁移继续由代码拥有，模型 Preset 只可解释输入 | 通用 Agent composition 可能让模型取得任务创建或状态迁移权 | Supervisor 测试断言相同事件产生确定性转移且模型输出不能改写状态机 |
<!-- evidence-matrix:end -->

## 7. 后续实现准入

Task 9 实现前必须先固定 section 类型、变量类型、Prompt token 计量器和三个最终 Preset。迁移完成后，仓库测试应禁止 Diagnosis、Interaction 或未来模型辅助 Supervisor 绕过 `PromptRegistry` 直接构造 system prompt；旧 context builder 只保留结构化事实提取职责。
