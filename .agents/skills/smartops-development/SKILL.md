---
name: smartops-development
description: Use when changing SmartOps agents, runtime modes, queues, migrations, approvals, execution, managed AI contracts, credentials, or deployment topology.
---

# SmartOps Development

## Purpose

Preserve SmartOps production invariants while multiple coding tools develop the same repository. Read [architecture-checklist.md](references/architecture-checklist.md) before changing an Agent boundary or durable state.

## Required Workflow

1. Read root `AGENTS.md`, inspect `git status` and recent `git log`, then trace the production path before editing.
2. Identify durable IDs, state transitions, queue producer/consumer, runtime mode, license gate, secret boundary, and compatibility path affected by the change.
3. Write a failing test that exercises the production linkage. Do not repair missing production fields inside tests.
4. Keep Center and Cloud migration chains linear and portable across PostgreSQL production and SQLite tests.
5. Keep `off`, `shadow`, `diagnosis`, and `active` behavior explicit. Approval and execution Agents may take over only in effective `active` mode.
6. Give every produced queue a packaged consumer plus install, migration, health-check, and recovery handling.
7. Never store or emit credentials, API keys, tokens, private keys, or raw secrets in Agent state, audit, cache, memory, logs, or model prompts.
8. Keep API/schema field names stable in English; keep customer-visible Center and Cloud UI copy in Simplified Chinese.
9. Run the invariant checker, targeted tests, then the broadest practical verification before committing.

```bash
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
pytest -q <targeted tests>
git diff --check
```

## Stop Conditions

- More than one Alembic head exists in either service.
- A queue producer has no deployed consumer.
- Diagnosis mode can create approval or execution side effects.
- A write action lacks current license authorization, approval identity, lease ownership, or uncertain-result isolation.
- A model retry can reuse an idempotency key with different context.
- A secret can cross into persistence, audit, memory, cache, model context, or an API response.

Fix the invariant before expanding scope. Document intentional architecture changes in the checklist and tests together.
