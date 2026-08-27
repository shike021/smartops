# DSH Reference Agent Runtime Research And Refactor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 以固定版本的 DeepSeek Harness 为研究参照，形成可复核的架构决策，并用 SmartOps 现有 Python 技术栈重建可直接作为正式产品基线的 Agent Runtime。

**Architecture:** 保留 PostgreSQL、Dramatiq、租约、幂等和业务状态机组成的持久控制原则，按最终模块边界重建作用域化的 Agent Runtime，包括能力注册、工具管线、Prompt 组装、上下文管理和运行时不变量。完成后一次切换到新内核并删除旧路径；DSH 只作为研究输入，不进入生产依赖、镜像或执行链路。

**Tech Stack:** Python 3、Pydantic、SQLAlchemy、PostgreSQL、Dramatiq、Redis、pytest、Alembic；研究基线为 DSH `0.1.1-rc.2` 对应的固定 Git commit。

## Global Constraints

- DSH 只作为源码研究对象，不加入 Center、Cloud 或发布包依赖。
- SmartOps 尚未正式发布，不为旧内部 Runtime、测试数据或临时接口保留长期兼容层。
- 七个逻辑 Agent、业务状态机、API 契约和持久事实归属保持不变。
- 审批和执行只在有效 `active` 模式接管；研究代码不能扩大副作用范围。
- 不引入自由 Shell、文件编辑、动态执行插件或模型生成命令。
- 所有客户可见文案保持简体中文，API 和持久 Schema 字段保持英文。
- 密码、私钥、Token、安装令牌和供应商 API Key 不进入 Agent 状态、Prompt、Spill、审计、缓存、日志或 API 响应。
- 每个阶段先设计、再写失败测试、再实现、再通过隔离测试或无副作用验证。
- 每个阶段必须运行 SmartOps invariant checker、目标测试和 `git diff --check`。
- 本计划是总计划；Task 7-12 每项在编码前必须生成独立阶段设计和实施计划，禁止一次性跨阶段重构。
- 最终发布只能有一套 Agent Runtime、Tool Pipeline、Prompt 组装和 Provider 路径；所有被替代代码必须删除。
- 允许重新设计尚未发布的内部 Schema 和压缩 Alembic 开发迁移，但最终 Center 和 Cloud 各自只能保留一个线性迁移头，并能从空数据库完整安装。

---

## File Structure

研究阶段创建：

```text
docs/research/dsh/
  baseline.md                  固定版本、commit、许可证和依赖证据
  capability-seams.md          生命周期和能力接口研究
  tool-runtime.md              工具 Schema、策略、并发和结果投影研究
  prompt-context.md            Prompt、Preset、Skill、Compaction 和 Spill 研究
  persistence-recovery.md      Session、持久化、任务和故障恢复研究
  invariants-subagents.md      在线不变量和 Subagent Provider 研究
  decision-matrix.md           adopt/adapt/reject/defer 总结
  smartops-gap-matrix.md       DSH 与 SmartOps 逐项差距
```

重构阶段的目标文件边界：

```text
center/backend/app/agents/capabilities.py       能力接口、描述符和注册表
center/backend/app/agents/invocation.py         单次调用 Context 和生命周期
center/backend/app/agents/tool_pipeline.py      工具执行阶段和单调 Guard
center/backend/app/agents/prompt_registry.py    Prompt section 和严格变量解析
center/backend/app/agents/context_budget.py     Token 预算、压缩决策和 Spill 引用
center/backend/app/agents/runtime_invariants.py 在线跨事件不变量
center/backend/app/agents/providers.py          Agent Provider 能力协商
```

`repository.py` 或其拆分后的 Repository 模块继续拥有持久状态，`worker.py` 继续拥有领取、心跳、完成和失败边界。`tool_registry.py` 的有效能力迁入最终 `tool_pipeline.py` 后删除旧调用路径，不新增第二套事实来源。

### Task 1: 固定 DSH 研究基线和法律来源

