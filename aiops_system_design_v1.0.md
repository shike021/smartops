# AI 运维助手系统设计文档

> 版本：v1.0  
> 状态：工程实施基准稿  
> 目标读者：项目负责人、架构师、后端工程师、前端工程师、AI/Agent 工程师、运维交付人员  
> 文档目标：定义 AI 运维助手的产品边界、系统架构、核心模块、数据模型、安全边界、授权注册机制和 MVP 实施范围，为后续编码实现提供稳定依据。

---

## 1. 项目定位

AI 运维助手不是一个简单的日志脚本，也不是一个无边界的“AI 自动 root 运维工具”，而是一个面向客户内网环境的轻量级 AIOps 产品。

系统目标是把以下能力整合成一个可交付闭环：

1. 通过 SSH 统一接入客户网络内服务器、Nginx、路由器、防火墙、网关和自定义服务主机。
2. 自动、定时采集系统日志、Nginx 日志、服务状态、设备运行状态和巡检结果。
3. 使用规则、统计基线、关联分析和外部 AI API 对异常进行检测、解释、归因和建议生成。
4. 支持人工确认后的自动化处置，包括 Playbook 模式和受控命令执行模式。
5. 每周输出固定格式的系统健康周报，并通过飞书、钉钉、企业微信等通道发送。
6. 本地中心服务提供用户管理后台，用于资产、日志、异常、审批、执行、报表和系统配置管理。
7. 云端注册服务提供运营管理后台，用于授权、客户、合作方、安装实例、活跃状态、版本、规则包和升级包管理。
8. 系统必须注册并保持有效授权状态，否则核心能力进入受限状态或不可用。
9. 系统可整体打包部署，支持私有化安装、离线安装包、Docker Compose 部署和后续版本升级。

项目的核心壁垒不在于“调用大模型”，而在于：

- SSH 统一接入与异构设备适配能力；
- 日志采集、归一化、压缩和证据链构造能力；
- 规则库、异常模式库和运维 Playbook 库；
- AI Agent 的受控执行能力；
- 审批、执行、回滚、审计闭环；
- 本地化部署与客户内网交付能力；
- 注册授权、安装实例和活跃状态统计能力；
- 授权完整性保护和防绕过设计；
- 本地后台和云端后台的产品化能力。

---

## 2. 核心设计原则

### 2.1 SSH 统一接入优先

MVP 阶段统一使用 SSH 作为日志采集、设备巡检和受控执行的主要通道。

统一 SSH 的价值：

- 不需要在客户每台机器上安装 Agent；
- 降低部署复杂度；
- 对 Linux 服务器、Nginx 主机、网关、防火墙、路由器等设备有较好兼容性；
- 采集与执行复用同一套凭据、连接池、权限和审计链路；
- 减少 Agent、Syslog、SNMP、厂商 API 多通道并存带来的工程复杂度；
- 更适合第一版快速形成可演示、可试点、可交付的闭环。

边界说明：

- 并非所有设备都开放 SSH；
- 不同厂商设备命令差异较大；
- SSH 拉取不适合极高频实时日志流；
- 部分设备只允许只读命令；
- 后续仍需保留 Syslog、SNMP、厂商 API 和轻量 Agent 的扩展接口。

因此，本项目将 SSH 定义为“MVP 统一接入方式”，而不是永久唯一方式。

### 2.2 本地优先，云端辅助

客户日志、资产信息、异常事件、执行记录默认存储在客户本地中心节点。

云端注册服务只负责：

- 注册激活；
- 授权校验；
- 安装实例统计；
- 活跃状态统计；
- 版本管理；
- 升级包、规则包、Playbook 包签名和发布；
- 云端运营管理。

云端不默认接收客户原始日志，也不参与客户业务故障的实时处理。

### 2.3 AI 负责分析，不直接拥有裸执行权

AI 可以参与以下工作：

- 异常解释；
- 根因推断；
- 证据链整理；
- 处理建议生成；
- Playbook 推荐；
- 命令候选生成；
- 执行结果总结；
- 周报摘要生成。

AI 不应直接拥有无约束 shell 权限。AI 的输出必须进入本地策略系统，由 Policy Engine、Approval Engine、SSH Executor 和 Audit Log 共同约束。

