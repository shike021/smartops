# SmartOps Demo v0.1.0 部署手册

## 1. 交付物

本版本面向 amd64 Ubuntu 服务器，交付两个压缩包和对应校验文件：

- `smartops-demo-v0.1.0-amd64-images.tar.gz`：SmartOps、PostgreSQL、Redis 运行镜像。
- `smartops-commercial-v1-online-*.tar.gz`：Compose 配置、安装/迁移脚本、规则、Playbook 和文档。
- `SHA256SUMS`：交付物 SHA-256 校验值。

## 2. 服务器要求

- Ubuntu 22.04 或 24.04，CPU 架构为 amd64。
- 最低 4 vCPU、8 GB 内存、40 GB 可用磁盘；演示数据较多时建议 80 GB。
- Docker Engine 24 或更高版本，Docker Compose v2 插件。
- `openssl`、`curl`、`tar`、`gzip`。
- 允许服务器访问客户 Linux/Nginx/Caddy 资产的 SSH 端口。
- 使用托管 AI、许可证心跳或消息机器人时，需要相应的出站网络访问。

不需要单独安装 Python、Node.js、PostgreSQL、Redis 或 Nginx。

检查环境：

```bash
uname -m
docker version
docker compose version
openssl version
```

`uname -m` 应输出 `x86_64`。

## 3. 校验并导入镜像

```bash
mkdir -p /opt/smartops
cd /opt/smartops
sha256sum -c SHA256SUMS
gzip -dc smartops-demo-v0.1.0-amd64-images.tar.gz | docker load
docker images --format '{{.Repository}}:{{.Tag}}' | grep -E 'smartops-|postgres:16-alpine|redis:7-alpine'
```

应至少包含以下镜像：

```text
smartops-center-backend:latest
smartops-center-worker:latest
smartops-center-scheduler:latest
smartops-center-frontend:latest
smartops-cloud-backend:latest
smartops-cloud-frontend:latest
smartops-guard:latest
postgres:16-alpine
redis:7-alpine
```

## 4. 解压部署包

```bash
tar -xzf smartops-commercial-v1-online-*.tar.gz
cd smartops-commercial-v1
cp deploy/docker-compose/.env.example deploy/docker-compose/.env
chmod 600 deploy/docker-compose/.env
```

编辑 `deploy/docker-compose/.env`。单机 Demo 建议使用：

```bash
SMARTOPS_CLOUD_URL=http://cloud-backend:8001
SMARTOPS_PUBLIC_BASE_URL=http://服务器IP:3000
SMARTOPS_CENTER_VERSION=0.1.0-demo.1
SMARTOPS_INSTALL_MODE=images
SMARTOPS_SECURE_COOKIES=0
SMARTOPS_AUTH_DISABLED=0
REDIS_URL=redis://redis:6379/0
SMARTOPS_RAW_LOG_RETENTION_DAYS=30
SMARTOPS_COLLECTION_REENQUEUE_AFTER_SECONDS=120
SMARTOPS_COLLECTION_RUNNING_LEASE_SECONDS=300
```

不要修改或删除首次安装生成的 `SMARTOPS_CENTER_ENCRYPTION_KEY`。该密钥用于加密本地 SSH 凭据、消息通道密钥和安装令牌；升级时必须保留同一份 `.env`。

## 5. 配置模型服务

供应商 API Key 只配置在云授权后台运行环境，不配置在客户本地中心：

```bash
SMARTOPS_CLOUD_AI_ENDPOINT=https://模型服务地址/v1
SMARTOPS_CLOUD_AI_API_KEY=供应商APIKey
SMARTOPS_CLOUD_AI_MODEL=模型名称
SMARTOPS_ALLOW_BUILTIN_AI_FALLBACK=0
```

修改后重建云端容器环境：

```bash
docker compose --env-file deploy/docker-compose/.env \
  -f deploy/docker-compose/docker-compose.yaml up -d --no-build cloud-backend center-backend
```

本地中心页面、接口和部署日志不会回显供应商 API Key。

## 6. 首次启动

```bash
./scripts/install.sh
```

安装脚本会自动生成本地加密密钥和三个随机初始密码，执行数据库迁移，然后启动全部服务。查看初始账号：

```bash
grep -E '^SMARTOPS_(CENTER_ADMIN|CENTER_OPERATOR|CLOUD_ADMIN)_(USERNAME|PASSWORD)=' \
  deploy/docker-compose/.env
```

