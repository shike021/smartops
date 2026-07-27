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

### 当前已交付的确定性闭环

v1 已经以服务、工具和异步任务实现上述职责：

| Agent 职责 | 当前实现 | 能力边界 |
| --- | --- | --- |
| Ops 总控 Agent | 下一阶段显式 Runtime；当前由事件状态机和服务层承担编排 | 只能拆分和路由任务，不能直接 SSH、审批或执行 |
| 观测 Agent | 采集任务、SSH 采集模板、原始日志和结构化事件索引 | 只读采集，不在 API 请求线程执行 SSH |
| 检测 Agent | 规则评估、事件生成和去重 | 基于确定性规则，不自行修改资产 |
| 诊断 Agent | 事件上下文、云端托管 AI、中文建议 | 只输出结构化分析与建议，不拥有 Shell 权限 |
| 审批 Agent | 审批请求、IM 通知、人工决策 | 敏感动作必须由有权限人员批准 |
| 执行/验证 Agent | 已签名 R1 Playbook、退出码和验证检查 | 仅执行许可的 Playbook，不执行自由生成命令 |
| 交互 Agent | 单聊自然语言、平台查询和受控任务入口 | 只理解意图和创建任务，不能绕过审批执行动作 |

微信、QQ、飞书、钉钉和企业微信属于渠道 Adapter，不是独立 Agent。Adapter 负责连接、验签、身份绑定、消息去重和回复投递；每位运维人员的单聊对应独立 AgentSession，由同一个交互 Agent 处理。

`center-worker` 和 `center-scheduler` 是异步执行载体，不自行制定运维策略；Rust Guard 是许可证、能力、额度和签名的安全边界，也不承担 Agent 编排。这样的边界让任务可以重试、监控和替换，同时不放大 AI 的权限。

### 后续开发的强制架构约束

每一项新的本地中心能力都必须先回答以下问题，再落到界面、API 和 Worker：

1. 它属于哪个 Agent 职责，目标状态是什么？
2. 它读取和写入哪些结构化上下文，输入/输出契约是什么？
3. 它能调用哪些工具；工具的风险等级、幂等键、超时和失败语义是什么？
4. 它会触发哪些状态迁移，哪些迁移必须经过人工审批和 Guard？
5. 如何记录 Agent 步骤、工具调用、模型输入摘要、人工决策、结果和验证证据？

下一阶段会将这些已验证的职责收敛为显式 **Ops Agent Runtime**：记录 Agent 会话、步骤、上下文快照、工具调用和策略决策。演进顺序保持受控：R0 只读观测与诊断，R1 仅编排已批准的 Playbook，R2+ 才评估更高风险自动化。不会引入无边界的通用 Agent 或让模型直接获得服务器 Shell 权限。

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
deploy/release/build_online_release.sh dist
```

生成的 `smartops-commercial-v1-online-*.tar.gz` 包含 Docker Compose 文件、环境变量模板、安装/卸载/迁移脚本、默认规则、默认 Playbook、发布公钥及部署文档。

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
5. 通过控制台或已绑定的消息通道完成审批，执行 R1 Playbook。
6. 查看执行结果、验证检查、操作历史和中文周报。

## 重要文档

- [部署指南](docs/deployment_guide.md)
- [分离部署说明](docs/split_deployment_guide.md)
- [升级指南](docs/upgrade_guide.md)
- [Agent 架构说明](docs/agent_architecture.md)
- [AI 凭据安全说明](docs/ai_credential_security.md)
- [Demo 交付说明](docs/demo_delivery_guide.md)
