# SmartOps Agent 集成加固与开发 Skill 设计

## 1. 目标

本次工作修复 `9e259a8..3d8f046` 中已经确认的 Agent 集成问题，并在仓库内增加跨工具开发 Skill。完成后应满足：

- 中心端和云端迁移链只有一个 head，SQLite 与 PostgreSQL 均可升级。
- Detection、Approval、Execution/Verification 的任务、会话和业务记录关联完整。
- 所有 Dramatiq 队列都有独立部署消费者、健康检查和升级启停处理。
- `diagnosis` 只接管诊断，审批与执行仅允许在 `active` 模式运行。
- 中心端模型客户端与云端 AI API 使用同一个严格响应合同。
- 测试不再手工补生产代码缺失的关联字段，不再只用互相兼容的 mock 掩盖合同问题。
- Claude、Codex、DeepSeek 等协作工具能够在开发前发现 SmartOps 特有的架构和安全约束。

不在本次范围内：实现 Supervisor、Diagnosis、Interaction 三个尚未完成的 Agent，扩展新的 Playbook 或新增前端页面。

## 2. 修复设计

### 2.1 数据库迁移

- 将资产记忆迁移串接在执行验证迁移之后，保持中心端单线迁移历史。
- 使用跨数据库的 `sa.func.now()`、布尔表达式和 `DateTime(timezone=True)`，禁止 SQLite 专属默认值进入生产迁移。
- 修正云端 PostgreSQL 对旧部分唯一索引的删除方式，索引使用 `drop_index`，约束使用 `drop_constraint`。
- 增加测试断言中心端和云端各自只有一个 Alembic head。
- 空库升级、旧库升级和中心/云端共享 PostgreSQL 升级必须继续通过。

### 2.2 Approval 到 Execution 的闭环

- Approval Agent 创建审批记录时写入当前 `task_id`。
- 同一事件、证据版本、Playbook、风险和参数快照才允许复用待审批记录；不同证据或参数必须创建新审批。
- 人工批准时先取得 Approval Agent 任务对应的 `session_id`，再在同一会话中创建 Execution/Verification 任务。
- Approval 任务完成不提前结束仍有后续执行任务的会话。拒绝或阻断可以结束会话；批准后由执行任务决定会话终态。
- 旧版、没有 `agent_task_id` 的审批继续走旧版同步执行，不能创建空 session 的 Agent 任务。
- R2 必须以 R2 持久化和通知，不得降级为 R1。

### 2.3 执行 Worker 与租约

- 增加独立 `center-agent-actions` 服务，消费 `agent-actions` 队列。
- Compose、发布清单、安装、迁移启停和健康检查同步纳入该服务。
- 资产租约的 token 只生成一次，由领取函数返回并贯穿释放、隔离和 fencing 校验。
- 租约时间统一使用带时区 UTC；读取旧的无时区值时按 UTC 处理。
- Playbook 执行异常需要区分“执行前失败”和“可能已经发送远端的结果不确定”。后者必须进入 `uncertain`，保留隔离租约，禁止自动重试。
- ActionRun 终态、验证结果、租约状态和 Agent 任务终态按可恢复边界持久化。
- Action Worker 必须读取真实许可证状态；不能把 `active` 常量传给本地占位 GuardClient 作为授权依据。

### 2.4 Runtime 模式和未完成 Agent

- 所有接管判断统一使用 `configured_agent_runtime_mode()`，同时受 requested mode 和 approved stage 限制。
- `off`：仅旧链路。
- `shadow`：只记录，不改变业务结果。
- `diagnosis`：Observation、Detection 和后续 Diagnosis 可以接管；不得创建审批或执行副作用。
- `active`：允许 Approval 和 Execution/Verification 接管。
- Diagnosis Agent 未注册前，Detection 不得投递一个必然失败的 Diagnosis 任务。检测结果和事件仍需正常持久化，并记录“诊断处理器尚未启用”的可观测状态。

### 2.5 云端模型合同

