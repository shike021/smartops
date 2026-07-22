# SmartOps 一级需求实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 SmartOps 从现有演示能力升级为可管理多类资产、凭据、批量录入、审计报告、邮件通知和云端托管模型的可交付产品。

**Architecture:** 中心端和云端分别维护 Alembic 迁移链；中心端功能按资产、凭据、导入、审计报告、通知模块拆分，云端独立维护 AI 供应商与许可证模型授权。前端保持现有 Ant Design 中文视觉系统，按布局、API 与页面拆分，并通过现有 REST 接口集成。

**Tech Stack:** FastAPI、SQLAlchemy 2、Alembic、PostgreSQL/SQLite、Redis/Dramatiq、React 18、Ant Design 5、TypeScript、Vite、pytest、Playwright、Docker Compose。

## Global Constraints

- 只保留系统管理员和运维人员两种中心端身份；运维人员负责日常运维和发起审批。
- 自定义资产平台只能“仅纳管”；只有内置适配器可声明“可巡检”或“可执行”。
- 批量录入仅支持资产名称、IP、登录账号和密码；密码必须直接进入加密凭据存储，不得写入资产、导入记录、审计、日志或导出。
- 旧 CSV/XLSX 导入接口仅为向后兼容保留，不再作为产品界面入口。
- 所有密钥使用 AES-256-GCM 封装；API、日志、审计和导出不得返回明文或密文。
- SMTP 配置和邮件正文仅保存在客户本地中心。
- AI 供应商 Key 只保存在云端；本地中心只显示模型别名、健康状态和可用状态。
- 客户本地中心的最终交付物必须是单文件 Linux amd64 安装包；客户不需要分别处理 Docker 镜像、Compose 文件、迁移脚本或零散压缩包。
- 保持现有资产字段 `ip`、`ssh_port`、`asset_type` 和 `/api/cloud/ai/analyze` 向后兼容。
- 本阶段不实现 OpenClaw、Codex、多 Agent、用户模型选择、微信/QQ/企微双向接入、多级审批、WebSSH、录像、文件传输或堡垒机代理。
- 新功能先在 LandUI 验收；通过后再备份并升级 97 云端与 98 本地中心。

---

### Task 1: 正式数据库迁移与升级工具

**Files:** center/cloud Alembic revisions、数据库 session、`scripts/migrate.sh`、分离部署 Compose/文档、迁移测试。

- [ ] 为当前中心端和云端 schema 建立可从空库升级的 Alembic 基线。
- [ ] 增加产品一级需求 schema 的正式 revision，并支持已有库 stamp 旧基线后升级。
- [ ] 生产请求移除 `create_all` 和临时 `ALTER TABLE`，SQLite 测试初始化继续可用。
- [ ] 增加中心端、云端独立迁移与升级前 `pg_dump`，测试命令和失败行为。

### Task 2: 资产平台、节点与资产 CRUD

- [ ] 测试并实现 `AssetPlatform`、`AssetNode`、资产平台/节点关联及旧类型映射。
- [ ] 实现平台、节点和资产 GET/POST/PATCH/DELETE，校验内置能力与树结构约束。
- [ ] 将资产管理页面改为树/类型树和资产表格，并提供资产详情六个页签框架。

### Task 3: 多类型凭据与资产账号绑定

- [ ] 测试并实现版本化凭据密文、旧密文兼容、停用和安全响应。
- [ ] 实现资产多账号绑定、默认账号约束、绑定保护删除与 SSH/协议连接测试。
- [ ] 完成账号凭据和资产详情绑定界面，所有危险操作二次确认。

### Task 4: 页面批量录入资产

- [ ] 实现页面表格批量输入资产名称、IP、登录账号和密码，默认创建 Linux/SSH 资产。
- [ ] 实现逐行校验、批内/库内重复与许可证额度校验；任何一行失败则整批不落库。
- [ ] 每行创建独立加密密码凭据和默认 SSH 绑定，API 与审计只返回资产 ID 和安全摘要。
- [ ] 从产品界面移除 CSV/XLSX 上传、模板下载和预检流程，旧接口继续兼容已有调用方。

### Task 5: 操作历史与报告

- [ ] 扩展统一审计字段并为关键实体补齐时间字段，旧数据标记为系统/历史数据。
- [ ] 实现操作历史筛选、详情和安全 CSV 导出。
- [ ] 周报仅统计目标自然周的发现问题数、处理问题数和人工操作记录，支持 Markdown/HTML、手工/定时生成和导出。

### Task 6: SMTP、通知策略与 Outbox

- [ ] 实现加密 SMTP 配置、无加密/STARTTLS/SMTPS、真实连接和测试邮件。
- [ ] 实现通知策略和收件组，覆盖高危事件、待审批、执行结果和周报。
- [ ] 实现持久邮件 Outbox、最多 4 次指数退避及发送审计，并完成通知设置页面。

### Task 7: 云端 AI 供应商与模型管理

- [ ] 实现加密 `AIProvider`、`AIModel`、许可证允许/默认模型关联和安全 CRUD。
- [ ] 导入旧环境变量配置，提供真实连接测试，失败模型不可设为默认。
- [ ] 保持分析 API 兼容并按许可证路由模型；本地只暴露安全模型状态。
- [ ] 完成云端模型管理页面和许可证模型授权界面。

### Task 8: 用户中心信息架构与全量验收

- [ ] 拆分中心端和云端超大入口文件，落地批准的十二项中心导航。
- [ ] 完成系统管理员/运维人员交互权限、中文状态与空错状态。
- [ ] 完成桌面、平板、手机 Playwright 验收，禁止横向漂移、溢出和重叠。
- [ ] 运行完整 pytest、双前端构建、amd64 镜像构建及 LandUI 全流程烟测。
- [ ] 输出 97/98 备份升级步骤；部署升级必须等待 LandUI 验收通过。

### Task 9: 客户本地中心一体化 Linux 安装包

**Goal:** 将客户可见交付收敛为一个可安装、可升级、可卸载的 Linux amd64 安装包，隐藏镜像、Compose 与内部脚本细节。

- [ ] 定义版本化交付格式 `smartops-center-<version>-linux-amd64.run`，安装包内包含已签名的镜像归档、Compose 清单、数据库迁移、离线依赖、默认规则/Playbook、校验清单和内部安装程序。
- [ ] 提供单一入口：`sudo ./smartops-center-<version>-linux-amd64.run install`、`upgrade`、`status`、`uninstall`；安装过程引导填写云授权地址和许可证 Key，生成本地密钥与初始管理员账号，且不在终端、日志或配置回显秘密。
- [ ] 将运行数据与配置固定到产品目录：程序与镜像缓存位于 `/opt/smartops`，可编辑配置位于 `/etc/smartops`，持久数据使用受控 Docker 卷；升级保留配置和数据，卸载默认保留数据并要求显式确认才删除。
- [ ] 安装前执行 Linux 发行版、amd64 架构、磁盘、端口、Docker Engine/Compose 插件、内核能力和云端连通性预检；支持纯离线安装，缺少 Docker 时给出明确的安装指引或使用随包依赖完成安装。
- [ ] 封装镜像导入、数据库备份、迁移、服务健康检查、失败回滚与版本回退；客户安装流程中不得出现 `docker load`、`docker compose`、`tar` 或内部脚本命令。
- [ ] 为安装、升级、回滚、卸载和离线安装建立自动化虚拟机验收；在干净 Ubuntu amd64 环境完成“安装 -> 激活 -> 巡检 -> 升级 -> 保留数据 -> 回滚”全流程验收，并输出单页中文管理员手册。
