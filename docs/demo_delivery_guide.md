# SmartOps 第一版 Demo 交付部署说明

本文面向第一版 demo 接收方，假设交付物包含两个 tar 文件：

- `smartops-commercial-v1-online-*.tar.gz`：SmartOps 部署脚本、Compose 配置、规则、Playbook 和文档。
- `smartops-docker-images-*.tar.gz`：已构建好的 Docker 镜像包。

## 目标机器要求

- Linux 服务器，建议 4 vCPU / 8 GB 内存 / 40 GB 磁盘。
- 已安装 Docker Engine 和 Docker Compose v2。
- 服务器可以访问 SmartOps 云授权后台，且可以访问飞书、钉钉或企业微信机器人 Webhook。
- 端口默认使用：
  - `3000`：SmartOps 本地中心
  - `3001`：SmartOps 云授权后台

PostgreSQL、Redis 和后端 API 默认只在 Compose 内部网络开放，客户不需要在安全组中开放数据库、中间件或 `8000/8001`。

## 文件放置

把两个 tar 文件放到同一个目录，例如：

```bash
mkdir -p /opt/smartops-demo
cd /opt/smartops-demo
```

目录中应能看到：

```text
smartops-commercial-v1-online-*.tar.gz
smartops-docker-images-*.tar.gz
```

## 导入镜像

先导入 Docker 镜像：

```bash
docker load -i smartops-docker-images-*.tar.gz
```

导入后检查镜像：

```bash
docker images | grep smartops-
```

至少应看到：

- `smartops-center-backend`
- `smartops-center-worker`
- `smartops-center-backend` 镜像还会启动 `center-agent-actions` 写操作消费者
- `smartops-center-scheduler`
- `smartops-center-frontend`
- `smartops-cloud-backend`
- `smartops-cloud-frontend`
- `smartops-guard`

## 解压部署包

```bash
tar -xzf smartops-commercial-v1-online-*.tar.gz
cd smartops-commercial-v1
```

复制环境变量模板：

```bash
cp deploy/docker-compose/.env.example deploy/docker-compose/.env
```

编辑 `deploy/docker-compose/.env`，最少确认以下配置：

```bash
SMARTOPS_CLOUD_URL=http://服务器IP:3001
SMARTOPS_LICENSE_KEY=演示许可证
SMARTOPS_PUBLIC_BASE_URL=http://服务器IP:3000
SMARTOPS_CENTER_VERSION=demo-v1
SMARTOPS_INSTALL_MODE=images
REDIS_URL=redis://redis:6379/0
SMARTOPS_RAW_LOG_RETENTION_DAYS=30
```

`scripts/install.sh` 会在首次安装时生成持久本地加密密钥，以及本地中心系统管理员、运维人员、云端内部管理员的随机初始密码，并以 `600` 权限写入 `.env`。不要删除或重新生成加密密钥，否则历史 SSH 凭据、IM Webhook 和安装令牌无法解密。

首次登录账号默认如下，密码从部署机本地 `.env` 查看，不会打印到客户页面：

```bash
grep -E '^SMARTOPS_(CENTER_ADMIN|CENTER_OPERATOR|CLOUD_ADMIN)_(USERNAME|PASSWORD)=' deploy/docker-compose/.env
```

- 本地中心`系统管理员`：默认用户名 `admin`，可查看并执行全部运维操作。
- 本地中心`运维人员`：默认用户名 `operator`，负责资产、巡检、事件分析和发起审批，不能管理用户或批准敏感操作。
- 云授权后台`内部管理员`：默认用户名 `cloud-admin`，只供 SmartOps 产品内部使用，不交付给客户。

如果该 Demo 同时承载 SmartOps 云授权后台，并需要接入真实大模型，在云端 `.env` 中配置：

```bash
SMARTOPS_CLOUD_AI_ENDPOINT=https://模型服务地址/v1
SMARTOPS_CLOUD_AI_API_KEY=供应商APIKey
SMARTOPS_CLOUD_AI_MODEL=模型名称
SMARTOPS_ALLOW_BUILTIN_AI_FALLBACK=0
```

客户本地中心不配置大模型 API Key。只有明确的纯演示环境才可将 `SMARTOPS_ALLOW_BUILTIN_AI_FALLBACK` 设为 `1`。

## 启动服务

执行安装脚本：

```bash
scripts/install.sh
```

`scripts/install.sh` 会先启动 PostgreSQL、Redis 和 Cloud Backend，执行 `scripts/migrate.sh --no-restart`，迁移成功后再启动全部服务；无需在首次安装后重复执行迁移脚本。

检查容器：

```bash
docker compose -f deploy/docker-compose/docker-compose.yaml ps
```

## 访问入口

浏览器打开：

- SmartOps 本地中心：`http://服务器IP:3000`
- SmartOps 云授权后台：`http://服务器IP:3001`

如果访问不到，先检查云服务器安全组、防火墙和端口映射。

## Demo 演示流程

建议按以下顺序演示：