**Files:**
- Create: `docs/research/dsh/baseline.md`
- Modify: `docs/superpowers/specs/2026-08-23-dsh-reference-agent-runtime-design.md`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Consumes: DSH 官方 Git 仓库和 npm 根包信息。
- Produces: 后续所有研究共同引用的 commit SHA、版本、许可证哈希和研究规则。

- [x] **Step 1: 写失败的仓库产物测试**

在 `tests/test_repository_artifacts.py` 增加测试，要求 `baseline.md` 存在以下字段且不存在分支名 `master` 作为唯一版本标识：

```python
def test_dsh_research_baseline_is_pinned() -> None:
    text = (ROOT / "docs/research/dsh/baseline.md").read_text(encoding="utf-8")
    assert "release_ref: refs/tags/dsh-v0.1.1-rc.2" in text
    assert "full_commit_sha: b150a551b8d465e31e418e1b2eaf5e79bbb7d28e" in text
    assert "root_version: 0.1.1-rc.2" in text
    assert "license: MIT" in text
    assert "license_sha256: ebb4f09972aee8608be255debaf78451a68e95c290f55c240dec2ecfa16ea6be" in text
    assert "third_party_notices_sha256: 50c0b03d591244cdceb61c3bcb0db224e998388af6cbad8fa9d1e980440e25b3" in text
```

- [x] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_repository_artifacts.py -k dsh_research_baseline_is_pinned`  
Expected: FAIL because `docs/research/dsh/baseline.md` does not exist.

- [x] **Step 3: 获取并记录不可变基线**

Run:

```bash
git clone --depth 1 --filter=blob:none --sparse \
  --branch dsh-v0.1.1-rc.2 \
  https://github.com/deepseek-ai/deepseek-harness.git \
  /tmp/deepseek-harness-dsh-v0.1.1-rc.2
git -C /tmp/deepseek-harness-dsh-v0.1.1-rc.2 rev-parse HEAD
git -C /tmp/deepseek-harness-dsh-v0.1.1-rc.2 show -s --format='%cI%n%s' HEAD
shasum -a 256 \
  /tmp/deepseek-harness-dsh-v0.1.1-rc.2/LICENSE \
  /tmp/deepseek-harness-dsh-v0.1.1-rc.2/THIRD_PARTY_NOTICES.md
```

官方标签 `dsh-v0.1.1-rc.2` 必须解析为 `b150a551b8d465e31e418e1b2eaf5e79bbb7d28e`；不一致时停止研究，不得改用当前 `master`。把命令输出、仓库 URL、研究日期、Node engine 和 pnpm 版本写入 `baseline.md`。

- [x] **Step 4: 在设计文档中引用固定 SHA**

把第 2 节的可变版本描述补充为 `baseline.md` 中的完整 SHA，并明确任何升级都需要新建基线差异记录。

- [x] **Step 5: 验证并提交**

Run:

```bash
pytest -q tests/test_repository_artifacts.py -k dsh_research_baseline_is_pinned
git diff --check
```

Expected: PASS.

```bash
git add docs/research/dsh/baseline.md docs/superpowers/specs/2026-08-23-dsh-reference-agent-runtime-design.md tests/test_repository_artifacts.py
git commit -m "docs: pin dsh research baseline"
```

### Task 2: 研究 Capability Seam、Scope 和生命周期

**Files:**
- Create: `docs/research/dsh/capability-seams.md`
- Create: `docs/research/dsh/smartops-gap-matrix.md`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Consumes: Task 1 的固定 DSH checkout；SmartOps `runtime.py`、`worker.py`、`model_factory.py` 和 Compose Runtime 服务。
- Produces: `CapabilityDescriptor`、Provider 生命周期和 Invocation Scope 的候选契约，不修改生产代码。

- [x] **Step 1: 增加研究证据格式测试**

要求每个结论包含 `dsh_source`、`smartops_source`、`decision`、`reason`、`risk` 和 `verification`，其中 `decision` 只能为 `adopt|adapt|reject|defer`。

- [x] **Step 2: 阅读 DSH 的定义、Provider、Consumer 和测试**

至少覆盖：

```text
docs/architecture.md
docs/cordis-primer.md
docs/capability-seams.md
packages/core/agent
packages/core/agent-loop
packages/core/scope
packages/core/system-prompt
```

每个 package 至少引用一个实现文件和一个测试文件，所有路径附固定 commit。

- [x] **Step 3: 追踪 SmartOps 当前生产生命周期**

从 Dramatiq 消息进入 `execute_agent_task_message()` 开始，记录任务领取、Handler 构造、模型能力注册、心跳、等待外部结果、完成、失败和 Worker 停机路径。

- [x] **Step 4: 输出候选接口**

文档中给出以下 Python 签名及所有字段语义：

```python
@dataclass(frozen=True)
class CapabilityDescriptor:
    name: str
    version: str
    capabilities: frozenset[str]

