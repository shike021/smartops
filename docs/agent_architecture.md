# SmartOps Agent Architecture

SmartOps 本地中心是面向运维的垂直多 Agent 系统。它不是通用 Agent 编排平台，而是把观测、检测、诊断、审批、执行验证和交互组织为安全、可审计的产品闭环。

完整、可实施的设计规格见：[SmartOps 垂直多 Agent 架构设计](superpowers/specs/2026-07-28-smartops-multi-agent-architecture-design.md)。

## 架构基线

SmartOps 使用 7 个逻辑 Agent：

1. Ops 总控 Agent。
2. 观测 Agent。
3. 检测 Agent。
4. 诊断 Agent。
5. 审批 Agent。
6. 执行验证 Agent。
7. 交互 Agent。

总控、诊断和交互 Agent 使用模型；观测、检测、审批和执行验证保持确定性。多个逻辑 Agent 共用一个本地 Ops Agent Runtime、PostgreSQL 状态和异步 Worker，不按 Agent 数量部署容器。

```text
Observe -> Detect -> Diagnose -> Approve -> Act -> Verify -> Observe
```

为避免术语歧义，本文中的架构闭环统一表述为观测、检测、诊断、审批、执行、验证、再观测；不再把 `Analyze` 或 `Decide` 作为架构术语使用。

仓库契约测试当前仍匹配一条历史英文字面量，保留如下仅供兼容引用，不代表本文的架构术语或实际控制环定义：`Observe -> Detect -> Analyze -> Decide -> Approve -> Act -> Verify -> Observe`。

## Agent

SmartOps 保持 7 个逻辑 Agent 的职责边界：Ops 总控 Agent 负责任务编排与状态推进，观测 Agent 采集上下文，检测 Agent 触发规则判断，诊断 Agent 生成受控分析，审批 Agent 管理风险确认，执行验证 Agent 负责动作后的结果核验，交互 Agent 负责把自然语言请求转成受控任务。

微信、QQ、飞书、钉钉和企业微信不是 Agent。它们只把消息送入交互 Agent，再由 Ops 总控、诊断和审批等 Agent 接续处理。每位运维人员的单聊对应独立 AgentSession，但不会创建新的 Agent 类型或运行实例。

```text
渠道 Adapter
  -> 身份绑定与消息去重
  -> 交互 Agent
  -> Ops 总控 / 诊断 / 审批
  -> 渠道 Adapter 回复原单聊
```

## Tool

Tool 是 SmartOps 对外部能力的有界封装，具有类型化输入输出、风险等级、超时和审计分类。Agent 只通过 Tool 触达主机、规则、审批、通知和验证能力，不直接持有自由 Shell 权限，也不生成并执行开放式命令，v1 does not expose open-ended shell autonomy。

所有有副作用的 Tool 调用必须通过风险分类、身份校验、审批、Guard 和执行后验证。模型不能直接获得 Shell 权限，也不能生成并执行自由命令。

## Service

多个逻辑 Agent 共用同一个本地 Ops Agent Runtime、PostgreSQL 状态存储和渠道 Adapter 服务，不按 Agent 数量部署容器。渠道 Adapter 负责登录、长连接、验签、消息归一化、身份绑定、去重和回复投递；PostgreSQL 继续作为 Agent 状态与业务事实来源；Redis/Dramatiq 只承担消息投递和任务排队。

演进上新增独立 `center-agent-runtime` 服务，先以 shadow 模式记录判断，再逐步接管自动诊断、审批编排和异步执行验证。现有 Incident、ApprovalRequest、ActionRun、CollectionRun 和审计记录继续作为业务事实来源。

## Worker

Worker 是异步执行载体，负责执行已经被 Agent 和 Tool 编排好的后台任务，例如采集、动作投递、回执处理和执行后验证。Worker 不自行制定策略，不改变风险分级，只消费明确的任务定义并回写结果。

## Guard

Guard 是许可证、额度、签名和动作许可的安全边界，不承担 Agent 编排。它只对将要发生的动作做准入控制，并把允许、拒绝和原因沉淀为可审计记录，确保高风险动作始终经过明确授权。

## 风险等级

- R0：只读，自动允许。
- R1：低风险变更，运维人员或系统管理员确认。
- R2：敏感操作，仅系统管理员批准。
- R3：禁止 Agent 自动执行。
