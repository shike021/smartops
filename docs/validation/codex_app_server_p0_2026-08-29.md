# Codex App Server P0 协议验证记录

验证日期：2026-08-29  
验证结论：通过，正式选择 Center 内置 Codex App Server，由 SmartOps Wrapper 通过 `stdio` 管理。

## 固定版本与 Schema

- 正式固定版本：`@openai/codex@0.150.1`（`codex-cli 0.150.1`）
- 初始协议探针：桌面内置 `codex-cli 0.150.0-alpha.12.2`
- 正式阶段三执行来源：Center Backend Dockerfile 的固定 npm 版本。Cloud 镜像在测试兼容模式下也包含同一固定版本，仅用于 ChatGPT 网页验证后的托管分析，不承载 Center MCP 工具循环。
- Schema 命令：`codex app-server generate-json-schema --experimental --out <temporary-directory>`
- 正式版本生成结果：411 个 JSON Schema 文件。
- 正式版本相对路径 Schema 清单摘要：`b878ec0fa08715e6ab0612354adc595bc12a108178360054d04cbe031c6beb91`
- `ClientRequest.json` SHA-256：`ea6b30f8b3407e36cfa97c4a6e8453fec714716d3262f75f291b9e09c193c1a7`
- `ServerNotification.json` SHA-256：`1709bd84de86f59613ab4c1e813df78e497c0e6c8490ba3716d66c78e3414bc3`

生成物不直接提交仓库；升级 Codex 版本时重新生成并复核协议差异，避免维护约 5 MB 派生文件。`0.150.1` 已再次通过 `--strict-config` 校验自定义 Responses Provider、HTTP MCP URL、Bearer Token 环境变量、`default_tools_approval_mode` 和工具超时配置。

## 已验证协议

1. 自定义模型提供方配置通过 `--strict-config` 校验：
   - `model_provider="smartops"`
   - `wire_api="responses"`
   - `base_url=<Center Internal Responses Relay>/v1`
   - `requires_openai_auth=false`
2. `initialize` 成功返回固定版本和隔离的 `CODEX_HOME`。
3. `thread/start` 成功使用 `modelProvider=smartops`、`sandbox=readOnly`、`approvalPolicy=never`。
4. Responses 代理实际请求路径为 `POST /v1/responses`，使用 SSE 流式响应。
5. `turn/start` 收到 `item/agentMessage/delta` 和 `turn/completed`，流式文本为 `P0_STREAM_OK`。
6. 非临时 Thread 在 App Server 重启后通过 `thread/resume` 恢复；中断的 Turn 保持 `interrupted`，不会伪装成完成。
7. 本地 stdio MCP Server 启动状态依次为 `starting`、`ready`。
8. MCP 工具以 Responses `namespace` 暴露；模型调用产生 `mcpToolCall` 事件。
9. 未声明只读的 MCP 工具在 `approvalPolicy=never` 下被拒绝，错误为 `MCP tool call requires approval`。
10. 声明 `readOnlyHint=true` 的探针工具可执行，结果为 `MCP_PROBE_OK:p0`，随后模型继续生成 `MCP_STREAM_OK`。

## 安全边界结论

- 正式运行只使用 `stdio`，不暴露实验性 WebSocket。
- Codex Runtime 只加入 Compose 内部网络，不能直接访问公网；Center 校验本机持久化许可证后，才把 Responses 流转发到 Cloud。
- Planning 和 Risk Thread 使用只读沙箱，不允许写工具。
- Execution Thread 也不直接获得资产 Shell；资产操作只通过 SmartOps MCP Adapter。
- Codex 内置 Shell 只存在于无资产网络、无数据库、无凭据挂载的隔离运行单元。
- `thread/shellCommand` 是显式客户端命令且可在沙箱外运行，因此 SmartOps Wrapper 禁止暴露和转发该方法。
- MCP 工具是否需要审批不能仅依赖模型；SmartOps Tool Registry、Risk Policy、ExecutionGrant 和 Command Gate 是最终裁决者。

## 异常分类合同

Wrapper 将 App Server 和 Cloud Responses 代理错误归一为：

| 来源 | SmartOps 分类 | 是否自动重试 |
|---|---|---|
| 401 | `cloud_auth_invalid` | 否 |
| 403 | `license_or_capability_denied` | 否 |
| 429 | `model_rate_limited` | 仅无副作用模型 Turn，限次退避 |
| 5xx | `model_upstream_unavailable` | 仅无副作用模型 Turn，限次退避 |
| SSE 中断 | `model_stream_interrupted` | 相同上下文哈希可恢复 |
| 阶段超时 | `codex_turn_timeout` | 终止当前 Turn，由持久化状态机决定恢复 |
| 用户取消 | `cancelled` | 否 |
| 写工具发出后断流 | `uncertain` | 绝不自动重放 |

## 决策

P0 的模型、事件流、Thread 恢复、MCP 调用和工具隔离门槛同时成立。后续按实施方案进入 P1；Responses SDK 仅保留为 Runtime Adapter 的应急替代实现。

## 阶段三生产兼容说明

P0 的 MCP 探针使用本地 `stdio` Server。实际阶段三采用 Center HTTP MCP，并且上游模型可能通过运行时元数据启用工具延迟加载。固定版 Codex 在部分模型/兼容 Responses 路由下会隐藏已发现的 MCP 工具，却未向模型提供可用的工具搜索入口。生产 Runtime 因此在一次性 MCP capability 下读取 `tools/list`，严格核对 ExecutionGrant 后，将同一工具 Schema 作为 `deferLoading=false` 的 App Server 动态工具提供给模型；`item/tool/call` 仍转发到 Center MCP `tools/call`。资产凭据、命令门、调用次数、审批和审计边界均未迁出 Center。

协议实现依据：[Codex App Server](https://developers.openai.com/codex/app-server)、[Codex 配置参考](https://developers.openai.com/codex/config-reference)、[Responses API 参考](https://developers.openai.com/api/reference/cli/resources/beta/subresources/responses)。
