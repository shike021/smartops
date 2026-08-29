# SmartOps AI 运维助手

SmartOps 是面向系统集成商和中小企业的垂直 AI 运维产品。客户在自己的 Linux 环境部署 **SmartOps 本地中心**，公司侧统一运行 **SmartOps 云授权后台**。产品把采集、检测、AI 分析、人工审批、受控执行、验证和审计组织为可追溯的运维闭环。

它不是通用 Agent 编排平台，也不提供工作流画布、插件市场或任意 Shell 自主执行；它把 Agent 能力收敛在运维场景，以安全、可审计和可交付为先。

## 产品能力

- 资产、组织节点、账号凭据和 SSH 连通性管理。
- Linux、Nginx、Caddy 的定时/手动巡检，支持传统文本日志和 journald 环境。
- 原始日志本地保存、规则检测、事件中心与托管 AI 分析。
- R1 Playbook 的人工审批、受控执行、验证结果和完整审计。
- 本地中心的操作历史、中文周报、SMTP 通知和消息接入。
- 云端许可证、安装实例、心跳、资产额度、模型目录和 OpenAI 兼容模型中转。
- 两个后台默认简体中文；API 字段保持英文以维持兼容。

当前首批已适配资产为 Linux 主机、Nginx 和 Caddy。资产目录已预置数据库、中间件、网络设备、容器、云账号和 Web 服务等常见类型；未内置适配器的类型可纳管，但不会承诺自动巡检或执行。

## 本地中心：垂直多 Agent 系统

本地中心应按多 Agent 的开发范式持续演进，而不是以单体页面、脚本或某一个大模型会话为中心。这里的“多 Agent”是面向运维职责的组合，不是把通用聊天机器人简单拼接进产品。

Agent Runtime 使用 `SMARTOPS_AGENT_RUNTIME_MODE` 请求运行阶段，并由
`SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE` 记录已验收阶段；实际阶段取两者中较低者，
必须按 `off -> shadow -> diagnosis -> active` 逐级验收后再提升。

```text
资产与日志
    -> Ops 总控 Agent
    -> 观测 Agent
    -> 检测 Agent
    -> 诊断 Agent
    -> 审批 Agent + 人
    -> 执行/验证 Agent
    -> 审计与复盘
    -> 下一轮观测
```

### 当前 Agent 接线进度

旧版闭环已经以服务、工具和异步任务实现相关业务能力；只有注册到生产 Dispatcher，并通过持久 Runtime、Tool Registry 和真实业务链路验收的职责才计为完成 Agent。

| Agent 职责 | 接线状态 | 当前实现与边界 |
| --- | --- | --- |
| Ops 总控 Agent | 已接线（诊断切片） | 确定性 `supervisor` 处理器：消耗 `detection.completed`/诊断/观测事件，按状态机创建有界 diagnosis/observation 子任务并持久恢复 |
| 观测 Agent | 已接线 | `collection.request.v1`、真实采集 Worker、结果事件发布与恢复 |
| 检测 Agent | 已接线 | 规则评估、事件生成、去重与证据版本；发布 `detection.completed` 并路由到 Supervisor |
| 诊断 Agent | 已接线（需有效许可证） | `diagnosis.analyze.v1`（R0 只读）、分层稳定指令、本地+Cloud 双重校验、分析落库；仅在 `diagnosis`/`active` 且许可证授予 `ai_analysis` 时注册 |
| 审批 Agent | 已接线（active 门控） | 风险策略、审批快照、持久人工等待 |
| 执行/验证 Agent | 已接线（active 门控） | 签名 R1 Playbook、precheck/execute/postcheck、隔离动作队列 |
| 交互 Agent | 已接线（需有效许可证） | 绑定单聊路由到每会话 AgentSession；确定性命令门先于模型，审批决策使用 `pending` CAS；回复经 outbox 投递；`off`/`shadow` 保留旧同步命令路径 |

微信、QQ、飞书、钉钉和企业微信属于渠道 Adapter，不是独立 Agent。Adapter 负责连接、验签、身份绑定、消息去重和回复投递；每位运维人员的单聊对应独立 AgentSession，由同一个交互 Agent 处理。

`center-worker` 和 `center-scheduler` 是异步执行载体，不自行制定运维策略；Rust Guard 是许可证、能力、额度和签名的安全边界，也不承担 Agent 编排。这样的边界让任务可以重试、监控和替换，同时不放大 AI 的权限。

### 后续开发的强制架构约束

每一项新的本地中心能力都必须先回答以下问题，再落到界面、API 和 Worker：

