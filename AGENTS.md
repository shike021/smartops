# SmartOps Collaboration Guide

Use the repository Skill at `.agents/skills/smartops-development/SKILL.md` whenever work changes Agents, runtime modes, migrations, queues, approvals, execution, managed AI, credentials, or deployment topology. Its architecture checklist and invariant checker are required for those changes.

Before editing, inspect current work with `git status` and recent `git log`; preserve unrelated changes. Use failing tests first, follow existing service boundaries, keep customer-visible interfaces in Simplified Chinese, and never place secrets in Agent state, audit, cache, memory, logs, prompts, or API responses.

Run this before completing relevant work:

```bash
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
```