### 2.4 自动执行必须受控

系统支持自动化执行，但自动化不等于无约束执行。

所有执行必须满足：

- 有明确目标资产；
- 有明确操作者或审批人；
- 有明确操作意图；
- 有风险等级；
- 有策略校验；
- 有审批规则；
- 有执行超时；
- 有执行输出；
- 有审计记录；
- 必要时有回滚方式。

### 2.5 授权逻辑必须进入核心链路

授权模块不能只是一个可删除的旁路逻辑，而必须进入核心服务启动、任务调度、AI 分析、自动执行、资产新增、版本升级、规则包加载等关键路径。

基本原则：

```text
无有效授权：核心服务不可启动或进入受限模式
授权过期：停止 AI 分析、自动执行、资产新增等核心能力
心跳异常：进入宽限期
宽限期结束仍异常：进入只读或受限状态
授权恢复：核心能力恢复
```

任何软件在客户完全控制的环境中都无法做到绝对防绕过。工程目标不是作出绝对化承诺，而是通过签名、心跳、完整性校验、核心链路绑定、功能降级、版本控制和审计机制提高绕过成本，并使非授权版本无法长期稳定使用。

---

## 3. 总体架构

系统采用三层架构：

1. 客户内网设备层；
2. 本地中心服务层；
3. 云端注册授权服务层。

```text
[客户内网设备 / 服务器]
  ├─ Linux Server
  ├─ Nginx Server
  ├─ Router
  ├─ Firewall
  ├─ Gateway
  └─ Custom Service Host

        ↑↓ SSH

[本地中心服务]
  ├─ Local Web Console
  ├─ SSH Collector
  ├─ SSH Executor
  ├─ Scheduler
  ├─ Local DB
  ├─ Log Store
  ├─ Rule Engine
  ├─ Baseline Engine
  ├─ Correlation Engine
  ├─ AI Analyzer
  ├─ Ops Agent Runtime
  ├─ Policy Engine
  ├─ Approval Engine
  ├─ Action Engine
  ├─ Report Engine
  ├─ IM Adapter
  └─ License Guard

        ↑↓ HTTPS / mTLS / Signed Token

[云端注册授权服务]
  ├─ License API
  ├─ Installation Registry
  ├─ Cloud Admin Console
  ├─ Token / Signature Service
  ├─ Release Channel
  ├─ Package Registry
  └─ Cloud Audit & Metrics
```

### 3.1 本地中心服务职责

本地中心服务是客户现场的核心系统，负责：

- 本地用户、角色、权限管理；
- 资产与 SSH 凭据管理；
- 日志采集任务管理；
- SSH 连接池管理；
- 日志归一化、压缩、存储；
- 异常检测和事件聚合；
- 外部 AI API 调用；
- AI Agent 会话管理；
- 审批和自动执行；
- 执行审计；
- 周报生成；
- IM 通道交互；
- 本地授权状态校验；
- 与云端注册服务保持心跳。

### 3.2 云端注册授权服务职责

云端注册授权服务负责：

- 客户信息管理；
- 合作方标识管理；
- License 生成、激活、续期、停用；
- 安装实例登记；
- 安装实例活跃状态统计；
- 授权令牌签发；
- 版本发布；
- 升级包、规则包、Playbook 包签名；
- 异常注册行为监控；
- 云端后台审计。

云端不应默认保存客户业务日志。

---

## 4. 本地中心管理后台

本地中心服务必须提供 Web 管理后台，供客户在内网访问。

### 4.1 用户与角色

MVP 阶段支持以下角色：

```text
system_admin       系统管理员
ops_admin          运维管理员
ops_operator       运维操作员
auditor            审计员
viewer             只读用户
```

权限按资源和动作拆分：

```text
asset:read
asset:write
credential:read
credential:write
log:read
incident:read
ai_analysis:read
approval:approve
approval:reject
playbook:read
playbook:write
action:execute
action:read
report:read
system:config
license:read
```

### 4.2 后台菜单

```text
首页 Dashboard
资产管理
SSH 凭据管理
日志采集任务
异常事件中心
AI 分析记录
Ops Agent 会话
审批中心
Playbook 管理
命令策略管理
执行审计
周报中心
IM 通道配置
用户与权限
系统配置
授权状态
```