class CapabilityProvider(Protocol):
    descriptor: CapabilityDescriptor
    def start(self, context: "AgentInvocationContext") -> "CapabilityHandle": ...

class CapabilityHandle(Protocol):
    def close(self) -> None: ...
```

明确注册失败、依赖消失、取消和关闭超时的行为。

- [x] **Step 5: 完成差距矩阵并验证**

Run: `pytest -q tests/test_repository_artifacts.py -k dsh_research`  
Expected: PASS and every matrix row has two-sided source evidence.

- [x] **Step 6: 提交研究结果**

```bash
git add docs/research/dsh/capability-seams.md docs/research/dsh/smartops-gap-matrix.md tests/test_repository_artifacts.py
git commit -m "docs: analyze dsh capability lifecycle"
```

### Task 3: 研究 Tool Runtime 和安全策略

**Files:**
- Create: `docs/research/dsh/tool-runtime.md`
- Modify: `docs/research/dsh/smartops-gap-matrix.md`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Consumes: DSH tools、approval、sandbox、timeout 和 presentation packages；SmartOps `tools.py`、`tool_registry.py`、`command_gate.py`、`approval.py`、`execution.py`。
- Produces: SmartOps Tool Pipeline 的阶段定义、单调安全规则和结果三视图契约。

- [x] **Step 1: 为工具研究文档增加必备阶段测试**

测试要求文档按顺序包含：

```text
resolve
freeze_validate
policy
monotonic_guard
wrapper
execute
output_validate
safe_projection
durable_result
```

- [x] **Step 2: 研究 DSH 完整工具调用路径**

覆盖输入冻结、Schema、工具可见性、allow/deny/ask、单调 Guard、timeout、取消、并发分类、post-execute、模型投影、UI 投影和最终结果事件。

- [x] **Step 3: 对照 SmartOps 安全边界**

逐项证明以下 SmartOps 规则不能被 DSH 模型替代：有效许可证、运行模式、Actor 身份、角色、审批快照、当前租约、Playbook 哈希、资产写租约和 uncertain 隔离。

- [x] **Step 4: 定义结果三视图**

在文档中定义 `canonical_value`、`model_projection`、`audit_projection` 的允许字段、生命周期、大小限制和秘密扫描要求，并说明只有后两者可进入持久层。

- [x] **Step 5: 定义并发规则**

只有 `risk_level == "R0"`、`side_effect is False` 且工具显式声明 `concurrency_safe=True` 时允许并发；其他情况均串行且写操作继续由 `agent-actions` 独立队列处理。

- [x] **Step 6: 验证并提交**

Run:

```bash
pytest -q tests/test_repository_artifacts.py -k dsh_research
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
git diff --check
```

```bash
git add docs/research/dsh/tool-runtime.md docs/research/dsh/smartops-gap-matrix.md tests/test_repository_artifacts.py
git commit -m "docs: analyze dsh tool runtime"
```

### Task 4: 研究 Prompt、Skill、Session、Compaction 和 Spill

**Files:**
- Create: `docs/research/dsh/prompt-context.md`
- Create: `docs/research/dsh/persistence-recovery.md`
- Modify: `docs/research/dsh/smartops-gap-matrix.md`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Consumes: DSH system-prompt、agent-presets、skill、session-persistence、compaction 和 spill；SmartOps `diagnosis_context.py`、`memory.py`、`model_client.py` 和三个模型 Agent。
- Produces: Prompt section 顺序、上下文预算、Spill 引用和持久投影边界。

- [x] **Step 1: 增加 Prompt 和上下文研究契约测试**

要求文档包含设计规范中的八个 Prompt 顺序值、`75%` 压缩阈值、原始事实不压缩、Spill 本地保存和秘密禁止条款。

- [x] **Step 2: 研究 Prompt 装配和作用域覆盖**

记录 DSH section 注册、变量解析、Agent persona、Preset、Tool 顺序、Skill discovery 和运行时上下文注入的执行顺序及失败方式。

- [x] **Step 3: 研究 Session 与恢复**

区分 DSH 模型可见事件日志与 SmartOps 业务事实；分析 JSONL/SQLite 持久化、连续序号、checkpoint、resume 和异常尾部恢复，但明确 PostgreSQL 仍是 SmartOps 权威存储。

- [x] **Step 4: 研究 Compaction 和 Spill**

记录容量解析、压力阈值、保留尾部、工具调用/结果配对、溢出恢复、大结果外置和引用读取方式。

- [x] **Step 5: 形成 SmartOps 数据分类**

逐项分类以下内容是否允许进入模型、摘要、Spill、审计和云端：事件摘要、日志片段、原始日志、资产元数据、凭据、工具规范结果、执行 stdout/stderr、安全错误。

- [x] **Step 6: 验证并提交**

```bash
pytest -q tests/test_repository_artifacts.py -k dsh_research
git diff --check
git add docs/research/dsh/prompt-context.md docs/research/dsh/persistence-recovery.md docs/research/dsh/smartops-gap-matrix.md tests/test_repository_artifacts.py
git commit -m "docs: analyze dsh prompt and context runtime"
```

### Task 5: 研究 Runtime Invariant 和 Subagent Provider

**Files:**
- Create: `docs/research/dsh/invariants-subagents.md`
- Modify: `docs/research/dsh/smartops-gap-matrix.md`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Consumes: DSH invariants、subagent、jobs 和 provider packages；SmartOps invariant checker、Agent Repository、Scheduler 和七个 Handler。
- Produces: 在线不变量目录、Agent Provider 能力描述符和明确拒绝项。

- [x] **Step 1: 增加不变量目录测试**

要求文档覆盖设计规范第 5.7 节的九项在线不变量，每项包含观察来源、阻断点、安全错误分类和测试名称。

- [x] **Step 2: 研究 DSH package-owned invariant**

区分静态结构检查和跨时间运行检查；记录 invariant 的安装、生命周期、归属、失败传播及其自身发布检查。

- [x] **Step 3: 研究 Subagent Provider 契约**

覆盖 provider 命名、能力描述、结构化输出、深度限制、工具过滤、persona、continuation、取消和父子 lineage。

- [x] **Step 4: 定义 SmartOps Agent Provider 最小能力**

文档中固定以下能力字段：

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

首期 `smartops_native` 必须支持前四项，`continuation=False`、`max_depth=0`；不支持的请求必须在调用前失败。

- [x] **Step 5: 明确拒绝边界**

记录通用 Codex/Claude/DSH 子 Agent 不能取得生产 SSH、凭据、审批和执行工具，且本轮不实现任何外部 Provider。

- [x] **Step 6: 验证并提交**

```bash
pytest -q tests/test_repository_artifacts.py -k dsh_research
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
git diff --check
git add docs/research/dsh/invariants-subagents.md docs/research/dsh/smartops-gap-matrix.md tests/test_repository_artifacts.py
git commit -m "docs: analyze dsh invariants and subagents"
```

### Task 6: 汇总决策矩阵和阶段准入评审

**Files:**
- Create: `docs/research/dsh/decision-matrix.md`
- Modify: `docs/research/dsh/smartops-gap-matrix.md`
- Modify: `.agents/skills/smartops-development/references/architecture-checklist.md`
- Test: `tests/test_smartops_development_skill.py`

**Interfaces:**
- Consumes: Task 1-5 的全部研究证据。
- Produces: 唯一的 adopt/adapt/reject/defer 决策表和后续阶段设计的输入。

- [x] **Step 1: 写失败测试要求 Skill 引用 DSH 决策矩阵**

```python
def test_development_skill_requires_dsh_decision_review() -> None:
    text = ARCHITECTURE_CHECKLIST.read_text(encoding="utf-8")
    assert "docs/research/dsh/decision-matrix.md" in text
    assert "DSH remains a research reference" in text
