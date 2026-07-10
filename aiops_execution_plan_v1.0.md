# AI 运维助手研发执行计划

> 版本：v1.0  
> 状态：工程实施基准稿  
> 目标读者：项目负责人、Codex、后端工程师、前端工程师、测试人员、交付人员  
> 文档目标：将系统设计拆解为可执行的研发阶段、模块任务、验收标准和 Codex 协作任务，为项目从 0 到 MVP 提供实施路线。

---

## 1. 执行总原则

本项目第一目标不是一次性做成完整“运维版 Codex”，而是先形成可演示、可试点、可交付的最小闭环：

```text
注册授权 → 本地后台 → SSH 资产接入 → 定时采集 → 异常检测 → AI 分析 → IM 通知 → 人工确认 → 自动执行 → 审计 → 周报
```

开发必须遵守以下原则：

1. 先做闭环，再做复杂能力。
2. 先支持 Linux + Nginx，再扩展路由器、防火墙、网关。
3. 先做 Playbook Mode，再做 Assisted Command Mode。
4. 先实现基础授权和心跳，再增强防绕过能力。
5. 先做单机 Docker Compose 部署，再做离线安装包和升级体系。
6. 所有自动执行能力必须有审计记录。
7. 所有 AI 输出必须结构化保存，不直接等于执行命令。

---

## 2. 推荐仓库结构

建议使用单仓库 monorepo。

```text
aiops/
  README.md
  docs/
    system_design.md
    execution_plan.md
    api_design.md
    deployment.md
    security.md
  center/
    backend/
      app/
        api/
        core/
        db/
        models/
        schemas/
        services/
        scheduler/
        collector/
        analyzer/
        agent_runtime/
        approval/
        action/
        report/
        im/
        license/
        audit/
      tests/
      alembic/
      pyproject.toml
    frontend/
      src/
      package.json
  cloud/
    backend/
      app/
        api/
        core/
        db/
        models/
        schemas/
        services/
        license/
        release/
        audit/
      tests/
      alembic/
      pyproject.toml
    frontend/
      src/
      package.json
  guard/
    Cargo.toml
    src/
      main.rs
      license.rs
      signature.rs
      feature_gate.rs
      api.rs
  playbooks/
    nginx/
    linux/
  rules/
    nginx/
    linux/
    auth/
  deploy/
    docker-compose/
    systemd/
    offline-installer/
  scripts/
    dev.sh
    test.sh
    lint.sh
    install.sh
```

---

## 3. 技术栈基准

### 3.1 本地中心后端

```text
Python 3.11+
FastAPI
SQLAlchemy 2.x
Alembic
Pydantic v2
APScheduler 或 Dramatiq
asyncssh / paramiko（二选一）
PostgreSQL
Redis，可选
```

### 3.2 云端注册后端

```text
Python 3.11+
FastAPI
SQLAlchemy 2.x
Alembic
Pydantic v2
PostgreSQL
```

### 3.3 License Guard

```text
Rust
axum / tonic / uds API，可选
ed25519-dalek 或 ring
serde
```

### 3.4 前端

```text
React + TypeScript
Vite
Ant Design / Arco Design / Naive UI 任选其一
```

中心端前端必须按客户交付产品标准建设，不按工程 demo 标准验收。需要单列 UI/UX 与视觉规范专项：统一导航层级、表格操作列、表单抽屉、详情抽屉、加载态、空状态、错误恢复、按钮优先级、风险/审批/执行状态色、响应式适配、中文文案规范和可访问性反馈。所有中心端页面必须有明确主操作、可点击元素有反馈、危险操作有确认，桌面常见宽度下不得出现文字溢出或信息重叠。

### 3.5 部署

```text
Docker Compose
PostgreSQL
Nginx / Caddy，可选
systemd，后续
```

---

## 4. 阶段划分

## 阶段 0：工程骨架

目标：搭建可运行的基础工程框架。

