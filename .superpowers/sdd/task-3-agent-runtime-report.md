# Agent Runtime Task 3 Report

## RED

- Command: `/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_agent_runtime_worker.py tests/test_scheduler_service.py -k agent`
- Result: collection failed because `agents.runtime`, `agents.worker`, and `scheduler.agents` did not exist.

## Delivered

- Added Agent handler protocol and type-based dispatcher.
- Added durable worker claim, dispatch, retry/fail, and stale-delivery ignore flow.
- Added Dramatiq `agent-runtime` queue actor with `max_retries=0`; messages contain only `task_id`.
- Added scheduler publication recovery for queued, retryable, and expired-lease tasks.
- Registered the Agent Runtime scheduler cycle at 30-second intervals.

## GREEN

- Agent Runtime focused suite: 48 passed.
- Full Python suite: reached 100% with no failures; existing Starlette deprecation warnings remain.
- Actor inspection: queue `agent-runtime`, options `{'max_retries': 0}`.

## Concerns

- Concrete Agent handlers are intentionally not registered in this foundation task; later deterministic Agent tasks provide them.

## Review Fixes: Agent Runtime Task 3

- Retryable worker failures now clear `last_enqueued_at`, and scheduler publication treats a retry as eligible only when its previous publication predates `next_attempt_at`. This preserves exponential backoff without allowing duplicate publishes at the retry timestamp.
- Expired lease recovery first selects candidate tasks and uses `FOR UPDATE SKIP LOCKED` on PostgreSQL. Recovery updates are restricted to the selected task IDs and re-check the expired lease state before changing rows.
- Agent message execution now starts periodic lease heartbeats while a handler runs. Every heartbeat opens a separate `SessionLocal`-compatible session; tests inject the session factory and interval.
- `claim_task()` terminally fails exhausted queued/retryable tasks, and lease recovery terminally fails exhausted tasks instead of republishing them.
- Added retryable publication race coverage with two SQLite scheduler sessions, plus PostgreSQL SQL-compilation coverage for the expired-lease lock query.

## TDD Evidence

### RED

- `/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_agent_runtime_repository.py::test_retryable_failure_clears_prior_publication_claim`
  - Failed: `last_enqueued_at` remained set after `fail_task()`.
- `/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_agent_runtime_repository.py::test_claim_task_terminally_fails_exhausted_task`
  - Failed: an exhausted task was claimed for a further attempt.
- `/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_agent_runtime_worker.py::test_long_running_handler_receives_periodic_heartbeat`
  - Failed: `run_agent_task_worker()` did not accept a heartbeat hook.
- `/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_agent_runtime_worker.py::test_message_heartbeat_uses_a_separate_session`
  - Failed: `execute_agent_task_message()` had no injectable message-path heartbeat/session interface.
- `/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_scheduler_service.py::test_agent_scheduler_dispatches_retry_when_backoff_is_due_despite_recent_delivery tests/test_scheduler_service.py::test_agent_scheduler_terminally_fails_expired_exhausted_task tests/test_scheduler_service.py::test_agent_expired_lease_query_uses_skip_locked_only_for_postgresql`
  - Failed: retry delivery was masked, exhausted leases were republished, and the lock-select helper did not exist.
- `/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_scheduler_service.py::test_two_agent_schedulers_publish_queued_task_once`
  - Failed: neither scheduler published the due retryable task before the retry timing fix.

### GREEN

- `/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_agent_runtime_repository.py tests/test_agent_runtime_worker.py tests/test_scheduler_service.py`
  - Result: `42 passed`.
- `/tmp/smartops-test-venv/bin/python -m pytest`
  - Result: `396 passed, 8 warnings in 25.91s`.

## Review Concerns

- PostgreSQL behavior is verified by SQL compilation because no live PostgreSQL service is required or available for this task.
- Full-suite warnings are existing Starlette/httpx deprecation warnings; no test failures occurred.

## Final Recovery Hardening

- Retryable publications now use the same 120-second stale-delivery recovery window as queued tasks, so messages accepted by Redis but never consumed are republished.
- Heartbeat rejection, exceptions, and deadline expiry are visible to the Worker, prevent successful completion, and return the task to the durable retry policy.
- Production heartbeat calls apply transaction-local PostgreSQL statement and lock timeouts, or SQLite `busy_timeout`; Worker shutdown waits are bounded.
- Heartbeat timing configuration is validated before task claim, so invalid configuration cannot strand a task in `running`.

## Final Verification

- Agent Runtime suite: `63 passed`.
- Full Python suite: `403 passed`, with only existing Starlette/httpx deprecation warnings.
- Final independent review: `Spec: APPROVED`, `Quality: APPROVED`.
- Live PostgreSQL lock contention remains a deployment acceptance check; SQL generation and transaction ownership are covered in automated tests.
