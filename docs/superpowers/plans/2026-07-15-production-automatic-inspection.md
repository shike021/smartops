# SmartOps Production Automatic Inspection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace synchronous demo collection with a durable Scheduler -> Redis/Dramatiq -> Worker -> real SSH -> persistent raw log -> incident notification pipeline.

**Architecture:** PostgreSQL owns job schedules and run state. The scheduler polls due jobs and atomically creates queued runs, while both scheduled and manual triggers publish only `run_id` to Dramatiq. Workers claim each run once, resolve encrypted database credentials, execute fixed SSH templates, persist raw blocks and structured findings, then enqueue notifications for newly created or severity-upgraded incidents.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy, PostgreSQL, Redis, Dramatiq, APScheduler CronTrigger, asyncssh, React 18, Ant Design, Docker Compose.

## Global Constraints

- Production completion requires real PostgreSQL, Redis, Dramatiq, Docker volumes and SSH; fake executors are permitted only for unit isolation and never count as acceptance.
- Supported schedules are exactly `manual` or a five-field cron expression; default timezone is `Asia/Shanghai`.
- Manual and scheduled runs must use the same queue and worker path; FastAPI must never execute SSH inline.
- Run transitions are `queued -> running -> success|partial_failure|failed|cancelled`, and duplicate queue deliveries must not execute twice.
- Raw logs use `<root>/<run_id>/<asset_id>/<source_type>.gz` and default retention is 30 days.
- No arbitrary shell commands, secrets in logs, or automatic change execution.

---

### Task 1: Durable Job and Run Schema

**Files:**
- Modify: `center/backend/app/models.py`
- Modify: `center/backend/app/db/session.py`
- Modify: `center/backend/app/schemas.py`
- Modify: `center/backend/app/services/collection_jobs.py`
- Test: `tests/test_database_foundation.py`
- Test: `tests/test_center_api_database_backing.py`

**Interfaces:**
- Produces: `validate_collection_schedule(schedule: str, timezone_name: str) -> datetime | None`.
- Produces: `CollectionRunRepository.create_queued(job_id, trigger_source) -> CollectionRun` and `claim(run_id) -> CollectionRun | None`.

- [ ] **Step 1: Write failing schema and schedule tests**

Add tests proving that jobs persist `timezone`, `next_run_at`, and `last_run_at`; runs persist `trigger_source`, counters and `error_summary`; invalid cron and timezone values return HTTP 422 with Chinese detail.

- [ ] **Step 2: Verify the tests fail for missing columns and validation**

Run: `pytest tests/test_database_foundation.py tests/test_center_api_database_backing.py -q`

Expected: failures for absent model attributes and invalid schedules being accepted.

- [ ] **Step 3: Implement models, lightweight migrations and validation**

Use `CronTrigger.from_crontab(schedule, timezone=ZoneInfo(timezone_name))` and calculate the first future fire time. Add idempotent `ALTER TABLE` clauses for existing SQLite/PostgreSQL installations. `manual` returns `None`; all other malformed values raise a Pydantic validation error surfaced in Chinese.

- [ ] **Step 4: Implement atomic run repository transitions**

`claim()` must update only rows whose current status is `queued`, set `started_at`, and return `None` when another worker already claimed the run. Terminal updates store asset counts and end time.

- [ ] **Step 5: Run focused and full database tests**

Run: `pytest tests/test_database_foundation.py tests/test_center_api_database_backing.py -q`

Expected: all selected tests pass.

- [ ] **Step 6: Commit**

```bash
git add center/backend/app/models.py center/backend/app/db/session.py center/backend/app/schemas.py center/backend/app/services/collection_jobs.py tests/test_database_foundation.py tests/test_center_api_database_backing.py
git commit -m "feat: add durable collection schedules and runs"
```

### Task 2: Queue-Only Manual Run API

**Files:**
- Modify: `center/backend/app/main.py`
- Modify: `center/backend/app/worker/collection.py`
- Modify: `center/backend/app/services/collection_jobs.py`
- Test: `tests/test_center_api_database_backing.py`

**Interfaces:**
- Consumes: `CollectionRunRepository.create_queued()` from Task 1.
- Produces: `enqueue_collection_run(run_id: str) -> None` and `POST /api/collection/jobs/{job_id}/run -> {run_id,status,trigger_source}`.

- [ ] **Step 1: Write a failing API test**

Assert that POST creates a queued database row, calls an injected queue publisher with only `run_id`, returns 202 immediately, and does not call the SSH executor.

- [ ] **Step 2: Verify the old synchronous endpoint fails the test**

Run: `pytest tests/test_center_api_database_backing.py -k 'collection_job_run' -q`

Expected: the current endpoint runs collection inline and returns asset results rather than a queued run.

