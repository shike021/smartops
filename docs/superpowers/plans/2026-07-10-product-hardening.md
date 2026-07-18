# SmartOps Product Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 SmartOps 从可演示主路径升级为具备真实加密、认证云连接、后台调度、身份权限、三平台双向 IM 和可升级交付能力的商业产品。

**Architecture:** 本地中心保持数据与执行边界，云端负责许可证和托管 AI。跨边界请求使用安装令牌认证；敏感数据使用本地持久主密钥加密；周期任务由独立 scheduler 容器执行；外部 IM 通过平台 Adapter 归一化后复用现有命令处理器。

**Tech Stack:** Python 3.11+、FastAPI、SQLAlchemy、PostgreSQL、Redis/Dramatiq、APScheduler、cryptography、React、Ant Design、Docker Compose、Rust Guard。

## Global Constraints

- 客户可见管理后台只使用简体中文，不提供语言切换。
- AI 只分析和推荐；R1 Playbook 执行必须审批并记录验证结果。
- 客户浏览器和本地中心不保存或展示供应商 AI API Key。
- 不引入通用工作流画布、插件市场、K8s 或容器大而全模块。
- 每项生产代码修改遵循测试先行，并保留兼容迁移路径。

---

### Task 1: 版本化敏感数据加密

**Files:**
- Create: `aiops_common/secret_envelope.py`
- Modify: `center/backend/app/services/credentials.py`
- Modify: `center/backend/app/services/im_channels.py`
- Modify: `center/backend/app/services/licenses.py`
- Modify: `center/backend/pyproject.toml`
- Modify: `center/backend/Dockerfile`
- Test: `tests/test_secret_envelope.py`
- Test: `tests/test_center_api_database_backing.py`

**Interfaces:**
- Produces: `seal_secret(plaintext: str, key_text: str | None = None) -> str`
- Produces: `open_secret(envelope: str, key_text: str | None = None) -> str`
- Produces: `generate_secret_key() -> str`

- [x] **Step 1: Write failing tests** for randomized `enc:v2` ciphertext, authenticated tamper rejection, wrong-key rejection and legacy `enc:v1` read compatibility.
- [x] **Step 2: Run** `pytest tests/test_secret_envelope.py -q` and confirm failure because the module is missing.
- [x] **Step 3: Implement** AES-256-GCM with a 32-byte URL-safe Base64 key read from `SMARTOPS_CENTER_ENCRYPTION_KEY`.
- [x] **Step 4: Replace new credential, IM and license-token writes** with `seal_secret`; retain v1 decode only in `open_secret`.
- [x] **Step 5: Run** `pytest tests/test_secret_envelope.py tests/test_center_api_database_backing.py -q` and confirm all pass.

### Task 2: 安装密钥生成与密文迁移

**Files:**
- Create: `scripts/migrate_secrets.py`
- Modify: `scripts/install.sh`
- Modify: `scripts/migrate.sh`
- Modify: `deploy/docker-compose/.env.example`
- Modify: `deploy/docker-compose/docker-compose.yaml`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Consumes: `generate_secret_key`, `seal_secret`, `open_secret`
- Produces: idempotent migration for credentials, IM channels and stored installation tokens.

- [x] **Step 1: Write failing artifact tests** requiring a generated persistent encryption key and migration invocation.
- [x] **Step 2: Run targeted tests** and confirm they fail on missing key generation.
- [x] **Step 3: Update install flow** to generate one key with restrictive file permissions when absent and pass it only to center services.
- [x] **Step 4: Add idempotent migration** that rewrites v1 envelopes to v2 without printing plaintext.
- [x] **Step 5: Run repository artifact and migration tests** and confirm pass.

### Task 3: 云端认证心跳

**Files:**
- Create: `center/backend/app/services/cloud_heartbeat.py`
- Modify: `center/backend/app/main.py`
- Modify: `cloud/backend/app/main.py`
- Test: `tests/test_center_api_database_backing.py`
- Test: `tests/test_cloud_api_database_backing.py`

**Interfaces:**
- Produces: `CloudHeartbeatClient.send(installation_id, signed_token, asset_count, center_version, enabled_features) -> CloudHeartbeatResult`
- Cloud contract: `POST /api/cloud/installations/{id}/heartbeat` with `Authorization: Bearer <installation-token>`.

- [x] **Step 1: Write failing cloud tests** proving missing and mismatched tokens return 401/403.
- [x] **Step 2: Write failing center tests** proving `/api/license/heartbeat` calls cloud and only persists success.
- [x] **Step 3: Implement cloud token verification** and installation/license ownership checks.
- [x] **Step 4: Implement center heartbeat client** with timeout and Chinese operational errors.
- [x] **Step 5: Run both API test files** and confirm pass.

### Task 4: 独立自动心跳服务

**Files:**
- Create: `center/backend/app/scheduler/service.py`
- Modify: `center/backend/app/scheduler/jobs.py`
- Modify: `deploy/docker-compose/docker-compose.yaml`
- Test: `tests/test_scheduler_service.py`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Produces: `run_heartbeat_cycle(session, client, center_version)` and an isolated APScheduler process.

- [x] **Step 1: Write failing tests** for the persisted installation token, current asset count and center version heartbeat payload.
- [x] **Step 2: Run scheduler tests** and confirm failure on missing service.
- [x] **Step 3: Implement APScheduler process** with isolated error handling and audit records.
- [x] **Step 4: Add `center-scheduler` Compose service** sharing database and encryption configuration.
- [x] **Step 5: Run scheduler and artifact tests** and confirm pass.

