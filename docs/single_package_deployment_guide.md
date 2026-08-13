# SmartOps 单文件安装包部署指南

SmartOps 最终使用两个互相独立的 Linux amd64 安装包：

```text
smartops-cloud-linux-amd64-<version>.run
smartops-center-linux-amd64-<version>.run
```

云端包安装在公司管理的云授权环境，本地中心包安装在客户环境。两个平台只通过正式云端 API 通信，不共享数据库、配置、数据卷或模型供应商密钥。

## 1. 系统要求

- Linux amd64，建议 Ubuntu 22.04/24.04。
- Docker Engine 24 或更高版本，Docker Compose v2。
- `openssl`、`curl`、`tar`、`sha256sum`。
- 云端建议至少 2 核 CPU、4 GB 内存、30 GB 可用磁盘。
- 本地中心建议至少 4 核 CPU、8 GB 内存、80 GB 可用磁盘。
- 数据目录和 Docker 数据目录必须位于持久磁盘。

安装包不负责在线安装 Docker。这样可以避免在隔离网络中静默修改操作系统软件源；缺少依赖时会在启动服务前明确退出。

## 2. 校验安装包

收到安装包后先运行内层文件哈希和发布签名校验：

```bash
chmod +x smartops-cloud-linux-amd64-<version>.run
chmod +x smartops-center-linux-amd64-<version>.run
./smartops-cloud-linux-amd64-<version>.run verify
./smartops-center-linux-amd64-<version>.run verify
```

任何校验失败都不得继续安装。`verify` 不需要 root 权限，也不会加载镜像或修改系统。

## 3. 安装云授权后台

可以先生成配置副本并填写模型中转配置：

```bash
./smartops-cloud-linux-amd64-<version>.run extract --target /tmp/smartops-cloud
cp /tmp/smartops-cloud/smartops-cloud-<version>/bundle.env /root/smartops-cloud.env
chmod 600 /root/smartops-cloud.env
```

必须检查管理员账号、监听地址和 AI 模型配置。密码、数据库密码和云端加密主密钥保留为 `generate-on-install` 时，安装器会生成随机值并持久化到 `/etc/smartops/cloud.env`，权限为 `600`。

```bash
sudo ./smartops-cloud-linux-amd64-<version>.run install \
  --config /root/smartops-cloud.env
sudo ./smartops-cloud-linux-amd64-<version>.run health
```

默认访问地址为 `http://服务器IP:3001`。云端 API 默认只监听 `127.0.0.1:8001`，需要跨机器访问时应通过受控反向代理或专用网络发布。

## 4. 安装客户本地中心

先提取配置模板：

```bash
./smartops-center-linux-amd64-<version>.run extract --target /tmp/smartops-center
cp /tmp/smartops-center/smartops-center-<version>/bundle.env /root/smartops-center.env
chmod 600 /root/smartops-center.env
```

至少填写：

```text
SMARTOPS_CLOUD_URL=https://公司云授权API地址
SMARTOPS_LICENSE_KEY=云授权后台生成的许可证Key
SMARTOPS_PUBLIC_BASE_URL=http://客户服务器IP:3000
```

然后安装：

```bash
sudo ./smartops-center-linux-amd64-<version>.run install \
  --config /root/smartops-center.env
sudo ./smartops-center-linux-amd64-<version>.run health
```

默认访问地址为 `http://服务器IP:3000`。首次安装的 Agent 模式固定为 `off`，必须完成许可证、资产、凭据、巡检和审批链路验收后再逐级调整。

## 5. 升级

升级命令会保留 `/etc/smartops/<platform>.env` 和 Docker 数据卷，停止中心端任务消费者，启动数据库，执行 `pg_dump`，完成迁移后才启动全服务：

```bash
sudo ./smartops-cloud-linux-amd64-<new-version>.run upgrade
sudo ./smartops-center-linux-amd64-<new-version>.run upgrade
```

数据库备份位于 `/opt/smartops/<platform>/backups/`。备份、迁移或健康检查失败时安装器退出；本地中心的 Worker、Scheduler、Agent Runtime、Action Worker 和消息网关保持停止，防止在不完整版本上继续执行任务。

## 6. 健康检查与回滚

```bash
sudo ./smartops-cloud-linux-amd64-<version>.run health
sudo ./smartops-center-linux-amd64-<version>.run health

sudo ./smartops-cloud-linux-amd64-<version>.run rollback
sudo ./smartops-center-linux-amd64-<version>.run rollback
```

`rollback` 只切回上一应用版本，不自动降级数据库。如果上一版本与当前数据库不兼容，应停止服务并按发布说明恢复升级前备份。

## 7. 卸载

默认卸载仅停止并删除容器，保留配置、发布版本、备份和数据卷：

```bash
sudo ./smartops-cloud-linux-amd64-<version>.run uninstall
sudo ./smartops-center-linux-amd64-<version>.run uninstall
```

只有明确确认不再需要任何数据时才使用：

```bash
sudo ./smartops-cloud-linux-amd64-<version>.run uninstall --purge-data
sudo ./smartops-center-linux-amd64-<version>.run uninstall --purge-data
```

`--purge-data` 会删除数据库卷、配置、备份和历史发布版本，无法撤销。

## 8. 默认目录

| 内容 | 云端 | 本地中心 |
| --- | --- | --- |
| 配置 | `/etc/smartops/cloud.env` | `/etc/smartops/center.env` |
| 程序 | `/opt/smartops/cloud` | `/opt/smartops/center` |
| 数据 | Docker 命名卷 | Docker 命名卷 |
| 备份 | `/opt/smartops/cloud/backups` | `/opt/smartops/center/backups` |

测试或多实例验收时可用 `--install-root` 改变程序目录，并在配置文件中设置不同的 `COMPOSE_PROJECT_NAME` 和端口。生产环境不要共享配置文件或数据卷。
