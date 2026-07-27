# SmartOps Agent Runtime Foundation Implementation Plan

> **For Codex:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 建立不依赖具体 Agent 业务的持久 Runtime、任务投递、租约恢复、查询 API 和独立容器。

**Architecture:** AgentTask 同时承担持久任务和事务 Outbox；创建任务与业务事件在同一数据库事务完成。Scheduler 扫描未投递或过期任务，Dramatiq 只传递 task_id，Runtime 使用 lease_token 条件更新保证重复投递一次生效。

**Tech Stack:** SQLAlchemy、Alembic、PostgreSQL、SQLite 测试、Dramatiq Redis Broker、FastAPI APIRouter、Docker Compose。

## Global Constraints

- 不实现任何具体模型 Prompt、审批策略或 SSH Tool。
- 不修改现有 CollectionRun 的状态含义。
- 所有 JSON 字段只保存结构化摘要和对象引用，不保存秘密。
- PostgreSQL 使用 `FOR UPDATE SKIP LOCKED`；SQLite 测试使用条件更新兼容路径。
- ID 使用不可预测前缀 UUID：`ags_`、`agtask_`、`agstep_`、`agevt_`、`agtc_`。

---

### Task 1: Runtime 合同和持久模型

**Files:**
- Create: `center/backend/app/agents/__init__.py`
- Create: `center/backend/app/agents/contracts.py`
- Modify: `center/backend/app/models.py`
- Create: `center/backend/alembic/versions/<revision>_add_agent_runtime_foundation.py`
- Test: `tests/test_agent_runtime_migration.py`
- Test: `tests/test_agent_runtime_foundation.py`

**Interfaces:**
- Produces: `AgentType`, `AgentSessionStatus`, `AgentTaskStatus`, `AgentEventEnvelope`, `AgentSession`, `AgentTask`, `AgentStep`, `AgentEvent`, `AgentToolCall`。

- [ ] **Step 1: 写失败的合同和迁移测试**

```python
def test_agent_runtime_contract_rejects_unknown_agent() -> None:
    with pytest.raises(ValidationError):
        AgentEventEnvelope(
            event_id="agevt_1",
            session_id="ags_1",
            event_type="task.created",
            producer="unknown",
            correlation_id="inc_1",
            causation_id="agtask_1",
            payload={},
        )


def test_agent_task_idempotency_key_is_unique(session) -> None:
    session.add_all([
        AgentTask(task_id="agtask_1", session_id="ags_1", agent_type="supervisor",
                  objective="plan", idempotency_key="incident:inc_1:rev:1"),
        AgentTask(task_id="agtask_2", session_id="ags_1", agent_type="supervisor",
                  objective="plan", idempotency_key="incident:inc_1:rev:1"),
    ])
    with pytest.raises(IntegrityError):
        session.commit()
```

- [ ] **Step 2: 运行测试确认缺少类型和表**

Run: `pytest -q tests/test_agent_runtime_foundation.py tests/test_agent_runtime_migration.py`

Expected: FAIL，原因是 Agent 合同、模型和迁移尚不存在。

- [ ] **Step 3: 定义精确合同**

```python
AgentType = Literal[
    "supervisor", "observation", "detection", "diagnosis",
    "approval", "execution_verification", "interaction",
]
AgentSessionStatus = Literal[
    "created", "running", "waiting_approval", "waiting_retry",
    "verifying", "completed", "blocked", "failed", "cancelled",
]
AgentTaskStatus = Literal[
    "queued", "claimed", "running", "succeeded",
    "retryable", "failed", "cancelled",
]

class AgentEventEnvelope(BaseModel):
    event_id: str
    session_id: str
    event_type: str
    producer: AgentType
    correlation_id: str
    causation_id: str | None = None
    schema_version: Literal["v1"] = "v1"
    payload: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
```

数据库模型必须包含：

