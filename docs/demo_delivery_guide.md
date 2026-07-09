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
  - `8000`：本地中心 API
  - `8001`：云授权后台 API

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
SMARTOPS_CLOUD_URL=http://服务器IP:8001
SMARTOPS_LICENSE_KEY=演示许可证
SMARTOPS_PUBLIC_BASE_URL=http://服务器IP:8000
SMARTOPS_CENTER_VERSION=demo-v1
```

如果由 SmartOps 云端托管 AI，客户本地不需要配置大模型 API Key。真实供应商 Key 只放在云授权后台或云端 AI 网关环境中。

## 启动服务

执行安装脚本：

```bash
scripts/install.sh
```

执行数据库迁移：

```bash
scripts/migrate.sh
```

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
4. 在`AI 配置`页面确认托管 AI 状态，客户页面不展示任何供应商 API Key。
5. 在`资产与凭据`中新增凭据和资产，并执行`测试 SSH`。
6. 在`采集任务`中新建并运行 Nginx 或 Caddy 采集。
7. 在`事件与分析`中对异常点击`AI 分析`，查看中文摘要和推荐 Playbook。
8. 在`审批与执行`中发起 R1 Playbook 审批，批准后查看执行输出、退出码和验证结果。
9. 回到`总览`查看`最近闭环记录`，确认“采集 -> 检测 -> AI 分析 -> 审批 -> 执行 -> 验证 -> 审计”链路可见。
10. 在`报告`中生成周报，确认报告文案为中文。

## IM 交互接入演示

在本地中心打开`IM 交互接入`：

1. 新增飞书、钉钉或企业微信通道。
2. 填写群机器人 Webhook 地址。
3. 如开启签名校验，填写签名密钥。
4. 点击`发送测试`，确认群里收到消息。

当前 demo 支持的交互指令：

- `查看异常`
- `分析 inc_xxx`
- `给出修改建议 inc_xxx`
- `执行 nginx_config_test inc_xxx`
- `批准 apr_xxx`
- `拒绝 apr_xxx`

安全边界：`执行 nginx_config_test inc_xxx` 只会创建审批，不会直接执行命令；只有 `批准 apr_xxx` 后才会按 R1 Playbook 触发执行，并写入验证与审计。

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
