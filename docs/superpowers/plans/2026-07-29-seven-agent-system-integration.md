# SmartOps Seven-Agent System Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 SmartOps 已有真实运维能力接入 7 个可运行、可恢复、可审计的逻辑 Agent，最终完成从观测到交互的生产闭环。

**Architecture:** 保留现有 PostgreSQL Agent Runtime、Dramatiq 队列、Tool Registry、采集 Worker、审批服务和 Playbook 执行器。每个 Agent 只负责一个确定职责，通过持久 `AgentTask` 和 `AgentEvent` 协作；所有业务事实继续保存在现有业务表中，Agent 表只保存安全摘要和对象引用。

**Tech Stack:** Python 3.11、Pydantic v2、SQLAlchemy 2、Alembic、PostgreSQL 16、Redis 7、Dramatiq、FastAPI、React、TypeScript、Docker Compose。

## Global Constraints

- 固定 7 个逻辑 Agent：总控、观测、检测、诊断、审批、执行验证、交互。
- `get_agent_dispatcher()` 注册真实 handler 之前，不得把对应 Agent 标记为完成。
- 不能使用演示 handler、内存替身、自由 Shell、动态 Tool 或绕过现有业务服务的平行实现。
- 模型不能成为权限来源；总控、诊断和交互 Agent 的输出必须经过共享 Pydantic 合同和本地策略重验。
- PostgreSQL 是任务、状态和事件事实来源；Redis 只投递 `task_id`。
- 密码、私钥、Token、安装令牌、供应商 Key、原始命令和原始模型响应不能进入 Agent 表、事件、审计或错误摘要。
- 所有副作用动作必须经过 Tool Registry、R0-R3、身份审批、Guard、签名 Playbook、资产写租约和后置验证。
- 每完成一个 Agent，必须独立提交、独立审查、运行专项测试和全量回归。
- 生产接管顺序固定为 `off -> shadow -> diagnosis -> active`，不能直接从 `off` 切到 `active`。

## Agent 完成定义

只有同时满足以下条件，才计入 7 个 Agent 的完成数量：

1. 存在独立、严格类型化的输入和输出合同。
2. 存在真实 Agent handler，并在生产 `AgentDispatcher` 注册。
3. handler 只调用代码注册的 Tool 或既有业务服务，不直接跨越职责边界。
4. 任务领取、心跳、完成、失败、重试和幂等经过持久 Runtime。
5. 每次执行产生 `AgentStep` 和对应 `AgentEvent`，错误只保存受限类别。
6. 与现有业务事实表完成真实读写接线，不建立替身数据源。
7. 重复投递、并发、服务重启、部分失败和秘密扫描测试通过。
8. 至少完成一次端到端集成烟测，并通过独立代码审查。

## 交付顺序

### Wave 0: Runtime 和 Tool 安全底座

状态：已完成。

- AgentSession、AgentTask、AgentStep、AgentEvent、AgentToolCall。
- Runtime Repository、租约、心跳、Scheduler、故障恢复和独立容器。
- Runtime 查询/控制 API。
- Tool Registry、R0-R3 基础约束、身份绑定、持久幂等和审计。

这部分不计入 7 个业务 Agent。

### Wave 1: 观测 Agent

详细计划：`2026-07-28-deterministic-agents-and-risk-controls.md` Task 2。

实现项已完成，独立审查尚未通过；在负路径验收通过前仍按 0/7 计算。

- [x] 定义 `ObservationRequest` 和 `ObservationBundle`。
- [x] 将 `CollectionJob`、`CollectionRun` 和采集 Worker 作为唯一真实采集链路。
- [x] 相同 AgentTask 幂等复用同一 CollectionRun。
- [x] Worker 完成后写 `observation.completed|failed`。
- [x] 注册只读采集 Tool 和生产 Dispatcher handler。
- [x] 验证完整成功、部分失败、全部失败、重启恢复和凭据不泄漏。

完成后进度：1/7。

### Wave 2: 检测 Agent

详细计划：`2026-07-28-deterministic-agents-and-risk-controls.md` Task 3。

- [ ] 定义 `DetectionResult`。
- [ ] 增加并发安全的事件证据版本。
- [ ] 复用现有规则引擎、事件指纹和去重逻辑。
- [ ] 一个 `(incident_id, evidence_revision)` 只创建一个诊断任务。
- [ ] 注册生产 Dispatcher handler 和检测 Tool。

完成后进度：2/7。

### Wave 3: 审批 Agent

详细计划：`2026-07-28-deterministic-agents-and-risk-controls.md` Task 4。