### 任务

```text
0.1 创建 monorepo 目录结构
0.2 初始化 center/backend FastAPI 项目
0.3 初始化 cloud/backend FastAPI 项目
0.4 初始化 guard Rust 项目
0.5 初始化 center/frontend 项目
0.6 初始化 cloud/frontend 项目
0.7 创建 docker-compose 开发环境
0.8 创建 PostgreSQL 数据库和基础迁移
0.9 创建统一配置加载机制
0.10 创建日志和审计基础设施
```

### 验收标准

```text
本地 docker-compose up 可以启动 PostgreSQL、center backend、cloud backend
center /health 返回正常
cloud /health 返回正常
guard 可以编译通过
前端 dev server 可以启动
数据库 migration 可以执行
```

---

## 阶段 1：云端注册授权服务

目标：先完成云端 License、安装实例和心跳能力，为本地中心服务提供授权依赖。

### 任务

```text
1.1 设计 customers 表
1.2 设计 partners 表
1.3 设计 licenses 表
1.4 设计 installations 表
1.5 设计 installation_heartbeats 表
1.6 实现 license 创建 API
1.7 实现 installation 激活 API
1.8 实现 heartbeat API
1.9 实现 signed license token 签发
1.10 实现 license 状态变更
1.11 实现云端后台登录
1.12 实现云端客户管理页面
1.13 实现云端 License 管理页面
1.14 实现安装实例管理页面
1.15 实现活跃状态 Dashboard
```

### 核心 API

```text
POST /api/cloud/licenses
GET  /api/cloud/licenses
POST /api/cloud/installations/activate
POST /api/cloud/installations/{id}/heartbeat
GET  /api/cloud/installations
GET  /api/cloud/dashboard
```

### 验收标准

```text
可以创建客户
可以创建 License
本地中心可以使用 license key 激活
云端可以生成 signed license token
云端可以记录 installation
云端可以接收 heartbeat
云端后台可以看到安装实例和最后活跃时间
```

---

## 阶段 2：本地中心服务与用户后台

目标：完成本地 Web Console 的基础管理能力。

### 任务

```text
2.1 设计 users 表
2.2 设计 roles 表
2.3 设计 permissions 表
2.4 实现本地登录
2.5 实现用户管理
2.6 实现角色管理
2.7 实现权限校验中间件
2.8 实现授权状态页面
2.9 实现本地 Dashboard 基础页面
2.10 实现系统配置页面
2.11 接入云端激活 API
2.12 接入 heartbeat 定时任务
2.13 本地保存 signed license token
2.14 启动时校验 license token
```

### 核心 API

```text
POST /api/auth/login
GET  /api/users
POST /api/users
GET  /api/roles
POST /api/roles
GET  /api/license/status
POST /api/license/activate
POST /api/license/heartbeat
```

### 验收标准

```text
本地后台可以登录
可以创建用户和角色
接口有权限控制
本地中心可以激活 License
本地中心可以定时 heartbeat
授权状态可在后台展示
License 无效时核心接口进入受限状态
```

---

## 阶段 3：资产与 SSH 凭据管理

目标：实现资产接入和 SSH 连通性验证。

### 任务

```text
3.1 设计 assets 表
3.2 设计 asset_groups 表
3.3 设计 credentials 表
3.4 实现资产增删改查
3.5 实现 SSH 凭据增删改查
3.6 凭据加密存储
3.7 实现 SSH 连通性测试
3.8 实现资产标签
3.9 实现资产类型
3.10 实现资产与凭据绑定
3.11 实现资产列表页面
3.12 实现资产详情页面
3.13 实现 SSH 测试按钮
```

### 核心 API

```text
GET  /api/assets
POST /api/assets
GET  /api/assets/{id}
PUT  /api/assets/{id}
POST /api/assets/{id}/test-ssh
GET  /api/credentials
POST /api/credentials
```