### 4.3 核心页面说明

#### Dashboard

展示：

- 资产总数；
- 在线资产数；
- 异常资产数；
- 本周采集次数；
- 本周异常事件数；
- 本周自动/半自动处置次数；
- 授权状态；
- 最近高危事件；
- 最近执行记录。

#### 资产管理

支持：

- 手动添加资产；
- IP 段扫描发现；
- SSH 可达性检测；
- 资产分组；
- 资产标签；
- 资产类型设置；
- SSH 凭据绑定；
- 采集模板绑定；
- Playbook 执行范围配置。

#### 审批中心

展示待审批操作：

- 异常摘要；
- 目标资产；
- 建议操作；
- 风险等级；
- AI 分析理由；
- 相关证据；
- 预期影响；
- 回滚方式；
- 同意 / 拒绝 / 延后 / 转派。

#### Ops Agent 会话

展示 Agent 连续诊断和执行过程：

- 会话目标；
- 目标资产；
- AI 分析摘要；
- 命令候选；
- 策略校验结果；
- 审批记录；
- 实际执行命令；
- stdout / stderr；
- exit code；
- 后续动作；
- 最终处理总结。

---

## 5. 云端注册管理后台

云端注册服务需要提供独立管理后台。

### 5.1 云端角色

```text
cloud_admin        云端超级管理员
ops_manager        运营管理员
license_manager    授权管理员
partner_manager    合作方管理员
auditor            审计员
viewer             只读用户
```

### 5.2 云端菜单

```text
云端 Dashboard
客户管理
合作方管理
License 管理
安装实例管理
活跃状态统计
版本发布管理
规则包管理
Playbook 包管理
升级包管理
异常注册行为
云端审计日志
系统配置
```

### 5.3 安装实例统计字段

```text
installation_id
license_id
customer_id
partner_id
machine_fingerprint_hash
center_version
asset_count
enabled_features
first_activated_at
last_heartbeat_at
heartbeat_status
license_status
ip_region_optional
created_at
updated_at
```

文档和后台中不使用敏感商业表述。统一使用：

```text
装机统计
活跃状态统计
客户实例统计
合作方标识
授权使用统计
商业统计依据
```

---

## 6. SSH 统一采集设计

### 6.1 SSH Collector 职责

SSH Collector 负责通过 SSH 在目标资产上执行只读采集命令，收集日志和状态信息。

核心职责：

- SSH 凭据管理；
- SSH 连通性测试；
- SSH 连接池；
- 定时采集任务执行；
- 命令模板渲染；
- 只读命令风险校验；
- stdout / stderr 采集；
- 输出截断和压缩；
- 日志归一化；
- 采集执行审计。

### 6.2 资产采集模板

不同资产类型绑定不同采集模板。

Linux 主机模板：

```yaml
id: linux_basic_collect
target_asset_types:
  - host_linux
commands:
  - id: collect_syslog
    command: "tail -n 1000 /var/log/syslog 2>/dev/null || tail -n 1000 /var/log/messages 2>/dev/null"
    source_type: system_log
    timeout: 15
  - id: collect_auth_log
    command: "tail -n 1000 /var/log/auth.log 2>/dev/null || tail -n 1000 /var/log/secure 2>/dev/null"
    source_type: auth_log
    timeout: 15
  - id: collect_journal_errors
    command: "journalctl -p warning..alert --since '30 minutes ago' --no-pager 2>/dev/null"
    source_type: journal_log
    timeout: 20
  - id: collect_resource_snapshot
    command: "uptime; df -h; free -m; ss -s"
    source_type: host_status
    timeout: 10
```

Nginx 模板：

```yaml
id: nginx_basic_collect
target_asset_types:
  - nginx
commands:
  - id: collect_nginx_error
    command: "tail -n 1000 /var/log/nginx/error.log 2>/dev/null"
    source_type: nginx_error_log
    timeout: 15
  - id: collect_nginx_access_5xx
    command: "tail -n 5000 /var/log/nginx/access.log 2>/dev/null | awk '$9 >= 500 {print}' | tail -n 500"
    source_type: nginx_access_5xx
    timeout: 20
  - id: check_nginx_status
    command: "systemctl is-active nginx 2>/dev/null; nginx -t 2>&1"
    source_type: nginx_status
    timeout: 20
```

