# SmartOps 文档治理与信息架构设计

状态：已评审通过，待实施
日期：2026-08-29

## 1. 目标

将 SmartOps 当前分散的产品、架构、Agent、UI、部署、研究和实施文档整理为可维护的单一事实来源。整理完成后，阅读者必须能够从 `docs/README.md` 明确判断：

- 当前产品已经实现什么、尚未实现什么。
- 当前正式架构是什么，历史架构为什么被替代。
- 哪些文档是产品和开发必须遵守的权威规范。
- 哪些文档只是规划、研究、验收证据或历史记录。
- 安装、升级和交付应使用哪一份操作手册。

本次工作不改变产品代码和生产行为。文档不得根据目标愿景虚构现有能力，也不得因为当前代码尚未完成而弱化已经确认的最终架构和安全约束。

## 2. 核心原则

### 2.1 当前事实与目标设计分离

每份活动文档必须使用以下状态之一：

| 状态 | 含义 |
|---|---|
| `current` | 与当前代码、部署和产品行为一致，是该专题的权威说明 |
| `planned` | 已确认但尚未全部实现的目标设计，必须列出前置条件和未实现项 |
| `research` | 有固定证据和适用边界的研究结论，不直接代表生产实现 |
| `historical` | 已完成、被替代或只用于追溯的历史资料，不得作为当前实施依据 |

禁止使用“基本完成”“后续优化”“视情况支持”等无法验收的模糊状态。计划文档必须用明确任务、依赖和验收标准描述未实现能力。

### 2.2 权威来源唯一

同一主题只能有一份当前权威文档。其他文档必须链接该文档，并明确自身是专项设计、实施计划、研究证据还是历史记录。发生冲突时按以下顺序处理：

1. 当前代码、数据库迁移、Compose、发布脚本和自动化测试所证明的现状。
2. 已评审通过的当前架构和安全边界。
3. 当前产品规格和路线图。
4. 专项设计与实施计划。
5. 研究材料和历史文档。

目标设计可以领先于代码，但必须标记为 `planned`，并单独列出当前差距；不能把未来行为写成当前能力。

### 2.3 历史资料归档而非伪装更新

已经失效但具有决策、验收或追溯价值的资料移动到 `docs/archive/`。归档文档必须在标题后增加：

```text
状态：historical
替代文档：<当前权威文档链接>
说明：本文件仅用于历史追溯，不代表当前产品、架构或部署方式。
```

完全重复、内容错误且没有追溯价值的文档可以删除。不得为了让链接检查通过而保留误导性副本。

### 2.4 中文产品文档

面向客户、系统集成商和产品验收的活动文档统一使用简体中文。API 字段、代码标识、协议名和第三方产品名保留英文。历史资料可保留原语言，但归档提示和替代入口必须使用中文。

## 3. 目标目录

```text
docs/
  README.md                         文档门户和权威来源索引
  product/
    overview.md                     产品定位、用户和边界
    capabilities.md                 当前功能、适配范围和限制
    journeys.md                     激活、资产、巡检、事件、审批执行、消息交互
  architecture/
    system.md                       本地中心、云授权后台和网络拓扑
    agent-runtime.md                七 Agent 与最终 Runtime 架构
    security.md                     凭据、托管 AI、审批、Guard、租约和审计
    data-and-queues.md              权威数据、迁移和三队列拓扑
  design/
    ui-system.md                    配色、导航、层级、组件和响应式规范
  roadmap/
    current.md                      当前阶段、已完成和待实施任务
  operations/
    installation.md                两个单文件安装包的正式安装入口
    split-deployment.md             云端与客户中心分离部署
    upgrade.md                      备份、迁移、升级和回滚
    acceptance.md                   LandUI 和客户交付验收
    troubleshooting.md              健康检查和常见故障
  research/
    dsh/                            固定基线和研究证据
  archive/
    legacy-designs/                 被替代的总体与专项设计
    completed-plans/                已完成实施计划
    obsolete-guides/                旧 tar 包和旧部署说明
    reviews/                        历史评审和验收记录
```

`docs/superpowers/specs/` 和 `docs/superpowers/plans/` 在迁移期间保留为工作目录。实施完成后，活动设计和计划分别由 `docs/roadmap/current.md` 索引；已完成且不再指导开发的文件移动到归档目录。

## 4. 当前权威架构口径

### 4.1 产品拓扑

- 客户部署 SmartOps 本地中心，保存资产、凭据、日志、事件、审批、执行、报告和操作审计。
- 公司运行 SmartOps 云授权后台，保存许可证、安装实例、模型目录、加密上游 Key 和云端调用审计。
- 原始日志和资产凭据不离开客户本地中心。
- 上游模型 API Key 不进入客户浏览器、本地中心或交付包。
- PostgreSQL 是业务和 Agent 控制面的权威事实来源；Redis/Dramatiq 只负责投递。

### 4.2 Agent Runtime

SmartOps 的最新目标架构参考 DSH 的 Capability、Scope、Tool Pipeline、Prompt Section、Context Budget、Runtime Invariant 和 Provider 契约，但不集成 DSH Runtime，也不建设通用动态插件系统。

准确表述为：

> 一切可组合运行能力通过代码拥有的 Capability/Provider 接口显式装配，并受每任务 Invocation Scope 管理。

这不表示“一切皆客户插件”：

