# SmartOps 交互 Agent 与管理界面实施计划

> **For Codex:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task.

**Goal:** 将飞书、钉钉、企微、QQ、微信单聊统一接入 Interaction Agent，并在本地中心提供可审计、可追踪的 Agent 任务管理界面。

**Architecture:** 渠道适配器只负责协议转换、验签、收发和去重；Interaction Agent 负责理解自然语言与组织回复。审批、拒绝、执行等敏感动作必须进入确定性命令门和 Approval Agent，模型不能直接改变业务状态。

**Tech Stack:** FastAPI、SQLAlchemy、Dramatiq、Redis、Pydantic、React、TypeScript、Ant Design

---

## 渠道能力边界

| 渠道 | 本阶段接入方式 | 发布级别 | 关键限制 |
| --- | --- | --- | --- |
| 飞书 | 企业自建应用，优先使用官方长连接接收事件 | 正式 | 长连接仅支持企业自建应用；事件需快速确认后异步处理 |
| 钉钉 | 企业内部机器人，优先使用 Stream 模式 | 正式 | 应用凭据、机器人编码和事件订阅必须通过连接测试 |
| 企业微信 | 企业自建应用回调 | 正式 | 客户需提供可被企微访问的 HTTPS 回调入口并完成 Token/AES 校验 |
| QQ | QQ 开放平台官方机器人，WebSocket Gateway，C2C 私聊 | 正式但受平台审核约束 | 客户创建机器人并填写 AppID/AppSecret；是否具备私聊权限以开放平台审核结果为准 |
| 微信 | 现有 iLink 扫码兼容 Adapter | 实验性 | 不承诺与企业渠道相同的稳定性；必须独立进程、可禁用，失败不能影响中心核心功能 |

