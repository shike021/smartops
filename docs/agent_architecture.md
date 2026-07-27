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

## Agent 与渠道

微信、QQ、飞书、钉钉和企业微信不是 Agent。渠道 Adapter 负责登录、长连接、验签、消息归一化、身份绑定、去重和回复投递；交互 Agent 负责理解自然语言并创建受控任务。

```text
渠道 Adapter
  -> 身份绑定与消息去重
  -> 交互 Agent
  -> Ops 总控 / 诊断 / 审批
  -> 渠道 Adapter 回复原单聊
```

每位运维人员的单聊对应独立 AgentSession，但不会创建新的 Agent 类型或运行实例。

## Agent、Tool、Worker 与 Guard

- Agent 持有目标、状态、下一步决策和 Tool 编排责任。
- Tool 是具有类型化输入输出、风险等级、超时和审计分类的有界能力。
- Worker 是异步执行载体，不自行制定策略。
- Guard 是许可证、额度、签名和动作许可的安全边界，不承担 Agent 编排。
- PostgreSQL 是 Agent 状态事实来源；Redis/Dramatiq 只负责投递。

所有有副作用的 Tool 调用必须通过风险分类、身份校验、审批、Guard 和执行后验证。模型不能直接获得 Shell 权限，也不能生成并执行自由命令。

## 风险等级

- R0：只读，自动允许。
- R1：低风险变更，运维人员或系统管理员确认。
- R2：敏感操作，仅系统管理员批准。
- R3：禁止 Agent 自动执行。

## 演进方式

新增独立 `center-agent-runtime` 服务，先以 shadow 模式记录判断，再接管自动诊断，最后接管审批编排和异步执行验证。现有 Incident、ApprovalRequest、ActionRun、CollectionRun 和审计记录继续作为业务事实来源。
