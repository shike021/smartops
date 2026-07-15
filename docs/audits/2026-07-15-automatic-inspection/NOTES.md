# 自动巡检 LandUI 验收记录

状态：**未验收，等待主代理在 Task 6 提交后执行真实 Docker + SSH 验收。**

本文件不包含模拟结果，也没有填写或生成任何虚假 run ID。下列 observed 字段必须由主代理在 LandUI 上实际执行后填写。

## 待执行环境

- 验收主机：LandUI
- 部署提交：`[主代理填写 Task 6 及后续集成提交]`
- Compose 环境：真实 PostgreSQL、Redis、Backend、Scheduler、Worker
- SSH 资产：`[主代理填写真实资产 ID；不得填写凭据内容]`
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

## Observed（主代理填写）

- 执行时间：`[未执行]`
- 镜像/部署提交：`[未执行]`
- 真实任务 ID：`[未执行]`
- 手动 run ID：`[未执行]`
- 计划 run ID：`[未执行]`
- 重启恢复 run ID：`[未执行]`
- 终态与资产计数：`[未执行]`
- gzip 实际路径：`[未执行]`
- 事件 ID：`[未执行]`
- Compose 健康状态：`[未执行]`
- 验收结论：`[未验收]`

## 自动化阶段证据

本地仓库契约测试和中心前端生产 build 的准确结果记录在 `.superpowers/sdd/task-6-report.md`；这些结果不替代 LandUI 真实验收。