- [ ] 定义独立的风险决策和审批快照合同。
- [ ] R0 自动允许、R1 有权人员确认、R2 仅管理员审批、R3 阻断。
- [ ] 禁止申请人审批自己的 R1/R2 请求。
- [ ] 审批内容、参数、资产或 Playbook 变化后原审批失效。
- [ ] 注册生产 Dispatcher handler 和审批 Tool。

完成后进度：3/7。

### Wave 4: 执行验证 Agent

详细计划：`2026-07-28-deterministic-agents-and-risk-controls.md` Task 5。

- [ ] 定义 `ExecutionRequest` 和验证结果合同。
- [ ] 增加多资产有序写租约和 fence token。
- [ ] 执行前重验审批、身份、许可证、Guard、签名和资产。
- [ ] 只执行签名 Playbook，固定运行 precheck、execute、postcheck。
- [ ] 远端结果不确定时进入 `uncertain`，禁止自动重复写入。
- [ ] 注册生产 Dispatcher handler 和独立 action Worker。

完成后进度：4/7。

### Wave 5: 模型调用基础

详细计划：`2026-07-28-model-agents-and-cloud-routing.md` Task 1-3。

该 Wave 是总控、诊断和交互 Agent 的共同依赖，不计 Agent 数量。

- [ ] 建立三类共享模型合同和严格 Schema。
- [ ] 云端按 workload 路由模型并提供故障转移。
- [ ] 本地 ModelClient 执行调用预算、超时和响应二次校验。
- [ ] 模型失败只能使任务失败或重试，不能创建审批或执行动作。

### Wave 6: Ops 总控 Agent

详细计划：`2026-07-28-model-agents-and-cloud-routing.md` Task 4。

- [ ] 实现受预算约束的下一 Agent 决策。
- [ ] 禁止自循环、越级审批和直接执行。
- [ ] 使用唯一幂等键创建下一 AgentTask。
- [ ] 注册生产 Dispatcher handler。

完成后进度：5/7。

### Wave 7: 资产记忆和诊断 Agent

详细计划：`2026-07-28-model-agents-and-cloud-routing.md` Task 5-6。

- [ ] 建立有来源、版本、过期时间的结构化资产记忆。
- [ ] 诊断只消费允许的事件、观测和记忆摘要。
- [ ] 建议只能映射到已注册、适配资产的 Playbook。
- [ ] `needs_action=false` 不进入审批。
- [ ] 每个证据版本只产生一个诊断结果。
- [ ] 注册生产 Dispatcher handler。

完成后进度：6/7。

### Wave 8: 交互 Agent 与系统集成

详细计划：`2026-07-28-agent-interaction-and-console.md`。

- [ ] 统一微信、QQ、飞书、钉钉和企业微信 Adapter 合同。
- [ ] 每个本地用户和渠道单聊建立独立 AgentSession。
- [ ] 自然语言只转换为查询、分析、审批等受控意图。
- [ ] 手机审批重新校验渠道绑定、本地用户和角色。
- [ ] 增加 Agent 会话、任务、步骤、时间线和故障页面。
- [ ] 注册生产 Dispatcher handler，并向原单聊返回进度和结果。

完成后进度：7/7。

## 系统集成验收

- [ ] `get_agent_dispatcher()` 同时注册全部 7 个 Agent handler，未知 Agent fail-closed。
- [ ] 98 本地中心对 97 真实资产完成观测、检测、诊断、审批、执行、验证闭环。
- [ ] 无处置建议的诊断不会创建审批。
- [ ] 运维人员可以发起 R2 请求，但只有系统管理员能够审批。
- [ ] 同一资产的写操作严格串行，执行结果不确定时不会自动重试。
- [ ] 每位运维人员的单聊会话和权限相互隔离。
- [ ] Runtime、Redis、Worker 或中心服务重启后，任务可恢复且不会重复生效。
- [ ] 页面、API、Agent 表、日志、审计和导出通过秘密扫描。
- [ ] `pytest -q`、两个前端 build、Guard 测试和 amd64 镜像构建全部通过。
- [ ] 先在 LandUI 验收，再备份升级 wangsu97/98，最后生成一体化 Linux 安装包。

## 当前进度

| 项目 | 状态 |
| --- | --- |
| Runtime 基础 | 完成 |
| Tool Registry | 完成 |
| 观测 Agent | 审查修复中 |
| 检测 Agent | 未开始 |
| 审批 Agent | 未开始 |
| 执行验证 Agent | 未开始 |
| Ops 总控 Agent | 未开始 |
| 诊断 Agent | 未开始 |
| 交互 Agent | 未开始 |
| 业务 Agent 完成度 | 0/7 |
