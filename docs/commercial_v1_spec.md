# SmartOps Commercial v1 Spec

## Scope

Commercial v1 targets online customer environments that can reach the cloud authorization service, SmartOps managed AI gateway, image registry, and IM webhooks.

Commercial v1 is an agent-shaped deterministic control loop: it observes customer-local operations data, detects incidents, asks AI to explain and recommend, requests human approval, executes approved R1 Playbooks, audits the action, and returns to observation. It is intentionally implemented as policy-gated services, tools, and workers in v1.

Included capabilities:

- Linux, Nginx, and Caddy asset management.
- SSH collection templates and collection run audit trail.
- Rule-based Incident generation.
- Controlled external AI analysis with outbound audit records.
- R1 Playbook approval and execution flow.
- Default R1 Nginx and Caddy configuration test/reload Playbooks.
- Feishu, DingTalk, and WeCom webhook notification path.
- One-time public approval tokens scoped to R1 Playbooks.
- Cloud license, installation, heartbeat, package signature, and operator dashboard contracts.
- Chinese-by-default center and cloud management consoles for customers and system integrators.
- Data-backed dashboard contracts for local operations and cloud authorization overview.
- Action-run verification results for approved R1 Playbooks.
- Rust Guard sidecar capability checks.
- Online Docker Compose release packaging.

Excluded from commercial v1:

- Agentic Command Execution.
- Open-ended shell autonomy.
- R2+ automatic remediation.
- Vendor-specific router/firewall/gateway adapters.
- Offline installation and offline authorization.
- Multi-provider AI routing.
- Distributed log storage.

## Security Defaults

- Default AI data policy is `controlled_raw`.
- Heartbeat timeout enters a seven-day grace mode.
- Grace mode allows read, collection, and weekly reports only.
- Public approval links are short-lived, single-use, and R1-only.
- Cloud services do not receive customer raw logs by default.

## Management Console Experience

SmartOps v1 management consoles are delivered in Simplified Chinese by default because the primary operators are customers and system integrators. API fields remain English for compatibility, while navigation, cards, tables, status labels, approval messages, and weekly report content are Chinese.

The local center dashboard focuses on the closed operations loop: asset usage, collection health, open incidents, pending approvals, action success rate, and the flow from collection through detection, AI analysis, approval, execution, verification, and audit.

The cloud dashboard focuses on commercial operations: license status, installations, active heartbeats, asset quota usage, center version distribution, and recent cloud audit events. It does not expose customer raw logs.

## Post-v1 Immediate Agentic Refactor

After commercial v1 acceptance, the next engineering phase starts the Agentic Mode architecture refactor immediately. This does not change the v1 delivery promise: commercial v1 does not deliver open-ended Agentic Command Execution and does not give AI direct shell authority.

The post-v1 refactor introduces an explicit Ops Agent Runtime that orchestrates tools already proven in v1:

- Agentic R0: observation and diagnosis only; it may call read-only tools to gather more evidence and propose a diagnostic path.
- Agentic R1: Playbook-only orchestration; it may recommend and sequence R1 Playbooks, but execution still requires approval.
- Agentic R2+: controlled command automation in later releases, gated by command risk classification, approval, sandboxing, Guard checks, and complete audit.
