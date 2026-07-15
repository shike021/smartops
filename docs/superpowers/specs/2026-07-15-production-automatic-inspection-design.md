# SmartOps 生产级自动巡检设计

## 目标

把当前只能由页面同步触发的采集链路改造成可持续运行、可恢复、可审计的自动巡检系统。生产完成状态必须以 PostgreSQL、Redis、Dramatiq、真实 SSH 资产和持久化 Docker 卷的端到端结果为准，不能以替身执行器通过单元测试代替。

## 产品边界

- 支持 Linux、Nginx、Caddy 三类资产。
- 支持 `manual` 和标准五段式 cron 调度，时区固定使用本地中心配置的 `Asia/Shanghai`，默认值为 `Asia/Shanghai`。
- 采集方式仍为无 Agent SSH，以固定模板读取日志尾部和运行状态；本批次不建设持续日志流和通用日志 Agent。
- 巡检只生成事件、AI 分析入口和通知，不自动执行变更操作。
- 原始日志默认保留 30 天，结构化事件、事件闭环和审计记录不随原始日志清理。

## 架构

```text
APScheduler 调度器
  -> PostgreSQL 读取并校验启用任务
  -> Redis/Dramatiq 投递 collection_run_id
  -> Worker 抢占运行记录
  -> 数据库资产与加密 SSH 凭据
  -> 真实 SSH 执行固定采集模板
  -> 共享持久化卷保存 gzip 原始块
  -> PostgreSQL 保存 LogEvent / Incident / Audit
  -> 新增或升级事件投递 IM 通知任务
```

`center-backend` 负责配置和查询，`center-scheduler` 只负责调度，`center-worker` 只负责执行。页面点击“立即运行”与 cron 触发必须进入同一队列，不允许 API 请求线程直接 SSH 执行。

## 数据模型

### CollectionJob

- `schedule`：`manual` 或五段式 cron。
- `timezone`：IANA 时区，默认 `Asia/Shanghai`。
- `enabled`：是否允许调度器投递。
- `next_run_at`：调度器计算出的下一次运行时间。
- `last_run_at`：最近一次实际开始时间。

### CollectionRun

- 运行创建时即写入唯一 `run_id`，状态为 `queued`。
- 状态机仅允许 `queued -> running -> success|partial_failure|failed|cancelled`。
- 保存触发来源 `manual|schedule`、开始/结束时间、资产总数、成功数、失败数和错误摘要。
- Worker 使用数据库条件更新抢占 `queued` 运行，重复消息不得重复执行。

### 原始日志

- 路径为 `<root>/<run_id>/<asset_id>/<source_type>.gz`，避免一个任务多资产互相覆盖。
- `center-worker` 挂载持久化卷；`center-backend` 不写原始日志。
- 清理任务每天执行一次，只删除超过保留期且数据库已有完整索引的原始文件，并写审计记录。

## 调度与队列

- 调度器启动后每 30 秒从 PostgreSQL 同步启用任务，不依赖进程内临时状态。
- cron 在保存任务时完成语法和时区校验，非法表达式返回中文错误，不进入数据库。
- 同一任务前一次仍为 `queued` 或 `running` 时，跳过本次计划触发并写 `collection_schedule_skipped` 审计，避免重叠。
- Dramatiq 使用 Redis broker，失败采用有限重试；SSH 认证失败、目标不可达和命令超时进入运行结果，不进行无限重试。
- Worker 或容器重启后，超过配置运行超时时间的 `running` 记录恢复为 `failed`，可以由管理员重新运行。

## 采集与检测

- SSH 使用资产配置的端口、用户名、密码或私钥，并启用主机指纹校验；首次连接由管理员在资产页面确认指纹。
- 每个模板步骤独立记录退出码、标准输出、标准错误和耗时。
- Linux 检测：SSH 失败登录、磁盘使用率、基础资源快照。
- Nginx 检测：5xx、上游超时、进程状态、`nginx -t`。
- Caddy 检测：5xx、上游错误、TLS/ACME 错误、进程状态、配置验证。
- 服务状态与配置验证使用独立命令和独立 `source_type`，不能依赖复合 shell 命令的最后一个退出码。
- 相同规则与资产产生的事件执行幂等更新；只在首次创建或风险升级时发送异常通知，避免每次巡检刷屏。

## 通知与错误处理

- 新事件通知进入独立 Dramatiq 任务，采集事务不等待外部 IM 平台。
- 通知失败记录平台、通道、事件和可行动错误信息，并有限重试。
- Dashboard 展示任务下一次运行、最近运行、排队/运行状态、失败阶段和原始日志是否仍在保留期。
- 任何失败都不得把 SSH 密码、私钥、平台密钥或原始日志全文写入系统日志。

## API 与界面

- `POST /api/collection/jobs` 校验模板、资产类型、cron 和时区。
- `POST /api/collection/jobs/{job_id}/run` 创建运行并投递队列，返回 `202` 和 `run_id`。
- `GET /api/collection/runs` 查询运行列表。
- `GET /api/collection/runs/{run_id}` 查询资产级步骤、事件数和失败摘要。
- `POST /api/collection/jobs/{job_id}/enable|disable` 控制定时执行。
- 采集任务页面使用调度选择器，不允许客户手填不受校验的自由文本。

## 真实验收

1. 使用 Docker Compose 启动真实 PostgreSQL、Redis、Scheduler、Worker 和 Backend。
2. 在 LandUI 准备至少一台可 SSH 的 Linux 目标，分别安装或提供 Nginx/Caddy 测试目标。
3. 创建每分钟 cron 任务，确认 Scheduler 自动创建运行，Worker 从 Redis 消费并通过 SSH 采集。
4. 人工制造 Nginx 5xx、Nginx 配置错误、Caddy 服务停止、磁盘阈值样本，确认生成正确事件。
5. 重启 Backend、Scheduler 和 Worker，确认任务、运行、原始日志和下一次调度不丢失。
6. 真实 IM 通道配置完成后，确认新事件自动推送；没有真实平台凭据时该项必须标记为未验收。

## 非完成条件

- 仅调用同步 `/run` 接口成功。
- 仅使用内存 SQLite、fake SSH runner 或 monkeypatch webhook 通过测试。
- Worker 容器存在但 API 和 Scheduler 未向其投递消息。
- Dashboard 显示种子数据但数据库没有真实运行记录。
