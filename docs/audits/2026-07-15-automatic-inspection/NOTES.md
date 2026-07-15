# 自动巡检 LandUI 验收记录

状态：**LandUI 手动真实 SSH 巡检已通过；计划调度与进程崩溃恢复由自动化测试覆盖，尚未单独执行长时间实机故障注入。**

本文件只记录真实执行结果，不使用模拟 SSH 或伪造 run ID。

## 待执行环境

- 验收主机：LandUI
- 部署提交：`742036f`（包含 `b045c6e` 的租约恢复与 SSH 端口支持）
- Compose 环境：真实 PostgreSQL、Redis、Backend、Scheduler、Worker
- SSH 资产：LandUI `103.47.83.234:28075`，临时资产与凭据在验收后已清理
- 计划：五段 Cron `* * * * *`
- 时区：`Asia/Shanghai`

## 待执行检查

1. 构建或导入 amd64 镜像并运行 `scripts/migrate.sh`。
2. 启动 Compose，确认 PostgreSQL、Redis、Backend、Scheduler、Worker 健康。
3. 创建真实 SSH 资产与自动巡检任务，启用一分钟计划。
4. 观察 Scheduler 创建 queued run，Worker 抢占并进入终态。
5. 检查 `center-raw-logs` 中存在 `<run_id>/<asset_id>/<source_type>.gz`。
6. 验证异常检测/事件生成、失败摘要和 Dashboard/运行历史数据。
7. 分别重启 Worker 与 Scheduler，验证 queued run 恢复投递且同一 run 不重复执行。
8. 验证 Backend 与 Scheduler 均未挂载 `center-raw-logs`。

## Observed

- 执行时间：`2026-07-16 06:53`（Asia/Shanghai）
- 镜像/部署提交：`742036f`
- 真实任务：临时创建，验收后从数据库清理
- 手动 run ID：`run_20264b10658243d19b51c55ff6bb7853`
- 计划 run ID：本轮未执行
- 重启恢复 run ID：本轮未执行；租约令牌、心跳、过期重排由仓库测试覆盖
- 终态与资产计数：`partial_failure`，1 个真实资产；目标机缺少 syslog/auth 文件，资源快照命令退出码为 0
- gzip 实际结果：3 个 gzip 原始块；验收后连同临时测试数据清理
- 事件 ID：无规则事件；资源与日志采集链路已真实执行
- Compose 健康状态：PostgreSQL、Redis、Center Backend、Worker、Scheduler、Cloud Backend 均 healthy；两个前端和 Guard 正常运行
- 验收结论：真实 SSH 鉴权、非 22 端口、三条 Linux 采集命令、状态聚合、gzip 落盘通过

## 实机发现与修复

首次实机执行发现单资产 `partial_failure` 被任务聚合为 `failed`。已增加回归测试并在 `742036f` 修复，重新部署后同一真实场景正确进入 `partial_failure`。验收期间生成的 SSH 公钥、加密凭据、临时资产、任务、运行记录、结构化日志和原始 gzip 均已清理。

## 自动化阶段证据

本地仓库契约测试和中心前端生产 build 的准确结果记录在 `.superpowers/sdd/task-6-report.md`；这些结果不替代 LandUI 真实验收。
