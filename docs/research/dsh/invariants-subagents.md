# DSH Runtime Invariant、Subagent 与 SmartOps Provider 研究

状态：Task 5 研究结论
研究基线：`dsh-v0.1.1-rc.2` / `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e`
研究日期：2026-08-26

## 1. 结论

SmartOps 应采用“模块拥有不变量、Runtime 统一执行”的结构，并把静态结构检查、事务内强制检查、周期一致性检查分开。DSH Subagent 契约可作为未来 Provider 的接口参照，但首期只实现 `smartops_native`，不实现 Subagent、不加载外部 Provider，也不改变七个垂直 Agent 的职责。

## 2. DSH package-owned invariant

DSH 的 `InvariantRegistry` 以完整 package 名称注册 installer。名称重复立即失败；启用的 installer 在独立 child scope 中启动，安装失败会释放 scope 和名称保留，disposer 负责卸载监听器。`InvariantError` 带稳定 `INVARIANT` code 和 owner package。各 package 的 companion `invariant.ts` 监听自己拥有的生命周期事件，例如 Agent 禁止重复状态通知、Tool 检查 pre/execute/post 单调顺序、冻结结果和 turn enclosure。

这类检查既不是普通日志，也不是离线 lint：它观察跨时间的事件顺序，违反时同步抛错，阻止当前路径继续。DSH 还用 package 内测试验证 invariant 自身，用 loader composition 测试验证 companion 被实际安装。

SmartOps 适配为：静态 checker 继续检查迁移、队列和代码结构；事务内不变量由 Repository 或 Guard 在副作用前强制；跨记录不变量由 Scheduler 分页扫描、告警并隔离，不在扫描器里自动修复业务事实。

## 3. 九项在线不变量目录

| invariant | 观察来源 | 阻断点 | 安全错误分类 | 测试名称 |
|---|---|---|---|---|
| `terminal_task_immutable` | AgentTask 状态、version、lease token 和结果事件 | claim、heartbeat、complete、fail 的条件更新 | `agent_terminal_task_mutation` | `test_terminal_task_cannot_be_reclaimed_or_completed` |
| `tool_requires_running_step` | AgentToolCall.step_id 与 AgentStep.status | Tool Pipeline resolve 和 execute 前 | `agent_tool_without_running_step` | `test_tool_call_requires_running_step` |
| `lease_owner_only_commit` | AgentTask.lease_token、lease_expires_at、Worker token | 工具执行前和结果事务提交前 | `agent_task_lease_lost` | `test_lost_lease_cannot_commit_success` |
| `diagnosis_has_no_action_side_effect` | runtime_mode、Agent 类型、ApprovalRequest 和 ActionRun 创建来源 | approval/action 创建事务与 action queue 投递前 | `agent_mode_side_effect_blocked` | `test_diagnosis_mode_cannot_create_approval_or_action` |
| `waiting_approval_has_valid_request` | AgentSession/Task waiting 状态、ApprovalRequest、过期时间和 session linkage | 进入 waiting 状态前及 Scheduler 周期检查 | `agent_waiting_approval_orphaned` | `test_waiting_approval_requires_live_linked_request` |
| `approval_snapshot_matches_execution` | 审批 snapshot、Playbook hash、参数 hash、asset IDs、evidence revision | ActionRun 创建前和远端发送前 | `agent_approval_snapshot_mismatch` | `test_execution_rejects_changed_approval_snapshot` |
| `single_asset_write_lease` | AssetActionLease.asset_id、fence token、expires_at、uncertain 状态 | 写租约领取和远端命令发送前 | `agent_asset_write_lease_conflict` | `test_asset_has_at_most_one_effective_write_lease` |
| `model_budget_bounded` | AgentSession.model_call_count、调用上限和 reservation version | Cloud 请求前的原子预算预占 | `agent_model_budget_exhausted` | `test_concurrent_model_calls_cannot_exceed_session_budget` |
| `terminal_event_has_causal_start` | AgentEvent 类型、sequence、correlation_id、causation_id、Task/Step linkage | append_event 事务和 Scheduler 周期扫描 | `agent_event_causation_invalid` | `test_terminal_event_requires_matching_start_and_causation` |

事务内 P0 检查失败必须阻断副作用，返回稳定中文安全错误并记录对象 ID；不得记录输入参数、日志原文、凭据或异常堆栈。周期检查发现历史不一致时标记 Session 阻断并告警，不伪造开始事件、不自动批准、不释放 uncertain 租约。

## 4. DSH Subagent Provider 契约

DSH 以注册名称解析 Provider，并通过版本化 `subagent/descriptor` 持久记录 provider、one-shot/continuable、persona、agent model 和 tool filter。descriptor 在创建工作前做无损 JSON 快照；未知版本或未知字段失败。深度从持久 session lineage 单调计算，工具 allow/deny 在子作用域重新应用。

一次运行发布 start/end 配对，并区分 completed、max-tokens、aborted、error 和 refusal。父取消先自上而下传播，释放时子优先；continuable child 需要持久 Session、精确 live parent 授权和 cold resume。Provider removal、取消、监听器异常与清理失败都被结构化观察，不能把失败报告为成功。

SmartOps 只借鉴 Provider 命名、能力描述、调用前协商、结构化输出、工具过滤、取消、deadline 和 lineage。七个 Agent 不是可递归 Subagent：它们通过 PostgreSQL AgentTask 和 causation 链协作，不通过进程内父 Agent 拥有关系协作。