### 验收标准

```text
可以添加 Linux / Nginx 资产
可以配置 SSH 凭据
可以测试 SSH 连通性
凭据不明文存储
资产详情中可看到最近连接状态
```

---

## 阶段 4：SSH Collector 与定时采集

目标：实现通过 SSH 定时采集日志和状态。

### 任务

```text
4.1 设计 collection_templates 表
4.2 设计 collection_jobs 表
4.3 设计 collection_runs 表
4.4 设计 log_events 表
4.5 实现采集模板加载
4.6 实现 Linux 采集模板
4.7 实现 Nginx 采集模板
4.8 实现 SSH 命令执行封装
4.9 实现采集任务手动执行
4.10 实现采集任务定时执行
4.11 实现采集结果归一化
4.12 实现采集执行日志
4.13 实现日志保留策略
4.14 实现采集任务页面
4.15 实现采集运行记录页面
```

### 核心 API

```text
GET  /api/collection/templates
POST /api/collection/jobs
GET  /api/collection/jobs
POST /api/collection/jobs/{id}/run
GET  /api/collection/runs
GET  /api/logs
```

### 验收标准

```text
可以通过 SSH 采集 /var/log/syslog 或 /var/log/messages
可以通过 SSH 采集 nginx error.log
可以采集 nginx access.log 中 5xx 样本
可以手动触发采集
可以定时采集
采集成功/失败有记录
日志事件可查询
```

---

## 阶段 5：规则检测与 Incident 管理

目标：从采集日志中生成异常事件和 Incident。

### 任务

```text
5.1 设计 rules 表
5.2 设计 incidents 表
5.3 设计 incident_evidence 表
5.4 实现规则加载
5.5 实现 nginx 5xx 规则
5.6 实现 nginx upstream timeout 规则
5.7 实现 ssh failed password 规则
5.8 实现 disk usage 规则
5.9 实现 service inactive 规则
5.10 实现 rule hit 到 incident 聚合
5.11 实现 incident 状态流转
5.12 实现异常事件中心页面
5.13 实现 incident 详情页面
```

### Incident 状态

```text
open
analyzing
waiting_approval
executing
resolved
ignored
failed
```

### 验收标准

```text
采集到 nginx 5xx 样本可以生成 Incident
采集到 upstream timeout 可以生成 Incident
采集到 SSH 登录失败可以生成 Incident
Incident 页面展示证据日志
Incident 可以关闭、忽略、重新分析
```

---

## 阶段 6：AI Analyzer

目标：调用外部 AI API，对 Incident 生成结构化分析和建议。

### 任务

```text
6.1 设计 ai_analysis_records 表
6.2 设计 recommendations 表
6.3 设计 AI provider 抽象
6.4 实现 OpenAI-compatible API 调用适配
6.5 实现 Incident Context Package 构造
6.6 实现 strict 数据策略
6.7 实现 controlled_raw 数据策略
6.8 实现结构化 JSON 输出解析
6.9 实现 AI 分析记录保存
6.10 实现 AI 分析页面
6.11 实现重新分析按钮
6.12 实现 AI 调用审计
```

### AI 输出 Schema

```json
{
  "summary": "string",
  "severity": "low|medium|high|critical",
  "confidence": 0.0,
  "possible_causes": ["string"],
  "evidence": ["string"],
  "suggested_actions": ["string"],
  "recommended_playbooks": [
    {
      "playbook_id": "string",
      "reason": "string",
      "params": {}
    }
  ],
  "need_human_approval": true,
  "need_more_context": false,
  "suggested_readonly_commands": ["string"]
}
```

### 验收标准

```text
Incident 可以触发 AI 分析
AI 输入上下文可记录
AI 输出结构化入库
AI 建议可在 Incident 详情展示
AI 调用失败有错误记录
可以配置是否允许原始日志片段进入 AI API
```

---

## 阶段 7：Playbook Mode 与审批执行

