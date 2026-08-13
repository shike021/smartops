# SmartOps LandUI 验收与双平台单包交付计划

**目标：** 不再使用 wangsu97/wangsu98。所有开发验收统一在 LandUI 完成，并将最终交付物收敛为两个互相独立的 Linux amd64 单文件安装包：云授权后台一个、本地中心一个。

**交付原则：** “一个平台一个部署包”指安装人员只接触一个可执行安装文件。平台内部仍可使用 PostgreSQL、Redis、Guard、API、Worker、Scheduler、Agent Runtime、消息网关和前端等多个容器，但镜像、Compose、迁移、健康检查和回滚逻辑均由安装包内部管理，不再作为客户需要拼装的零散交付物。

## 1. 固定验收环境

- 唯一远程验收机：`landui`。
- CPU 架构：`linux/amd64`，当前机器为 `x86_64`。
- 云授权后台和本地中心使用不同安装目录、Compose project、数据库卷、网络、端口和环境文件。
- LandUI 建立两个逻辑环境：
  - `smartops-cloud-acceptance`：模拟公司云授权后台。
  - `smartops-center-acceptance`：模拟客户本地中心。
- 两个平台仅通过正式云端 API 契约通信。本地中心不得读取云端数据库、环境文件或供应商 API Key。
- LandUI 可使用专用 Docker 外部网络完成验收连通；该网络不得成为客户安装包的隐式依赖。
- 验收记录写入 `docs/audits/landui/`，包含提交、镜像 digest、迁移 head、对象 ID、命令结果和截图，不记录密钥。

## 2. Task A：环境清点与无损升级基线

1. 记录当前容器、镜像 digest、端口、卷、迁移版本和 `.env` 文件权限。
2. 分别备份云端和中心端 PostgreSQL，验证备份文件存在且非空。
3. 从当前 Git 提交构建可追踪镜像，不复用来源不明的旧源码。
4. 使用独立验收 project 部署，不覆盖 LandUI 上现有 Demo 数据。
5. 验证登录、健康检查、数据库、Redis、Worker、Scheduler、Agent Runtime、Action Worker 和消息网关。
6. 提供一键清理验收环境的命令，但默认保留数据库卷和审计证据。

**退出条件：** 两个平台健康，旧 Demo 未受影响，备份可恢复，每个容器都能映射到当前 Git 提交和镜像 digest。

## 3. Task B：真实业务闭环验收

按 `off -> shadow -> diagnosis -> active` 分阶段验证：

1. `off`：许可证、资产、凭据、巡检、事件、审批、报告和用户管理旧链路正常。
2. `shadow`：Agent 只记录投影，不创建审批、不执行动作、不发送外部业务通知。
3. `diagnosis`：真实云端模型中转完成结构化诊断；无有效处理建议时不产生审批。
4. `active`：使用测试资产完成巡检、规则命中、诊断、运维人员发起审批、系统管理员审批、R1 Playbook 执行和验证。
5. 分别重启 Redis、Worker、Scheduler、Agent Runtime 和消息网关，验证队列恢复、幂等和单次执行。
6. 验证模型供应商 Key 仅存在云端加密存储，本地中心、浏览器、Agent 状态、日志和审计均不可见。
7. 使用桌面和手机视口检查两个后台，无横向漂移、重叠、英文客户文案或无详情错误提示。

**退出条件：** 真实 AI 和真实 SSH 闭环通过；故障恢复不产生重复审批或重复执行；完整时间线可在本地中心查看。

## 4. Task C：云授权后台单文件安装包

最终产物：

```text
smartops-cloud-linux-amd64-<version>.run
```

安装包内部包含：

- 锁定 digest 的 PostgreSQL、Cloud Backend 和 Cloud Frontend 镜像。
- 私有 Compose 清单和固定 project name 规则。
- 数据库迁移、备份、升级、回滚、卸载和健康检查。
- 中文配置向导或非交互配置文件导入。
- `SHA256SUMS`、包签名、公钥、版本清单和 SBOM。
- 云端管理员初始化、加密主密钥检查和模型中转烟测。

