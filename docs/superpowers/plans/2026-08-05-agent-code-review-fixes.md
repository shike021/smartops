# SmartOps Agent 代码审查缺陷修复计划（10 项）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** 修复 `code-review` 在刚提交的诊断/Supervisor/交互 Agent 代码中核实的 10 个缺陷，覆盖"完成即接线、可恢复、可测试"口径下的真实链路断裂与安全回退。

**来源：** `docs/reviews`（2026-08-04 交互 Agent 代码审查）。10 项均在当前 `codex-caddy-support` 分支工作树上核实。

## 完成状态（2026-08-06）

全部 10 项已在 `codex-caddy-support` 分支提交并通过不变量检查、全量 `pytest`、compileall、`git diff --check` 与前后端构建验证。

| Task | 提交 |
|---|---|
| Task 8 safe_text 裸 token 扫描 | `22c12e0` |
| Task 1 IM 审批走真实执行器 | `e36798a` |
| Task 2 诊断幂等键 session 作用域 | `1d6d165` |
| Task 3 手动唤醒播种 Supervisor 状态 | `3690aeb` |
| Task 4 direct_im 模式+许可证双门控 | `4308a70` |
| Task 5 /analyze 兼容 LatestAnalysis 契约 | `1e660e8` |
| Task 6 执行命令 active 门控 | `b03c4c7` |
| Task 7 agent 路径审批通知管理员 | `f2bc3ef` |
| Task 9 诊断尊重调用方 data_policy | `b4baca3` |
| Task 10 新证据重置取消在途观测 | `bc8f7f8` |

## Global Constraints（沿用既有不变量）

- Center/Cloud 各一条线性 Alembic head；PostgreSQL 生产 / SQLite 测试均可移植。
- 有效 mode 门控 `off < shadow < diagnosis < active`；diagnosis 模式不得产生审批/执行副作用；动作仅 active 生效。
- 诊断只读 R0、不创建子任务/审批/执行；Supervisor 确定性、永不调模型。
- 模型输出本地校验；秘密/Token/私钥不得进入事件、审计、步骤、分析、记忆、模型上下文。
- 幂等键唯一、可恢复；测试先行，测试不得手工回填生产链路字段。
- 客户可见文案简体中文；内部字段英文。

---

### Task 1: 修复 IM 审批→执行链路断裂（高）

**文件：** `center/backend/app/agents/worker.py`、`center/backend/app/agents/interaction.py`、`center/backend/app/agents/command_gate.py`

**问题：** `InteractionAgent` 从不接收 `playbook_executor_factory`，`_decide_approval` 回退到 `unavailable_playbook_executor`，active 模式每次 IM 批准都记录失败 ActionRun。

- [ ] **Step 1: 失败测试**：active 模式注入真实 executor，批准后 ActionRun 以成功终态结束（`execute_playbook` 被调用且非 `unavailable_playbook_executor`）。
- [ ] **Step 2: 接线**：`get_agent_dispatcher` 增加 `playbook_executor_factory: Callable[[dict], PlaybookCommandExecutor] | None` 参数，默认构造 session 背书的资产 executor（复用 `main.py._asset_backed_playbook_executor` 逻辑），传入 `InteractionAgent`；`InteractionAgent.run` 透传给 `evaluate_im_command`。
- [ ] **Step 3: 回归**：`tests/test_interaction_agent.py`、`tests/test_command_gate.py`。
- [ ] 提交：`fix: run IM approvals through the real playbook executor`

### Task 2: 诊断幂等键加入 session 作用域（高）

**文件：** `center/backend/app/agents/supervisor_repository.py`、`center/backend/app/main.py::_wake_durable_diagnosis`、`center/backend/app/agents/interaction.py::_wake_diagnosis`

**问题：** `incident:{id}:revision:{rev}:diagnosis:{round}` 与 observation 键不含 session_id，三个生产者跨会话复用已完成任务，Supervisor 卡在 `diagnosing`。

- [ ] **Step 1: 失败测试**：会话 A 手动唤醒完成 round 0 后，会话 B 新检测路由 → Supervisor 创建的是 B 会话的 diagnosis 任务（新键），而非复用 A 的已完成任务。
- [ ] **Step 2: 改键**：统一为 `supervisor:{session_id}:incident:{id}:revision:{rev}:diagnosis:{round}` 与 `...:observation:{round}`，三处生产者一致。
- [ ] **Step 3: 同步断言**：更新 `test_supervisor_agent.py`、`test_detection_agent.py`、`test_diagnosis_supervisor_workflow.py` 中硬编码键的断言；更新 `docs/superpowers/specs/2026-08-01-smartops-diagnosis-supervisor-design.md` §7 键约定。
- [ ] 提交：`fix: scope diagnosis idempotency keys by session`