### Task 5: 真实托管 AI 配置

**Files:**
- Modify: `cloud/backend/app/main.py`
- Modify: `deploy/docker-compose/.env.example`
- Modify: `deploy/docker-compose/docker-compose.yaml`
- Modify: `center/frontend/src/main.tsx`
- Test: `tests/test_cloud_api_database_backing.py`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Consumes: `SMARTOPS_CLOUD_AI_ENDPOINT`, `SMARTOPS_CLOUD_AI_API_KEY`, `SMARTOPS_CLOUD_AI_MODEL`, `SMARTOPS_ALLOW_BUILTIN_AI_FALLBACK`.

- [x] **Step 1: Write failing tests** proving production mode rejects analysis when provider credentials are absent and Compose passes only cloud AI variables to cloud backend.
- [x] **Step 2: Run targeted tests** and confirm current silent fallback causes failure.
- [x] **Step 3: Gate builtin fallback** behind explicit demo-only configuration and return a clear provider-unavailable response.
- [x] **Step 4: Pass AI variables into cloud backend** without exposing them to center or frontend containers.
- [x] **Step 5: Run AI and artifact tests** and confirm pass.

### Task 6: 登录与 RBAC

**Files:**
- Create: `center/backend/app/auth/service.py`
- Create: `cloud/backend/app/auth/service.py`
- Modify: both `models.py`, `schemas.py`, `main.py` and frontends
- Create: Alembic revisions for users, roles, sessions and approval-token consumption
- Test: `tests/test_center_auth.py`, `tests/test_cloud_auth.py`

**Role scope:** 本地中心固定为`系统管理员`和`运维人员`两种身份；云授权后台只保留一个内部管理员身份。完整约束见 `docs/superpowers/specs/2026-07-11-authentication-design.md`。

- [ ] **Step 1: Add failing tests** for bootstrap admin, Argon2id password verification, login, logout, expired session and role denial.
- [ ] **Step 2: Implement authenticated sessions** and require authentication on every management API except health, activation and one-time public approval.
- [ ] **Step 3: Add Chinese login, session-expired and forbidden UI states.**
- [ ] **Step 4: Run backend tests and both frontend builds.**

### Task 7: 三平台双向 IM Adapter

**Files:**
- Create: `center/backend/app/im/adapters/{base,feishu,dingtalk,wecom}.py`
- Create: `center/backend/app/im/callbacks.py`
- Modify: `center/backend/app/main.py`, `models.py`, `schemas.py`
- Modify: `center/frontend/src/main.tsx`
- Test: `tests/test_im_callbacks.py`

- [ ] **Step 1: Add fixture-based failing tests** for challenge, signatures, encrypted callbacks, deduplication and reply payloads for all three platforms.
- [ ] **Step 2: Implement normalized inbound/outbound contracts** and platform adapters.
- [ ] **Step 3: Bind platform senders to SmartOps users and approval roles.**
- [ ] **Step 4: Replace generic setup copy with guided platform setup and callback verification status.**
- [ ] **Step 5: Run callback, command and frontend build tests.**

### Task 8: Incident 状态机和异步执行

**Files:**
- Create: `center/backend/app/incidents/state_machine.py`
- Modify: incident, approval, collection and action services
- Modify: worker actors and center frontend
- Test: `tests/test_incident_lifecycle.py`

- [ ] **Step 1: Add failing transition and idempotency tests.**
- [ ] **Step 2: Implement explicit allowed transitions and audit each transition.**
- [ ] **Step 3: Move analysis and Playbook execution to Dramatiq actors.**
- [ ] **Step 4: Add close, ignore, reopen and retry APIs plus Chinese UI actions.**
- [ ] **Step 5: Run lifecycle, API and frontend tests.**

### Task 9: 周报、审计和云运营生命周期

**Files:**
- Modify: report repository and frontend
- Create: audit query service and cloud customer/package services
- Create: Alembic revisions for report delivery and package metadata
- Test: `tests/test_weekly_reporting.py`, `tests/test_audit_queries.py`, `tests/test_cloud_operations.py`

- [ ] **Step 1: Add failing tests** for week-bounded statistics, report idempotency, IM delivery, audit pagination, customer CRUD and license revoke/renew.
- [ ] **Step 2: Implement week-bounded reports and structured failure summaries.**
- [ ] **Step 3: Implement complete audit APIs and structured Chinese views.**
- [ ] **Step 4: Implement cloud customer, partner, license, installation and release-package lifecycle actions.**
- [ ] **Step 5: Run API, frontend and end-to-end smoke tests.**

### Task 10: 可升级镜像交付与最终验收

**Files:**
- Create: formal center/cloud Alembic revisions
- Modify: Dockerfiles, Compose, install/upgrade/backup scripts and Chinese docs
- Test: `tests/test_repository_artifacts.py`, browser E2E suite

- [ ] **Step 1: Add failing tests** for versioned images, no-build image installation, internal-only database/Redis, health checks and migration revisions.
- [ ] **Step 2: Separate source build and image-tar install commands.**
- [ ] **Step 3: Add backup, restore, preflight and rollback scripts.**
- [ ] **Step 4: Run full backend tests, Rust tests, frontend builds, Compose config and desktop/mobile browser E2E.**
- [ ] **Step 5: Build versioned image tar, deploy to LandUI, execute the complete Chinese acceptance flow and publish checksums.**