安装入口：

```bash
chmod +x smartops-cloud-linux-amd64-<version>.run
sudo ./smartops-cloud-linux-amd64-<version>.run install
```

约束：不要求用户解压源码、导入多份镜像或选择 Compose 文件；安装过程不得打印密码、API Key 或主密钥；数据库迁移前强制备份；卸载默认保留数据库、配置和审计卷。

## 5. Task D：本地中心单文件安装包

最终产物：

```text
smartops-center-linux-amd64-<version>.run
```

安装包内部包含：

- 锁定 digest 的 PostgreSQL、Redis、Guard、Center Backend、Frontend、Worker、Scheduler、Agent Runtime、Action Worker 和消息网关镜像。
- 默认 Linux/Nginx/Caddy 采集规则与签名 R1 Playbook。
- 数据库迁移、密文升级、备份、升级、回滚、卸载和 Agent Runtime smoke。
- 中文首次安装向导，收集云端 URL、许可证 Key、公开访问地址和数据目录。
- 自动生成并持久化中心加密主密钥、内部网关令牌和初始登录密码。
- `SHA256SUMS`、包签名、公钥、版本清单和 SBOM。

安装入口：

```bash
chmod +x smartops-center-linux-amd64-<version>.run
sudo ./smartops-center-linux-amd64-<version>.run install
```

约束：客户只管理该安装包和一个持久数据目录；安装后自动执行迁移、健康检查、许可证激活和只读 smoke；任一步失败均停止 Worker、Scheduler、Agent Runtime 和 Action Worker；默认 Agent 模式为 `off`；本地中心包不包含模型供应商 API Key。

## 6. Task E：构建系统与供应链安全

1. 新增统一构建入口：

```text
deploy/release/build_cloud_bundle.sh
deploy/release/build_center_bundle.sh
```

2. CI 在 amd64 环境构建镜像，写入 Git commit、版本和 OCI labels。
3. 每个平台生成一个自解压 `.run`，中间镜像 tar、Compose 和脚本只存在包内暂存区。
4. 构建后执行签名验证、离线解包检查、镜像架构检查和恶意路径检查。
5. 对基础镜像和 Python/Node/Rust 依赖生成 SBOM 和漏洞报告；未豁免高危漏洞阻断发布。
6. 签名密钥不得进入仓库或构建日志。

## 7. Task F：干净环境安装、升级与回滚测试

在 LandUI 使用全新的目录、project name 和卷完成：

1. 云端包全新安装。
2. 本地中心包全新安装并连接该云端。
3. 两个平台从上一版本升级到当前版本，校验数据和密钥指纹不变。
4. 制造镜像加载失败、迁移失败、云端不可达、Redis 不可达和磁盘不足，验证 fail-closed 与中文诊断。
5. 应用版本回滚，确认数据库不被破坏，旧版本可启动或明确阻断不兼容回滚。
6. 卸载后确认程序容器删除、数据卷默认保留，再验证重新安装可恢复数据。

**退出条件：** 验收人员只使用两个 `.run` 文件即可完成两个平台的安装、升级、健康检查和回滚，不需要进入源码目录或手工执行 Docker 命令。

## 8. 验证门

```bash
pytest -q
cd center/frontend && pnpm run build
cd cloud/frontend && pnpm run build
cd guard && cargo test
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
./smartops-cloud-linux-amd64-<version>.run verify
./smartops-center-linux-amd64-<version>.run verify
```

## 9. 最终完成定义

- 不再依赖 wangsu97/wangsu98 作为验收环境或发布门槛。
- LandUI 上云端和本地中心隔离部署并通过真实闭环、重启恢复、升级和回滚测试。
- 最终只有两个客户可见交付文件：云授权后台单包、本地中心单包。
- 每个包在干净 amd64 Ubuntu 上通过签名校验、一键安装、一键升级、健康检查和安全卸载。
- 部署文档只描述包级操作；多容器、迁移和镜像装载成为安装器内部实现细节。
