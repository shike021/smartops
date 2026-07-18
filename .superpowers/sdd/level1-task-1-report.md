# Task 1 Report: Formal Database Migrations and Upgrade Tooling

## Status

DONE

## Files Changed

- Center and cloud Alembic configuration, templates, and baseline revisions.
- Center/cloud database session, scheduler, worker, and secret-migration startup paths.
- `scripts/migrate.sh`, `scripts/migrate_database.py`, backend Dockerfiles, and deployment/upgrade documentation.
- Migration, database-foundation, scheduler, worker, repository, and API database contract tests.

## Migration Behavior

- Empty center and cloud databases upgrade through independent Alembic chains using `center_alembic_version` and `cloud_alembic_version`, including when both schemas share the combined Compose PostgreSQL database.
- An unversioned database with the current baseline tables, columns, and required indexes is stamped at the baseline and upgraded without changing its data. A partial or incompatible schema fails closed before stamping.
- `scripts/migrate.sh center`, `scripts/migrate.sh cloud`, and `scripts/migrate.sh all` select the corresponding split or combined Compose file. PostgreSQL upgrades create a timestamped `pg_dump` in `SMARTOPS_MIGRATION_BACKUP_DIR` and stop when the backup fails.
- Production sessions, workers, schedulers, and secret migration no longer create or alter schema. `initialize_database(engine)` remains limited to SQLite/test metadata setup and the collection-run compatibility index.

## Test Evidence

- RED: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py -q` initially failed because revision chains, migration mode/backup tooling, and request-time initialization removal were absent.
- RED: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py::test_center_and_cloud_migrations_can_share_the_combined_postgres_database -q` failed before shared-database detection was implemented.
- RED: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py::test_unversioned_schema_without_a_required_index_is_not_stamped -q` failed before baseline index validation was implemented.
- PASS: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py tests/test_database_foundation.py tests/test_repository_artifacts.py tests/test_center_api_database_backing.py tests/test_cloud_api_database_backing.py tests/test_scheduler_service.py tests/test_collection_pipeline.py -q` exited 0.
- PASS: `sh -n scripts/migrate.sh` exited 0.
- PASS: `git diff --check` exited 0 before commit.

## Commit Hash

`1e6a91a`

## Concerns

- Focused verification passes with existing third-party deprecation warnings from FastAPI/Starlette and SQLAlchemy; these warnings are unrelated to this task.
- The full repository suite was not run because the requested database and repository contract set covers this change.

## Review Remediation

- Replaced live ORM metadata validation with immutable revision-specific center/cloud baseline contracts and explicit revision IDs. The center current baseline is `54e9a15b0d3a`; the recognized legacy floor is `7a38b0044507`.
- Added the center normalization revision `54e9a15b0d3a`, which adds former lightweight-migration columns and required indexes only when they are absent. Recognized legacy databases stamp `7a38b0044507` and then upgrade normally.
- Restricted both `initialize_database(engine)` helpers to SQLite and verified that non-SQLite mock engines emit no DDL.

### Review Test Evidence

- RED: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py::test_current_baseline_stamps_when_future_orm_metadata_is_present tests/test_alembic_migrations.py::test_recognized_legacy_center_schema_is_normalized_without_data_loss -q` exited 1 with the prior live-metadata rejection and unsupported legacy schema transition.
- RED: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py::test_recognized_legacy_center_schema_is_normalized_without_data_loss tests/test_database_foundation.py::test_initialize_database_rejects_non_sqlite_engines_before_emitting_ddl -q` exited 1 before the immutable contracts, normalization revision, and SQLite guards were implemented.
- PASS: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py::test_current_baseline_stamps_when_future_orm_metadata_is_present tests/test_alembic_migrations.py::test_recognized_legacy_center_schema_is_normalized_without_data_loss tests/test_database_foundation.py::test_initialize_database_rejects_non_sqlite_engines_before_emitting_ddl -q` exited 0 (`4 passed`).
- PASS: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py tests/test_database_foundation.py tests/test_repository_artifacts.py -q` exited 0 (`77 passed`).

## Commit History

