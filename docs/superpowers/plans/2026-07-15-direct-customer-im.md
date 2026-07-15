# SmartOps Direct Customer IM Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let every customer-local SmartOps center connect directly to that customer's Feishu, DingTalk and WeCom applications over outbound persistent connections, receive commands, enforce identity and approval policy, and reply in the originating conversation.

**Architecture:** A private `center-im-gateway` Node.js 20/TypeScript service hosts the three official SDKs and normalizes platform events. It uses timestamped HMAC-authenticated Docker-internal APIs to fetch encrypted local channel configuration and submit messages; FastAPI persists idempotency and binding state, then Dramatiq processes commands and asks the gateway to reply. No platform callback or customer credential passes through SmartOps cloud.

**Tech Stack:** Node.js 20, TypeScript, `@larksuiteoapi/node-sdk`, `dingtalk-stream`, `@wecom/aibot-node-sdk`, FastAPI, SQLAlchemy, PostgreSQL, Redis/Dramatiq, React/Ant Design, Docker Compose.

## Global Constraints

- All three platforms connect directly from each customer-local center and never relay through SmartOps cloud.
- The gateway publishes no host port; customer environments require outbound Internet only.
- Platform secrets are AES-256-GCM encrypted at rest, returned only to HMAC-authenticated internal callers, never logged or returned to browsers.
- Real platform authentication, inbound message and originating-conversation reply are required for platform acceptance; manual POSTs and fake senders do not count.
- `(channel_id, external_message_id)` is unique and duplicate delivery cannot repeat an approval or ActionRun.
- Unbound users can only request help or bind; operators can inspect/analyze/request approval; approvers alone can decide.
- Every execution request creates approval first; no arbitrary shell, generated command or approval bypass is permitted.

---

### Task 1: Long-Connection Channel and Identity Schema

**Files:**
- Modify: `center/backend/app/models.py`
- Modify: `center/backend/app/db/session.py`
- Modify: `center/backend/app/schemas.py`
- Modify: `center/backend/app/services/im_channels.py`
- Create: `center/backend/app/services/im_identities.py`
- Test: `tests/test_database_foundation.py`
- Test: `tests/test_center_api_database_backing.py`

**Interfaces:**
- Produces: encrypted credential payloads for `feishu_ws`, `dingtalk_stream`, `wecom_ws` and legacy `webhook_notification`.
- Produces: channel status, message receipt, pairing code and platform identity repositories.

- [ ] Write failing tests for per-platform credential validation, encrypted persistence, masked responses, message unique constraint, expiring single-use pairing codes, operator/approver bindings and idempotent migrations.
- [ ] Run `pytest tests/test_database_foundation.py tests/test_center_api_database_backing.py -k 'im or channel or identity' -q` and confirm failures are caused by missing production schema.
- [ ] Add models and idempotent lightweight migrations. Store credential JSON as one authenticated ciphertext and never keep platform-specific secret columns in API responses.
- [ ] Implement repositories with atomic consume/bind/message-receipt transitions and Chinese validation errors.
- [ ] Rerun the focused tests and commit with `feat: add direct IM channel identity schema`.

### Task 2: Private Gateway Service and Internal Authentication

**Files:**
- Create: `center/im-gateway/package.json`
- Create: `center/im-gateway/pnpm-lock.yaml`
- Create: `center/im-gateway/tsconfig.json`
- Create: `center/im-gateway/Dockerfile`
- Create: `center/im-gateway/src/internal-client.ts`
- Create: `center/im-gateway/src/index.ts`
- Create: `center/backend/app/auth/internal_service.py`
- Modify: `center/backend/app/main.py`
- Modify: `scripts/install.sh`
- Test: `center/im-gateway/src/internal-client.test.ts`
- Test: `tests/test_center_api_database_backing.py`

**Interfaces:**
- Produces: `X-SmartOps-Timestamp`, `X-SmartOps-Signature` request signing using `SMARTOPS_INTERNAL_SERVICE_TOKEN`.
- Produces: private `/api/internal/im/channels`, `/messages`, `/status`, and `/outbound/{delivery_id}` APIs hidden from OpenAPI.

- [ ] Write failing TypeScript/Python tests for canonical request signatures, five-minute replay rejection, body tampering, browser-cookie rejection and secret-free errors.
- [ ] Run the focused Node and Python tests and observe expected authentication failures.
- [ ] Implement HMAC-SHA256 over `timestamp + "\n" + method + "\n" + path + "\n" + sha256(body)` with constant-time comparison.
- [ ] Generate a random internal service token during install, inject it only into Backend/Gateway containers and expose no gateway port.
- [ ] Run focused tests and commit with `feat: add private IM gateway service`.

### Task 3: Feishu WebSocket Adapter

**Files:**
- Create: `center/im-gateway/src/adapters/types.ts`
- Create: `center/im-gateway/src/adapters/feishu.ts`
- Create: `center/im-gateway/src/adapters/feishu.test.ts`
- Modify: `center/im-gateway/src/index.ts`

**Interfaces:**
- Produces: official `createLarkChannel` connection using App ID/App Secret.
- Produces: normalized text events and reply-to-origin delivery.

- [ ] Write protocol-contract tests using recorded, redacted official payload fixtures for DM, group @mention, duplicate message ID, authentication failure and reply correlation.
- [ ] Run tests and confirm the adapter is absent.
- [ ] Implement connection lifecycle, normalization, immediate SDK acknowledgement, message submission and originating-message reply using `@larksuiteoapi/node-sdk`; no handcrafted WebSocket protocol.
- [ ] Add reconnect/status/error reporting without logging credentials.
- [ ] Run tests, build the gateway and commit with `feat: connect customer Feishu applications`.