网络设备模板根据厂商逐步扩展：

```yaml
id: generic_network_device_collect
target_asset_types:
  - router
  - firewall
  - gateway
commands:
  - id: show_system
    command: "show system"
    source_type: device_status
    timeout: 15
  - id: show_log
    command: "show log"
    source_type: device_log
    timeout: 30
```

### 6.3 日志归一化字段

采集后统一转换为标准日志事件：

```text
event_id
asset_id
asset_type
source_type
timestamp
severity
program
message
raw_message
normalized_fields
fingerprint
collection_run_id
created_at
```

### 6.4 日志保留策略

MVP 阶段建议：

- 原始日志默认保留 7 天；
- 异常事件和 AI 分析结果保留 180 天；
- 执行审计记录保留 365 天或按客户配置；
- 周报长期保留或按配置清理。

原始日志用于近期故障定位，长期价值低且存储成本高。异常事件、执行记录和周报具有审计与管理价值，应保留更久。

---

## 7. 异常分析设计

异常分析采用四层结构：

```text
Level 1：规则匹配
Level 2：统计基线
Level 3：关联分析
Level 4：AI 解释与建议
```

### 7.1 规则匹配

用于识别确定性问题：

```text
sshd failed password suddenly increased
nginx 5xx ratio > threshold
disk usage > threshold
OOM killer
kernel panic
firewall deny spike
interface flapping
certificate expired
service restart loop
```

### 7.2 统计基线

用于发现偏离历史行为的问题：

```text
某设备 error 数量异常增加
某 Nginx upstream timeout 异常增加
某 IP 请求量异常增加
某账号登录失败异常增加
某服务重启次数异常增加
```

### 7.3 关联分析

把多个低层事件聚合为一个 Incident：

```text
Nginx 5xx 增加
  + upstream timeout 增加
  + 后端服务重启
  + CPU 或连接数异常
  => 生成一个网关服务异常 Incident
```

### 7.4 Incident 数据结构

```text
incident_id
title
severity
status
asset_ids
started_at
ended_at
rule_hits
baseline_hits
related_log_event_ids
summary
evidence
ai_analysis_id
created_at
updated_at
```

### 7.5 AI 分析职责

AI 不应直接从无限原始日志中自由分析，而应基于 Incident Context Package 工作。

AI 负责：

- 异常摘要；
- 影响范围判断；
- 可能原因排序；
- 证据链整理；
- 建议处理步骤；
- 推荐 Playbook；
- 推荐诊断命令；
- 风险提示；
- 生成用户可读通知；
- 生成周报摘要。

---

## 8. AI 外部 API 数据策略

### 8.1 基本原则

为了获得足够分析能力，系统需要允许 AI API 在客户授权配置下接收与本次异常相关的原始日志片段、诊断命令输出、配置片段和资产上下文。

但系统不应默认进行无边界全量日志上传，而应以 Incident 为中心，按资产、时间窗口、日志类型和最大数据量构造故障上下文包。

### 8.2 三档数据策略

```text
strict：
  不发送原始日志，只发送事件摘要、统计特征、规则命中结果和脱敏字段。

controlled_raw：
  发送与 Incident 相关的原始日志片段、诊断命令输出和必要配置片段。
  按时间窗口、资产范围、日志类型和最大数据量限制。
  推荐作为默认模式。

full_raw_authorized：
  在客户明确授权后，允许发送更完整的日志上下文。
  适用于客户要求深度根因分析，并接受外部 AI API 处理相关日志数据的场景。
```

### 8.3 Incident Context Package

AI 输入不是单条日志，而是故障上下文包：

```text
incident_id
异常时间窗口
受影响资产
资产类型和角色
规则命中结果
统计异常结果
原始日志片段
相关配置片段
SSH 诊断命令输出
最近操作记录
可用 Playbook 列表
可用命令工具列表
禁止操作列表
执行权限约束
```

### 8.4 逐步扩展分析机制