- `1e6a91a` - initial formal center/cloud migrations and upgrade tooling.
- `827d632` - immutable revision IDs, legacy-floor normalization, and non-SQLite initialization guards.
- `2d3a9bf` - complete immutable schema signatures, assets credential foreign key normalization, and container migration artifacts.
- `99abfe2` - timezone-aware type validation and exact partial-index predicate validation.

## Second Review Remediation

- Both backend images now copy `scripts/migration_contracts.py` beside `scripts/migrate_database.py`, with repository artifact coverage for both imports.
- Legacy center normalization now creates `assets.credential_id -> credentials.credential_id` with SQLite batch mode and explicit PostgreSQL operations; the SQLite migration test reflects and verifies the resulting foreign key.
- Fixed center/cloud baseline contracts now cover every baseline table and validate column types, nullability, primary keys, foreign keys, unique constraints, and index definitions independently of live ORM metadata.
- Contract mutation tests fail closed for representative type, nullability, primary-key, foreign-key, unique-constraint, and index incompatibilities while the fixed legacy-floor schema still upgrades without data loss.

### Second Review Test Evidence

- RED: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py::test_recognized_legacy_center_schema_is_normalized_without_data_loss tests/test_alembic_migrations.py::test_legacy_normalization_declares_sqlite_batch_and_postgresql_foreign_key_paths tests/test_alembic_migrations.py::test_immutable_contracts_cover_every_baseline_table_and_signature tests/test_alembic_migrations.py::test_unversioned_baseline_with_incompatible_structural_signature_fails_closed tests/test_repository_artifacts.py::test_backend_images_copy_all_database_migration_modules -q` exited 1 (`9 failed, 2 passed`) before the second-review implementation.
- PASS: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py::test_recognized_legacy_center_schema_is_normalized_without_data_loss tests/test_alembic_migrations.py::test_legacy_normalization_declares_sqlite_batch_and_postgresql_foreign_key_paths tests/test_alembic_migrations.py::test_immutable_contracts_cover_every_baseline_table_and_signature tests/test_alembic_migrations.py::test_unversioned_baseline_with_incompatible_structural_signature_fails_closed tests/test_repository_artifacts.py::test_backend_images_copy_all_database_migration_modules -q` exited 0 (`11 passed`).
- RED: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py tests/test_database_foundation.py tests/test_repository_artifacts.py -q` exited 1 (`2 failed, 85 passed`) when a concurrent future Alembic revision advanced center head beyond the fixed baseline and exposed hardcoded final-head assertions.
- PASS: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py tests/test_database_foundation.py tests/test_repository_artifacts.py -q` exited 0 (`87 passed`).
- PASS: `git diff --check` exited 0 before the Task 1 code commit.

## Final Review Remediation

- Immutable datetime signatures now distinguish timezone-aware and naive columns on dialects that preserve timezone metadata. The fixed center/cloud contracts record exact baseline intent, while SQLite comparison deliberately collapses both forms because SQLite reflection cannot preserve the distinction.
- Partial-index predicates now use full-expression matching and exact membership-value canonicalization. Equivalent SQLite `IN` and PostgreSQL `ANY(ARRAY...)` forms compare equally, while additional values or altered logic fail closed.

### Final Review Test Evidence

- RED: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py::test_timezone_aware_baseline_column_rejects_naive_postgresql_timestamp tests/test_alembic_migrations.py::test_partial_index_contract_rejects_logically_broader_status_predicate -q` exited 1 (`2 failed`).
- RED: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py::test_partial_index_contract_accepts_equivalent_postgresql_any_predicate -q` exited 1 (`1 failed`) before non-greedy PostgreSQL array parsing was implemented.
- PASS: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py::test_timezone_aware_baseline_column_rejects_naive_postgresql_timestamp tests/test_alembic_migrations.py::test_partial_index_contract_rejects_logically_broader_status_predicate tests/test_alembic_migrations.py::test_partial_index_contract_accepts_equivalent_postgresql_any_predicate tests/test_alembic_migrations.py::test_immutable_contracts_cover_every_baseline_table_and_signature -q` exited 0 (`5 passed`).
- PASS: `/tmp/smartops-test-venv/bin/pytest tests/test_alembic_migrations.py -q` exited 0 (`20 passed`).
