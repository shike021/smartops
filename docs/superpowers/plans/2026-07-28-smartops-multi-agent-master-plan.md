# SmartOps Multi-Agent Master Implementation Plan

> **For Codex:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 将现有确定性运维闭环演进为 7 个逻辑 Agent 组成的可恢复、可审计、受风险门控的本地 Ops Agent Runtime。

**Architecture:** PostgreSQL 保存 AgentSession、AgentTask、AgentStep、AgentEvent、AgentToolCall 和 AssetMemory；Dramatiq 只投递任务 ID。独立 `center-agent-runtime` 执行总控、诊断和交互模型任务，现有 Worker 继续执行采集和 Playbook。所有有副作用的动作经过 Tool Registry、R0-R3 策略、身份审批、Guard 和后置验证。

**Tech Stack:** Python 3.11、FastAPI、Pydantic v2、SQLAlchemy 2、Alembic、PostgreSQL 16、Redis 7、Dramatiq、React、TypeScript、Ant Design、Docker Compose。

## Global Constraints

- 设计规格：`docs/superpowers/specs/2026-07-28-smartops-multi-agent-architecture-design.md`。
- 固定为 7 个逻辑 Agent：总控、观测、检测、诊断、审批、执行验证、交互。
- 只有总控、诊断和交互 Agent 调用模型。
- 微信、QQ、飞书、钉钉、企业微信是渠道 Adapter，不是 Agent。
- PostgreSQL 是状态事实来源；Redis 只负责投递。
- 模型由云授权后台按 workload 统一路由，本地不显示供应商、模型和 API Key。
- 不允许自由 Shell、动态工具注册、跨客户记忆、R3 自动执行或审批绕过。
- 新增数据库结构必须提供 Alembic 升级和降级，并在 LandUI 隔离验收数据库快照上验证。
- 所有时间持久化为 UTC，前端统一显示 Asia/Shanghai。
- 每个阶段完成后独立提交；未通过阶段验收不得开始下一阶段。

---

## 分阶段计划

| 顺序 | 计划 | 独立交付物 | 进入下一阶段的门槛 |
| --- | --- | --- | --- |
| 1 | [Runtime 基础](2026-07-28-agent-runtime-foundation.md) | 持久会话、任务、事件、租约恢复和独立 Runtime 服务 | 重复投递一次生效，重启可恢复 |
| 2 | [确定性 Agent 与风险控制](2026-07-28-deterministic-agents-and-risk-controls.md) | Tool Registry、观测、检测、审批、执行验证 Agent | R0-R3、签名、审批快照和资产写锁通过 |
| 3 | [模型 Agent 与云端路由](2026-07-28-model-agents-and-cloud-routing.md) | 总控、诊断、资产记忆、工作负载模型路由 | 所有事件自动诊断且模型失败不触发动作 |
| 4 | [交互 Agent 与管理界面](2026-07-28-agent-interaction-and-console.md) | 单聊 AgentSession、智能任务页面、Agent 时间线 | 多用户单聊隔离，渠道不能绕过审批 |
| 5 | [影子上线与生产验收](2026-07-28-agent-shadow-rollout-and-production-acceptance.md) | off/shadow/diagnosis/active 切换和 LandUI 完整验收 | 数据迁移、回滚、完整闭环和安全扫描通过 |
| 6 | [LandUI 与双平台单包交付](2026-08-13-landui-validation-and-single-package-delivery.md) | 云授权后台单文件安装包、本地中心单文件安装包 | 干净 amd64 环境只使用两个包完成安装、升级和回滚 |

## 关键技术门槛

### 1. 幂等与一致性

- `AgentTask.idempotency_key` 全局唯一。
- 任务采用 at-least-once 投递；领取、完成和失败必须校验 `lease_token`。
- 同一 `(incident_id, evidence_revision)` 只能创建一个诊断会话。
- 审批决定使用 pending-only 条件更新；一个审批最多创建一个 ActionRun。
- 同一资产同时只能存在一个有效写租约。
- 数据库提交成功但 Redis 投递失败时，Scheduler 必须重新发现并投递 queued 任务。

### 2. 模型输出

- 三个 workload：`ops_supervisor`、`incident_diagnosis`、`operator_interaction`。
- 云端和本地共用 `aiops_common.agent_contracts` 中的 Pydantic Schema。
- 模型输出解析失败视为模型任务失败，不使用正则或默认值猜测动作。
- 模型只能返回 Tool 名称和结构化参数；Tool Registry 再次验证 Agent 白名单和风险。
- 日志、用户消息、历史记忆均标记为不可信数据，不能覆盖系统策略。

### 3. 风险和身份

- R0 为只读或无副作用动作，自动允许；R1 为低风险、可逆的受控操作，由运维人员或系统管理员确认；R2 为敏感操作，仅系统管理员审批；R3 阻断。
- 运维人员可以发起 R1/R2 请求，但申请人不能审批自己的请求；R2 的审批人必须是启用状态的系统管理员。
- 渠道身份必须先映射本地 User，模型输出不得声明用户角色。
- 审批保存 Playbook 哈希、参数哈希、资产 ID 和风险；执行前逐项重验。
- Guard、许可证和签名检查在执行时重新调用，不能只依赖审批时结果。

### 4. 隔离与并发

- `center-agent-runtime` 与 `center-worker` 使用不同 Dramatiq 队列和进程。
- 模型阻塞不得占用采集或执行 Worker。
- 独立事件会话并发；同一会话由版本号防止总控并发推进。
- 每个会话默认最多 20 步、4 次模型调用、2 轮补充观测、15 分钟。
- Runtime 模式写入 AgentSession，切换环境变量不改变进行中的会话。

### 5. 数据边界

- AgentSession、Step、Event、ToolCall 和 AssetMemory 不保存密码、私钥、Token、安装令牌或供应商 Key。
- 原始日志不复制到 AssetMemory。
- 资产记忆只注入最近 10 条有效事实和最近 5 次执行结果。
- 云端审计只记录 workload、计数、路由结果、延迟和 token 用量。

## 总体验证命令

```bash
pytest -q
cd center/frontend && npm run build
cd cloud/frontend && npm run build
cd guard && cargo test
```

最终生产验收统一在 LandUI 使用隔离的云端与本地中心逻辑环境完成。必须验证自动诊断、身份审批、执行验证、单聊回复、重启恢复和数据迁移；不再依赖 wangsu97/wangsu98。