- [ ] **Step 3: Implement queue publisher dependency and response**

Define a production publisher that calls `run_collection_job_task.send(run_id)`. Preserve dependency injection for deterministic unit tests, but do not provide a production fallback that executes inline when Redis or Dramatiq is unavailable. Return HTTP 503, leave the run in `queued`, and write a `collection_enqueue_failed` audit record so the scheduler recovery cycle can republish it without violating the run state machine.

- [ ] **Step 4: Add run list and detail APIs**

Implement `GET /api/collection/runs` and `GET /api/collection/runs/{run_id}` from PostgreSQL, including trigger source, counters, timestamps and error summary.

- [ ] **Step 5: Run API tests**

Run: `pytest tests/test_center_api_database_backing.py -k 'collection' -q`

Expected: all collection API tests pass and no endpoint performs SSH inline.

- [ ] **Step 6: Commit**

```bash
git add center/backend/app/main.py center/backend/app/worker/collection.py center/backend/app/services/collection_jobs.py tests/test_center_api_database_backing.py
git commit -m "feat: queue manual collection runs"
```

### Task 3: Database-Driven Scheduler

**Files:**
- Create: `center/backend/app/scheduler/collection.py`
- Modify: `center/backend/app/scheduler/service.py`
- Test: `tests/test_scheduler_service.py`

**Interfaces:**
- Consumes: validated job `next_run_at` and queue publisher.
- Produces: `dispatch_due_collection_jobs(session, now, enqueue) -> list[str]`.

- [ ] **Step 1: Write failing scheduler tests**

Cover due-job dispatch, future/manual/disabled job exclusion, next fire calculation, overlap skip when a queued/running run exists, restart behavior based solely on database state, and recovery publication of queued runs left behind by a broker outage.

- [ ] **Step 2: Verify failures**

Run: `pytest tests/test_scheduler_service.py -q`

Expected: collection dispatch function is missing.

- [ ] **Step 3: Implement due-job dispatch transaction**

For each due job, check for active runs, create one queued run or write `collection_schedule_skipped`, advance `next_run_at` using the job cron/timezone, commit, then publish the run ID. Queue publication errors keep the run queued, write `collection_enqueue_failed`, and do not stop other jobs. Each cycle also republishes stale queued runs; duplicate broker messages are safe because the Worker atomically claims a run once.

- [ ] **Step 4: Register the 30-second scheduler cycle**

Keep the existing authenticated cloud heartbeat job. Add a separate interval job with `max_instances=1`, `coalesce=True`, and immediate first run.

- [ ] **Step 5: Run scheduler and related tests**

Run: `pytest tests/test_scheduler_service.py tests/test_license_and_approval.py -q`

Expected: all tests pass.

- [ ] **Step 6: Commit**

```bash
git add center/backend/app/scheduler/collection.py center/backend/app/scheduler/service.py tests/test_scheduler_service.py
git commit -m "feat: dispatch scheduled collection runs"
```

### Task 4: Idempotent Real Worker and Persistent Raw Logs

**Files:**
- Modify: `center/backend/app/collector/runner.py`
- Modify: `center/backend/app/services/collection_execution.py`
- Modify: `center/backend/app/services/collection_results.py`
- Modify: `center/backend/app/worker/collection.py`
- Test: `tests/test_collection_pipeline.py`
- Test: `tests/test_center_api_database_backing.py`

**Interfaces:**
- Consumes: queued `run_id`.
- Produces: `execute_collection_run_message(run_id: str) -> dict[str, object]` with terminal database state.

- [ ] **Step 1: Write failing worker tests**

Prove that two deliveries of the same run execute commands once; raw files include asset IDs; multiple assets share one run; SSH/auth/timeout failures produce terminal counters and errors; a worker exception cannot leave the run permanently running.

- [ ] **Step 2: Verify failures against the job-id worker**

Run: `pytest tests/test_collection_pipeline.py tests/test_center_api_database_backing.py -k 'collection' -q`

Expected: failures for wrong actor payload, non-idempotent execution and old raw paths.

- [ ] **Step 3: Implement run claim and asset execution**

The actor accepts only `run_id`, claims it atomically, loads its job and assets, uses `DatabaseSSHCommandExecutor(session, AsyncSSHRemoteRunner())`, records each asset result, and completes the run. A duplicate delivery returns `{"status":"ignored"}`.

- [ ] **Step 4: Make raw log storage durable and collision-free**

Write gzip blocks beneath `<run>/<asset>/<source>.gz`, sanitize only generated identifiers, and persist the resulting path in each LogEvent. Keep raw payload out of application logs.

- [ ] **Step 5: Run pipeline tests**

Run: `pytest tests/test_collection_pipeline.py tests/test_center_api_database_backing.py -k 'collection or ssh' -q`

