# Task 5 Review Fix Report: Durable Incident Notifications

Status: GREEN

## TDD evidence

- Raw path and retention RED: 3 failed for missing all-segment hashes, clean/unsafe collision, and missing cleanup; GREEN: 3 passed.
- Worker retention RED: 4 failed for missing default parsing, throttling, and safe failure audit; GREEN: 4 passed.
- Database/migration RED: 4 failed for missing outbox tables, timezone DDL, dialect contract, and `last_enqueued_at`; GREEN: 4 passed.
- Collection enqueue lease RED: 7 failed for fresh/stale recovery, persisted enqueue time, and configuration bounds; GREEN: 7 passed.
- API enqueue lease RED: 2 failed; GREEN: 2 passed.
- Outbox transaction RED: 3 failed for in-memory notification state and absent delivery rows; GREEN: 3 passed.
- Partial fanout RED: 1 failed; GREEN: 1 passed without changing the successful collection run.
- Delivery actor RED: 2 failed for the legacy `(channel_id, incident_id)` contract; GREEN: 2 passed with delivery state and finite retries.
- Scheduler outbox RED: 3 failed for missing recovery dispatch/job; GREEN: 3 passed.
- Stale claim RED: 1 failed; GREEN: 1 passed.

## Implementation

- New incident and strict severity-upgrade events create deterministic outbox event IDs and one delivery per enabled channel in the same database transaction. Unique constraints prevent duplicate run/retry rows while allowing later upgrades.
- Collection commits before publishing delivery IDs. Broker failures are isolated per delivery, leave retryable database state, write only safe identifiers and exception types, and never roll back a successful run.
- The notification actor atomically claims `pending`, `queued`, or `retryable` deliveries, loads the real channel/event/incident, includes `delivery_id` in adapter data, and records `delivered`, `retryable`, or terminal `failed` state. Repeated actors ignore sending/delivered rows.
- A separate 30-second scheduler job republishes pending/retryable and stale queued deliveries, recovers expired sending claims, and continues after individual enqueue failures.
- Collection runs persist `last_enqueued_at`; fresh queued runs are not republished, stale or never-enqueued runs are recovered, and broker failures preserve retry eligibility.
- PostgreSQL lightweight migration timestamps use `TIMESTAMP WITH TIME ZONE`; SQLite uses `DATETIME`. New mapped timestamps are timezone-aware and initialization is idempotent.
- Raw path segments always include stable hashes. Worker retention removes only expired gzip files and resulting empty directories, never follows symlinks, is throttled per root, defaults invalid retention to 30 days, and audits failures without paths or secrets.

## Verification

```text
/private/tmp/smartops-test-venv/bin/pytest \
  tests/test_collection_pipeline.py tests/test_database_foundation.py tests/test_scheduler_service.py -q
73 passed

/private/tmp/smartops-test-venv/bin/pytest -q
207 passed

git diff --check
passed

/private/tmp/smartops-test-venv/bin/python -m compileall -q center/backend/app
passed
```

The SQLite two-session tests cover collection and notification claims. Real PostgreSQL concurrency remains a LandUI acceptance check as requested.
