# SmartOps Agent Capability Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建立 Python 原生 Capability Registry 与每任务 Invocation Scope，并在不切换生产默认 Dispatcher 的前提下完成七个 Agent 的统一测试装配。

**Architecture:** `capabilities.py` 只拥有不可变能力描述符、注册和拓扑计划；`invocation.py` 单向消费计划并拥有取消、启动事务、活动 Scope 和两阶段关闭；`runtime.py` 的显式 Capability Dispatcher 使用该内核，现有生产 factory 保持不变。Worker 只增加可选取消通知，使 heartbeat 失效能取消 Capability Invocation，而不改变旧 Dispatcher。

**Tech Stack:** Python 3.11、dataclasses、threading、SQLAlchemy、pytest；不增加第三方依赖、数据库迁移、队列或部署服务。

## Global Constraints

- PostgreSQL 继续拥有 Agent 与业务权威事实；Task 7 不新增持久状态。
- `off < shadow < diagnosis < active` 和人工审批执行链保持不变。
- 不引入 DSH、Cordis、Node Sidecar、外部 Agent Provider、动态 Skill/Preset 或通用工具。
- 凭据、API Key、安装 Token、SSH 私钥和 lease token 不进入持久状态、审计、模型、缓存、日志或错误文本。
- 当前 `get_agent_dispatcher()` 仍返回旧 `AgentDispatcher`；生产切换留在 Task 12。
- 所有 Runtime 客户可见错误保持简体中文，机器错误分类保持英文稳定值。

---

### Task 1: Capability Registry 与确定性依赖计划

**Files:**
- Create: `center/backend/app/agents/capabilities.py`
- Create: `tests/test_agent_capability_registry.py`

**Interfaces:**
- Produces: `CapabilityDescriptor`、`CapabilityProvider`、`CapabilityHandle`、`CapabilityRegistry.register()`、`freeze()`、`resolve()`。
- Consumes: Invocation 类型仅通过 `TYPE_CHECKING` 前向引用，不在运行时导入 `invocation.py`。

- [x] **Step 1: 写失败测试覆盖描述符和 Registry**

```python
def test_registry_rejects_duplicate_provider_before_freeze() -> None:
    registry = CapabilityRegistry()
    registry.register(_Provider("db_session"))
    with pytest.raises(CapabilityRegistrationError) as error:
        registry.register(_Provider("db_session"))
    assert error.value.category == "capability_duplicate"

def test_resolve_is_dependency_first_and_deterministic() -> None:
    registry = CapabilityRegistry()
    registry.register(_Provider("handler", dependencies=("model", "db")))
    registry.register(_Provider("model"))
    registry.register(_Provider("db"))
    registry.freeze()
    assert [item.name for item in registry.resolve(("handler",))] == ["db", "model", "handler"]
```

同时覆盖非法名称、空版本、freeze 后注册、required 缺失、dependency 缺失、自依赖、多节点环、输入顺序不影响结果和 provider 只出现一次。

- [x] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_agent_capability_registry.py`  
Expected: FAIL because `capabilities.py` does not exist.

- [x] **Step 3: 实现不可变描述符和 Registry**

实现以下稳定错误：

```python
class CapabilityError(RuntimeError):
    category: str

class CapabilityRegistrationError(CapabilityError): ...
class CapabilityResolutionError(CapabilityError): ...
```

`resolve()` 使用 DFS 三色标记检测环，依赖名称排序后访问，最后返回 `tuple[CapabilityProvider, ...]`。错误只能包含能力名和分类。

- [x] **Step 4: 运行 Registry 测试**

Run: `pytest -q tests/test_agent_capability_registry.py`  
Expected: PASS.

- [x] **Step 5: 检查格式**

Run: `python -m compileall -q center/backend/app/agents/capabilities.py && git diff --check`  
Expected: exit 0.

### Task 2: Invocation Context、取消、原子启动和关闭

**Files:**
- Create: `center/backend/app/agents/invocation.py`
- Create: `tests/test_agent_invocation_lifecycle.py`
- Modify: `tests/test_agent_capability_registry.py`

**Interfaces:**
- Consumes: `CapabilityRegistry.resolve(required)` 与 Provider 的 `start(context, dependencies)`。
- Produces: `CancellationToken`、`AgentInvocationContext`、`AgentInvocationScope`、`AgentInvocationHost.open()`、`cancel()`、`shutdown()`。

- [x] **Step 1: 写失败测试覆盖启动事务和关闭**

```python
def test_partial_start_failure_rolls_back_in_reverse_order() -> None:
    events: list[str] = []
    registry = _registry_with_recording_providers(events, fail_on="handler")
    with pytest.raises(CapabilityStartupError):
        AgentInvocationHost().open(registry, _context(), ("handler",))
    assert events == ["start:db", "start:model", "start:handler", "request:model", "request:db", "wait:model", "wait:db"]