### Task 3: 手动/IM 唤醒诊断时播种 Supervisor 状态（高）

**文件：** `center/backend/app/main.py::_wake_durable_diagnosis`、`center/backend/app/agents/interaction.py::_wake_diagnosis`

**问题：** 手动/IM 分析创建的会话无 `AgentSupervisorState`，`diagnosis.observation_requested` 永不路由，观测轮次失效。

- [ ] **Step 1: 失败测试**：手动唤醒 → 模型请求观测 → `observation` 子任务被创建（而非 reconciler 持续跳过）。
- [ ] **Step 2: 播种状态**：唤醒时（若不存在）创建 `AgentSupervisorState(session_id, workflow_kind="incident_diagnosis", stage="diagnosing", diagnosis_round=0, max_diagnosis_rounds=2, last_consumed_event_sequence=0, version=1)`，使后续诊断/观测事件可被 reconciler 路由。
- [ ] **Step 3: 回归**：`test_center_api_database_backing.py`、`test_interaction_agent.py`、`test_supervisor_reconciler.py`。
- [ ] 提交：`fix: seed supervisor state for manually woken diagnosis`

### Task 4: direct_im 双条件门控（高）

**文件：** `center/backend/app/services/direct_im.py::_bind_or_dispatch`

**问题：** 仅按 mode 路由，许可证失效时 interaction handler 未注册，任务 LookupError 失败且无回复。

- [ ] **Step 1: 失败测试**：mode=diagnosis + 无有效许可证 → 走 legacy 路径返回真实回复（非"任务已受理"）。
- [ ] **Step 2: 双条件**：`configured_agent_runtime_mode() in {"diagnosis","active"} AND ai_runtime_registration_enabled(session)` 才走 agent 路径，否则 `handle_im_command`。
- [ ] **Step 3: 回归**：`tests/test_center_direct_im.py`。
- [ ] 提交：`fix: gate interaction routing on license as well as mode`

### Task 5: `/analyze` 返回兼容 `LatestAnalysis` 的响应（高）

**文件：** `center/backend/app/main.py::_wake_durable_diagnosis`、`center/frontend/src/events/EventApprovalManagement.tsx`

**问题：** diagnosis 模式返回 `{status:"queued"}`，前端 `request<LatestAnalysis>` 拿到缺字段对象，渲染误导性"无需审批"。

- [ ] **Step 1: 失败测试**：diagnosis 模式 `/analyze` 响应包含 `LatestAnalysis` 全部键（`summary/severity/confidence/recommended_playbooks/approval_required`）且 `approval_required is False`，并带 `status:"queued"`/`diagnosis_task_id`。
- [ ] **Step 2: 后端**：queued 分支返回兼容对象。
- [ ] **Step 3: 前端**：对 `status==="queued"` 渲染"分析中"标签与轮询，不显示"无需审批"。
- [ ] **Step 4: 验证**：`npm --prefix center/frontend run build`。
- [ ] 提交：`fix: keep analyze response contract in diagnosis mode`

### Task 6: `执行` 命令加 active 门控（中）

**文件：** `center/backend/app/agents/command_gate.py::_request_approval`

**问题：** diagnosis 模式 `执行` 创建审批，违反无审批副作用约定。

- [ ] **Step 1: 失败测试**：diagnosis 模式 `执行` → 不落 `ApprovalRequest`，回复"仅在 active 模式生效"。
- [ ] **Step 2: 门控**：与 `_decide_approval` 一致，`_request_approval` 先 `action_agents_take_over(runtime_mode)`。
- [ ] **Step 3: 回归**：`tests/test_command_gate.py`、`tests/test_interaction_agent.py`。
- [ ] 提交：`fix: require active mode to create approvals from IM`

### Task 7: Agent 路径审批通知管理员（中）

**文件：** `center/backend/app/services/direct_im.py::_queue_approval_notifications`、`center/backend/app/agents/interaction.py`

**问题：** agent 路径创建的审批（intent `request_approval`）不通知系统管理员绑定。

- [ ] **Step 1: 失败测试**：agent 路径 `执行` → 系统管理员绑定收到 pending 审批 outbox 投递（`idempotency_key` 唯一）。
- [ ] **Step 2: 通知在创建处**：把"审批创建→通知管理员绑定"下沉为共享助手，在 interaction agent 的 `_request_approval` 成功后调用；`_queue_approval_notifications` 匹配 `request_approval`。
- [ ] **Step 3: 回归**：`tests/test_center_direct_im.py`、`tests/test_interaction_agent.py`。
- [ ] 提交：`fix: notify admin bindings for interaction-created approvals`

