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
   - `GET /api/dashboard` on the local center.
   - `GET /api/cloud/dashboard` on the cloud backend.
   - `POST /api/assets/{id}/test-ssh` for one test asset.
   - One manual collection job.
   - One R1 Playbook approval flow.
   - One action run includes `verification_result`.

## 中文后台升级检查

升级后应打开本地中心和云授权后台，确认菜单、指标卡、表格列名、状态标签、审批通知和周健康报告均为中文。允许保留 SmartOps 品牌名、API 字段名、Playbook ID、资产 ID、许可证 ID 等技术标识。

## Rollback

If an upgrade fails before migrations, restore the previous package directory and run `scripts/install.sh`. If migrations have already run, restore the database backup before restarting the previous version.

## Compatibility Notes

Commercial v1 includes lightweight schema migration support for additive local-center columns used by SSH credentials, Playbook approval parameters, and action-run verification results. Destructive schema changes must be handled by explicit release notes in later versions.