- `AgentSession`: kind、goal、trigger_source、incident_id、asset_ids、evidence_revision、runtime_mode、status、risk_level、step_count、model_call_count、next_event_sequence、deadline_at、version、created/updated/ended_at。
- `AgentTask`: session_id、agent_type、objective、input_refs、priority、idempotency_key、status、attempts、max_attempts、next_attempt_at、last_enqueued_at、lease_token、lease_expires_at、heartbeat_at、error_category。
- `AgentStep`: session_id、task_id、agent_type、status、input_summary、decision、output_summary、model_workload、started/ended_at。
- `AgentEvent`: event_id、session_id、sequence、event_type、producer、payload、correlation_id、causation_id、created_at；`event_id` 唯一，且唯一 `(session_id, sequence)`。
- `AgentToolCall`: step_id、tool_name、tool_version、risk_level、input_hash、output_summary、status、duration_ms、audit_id。

- [ ] **Step 4: 实现 Alembic 升降级**

升级创建全部表、索引和外键；降级按 ToolCall、Event、Step、Task、Session 逆序删除。所有时间列使用 timezone-aware DateTime。

- [ ] **Step 5: 运行模型、SQLite 和 PostgreSQL 迁移测试**

Run: `pytest -q tests/test_agent_runtime_foundation.py tests/test_agent_runtime_migration.py tests/test_alembic_migrations.py`

Expected: PASS。

- [ ] **Step 6: 提交**

```bash
git add center/backend/app/agents center/backend/app/models.py center/backend/alembic tests/test_agent_runtime_foundation.py tests/test_agent_runtime_migration.py
git commit -m "feat: add persistent agent runtime models"
```

### Task 2: AgentRuntimeRepository 与租约

**Files:**
- Create: `center/backend/app/agents/repository.py`
- Test: `tests/test_agent_runtime_repository.py`

**Interfaces:**
- Consumes: Task 1 的模型和合同。
- Produces: `AgentRuntimeRepository`、`ClaimedAgentTask`。

- [ ] **Step 1: 写并发、幂等和租约失败测试**

```python
def test_duplicate_enqueue_returns_existing_task(session) -> None:
    repo = AgentRuntimeRepository(session)
    first = repo.enqueue_task("ags_1", "diagnosis", "diagnose", {},
                              "incident:inc_1:revision:1:diagnosis")
    second = repo.enqueue_task("ags_1", "diagnosis", "diagnose", {},
                               "incident:inc_1:revision:1:diagnosis")
    assert second.task_id == first.task_id


def test_stale_lease_cannot_complete_task(session) -> None:
    claimed = repo.claim_task(task_id, lease_seconds=300)
    assert repo.complete_task(task_id, "wrong-token", {}) is False
    assert repo.complete_task(task_id, claimed.lease_token, {}) is True
```

同时覆盖：两个 Worker 并发领取同一任务、heartbeat 延长租约、retryable 指数退避、max_attempts 后 failed、session version 冲突、并发追加事件得到连续且不重复的 sequence、相同 event_id 重放只落库一次。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_agent_runtime_repository.py`

- [ ] **Step 3: 实现仓储接口**

```python
class AgentRuntimeRepository:
    def create_session(self, *, kind: str, goal: str, trigger_source: str,
                       incident_id: str | None = None,
                       asset_ids: list[str] | None = None,
                       evidence_revision: int | None = None,
                       runtime_mode: str,
                       actor_user_id: int | None = None) -> AgentSession: ...

    def enqueue_task(self, session_id: str, agent_type: AgentType,
                     objective: str, input_refs: dict[str, Any],
                     idempotency_key: str, priority: int = 100,
                     max_attempts: int = 3) -> AgentTask: ...

    def claim_task(self, task_id: str, lease_seconds: int = 300) -> ClaimedAgentTask | None: ...
    def heartbeat_task(self, task_id: str, lease_token: str, lease_seconds: int = 300) -> bool: ...
    def complete_task(self, task_id: str, lease_token: str,
                      output_summary: dict[str, Any]) -> bool: ...
    def fail_task(self, task_id: str, lease_token: str, *,
                  retryable: bool, error_category: str) -> AgentTask | None: ...
    def append_event(self, envelope: AgentEventEnvelope) -> AgentEvent: ...
