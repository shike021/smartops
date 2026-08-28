# SmartOps Commercial v1 Deployment Guide

## Scope

This guide covers the online Docker Compose package for SmartOps commercial v1. The customer site must be able to reach the cloud authorization service, image registry, SmartOps managed AI gateway, and IM webhook endpoints.

Commercial v1 deploys the local center, worker, PostgreSQL, Redis, Guard sidecar, and frontends. The cloud backend in this repository is included for commercial operations and demo environments; production customer sites should point `SMARTOPS_CLOUD_URL` to the managed cloud authorization endpoint.

## Prerequisites

- Docker Engine with Docker Compose v2.
- Outbound network access for image pulls, cloud license activation, managed AI analysis, and IM webhooks.
- A valid SmartOps license key.
- SSH credentials for Linux/Nginx/Caddy assets.

## Install

1. Extract `smartops-commercial-v1-online-*.tar.gz`.
2. Copy `deploy/docker-compose/.env.example` to `deploy/docker-compose/.env`.
3. Edit `.env` and set:
   - `SMARTOPS_CLOUD_URL`
   - `SMARTOPS_LICENSE_KEY`
   - `SMARTOPS_PUBLIC_BASE_URL`
   - Cloud deployments only: `SMARTOPS_CLOUD_AI_ENDPOINT`, `SMARTOPS_CLOUD_AI_API_KEY`, `SMARTOPS_CLOUD_AI_MODEL`
4. Run `scripts/install.sh`. The script starts dependencies, applies migrations, and only then starts all services.
5. Open the center frontend at `http://localhost:3000` unless ports were changed.

## 自动巡检生产配置

自动巡检由 `center-backend` 创建运行、`center-scheduler` 投递计划任务、`center-worker` 消费并执行 SSH 采集。三项服务必须使用完全相同的 `REDIS_URL`，默认值为 `redis://redis:6379/0`。不要把 API、调度器和 Worker 指向不同 Redis 实例或数据库编号，否则页面会出现长期停留在`排队中`的运行。

在 `deploy/docker-compose/.env` 中确认：

```bash
REDIS_URL=redis://redis:6379/0
SMARTOPS_RAW_LOG_ROOT=/var/lib/smartops/raw-logs
SMARTOPS_RAW_LOG_RETENTION_DAYS=30
```

原始 gzip 日志保存在 Docker 命名卷 `center-raw-logs` 中，只有 `center-worker` 挂载该卷；Backend 和 Scheduler 不应读取或写入客户原始日志。默认原始日志保留策略为 30 天，结构化事件、事件闭环和审计记录不随原始日志一起删除。调整保留天数后应重建 Worker 容器使环境变量生效，并结合磁盘容量与客户数据策略确认取值。

Compose 为 PostgreSQL、Redis、Cloud Backend、Center Backend、Worker、Agent Runtime、隔离的 `center-codex-runtime`、`center-agent-actions` 和 Scheduler 配置健康检查，并使用 `restart: unless-stopped`。`center-codex-runtime` 使用固定 Codex 版本，不挂载数据库、资产凭据和原始日志，只加入内部网络；Responses 请求先由 Center 校验持久化许可证，再转发 Cloud。`center-agent-actions` 只消费 `agent-actions` 队列，用于执行已审批的写操作。服务之间通过 `service_healthy` 等待依赖就绪；Worker、Agent Runtime、Action Worker 和 Scheduler 的健康检查同时验证数据库与 Redis 连通性，不依赖额外端口。部署后检查：

```bash
docker compose --env-file deploy/docker-compose/.env -f deploy/docker-compose/docker-compose.yaml ps
docker compose --env-file deploy/docker-compose/.env -f deploy/docker-compose/docker-compose.yaml logs --tail=100 center-scheduler center-worker center-agent-runtime center-codex-runtime center-agent-actions
```

## 自动巡检计划与运行历史

在本地中心打开`采集任务`并新建任务。运行方式支持：

- `手动运行`：保存为 `manual`，不生成下一次运行时间。
- `常用计划`：选择每 5 分钟、每小时、每天或工作日计划。
- `自定义 Cron`：填写标准五段 Cron（分、时、日、月、周），例如 `*/15 * * * *`。

计划时区默认 `Asia/Shanghai`，也可选择其他 IANA 时区。启用计划后页面展示`下一次运行`；停用计划后不再调度，仍可点击`立即运行`进入同一 Redis/Worker 队列。

`运行历史`按最近开始时间优先展示 `queued`、`running`、`success`、`partial_failure`、`failed`、`cancelled` 状态；同一开始时间按运行 ID 稳定排序。存在排队或运行中的记录时页面每 5 秒更新，进入终态或离开页面后停止。`partial_failure` 表示至少一个资产成功且至少一个资产失败；打开`失败详情`可查看统一中文状态说明和资产总数、成功数、失败数。底层英文异常与技术错误摘要不直接向客户展示，后续仅可在有权限的审计细节中提供。

## 自动巡检升级迁移

升级时保留现有 `.env`、PostgreSQL 数据卷和 `center-raw-logs`。使用新版本发布包执行：

