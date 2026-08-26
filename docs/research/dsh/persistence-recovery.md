# DSH Session、Compaction、Spill 与 SmartOps 恢复研究

状态：Task 4 研究结论
研究基线：`dsh-v0.1.1-rc.2` / `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e`
研究日期：2026-08-26

## 1. 两类事实必须分开

DSH Session 是供 Agent 重放和模型继续推理的有序事件日志。SmartOps 的 Incident、LogEvent、CollectionRun、ApprovalRequest、ActionRun、AgentSession、AgentTask、AgentStep、AgentEvent 和 AgentToolCall 是业务与控制面事实。

**PostgreSQL 仍是 SmartOps 权威存储**。模型可见 Session 只能是从权威事实生成的持久投影，不能决定审批、执行、许可证、租约、事件状态或报告统计。投影损坏可以重建；业务事实不允许根据模型摘要反向恢复。

## 2. DSH Session 持久化与恢复

DSH `SessionPersistence` 规定 append-only、JSON 可序列化和连续序号。`append()` 的首个 seq 必须等于存储的 next seq，成功返回表示已耐久。`prepare()` 创建未发布的精确恢复对象；`inspect()` 只构造逻辑视图；`load()` 才提交冷恢复。

JSONL 后端通过读取前后 revision 一致的稳定文件，验证 header 身份与已提交前缀。只有缺少换行的最后一条记录被视为 torn tail；已提交区域的 JSON 错误、版本错误或序号间隙直接拒绝。恢复时截断 torn bytes、保留可完整解码事件，再追加缺失 tool error、step 和 turn 关闭事件并 fsync。

SQLite 后端用事务打包追加，比较存储尾序号和预期首序号，异常回滚；repair 还会验证 torn marker 未过期。`readFrom(fromSeq)` 支持投影按 checkpoint 增量折叠，revision 用于确认读取期间源未改变。

值得采用的是：连续序号、稳定 revision、inspect 与 mutating load 分离、异常尾部恢复、synthetic closer 和 checkpoint 增量读取。SmartOps 不采用 JSONL 或 SQLite 作为生产 Session 权威存储，现有 PostgreSQL 事务和行锁更适合多 Worker、租约和业务关联。

## 3. SmartOps 模型投影日志

后续可在 PostgreSQL 增加模型投影事件或从现有 AgentEvent 派生，但必须满足：

1. 每个 Session 的投影 sequence 从 1 连续递增，写入与源 AgentEvent 版本检查处于同一事务。
2. 每条投影带 `source_event_id`、`source_sequence`、`evidence_revision`、`projection_version` 和内容哈希。
3. checkpoint 记录最后折叠的源 sequence、投影 generation 和摘要引用；resume 先验证 revision，再只读取尾部。
4. 最终 turn 必须闭合。Worker 崩溃留下开放 turn 时，由恢复器追加结构化 `interrupted` 关闭投影，不伪造工具成功。
5. 已提交中部损坏、序号缺口或 hash 不符时隔离 Session 并从权威事实重建，不跳过坏记录继续运行。
6. 凭据禁止进入投影；秘密检查失败只持久化安全错误类别。

模型投影与业务 AgentEvent 可以共享 source ID，但不能共用可变 JSON 对象，也不能让 compaction 改写 `AgentSession.next_event_sequence` 或原 AgentEvent。

## 4. Context Budget 与 Compaction

DSH 基线默认压力阈值为 80%，默认保留 16% 的逐字尾部，并允许按 provider/model 精确覆盖。它按模型 context window 解析 token 阈值，要求 retain 小于 threshold；选择从头开始的可压缩区间，向后累计保留尾部，并把切点回退到完整 tool-call/result 配对边界。压缩用 start/end 耐久括号；摘要或提交失败也尝试关闭，未闭合 start 可检测。

SmartOps 采用更保守的 **75%** 阈值：Prompt section、tool schema、消息、投影上下文和预留输出 token 的总和达到目标模型 context window 的 75% 时触发。阈值按 Cloud 返回的模型能力解析；能力未知时使用产品代码中的保守上限，不能相信模型别名或客户输入。

压缩规则：