def test_close_requests_all_before_waiting_in_reverse_order() -> None:
    events: list[str] = []
    scope = AgentInvocationHost().open(_registry(events), _context(), ("handler",))
    scope.close("invocation_close", 1.0)
    assert events[-6:] == ["request:handler", "request:model", "request:db", "wait:handler", "wait:model", "wait:db"]
```

同时覆盖 first-reason-wins、allowed capability 交集、依赖值映射、关闭异常隔离、总期限、幂等 close、关闭后 get、重复活动 task、shutdown 后拒绝 open、shutdown 取消全部 Scope 和错误文本不含 lease token。

- [x] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_agent_invocation_lifecycle.py`  
Expected: FAIL because `invocation.py` does not exist.

- [x] **Step 3: 实现 Invocation 生命周期**

`CancellationToken.cancel(reason)` 只接受设计中的固定原因并返回是否首次设置。`AgentInvocationScope.close()` 先取消、再逆序 request、再按 monotonic 剩余总期限逆序 wait；聚合错误为不含 Provider 配置的 `CapabilityCloseError`。

`AgentInvocationHost` 使用锁保护 accepting 和 `task_id -> scope`。open 在发布 Scope 前再次检查 accepting，shutdown 与 open 竞态时关闭未发布 Scope并返回 `invocation_cancelled`。

- [x] **Step 4: 运行生命周期和 Registry 测试**

Run: `pytest -q tests/test_agent_capability_registry.py tests/test_agent_invocation_lifecycle.py`  
Expected: PASS.

- [x] **Step 5: 运行秘密边界测试**

Run: `pytest -q tests/test_secret_envelope.py tests/test_agent_invocation_lifecycle.py`  
Expected: PASS and no lease token appears in failures.

### Task 3: Capability Dispatcher 与 Worker 取消通知

**Files:**
- Modify: `center/backend/app/agents/runtime.py`
- Modify: `center/backend/app/agents/worker.py`
- Modify: `tests/test_agent_runtime_worker.py`
- Create: `tests/test_agent_capability_dispatcher.py`

**Interfaces:**
- Consumes: `AgentInvocationHost`、`CapabilityRegistry`、`AgentInvocationContext`。
- Produces: `AgentAssemblyPlan`、`CapabilityAgentDispatcher.dispatch()`、`cancel_active()`、`shutdown()`；Worker heartbeat 可选调用 `cancel_active()`。

- [x] **Step 1: 写失败测试覆盖 Dispatcher 生命周期**

```python
def test_capability_dispatcher_closes_scope_after_waiting_result() -> None:
    dispatcher, events = _dispatcher(result=AgentDispatchResult.waiting_external({"approval_id": "apr_1"}))
    result = dispatcher.dispatch(_claimed_task("approval"))
    assert result.state == "waiting_external"
    assert events[-2:] == ["request:agent_handler:approval", "wait:agent_handler:approval"]

def test_heartbeat_rejection_cancels_active_capability_invocation() -> None:
    # Handler waits on its Invocation cancellation token.
    result = _run_with_rejected_heartbeat()
    assert result.error_category == "heartbeat_rejected"
    assert result.cancellation_reason == "lease_lost"
```

同时覆盖 Handler 异常仍关闭、关闭失败覆盖普通成功、未知 Agent、Context factory 失败不启动能力、旧 Dispatcher heartbeat 行为不变和 Host shutdown 拒绝新调用。