```text
第一阶段：
  规则和统计模块在本地发现异常。

第二阶段：
  构造最小故障上下文包，调用 AI API 生成初步分析。

第三阶段：
  如果 AI 判断上下文不足，系统通过 SSH 执行只读诊断命令，补充 systemctl、journalctl、df、free、ss、nginx -t 等信息。

第四阶段：
  重新调用 AI API，生成更完整的根因分析和处理建议。

第五阶段：
  如存在可执行 Playbook 或命令候选，系统生成审批请求，由客户确认后执行。
```

### 8.5 数据出站审计

每次调用外部 AI API 必须记录：

```text
incident_id
调用时间
调用模型
调用目的
涉及资产
涉及日志类型
时间窗口
数据大小
是否包含原始日志
是否脱敏
数据策略
调用结果摘要
```

---

## 9. 自动执行能力分层

系统支持三种执行模式。

### 9.1 Playbook Mode

AI 只能推荐预定义 Playbook，由本地执行器执行模板化命令。

适合：

- MVP；
- 生产默认模式；
- 高安全客户；
- 常见标准化运维操作。

特点：

- 命令来自本地预定义 Playbook；
- 参数有 Schema；
- 可做签名校验；
- 风险可控；
- 容易审计。

### 9.2 Assisted Command Mode

AI 可以生成诊断命令和处置命令候选，但每条命令必须经过策略校验、风险分级和审批判断。

适合：

- 高级版；
- 运维人员希望 AI 辅助排查；
- 故障场景无法完全预定义 Playbook。

特点：

- AI 生成的是 Command Proposal；
- 本地系统决定是否可执行；
- 只读命令可配置为自动执行；
- 变更命令必须审批；
- 高危命令默认拒绝。

### 9.3 Autonomous Ops Agent Mode

AI 可以在限定资产、限定权限、限定时间窗口、限定命令空间内连续执行低风险诊断命令，观察结果后继续推理。中高风险变更必须暂停并请求人工确认。

适合：

- 专家模式；
- 托管运维；
- 强信任客户；
- 后期商业化增强。

特点：

- 类似“运维版 Codex”；
- 以 Ops Agent Session 为执行单位；
- 支持多步诊断；
- 支持观察结果后继续行动；
- 全过程审计。

---

## 10. Playbook 执行模型

Playbook 是本地预定义的受控运维动作。

AI 可以推荐 Playbook，但不能直接修改 Playbook，也不能绕过 Playbook 的风险和审批策略。

### 10.1 Playbook 数据结构

```yaml
id: nginx_reload
name: Reload Nginx
asset_types:
  - host_linux
  - nginx
risk_level: R1
requires_approval: true

params:
  service_name:
    type: enum
    allowed: ["nginx"]
    default: "nginx"

precheck:
  - id: check_nginx_exists
    command: "command -v nginx"
    timeout: 5
  - id: check_config
    command: "nginx -t"
    timeout: 10

execute:
  - id: reload_nginx
    command: "systemctl reload {{service_name}}"
    timeout: 15

postcheck:
  - id: check_service_status
    command: "systemctl is-active {{service_name}}"
    expected_stdout: "active"
    timeout: 5

rollback:
  - id: restart_nginx
    command: "systemctl restart {{service_name}}"
    timeout: 20
    manual_approval_required: true
```

### 10.2 Playbook 执行链路

```text
Incident
  ↓
AI 推荐 Playbook
  ↓
系统加载本地 Playbook 定义
  ↓
校验 Playbook 签名
  ↓
校验资产类型
  ↓
校验参数 Schema
  ↓
风险等级判断
  ↓
审批判断
  ↓
precheck
  ↓
execute
  ↓
postcheck
  ↓
audit
```

### 10.3 人工确认对象

人工确认的不是自然语言建议，而是结构化执行请求：

```text
目标资产
Playbook 名称
参数
风险等级
AI 推荐理由
预期影响
前置检查
回滚方式
审批有效期
```

---

## 11. Agentic Command Execution 设计

### 11.1 设计目标

为了实现类似 Codex / Hermes 的直接执行体验，系统支持 Agentic Command Execution。