- **原始事实不压缩**：Incident、日志记录、审批、ActionRun、AgentEvent、规范工具结果和原始本地文件保持原状。
- 只压缩模型可见投影；摘要是新 generation，不覆盖或删除源投影。
- 从最早完整 turn 开始，保留最近有界尾部；切点前后都必须保持 tool-call/result 配对。
- 摘要必须带源 sequence 范围、evidence revision、Prompt 版本、摘要模型 workload、内容哈希和生成时间。
- 摘要模型只接收本就允许进 Cloud 的投影，不因 compaction 扩大数据边界。
- 压缩后重新计量一次；仍超过 75% 时先 Spill 大结果，再允许一次重新计量。仍超限则返回中文 `context_capacity_exceeded`，禁止无限压缩或静默丢事实。
- 失败保留旧 generation；只有摘要、hash、范围和新 surface 同一事务提交成功后才能切换。

## 5. Spill 本地保存

DSH spill-policy 只处理超限纯文本，保存完整文本到 session-scoped backend，并把模型结果替换为受字节上限约束的首尾预览、locator 和读取提示。`read` 工具跳过模型侧 Spill，避免 read-spill-read 循环；缺少 owner/backend、写入失败或 notice 本身超限时保留原结果。DSH local store 使用私有目录、session hash、不可预测文件名、`0700` 目录和 `0600` 独占创建。

SmartOps 采用思想但收紧故障行为：Spill 本地保存到客户中心持久数据目录，不使用 `/tmp` 作为生产根。每条引用包含不可猜测 ID、Session ID、源 ToolCall ID、SHA-256、字节数、MIME、创建时间、过期时间和数据分类。文件使用中心本地主密钥加密，目录和文件权限最小化；Scheduler 负责 TTL、配额和孤儿清理。

只允许受控日志片段、工具纯文本投影和执行输出进入 Spill。写入前做类型白名单、大小硬限制和秘密扫描。凭据禁止 Spill；疑似秘密时丢弃内容并返回安全错误，不采用 DSH“保存失败则保留完整 inline”的宽松回退。模型只看到有界预览和 opaque spill ID，不看到绝对路径。读取工具按当前 Session、Actor、Agent、数据分类和 TTL 重新授权，并继续受 token 预算限制。

Spill 不是审计、备份或业务事实。Cloud 永远不能通过 locator 直接访问客户文件；需要模型继续读取时，由本地中心读取有界片段、重新扫描并作为新的安全投影发送。

## 6. 数据分类矩阵

`允许` 表示在字段白名单、长度限制和秘密扫描后可进入；`受控` 表示还需数据策略或显式授权；`禁止` 表示任何模式都不可进入。

| 数据类别 | 模型 | 摘要 | Spill | 审计 | Cloud |
|---|---|---|---|---|---|
| 事件摘要 | 允许，结构化且有 revision | 允许，保留源事件范围 | 通常不需要 | 允许，记录对象引用和结论 | 允许，按托管 AI 数据策略 |
| 日志片段 | 受控，标记不可信 evidence | 受控，只摘要已允许片段 | 允许，本地加密且有 TTL | 禁止正文，只记录 hash、数量和引用 | 受控，默认脱敏并限长 |
| 原始日志 | 禁止 | 禁止 | 受控，仅客户本地原始日志仓或 Spill | 禁止正文，只记录对象引用 | 禁止 |
| 资产元数据 | 允许，仅名称、类型、OS、受控地址和标签 | 允许，保留资产 ID | 通常不需要 | 允许，记录资产 ID | 受控，最小字段集 |
| 凭据 | 禁止 | 禁止 | 禁止，凭据禁止任何 Spill | 禁止，只记录 credential ID 和动作 | 禁止 |
| 工具规范结果 | 允许安全 model projection | 允许，只压缩模型投影 | 允许超限纯文本投影，规范值仍在权威存储 | 允许 audit projection | 受控，仅 model projection |
| 执行 stdout/stderr | 禁止直接进入，只可用安全结论 | 禁止原文，只允许错误分类和验证摘要 | 允许，本地加密、短 TTL、按 ActionRun 引用 | 禁止原文，只记录退出码、hash 和安全错误 | 禁止原文 |
| 安全错误 | 允许，稳定类别和中文建议 | 允许 | 不需要 | 允许，不含异常原文和秘密 | 允许稳定类别，不传本地堆栈 |

任何自由文本先视为不可信。审计和 Cloud 不能因为“已经脱敏”就接收原始日志、stdout/stderr 或凭据；脱敏失败必须失败关闭。

## 7. 恢复状态机

```text
load authoritative facts and projection checkpoint
  -> verify source revision and contiguous sequence
  -> validate last complete turn and tool pairing
  -> if torn tail: discard only uncommitted projection tail
  -> if complete interrupted turn: append interrupted tool and turn closers
  -> if committed corruption: quarantine and rebuild projection
  -> verify prompt generation and context budget
  -> publish resumable Invocation
```

