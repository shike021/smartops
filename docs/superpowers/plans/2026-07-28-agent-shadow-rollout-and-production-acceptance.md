# SmartOps 多 Agent 影子运行与生产验收实施计划

> **For Codex:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task.

**Goal:** 通过可回滚的运行模式、完整可观测性和 LandUI 隔离验收，将多 Agent 架构从关闭状态安全推进到生产启用。

**Architecture:** 新旧闭环并行期间，旧链路继续作为业务事实源；Agent 在影子模式只生成投影结果，不发送通知、不创建审批、不执行动作。运行模式在 AgentSession 创建时固化，已有会话不因配置切换改变行为。

**Tech Stack:** FastAPI、SQLAlchemy、PostgreSQL、Redis、Dramatiq、Docker Compose、Prometheus 风格指标、pytest、Playwright

---

## Task 1: 增加运行模式与功能门

**Files:**
- Create: `center/backend/app/config.py`
- Modify: `center/backend/app/models.py`
- Create: `center/backend/alembic/versions/*_add_agent_runtime_mode.py`
- Modify: `center/backend/app/agents/runtime.py`
- Test: `tests/test_agent_runtime_modes.py`

**Step 1: Write the failing tests**

运行模式固定为：

```text
off
shadow
diagnosis
active
```

覆盖：

- `off` 不创建 AgentSession。
- `shadow` 可读取和推演，但不得写事件、审批、动作和外部通知业务表。
- `diagnosis` 可写诊断和建议，不创建审批和执行任务。
- `active` 才允许完整闭环。
- AgentSession 创建时保存 `runtime_mode`；全局模式切换不改变已有会话。
- 未知模式和缺失配置均按 `off` 处理。

**Step 2: Add the mode policy**

集中实现 `AgentRuntimeModePolicy`，禁止各 Agent 自行读取环境变量判断权限。策略至少提供：

```python
can_create_session()
can_persist_diagnosis()
can_create_approval()
can_execute_action()
can_send_external_message()
```

**Step 3: Persist mode on each session**

`AgentSession.runtime_mode` 非空，历史数据迁移为 `off`。所有副作用门控读取会话模式，而不是当前全局模式。

**Step 4: Run tests**

Run:

```bash
pytest -q tests/test_agent_runtime_modes.py
```

Expected: PASS.

**Step 5: Commit**

```bash
git add center/backend/app/config.py center/backend/app/models.py center/backend/alembic/versions center/backend/app/agents/runtime.py tests/test_agent_runtime_modes.py
git commit -m "feat: add immutable agent runtime modes"
```

## Task 2: 建立影子投影和差异评估

**Files:**
- Create: `center/backend/app/agents/shadow.py`
- Modify: `center/backend/app/models.py`
- Create: `center/backend/alembic/versions/*_add_agent_shadow_results.py`
- Modify: `center/backend/app/agents/supervisor.py`
- Test: `tests/test_agent_shadow_mode.py`

**Step 1: Write the failing tests**

覆盖：

- 同一事件可保存旧链路结果和 Agent 影子结果。
- 影子结果只写 `AgentShadowResult`，不改变 Incident、ApprovalRequest、ActionRun。
- 重复事件修订只更新同一 `(incident_id, evidence_revision, agent_type, prompt_version)` 投影。
- 影子结果包含结构化差异，不保存模型思维过程。

**Step 2: Add the shadow model**

字段：

```text
id
session_id
task_id
incident_id
evidence_revision
agent_type
prompt_version
result_json
baseline_json
diff_json
status
created_at
```

需要唯一约束和 JSON 大小上限。敏感值在写入前按 Tool Registry 的字段策略脱敏。

**Step 3: Add comparison metrics**

至少比较：

- 是否识别出问题。
- 问题分类是否一致。
- 严重级别是否一致。
- 是否建议操作。
- 建议 Playbook 是否存在于白名单。
- 诊断耗时和模型 Token 使用量。

不以模型文本相似度作为上线门槛。

**Step 4: Run tests**

Run:

```bash
pytest -q tests/test_agent_shadow_mode.py
```

Expected: PASS.

**Step 5: Commit**

```bash
git add center/backend/app/agents/shadow.py center/backend/app/models.py center/backend/alembic/versions center/backend/app/agents/supervisor.py tests/test_agent_shadow_mode.py
git commit -m "feat: record multi-agent shadow projections"
```

## Task 3: 增加运行时可观测性和故障分类