Expected: all selected tests pass.

- [ ] **Step 6: Commit**

```bash
git add center/backend/app/collector/runner.py center/backend/app/services/collection_execution.py center/backend/app/services/collection_results.py center/backend/app/worker/collection.py tests/test_collection_pipeline.py tests/test_center_api_database_backing.py
git commit -m "feat: execute durable collection runs"
```

### Task 5: Correct Health Checks and Incident Notifications

**Files:**
- Modify: `center/backend/app/collector/templates.py`
- Modify: `aiops_common/rules.py`
- Modify: `center/backend/app/services/collection_results.py`
- Create: `center/backend/app/worker/notifications.py`
- Modify: `center/backend/app/worker/collection.py`
- Test: `tests/test_collection_pipeline.py`
- Test: `tests/test_playbooks_rules_ai.py`

**Interfaces:**
- Produces: separate `nginx_service_status`, `nginx_config_status`, `caddy_service_status`, and `caddy_config_status` events.
- Produces: `send_incident_notification_task(channel_id, incident_id)`.

- [ ] **Step 1: Write failing rule and notification tests**

Cover inactive Nginx/Caddy detection, configuration validation failures, no notification for unchanged incidents, notification for first creation/severity upgrade, and notification publication after the database commit.

- [ ] **Step 2: Verify failures**

Run: `pytest tests/test_collection_pipeline.py tests/test_playbooks_rules_ai.py -q`

Expected: compound status commands and current source types fail the new expectations.

- [ ] **Step 3: Split status/config commands and rules**

Each service/config check is an independent template step. Rules match explicit source types and exit/output evidence so an inactive service cannot be hidden by a succeeding config check.

- [ ] **Step 4: Publish durable incident notification jobs**

After incident persistence commits, publish notifications for enabled channels only when the incident is new or severity increased. The notification actor loads the channel and incident from PostgreSQL, sends through the real configured adapter, records success/failure, and uses finite retries.

- [ ] **Step 5: Run detection and pipeline tests**

Run: `pytest tests/test_collection_pipeline.py tests/test_playbooks_rules_ai.py tests/test_center_api_database_backing.py -q`

Expected: all selected tests pass.

- [ ] **Step 6: Commit**

```bash
git add center/backend/app/collector/templates.py aiops_common/rules.py center/backend/app/services/collection_results.py center/backend/app/worker/notifications.py center/backend/app/worker/collection.py tests/test_collection_pipeline.py tests/test_playbooks_rules_ai.py tests/test_center_api_database_backing.py
git commit -m "feat: notify on real inspection incidents"
```

### Task 6: Operations UI, Compose Wiring and Real Acceptance

**Files:**
- Modify: `center/frontend/src/main.tsx`
- Modify: `deploy/docker-compose/docker-compose.yaml`
- Modify: `deploy/docker-compose/.env.example`
- Modify: `scripts/migrate.sh`
- Modify: `docs/deployment_guide.md`
- Modify: `docs/demo_delivery_guide.md`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Consumes: collection run APIs from Task 2.
- Produces: product UI for cron presets/custom cron, timezone, enable/disable, run history and failure details.

- [ ] **Step 1: Write failing repository/UI contract tests**

Assert the frontend calls run list/detail APIs, uses a controlled scheduler form, and Compose mounts `center-raw-logs` only on the worker while all producer/consumer services receive the same Redis URL.

- [ ] **Step 2: Verify tests fail**

Run: `pytest tests/test_repository_artifacts.py -q`

Expected: missing UI controls and Compose wiring fail.

- [ ] **Step 3: Implement UI and deployment wiring**

Replace free-text scheduling with manual/preset/custom cron controls, show Chinese validation, run state and next run. Configure worker and scheduler broker settings, shared retention variables and health/restart policies.

- [ ] **Step 4: Build and run automated verification**

Run: `pytest -q`

Run: `cd center/frontend && npm run build`

Expected: all Python tests and the TypeScript/Vite build pass.

- [ ] **Step 5: Run real Docker and SSH acceptance on LandUI**

Build amd64 images, deploy with real PostgreSQL and Redis, configure a real SSH asset, schedule a one-minute run, confirm worker consumption, persistent gzip files, generated incidents, restart recovery and dashboard data. Record exact commands and observed run IDs in `docs/audits/2026-07-15-automatic-inspection/NOTES.md`.

- [ ] **Step 6: Commit**

```bash
git add center/frontend/src/main.tsx deploy/docker-compose/docker-compose.yaml deploy/docker-compose/.env.example scripts/migrate.sh docs/deployment_guide.md docs/demo_delivery_guide.md docs/audits/2026-07-15-automatic-inspection/NOTES.md tests/test_repository_artifacts.py
git commit -m "feat: deliver production automatic inspections"
```