- `/api/cloud/ai/analyze` 对 Agent workload 返回 `AgentModelResponse`：`workload`、`request_id`、`decision`、`usage`。
- 旧版事件分析请求继续保持兼容，可通过请求是否携带 Agent `request_id/schema_version` 或独立适配层区分响应。
- 云端对 Agent workload 的结构化输出校验失败时必须失败关闭，不得回退成旧版分析对象。
- 本地 `ManagedAgentModelClient` 使用真实 `AgentRuntimeRepository` 原子领取模型调用预算；并发调用总数不能超过会话上限。
- 幂等缓存同时校验 installation、request_id、workload 和安全的 context hash，禁止使用同一 request_id 读取另一个上下文的结果。
- 增加中心模型客户端调用云端 FastAPI 接口的合同测试，不允许只 mock 响应。

### 2.6 Asset Memory 定位

Asset Memory 是 Agent 共用的有界记忆服务，不列为第八个 Agent。本次补齐：

- 数据表与来源对象的必要索引和跨数据库迁移兼容。
- 写入数量和总字符约束，不能只在读取时截断。
- 秘密扫描失败关闭；记忆内容不保存凭据、原始 token 或完整私钥。
- 本次不把它接入尚未实现的 Diagnosis Agent，只保留明确的服务接口和测试。

## 3. 跨工具开发 Skill

Skill 存放在：

```text
.agents/skills/smartops-development/
  SKILL.md
  references/architecture-checklist.md
  scripts/check_agent_invariants.py
```

根目录新增 `AGENTS.md`，并更新 `CLAUDE.md`，要求涉及中心端、云端、迁移、Agent、队列、模型路由、审批执行或部署时先读取该 Skill。

Skill 的核心规则：

1. 修改前从业务入口追踪到队列消费者和最终业务状态，不能只证明类已注册。
2. `session_id`、`task_id`、业务记录 ID 使用命名参数传递，禁止依赖位置猜测。
3. 新队列必须同步增加 Compose 服务、安装升级启停、健康检查和仓库测试。
4. 新迁移提交前运行单 head、空库升级、旧库升级和 PostgreSQL 兼容检查。
5. Agent 接管必须遵守 rollout mode，不得绕过 approved stage。
6. 审批、执行、凭据和模型调用遵守失败关闭；mock 测试不能代替跨组件合同测试。
7. 提交前运行 Skill 自带的确定性检查脚本和相关 pytest，完整测试失败不得标记完成。

检查脚本只自动验证可机械判断的约束，例如 Alembic head 数量、已知队列是否存在消费者、Dispatcher 声明和部署服务映射、禁止的模式判断。业务语义继续由测试和人工审查负责。

## 4. 测试策略

按 TDD 分批进行：

1. 先新增会失败的迁移单 head和 PostgreSQL SQL 生成测试。
2. 新增 Approval 创建后自动关联任务、批准后生成同会话执行任务的测试。
3. 新增 Compose 中 `agent-actions` 消费者和升级脚本启停测试。
4. 新增执行成功释放租约、执行不确定保留租约、许可证失效拒绝执行测试。
5. 新增 `diagnosis` 模式无审批/执行副作用测试。
6. 新增中心客户端到云端 API 的真实合同测试。
7. 为 Skill 检查脚本准备包含坏迁移、孤立队列和错误 ID 接线的测试夹具，确认脚本能够失败。

最终验证：

```text
pytest -q
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
python -m compileall -q aiops_common center/backend/app cloud/backend/app
npm --prefix center/frontend run build
npm --prefix cloud/frontend run build
```

如果本机具备 PostgreSQL，再执行中心端和云端真实 PostgreSQL 空库升级；否则必须至少执行 PostgreSQL Alembic SQL 生成，并在部署前补真实升级验证。

## 5. 验收标准

- 中心端、云端各只有一个 Alembic head，部署迁移命令成功。
- Agent 创建的 R1/R2 审批可以批准、拒绝并正确结束或继续会话。
- `active` 模式下 Playbook 由 `center-agent-actions` 异步执行并写入验证结果。
- `diagnosis` 模式不会创建审批或执行动作。
- 资产租约在成功和明确失败时释放，在不确定结果时保持隔离。
- Agent 模型请求通过真实云端 API 合同测试，错误结构被拒绝。
- Skill 检查脚本能够捕获本次出现过的迁移分叉、孤立队列和模式越权问题。
- 完整测试与两个前端构建通过，代码和日志不泄露秘密。
