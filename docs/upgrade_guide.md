# SmartOps Commercial v1 Upgrade Guide

## Scope

Commercial v1 upgrades are online Docker Compose upgrades. Offline packages and zero-downtime multi-node upgrades are outside the v1 commitment.

## Upgrade Steps

1. Review the new `deploy/release/manifest.yaml`.
2. Back up the PostgreSQL volume or database before replacing files.
3. Extract the new `smartops-commercial-v1-online-*.tar.gz` over a staging directory.
4. Preserve the existing `deploy/docker-compose/.env`.
5. Run `scripts/install.sh` to rebuild and restart services.
6. Run `scripts/migrate.sh` to apply database schema updates.
7. Verify:
   - `GET /health` on center and cloud backends.
   - `GET /api/license/status` on the local center.
   - `POST /api/assets/{id}/test-ssh` for one test asset.
   - One manual collection job.
   - One R1 Playbook approval flow.

## Rollback

If an upgrade fails before migrations, restore the previous package directory and run `scripts/install.sh`. If migrations have already run, restore the database backup before restarting the previous version.

## Compatibility Notes

Commercial v1 includes lightweight schema migration support for additive local-center columns used by SSH credentials and Playbook approval parameters. Destructive schema changes must be handled by explicit release notes in later versions.
