# SmartOps Commercial v1 Spec

## Scope

Commercial v1 targets online customer environments that can reach the cloud authorization service, an OpenAI-compatible AI endpoint, image registry, and IM webhooks.

Included capabilities:

- Linux and Nginx asset management.
- SSH collection templates and collection run audit trail.
- Rule-based Incident generation.
- Controlled external AI analysis with outbound audit records.
- R1 Playbook approval and execution flow.
- Feishu, DingTalk, and WeCom webhook notification path.
- One-time public approval tokens scoped to R1 Playbooks.
- Cloud license, installation, heartbeat, package signature, and operator dashboard contracts.
- Rust Guard sidecar capability checks.
- Online Docker Compose release packaging.

Excluded from commercial v1:

- Agentic Command Execution.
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