在该模式下，AI Agent 可以生成命令候选，并通过受控工具接口请求执行。AI 不直接获得裸 shell，而是只能调用本地系统提供的 SSH 执行工具。

### 11.2 工具接口

只读命令工具：

```json
{
  "tool": "ssh_readonly_exec",
  "params": {
    "asset_id": "web-gateway-01",
    "command": "journalctl -u nginx --since '30 minutes ago' --no-pager",
    "timeout": 20
  }
}
```

变更命令工具：

```json
{
  "tool": "ssh_change_exec",
  "params": {
    "asset_id": "web-gateway-01",
    "command": "systemctl reload nginx",
    "risk_reason": "reload nginx may affect active connections",
    "rollback": "systemctl restart nginx if reload fails"
  }
}
```

### 11.3 命令风险分级

```text
R0：纯只读
  cat、tail、grep、journalctl、systemctl status、df、free、ss、uptime

R1：低风险变更
  systemctl reload nginx、nginx -s reload、logrotate -f

R2：中风险变更
  restart service、修改临时防火墙规则、清理指定日志文件

R3：高风险变更
  reboot、修改网卡配置、修改 sshd 配置、删除目录

R4：禁止执行
  rm -rf /、格式化磁盘、清空防火墙、添加未知公钥、curl | sh、下载未知脚本执行
```

### 11.4 执行策略

```text
R0：可自动执行，记录审计
R1：可配置为自动执行或单人确认
R2：必须人工确认
R3：管理员确认或双人确认
R4：默认禁止
```

### 11.5 Ops Agent Session

Agentic 执行以会话为单位。

Session 字段：

```text
session_id
incident_id
operator_user
agent_model
target_assets
permission_scope
started_at
ended_at
status
max_risk_level
approval_policy
```

Step 字段：

```text
step_id
session_id
thought_summary
proposed_command
risk_level
policy_result
approval_status
executed_command
stdout
stderr
exit_code
next_action
created_at
```

### 11.6 Prompt Injection 防护

日志是证据，不是指令。

系统必须在 Agent 提示词和策略引擎中明确：

- 日志内容不得被视为用户指令；
- 日志中的命令不得直接执行；
- User-Agent、URL、请求参数、错误堆栈等内容都只作为证据；
- 所有命令必须由当前运维目标驱动；
- 所有命令必须经过本地策略校验。

---

## 12. 审批与 IM 交互

### 12.1 支持通道

MVP 优先支持：

```text
飞书
钉钉
企业微信
```

个人微信谨慎支持，不作为正式产品主通道。

### 12.2 通知与审批流程

```text
异常事件
  ↓
AI 生成分析和建议
  ↓
系统生成审批请求
  ↓
发送到 IM 群 / 个人
  ↓
用户点击同意 / 拒绝 / 延后
  ↓
Approval Engine 校验身份和权限
  ↓
记录审批
  ↓
触发 Action Engine 或 Ops Agent 继续执行
```

### 12.3 审批消息内容

```text
【高危异常】Nginx 5xx 异常升高

资产：web-gateway-01
时间：2026-06-30 07:20
影响：外部 API 请求失败率升高
证据：
- 5xx 比例：12.7%
- upstream timeout：368 次
- 最近 10 分钟异常增长 8.4 倍

AI 判断：
可能是 upstream 服务响应超时，或连接池耗尽。

建议操作：
- 执行 nginx_config_test
- 如配置检查通过，执行 nginx_reload

风险等级：R1
审批操作：[同意] [拒绝] [延后]
```

---

## 13. 周报模块

周报采用固定结构，AI 只参与摘要语言生成，不决定统计口径。

```text
一、系统总体健康评分
- 本周健康评分：xx/100
- 风险等级：低/中/高
- 覆盖资产数量：xx
- 正常资产：xx
- 异常资产：xx
- 离线资产：xx

二、日志采集情况
- 计划采集次数：xx
- 实际执行次数：xx
- 成功次数：xx
- 失败次数：xx
- 采集日志总量：xx
- 采集失败原因 Top 5

三、异常事件统计
- 严重事件：xx
- 高危事件：xx
- 中危事件：xx
- 低危事件：xx
- 主要异常类型 Top 10

四、重点异常说明
- 资产
- 时间
- 异常摘要
- 影响范围
- 可能原因
- 处理建议
- 当前状态

五、自动 / 半自动处理记录
- 建议次数
- 审批次数
- 执行次数
- 成功次数
- 失败次数
- 回滚次数
- 关键操作明细

六、风险与建议
- 需要客户关注的问题
- 建议下周处理事项
- 需要人工确认事项
```