### Task 8: safe_text 恢复裸 `token` 值扫描（安全回退）

**文件：** `aiops_common/safe_text.py::_SECRET_PATTERNS`

**问题：** 凭据值正则备选缺失裸 `token`，`token=...` 不再被拒绝/脱敏。

- [ ] **Step 1: 失败测试**：`assert_no_secret_material({"x": "token=abc123"})` 抛错；`redact_secret_material("token=abc123")` 返回含 `[REDACTED]`。
- [ ] **Step 2: 改正则**：备选补回 `token`：`(?:api_?key|password|passwd|private_?key|access_?token|secret|token)\s*[=:]\s*[^\s,;]{4,}`。
- [ ] **Step 3: 回归**：`tests/test_agent_asset_memory.py`、`tests/test_diagnosis_context.py`、`tests/test_playbooks_rules_ai.py`。
- [ ] 提交：`fix: scan bare token values in safe_text`

### Task 9: 诊断路径尊重调用方 data_policy（中）

**文件：** `center/backend/app/agents/diagnosis_context.py::DiagnosisContextBuilder.build`、`center/backend/app/main.py::_wake_durable_diagnosis`

**问题：** 手动唤醒硬编码 `CONTROLLED_RAW` + 20 条上限，忽略 `payload.data_policy`。

- [ ] **Step 1: 失败测试**：`strict` 策略不发送原始日志；`full_raw_authorized` 不受 20 条截断；`AIAnalysisRecord.data_policy` 反映实际策略。
- [ ] **Step 2: 透传**：`build(request, *, data_policy=...)`；唤醒路径传 `payload.data_policy`，检测/自动路径用默认；上限仅默认策略生效。
- [ ] **Step 3: 回归**：`test_diagnosis_context.py`、`test_diagnosis_agent.py`、`test_center_api_database_backing.py`。
- [ ] 提交：`fix: honor operator data policy in diagnosis context`

### Task 10: 新证据重置时安全处理在途观测（中）

**文件：** `center/backend/app/agents/supervisor.py::transition_for`、`center/backend/app/agents/supervisor_repository.py::consume_event`

**问题：** 更新 `detection.completed` 无条件重置 round 0，迟到 `observation.completed` 抛 `SupervisorTransitionError`，观测证据被丢弃。

- [ ] **Step 1: 失败测试**：observing 在途 + 新证据到达 → 不抛错，新 round 0 推进；迟到 `observation.completed` 被幂等忽略。
- [ ] **Step 2: 处理**：`detection.completed` 在 `observing` 时取消/标记挂起观测任务后重置；`transition_for` 对过期 `observation.completed` 容忍为 no-op（不抛）。
- [ ] **Step 3: 回归**：`tests/test_supervisor_agent.py`、`tests/test_diagnosis_supervisor_workflow.py`。
- [ ] 提交：`fix: cancel in-flight observation on evidence reset`

---

## 建议执行顺序与共享文件注意

1. **Task 8**（隔离、最快，安全回退先修）。
2. **Task 1**（executor 接线，独立）。
3. **Task 2**（改幂等键 → 会触及其他测试断言，先做避免后续任务重复改键）。
4. **Task 3**（与 Task 2 共享 `main.py`/`interaction.py` 唤醒逻辑，紧接着做）。
5. **Task 4**（direct_im 门控）。
6. **Task 5**（analyze 响应）。
7. **Task 6**（执行门控）。
8. **Task 7**（审批通知，与 Task 1/6 共享 command_gate 产物）。
9. **Task 9**（data_policy，独立）。
10. **Task 10**（supervisor 重置，独立）。

共享文件：`main.py`（2/3/5/9）、`interaction.py`（1/2/3/7）、`command_gate.py`（1/6/7）、`supervisor_repository.py`（2/10）。同一文件的任务尽量连做，减少中间全量验证次数。

## 验证

每个 Task 提交前跑对应定向 pytest + 不变量检查 + compileall + `git diff --check`；全部完成后：

```bash
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
/tmp/smartops-test-venv/bin/pytest -q
python -m compileall -q aiops_common center/backend cloud/backend scripts
git diff --check
# center/backend 与 cloud/backend：alembic heads 各一个
npm --prefix center/frontend run build   # Task 5 涉及
```

不变量手检：无凭据/完整 prompt 进入事件/审计/分析/记忆；诊断/交互 mode 下不得产生审批或执行副作用；新队列生产者必有消费者。