目标：完成“AI 推荐 → 审批 → 自动执行 → 审计”的闭环。

### 任务

```text
7.1 设计 playbooks 表
7.2 设计 playbook_versions 表
7.3 设计 approval_requests 表
7.4 设计 approval_records 表
7.5 设计 action_runs 表
7.6 设计 action_run_logs 表
7.7 实现 Playbook YAML 加载
7.8 实现 Playbook 参数 Schema 校验
7.9 实现 nginx_config_test Playbook
7.10 实现 nginx_reload Playbook
7.11 实现审批请求生成
7.12 实现后台审批
7.13 实现 SSH Executor 执行 Playbook
7.14 实现 precheck / execute / postcheck
7.15 实现执行审计
7.16 实现执行结果通知
7.17 实现 Playbook 管理页面
7.18 实现执行审计页面
```

### 核心 API

```text
GET  /api/playbooks
POST /api/playbooks/import
POST /api/incidents/{id}/approval-requests
GET  /api/approvals
POST /api/approvals/{id}/approve
POST /api/approvals/{id}/reject
GET  /api/action-runs
```

### 验收标准

```text
AI 推荐 nginx_reload 后可以生成审批请求
用户可以在后台同意或拒绝
同意后系统通过 SSH 执行 nginx -t 和 systemctl reload nginx
执行过程有 stdout/stderr/exit_code
执行结果写入审计
Incident 状态自动更新
```

---

## 阶段 8：IM 通知与审批

目标：支持通过飞书 / 钉钉 / 企业微信进行通知和确认。

### 任务

```text
8.1 设计 im_channels 表
8.2 实现 IM 通道配置
8.3 实现飞书 Webhook 通知
8.4 实现钉钉 Webhook 通知
8.5 实现企业微信 Webhook 通知
8.6 实现审批链接生成
8.7 实现审批回调页面
8.8 实现 IM 消息模板
8.9 实现异常通知
8.10 实现执行结果通知
8.11 实现周报通知
```

### 验收标准

```text
Incident 生成后可以发送 IM 通知
通知中包含异常摘要、证据、AI 建议、审批入口
用户可以通过审批链接同意/拒绝
审批结果写入本地数据库
执行结果可以回发 IM
```

---

## 阶段 9：周报模块

目标：每周输出固定格式健康周报。

### 任务

```text
9.1 设计 weekly_reports 表
9.2 实现周报数据聚合
9.3 实现健康评分算法 v0
9.4 实现固定周报模板
9.5 实现 AI 摘要生成
9.6 实现周报 HTML / Markdown 输出
9.7 实现周报发送到 IM
9.8 实现周报列表页面
9.9 实现周报详情页面
9.10 实现手动生成周报
9.11 实现定时生成周报
```

### 验收标准

```text
可以手动生成本周周报
可以定时生成周报
周报包含采集次数、成功率、异常事件、处置记录、风险建议
周报可以在后台查看
周报可以发送到 IM
```

---

## 阶段 10：Post-v1 Agentic Mode 架构重构

目标：商业 v1 验收通过后，立即启动 Agentic Mode 架构重构。该阶段不是把自由 shell Agent 直接交付给客户，而是将 v1 已验证的 Collector、Rule Engine、AI Analyzer、Approval、Playbook Executor、Notification 和 Guard check 抽象为 Ops Agent Runtime 可调用的 Tools，并建立 Agent session / step / tool call / policy decision / human approval 的统一轨迹模型。

第一版仍保持安全边界：不开放自由 shell Agent，不让 AI 直接拥有裸执行权。

### 任务