```

- [x] **Step 2: 运行测试确认失败**

Run: `pytest -q tests/test_smartops_development_skill.py -k dsh_decision_review`  
Expected: FAIL before checklist update.

- [x] **Step 3: 汇总所有结论**

每行包含：专题、DSH 路径和 commit、SmartOps 路径、决策、价值、风险、前置条件、验收、回滚和目标阶段。相互冲突的结论不得同时标记 `adopt` 或 `adapt`。

- [x] **Step 4: 更新 SmartOps 架构检查清单**

增加 DSH 参考规则：DSH remains a research reference；任何 DSH 依赖、Node sidecar、外部 Agent Provider 或通用工具都需要新的设计审批，不能从研究任务直接进入生产代码。

- [x] **Step 5: 完成研究阶段总验证**

```bash
pytest -q tests/test_repository_artifacts.py tests/test_smartops_development_skill.py
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
rg -n "TBD|TODO|implement later|fill in" docs/research/dsh
git diff --check
```

Expected: tests and invariant checker PASS; `rg` has no output.

- [x] **Step 6: 提交研究阶段**

```bash
git add docs/research/dsh .agents/skills/smartops-development/references/architecture-checklist.md tests/test_repository_artifacts.py tests/test_smartops_development_skill.py
git commit -m "docs: approve dsh runtime reference decisions"
```

### Task 7: 重构 Capability Registry 和 Invocation Scope

**Files:**
- Create: `docs/superpowers/specs/2026-08-23-agent-capability-runtime-design.md`
- Create: `docs/superpowers/plans/2026-08-23-agent-capability-runtime.md`
- Create: `center/backend/app/agents/capabilities.py`
- Create: `center/backend/app/agents/invocation.py`
- Modify: `center/backend/app/agents/runtime.py`
- Modify: `center/backend/app/agents/worker.py`
- Test: `tests/test_agent_capability_registry.py`
- Test: `tests/test_agent_invocation_lifecycle.py`
- Test: `tests/test_agent_runtime_worker.py`

**Interfaces:**
- Consumes: Task 2 和 Task 6 已批准的接口。
- Produces: `CapabilityDescriptor`、`CapabilityRegistry`、`AgentInvocationContext` 和确定性关闭语义。

- [x] **Step 1: 编码前完成独立设计和实施计划评审**

设计必须固定注册冲突、依赖解析、启动失败、逆序关闭、关闭超时、取消传播和 Worker 停机行为；未评审不得创建生产模块。

- [x] **Step 2: 按独立计划以失败测试驱动实现**

最低测试矩阵：重复 Provider、缺失依赖、部分启动回滚、逆序关闭、关闭异常隔离、任务取消、等待外部结果、失去租约和 Worker shutdown。

- [x] **Step 3: 在测试装配中接入全部七个 Agent**

通过统一构造根为 Supervisor、Observation、Detection、Diagnosis、Approval、Execution Verification 和 Interaction 创建 Invocation Scope。生产入口尚不切换，但测试装配不得再由各 Agent 自行构造共享基础设施。

- [x] **Step 4: 使用固定数据集对比并验证**

至少覆盖 100 个固定诊断 fixture 和所有确定性 Agent 状态转移，要求输出 Schema 通过率不下降、无新增秘密字段、任务恢复和风险判断符合最终设计。对比适配器仅存在于测试代码。

- [x] **Step 5: 完成阶段验证和提交**

```bash
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
pytest -q tests/test_agent_capability_registry.py tests/test_agent_invocation_lifecycle.py tests/test_agent_runtime_worker.py tests/test_diagnosis_agent.py
git diff --check
```

### Task 8: 重构 Tool Pipeline 和单调 Guard

**Files:**
- Create: `docs/superpowers/specs/2026-08-23-agent-tool-pipeline-design.md`
- Create: `docs/superpowers/plans/2026-08-23-agent-tool-pipeline.md`
- Create: `center/backend/app/agents/tool_pipeline.py`
- Modify: `center/backend/app/agents/tool_registry.py`
- Modify: `center/backend/app/agents/tools.py`
- Test: `tests/test_agent_tool_pipeline.py`
- Test: `tests/test_agent_tool_registry.py`

**Interfaces:**
- Consumes: Task 3、Task 6 和 Task 7 的 Invocation Context。
- Produces: 固定九阶段 Tool Pipeline、`ToolGuard`、三类结果投影和并发安全分类。

- [ ] **Step 1: 完成阶段设计评审**

设计必须证明任何扩展都不能把 Guard 拒绝改回允许，并固定审计事务与业务事务的提交顺序。

- [ ] **Step 2: 按独立计划实现完整 Tool Pipeline**

先接入资产查询、事件查询和补充观测验证策略顺序，再接入审批与执行工具。写操作始终由确定性业务 Guard 和 `agent-actions` 队列控制，不保留第二个生产调用入口。

- [ ] **Step 3: 增加策略顺序和取消测试**

覆盖无身份、错误角色、模式不足、许可证失效、超时、取消、非法输出、safe projection 失败和 observer 抛错。

- [ ] **Step 4: 删除旧 Tool invoke 旁路**

审批和执行的业务判断继续由确定性 Agent 与 Guard 拥有；所有 Agent Tool 统一进入 Pipeline。删除旧调用分支，并增加仓库测试禁止 Agent 直接调用工具 Handler。

- [ ] **Step 5: 完成阶段验证**

```bash
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
pytest -q tests/test_agent_tool_pipeline.py tests/test_agent_tool_registry.py tests/test_approval_agent.py tests/test_execution_verification_agent.py tests/test_license_and_approval.py
git diff --check
```

### Task 9: 重构 Prompt Registry 和 Agent Preset

**Files:**
- Create: `docs/superpowers/specs/2026-08-23-agent-prompt-runtime-design.md`
- Create: `docs/superpowers/plans/2026-08-23-agent-prompt-runtime.md`
- Create: `center/backend/app/agents/prompt_registry.py`
- Modify: `center/backend/app/agents/diagnosis.py`
- Modify: `center/backend/app/agents/interaction.py`
- Modify: `center/backend/app/agents/supervisor.py`
- Test: `tests/test_agent_prompt_registry.py`
- Test: `tests/test_diagnosis_prompt_evals.py`

**Interfaces:**
- Consumes: Task 4、Task 6 和 Task 7 的 Invocation Context。
- Produces: 有序 Prompt Section、严格变量、每 Agent 工具清单和快照测试。

- [ ] **Step 1: 完成阶段设计评审**

固定 section ID、顺序、变量类型、覆盖规则、动态上下文边界和 Token 测量入口。

- [ ] **Step 2: 建立三个模型 Agent 的最终 Prompt Preset**

为 Diagnosis、Interaction 和需要模型理解任务时的 Supervisor 建立独立 Preset；保留结构化输出、最多两轮补充观测和代码拥有状态转移的约束。使用固定 eval fixture 验证最终 Prompt，而不是保留旧拼装器。

- [ ] **Step 3: 删除 Agent 内部 Prompt 拼装**

Interaction 保持每用户单聊隔离；Supervisor 的业务状态转移继续由确定性代码控制。仓库测试禁止三个模型 Agent 绕过 Prompt Registry 自行构造系统 Prompt。

- [ ] **Step 4: 完成阶段验证**

```bash
pytest -q tests/test_agent_prompt_registry.py tests/test_diagnosis_prompt_evals.py tests/test_diagnosis_agent.py tests/test_interaction_agent.py tests/test_supervisor_agent.py
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
git diff --check
```

### Task 10: 增加 Context Budget、Compaction 和 Spill

**Files:**
- Create: `docs/superpowers/specs/2026-08-23-agent-context-budget-design.md`
- Create: `docs/superpowers/plans/2026-08-23-agent-context-budget.md`
- Create: `center/backend/app/agents/context_budget.py`
- Modify: `center/backend/app/agents/diagnosis_context.py`
- Modify: `center/backend/app/agents/memory.py`
- Modify: `center/backend/app/agents/model_client.py`
- Test: `tests/test_agent_context_budget.py`
- Test: `tests/test_agent_asset_memory.py`
- Test: `tests/test_secret_envelope.py`

**Interfaces:**
- Consumes: Task 4、Task 6 和 Task 9 的 Prompt Registry。
- Produces: 上下文测量、75% 压缩策略、本地 Spill 引用、TTL 和秘密扫描。

- [ ] **Step 1: 完成数据保留和迁移设计评审**

固定 Spill 存储后端、加密、TTL、清理 Scheduler、额度、访问审计和升级迁移；不得使用临时目录作为生产存储。

- [ ] **Step 2: 先实现只读测量和阻断**

当上下文超限时返回中文安全错误，不压缩、不改变现有模型请求，验证测量准确性。

- [ ] **Step 3: 实现大结果 Spill 和模型投影**

只迁移受控日志和工具文本；凭据、密钥、原始私钥和 Token 必须在持久化前被拒绝。

- [ ] **Step 4: 实现可追溯压缩摘要**

摘要保存来源事件序号、证据版本、模型 workload 和内容哈希，不替代原始业务事实。

- [ ] **Step 5: 完成阶段验证**

```bash
pytest -q tests/test_agent_context_budget.py tests/test_agent_asset_memory.py tests/test_secret_envelope.py tests/test_agent_model_client.py
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
git diff --check
```

### Task 11: 增加在线 Runtime Invariants

**Files:**
- Create: `docs/superpowers/specs/2026-08-23-agent-runtime-invariants-design.md`
- Create: `docs/superpowers/plans/2026-08-23-agent-runtime-invariants.md`
- Create: `center/backend/app/agents/runtime_invariants.py`
- Modify: `center/backend/app/agents/repository.py`
- Modify: `center/backend/app/agents/worker.py`
- Modify: `center/backend/app/scheduler/agents.py`
- Modify: `.agents/skills/smartops-development/scripts/check_agent_invariants.py`
- Test: `tests/test_agent_runtime_invariants.py`
- Test: `tests/test_agent_runtime_repository.py`
- Test: `tests/test_scheduler_service.py`

**Interfaces:**
- Consumes: Task 5、Task 6 和现有持久事件。
- Produces: 九项在线不变量、阻断点、指标和中文安全告警。

- [ ] **Step 1: 完成不变量运行成本设计评审**

区分事务内强制检查、Scheduler 周期检查和离线审计；为每项固定查询索引、最大扫描量和失败行为。

- [ ] **Step 2: 先实现事务内副作用不变量**

优先覆盖租约、运行模式、审批快照、写租约和模型预算，这些失败必须阻断副作用。

- [ ] **Step 3: 实现事件因果和终态一致性检查**

由 Scheduler 分页扫描，发现异常后标记阻断和告警，不自动修改业务事实。

- [ ] **Step 4: 扩展静态 invariant checker**

检查每个在线不变量都有测试、调用点和稳定错误分类，避免只创建未接线模块。

- [ ] **Step 5: 完成阶段验证**

```bash
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
pytest -q tests/test_agent_runtime_invariants.py tests/test_agent_runtime_repository.py tests/test_agent_runtime_worker.py tests/test_scheduler_service.py tests/test_license_and_approval.py
git diff --check
```

### Task 12: 建立 Agent Provider、切换最终 Runtime 并清理旧架构

**Files:**
- Create: `docs/superpowers/specs/2026-08-23-agent-provider-runtime-design.md`
- Create: `docs/superpowers/plans/2026-08-23-agent-provider-runtime.md`
- Create: `center/backend/app/agents/providers.py`
- Modify: `center/backend/app/agents/runtime.py`
- Modify: `center/backend/app/agents/model_factory.py`
- Modify: `center/backend/app/agents/worker.py`
- Modify: `center/backend/alembic/versions/*.py`
- Test: `tests/test_agent_provider_registry.py`
- Test: `tests/test_agent_runtime_modes.py`
- Test: `tests/test_repository_artifacts.py`

**Interfaces:**
- Consumes: Task 5、Task 6 和 Task 7-11 的新 Runtime 内核。
- Produces: `smartops_native` Provider、唯一正式 Runtime 入口、清理后的迁移基线和未来外部 Provider 的封闭扩展点。

- [ ] **Step 1: 完成阶段设计评审**

首期只允许 `smartops_native`；外部 Provider、DSH Sidecar 和通用子 Agent 保持未实现。固定结构化输出、工具过滤、取消、截止时间和深度限制行为。

- [ ] **Step 2: 实现 Provider Registry 和能力拒绝**

不支持的能力在创建任务或调用前返回稳定错误，不能接受后忽略。Provider 不能获得 Repository、凭据服务或执行器的非受控引用。

- [ ] **Step 3: 一次切换全部 Agent 到最终 Runtime**

在同一个受控变更中将七个 Agent 的生产构造切换到统一 Runtime。切换前所有 Handler 已在 Task 7-11 的测试装配中通过；切换提交不再保留按 Agent 回退到旧内核的生产分支。

- [ ] **Step 4: 删除旧实现并整理开发迁移**

删除旧 Dispatcher 构造、旧 Tool 调用、旧 Prompt 拼装、过渡 Adapter、重复 Schema 和无引用代码。由于尚无生产用户，可压缩只服务于开发过程且尚未发布的迁移；随后验证空数据库安装、现有 Demo 数据导入 fixture 和单一 Alembic head。

- [ ] **Step 5: 运行最终产品验收**

覆盖事件发现、自动诊断、补充观测、人工发起审批、角色决定、签名 Playbook 执行、验证、单聊回复、重启恢复、重复投递和模型故障。分别验证 `off`、`shadow`、`diagnosis`、`active`，这些模式只控制业务接管程度，全部使用同一个 Runtime 内核。

- [ ] **Step 6: 运行完整发布验证**

```bash
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
pytest -q
python -m compileall center/backend cloud/backend aiops_common
npm --prefix center/frontend run build
npm --prefix cloud/frontend run build
docker compose -f deploy/docker-compose/docker-compose.center.yaml config
docker compose -f deploy/docker-compose/docker-compose.cloud.yaml config
git diff --check
git status --short
```

Expected: all commands succeed; no DSH npm package, Node sidecar, new unconsumed queue or secret-bearing artifact appears in release manifests.

- [ ] **Step 7: 提交最终系统集成**

```bash
git add center/backend/app/agents center/backend/app/scheduler docs/superpowers tests .agents/skills/smartops-development
git commit -m "refactor: complete next generation agent runtime"
```

## Execution Gate

先执行 Task 1-6，完成研究评审后暂停。只有 `decision-matrix.md` 被确认，才开始 Task 7 的设计；Task 7-12 不能并行修改共享 Runtime 文件。由于尚未正式发布，重构阶段不按“旧系统持续兼容”拆分上线，而按“新内核在测试装配中完整成立后一次切换”执行。

推荐使用 Subagent-Driven 方式逐项研究和实现，每项由新的执行者完成、主执行者复核证据和架构边界。若在当前任务内执行，则使用 executing-plans，并在 Task 6、Task 8、Task 10 和 Task 12 后设置人工检查点。