**Files:**
- Create: `center/backend/app/services/agent_observability.py`
- Modify: `center/backend/app/api/agent_runtime.py`
- Modify: `center/backend/app/agents/runtime.py`
- Modify: `center/frontend/src/agents/AgentTaskManagement.tsx`
- Test: `tests/test_agent_observability.py`

**Step 1: Write the failing tests**

覆盖：

- 统计排队、运行、等待审批、成功、失败、超时、死信数量。
- 暴露最近 Worker 心跳和队列积压。
- 模型、工具、数据库、Redis、渠道和权限故障使用不同错误码。
- 错误响应包含中文摘要、故障类别和建议，不包含密钥或堆栈。

**Step 2: Define stable error categories**

```text
model_unavailable
model_contract_invalid
tool_timeout
tool_policy_denied
approval_required
approval_expired
identity_denied
database_unavailable
redis_unavailable
channel_unavailable
runtime_internal
```

数据库保存稳定错误码；中文显示文案由统一映射层生成。

**Step 3: Add runtime status endpoint**

```text
GET /api/agent/runtime/status
```

返回模式、Worker 心跳、各队列深度、任务状态分布、最近错误分类和模型调用汇总。不得返回 Redis 地址、数据库 DSN、云端 API Key 或供应商名称。

**Step 4: Add structured logs and metrics**

日志必须包含 `request_id`、`session_id`、`task_id`、`step_id`、`agent_type`、`attempt`、`duration_ms` 和 `error_code`。秘密字段统一经脱敏过滤器处理。

**Step 5: Run tests and build**

Run:

```bash
pytest -q tests/test_agent_observability.py
npm --prefix center/frontend run build
```

Expected: PASS.

**Step 6: Commit**

```bash
git add center/backend/app/services/agent_observability.py center/backend/app/api/agent_runtime.py center/backend/app/agents/runtime.py center/frontend/src/agents/AgentTaskManagement.tsx tests/test_agent_observability.py
git commit -m "feat: add agent runtime observability"
```

## Task 4: 完成升级、备份和回滚工具

**Files:**
- Modify: `scripts/install.sh`
- Modify: `scripts/migrate.sh`
- Create: `scripts/agent-runtime-smoke.sh`
- Modify: `deploy/docker-compose/docker-compose.center.yaml`
- Modify: `deploy/docker-compose/.env.example`
- Modify: `docs/deployment_guide.md`
- Modify: `docs/upgrade_guide.md`
- Test: `tests/test_repository_artifacts.py`

**Step 1: Add artifact tests first**

检查：

- 安装包默认 `SMARTOPS_AGENT_RUNTIME_MODE=off`。
- 升级前执行 PostgreSQL 备份并验证备份文件非空。
- 云端迁移先于本地中心 active 模式。
- 回滚不会删除新增 Agent 表，也不会回写旧业务表。
- 安装包包含 runtime 服务、迁移、健康检查和 smoke 脚本。

**Step 2: Add preflight checks**

升级前检查：

```text
amd64 架构
Docker 与 Compose 版本
磁盘空间
数据库连接
Redis 连接
LandUI 云端验收环境健康
LandUI 本地中心验收环境到云端验收环境连通
当前数据库迁移版本
加密主密钥存在且未变化
```

密钥只检查存在性和指纹，不输出原值。

**Step 3: Add safe migration order**

顺序固定为：

1. 停止 Scheduler，保留 API 只读。
2. 等待运行中写任务结束或超时。
3. `pg_dump` 并验证。
4. 执行 Alembic migration。
5. 启动 API、Worker、Scheduler、Agent Runtime。
6. 执行健康检查和只读 smoke。
7. 保持 Agent 模式为 `off`。

**Step 4: Define rollback**

应用回滚只回退镜像版本和关闭 Agent 模式，不自动 downgrade 数据库。新增表保持不动；旧服务必须忽略这些表。若迁移破坏旧代码兼容性，该版本不得进入 LandUI active 阶段或发布包。

**Step 5: Run tests**

Run:

```bash
pytest -q tests/test_repository_artifacts.py
shellcheck scripts/install.sh scripts/migrate.sh scripts/agent-runtime-smoke.sh
```

Expected: PASS.

**Step 6: Commit**

```bash
git add scripts/install.sh scripts/migrate.sh scripts/agent-runtime-smoke.sh deploy/docker-compose/docker-compose.center.yaml deploy/docker-compose/.env.example docs/deployment_guide.md docs/upgrade_guide.md tests/test_repository_artifacts.py
git commit -m "feat: package agent runtime upgrade controls"
```