```text
10.1 新增 Agent / Tool / Service / Worker / Guard 架构边界文档
10.2 设计 Ops Agent Runtime 模块边界
10.3 设计 ops_agent_sessions 表
10.4 设计 ops_agent_steps 表
10.5 设计 agent_tool_calls 表
10.6 设计 agent_policy_decisions 表
10.7 将 Collector 抽象为 Agent Tool
10.8 将 Rule Engine 抽象为 Agent Tool
10.9 将 AI Analyzer 抽象为 Agent Tool
10.10 将 Approval 抽象为 Agent Tool
10.11 将 Playbook Executor 抽象为 Agent Tool
10.12 将 Notification 抽象为 Agent Tool
10.13 将 Guard check 抽象为 Agent Tool
10.14 实现 Agentic R0：观察与诊断 Agent
10.15 实现 Agentic R1：Playbook-only Agent
10.16 为 Agentic R2+ 预留命令风险分级、审批、沙箱和 Guard 强校验接口
10.17 实现 Agent Session / Step 审计页面
10.18 实现 Prompt Injection 防护提示词和日志证据隔离
10.19 实现输出截断与敏感信息过滤
```

### Agentic Mode 分级

```text
Agentic R0：观察与诊断 Agent
- 只读工具调用
- 自动采集补充证据
- 自动生成诊断路径
- 不执行变更

Agentic R1：Playbook-only Agent
- Agent 可以推荐和编排 R1 Playbook
- 执行仍必须审批
- 只允许签名 Playbook

Agentic R2+：受控命令 Agent
- 后续版本进入
- 必须有命令风险分级、审批、沙箱、Guard 强校验和完整审计
```

### R2+ 默认禁止命令

```text
rm -rf /
mkfs
fdisk
iptables -F
nft flush ruleset
curl | sh
wget | sh
chmod 777 /
useradd
usermod
ssh-keygen
reboot
shutdown
```

### 验收标准

```text
v1 代码仍不开放自由 shell Agent
Ops Agent Runtime 边界清晰
Collector / Rule / Analyzer / Approval / Playbook / Notification / Guard check 可作为 Agent Tools
Agentic R0 可以自动补充证据并生成诊断路径
Agentic R1 可以推荐和编排 R1 Playbook，但执行必须审批
Agentic R2+ 只保留接口和策略设计，不在 v1 后第一轮重构中默认开放
每一步都有 Agent Session / Step / Tool Call 审计
```

---

## 阶段 11：授权完整性增强

目标：将授权校验绑定到核心链路，提高绕过成本。

### 任务

```text
11.1 实现 Rust License Guard 基础服务
11.2 实现 token 签名校验
11.3 实现 feature gate API
11.4 实现 asset limit API
11.5 实现 package signature verify API
11.6 center backend 接入 guard
11.7 Scheduler 执行前校验授权
11.8 AI Analyzer 调用前校验授权
11.9 SSH Executor 执行前校验授权
11.10 Asset Manager 新增资产前校验额度
11.11 Playbook / rule package 加载前校验签名
11.12 授权异常时功能降级
```

### Guard API

```text
check_license()
check_feature(feature_name)
check_asset_limit(current_asset_count)
verify_package_signature(package_path)
verify_playbook_signature(playbook_path)
heartbeat_status()
```

### 验收标准

```text
License 无效时无法执行采集任务
License 无效时无法调用 AI Analyzer
License 无效时无法执行 Playbook
资产数超过授权限制时无法新增资产
规则包签名无效时拒绝加载
Playbook 包签名无效时拒绝加载
```

---

## 阶段 12：打包部署

目标：形成可交付安装包。

### 任务

```text
12.1 完善 Dockerfile
12.2 完善 docker-compose.yaml
12.3 初始化数据库脚本
12.4 初始化默认管理员
12.5 初始化默认规则
12.6 初始化默认 Playbook
12.7 编写 install.sh
12.8 编写 uninstall.sh
12.9 编写 .env 模板
12.10 编写部署文档
12.11 编写升级文档
12.12 打包 release tar.gz
```

### 验收标准

