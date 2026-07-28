# Task 5 实施报告：独立 Runtime 服务与发布包

## 实施范围

- 在一体化和中心端 Compose 中增加独立 `center-agent-runtime` 服务。
- Runtime 使用 `agent-runtime` 专用 Dramatiq 队列，复用中心后端镜像，不挂载 raw-log 卷。
- 注入数据库、Redis、云端地址、中心加密密钥和运行模式；默认模式为 `off`。
- 健康检查验证运行模式、必要配置、PostgreSQL 和 Redis。
- 安装和迁移前停止 Runtime、Worker、Scheduler；迁移成功后再启动。
- 安装、备份或迁移失败时保持三类后台服务停止。
- 发布清单声明 Runtime 服务与队列，在线发布包构建时校验两套 Compose。

## 测试证据

- RED：`pytest -q tests/test_repository_artifacts.py -k agent_runtime`
  - 新服务和启停合同尚未实现时出现 2 个预期失败。
- GREEN：`pytest -q tests/test_repository_artifacts.py -k agent_runtime`
  - 2 passed。
- 制品回归：`pytest -q tests/test_repository_artifacts.py`
  - 全部通过。
- 全量回归：`pytest -q`
  - 全部通过，仅有既有 Starlette 弃用告警。
- Compose：
  - `docker compose --env-file deploy/docker-compose/.env.example -f deploy/docker-compose/docker-compose.center.yaml config`
  - `docker compose --env-file deploy/docker-compose/.env.example -f deploy/docker-compose/docker-compose.yaml config`
  - 两套配置均成功展开并包含 `center-agent-runtime`。
- Shell：`sh -n scripts/install.sh scripts/migrate.sh deploy/release/build_online_release.sh`
  - 通过。
- 补丁：`git diff --check`
  - 通过。

## 约束说明

- Runtime 默认关闭，只有显式设置 `SMARTOPS_AGENT_RUNTIME_MODE` 才进入 shadow、diagnosis 或 active。
- Runtime 不接收云端供应商 API Key，只通过 `SMARTOPS_CLOUD_URL` 使用云端模型中转。
- Runtime 不挂载原始日志卷，任务上下文通过持久数据库和 Redis 队列传递。
