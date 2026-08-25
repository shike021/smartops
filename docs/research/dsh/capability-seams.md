# DSH Capability Seam、Scope 与生命周期研究

状态：Task 2 研究结论  
研究基线：`dsh-v0.1.1-rc.2` / `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e`  
研究日期：2026-08-25

## 1. 结论

SmartOps 应借鉴 DSH 的三项机制，但不能照搬其运行时：

1. 用稳定的 Service Definition、Provider、Consumer 三方契约隔离能力实现。
2. 为每次已领取的 Agent Task 创建 Invocation Scope，集中拥有本次调用的模型、Prompt、工具、取消信号和可回收资源。
3. Provider 启动必须是未发布事务，成功后才发布能力；关闭必须逆序、幂等并等待静默。

SmartOps 必须继续以 PostgreSQL 中的任务、租约、审批、执行和业务事实作为耐久控制面。Invocation Scope 是进程内组合和资源所有权边界，不是身份、租户、凭据或执行权限边界。

## 2. DSH 源码证据

所有引用均固定到基线 SHA，不引用移动中的 `master`。

| 子系统 | 固定 SHA | 实现证据 | 测试证据 | 观察 |
|---|---|---|---|---|
| Agent | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e` | `packages/core/agent/src/index.ts`：`AgentRegistry`、`AgentFactory`、`AgentHandle`、未发布 setup 和 factory slot | `packages/core/agent/tests/agent.spec.ts`：factory 缺失、重复注册、owner dispose 后清除 | registry 与具体 loop 分离；调用方持有关闭能力；setup 失败不发布半成品 |
| Agent Loop | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e` | `packages/core/agent-loop/src/index.ts`：`FactoryOwnership`、`PreparedAgent`、`raceAbortCall`、逆序 dispose | `packages/core/agent-loop/tests/scope-lifecycle.spec.ts`、`cancel.spec.ts`：创建回滚、取消、作用域清理 | create/resume 是可取消事务；Provider 卸载会停止并等待其创建的 Agent |
| Scope | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e` | `packages/core/scope/src/index.ts`、`store.ts`：`createScope`、`Scope.dispose`、`ScopedLayers.effect` | `packages/core/scope/tests/scope.spec.ts`、`store.spec.ts`：父子可见性、幂等释放、精确撤销 | 注册的可见性与所有权来自同一 Context；作用域只隔离显式支持 Scope 的注册表 |
| System Prompt | `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e` | `packages/core/system-prompt/src/index.ts`：`PromptLayer`、`ScopedLayers`、section/context/tools/variable/assemble | `packages/core/system-prompt/tests/scoped.spec.ts`、`system-prompt.spec.ts`：shadow、重复、释放、严格变量 | Prompt 是有序、可组合、按作用域覆盖的结构；未知变量和非法工具顺序失败而非静默降级 |

DSH 文档进一步明确：

- `docs/architecture.md` 把 capability seam 定义为 Service Definition、Provider、Consumer 三个角色。
- `docs/cordis-primer.md` 要求每项注册都有 disposer，相关资源放在同一 effect 中控制反向释放顺序。
- `docs/capability-seams.md` 展示接口、多个 Provider 与 Consumer 的依赖图，而非让 Consumer 依赖具体实现。
- `packages/core/scope/README.md` 明确 Scope 不是 sandbox 或 authority boundary，且把 scoped context 交给代码会同时暴露 minter 可解析的服务。
- `packages/core/system-prompt/README.md` 将 Prompt section、变量和工具 schema 作为同一装配边界。

因此 SmartOps 不应向 Agent Handler 暴露类似 DSH 的完整服务容器，只能通过类型化的 `AgentInvocationContext` 提供已授权能力。

## 3. SmartOps 当前生产生命周期

当前实际调用链如下：

1. `center/backend/app/scheduler/agents.py::dispatch_agent_tasks()` 恢复过期租约，使用条件更新领取一次发布权，然后投递任务 ID。
2. `center/backend/app/agents/worker.py::run_agent_task_message` 消费 `agent-runtime` 队列；Dramatiq 自身重试为 0，重试归数据库任务状态机管理。
3. `execute_agent_task_message()` 打开数据库 Session，并通过 `get_agent_dispatcher()` 构造本条消息专用的 Handler 映射。
4. `get_agent_dispatcher()` 注册确定性 Agent；`model_factory.py::ai_runtime_registration_enabled()` 使用持久许可证和有效 Runtime Mode 决定是否注册 Diagnosis 与 Interaction。
5. `AgentRuntimeRepository.claim_task()` 条件更新 `queued/retryable -> running`，生成租约 token、创建 running Step、增加 attempt 和会话版本。
6. Worker 启动独立心跳线程；心跳使用独立数据库 Session 延长租约，数据库调用有明确超时。
7. `AgentDispatcher.dispatch()` 按 `agent_type` 找到 Handler 并调用 `run()`；当前 Dispatcher 只管理映射，不拥有 Provider 或调用资源。
8. Handler 返回普通结果时，Worker 在有效租约下调用 `complete_task()`；返回 `waiting_external` 时调用 `defer_task()` 释放租约，再执行提交后的 enqueue callback。
9. Handler 抛错或心跳失败时，Worker 调用 `fail_task()`，按 attempts 与错误可重试属性进入 `retryable` 或 `failed`。
10. 审批、巡检和执行等外部工作通过 `finalize_external_task()` 幂等终结 `waiting_external`。
11. Scheduler 将过期的 claimed/running 租约恢复为 retryable；次数耗尽后终态失败。
12. Worker 的调用内关闭目前只覆盖心跳线程。Dramatiq 进程停机后，未完成调用依靠租约过期恢复；没有统一的 Provider 关闭句柄、调用取消传播或资源静默边界。

现有耐久链路保留不动。下一阶段只在第 5 步领取成功后、第 8/9 步写入终态前，引入 Invocation Scope。

## 4. 候选接口

以下是下一阶段生产实现的最小公开契约。它保持计划中约定的签名，并把资源所有权收敛到 Handle。

```python
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class CapabilityDescriptor:
    name: str
    version: str
    capabilities: frozenset[str]