1. 它属于哪个 Agent 职责，目标状态是什么？
2. 它读取和写入哪些结构化上下文，输入/输出契约是什么？
3. 它能调用哪些工具；工具的风险等级、幂等键、超时和失败语义是什么？
4. 它会触发哪些状态迁移，哪些迁移必须经过人工审批和 Guard？
5. 如何记录 Agent 步骤、工具调用、模型输入摘要、人工决策、结果和验证证据？

显式 **Ops Agent Runtime** 已具备会话、任务、步骤、事件、工具调用、租约恢复和独立运行服务。业务 Agent 按闭环依赖逐个接入：先完成确定性观测、检测、审批和执行验证，再接入总控、诊断和交互模型 Agent。不会引入无边界的通用 Agent 或让模型直接获得服务器 Shell 权限。

完整原则见 [Agent 架构说明](docs/agent_architecture.md)。

## 系统边界

```text
客户本地中心                                      SmartOps 云授权后台
资产/凭据/日志/审批/执行/审计                     许可证/安装实例/心跳/模型中转/云端审计
PostgreSQL + Redis + Guard + Worker/Scheduler      PostgreSQL + Cloud API
            |                                                     ^
            +-- 安装令牌、许可证与托管 AI 授权通道 --+
```

- 客户原始日志和 SSH 凭据留在本地中心。
- AI 供应商 API Key 只保存在公司云端；客户浏览器、本地中心和安装包不会获得该 Key。
- 本地中心以安装级令牌调用云端模型中转；重启后使用本地加密保存的令牌继续心跳，不会重复注册。
- 公网仅暴露前端端口。不要暴露 PostgreSQL、Redis、中心 API 或云 API。

## 运行组件

本地中心 Compose：PostgreSQL、Redis、Guard、`center-backend`、`center-worker`、`center-scheduler`、`center-im-gateway` 和 `center-frontend`。

云授权后台 Compose：PostgreSQL、`cloud-backend` 和 `cloud-frontend`。

生产推荐使用分离部署：公司侧运行云授权后台，客户侧运行本地中心。详见 [分离部署说明](docs/split_deployment_guide.md)。

## 快速开始

### 本地开发验证

```bash
pytest
cd guard && cargo test
cd center/frontend && pnpm install && pnpm run build
cd cloud/frontend && pnpm install && pnpm run build
```

### 构建交付包

```bash
export SMARTOPS_RELEASE_SIGNING_KEY=/secure/path/smartops-release-key.pem
deploy/release/build_cloud_bundle.sh dist
deploy/release/build_center_bundle.sh dist
```

最终生成两个单文件交付物：

- `smartops-cloud-linux-amd64-<version>.run`
- `smartops-center-linux-amd64-<version>.run`

每个包内置该平台的 amd64 镜像、Compose、迁移、备份、升级、回滚、健康检查、配置模板、发布清单、SBOM 和签名。安装人员无需解压源码或手工导入镜像。详细命令见 [单文件安装包部署指南](docs/single_package_deployment_guide.md)。原在线源码清单包仅保留给开发环境兼容使用，不作为最终客户交付物。

### 客户本地中心部署

```bash
cp deploy/docker-compose/.env.example deploy/docker-compose/.env
scripts/install.sh
```

配置、升级和首次烟测请按 [部署指南](docs/deployment_guide.md) 执行。分离部署时，客户中心的 `SMARTOPS_CLOUD_URL` 必须指向公司云端的内网或专用网络 API 地址，而不是公网前端地址。

## 验收主路径

1. 在云授权后台创建许可证，在本地中心激活并确认心跳。
2. 新增资产、绑定账号凭据并测试 SSH。
3. 创建或运行巡检任务，确认 Worker 消费任务并产生巡检记录。
4. 查看事件，发起 AI 分析，并确认只有需要处置的建议进入审批。
5. 通过控制台或已绑定的消息通道完成审批，由 Codex Agent 通过 MCP 调用唯一获批的注册工具。
6. 查看执行结果、验证检查、操作历史和中文周报。

## 重要文档

- [单文件安装包部署指南](docs/single_package_deployment_guide.md)
- [部署指南](docs/deployment_guide.md)
- [分离部署说明](docs/split_deployment_guide.md)
- [升级指南](docs/upgrade_guide.md)
- [Agent 架构说明](docs/agent_architecture.md)
- [AI 凭据安全说明](docs/ai_credential_security.md)
- [Demo 交付说明](docs/demo_delivery_guide.md)