```text
新机器上可以通过 install.sh 安装
安装过程中要求输入 license key
安装后可以访问本地后台
可以激活授权
可以添加资产
可以完成采集、分析、审批、执行、周报闭环
```

---

## 5. MVP 演示场景

MVP 必须能完整演示以下场景。

### 场景 1：授权激活

```text
云端创建客户和 License
本地安装中心服务
输入 license key 激活
云端看到安装实例
云端看到 heartbeat
本地后台显示授权有效
```

### 场景 2：SSH 采集

```text
添加一台 Linux + Nginx 资产
配置 SSH 凭据
测试 SSH 成功
手动执行采集任务
查看采集运行记录
查看采集到的日志事件
```

### 场景 3：异常检测

```text
制造 Nginx 5xx 或 error.log 异常
采集任务执行
规则命中
生成 Incident
后台展示异常证据
```

### 场景 4：AI 分析

```text
点击 AI 分析
系统构造 Incident Context Package
调用外部 AI API
AI 返回结构化分析
后台展示根因判断和建议操作
```

### 场景 5：审批执行

```text
AI 推荐 nginx_config_test 和 nginx_reload
系统生成审批请求
用户在后台或 IM 中同意
系统通过 SSH 执行 nginx -t
通过后执行 systemctl reload nginx
记录 stdout/stderr/exit_code
Incident 状态更新
```

### 场景 6：周报

```text
手动生成周报
周报包含资产、采集、异常、执行、建议
周报可在后台查看
周报可发送到 IM
```

---

## 6. Codex 协作方式

### 6.1 每次给 Codex 的任务格式

建议每次任务都使用固定格式：

```text
任务名称：
目标：
上下文文件：
需要修改的目录：
输入：
输出：
限制：
验收标准：
不要做：
```

### 6.2 示例任务

```text
任务名称：实现本地资产管理 API

目标：
在 center/backend 中实现 assets 的 CRUD API。

上下文文件：
- docs/system_design.md
- docs/execution_plan.md

需要修改的目录：
- center/backend/app/models
- center/backend/app/schemas
- center/backend/app/api
- center/backend/app/services
- center/backend/alembic

输入：
资产字段包括 asset_id、hostname、ip、asset_type、os_type、vendor、credential_id、tags、last_seen_at、health_status。

输出：
- SQLAlchemy model
- Pydantic schema
- FastAPI router
- service layer
- migration
- basic tests

限制：
不要实现 SSH 连接测试。
不要实现前端页面。

验收标准：
- pytest 通过
- alembic migration 可执行
- GET /api/assets 返回分页列表
- POST /api/assets 可以创建资产
```

### 6.3 Codex 开发顺序

建议按以下顺序交给 Codex：

```text
1. 工程骨架
2. 数据库基础模型
3. 云端授权 API
4. 本地授权激活
5. 用户和权限
6. 资产管理
7. SSH 凭据管理
8. SSH 连通性测试
9. 采集模板和采集任务
10. 日志事件模型
11. 规则检测
12. Incident 管理
13. AI Analyzer
14. Playbook 加载
15. 审批执行
16. IM 通知
17. 周报
18. Post-v1 Agentic Mode 架构重构
19. Rust License Guard
20. 打包部署
```

---

## 7. 测试策略

### 7.1 单元测试

覆盖：

```text
License token 校验
权限校验
SSH 命令风险分类
Playbook 参数校验
规则匹配
Incident 聚合
AI 输出解析
周报数据聚合
```

### 7.2 集成测试

覆盖：

```text
License 激活和 heartbeat
资产添加和 SSH 测试
采集任务执行
日志转 Incident
Incident 调用 AI
AI 推荐 Playbook
审批后执行 Playbook
执行审计写入
周报生成
```

### 7.3 安全测试

覆盖：

```text
无授权访问 API
越权审批
命令注入
危险命令识别
凭据明文泄露
AI 日志 prompt injection
license token 篡改
Playbook 签名篡改
```

---