1. 打开云授权后台 `http://服务器IP:3001`，查看`总览`、`许可证`、`安装实例`和`云端审计`。
2. 打开本地中心 `http://服务器IP:3000`，查看`总览`中的授权状态、资产额度、采集健康度、事件、审批和执行成功率。
3. 在`许可证`页面激活或确认许可证有效。
4. 在`AI 服务`页面确认托管 AI 状态，客户页面不展示任何供应商 API Key。
5. 在`资产凭据`中新增凭据和资产，并执行`测试 SSH`。
6. 在`采集任务`中新建并运行 Nginx 或 Caddy 采集。
7. 在`事件分析`中对异常点击`AI 分析`，查看中文摘要和推荐 Playbook。
8. 在`审批执行`中发起 R1 Playbook 审批，批准后查看执行输出、退出码和验证结果。
9. 回到`总览`查看`最近闭环记录`，确认“采集 -> 检测 -> AI 分析 -> 审批 -> 执行 -> 验证 -> 审计”链路可见。
10. 在`报告`中生成周报，确认报告文案为中文。

### 自动巡检演示

1. 在`采集任务`新建任务，先选择`手动运行`并点击`立即运行`，确认`运行历史`出现 `queued`，随后变为 `running` 和终态。
2. 新建或调整一条计划，选择常用计划，或填写标准五段 Cron，例如 `*/5 * * * *`；时区使用 `Asia/Shanghai`。
3. 确认任务行展示`下一次运行`，使用启停开关验证停用后下一次运行时间清空、重新启用后重新计算。
4. 对真实 Linux、Nginx 或 Caddy SSH 资产执行一次巡检，成功结果应为 `success`；混合成功与失败资产时应为 `partial_failure`。
5. 打开`失败详情`，确认可见统一中文状态说明、资产总数、成功数和失败数，且不出现英文异常、技术错误摘要、SSH 密码、私钥或原始日志全文。
6. 在部署机确认命名卷 `center-raw-logs` 存在，并确认只有 `center-worker` 挂载该卷。默认保留策略由 `SMARTOPS_RAW_LOG_RETENTION_DAYS=30` 配置。

自动巡检依赖 Backend、Scheduler 和 Worker 使用同一 `REDIS_URL`。独立 `center-agent-runtime` 使用 `agent-runtime` 专用队列，`center-agent-actions` 使用 `agent-actions` 专用队列执行已审批写操作。Compose 使用 `service_healthy` 等待 PostgreSQL、Redis 与 Cloud Backend，各 Worker 的健康检查会实际连接数据库和 Redis，且不开放额外端口。查看运行状态：

```bash
docker compose --env-file deploy/docker-compose/.env -f deploy/docker-compose/docker-compose.yaml ps
docker compose --env-file deploy/docker-compose/.env -f deploy/docker-compose/docker-compose.yaml logs --tail=100 center-scheduler center-worker center-agent-runtime center-agent-actions
```

升级镜像或数据库结构时保留现有 `.env` 与数据卷，再执行新版 `scripts/install.sh`。脚本会先暂停 Worker、Scheduler 和 Agent Runtime，启动依赖并调用 `scripts/migrate.sh --no-restart`；备份和迁移成功后才启动全服务，避免迁移期间产生新的巡检或 Agent 任务。备份或迁移失败时流程 fail-closed，三项消费者保持停止，修复原因后重新执行安装脚本，不要绕过失败手工启动消费者。

## IM 交互接入演示

在本地中心打开`消息接入`：

1. 新增飞书、钉钉或企业微信通道。
2. 填写群机器人 Webhook 地址。
3. 如开启签名校验，填写签名密钥。
4. 点击`发送测试`，确认群里收到消息。

当前版本已支持群机器人通知和测试消息。以下标准化指令已在中心服务中实现，供下一阶段飞书、钉钉、企业微信事件回调 Adapter 调用：

- `查看异常`
- `分析 inc_xxx`
- `给出修改建议 inc_xxx`
- `执行 nginx_config_test inc_xxx`
- `批准 apr_xxx`
- `拒绝 apr_xxx`

安全边界：`执行 nginx_config_test inc_xxx` 只会创建审批，不会直接执行命令；只有 `批准 apr_xxx` 后才会按 R1 Playbook 触发执行，并写入验证与审计。

当前交付包尚未包含三平台事件订阅、回调验签和群内直接回复，因此不要把“群内直接对话”作为本批次验收项；现阶段验收群机器人异常通知、审批链接和执行结果通知。

## 常用运维命令

查看日志：

```bash
docker compose -f deploy/docker-compose/docker-compose.yaml logs -f center-backend
docker compose -f deploy/docker-compose/docker-compose.yaml logs -f cloud-backend
```

重启：

```bash
docker compose -f deploy/docker-compose/docker-compose.yaml up -d
```

停止：

```bash
docker compose -f deploy/docker-compose/docker-compose.yaml down
```

卸载：

```bash
scripts/uninstall.sh
```

## 交付检查清单

- `docker load -i smartops-docker-images-*.tar.gz` 成功。
- `scripts/install.sh` 成功。
- `scripts/migrate.sh` 成功。
- `http://服务器IP:3000` 可访问。
- `http://服务器IP:3001` 可访问。
- 本地中心和云授权后台均为中文界面。
- `GET /api/dashboard` 返回中心端 dashboard 数据。
- `GET /api/cloud/dashboard` 返回云端 dashboard 数据。
- 能完成至少一次事件分析、审批、执行和验证结果查看。
- 自动巡检可使用手动、预设和自定义五段 Cron，并在运行历史查看终态或失败详情。
- Backend、Scheduler、Worker 使用同一 `REDIS_URL`，原始日志只写入 Worker 挂载的 `center-raw-logs`。
- 云授权后台能在 15 分钟内看到安装实例自动心跳；测试环境可把 `SMARTOPS_HEARTBEAT_INTERVAL_SECONDS` 临时调小，但不得低于 60 秒。