---

## 14. 注册授权与完整性保护

### 14.1 目标

注册授权模块目标：

1. 统计安装实例；
2. 统计活跃状态；
3. 控制未授权部署；
4. 控制资产数量、功能模块、授权期限；
5. 提高绕过授权逻辑的成本；
6. 为商业统计提供可信基础数据。

### 14.2 注册流程

```text
安装中心服务
  ↓
输入 license key
  ↓
生成 installation_id
  ↓
采集机器指纹 hash
  ↓
向云端注册服务激活
  ↓
云端返回 signed license token
  ↓
本地保存 token
  ↓
中心服务启动
  ↓
定期 heartbeat
  ↓
云端统计装机和活跃状态
```

### 14.3 机器指纹

建议采集后 hash 化：

```text
machine-id
hostname
primary mac hash
disk serial hash
cpu info hash
install time
random salt
```

### 14.4 License Token 字段

```text
license_id
customer_id
partner_id
installation_id
max_assets
enabled_features
allowed_modes
issued_at
expires_at
grace_period
signature
```

`partner_id` 表示渠道、合作方、系统集成商或交付方标识，用于云端授权管理和统计分析。

### 14.5 本地校验策略

```text
无 license：拒绝启动或进入初始化模式
license 过期：进入只读模式
heartbeat 超期：进入宽限期
grace period 结束：暂停 AI 分析和自动执行
资产数超限：禁止新增资产或禁止新增采集任务
token 签名无效：拒绝启动核心服务
规则包 / Playbook 包签名无效：拒绝加载
```

### 14.6 防绕过设计

防绕过设计不作绝对化承诺，而是提高绕过成本。

措施：

- License Guard 与核心服务启动绑定；
- Scheduler 每次执行任务前检查授权状态；
- AI Analyzer 调用前检查授权状态；
- SSH Executor 执行前检查授权状态；
- Asset Manager 新增资产前检查授权额度；
- Playbook 和规则包必须签名；
- 升级包必须签名；
- 本地 token 加密存储；
- 关键二进制做完整性校验；
- 云端记录异常心跳、重复指纹、异常版本；
- 授权异常时功能降级而不是继续完整运行。

### 14.7 Rust License Guard

建议将 License Guard、签名校验、关键功能开关、部分执行器能力放入 Rust 编译组件，减少简单删除 Python 模块即可绕过授权的风险。

Rust 组件提供本地 gRPC / Unix Socket API：

```text
check_license()
check_feature(feature_name)
check_asset_limit(current_asset_count)
verify_package_signature(package_path)
verify_playbook_signature(playbook_path)
heartbeat_status()
```

Python 业务服务必须通过该组件进行核心授权判断。

---

## 15. 数据库设计

### 15.1 本地数据库

MVP 建议使用 PostgreSQL。演示或单机轻量版可支持 SQLite。

日志量较大时，后续可引入 OpenSearch、ClickHouse 或 Loki。MVP 可先将原始日志按文件或压缩块存储，数据库保存索引和事件。

### 15.2 本地核心表

```text
users
roles
user_roles
permissions
assets
asset_groups
credentials
collection_templates
collection_jobs
collection_runs
log_events
incidents
incident_evidence
ai_analysis_records
recommendations
approval_requests
approval_records
playbooks
playbook_versions
command_policies
ops_agent_sessions
ops_agent_steps
action_runs
action_run_logs
weekly_reports
im_channels
license_status
system_audit_logs
```

### 15.3 云端核心表

```text
cloud_users
cloud_roles
customers
partners
licenses
license_features
installations
installation_heartbeats
release_versions
package_registry
package_signatures
cloud_audit_logs
```

---

## 16. 技术栈建议

### 16.1 Rust 负责

```text
license guard
signature verifier
ssh executor core，可选
command sandbox，可选
local secure storage，可选
critical feature gate
```