```

调用方必须从统一 `AgentRuntimeModePolicy` 显式传入运行模式，仓储层不得默认启用 Agent。所有状态更新使用当前状态和 lease_token 条件；仓储方法不调用 Redis。

`append_event()` 在 PostgreSQL 中锁定 AgentSession 行，读取并递增 `next_event_sequence` 后写事件；SQLite 测试路径使用带 version 的条件更新和冲突重试。禁止用 `MAX(sequence) + 1`，否则并发 Agent 会产生重复序号。

- [ ] **Step 4: 运行仓储与数据库测试**

Run: `pytest -q tests/test_agent_runtime_repository.py tests/test_database_foundation.py`

Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add center/backend/app/agents/repository.py tests/test_agent_runtime_repository.py
git commit -m "feat: add durable agent task repository"
```

### Task 3: Runtime 调度、Worker 和恢复

**Files:**
- Create: `center/backend/app/agents/runtime.py`
- Create: `center/backend/app/agents/worker.py`
- Create: `center/backend/app/scheduler/agents.py`
- Modify: `center/backend/app/scheduler/service.py`
- Test: `tests/test_agent_runtime_worker.py`
- Test: `tests/test_scheduler_service.py`

**Interfaces:**
- Produces: `AgentDispatcher`, `run_agent_task_worker()`、`enqueue_agent_task()`、`dispatch_agent_tasks()`。

- [ ] **Step 1: 写重复投递、Broker 故障和过期租约测试**

```python
def test_duplicate_delivery_executes_dispatcher_once(session) -> None:
    first = run_agent_task_worker(session, task_id, dispatcher)
    duplicate = run_agent_task_worker(session, task_id, dispatcher)
    assert first["status"] == "succeeded"
    assert duplicate == {"task_id": task_id, "status": "ignored"}
    assert dispatcher.calls == [task_id]
```

Scheduler 测试必须证明：数据库已创建任务但 Redis 发送失败时保持 queued；达到重投递窗口后重新发送；运行中租约过期后进入 retryable 再发送。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_agent_runtime_worker.py tests/test_scheduler_service.py -k agent`

- [ ] **Step 3: 实现 Dispatcher 和 Dramatiq actor**

```python
class AgentHandler(Protocol):
    def run(self, task: ClaimedAgentTask) -> dict[str, Any]: ...

class AgentDispatcher:
    def __init__(self, handlers: Mapping[AgentType, AgentHandler]) -> None: ...
    def dispatch(self, task: ClaimedAgentTask) -> dict[str, Any]: ...

def run_agent_task_worker(session: Session, task_id: str,
                          dispatcher: AgentDispatcher) -> dict[str, Any]: ...