## 5. SmartOps Agent Provider 最小契约

```python
@dataclass(frozen=True)
class AgentProviderCapabilities:
    structured_output: bool
    tool_filter: bool
    cancellation: bool
    deadline: bool
    continuation: bool
    max_depth: int
```

首期唯一 Provider 为 `smartops_native`：`structured_output=True`、`tool_filter=True`、`cancellation=True`、`deadline=True`、`continuation=False`、`max_depth=0`。Provider descriptor 还必须包含稳定名称、版本、支持的 Agent 类型和结构化响应版本。

Invocation 在 Handler 构造前声明所需能力。缺少结构化输出、工具过滤、取消或 deadline 时返回 `agent_provider_capability_missing`，不能运行后降级；请求 continuation 或 depth 大于零时返回 `agent_provider_feature_unsupported`。Provider 不能自行扩大许可证、运行模式、工具、角色或风险策略计算出的能力交集。

## 6. 明确拒绝边界

- 通用 Codex、Claude、DSH 子 Agent 不能取得生产 SSH、数据库登录、云访问密钥或任何凭据。
- 外部 Agent 不能获得审批工具、执行工具、ActionRun 创建权、资产写租约或 Playbook 执行入口。
- 不实现外部 Provider，不引入 DSH/Node Sidecar，不开放客户 Provider 配置、递归 Agent 或 continuation。
- 不用 Jobs 或进程内 child lifecycle 替代 AgentTask、Dramatiq 投递、数据库租约和 Scheduler 恢复。
- 将来外部 Provider 只能返回有 Schema 的建议投影；任何生产接入都需要新的设计、威胁建模、许可证能力和隔离验收。

## 7. 双侧证据与采用决策

<!-- evidence-matrix:start -->
| dsh_source | smartops_source | decision | reason | risk | verification |
|---|---|---|---|---|---|
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/runtime-diagnostics/invariants/src/index.ts,packages/runtime-diagnostics/invariants/tests/service.spec.ts` | `.agents/skills/smartops-development/scripts/check_agent_invariants.py,center/backend/app/agents/repository.py` | adapt | 采用 owner、稳定错误和可释放安装，将执行位置拆为静态、事务内和周期检查 | 只做静态检查无法发现跨事件竞态，所有检查都同步执行又会拖慢请求 | 每项不变量固定 owner、观察源、阻断点、错误分类和测试 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/core/tools/src/invariant.ts,packages/core/tools/tests/invariant.spec.ts` | `center/backend/app/agents/tool_registry.py,center/backend/app/agents/repository.py` | adopt | 工具阶段和结果终态必须单调，调用与 Step、租约的关联必须持续成立 | 失租或无 Step 的调用可能继续产生模型或业务结果 | 故障注入在每个阶段取消、失租和终结，结果提交必须失败关闭 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/subagent/subagent/src/descriptor.ts,packages/subagent/subagent/tests/service.spec.ts` | `center/backend/app/agents/contracts.py,center/backend/app/models.py::AgentTask` | adapt | 采用版本化 Provider descriptor 和结构化能力协商，lineage 继续用数据库 causation | 隐式 Provider 字段和动态 composition 会造成不可恢复或权限扩张 | descriptor 严格字段测试和调用前能力拒绝测试 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/subagent/subagent/src/depth.ts,packages/subagent/subagent/tests/continuation.spec.ts` | `center/backend/app/agents/supervisor_repository.py,center/backend/app/agents/repository.py` | reject | 首期 depth 为零、continuation 关闭，七 Agent 用耐久任务协作 | 递归子 Agent 会绕开诊断轮次、预算和任务恢复边界 | Provider 测试拒绝 depth 大于零和 continuation 请求 |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/subagent/subagent/src/lifecycle.ts,packages/subagent/subagent/src/continuation.ts` | `center/backend/app/agents/worker.py,center/backend/app/scheduler/agents.py` | adapt | 采用取消传播、start/end 配对和子先释放思想，但由 Invocation 与任务租约实现 | 清理失败被当成成功会提交错误终态，父子进程内所有权无法跨重启 | Worker 停机、取消、关闭失败和租约恢复测试验证终态及 causation |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/subagent/subagent-codex/src/run.ts,packages/subagent/subagent-claude-code/src/run.ts` | `center/backend/app/agents/tool_registry.py,center/backend/app/worker/actions.py` | reject | 通用开发 Agent 不进入生产 Runtime，也不获得运维工具和客户凭据 | 外部 CLI 的工具与持久边界无法证明符合 SmartOps 审批和执行不变量 | 发布制品、依赖和 Capability Registry 测试确认不存在外部 Provider |
| `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e:packages/jobs/jobs/src/index.ts,packages/jobs/jobs-local/src/index.ts` | `center/backend/app/agents/repository.py,deploy/docker-compose/docker-compose.center.yaml` | reject | 不用进程内 Jobs 替代 PostgreSQL 任务、Dramatiq 队列和部署消费者 | 进程重启或多副本下会丢失领取权和恢复语义 | 队列拓扑检查和 PostgreSQL 多 Worker 租约集成测试 |
<!-- evidence-matrix:end -->

## 8. 后续实现输入

Task 11 应按本目录逐项实现九项在线检查；Task 12 才创建 `smartops_native` Provider。Task 7 的 Capability Registry 只提供生命周期和能力冻结，不提前实现外部 Provider 或 Subagent。