- [x] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_agent_capability_dispatcher.py tests/test_agent_runtime_worker.py`  
Expected: FAIL because Capability Dispatcher and cancellation callback are absent.

- [x] **Step 3: 实现显式 Capability Dispatcher**

`AgentAssemblyPlan` 固定 `agent_type`、`handler_capability` 和 `required_capabilities`。Dispatcher 为每次调用打开 Scope，从 handler capability 取得具有 `run()` 的对象，在 `finally` 中关闭 Scope。当前 `AgentDispatcher` 和 `get_agent_dispatcher()` 不改默认行为。

- [x] **Step 4: 扩展 heartbeat monitor**

`_HeartbeatMonitor.mark_failed()` 在首次失败时调用可选 `on_failure(category)`；`run_agent_task_worker()` 若 Dispatcher 有 `cancel_active`，将 heartbeat 拒绝映射为 `lease_lost`，heartbeat 异常映射为 `lease_lost`。callback 异常只记录稳定 monitor 分类，不能让 heartbeat thread 静默退出。

- [x] **Step 5: 运行 Dispatcher 与 Worker 测试**

Run: `pytest -q tests/test_agent_capability_dispatcher.py tests/test_agent_runtime_worker.py`  
Expected: PASS.

### Task 4: 七 Agent 统一测试装配

**Files:**
- Create: `tests/agent_capability_runtime_helpers.py`
- Modify: `tests/test_agent_capability_dispatcher.py`
- Test: `tests/test_supervisor_agent.py`
- Test: `tests/test_observation_agent.py`
- Test: `tests/test_detection_agent.py`
- Test: `tests/test_diagnosis_agent.py`
- Test: `tests/test_approval_agent.py`
- Test: `tests/test_execution_verification_agent.py`
- Test: `tests/test_interaction_agent.py`

**Interfaces:**
- Consumes: 新 Capability Runtime 和现有七个 Handler 构造函数。
- Produces: 仅测试使用的 `build_capability_agent_dispatcher(session, overrides)`；不得从生产包导入测试 helper。

- [x] **Step 1: 写失败测试要求七个 Agent 都有装配计划**

```python
@pytest.mark.parametrize("agent_type", AGENT_TYPES)
def test_all_seven_agents_are_created_from_capability_scope(agent_type: str, session: Session) -> None:
    dispatcher, registry = build_capability_agent_dispatcher(session)
    assert dispatcher.has_handler(agent_type)
    assert registry.resolve((f"agent_handler:{agent_type}",))[-1].descriptor.name == f"agent_handler:{agent_type}"
```

额外断言 Diagnosis 缺模型能力时调用前失败，Approval/Execution 非 active 模式由现有 Handler 阻断，Handler Provider 只消费显式依赖。

- [x] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_agent_capability_dispatcher.py -k seven_agents`  
Expected: FAIL because test assembly helper does not exist.

- [x] **Step 3: 实现测试构造根**

注册 `db_session`、`agent_availability`、`collection_enqueuer`、两个 model factory、`channel_outbox` 和七个 handler capability。所有 Handle 为测试拥有且可观察关闭；不增加生产全局 Registry。

- [x] **Step 4: 运行七 Agent 现有测试**

Run:

```bash
pytest -q \
  tests/test_supervisor_agent.py tests/test_observation_agent.py \
  tests/test_detection_agent.py tests/test_diagnosis_agent.py \
  tests/test_approval_agent.py tests/test_execution_verification_agent.py \
  tests/test_interaction_agent.py tests/test_agent_capability_dispatcher.py
```

Expected: PASS.

### Task 5: 100 个固定诊断案例与旧新路径对比

**Files:**
- Create: `tests/fixtures/agent_capability_runtime/diagnosis_cases.json`
- Create: `tests/test_agent_capability_runtime_parity.py`
- Modify: `tests/agent_capability_runtime_helpers.py`

**Interfaces:**
- Consumes: 旧 `AgentDispatcher`、新 `CapabilityAgentDispatcher` 和同一个 deterministic diagnosis fixture handler。
- Produces: 100 个静态、无秘密案例的结构、风险和结果一致性证明。

- [x] **Step 1: 写失败测试固定数据契约**