@dramatiq.actor(queue_name="agent-runtime", max_retries=0)
def run_agent_task_message(task_id: str) -> dict[str, Any]: ...
```

Worker 只让数据库决定重试，不使用 Dramatiq 自动重试，避免双重重试计数。

- [ ] **Step 4: 实现 Scheduler 恢复**

`dispatch_agent_tasks()` 使用 `FOR UPDATE SKIP LOCKED` 扫描：

- queued 且未投递；
- queued 且 `last_enqueued_at` 超过 120 秒；
- retryable 且 `next_attempt_at <= now`；
- claimed/running 且 `lease_expires_at < now`。

- [ ] **Step 5: 运行 Worker、Scheduler 和并发测试**

Run: `pytest -q tests/test_agent_runtime_worker.py tests/test_scheduler_service.py`

Expected: PASS。

- [ ] **Step 6: 提交**

```bash
git add center/backend/app/agents center/backend/app/scheduler tests/test_agent_runtime_worker.py tests/test_scheduler_service.py
git commit -m "feat: run and recover durable agent tasks"
```

### Task 4: Runtime 查询 API 与权限

**Files:**
- Create: `center/backend/app/agents/api.py`
- Create: `center/backend/app/agents/schemas.py`
- Modify: `center/backend/app/main.py`
- Modify: `center/backend/app/auth/service.py`
- Test: `tests/test_agent_runtime_api.py`

**Interfaces:**
- Produces:
  - `GET /api/agent/runtime/status`
  - `GET /api/agent/sessions`
  - `GET /api/agent/sessions/{session_id}`
  - `GET /api/agent/sessions/{session_id}/timeline`
  - `POST /api/agent/sessions/{session_id}/cancel`
  - `POST /api/agent/sessions/{session_id}/retry`

- [ ] **Step 1: 写权限和响应合同测试**

运维人员可 GET；只有系统管理员可 cancel/retry。timeline 按 sequence 排序，不返回模型原始 Prompt、秘密字段或未截断 Tool 输出。

- [ ] **Step 2: 运行测试确认 404**

Run: `pytest -q tests/test_agent_runtime_api.py`

- [ ] **Step 3: 实现 APIRouter**

`main.py` 只执行 `app.include_router(agent_router)`；业务查询和状态修改留在 `agents/api.py` 与 repository，不继续扩大主入口文件。

- [ ] **Step 4: 运行 API 和认证回归**

Run: `pytest -q tests/test_agent_runtime_api.py tests/test_center_auth.py tests/test_api_contracts.py`

- [ ] **Step 5: 提交**

```bash
git add center/backend/app/agents center/backend/app/main.py center/backend/app/auth/service.py tests/test_agent_runtime_api.py
git commit -m "feat: expose agent runtime inspection APIs"
```

### Task 5: 独立 Runtime 服务与发布包

**Files:**
- Modify: `deploy/docker-compose/docker-compose.center.yaml`
- Modify: `deploy/docker-compose/docker-compose.yaml`
- Modify: `deploy/docker-compose/.env.example`
- Modify: `deploy/release/manifest.yaml`
- Modify: `deploy/release/build_online_release.sh`
- Modify: `scripts/install.sh`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Produces: `center-agent-runtime` Compose 服务和环境变量。

- [ ] **Step 1: 写仓库制品失败测试**

断言 Compose 存在独立服务、命令和 `agent-runtime` 队列；依赖 PostgreSQL、Redis、Cloud URL 和持久加密密钥；不挂载 raw-log 卷。

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_repository_artifacts.py -k agent_runtime`

- [ ] **Step 3: 增加 Compose 服务**

```yaml
center-agent-runtime:
  image: smartops-center-backend:latest
  command: ["dramatiq", "center.backend.app.agents.worker", "--queues", "agent-runtime"]
  restart: unless-stopped
```

环境包含 `DATABASE_URL`、`REDIS_URL`、`SMARTOPS_CLOUD_URL`、`SMARTOPS_CENTER_ENCRYPTION_KEY`、`SMARTOPS_AGENT_RUNTIME_MODE`。健康检查同时验证 PostgreSQL、Redis 和配置模式。

- [ ] **Step 4: 更新安装顺序**

迁移成功后再启动 Runtime；升级前先停止 Runtime、Worker 和 Scheduler；备份失败时三者保持停止。

- [ ] **Step 5: 运行制品测试和 Compose 配置检查**

Run: `pytest -q tests/test_repository_artifacts.py`

Run: `docker compose --env-file deploy/docker-compose/.env.example -f deploy/docker-compose/docker-compose.center.yaml config`

Expected: PASS，Compose 输出包含 `center-agent-runtime`。

- [ ] **Step 6: 提交**

```bash
git add deploy scripts/install.sh tests/test_repository_artifacts.py
git commit -m "feat: package the independent agent runtime"
```

## Phase Acceptance

- PostgreSQL 和 SQLite 测试全部通过。
- Redis 不可用时任务不丢失，恢复后自动投递。
- Runtime 重启后过期租约恢复且不重复完成。
- API 不暴露秘密或原始模型上下文。
- Runtime 与 collection worker 是独立服务和队列。
- 此阶段没有调用模型、SSH 或 Playbook。