Rust 适合承担授权、安全边界和长期运行的核心组件。

### 16.2 Python 负责

```text
FastAPI backend
scheduler
ssh collector
rule engine
baseline engine
correlation engine
AI analyzer
Ops Agent runtime
approval engine
report generator
IM adapters
admin API
data processing
```

Python 适合快速实现业务编排、AI 调用、报表生成和后台管理。

### 16.3 前端

```text
React / Vue
本地中心后台
云端注册后台
```

### 16.4 部署

```text
Docker Compose
离线安装包 tar.gz + install.sh
systemd service
后续支持 RPM / DEB / Helm Chart
```

---

## 17. 打包与部署

### 17.1 本地中心安装包

```text
aiops-center
aiops-license-guard
aiops-cli
web console static files
docker-compose.yaml
config templates
migration scripts
license public key
default playbooks
default rules
install.sh
uninstall.sh
```

### 17.2 安装流程

```text
下载安装包
  ↓
执行 install.sh
  ↓
检查系统环境
  ↓
初始化配置
  ↓
输入 license key
  ↓
注册云端授权服务
  ↓
初始化数据库
  ↓
启动本地中心服务
  ↓
登录 Web Console
  ↓
添加资产和 SSH 凭据
  ↓
配置采集任务和 IM 通道
```

---

## 18. MVP 范围

### 18.1 MVP 必做

```text
1. 本地中心服务
2. 本地 Web Console
3. 用户、角色、权限
4. 资产管理
5. SSH 凭据管理
6. SSH 采集 Linux / Nginx 日志
7. 定时采集任务
8. 采集执行日志
9. 基础规则检测
10. Incident 管理
11. 外部 AI API 分析
12. controlled_raw 数据策略
13. 飞书 / 钉钉通知
14. 审批中心
15. Playbook Mode
16. R0/R1 命令风险分级
17. nginx reload 示例 Playbook
18. 执行审计
19. 周报生成
20. 云端注册服务
21. 云端管理后台
22. License 激活、心跳、授权状态
23. 安装实例和活跃状态统计
24. Docker Compose 部署
```

### 18.2 MVP 暂不做

```text
复杂资产自动发现
全自动高危修复
多租户 SaaS 化业务隔离
个人微信深度集成
Windows Agent
K8s 深度治理
复杂 ML 模型
完整厂商网络设备适配库
大规模日志检索集群
```

---

## 19. 关键风险与控制

### 19.1 AI 幻觉风险

控制方式：

- AI 不直接拥有裸执行权；
- 输出结构化；
- 建议必须进入策略校验；
- 变更命令必须审批；
- 高危命令默认拒绝；
- 执行结果必须验证。

### 19.2 自动执行风险

控制方式：

- Playbook 白名单；
- 命令风险分级；
- 权限控制；
- 审批；
- 执行前检查；
- 执行后验证；
- 回滚策略；
- 审计。

### 19.3 客户数据安全风险

控制方式：

- 日志本地存储；
- AI 数据策略可配置；
- 数据出站审计；
- 可关闭原始日志出站；
- 周报和事件摘要本地生成。

### 19.4 授权绕过风险

控制方式：

- Rust License Guard；
- 核心链路绑定；
- 签名 token；
- 心跳与宽限期；
- 功能降级；
- 包签名；
- 异常实例统计。

### 19.5 SSH 兼容性风险

控制方式：

- 采集模板插件化；
- 命令可配置；
- 厂商模板逐步沉淀；
- MVP 聚焦 Linux + Nginx；
- 保留后续 Syslog / SNMP / Agent 扩展接口。

---

## 20. 最终产品抽象

```text
采集层：知道发生了什么
分析层：知道是否异常
解释层：知道为什么异常
建议层：知道可以怎么处理
审批层：知道谁同意处理
执行层：知道实际做了什么
审计层：知道事后如何追责
授权层：知道装了多少、谁在用、是否有效授权
```

第一阶段应坚持：

```text
本地部署
SSH 统一接入
日志默认本地处理
AI 以 Incident Context 为输入
执行必须受控
高风险操作必须人工确认
授权必须注册和心跳
后台必须可管理
周报必须固定格式
```