```bash
scripts/install.sh
```

安装脚本同时支持全新安装和升级：它会先停止 `center-worker`、`center-scheduler` 与 `center-agent-runtime`，启动 PostgreSQL、Redis 和 Cloud Backend，调用 `scripts/migrate.sh --no-restart` 完成中心库、云端库和历史密文迁移，最后才构建或启动全服务。每次 PostgreSQL 升级前会在 `SMARTOPS_MIGRATION_BACKUP_DIR`（默认项目目录下 `backups/`）创建带时间戳的 `pg_dump`；备份或迁移失败时会 fail-closed，三项消费者保持停止。不要手动启动这些消费者，先修复命令输出中的数据库、Redis、镜像或配置问题，再重新执行 `scripts/install.sh`。仅需独立迁移数据库时可运行 `scripts/migrate.sh center`、`scripts/migrate.sh cloud` 或 `scripts/migrate.sh all`，该脚本同样先暂停消费者，并仅在全部迁移成功后恢复服务。

首次安装会在 `deploy/docker-compose/.env` 生成随机初始密码。客户本地中心只提供`系统管理员`和`运维人员`两种身份；云授权后台只提供一个 SmartOps 内部管理员身份。使用以下命令在部署机本地查看首次登录配置：

```bash
grep -E '^SMARTOPS_(CENTER_ADMIN|CENTER_OPERATOR|CLOUD_ADMIN)_(USERNAME|PASSWORD)=' deploy/docker-compose/.env
```

从旧版本升级时，原 `audit` 账号会保留用户名和密码，并自动迁移为`运维人员`身份。

公网使用时必须配置 HTTPS，并设置 `SMARTOPS_SECURE_COOKIES=1`。禁止在生产环境设置 `SMARTOPS_AUTH_DISABLED=1`。

## First Smoke Test

1. Activate or verify license status in the center API.
2. Create an SSH credential.
3. Create a Linux, Nginx, or Caddy asset and bind the credential.
4. Run `POST /api/assets/{id}/test-ssh`.
5. Create and run an Nginx or Caddy collection job.
6. Analyze an incident with the SmartOps managed AI service.
7. Create an R1 Playbook approval and approve through console or public token.
8. Confirm the action run audit includes command, stdout, stderr, and exit code.

## 中文后台与首次验收

SmartOps v1 的本地中心后台和云授权后台默认使用简体中文，不提供语言切换。客户与系统集成商验收时，应优先打开两个后台确认以下页面：

1. 本地中心：`总览` 展示授权状态、资产用量、采集健康度、未处理事件、待审批、执行成功率。
2. 本地中心：`运维闭环` 展示采集、检测、AI 分析、待审批、已执行、已验证、审计。
3. 云授权后台：`总览` 展示许可证、安装实例、活跃心跳、资产额度、中心版本、最近云端审计。
4. 审批通知、执行记录、周健康报告应使用中文文案；技术字段和 API 字段名仍保持英文。

接口验收建议：

1. `GET /api/dashboard` 应返回本地中心 dashboard 聚合数据。
2. `GET /api/cloud/dashboard` 应返回云端授权 dashboard 聚合数据。
3. `GET /api/action-runs` 的执行记录应包含 `verification_result`，用于展示配置检测、服务重载、服务状态等验证结果。

## 首次使用烟测流程

交付给客户前，系统集成商应在本地中心完成一次从空系统到闭环记录的烟测。建议按后台里的`首次使用向导`逐项检查：

1. 打开`总览`，确认`首次使用向导`可见，并查看完成度。
2. 打开`许可证`或点击向导中的`激活许可证`，确认授权状态为`有效`。
3. 打开`AI 服务`，确认托管 AI 服务状态；点击`测试连接`，查看云端网关授权通道检查结果。客户浏览器、本地中心页面和安装脚本不展示供应商凭据。
4. 打开`消息接入`，新增飞书、钉钉或企业微信通道；粘贴群机器人 Webhook 地址，开启签名校验时填写`签名密钥`，保存后点击`发送测试`。
5. 打开`资产凭据`，先`新增凭据`，再`新增资产`并绑定凭据。
6. 在资产列表点击`测试 SSH`，确认返回成功；失败时按中文提示检查网络、端口、用户名和密钥。
7. 打开`采集任务`，点击`新建采集任务`，选择 Nginx 或 Caddy 模板；保存后点击`运行采集`/`立即运行`。
8. 打开`事件分析`，对采集产生的事件点击`AI 分析`，查看摘要、证据和推荐 Playbook。
9. 在事件列表点击`发起审批`，选择`控制台审批`或已配置的 IM 通道；确认默认 R1 Playbook 为 Nginx/Caddy reload 类动作；提交后进入`审批执行`。
10. 在`审批执行`中点击`批准`完成批准执行，查看执行输出、退出码和`验证结果`。
11. 回到`总览`，确认`最近闭环记录`展示事件、`AI 摘要`、审批状态、`Playbook`、执行状态和验证状态。
12. 打开`报告`，点击`生成周报`，确认周报内容为中文并反映资产、事件、采集和执行情况。