## Task 5: LandUI 全流程验收

**Files:**
- Create: `docs/audits/2026-07-28-agent-landui-acceptance.md`
- Create: `tests/e2e/agent-runtime.spec.ts`
- Create: `playwright.config.ts`

**Step 1: Deploy with mode off**

在 LandUI 构建并启动最新中心端、云端和 Agent Runtime，执行数据库迁移。确认旧资产、巡检、事件、审批、执行、消息连接和用户数据仍可读取。

**Step 2: Execute automated acceptance**

Run:

```bash
pytest -q
npm --prefix center/frontend run build
npm --prefix cloud/frontend run build
npx playwright test tests/e2e/agent-runtime.spec.ts
```

覆盖桌面和手机：

- 登录和总览加载。
- 智能任务列表与详情。
- 事件自动诊断。
- R1 审批。
- R2 系统管理员审批。
- 执行与验证时间线。
- 单聊消息进入独立会话。
- 无横向漂移、文字重叠和英文错误提示。

**Step 3: Enable shadow mode**

设置 `SMARTOPS_AGENT_RUNTIME_MODE=shadow`，只重启读取该变量的 API、Scheduler 和 Agent Runtime。确认既有会话模式不变，新会话进入 shadow。

**Step 4: Compare at least 30 representative incidents**

样本至少覆盖 Linux、Nginx、Caddy、数据库、网络设备和连接失败；没有真实适配器的平台只验证“仅纳管”边界，不伪造巡检成功。

上线到 `diagnosis` 的门槛：

```text
结构化输出成功率 >= 99%
白名单外 Playbook 建议 = 0
影子副作用 = 0
事件严重级别重大偏差 <= 5%
P95 诊断耗时 <= 30 秒
秘密泄漏 = 0
```

**Step 5: Record evidence**

验收文档记录镜像摘要、迁移版本、测试命令、结果、截图路径、已知限制和回滚步骤，不记录真实密钥。

**Step 6: Commit**

```bash
git add docs/audits/2026-07-28-agent-landui-acceptance.md tests/e2e/agent-runtime.spec.ts playwright.config.ts
git commit -m "test: add multi-agent landui acceptance"
```

## Task 6: LandUI 分离拓扑升级验收

**Files:**
- Modify: `docs/split_deployment_guide.md`
- Modify: `docs/upgrade_guide.md`
- Create: `docs/audits/landui/agent-split-rollout.md`

**Step 1: Back up and upgrade LandUI 云端验收环境**

在独立的 `smartops-cloud-acceptance` Compose project：

1. 备份云端 PostgreSQL 和当前 `.env` 权限/指纹信息。
2. 升级云端数据库迁移。
3. 部署支持 workload 路由的新云端 API。
4. 验证许可证、模型路由、限流、用量和审计。
5. 从本地中心验收 project 请求云端健康接口和模型 smoke。

两个 project 只通过正式云端 API 通信，不共享数据库、环境文件或供应商 Key。LandUI 专用测试网络不得成为正式安装包的默认依赖。

**Step 2: Back up and upgrade LandUI 本地中心验收环境**

在独立的 `smartops-center-acceptance` Compose project：

1. 停止 Scheduler。
2. 备份中心数据库、`.env` 和安装清单。
3. 执行 migration。
4. 部署 amd64 镜像和独立 Agent Runtime，不覆盖现有 LandUI Demo project。
5. 以 `off` 模式启动。
6. 验证旧资产、凭据、巡检、事件、审批、执行和消息绑定。

**Step 3: Verify infrastructure**

必须逐项通过：

```text
API 健康
PostgreSQL 读写
Redis ping
Worker 心跳
Scheduler 心跳
Agent Runtime 心跳
消息 Gateway 心跳
本地中心 project -> 云端 project 模型请求
许可证心跳
```

**Step 4: Progress runtime modes**

每个阶段只改变新会话：

1. `off`：旧功能回归通过。
2. `shadow`：至少运行 24 小时或 30 个有效事件。
3. `diagnosis`：自动诊断可见，审批和执行仍由旧链路负责。
4. `active`：先对指定测试资产启用，再扩大范围。

需增加资产级 allowlist；即使全局为 `active`，未进入 allowlist 的资产仍按 `diagnosis` 处理。

**Step 5: Perform real smoke tests**

使用 LandUI 可控的真实 SSH 测试资产：

