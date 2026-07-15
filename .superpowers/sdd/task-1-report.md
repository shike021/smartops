# Task 1 Report: Durable Job and Run Schema

## Summary

Implemented Task 1 in `/Users/shike/work/郑书春/smartops` with strict TDD for the owned center backend model, schema, session, repository, and database-backed collection tests.

## RED Evidence

- Command:
  - `pytest tests/test_database_foundation.py tests/test_center_api_database_backing.py -q`
- Result:
  - Exit code `1`
- Key failures observed:
  - `CollectionJob` rejected `timezone`, `next_run_at`, and `last_run_at` because the columns did not exist.
  - `CollectionRunRepository.create_queued()` did not accept `trigger_source`.
  - Collection job API responses did not include `timezone`.
  - Invalid cron schedules and invalid timezone names were accepted with HTTP `201` instead of rejected with HTTP `422`.

## GREEN Evidence

- Command:
  - `pytest tests/test_database_foundation.py tests/test_center_api_database_backing.py -q`
- Result:
  - Exit code `0`
  - `36 passed`

## Files Changed

- `center/backend/app/models.py`
- `center/backend/app/db/session.py`
- `center/backend/app/schemas.py`
- `center/backend/app/services/collection_jobs.py`
- `tests/test_database_foundation.py`
- `tests/test_center_api_database_backing.py`

## Implementation Notes

- Added durable `CollectionJob` fields:
  - `timezone`
  - `next_run_at`
  - `last_run_at`
- Added durable `CollectionRun` fields:
  - `trigger_source`
  - `total_assets`
  - `success_assets`
  - `failed_assets`
  - `error_summary`
- Added idempotent lightweight migrations for the new columns in existing databases.
- Added `validate_collection_schedule(schedule, timezone_name)` using `CronTrigger.from_crontab(...)` and `ZoneInfo(...)`.
- Added Chinese validation failures for invalid schedules and invalid timezones.
- Updated collection job serialization to expose schedule durability fields.
- Implemented atomic `CollectionRunRepository.claim(run_id)` so only queued rows transition to running.
- Added a repository `finish(...)` helper to store terminal counters, error summary, and end time.

## Commit

- Commit hash:
  - `fcb954b`
- Commit message:
  - `feat: add durable collection schedules and runs`

## Concerns

- SQLite persists these datetimes without timezone metadata, so tests verify stored wall-clock values while repository logic normalizes scheduled next-run calculation to UTC before persistence.