云授权后台的烟测重点：

1. 打开`许可证`，创建一条测试许可证，并复制许可证 ID 或许可证详情。
2. 打开`发布包`，复制安装命令；命令应包含 `smartops-commercial-v1-online-*.tar.gz`、`SMARTOPS_CLOUD_URL`、`SMARTOPS_LICENSE_KEY`、`scripts/install.sh` 和 `scripts/migrate.sh`。
3. 打开`安装实例`和`云端审计`，确认激活、心跳、许可证创建等记录可见。

## Data Boundaries

Raw customer logs stay in the local center unless the customer enables SmartOps managed AI analysis for a specific incident. SmartOps managed AI uses an installation-scoped authorized channel to `POST /api/cloud/ai/analyze`; provider credentials stay in the SmartOps cloud authorization backend or AI gateway and are never shown in the customer browser, local center, or install script. AI calls follow the configured data policy; the default is `controlled_raw`. Customers that require all log evidence to remain local should use a customer-owned model endpoint or a privately deployed SmartOps AI gateway.

## 托管 AI 凭据与重启行为

演示或生产环境使用真实大模型 API 时，应只在 SmartOps 云授权后台或云端 AI 网关运行环境中配置供应商凭据：

- `SMARTOPS_CLOUD_AI_ENDPOINT`
- `SMARTOPS_CLOUD_AI_API_KEY`
- `SMARTOPS_CLOUD_AI_MODEL`

客户本地中心不配置供应商 API Key。本地中心激活许可证后，会把云端返回的安装级授权令牌加密保存到本地数据库的 `license_status.encrypted_license_token`。中心服务重启时会从本地数据库恢复许可证状态和安装令牌，不需要每次重启都重新向云端注册或重新激活。只有首次激活许可证、许可证变更、令牌丢失或本地数据库被清空时，才需要重新执行激活流程。

云端服务重启时，真实模型 API Key 由云端部署环境重新注入；这属于云端运维配置，不向客户本地中心、浏览器、安装脚本或审计响应暴露。

本地中心首次安装时会生成 `SMARTOPS_CENTER_ENCRYPTION_KEY`，使用 AES-256-GCM 加密 SSH 凭据、IM Webhook、签名密钥和安装令牌。升级时必须保留原 `.env`；`scripts/migrate.sh` 会把历史 `enc:v1` 数据迁移为带认证的 `enc:v2` 密文。

独立的 `center-scheduler` 服务默认每 900 秒向云端发送一次认证心跳。心跳使用本地加密保存的安装令牌，不会重新注册或重新激活；云端会校验令牌与目标安装实例是否一致。

## IM 交互入口

SmartOps 当前支持飞书、钉钉、企业微信群机器人的出站通知、测试消息和审批链接。中心端已经具备标准化指令处理器，但三平台事件订阅、回调验签、消息解密和群内回复 Adapter 将在下一产品批次交付。

目标双向交互架构：

```text
飞书/钉钉/企业微信 -> SmartOps 云端中继 -> 本地中心
```

本地中心标准化入口为 `POST /api/im/commands`。当前该入口用于 Adapter 开发和受控测试，不应直接暴露给公网；后续云端中继负责适配三平台回调并进行身份和签名校验。

推荐演示流程如下：

1. 客户在对应 IM 群中添加`自定义机器人`或`群机器人`。
2. 复制机器人 Webhook 地址。
3. 如果机器人开启安全签名，复制签名密钥；企业微信通常只需要 Webhook 地址。
4. 打开 SmartOps 本地中心的`IM 交互接入`页面，选择`飞书`、`钉钉`或`企业微信`。
5. 填写`Webhook 地址`和可选`签名密钥`，保存。
6. 点击`发送测试`，确认群内收到 SmartOps 测试消息。
7. 发起审批时，在`审批通道`选择对应 IM 通道；SmartOps 会把审批链接推送到客户自己的群机器人。

当前 v1 演示支持以下指令：

- `查看异常`：返回最近未处理异常。
- `分析 inc_xxx`：对指定事件发起 AI 分析并返回中文摘要。
- `给出修改建议 inc_xxx`：返回指定事件的 AI 修改建议。
- `执行 nginx_config_test inc_xxx`：为指定事件创建 Nginx 配置检测审批。
- `批准 apr_xxx`：批准等待中的审批单。
- `拒绝 apr_xxx`：拒绝等待中的审批单。

执行类指令必须走 R1 Playbook + 人工审批，不允许 IM 消息直接触发高风险动作。审批、执行、验证和审计仍由本地中心闭环记录，便于演示“采集 -> 检测 -> AI 分析 -> 审批 -> 执行 -> 验证 -> 审计”。

Webhook 地址和签名密钥只保存在本地中心数据库中，接口返回和前端列表只展示通道 ID、接入方式、启用状态和是否已配置签名密钥，不回显敏感内容。

## Caddy Defaults

- Service name: `caddy`
- Config path: `/etc/caddy/Caddyfile`
- Log inputs: `journalctl -u caddy`, `/var/log/caddy/access.log`, and `/var/log/caddy/error.log`