### Task 4: DingTalk Stream and WeCom WebSocket Adapters

**Files:**
- Create: `center/im-gateway/src/adapters/dingtalk.ts`
- Create: `center/im-gateway/src/adapters/dingtalk.test.ts`
- Create: `center/im-gateway/src/adapters/wecom.ts`
- Create: `center/im-gateway/src/adapters/wecom.test.ts`
- Modify: `center/im-gateway/src/index.ts`

**Interfaces:**
- Produces: DingTalk `dingtalk-stream` Client ID/Secret connection and session reply.
- Produces: WeCom `@wecom/aibot-node-sdk` Bot ID/Secret connection and `reply_stream`/direct reply.

- [ ] Write redacted official-payload contract tests for DM, group mention, reply correlation, authentication failure, disconnection and duplicate IDs on both platforms.
- [ ] Run tests and confirm missing adapters fail.
- [ ] Implement DingTalk only through the official Stream SDK, returning ACK before asynchronous SmartOps processing and retaining session reply context securely.
- [ ] Implement WeCom only through the official AI Bot SDK, including authenticated connection, heartbeat/reconnect status and originating-frame reply.
- [ ] Run all gateway tests/build and commit with `feat: connect customer DingTalk and WeCom bots`.

### Task 5: Durable Inbound Processing, Pairing and Replies

**Files:**
- Create: `center/backend/app/worker/im_messages.py`
- Modify: `center/backend/app/services/im_commands.py`
- Modify: `center/backend/app/services/im_identities.py`
- Modify: `center/backend/app/main.py`
- Test: `tests/test_center_api_database_backing.py`

**Interfaces:**
- Consumes: normalized internal gateway message.
- Produces: `process_im_message_task(receipt_id)` and durable outbound delivery rows for the gateway.

- [ ] Write failing tests for immediate idempotent receipt, Redis publication, pairing, unbound denial, operator/approver authorization, conversation ordering and durable reply creation.
- [ ] Verify the old authenticated `/api/im/commands` path cannot satisfy the tests.
- [ ] Make internal receipt persist first and enqueue only a receipt ID; process bindings and commands in Dramatiq, never in the platform callback window.
- [ ] Store reply context encrypted, expose it only to the gateway delivery endpoint and record delivery success/failure without message secrets.
- [ ] Run focused tests and commit with `feat: process direct IM messages durably`.

### Task 6: Idempotent Approval and Safe Target Execution

**Files:**
- Modify: `center/backend/app/services/im_commands.py`
- Modify: `center/backend/app/services/incidents.py`
- Modify: `center/backend/app/action/playbook_executor.py`
- Modify: `center/backend/app/main.py`
- Modify: `center/backend/app/ssh/executor.py`
- Test: `tests/test_center_api_database_backing.py`
- Test: `tests/test_license_and_approval.py`
- Test: `tests/test_playbooks_rules_ai.py`

**Interfaces:**
- Produces: atomic pending-only approval decision and exactly one ActionRun.
- Produces: asset-name target resolution with license, role, asset type, host key and signed-R1 checks.

- [ ] Write failing concurrency/idempotency tests for repeated approvals, wrong sender/channel/group, expired license, mismatched asset type, unknown/ambiguous hostname, changed Playbook contents and unknown SSH host key.
- [ ] Run focused tests and observe current repeated execution and development-signature weaknesses.
- [ ] Implement compare-and-set approval decisions, unique ActionRun ownership, explicit hostname/incident target resolution and execution-time capability checks.
- [ ] Replace fixed development signature acceptance with content signature verification and require confirmed SSH host fingerprints.
- [ ] Run focused tests and commit with `feat: enforce safe IM-triggered execution`.

### Task 7: Customer UI, Docker Delivery and Real Platform Acceptance

**Files:**
- Modify: `center/frontend/src/main.tsx`
- Modify: `center/frontend/src/styles.css`
- Modify: `deploy/docker-compose/docker-compose.yaml`
- Modify: `deploy/docker-compose/.env.example`
- Modify: `docs/deployment_guide.md`
- Modify: `docs/demo_delivery_guide.md`
- Modify: `tests/test_repository_artifacts.py`
- Create: `docs/audits/2026-07-15-direct-im/NOTES.md`

**Interfaces:**
- Consumes: direct channel/status/pairing/binding APIs.
- Produces: Chinese product UI and amd64 gateway image.

- [ ] Write failing repository/UI tests for platform-specific forms, masked secrets, true connection status, pairing controls, bindings, reconnect and no cloud-relay copy.
- [ ] Run `pytest tests/test_repository_artifacts.py -q` and confirm missing production UI/deployment wiring.
- [ ] Implement compact Chinese forms and status views; never show secrets after submission. Add gateway service/image, restart policy and internal token injection to Compose/package scripts.
- [ ] Run `pytest -q`, `cd center/frontend && npm run build`, and `cd center/im-gateway && pnpm test && pnpm build`.
- [ ] On LandUI, use real customer credentials for each available platform to verify authentication, inbound DM/group command, pairing, analysis, approval, real SSH Playbook and originating-conversation reply. Record unavailable credentials as not accepted, never as passed.
- [ ] Commit with `feat: deliver customer-local IM connections`.
