# 确定性 Agent Task 1 实施报告：Tool Registry

## 实施范围

- 新增 `ToolDefinition`、`ToolExecutionContext` 和 `ToolResult` 严格 Pydantic 合同。
- 新增代码内白名单 `ToolRegistry`，按完整名称和版本注册类型化 Tool。
- 调用前验证 Agent、R0-R3、预期风险、用户身份、角色、幂等键和输入 Schema。
- R0 副作用定义、非管理员 R2 定义和所有 R3 调用 fail-closed。
- 调用前持久化 `AgentToolCall`，调用后只保存输入 SHA-256、Tool 自己生成的安全摘要和错误类别。
- SystemAuditLog 关联 `audit_id`，并继承 `ToolExecutionContext` 中的真实本地用户 ID 和角色。
- handler 或安全摘要失败时回滚 handler 事务，不保存原始异常文本、参数或秘密。

## TDD 证据

- 首次 RED：`pytest -q tests/test_agent_tool_registry.py`
  - 因 `center.backend.app.agents.tool_registry` 尚不存在而失败。
- 第一轮 GREEN：同一命令 `7 passed`。
- 身份安全 RED：
  - 后台审计未继承 actor；
  - 只有 `system_admin` 字符串但没有 `actor_user_id` 时未被阻断。
- 身份安全 GREEN：修复后同一命令 `7 passed`。

## 验证

- 定向回归：
  - `pytest -q tests/test_agent_tool_registry.py tests/test_secret_envelope.py tests/test_agent_runtime_foundation.py tests/test_agent_runtime_api.py`
  - 36 passed。
- 全量回归：`pytest -q`
  - 100% 通过，仅有既有 Starlette 弃用告警。
- `python -m compileall -q center/backend/app/agents`
  - 通过。
- `git diff --check`
  - 通过。

## 安全边界

- 模型输出不能注册 Tool、声明角色或覆盖风险等级。
- Tool 原始输入不持久化，只保存 canonical JSON 的 SHA-256。
- Tool 原始输出只能经过代码内注册的 `safe_summary` 转换为 `ToolResult`。
- 未注册 Tool、错误 Agent、错误角色、风险不匹配、R3 和缺少幂等键均留下阻断审计。

## 独立审查修复

- `ToolExecutionContext` 必须匹配数据库中处于 running 的 AgentStep 和 AgentTask，不能伪造 Agent 类型。
- actor ID、角色、启用状态和用户名从本地 User 表重新验证，审计不再信任上下文自报角色。
- `AgentToolCall.idempotency_key` 增加持久唯一索引和 Alembic 升降级迁移；顺序重放返回原结果，并发重放不再次执行 handler，参数冲突 fail-closed。
- Registry 使用独立审计 Session 持久化调用状态，不再提交调用方未完成的业务事务；handler 失败会回滚业务 Session。
- ToolResult 除秘密字段名外还拒绝 Bearer、密码/Token/API Key 赋值、私钥块和 URL 账号密码等秘密值模式。
- R1 必须声明运维人员和系统管理员角色，R2 只能声明系统管理员，R3 永远阻断。
- handler 必须接收代码声明的 `timeout_seconds`；失败或阻断 ToolResult 必须包含受限 `error_category`。
- Task 与 Session 终态会阻断 Tool；缺失 Step 也必须写 SystemAuditLog。
- 所有 BaseModel 摘要先转回普通数据再重新验证，tuple 和构造型 ToolResult 不能绕过秘密/命令值扫描。
- handler 返回 failed/blocked 时回滚业务 Session；幂等重放完整恢复 `object_refs`。
- 原子 claim 事务在创建 running ToolCall 前重新锁定并校验 Task、Session、Step 和 User；摘要同时扫描 Mapping 键和值，并保留 `_object_refs` 为内部专用键。
- 高风险 claim 在同一 PostgreSQL 事务中使用 `FOR UPDATE` 锁定本地 User，避免禁用用户或角色变更与执行声明竞态。
- 安全摘要禁止 URL、Shell 控制字符和未结构化 ASCII 命令文本，避免依赖有限命令前缀黑名单。
- 预检与原子 claim 之间若用户、Task、Session 或 Step 状态变化，二次校验阻断后仍持久化阻断 ToolCall 和 SystemAuditLog。
- 混合中文前缀不能绕过命令文本保护；包含空白和 ASCII 内容的自由文本必须改为状态、计数和对象引用等结构化摘要。
- `idempotent` 成为可执行合同：所有副作用 Tool 必须声明幂等，并由 Registry 的持久唯一键提供重放保护。
- 新增文件型 SQLite 事务隔离、并发一次执行、迁移升降级和旧 Runtime 迁移链回归测试；修复后全量测试重新达到 100%。

## 最终验证

- `pytest -q tests/test_agent_tool_registry.py`
  - 24 passed。
- `pytest -q`
  - 100% 通过，仅有既有 Starlette 弃用告警。
- `python -m compileall -q center/backend/app/agents center/backend/alembic/versions/6d9e4a1c2b70_add_agent_tool_idempotency.py`
  - 通过。
- `git diff --check`
  - 通过。