- Provider 由代码和签名安装包拥有，不能由客户运行时上传。
- 不提供插件市场、动态执行插件、自由 Shell 或文件编辑工具。
- 外部 Codex、Claude、DSH Provider 当前不进入生产实现。
- 首个正式 Agent Provider 只允许 `smartops_native`。
- 模型、Provider、渠道 Adapter 都不能绕过身份、许可证、人工审批、Guard、租约、Playbook 校验和 uncertain 隔离。

Task 7 已实现 Capability Registry、Invocation Scope 和显式 Capability Dispatcher，但生产默认 Dispatcher 尚未切换。Task 8-11 继续完成 Tool Pipeline、Prompt Registry、Context Budget 和在线不变量；Task 12 才切换唯一生产 Runtime 并删除旧入口。所有活动架构文档必须准确保留这一实现状态。

### 4.3 七个 Agent

当前逻辑 Agent 固定为 Supervisor、Observation、Detection、Diagnosis、Approval、Execution Verification 和 Interaction。飞书、钉钉、企业微信、QQ、微信属于渠道 Adapter，不是额外 Agent。Worker、Scheduler、Guard 和模型网关属于运行或安全基础设施，不作为独立 Agent 计数。

## 5. 迁移与清理规则

### 5.1 根目录

根目录保留 `README.md`、`AGENTS.md`、`CLAUDE.md` 和许可证等仓库入口。以下历史设计迁入 `docs/archive/legacy-designs/`：

- `aiops_system_design_v1.0.md`
- `aiops_execution_plan_v1.0.md`

`design-qa.md` 移入对应视觉审计目录。根目录入口不得继续直接引用归档文档。

### 5.2 部署文档

两个 `.run` 单文件安装包是正式交付方式。描述 tar 镜像包、在线源码清单包或旧 Demo 拼装流程的文档移动到 `docs/archive/obsolete-guides/`。当前 Compose 和源码安装只能标记为开发、调试或兼容路径，不能描述为最终客户交付。

### 5.3 设计与实施计划

- 已经完成且实现仍有效的设计作为历史决策记录归档，并链接当前权威文档。
- 已被后续设计取代的文件归档，不能只修改标题后继续留在活动目录。
- 尚未实现但已确认的 Task 8-12 保留为 `planned`，必须准确列出当前前置条件、禁止事项和验收命令。
- 与当前代码或最终方向冲突的未实施旧计划直接归档，不再继续补做。

### 5.4 研究和审计证据

DSH 研究资料保留在 `docs/research/dsh/`，固定基线和 commit 不改写。视觉截图和产品验收证据继续保留，但索引必须标明日期、环境和历史性质，不能作为当前功能状态的唯一证明。

## 6. 准确性验证

文档整理必须同时核对：

- 后端路由、Schema、模型和 Alembic 迁移。
- Agent Dispatcher、Capability Runtime、Tool Registry 和七个 Handler。
- Dramatiq 队列、Worker、Scheduler、消息网关和健康检查。
- Center/Cloud Compose、单文件发布脚本和环境变量模板。
- 中心端、云端前端导航及客户可见功能。
- 测试中证明的功能、风险门和失败语义。

每项产品能力必须落入以下三类之一：

1. `已实现`：存在生产接线和自动化测试。
2. `部分实现`：明确列出缺失链路和不可承诺行为。
3. `规划中`：只有准确设计和验收标准，不写成可用功能。

## 7. 自动化约束

增加仓库级文档测试，至少检查：

- `docs/README.md` 存在并链接当前产品、架构、UI、路线图和部署文档。
- `README.md` 与 `AGENTS.md` 都引用文档门户。
- 活动 Markdown 内部链接有效。
- 活动文档具有明确状态；归档文档具有历史提示和替代入口。
- 根目录不再出现未批准的系统设计或实施计划副本。
- 当前文档不得把 DSH、Node Sidecar、动态插件或外部 Agent Provider 描述为生产依赖。
- 当前部署文档不得把旧 tar 包流程描述为最终客户交付。

## 8. 入口文件调整

`README.md` 的“重要文档”改为优先链接 `docs/README.md`，并保留少量首次使用入口。`AGENTS.md` 增加以下协作规则：

1. 修改代码前先阅读 `docs/README.md` 中对应的当前权威文档。
2. 实现状态变化时同步更新 `docs/product/capabilities.md` 和 `docs/roadmap/current.md`。
3. 新设计必须标记状态，不得与当前实现混写。
4. 被替代文档必须归档并提供替代链接。
5. Agent Runtime 变更继续强制阅读 DSH 决策矩阵和仓库 Skill。

## 9. 实施顺序

1. 建立文档门户、治理说明和目标目录。
2. 通过代码与测试生成当前产品能力矩阵。
3. 重写当前产品、系统架构、Agent Runtime、安全和数据队列文档。
4. 整合 UI 规范和当前路线图。
5. 整合正式安装、分离部署、升级、验收和故障排查文档。
6. 迁移旧根文档、旧 Demo 指南、已完成计划和被替代设计。
7. 修复全部内部链接，更新 README、AGENTS 和 CLAUDE 入口。
8. 增加文档自动化检查并运行完整仓库验证。

## 10. 验收标准

- `docs/README.md` 能在三次点击内到达任何当前权威文档。
- 产品能力、架构、UI、路线图和正式部署各有且只有一个当前权威入口。
- 当前能力与生产代码、测试、Compose 和发布脚本一致。
- 未实现设计均标记为 `planned`，并具有前置条件、禁止事项和验收标准。
- 历史资料不会被搜索结果或入口文件误认为当前规范。
- README、AGENTS 和 CLAUDE 的文档链接全部有效。
- 文档自动化测试、Agent invariant checker 和 `git diff --check` 通过。