飞书官方文档确认企业自建应用可通过 WebSocket 长连接收取消息事件，且平台可能重推超时事件，因此本地必须先落库去重再异步处理：[飞书长连接事件文档](https://open.feishu.cn/document/server-docs/event-subscription-guide/event-subscription-configure-/request-url-configuration-case?lang=zh-CN)。QQ 采用腾讯维护的 QQ Bot 渠道所使用的 AppID/AppSecret 和 C2C 私聊模式作为实现参考，但 SmartOps 不引入 OpenClaw 运行时：[腾讯 QQ Bot 渠道参考](https://github.com/tencent-connect/openclaw-qqbot)。

所有渠道凭据只在客户本地中心加密保存，不上传 97 云端，不进入 Agent Prompt。连接健康和平台权限必须真实测试；不能用“保存成功”代替“可收、可回、可识别用户”。

## Task 1: 建立 Interaction Agent 的决策契约与命令门

**Files:**
- Create: `center/backend/app/agents/interaction.py`
- Create: `center/backend/app/agents/command_gate.py`
- Modify: `center/backend/app/services/im_commands.py`
- Modify: `aiops_common/agent_contracts.py`
- Test: `tests/test_interaction_agent.py`
- Test: `tests/test_center_direct_im.py`

**Step 1: Write the failing tests**

覆盖以下行为：

- 普通问句返回 `reply` 或 `query`，不能直接执行工具。
- “查看异常”“分析 inc_xxx”“给出修改建议 inc_xxx”映射到只读意图。
- “执行 nginx_config_test inc_xxx”只能创建待审批任务，不能绕过审批。
- `批准 apr_xxx`、`拒绝 apr_xxx` 优先进入确定性命令解析，不调用模型。
- 模型返回未知意图、未知工具、越权动作或无效 JSON 时，返回中文澄清提示。
- Interaction Agent 不接受模型传入的用户角色、审批权限或风险等级。

**Step 2: Define the typed decision**

在 `aiops_common/agent_contracts.py` 增加：

```python
class InteractionDecision(BaseModel):
    decision: Literal[
        "reply",
        "query",
        "start_task",
        "request_approval",
        "need_clarification",
        "blocked",
    ]
    intent: str
    reply: str
    incident_id: str | None = None
    approval_id: str | None = None
    requested_tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
```

决策模型只表达用户意图，不携带 `role`、`risk_level`、`approved`、`lease_token` 或凭据。

**Step 3: Implement the deterministic command gate**

`command_gate.py` 的处理顺序固定为：

1. 文本规范化和长度限制。
2. 精确识别批准、拒绝、取消、帮助、查询状态等控制命令。
3. 校验消息绑定的本地用户、角色和启用状态。
4. 调用 Approval Agent 或只读查询服务。
5. 未命中确定性命令时才交给 Interaction Agent。

批准命令必须显式包含完整 `approval_id`；禁止“批准上一个”“都批准”等模糊写操作。

**Step 4: Implement the Interaction Agent**

调用云端 workload `operator_interaction`，并在本地执行二次校验：

- 只允许白名单意图。
- 查询类工具只能从 Tool Registry 读取。
- 写操作只能创建 `request_approval`，不能直接调用执行工具。
- 输出中的对象 ID 必须能在本地数据库中找到且属于当前中心。
- 回复不得包含凭据、Token、API Key、内部异常堆栈或模型供应商信息。

**Step 5: Run tests**

Run:

```bash
pytest -q tests/test_interaction_agent.py tests/test_center_direct_im.py
```

Expected: PASS.

**Step 6: Commit**

```bash
git add aiops_common/agent_contracts.py center/backend/app/agents/interaction.py center/backend/app/agents/command_gate.py center/backend/app/services/im_commands.py tests/test_interaction_agent.py tests/test_center_direct_im.py
git commit -m "feat: add guarded interaction agent"
```

## Task 2: 统一五种单聊渠道的 Adapter 合同

**Files:**
- Create: `center/backend/app/im/adapters/__init__.py`
- Create: `center/backend/app/im/adapters/base.py`
- Create: `center/backend/app/im/adapters/feishu.py`
- Create: `center/backend/app/im/adapters/dingtalk.py`
- Create: `center/backend/app/im/adapters/wecom.py`
- Create: `center/backend/app/im/adapters/qq.py`
- Create: `center/backend/app/im/adapters/wechat.py`
- Modify: `center/backend/app/im/gateway.py`
- Modify: `center/backend/app/im/wechat_ilink.py`
- Modify: `center/backend/app/schemas.py`
- Modify: `center/backend/app/services/direct_im.py`
- Modify: `center/frontend/src/im/MessageIntegration.tsx`
- Test: `tests/test_direct_im_adapters.py`
- Test: `tests/test_direct_im_gateway.py`
- Test: `tests/test_repository_artifacts.py`

**Step 1: Write the failing contract tests**

每个 Adapter 必须通过同一套测试：

```python
class DirectMessageAdapter(Protocol):
    platform: str

    def validate_config(self, config: dict[str, str]) -> ConfigCheck: ...
    def test_connection(self, config: dict[str, str]) -> ConnectionCheck: ...
    def run(self, connection: DirectIMConnection, stop: Event) -> None: ...
    def normalize_inbound(self, payload: Any) -> InboundDirectMessage | None: ...
    def send(self, target: DirectMessageTarget, message: OutboundDirectMessage) -> SendResult: ...
```

测试统一覆盖：连接超时、鉴权失败、事件去重、仅单聊、文本长度、平台限流、重连退避、停止信号、秘密脱敏和发送幂等。

**Step 2: Extend the connection schema**

`DirectIMConnectionCreate.platform` 扩展为：

```python
Literal["feishu", "dingtalk", "wecom", "qq", "wechat"]
```

各平台配置使用 Pydantic 判别联合，不再接受任意 `dict[str, str]` 直接进入 Gateway：

```text
feishu: app_id, app_secret, transport=long_connection
dingtalk: client_id, client_secret, robot_code, transport=stream
wecom: corp_id, agent_id, secret, token, aes_key, callback_public_url
qq: app_id, app_secret, transport=websocket
wechat: 仅由扫码流程生成 bot_token、ilink_bot_id、base_url
```

接口响应只返回字段是否已配置和掩码，不返回秘密。微信表单不允许手工填写内部 Token。

**Step 3: Implement isolated adapters**

- Adapter 只做协议处理，不导入 Incident、Approval 或 Action 服务。
- 接收入站消息后统一调用 `DirectIMService.receive()`。
- 飞书、钉钉和 QQ 使用出站长连接时，由 Gateway 负责心跳、会话恢复和带抖动的指数退避。
- 企微回调在 API 进程完成验签、解密、去重和快速确认，实际处理投递到队列。
- 微信 iLink 保持实验标记和独立故障域；连接异常只更新该连接健康状态。
- 每个连接同时最多一个有效运行实例，使用数据库租约避免多 Gateway 重复消费。

**Step 4: Add real connection tests**

保存连接不自动视为健康。新增：

```text
POST /api/im/direct/connections/{connection_id}/test
GET  /api/im/direct/connections/{connection_id}/health
```

测试结果区分“凭据有效”“可接收”“可发送”“用户权限未开通”和“平台审核未完成”。请求最长等待 15 秒，前端必须恢复按钮状态并显示具体中文错误。

**Step 5: Update the connection UI**

“消息接入”页面按平台动态展示必要字段、获取位置和接入级别：

- QQ 明确是“QQ 官方机器人”，不是个人 QQ 账号扫码托管。
- 微信提供二维码、过期倒计时、重新生成和解除绑定，不暴露 Token。
- 飞书和钉钉优先使用长连接，不要求客户提供公网回调。
- 企微明确提示需要 HTTPS 回调地址。
- 保存、测试和扫码均有 15 秒前端超时、加载态复位和可重试错误。

**Step 6: Run tests and build**

Run:

```bash
pytest -q tests/test_direct_im_adapters.py tests/test_direct_im_gateway.py
npm --prefix center/frontend run build
pytest -q tests/test_repository_artifacts.py
```

Expected: PASS.

**Step 7: Commit**

```bash
git add center/backend/app/im/adapters center/backend/app/im/gateway.py center/backend/app/im/wechat_ilink.py center/backend/app/schemas.py center/backend/app/services/direct_im.py center/frontend/src/im/MessageIntegration.tsx tests/test_direct_im_adapters.py tests/test_direct_im_gateway.py tests/test_repository_artifacts.py
git commit -m "feat: unify direct message channel adapters"
```

## Task 3: 建立每个单聊用户独立的会话映射

**Files:**
- Modify: `center/backend/app/models.py`
- Create: `center/backend/alembic/versions/*_add_agent_conversation_links.py`
- Modify: `center/backend/app/services/direct_im.py`
- Modify: `center/backend/app/im/gateway.py`
- Test: `tests/test_center_direct_im.py`
- Test: `tests/test_direct_im_gateway.py`

**Step 1: Write the failing tests**

覆盖：

- 同一连接下不同外部用户不能共享 AgentSession。
- 同一外部用户在不同渠道连接中默认使用不同会话。
- 重复 webhook、重连重放和平台重试只生成一次用户消息事件。
- 未绑定本地用户、绑定用户被停用、连接被停用时拒绝处理命令。
- 群聊消息不进入 Agent；当前版本只处理单聊。

**Step 2: Add the conversation link model**

新增 `AgentConversationLink`：

```text
id
channel_connection_id
external_user_id
local_user_id
agent_session_id
last_message_at
created_at
updated_at
```

数据库约束：

- 唯一键 `(channel_connection_id, external_user_id)`。
- `local_user_id`、`agent_session_id` 使用外键。
- 删除连接时保留 AgentSession 与审计记录，只将映射停用。

**Step 3: Add inbound message idempotency**

平台消息唯一键为 `(channel_connection_id, external_message_id)`。若平台未提供稳定消息 ID，使用连接 ID、外部用户 ID、时间窗和规范化内容计算摘要，只用于短窗口去重，不能作为长期业务主键。

**Step 4: Resolve or create the session**

处理顺序：

1. 验证渠道签名和时间戳。
2. 判断是否单聊。
3. 查询启用的用户绑定。
4. 查询或创建 `AgentConversationLink`。
5. 将消息写入对应 AgentSession 的事件流。
6. 投递 Interaction Agent 任务。

数据库事务提交成功后再确认消息已接收，防止“平台收到成功、本地未落库”。

**Step 5: Run migration and tests**

Run:

```bash
pytest -q tests/test_center_direct_im.py tests/test_direct_im_gateway.py
```

Expected: PASS.

**Step 6: Commit**

```bash
git add center/backend/app/models.py center/backend/alembic/versions center/backend/app/services/direct_im.py center/backend/app/im/gateway.py tests/test_center_direct_im.py tests/test_direct_im_gateway.py
git commit -m "feat: isolate direct message agent sessions"
```

## Task 4: 打通手机单聊审批链路

**Files:**
- Modify: `center/backend/app/agents/command_gate.py`
- Modify: `center/backend/app/agents/approval.py`
- Modify: `center/backend/app/services/direct_im.py`
- Test: `tests/test_agent_approval.py`
- Test: `tests/test_center_direct_im.py`

**Step 1: Write the failing tests**

覆盖：

- 运维人员可以提交 R1 审批申请，但不能审批自己的申请。
- R1 可由另一个启用的运维人员或系统管理员批准。
- R2 只能由系统管理员批准。
- R3 始终拒绝自动执行。
- 已处理、已过期、快照失效的审批重复提交返回当前状态，不重复执行。
- 手机审批必须记录渠道、外部用户、本地用户、客户端 IP、消息 ID 和请求 ID。

**Step 2: Implement identity resolution**

审批身份只来自 `AgentConversationLink.local_user_id` 对应的本地用户；禁止使用消息昵称、QQ 号、微信号或模型推断结果作为权限依据。

**Step 3: Use compare-and-set approval decisions**

审批更新必须使用：

```text
WHERE id = :approval_id
  AND status = 'pending'
  AND snapshot_version = :expected_version
```

更新成功后写审计事件并投递执行任务。更新行数为 0 时重新读取状态并返回，不再次投递。

**Step 4: Return a complete Chinese receipt**

回复至少包括审批单号、事件、风险等级、处理结果、审批人和下一步。不得在聊天中回显命令参数里的秘密字段。

**Step 5: Run tests**

Run:

```bash
pytest -q tests/test_agent_approval.py tests/test_center_direct_im.py
```

Expected: PASS.

**Step 6: Commit**

```bash
git add center/backend/app/agents/command_gate.py center/backend/app/agents/approval.py center/backend/app/services/direct_im.py tests/test_agent_approval.py tests/test_center_direct_im.py
git commit -m "feat: approve guarded actions from direct messages"
```

## Task 5: 增加 Agent 任务、步骤和时间线接口

**Files:**
- Modify: `center/backend/app/api/agent_runtime.py`
- Modify: `center/backend/app/schemas.py`
- Test: `tests/test_agent_runtime_api.py`

**Step 1: Write the failing API contract tests**

接口：

```text
GET /api/agent/sessions
GET /api/agent/sessions/{session_id}
GET /api/agent/tasks
GET /api/agent/tasks/{task_id}
GET /api/agent/tasks/{task_id}/events
POST /api/agent/tasks/{task_id}/cancel
POST /api/agent/tasks/{task_id}/retry
```

测试系统管理员、运维人员的查询边界；重试只允许失败的只读步骤或明确标记为可安全重试的步骤。

**Step 2: Add compact response schemas**

列表只返回摘要、状态、当前 Agent、关联对象、发起人、来源渠道、耗时和更新时间。详情按需加载步骤、工具调用和事件时间线，禁止直接返回模型原始思维过程。

**Step 3: Add filters and pagination**

支持状态、Agent 类型、来源、操作者、关联事件、时间范围过滤，默认倒序且分页上限 100。

**Step 4: Run tests**

Run:

```bash
pytest -q tests/test_agent_runtime_api.py
```

Expected: PASS.

**Step 5: Commit**

```bash
git add center/backend/app/api/agent_runtime.py center/backend/app/schemas.py tests/test_agent_runtime_api.py
git commit -m "feat: expose agent task timeline api"
```

## Task 6: 增加本地中心 Agent 管理界面

**Files:**
- Create: `center/frontend/src/agents/AgentTaskManagement.tsx`
- Create: `center/frontend/src/agents/AgentTaskDetail.tsx`
- Create: `center/frontend/src/agents/AgentTimeline.tsx`
- Modify: `center/frontend/src/main.tsx`
- Modify: `center/frontend/src/events/EventApprovalManagement.tsx`
- Modify: `center/frontend/src/styles.css`
- Test: `tests/test_repository_artifacts.py`

**Step 1: Add repository tests first**

检查：

- 导航增加“智能任务”，不出现“工作流编排”或“Agent 市场”。
- 事件详情能跳转到诊断任务、审批单和执行记录。
- 前端不展示模型供应商、API Key、原始提示词和内部思维过程。
- 所有新增客户可见文案均为简体中文。

**Step 2: Build the management page**

页面采用紧凑表格和右侧详情抽屉：

- 顶部：运行状态、进行中、待审批、失败、过去 24 小时完成数。
- 表格：任务、当前 Agent、关联对象、状态、来源、发起人、耗时、更新时间。
- 详情：摘要、步骤时间线、工具调用摘要、审批状态、验证结果、错误建议。
- 只对合法状态显示取消或重试按钮，并进行二次确认。

**Step 3: Add status refresh behavior**

仅对进行中任务每 5 秒轮询；任务进入终态、页面隐藏或组件卸载时停止。请求失败时显示模块级错误，不阻塞其他页面数据。

**Step 4: Check responsive layout**

桌面使用表格；手机切换为列表行和全屏抽屉。禁止固定宽度导致横向漂移，长 ID 使用省略和复制按钮。

**Step 5: Build**

Run:

```bash
npm --prefix center/frontend run build
pytest -q tests/test_repository_artifacts.py
```

Expected: PASS.

**Step 6: Commit**

```bash
git add center/frontend/src/agents center/frontend/src/main.tsx center/frontend/src/events/EventApprovalManagement.tsx center/frontend/src/styles.css tests/test_repository_artifacts.py
git commit -m "feat: add agent task management console"
```

## Task 7: 打通原渠道进度回复和结果通知

**Files:**
- Modify: `center/backend/app/services/direct_im.py`
- Modify: `center/backend/app/im/gateway.py`
- Modify: `center/backend/app/agents/runtime.py`
- Test: `tests/test_center_direct_im.py`
- Test: `tests/test_agent_runtime.py`

**Step 1: Write the failing tests**

覆盖：

- 用户消息进入排队、待审批、执行中、验证完成等阶段时收到必要状态，不对每个内部步骤刷屏。
- 最终结果回复到发起任务的原单聊连接。
- 相同 AgentEvent 重放不重复发送。
- 渠道暂时失败进入持久 Outbox，按既有退避策略重试。
- 连接停用后不发送，并在任务时间线记录通知失败原因。

**Step 2: Define notification-worthy events**

只发送：

```text
task_accepted
need_clarification
approval_requested
approval_decided
execution_started
task_succeeded
task_failed
task_cancelled
```

以 `(agent_event_id, channel_connection_id, external_user_id)` 作为发送幂等键。

**Step 3: Persist before send**

运行时先写 AgentEvent 和 Outbox，再由消息 Worker 发送。平台返回成功后记录平台消息 ID；超时不得盲目生成第二条业务事件。

**Step 4: Run tests**

Run:

```bash
pytest -q tests/test_center_direct_im.py tests/test_agent_runtime.py
```

Expected: PASS.

**Step 5: Commit**

```bash
git add center/backend/app/services/direct_im.py center/backend/app/im/gateway.py center/backend/app/agents/runtime.py tests/test_center_direct_im.py tests/test_agent_runtime.py
git commit -m "feat: deliver agent progress to direct messages"
```

## Phase Exit Criteria

- QQ、微信、飞书、钉钉和企微仍是渠道适配器，不承担业务决策。
- 每个渠道单聊用户有独立 AgentSession，消息重放不会重复创建任务。
- 普通自然语言可查询、分析和发起受控任务；敏感动作必须经过 Approval Agent。
- R2 仅系统管理员可批准，R3 不可通过消息执行。
- 本地中心能查看任务、步骤、审批、执行和验证时间线。
- 聊天和管理界面均不泄露凭据、模型供应商配置或内部思维过程。