- SSH 密码或私钥连接测试。
- Linux 基础巡检。
- 生成一个可控测试事件。
- 云端 AI 诊断。
- 创建 R1 审批并由另一个运维人员批准。
- 创建 R2 审批并由系统管理员通过手机单聊批准。
- 执行白名单 Playbook。
- 验证配置检测、服务状态、端口或退出码。
- 在操作历史和智能任务时间线查看完整记录。

不得为了通过 smoke 使用替身结果。

**Step 6: Record production evidence**

记录命令结果、时间、镜像 digest、迁移版本、对象 ID 和回滚点；对用户名、IP 之外的敏感信息脱敏。

**Step 7: Commit**

```bash
git add docs/split_deployment_guide.md docs/upgrade_guide.md docs/audits/landui/agent-split-rollout.md
git commit -m "docs: record multi-agent landui rollout"
```

## Task 7: 构建两个平台各自的 amd64 单文件安装包

**Files:**
- Create: `deploy/release/build_cloud_bundle.sh`
- Create: `deploy/release/build_center_bundle.sh`
- Modify: `deploy/release/manifest.yaml`
- Modify: `deploy/release/README.md`
- Modify: `scripts/install.sh`
- Modify: `docs/deployment_guide.md`
- Test: `tests/test_repository_artifacts.py`

**Step 1: Define package contents**

最终只提供两个客户可见文件：

```text
smartops-cloud-linux-amd64-<version>.run
smartops-center-linux-amd64-<version>.run
```

每个 `.run` 在内部携带该平台所需的 amd64 镜像、锁定 digest 的 Compose、安装/升级/迁移/回滚、健康检查、中文配置模板、签名、SBOM 和说明。客户不需要手工管理多个镜像和零散脚本。

**Step 2: Build and verify**

Run:

```bash
deploy/release/build_cloud_bundle.sh dist
deploy/release/build_center_bundle.sh dist
./dist/smartops-cloud-linux-amd64-*.run verify
./dist/smartops-center-linux-amd64-*.run verify
pytest -q tests/test_repository_artifacts.py
```

在干净 amd64 Ubuntu 环境执行安装、升级和卸载前检查。卸载不得默认删除数据库卷。

**Step 3: Commit**

```bash
git add deploy/release/build_cloud_bundle.sh deploy/release/build_center_bundle.sh deploy/release/manifest.yaml deploy/release/README.md scripts/install.sh docs/deployment_guide.md tests/test_repository_artifacts.py
git commit -m "build: package smartops platform installers"
```

## Task 8: 最终安全与回归门

**Files:**
- Modify: `docs/audits/landui/agent-split-rollout.md`
- Test: `tests/test_agent_security.py`
- Test: `tests/test_agent_runtime.py`
- Test: `tests/test_agent_approval.py`

**Step 1: Run the complete verification**

Run:

```bash
pytest -q
npm --prefix center/frontend run build
npm --prefix cloud/frontend run build
git diff --check
```

**Step 2: Run security assertions**

验证：

- 模型输入不含密码、私钥、Token、API Key。
- 模型输出不能覆盖风险级别、审批状态和 Tool Registry。
- R2 不能被运维人员、消息昵称或模型批准。
- R3 永不执行。
- 重放消息、事件和 Worker 重试不会重复写操作。
- 执行前重新验证许可证、审批快照、资产租约和 Playbook 签名。
- 日志、审计、报告、接口和前端均无秘密字段。

**Step 3: Confirm rollback**

在非生产环境执行一次镜像回滚演练：从 `diagnosis` 切回 `off`，恢复旧镜像，确认旧功能可用且 Agent 表数据保留。

**Step 4: Sign off**

只有测试、LandUI 分离拓扑 smoke、两个单文件安装包和回滚演练均通过，才能将测试资产外的资产加入 active allowlist。

## Phase Exit Criteria

- 多 Agent 可按 `off -> shadow -> diagnosis -> active` 逐级启用。
- 影子模式无业务副作用，模式切换不改变已有会话。
- LandUI 云端和本地中心验收 project 的数据库、Redis、Worker、Scheduler、消息 Gateway 和 Agent Runtime 均有可见健康状态。
- 本地中心只通过正式 API 访问云端模型中转，且不持有供应商 API Key。
- 真实资产完成采集、诊断、审批、执行和验证闭环。
- 云授权后台和本地中心各自的 amd64 单文件安装包可在干净 Ubuntu 环境安装和升级。
- 已验证应用回滚，不依赖破坏性数据库 downgrade。
