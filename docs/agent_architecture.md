# SmartOps Agent Architecture

SmartOps 本地中心是面向运维的垂直多 Agent 系统。商业 v1 已交付确定性、受策略约束的运维闭环；后续工作不是把它改造成通用编排平台，而是把已经稳定的职责边界沉淀为显式 Ops Agent Runtime。

The core loop is:

```text
Observe -> Detect -> Analyze -> Decide -> Approve -> Act -> Verify -> Observe
```

商业 v1 通过服务、工具、Worker 和 Guard 检查实现该闭环。v1 不开放无边界 Shell 自主权，不让 AI 直接拥有 Shell 权限，也不提供自由生成命令的执行能力。

## Architecture Principle

本地中心的功能按 Agent 职责组合，而不是围绕单个页面或大模型会话堆叠。每个 Agent 必须拥有清晰的目标、状态、可用工具、输入输出契约和审计责任：

- Observation Agent：采集资产运行状态和原始证据。
- Detection Agent：用确定性规则生成、去重和升级事件。
- Diagnosis Agent：基于受控事件上下文做 AI 分析和建议，不执行命令。
- Approval Agent：将敏感建议转为可追溯的人类审批，并处理来自控制台或单聊通道的决策。
- Execution and Verification Agent：仅调用已批准、已签名的 R1 Playbook，记录退出码和验证检查。
- Communication Agent：对接消息平台、绑定身份、处理幂等消息并在原会话回复。

任何新能力在实现前必须声明其 Agent 归属、上下文读写、工具契约、状态迁移、风险门控和审计事件。跨 Agent 只通过持久化的结构化记录、任务 ID 和明确状态机协作，不共享隐式内存状态。

## Agent

An Agent owns the operational goal, state, next-step decision, and tool orchestration.

In commercial v1, these Agent responsibilities are implemented by a deterministic control loop: collection jobs observe, rules detect, AI analyzes, approval gates action, Playbooks act, audit records the result, and collection returns the system to observation. This is a vertical multi-Agent composition in responsibility and data flow, even before an explicit runtime owns every step.

The next architectural phase makes the Ops Agent Runtime a first-class module. It will record Agent sessions, Agent steps, context snapshots, tool calls, policy decisions, and human approvals. The first Agentic modes are:

- Agentic R0: observation and diagnosis only; it may call read-only tools to gather more evidence and produce a diagnostic path.
- Agentic R1: Playbook-only orchestration; it may recommend and sequence R1 Playbooks, but execution still requires approval.
- Agentic R2+: controlled command automation in later releases, gated by command risk classification, approval, sandboxing, Guard checks, and complete audit.

## Tool

A Tool is a bounded capability that an Agent can call. It performs a specific action and returns structured results, but it does not decide the whole operational plan.

Commercial v1 tools are:

- Collector Tool: SSH collection templates, raw log blocks, and log event indexing.
- Rule Tool: deterministic rule evaluation and Incident generation.
- Analyzer Tool: AI analysis over controlled Incident context.
- Approval Tool: approval requests, public approval tokens, and human decision capture.
- Playbook Tool: signed R1 Playbook validation and execution.
- Notification Tool: Feishu, DingTalk, and WeCom webhook delivery.
- Guard Check Tool: license, feature, asset limit, package signature, and playbook signature checks.

## Service

A Service owns persistent business capabilities, APIs, and operator workflows. Services are deterministic and policy-aware. They expose stable interfaces to users, workers, tools, and future agents.

Commercial v1 services include:

- Center API for local asset, credential, collection, Incident, approval, action, report, and license workflows.
- Cloud API for license, installation, heartbeat, dashboard, and package signature workflows.
- Service-layer repositories for assets, credentials, collection jobs, incidents, approvals, action runs, and license status.
- Frontend consoles for local operations and cloud operations.

## Worker

A Worker is an asynchronous execution carrier. It is not an Agent.

Workers run jobs produced by services or future agents. The collection worker executes collection jobs, writes raw log blocks and log event indexes, and persists rule-generated Incidents. It does not choose strategic next steps by itself.

This distinction keeps the architecture testable: a worker can be retried, monitored, and replaced without changing Agent policy.

## Guard

Guard is the security and entitlement boundary. It is a Rust sidecar responsible for license checks, feature checks, asset-limit checks, package signature verification, playbook signature verification, and heartbeat status.

Guard is not an Agent and does not orchestrate operations. It answers whether an action is allowed. All risky tool calls and future Agent decisions must pass through policy and Guard checks before execution.

## V1 To Post-v1 Evolution

Commercial v1 ships the deterministic loop first because customers need a safe, auditable, installable operations system before autonomous behavior expands.

The immediate post-v1 Agentic Refactor keeps the v1 safety model and adds a first-class Ops Agent Runtime around the existing tools. It does not start by opening arbitrary shell execution. The progression is R0 observation, then R1 Playbook orchestration, then later R2+ controlled command automation.