```python
def test_diagnosis_parity_fixture_has_exactly_100_safe_cases() -> None:
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert len(cases) == 100
    assert len({case["case_id"] for case in cases}) == 100
    assert_no_secret_material(cases, path="capability_runtime_fixture")

@pytest.mark.parametrize("case", _cases(), ids=lambda case: case["case_id"])
def test_legacy_and_capability_dispatchers_preserve_diagnosis_contract(case) -> None:
    assert _normalized(_legacy(case)) == _normalized(_capability(case))
```

- [x] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_agent_capability_runtime_parity.py`  
Expected: FAIL because fixture and test adapter are absent.

- [x] **Step 3: 创建固定案例**

提交 96 个完整组合案例和 4 个多 Playbook 边界案例。每项只包含 `case_id`、`runtime_mode`、`evidence_revision_state`、`severity`、`actionability`、`playbook_ids` 和 `expected`；不得包含地址、凭据、命令或原始日志。

- [x] **Step 4: 实现仅测试对比适配器**

同一个 deterministic handler 根据 case 返回 `AgentDispatchResult`。旧新 Dispatcher 分别运行，归一化时只排除时间和随机 ID，比较 state、schema keys、severity、needs_action、requested_observation、playbook IDs 和安全字段集合。

- [x] **Step 5: 运行固定数据和 Prompt eval**

Run: `pytest -q tests/test_agent_capability_runtime_parity.py tests/test_diagnosis_prompt_evals.py`  
Expected: PASS.

### Task 6: 总验证、计划回写与提交

**Files:**
- Modify: `docs/superpowers/plans/2026-08-23-dsh-reference-agent-runtime-research-and-refactor.md`
- Modify: `docs/superpowers/plans/2026-08-23-agent-capability-runtime.md`

**Interfaces:**
- Consumes: Task 1-5 的代码与测试。
- Produces: 已验证的 Task 7 提交；生产默认入口保持旧路径。

- [x] **Step 1: 运行目标测试**

```bash
pytest -q \
  tests/test_agent_capability_registry.py \
  tests/test_agent_invocation_lifecycle.py \
  tests/test_agent_capability_dispatcher.py \
  tests/test_agent_capability_runtime_parity.py \
  tests/test_agent_runtime_worker.py \
  tests/test_diagnosis_agent.py
```

- [x] **Step 2: 运行现有七 Agent 回归**

```bash
pytest -q \
  tests/test_supervisor_agent.py tests/test_observation_agent.py \
  tests/test_detection_agent.py tests/test_diagnosis_agent.py \
  tests/test_approval_agent.py tests/test_execution_verification_agent.py \
  tests/test_interaction_agent.py
```

- [x] **Step 3: 运行架构和静态验证**

```bash
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
python -m compileall -q center/backend/app/agents tests
pytest -q tests/test_repository_artifacts.py tests/test_smartops_development_skill.py
git diff --check
```

- [x] **Step 4: 验证生产入口未切换**

增加或保留测试断言 `get_agent_dispatcher(session)` 的返回类型仍为 `AgentDispatcher`，且发布依赖中无 DSH、Cordis 和 Node Runtime。

- [x] **Step 5: 回写计划并提交**

将本计划 Task 1-6 和总计划 Task 7 Step 1-5 标记完成，然后提交：

```bash
git add \
  center/backend/app/agents/capabilities.py \
  center/backend/app/agents/invocation.py \
  center/backend/app/agents/runtime.py \
  center/backend/app/agents/worker.py \
  tests/agent_capability_runtime_helpers.py \
  tests/fixtures/agent_capability_runtime/diagnosis_cases.json \
  tests/test_agent_capability_registry.py \
  tests/test_agent_invocation_lifecycle.py \
  tests/test_agent_capability_dispatcher.py \
  tests/test_agent_capability_runtime_parity.py \
  tests/test_agent_runtime_worker.py \
  docs/superpowers/plans/2026-08-23-agent-capability-runtime.md \
  docs/superpowers/plans/2026-08-23-dsh-reference-agent-runtime-research-and-refactor.md
git commit -m "refactor: add agent capability invocation runtime"
```