## 8. 里程碑计划

### M0：工程骨架完成

交付物：

```text
monorepo
center backend
cloud backend
guard skeleton
frontends skeleton
docker-compose dev
```

### M1：授权注册闭环

交付物：

```text
云端 License 管理
本地激活
heartbeat
授权状态展示
```

### M2：本地资产与采集闭环

交付物：

```text
资产管理
SSH 凭据管理
SSH 测试
日志采集
采集记录
```

### M3：异常分析闭环

交付物：

```text
规则检测
Incident
AI Analyzer
AI 分析记录
```

### M4：审批执行闭环

交付物：

```text
Playbook
审批
SSH 执行
执行审计
IM 通知
```

### M5：周报与交付版

交付物：

```text
周报
Docker Compose 部署
安装脚本
演示环境
```

### M6：商业 v1 确定性闭环交付

交付物：

```text
采集
规则 Incident
AI 分析
审批
R1 Playbook 执行
审计
周报
授权与 Guard
Docker Compose 交付
```

### M7：Post-v1 Agentic Refactor

交付物：

```text
Ops Agent Runtime
Agent Tool Registry
Agent Session / Step / Tool Call 审计
Agentic R0 观察与诊断 Agent
Agentic R1 Playbook-only Agent
Agentic R2+ 策略接口预留
```

---

## 9. 第一版验收清单

第一版可交付前，必须满足：

```text
[x] 云端可创建 License
[x] 本地可注册激活
[x] 本地可定时 heartbeat
[ ] 本地后台可登录
[ ] 本地可管理用户和角色
[x] 本地可添加资产
[x] 本地可配置 SSH 凭据
[x] 本地可测试 SSH 连接
[x] 本地可通过 SSH 采集 Linux 日志
[x] 本地可通过 SSH 采集 Nginx 日志
[x] 本地可生成 Incident
[x] 本地可调用外部 AI API
[x] AI 输出结构化保存
[x] 本地可生成审批请求
[x] 用户可同意或拒绝
[x] 同意后可执行 nginx reload Playbook
[x] 执行过程有审计和验证结果
[x] 可发送 IM 群机器人通知
[ ] 可通过飞书/钉钉/企业微信进行真实双向对话
[x] 可手动生成周报
[ ] 可定时生成并发送周报
[ ] Guard 已作为独立安全边界接入核心链路
[x] Docker Compose 一键启动
```

当前详细产品化设计和实施任务见：

- `docs/superpowers/specs/2026-07-10-product-hardening-design.md`
- `docs/superpowers/plans/2026-07-10-product-hardening.md`

---

## 10. 后续增强路线

第一版之后可以增强：

```text
1. 更多网络设备 SSH 模板
2. Syslog 接入
3. SNMP 接入
4. Post-v1 Agentic Mode 架构重构
5. K8s 巡检
6. 数据库巡检
7. 更多 Playbook
8. 多模型 AI Provider
9. 更强的 Agentic R2+ 受控命令能力
10. 规则包市场
11. Playbook 包管理
12. 离线授权
13. 高可用部署
14. 多租户云端管理
15. 商业统计报表
```

---

## 11. 当前推荐启动任务

建议第一个交给 Codex 的任务：

```text
任务名称：初始化 AI 运维助手 monorepo 工程骨架

目标：
创建 aiops 项目基础目录，初始化 center/backend、cloud/backend、guard、center/frontend、cloud/frontend 和 deploy/docker-compose。

输出：
- 可运行的 FastAPI center backend
- 可运行的 FastAPI cloud backend
- 可编译的 Rust guard skeleton
- 可启动的两个前端 skeleton
- docker-compose 开发环境
- README.md
- docs 目录

验收标准：
- docker-compose up 可以启动 PostgreSQL、center backend、cloud backend
- center /health 正常
- cloud /health 正常
- guard cargo build 通过
- 前端 npm install && npm run dev 通过
```
