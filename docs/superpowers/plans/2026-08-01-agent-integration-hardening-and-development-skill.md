# SmartOps Agent Integration Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Repair the deployed Agent integration path and add a repository-local cross-tool development Skill that prevents the same migration, queue, state-machine, and contract failures.

**Architecture:** Keep the existing durable Agent runtime and legacy compatibility path, but make takeover decisions explicit and end-to-end. Business IDs remain linked through persisted records, write actions run in a dedicated queue, and the Center/Cloud model boundary uses one shared typed envelope.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy 2, Alembic, Dramatiq/Redis, PostgreSQL/SQLite, Pydantic 2, Docker Compose, pytest.

## Global Constraints

- Center and Cloud must each have exactly one Alembic head.
- PostgreSQL is the production database; SQLite remains supported for tests.
- `diagnosis` mode must not create approval or execution side effects.
- Approval and execution takeover is allowed only in effective `active` mode after approved-stage gating.
- No credential, API key, private key, token, or raw secret may enter Agent state, audit, model cache, or asset memory.
- Every queue producer must have a deployed consumer and upgrade lifecycle handling.
- Tests must exercise production linkage; they may not manually fill fields omitted by production code.

---

### Task 1: Restore linear, portable migration chains

**Files:**
- Modify: `center/backend/alembic/versions/a6c2e7f9d401_add_asset_memory.py`
- Modify: `cloud/backend/alembic/versions/a4f8c1d6e9b2_add_workload_routing_columns.py`
- Modify: `tests/test_alembic_migrations.py`
- Modify: `tests/test_agent_runtime_migration.py`

**Interfaces:**
- Produces: one Center head at `a6c2e7f9d401`; one Cloud head at `a4f8c1d6e9b2`.

- [ ] Add a test that loads each `ScriptDirectory` and asserts `len(get_heads()) == 1`.
- [ ] Run the test and confirm Center reports two heads.
- [ ] Chain asset memory after `c3e7a5d8f9b1`; replace SQLite-specific defaults with SQLAlchemy portable defaults and timezone-aware columns.
- [ ] Change the Cloud migration to drop the old partial unique index with `drop_index` on PostgreSQL.
- [ ] Run empty-database, downgrade, shared-database, and migration contract tests.
- [ ] Commit migration repair.

### Task 2: Persist Approval Agent linkage and risk identity

**Files:**
- Modify: `center/backend/app/agents/approval.py`
- Modify: `center/backend/app/services/incidents.py`
- Modify: `tests/test_approval_agent.py`

**Interfaces:**
- Produces: `_create_approval_record(session, request, *, agent_task_id: str)` and persisted `ApprovalRequest.agent_task_id`.

- [ ] Add tests proving an R1/R2 Agent approval automatically stores the current task ID and preserves the requested risk.
- [ ] Add a test proving different evidence revision or parameter hash does not reuse a stale pending approval.
- [ ] Run the tests and confirm they fail without manual field patching.
- [ ] Pass the current task ID into approval creation; preserve R1/R2 and compare snapshot identity for reuse.
- [ ] Remove test-only manual linkage and run all approval tests.
- [ ] Commit approval lifecycle repair.

### Task 3: Correct execution task continuation and rollout gating

**Files:**
- Modify: `center/backend/app/main.py`
- Modify: `center/backend/app/agents/approval.py`
- Modify: `center/backend/app/agents/execution.py`
- Modify: `tests/test_approval_agent.py`
- Modify: `tests/test_execution_verification_agent.py`
- Modify: `tests/test_agent_runtime_modes.py`

**Interfaces:**
- Produces: execution enqueue using the approval task's persisted `session_id`; effective-mode helper based on `configured_agent_runtime_mode()`.

- [ ] Add tests that approval in `diagnosis` follows the legacy path and `active` creates an execution task in the same Agent session.
- [ ] Add a test that approved-stage `diagnosis` prevents requested `active` execution takeover.
- [ ] Run tests and confirm the empty/wrong session and mode failures.
- [ ] Resolve the approval task before finalization, keep the session open on approval, and enqueue execution with its `session_id`.
- [ ] Make Approval and Execution agents accept only `active` sessions.
- [ ] Preserve legacy execution for approvals without Agent linkage.
- [ ] Run runtime mode, approval API, and execution tests.
- [ ] Commit continuation and gating repair.

### Task 4: Make action execution lease-safe and license-backed

**Files:**
- Modify: `center/backend/app/worker/actions.py`
- Modify: `center/backend/app/license/guard_client.py`
- Modify: `tests/test_execution_verification_agent.py`
- Create or modify: `tests/test_agent_action_worker.py`

**Interfaces:**
- Produces: `AcquiredAssetLeases(leases, lease_token)`; action authorization based on current persisted license policy.

- [ ] Add an end-to-end worker test proving successful execution releases leases using the acquired token.
- [ ] Add tests for expired/disabled license rejection and post-send SSH uncertainty isolation.
- [ ] Run tests and confirm token mismatch and constant-active authorization failures.
- [ ] Return the single token from lease acquisition and normalize database timestamps to UTC before comparison.
- [ ] Classify executor failures after the execute phase as uncertain; keep uncertain leases isolated.
- [ ] Replace constant-active Guard invocation with a Center license capability evaluator or injected fail-closed authorization callback.
- [ ] Run action worker and execution tests.
- [ ] Commit action safety repair.

### Task 5: Deploy the action queue consumer

