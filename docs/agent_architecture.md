# SmartOps Agent Architecture

SmartOps is an agent-shaped operations control system. Commercial v1 delivers a deterministic and policy-gated loop, while the post-v1 roadmap introduces an explicit Ops Agent Runtime.

The core loop is:

```text
Observe -> Detect -> Analyze -> Decide -> Approve -> Act -> Verify -> Observe
```

Commercial v1 implements this loop through services, tools, workers, and Guard checks. v1 does not expose open-ended shell autonomy, does not let AI directly own shell authority, and does not deliver free-form Agentic Command Execution.

## Agent

An Agent owns the operational goal, state, next-step decision, and tool orchestration.

In commercial v1, the agent shape exists as a deterministic control loop: collection jobs observe, rules detect, AI analyzes, approval gates action, Playbooks act, audit records the result, and collection returns the system to observation.

After v1, the Ops Agent Runtime becomes a first-class module. It will record Agent sessions, Agent steps, tool calls, policy decisions, and human approvals. The first Agentic modes are:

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
