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

## 独立审查修复

- 发布脚本现在要求 `docker-compose.yaml` 和 `docker-compose.center.yaml` 都明确列入 `manifest.include`。
- 队列校验限定在 `center-agent-runtime` 服务块，并匹配完整 Dramatiq 命令，不再接受其他位置的同名字符串。
- 新增两个负向制品测试，覆盖清单漏项和 Runtime 队列错配。
- 测试锁定 Runtime 环境恰好为五项，防止误注入云端 AI API Key 等秘密。
- 更新随包交付的部署、分离部署和 Demo 文档，补齐 Runtime 的默认关闭模式、健康检查、日志查看和失败保持停止说明。
- 复审进一步覆盖 Runtime 服务块内 YAML 注释伪装命令的情况；构建脚本现在仅接受去除首尾空白后与预期完全一致的非注释 `command:` 行。
- 修复后重新执行制品测试、两套 Compose 配置检查、Shell 语法检查、补丁检查和全量测试，全部通过。

## 约束说明

- Runtime 默认关闭，只有显式设置 `SMARTOPS_AGENT_RUNTIME_MODE` 才进入 shadow、diagnosis 或 active。
- Runtime 不接收云端供应商 API Key，只通过 `SMARTOPS_CLOUD_URL` 使用云端模型中转。
- Runtime 不挂载原始日志卷，任务上下文通过持久数据库和 Redis 队列传递。