**Files:**
- Modify: `deploy/docker-compose/docker-compose.yaml`
- Modify: `deploy/docker-compose/docker-compose.center.yaml`
- Modify: `deploy/release/manifest.yaml`
- Modify: `scripts/migrate.sh`
- Modify: `scripts/install.sh`
- Modify: `CLAUDE.md`
- Modify: `tests/test_repository_artifacts.py`

**Interfaces:**
- Produces: service `center-agent-actions`, command `dramatiq center.backend.app.worker.actions --queues agent-actions`.

- [ ] Add artifact tests requiring an `agent-actions` consumer, environment, health check, and migration/install lifecycle references.
- [ ] Run artifact tests and confirm the service is missing.
- [ ] Add the service to source and split Compose files, release manifest, install failure handling, and migration stop/start lists.
- [ ] Update developer run commands and process tables.
- [ ] Run artifact tests and Compose config validation.
- [ ] Commit action worker deployment.

### Task 6: Fail safely while Diagnosis Agent is absent

**Files:**
- Modify: `center/backend/app/agents/detection.py`
- Modify: `center/backend/app/agents/runtime.py`
- Modify: `tests/test_detection_agent.py`

**Interfaces:**
- Produces: handler availability query on `AgentDispatcher`; Detection persists incidents without emitting unsupported tasks.

- [ ] Add a test that a detected incident does not leave a queued Diagnosis task when no Diagnosis handler is registered.
- [ ] Add a test that enqueue failures are audited rather than swallowed.
- [ ] Run tests and confirm the current orphan task/silent failure.
- [ ] Gate downstream task creation on registered capability or an explicit `diagnosis_enabled` callback; propagate enqueue failures to the safe wrapper.
- [ ] Run detection and collection worker tests.
- [ ] Commit Detection fail-safe behavior.

### Task 7: Unify the managed AI contract and budget

**Files:**
- Modify: `aiops_common/agent_contracts.py`
- Modify: `center/backend/app/agents/model_client.py`
- Modify: `center/backend/app/agents/repository.py`
- Modify: `cloud/backend/app/main.py`
- Modify: `cloud/backend/app/services/ai_gateway.py`
- Modify: `cloud/backend/app/services/model_catalog.py`
- Modify: `cloud/backend/app/models.py`
- Modify: `cloud/backend/alembic/versions/a4f8c1d6e9b2_add_workload_routing_columns.py`
- Modify: `tests/test_agent_model_client.py`
- Modify: `tests/test_cloud_ai_gateway.py`
- Modify: `tests/test_cloud_ai_routing.py`
- Create: `tests/test_agent_cloud_contract.py`

**Interfaces:**
- Produces: Agent requests return `AgentModelResponse`; repository method atomically reserves a model call budget slot.

- [ ] Add a FastAPI contract test that sends a real Agent request through Cloud and validates the response with `AgentModelResponse` and the Center client.
- [ ] Add concurrent budget and idempotency context-mismatch tests.
- [ ] Run tests and confirm the missing envelope and mock-only repository methods.
- [ ] Return the typed envelope for Agent requests while preserving legacy response shape for legacy requests.
- [ ] Fail closed on invalid structured Agent output; implement atomic budget reservation in `AgentRuntimeRepository`.
- [ ] Store and compare a safe context hash with cached responses; reject replay mismatches.
- [ ] Run model client, gateway, routing, and contract tests.
- [ ] Commit managed AI contract repair.

### Task 8: Bound Asset Memory storage

**Files:**
- Modify: `center/backend/app/agents/memory.py`
- Modify: `tests/test_agent_asset_memory.py`

**Interfaces:**
- Produces: write-time pruning for facts/actions while keeping superseded records auditable according to bounded retention.

- [ ] Add tests that repeated writes cannot leave more than configured active facts/actions or exceed the context character budget.
- [ ] Add tests for common raw token/key formats that must be rejected.
- [ ] Run tests and confirm writes are currently unbounded.
- [ ] Implement transactional pruning and expanded secret patterns without storing rejected content.
- [ ] Run asset memory tests.
- [ ] Commit bounded memory repair.

### Task 9: Add and validate the cross-tool SmartOps development Skill

**Files:**
- Create: `.agents/skills/smartops-development/SKILL.md`
- Create: `.agents/skills/smartops-development/references/architecture-checklist.md`
- Create: `.agents/skills/smartops-development/scripts/check_agent_invariants.py`
- Create: `AGENTS.md`
- Modify: `CLAUDE.md`
- Modify: `tests/test_repository_artifacts.py`
- Create: `tests/test_smartops_development_skill.py`

**Interfaces:**
- Produces: `python .agents/skills/smartops-development/scripts/check_agent_invariants.py [--root PATH]`.

- [ ] Create failing fixture-based tests for multiple Alembic heads, queue-without-consumer, and forbidden diagnosis-mode approval/execution checks.
- [ ] Run tests and confirm the checker/Skill do not exist.
- [ ] Write the minimal checker and concise Skill with trigger metadata, mandatory workflow, architecture boundary references, and verification commands.
- [ ] Add root `AGENTS.md` and update `CLAUDE.md` to require the Skill for relevant work.
- [ ] Run Skill tests against bad fixtures and the real repository.
- [ ] Run `git diff --check`, complete pytest, Python compile, both frontend builds, and Alembic head checks.
- [ ] Commit Skill and final integration verification.