class CapabilityProvider(Protocol):
    descriptor: CapabilityDescriptor

    def start(
        self,
        context: "AgentInvocationContext",
    ) -> "CapabilityHandle": ...


class CapabilityHandle(Protocol):
    def close(self) -> None: ...
```

字段语义：

- `name`：代码拥有的稳定 Provider 名称；同一 Invocation 内唯一，不能由客户输入覆盖。
- `version`：Provider 契约版本，不是镜像版本；Registry 在启动前检查兼容范围。
- `capabilities`：Provider 实际提供的细粒度能力集合。它只能缩小本次调用已授权能力，不能扩大许可证、模式、角色或工具策略。
- `start(context)`：在未发布阶段获取资源并完成自检。返回前，Consumer 看不到该 Provider。
- `close()`：幂等释放 Provider 在本次 Invocation 中拥有的全部资源。实现可以内部等待异步资源，但 Registry 负责总关闭期限。

`AgentInvocationContext` 至少包含：`session_id`、`task_id`、`step_id`、`agent_type`、有效 Runtime Mode、不可变许可证快照、操作者身份、截止时间、取消令牌、预算、允许能力、允许工具、correlation ID 和 causation ID。它不包含凭据明文，也不提供任意服务定位器。

## 5. 注册与关闭协议

### 5.1 启动

1. Registry 校验名称唯一、版本兼容、依赖闭包和允许能力。
2. 按确定性拓扑顺序调用 `start()`，但尚不向 Handler 发布能力视图。
3. 任一 Provider 启动失败，立即触发取消，并对已启动 Handle 逆序 `close()`。
4. 所有 Provider 启动成功后，冻结只读能力视图，再构造并运行 Handler。

注册失败属于调用准备失败：缺少必需能力时任务不得运行。配置或版本错误记为非重试；短暂网络或依赖健康异常可按显式错误分类重试。不得因为模型 Provider 缺失而悄悄换成另一个模型或关闭安全检查。

### 5.2 依赖在运行中消失

- 本地进程内 Provider 被卸载视为 Runtime 终止事件，立即取消依赖它的 Invocation。
- 远端模型、数据库或渠道连接失败由 Provider 返回类型化错误；是否重试由耐久控制面决定。
- 已发送的写操作如果结果未知，必须进入 `uncertain`，不能自动重试。
- 第一版不支持生产热插拔。Provider 变更通过 Worker 重启生效，避免同一任务中途改变能力集合。

### 5.3 取消

- 用户取消、会话取消、租约丢失、截止时间到达和 Worker 停机共同汇入一个取消令牌。
- Provider、模型客户端和 Tool Pipeline 必须显式接收并轮询或传播该令牌。
- 取消阻止新的模型调用和工具调用；已经发出的写操作按确定结果或 `uncertain` 收口。
- 取消后仍执行逆序关闭，并且失去租约的 Worker 不能提交成功。

### 5.4 关闭超时

- Registry 为整次关闭设置有限期限，并记录每个未静默 Provider 的名称和安全错误类别。
- `close()` 必须幂等；重复调用等待同一关闭过程，不重复释放资源。
- 关闭超时后 Invocation 不能标记成功。只读调用可进入 retryable；含潜在写副作用的调用进入隔离或 `uncertain`。
- 进程退出不能等待无限期。最终恢复仍由数据库租约和 Scheduler 负责。

## 6. 采用边界

<!-- evidence-matrix:start -->
| dsh_source | smartops_source | decision | reason | risk | verification |
|---|---|---|---|---|---|
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:docs/architecture.md,docs/capability-seams.md` | `center/backend/app/agents/runtime.py::AgentDispatcher` | adapt | 用 Definition、Provider、Consumer 替换仅有 Handler 映射的装配方式，同时保留 Python Protocol 和代码拥有的注册表 | 过度通用化会形成客户插件入口并扩大执行面 | 单元测试覆盖重复名称、依赖缺失、版本不兼容和能力不足均失败关闭 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/agent-loop/src/index.ts,packages/core/agent-loop/tests/scope-lifecycle.spec.ts` | `center/backend/app/agents/worker.py::run_agent_task_worker` | adopt | 未发布启动、逆序回滚、单一关闭句柄适合每次已领取任务 | 关闭不完整会泄漏线程或让失租任务继续写入 | 故障注入测试逐个启动阶段并断言未发布、逆序关闭和无成功提交 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/scope/src/index.ts,packages/core/scope/tests/scope.spec.ts` | `center/backend/app/agents/worker.py::execute_agent_task_message,center/backend/app/agents/repository.py::claim_task` | adapt | 在领取后创建 Invocation Scope，把进程资源寿命绑定到一次 attempt | 若把 Scope 当权限边界会绕过许可证、审批和租约 | 安全测试证明移除允许能力后 Provider 不能恢复它，失租后结果不能提交 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/scope/README.md` | `center/backend/app/agents/model_factory.py::_licensed_claims,center/backend/app/agents/tool_registry.py` | reject | 不向 Handler 暴露原始服务容器，Scope 的服务可达性不是安全隔离 | Agent 可能解析未授权服务或读到秘密 | 静态检查禁止 Handler 参数出现容器类型，秘密扫描覆盖 Prompt、状态、审计和日志 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/system-prompt/src/index.ts,packages/core/system-prompt/tests/scoped.spec.ts` | `center/backend/app/agents/diagnosis.py,center/backend/app/agents/interaction.py` | defer | 有序 Prompt Layer 属于 Task 4，本任务只确定它由 Invocation Scope 拥有 | 提前实现会与工具和上下文研究产生重复接口 | Task 4 测试覆盖 section 顺序、变量严格解析、作用域覆盖和释放 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/agent/src/index.ts,packages/core/agent/tests/agent.spec.ts` | `center/backend/app/agents/repository.py,center/backend/app/scheduler/agents.py` | reject | 不用进程内 live registry 替换 SmartOps 的数据库任务、租约和恢复 | Worker 重启会丢失任务所有权和审批执行轨迹 | 重启集成测试以数据库恢复任务且不依赖进程对象 |
<!-- evidence-matrix:end -->

## 7. 下一阶段准入条件

生产重构开始前必须先补齐：Invocation 取消令牌、Provider 错误分类、关闭总期限、只读与写操作关闭失败策略，以及 Worker 停机触发取消的接线测试。以上契约通过后，才能把模型、Prompt、工具等能力逐个迁入 Registry。