恢复器不执行工具、不创建审批、不重放写操作。等待外部审批的任务继续保持 `waiting_external`；uncertain ActionRun 继续隔离；租约过期由现有 Scheduler 和 Worker 规则处理。checkpoint 只是加速器，丢失后从 PostgreSQL 重建。

## 8. 双侧证据与采用决策

<!-- evidence-matrix:start -->
| dsh_source | smartops_source | decision | reason | risk | verification |
|---|---|---|---|---|---|
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/session/session-persistence/src/index.ts` | `center/backend/app/models.py::AgentSession,center/backend/app/agents/repository.py` | adapt | 采用连续事件、prepare、inspect、load 和 revision 语义，PostgreSQL 保持唯一权威 | 把模型 Session 当业务事实会绕过租约和状态机 | PostgreSQL 集成测试从 AgentEvent 重建投影并确认业务表不被 resume 改写 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/session/session-persistence-jsonl/src/index.ts,packages/session/session-persistence-jsonl/src/format.ts` | `center/backend/app/agents/repository.py::append_event` | adapt | 采用稳定读取、连续序号和只丢 torn tail 的恢复规则 | 宽松跳过中部损坏会让模型历史因果断裂 | 故障注入覆盖半条尾记录、已提交坏 JSON、序号缺口和并发 revision 变化 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/session/session-persistence-sqlite/src/store.ts` | `center/backend/app/agents/repository.py,center/backend/app/scheduler/agents.py` | reject | 不新增 SQLite 或 JSONL 生产权威，沿用 PostgreSQL 事务、行锁和租约 | 双持久层会产生提交顺序、恢复和备份不一致 | 架构测试确认生产模型投影和 checkpoint 均在 PostgreSQL 迁移链内 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/compaction/compaction-basic/src/config.ts` | `center/backend/app/agents/model_client.py,center/backend/app/agents/diagnosis_context.py` | adapt | 按目标模型容量解析阈值，但 SmartOps 从 DSH 默认 80% 收紧为 75% | 错误容量或漏算 schema 会在网关处超限并重复计费 | token fixture 覆盖 Prompt、schema、消息、输出预留和未知模型降级 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/compaction/compaction-basic/src/region.ts,packages/compaction/compaction/src/tool-pairing.ts` | `center/backend/app/agents/repository.py::load_timeline,center/backend/app/agents/memory.py` | adopt | 压缩范围必须保留最近尾部并只在完整 tool-call/result 边界切分 | 拆散工具调用会让模型误判结果缺失或重复调用 | 属性测试生成不同工具嵌套和切点，所有新 surface 保持配对平衡 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/compaction/compaction-basic/src/region.ts` | `center/backend/app/models.py::AgentEvent,center/backend/app/models.py::AssetMemory` | adapt | 摘要用新投影 generation 和来源范围，不替换原始业务事实 | 摘要漂移会污染后续诊断并无法追溯 | 删除摘要后可从源事件重建相同输入范围，hash 和 revision 不匹配时拒绝 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/spill/spill-policy/src/index.ts,packages/spill/spill-local/src/store.ts` | `center/backend/app/collector/runner.py::FileRawLogStore,center/backend/app/agents/tool_registry.py` | adapt | 大纯文本外置为客户本地受控引用，但使用持久加密目录、TTL 和授权读取 | 文件泄露、路径遍历、磁盘耗尽或 locator 越权会暴露客户数据 | 权限、配额、TTL、路径遍历、跨 Session 读取、磁盘满和秘密扫描测试 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/spill/spill-policy/tests/spill-policy.spec.ts` | `aiops_common.safe_text,center/backend/app/agents/schemas.py` | reject | SmartOps 不接受 Spill 失败后把超大原文保留 inline 的 best-effort 回退 | 原文可能携带凭据并突破模型、审计和 Cloud 边界 | 后端缺失、写失败或扫描失败均返回稳定安全错误且原文不进入任何持久投影 |
<!-- evidence-matrix:end -->

## 9. 后续实现准入

Task 10 开始前必须先评审 PostgreSQL schema、Spill 加密与目录、TTL 清理、模型容量来源和数据迁移。第一阶段只做计量与阻断；第二阶段才启用 Spill；最后启用可追溯 compaction。三个开关可独立回滚，任何阶段都不得改变现有业务事实和写操作恢复语义。