- 本地中心系统管理员：默认用户名 `admin`。
- 本地中心运维人员：默认用户名 `operator`。
- 云授权后台内部管理员：默认用户名 `cloud-admin`。

如果是全新单机 Demo，首次启动可以暂不填写许可证。登录云授权后台创建许可证后，把许可证密钥写入：

```bash
SMARTOPS_LICENSE_KEY=新建的许可证密钥
```

再次执行 `./scripts/install.sh` 完成中心端激活。客户生产环境应使用 SmartOps 提供的云授权地址和许可证密钥，不部署云授权后台。

## 7. 访问地址

- 本地中心：`http://服务器IP:3000`
- 云授权后台：`http://服务器IP:3001`
- Guard 健康端口：`http://服务器IP:8010`

防火墙只需按演示范围开放 `3000`、`3001` 和可选的 `8010`。PostgreSQL、Redis、中心 API 和云端 API 默认不直接暴露到公网。

## 8. 首次验收

1. 登录云授权后台，确认许可证、安装实例和云端审计可见。
2. 登录本地中心，确认许可证状态为`有效`，AI 服务测试通过。
3. 在`资产凭据`中新增 SSH 凭据和资产。SSH 端口支持 `1-65535`，不限定为 22。
4. 点击`测试 SSH`，确认连接成功。
5. 在`采集任务`中新建 Linux、Nginx 或 Caddy 巡检，点击`立即运行`。
6. 在`运行历史`查看状态从`排队中`进入`运行中`，最终为`成功`、`部分失败`或`失败`。
7. 确认原始采集数据写入 `center-raw-logs` 命名卷，并按配置保留。
8. 在`事件分析`执行 AI 分析，在`审批执行`完成 R1 Playbook 审批、执行和验证。
9. 回到`总览`确认“采集、检测、AI 分析、审批、执行、验证、审计”闭环可见。
10. 在`消息接入`配置飞书、钉钉或企业微信群机器人 Webhook，并发送测试消息。

`部分失败`表示目标机器可连接且已有部分采集成功，但一个或多个日志源或检查命令失败。例如目标系统没有 `/var/log/syslog`，但资源快照采集成功。

## 9. 运维命令

以下命令均在 `smartops-commercial-v1` 目录执行：

```bash
# 查看状态
docker compose --env-file deploy/docker-compose/.env \
  -f deploy/docker-compose/docker-compose.yaml ps

# 查看中心端日志
docker compose --env-file deploy/docker-compose/.env \
  -f deploy/docker-compose/docker-compose.yaml logs --tail=200 \
  center-backend center-worker center-scheduler

# 重启服务
docker compose --env-file deploy/docker-compose/.env \
  -f deploy/docker-compose/docker-compose.yaml up -d --no-build

# 停止服务但保留数据
docker compose --env-file deploy/docker-compose/.env \
  -f deploy/docker-compose/docker-compose.yaml down
```

## 10. 升级与备份

升级前备份 `.env` 和 PostgreSQL：

```bash
cp deploy/docker-compose/.env /安全备份目录/smartops.env
docker compose --env-file deploy/docker-compose/.env \
  -f deploy/docker-compose/docker-compose.yaml exec -T postgres \
  pg_dump -U smartops smartops | gzip > /安全备份目录/smartops.sql.gz
```

导入新镜像并覆盖部署文件后，保留原 `.env`，执行：

```bash
./scripts/install.sh
```

安装脚本会先停止 Worker 和 Scheduler，迁移成功后再恢复服务；迁移失败时保持消费者停止，避免产生不一致的新任务。

## 11. 故障排查

- 页面打不开：检查云安全组、防火墙、`docker compose ps` 和前端容器日志。
- 任务长期排队：确认 Backend、Scheduler、Worker 的 `REDIS_URL` 完全一致。
- SSH 失败：检查资产 IP、SSH 端口、用户名、密钥/密码、目标防火墙和 `authorized_keys`。
- AI 测试失败：只检查云端 `SMARTOPS_CLOUD_AI_*` 配置，不要把 API Key 填入本地中心。
- 重启后许可证丢失：确认 PostgreSQL 数据卷和原 `.env` 未被删除。
- 历史凭据无法解密：恢复首次安装时的 `SMARTOPS_CENTER_ENCRYPTION_KEY`。

LandUI 验证地址：

- [SmartOps 本地中心](http://103.47.83.234:3000)
- [SmartOps 云授权后台](http://103.47.83.234:3001)
