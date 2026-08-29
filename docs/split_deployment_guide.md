# SmartOps 云端与本地中心分离部署

## 架构

分离部署适用于 SmartOps 公司统一运行云授权后台、客户独立运行本地中心的场景：

- 公司侧使用 `docker-compose.cloud.yaml`，只运行 PostgreSQL、云后端和云前端。
- 客户侧使用 `docker-compose.center.yaml`，只运行本地 PostgreSQL、Redis、Guard、中心后端、Worker、独立 Agent Runtime、Scheduler、消息网关和中心前端。
- 客户中心的 `SMARTOPS_CLOUD_URL` 指向公司托管的 HTTPS 云授权地址。
- AI 供应商 API Key 只配置在公司侧 `.env.cloud`，绝不配置到客户侧。

## 网络边界

客户中心通过 Caddy 发布的 HTTPS 域名访问云授权 API，云后端端口仍只在公司侧内网开放：

```text
公司云授权地址：https://ops-cs.jswangsu.com
公司云内部 API：192.168.88.97:8001
客户本地中心：192.168.88.98:3000
SMARTOPS_CLOUD_URL=https://ops-cs.jswangsu.com
```

公网只通过 Caddy 发布 HTTPS 入口，不直接转发后端端口：

```text
ops-cs.jswangsu.com:443 -> Caddy -> 公司云前端:3001
  -> /api/* -> 云 API:8001
  -> /v1/responses -> 云 API:8001（SSE 不缓冲）
```

不要向公网直接转发 PostgreSQL、Redis、中心 API `8000` 或云 API `8001`。客户侧 `SMARTOPS_PUBLIC_BASE_URL` 应填写最终可被审批人访问的地址；它只影响审批链接，不影响中心到云端的授权通信。

## 公司侧启动

在公司机器部署目录准备 `.env.cloud`，至少配置：

```bash
POSTGRES_PASSWORD=随机强密码
SMARTOPS_CLOUD_ADMIN_PASSWORD=随机强密码
SMARTOPS_CLOUD_AI_ENDPOINT=https://模型服务地址/v1
SMARTOPS_CLOUD_AI_API_KEY=供应商APIKey
SMARTOPS_CLOUD_AI_MODEL=模型名称
CLOUD_BACKEND_BIND_IP=192.168.88.97
CLOUD_BACKEND_PORT=8001
CLOUD_FRONTEND_BIND_IP=0.0.0.0
CLOUD_FRONTEND_PORT=3001
```

备份并迁移：

```bash
SMARTOPS_MIGRATION_ENV_FILE=./.env.cloud scripts/migrate.sh cloud
docker compose --env-file .env.cloud -f docker-compose.cloud.yaml up -d --no-build
```

## 客户侧启动

在客户机器部署目录准备 `.env.center`，至少配置：

```bash
POSTGRES_PASSWORD=随机强密码
SMARTOPS_CLOUD_URL=https://ops-cs.jswangsu.com
SMARTOPS_PUBLIC_BASE_URL=http://最终可访问地址
SMARTOPS_LICENSE_KEY=云端创建的许可证密钥
SMARTOPS_CENTER_ENCRYPTION_KEY=持久随机密钥
SMARTOPS_AGENT_RUNTIME_MODE=off
SMARTOPS_AGENT_MODEL_TRANSPORT=center_codex
SMARTOPS_CODEX_MODEL=gpt-5.4
SMARTOPS_CENTER_ADMIN_PASSWORD=随机强密码
SMARTOPS_CENTER_OPERATOR_USERNAME=operator
SMARTOPS_CENTER_OPERATOR_PASSWORD=随机强密码
CENTER_FRONTEND_PORT=3000
```

启动 PostgreSQL、Redis 与 Guard，执行 `SMARTOPS_MIGRATION_ENV_FILE=./.env.center scripts/migrate.sh center` 和许可证激活后，再启动全部中心服务。`center-codex-runtime` 在无数据库、无资产凭据挂载的只读容器中管理固定版本 Codex App Server，并只加入内部网络；模型流量经 Center 的许可证校验转发到 Cloud，Codex 不能直接访问公网。`center-agent-runtime` 使用独立 `agent-runtime` 队列，`center-agent-actions` 使用独立 `agent-actions` 队列执行已审批写操作。迁移脚本会先停止 Runtime、Worker、Action Worker 和 Scheduler，再写入 `SMARTOPS_MIGRATION_BACKUP_DIR`（默认项目目录下 `backups/`）的 PostgreSQL 备份；备份或迁移失败时四者保持停止。升级时必须保留 `.env.center`、中心 PostgreSQL 数据卷和原始日志卷。

测试阶段可将 `SMARTOPS_AGENT_MODEL_TRANSPORT` 显式设置为 `cloud_managed_test`：计划、诊断、交互和风险分析改用 Cloud 托管分析接口及其 ChatGPT 网页验证会话；执行阶段不启动本地 Codex MCP 工具循环，而是继续按 `ExecutionGrant` 走确定性 Playbook。正式环境保持默认值 `center_codex`，系统不会在两种链路之间静默回退。

## 验收

1. 客户机器访问 `https://ops-cs.jswangsu.com/api/auth/me`，确认 TLS 校验通过且云 API 返回预期认证响应。
2. 云授权后台显示客户安装实例和活跃心跳。
3. 本地中心许可证状态为`有效`，AI 服务状态为`已就绪`。
4. 公司侧容器不包含中心服务，客户侧容器不包含云服务。
5. 客户浏览器和 API 响应不显示 AI API Key。
6. 客户侧 `center-agent-runtime` 和 `center-agent-actions` 健康，且未挂载 `center-raw-logs`。
7. 未携带安装令牌调用 `POST https://ops-cs.jswangsu.com/v1/responses` 返回 `401`，而不是前端 Nginx 的 `405`；真实任务能收到 SSE。
