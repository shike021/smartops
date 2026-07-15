# SmartOps 客户本地 IM 长连接设计

## 目标

每个客户部署的 SmartOps 本地中心直接绑定该客户自己的飞书、钉钉和企业微信应用。平台消息、应用凭据、用户绑定、审批和执行记录不经过 SmartOps 云授权后台；客户只需允许本地中心访问公网，不需要提供公网 IP、域名或入站端口。

## 平台连接方式

| 平台 | 客户凭据 | 本地连接 | 官方 SDK |
| --- | --- | --- | --- |
| 飞书 | App ID、App Secret | WebSocket 长连接事件订阅 | `@larksuiteoapi/node-sdk` |
| 钉钉 | Client ID、Client Secret | Stream 模式 | `dingtalk-stream` |
| 企业微信 | Bot ID、Secret | AI 机器人 WebSocket | `@wecom/aibot-node-sdk` |

三种连接都由本地中心主动建立。第一版只支持企业自建应用或企业自建机器人，不支持个人机器人、商店多租户应用和传统公网 HTTP callback。

## 本地架构

新增 `center-im-gateway` Node.js 20 / TypeScript 服务，统一托管三家官方 Node SDK：

```text
飞书 WS / 钉钉 Stream / 企微 WS
  <-> center-im-gateway
  <-> 仅 Docker 内网可达的中心内部 API
  <-> PostgreSQL / Redis / SmartOps 命令与审批服务
  <-> center-im-gateway 原会话回复
```

`center-im-gateway` 不发布宿主机端口。它通过安装时生成的 `SMARTOPS_INTERNAL_SERVICE_TOKEN` 调用中心内部 API；内部 API 同时校验服务令牌、请求时间戳和请求体 HMAC，拒绝浏览器 Cookie 和外部网络调用。

## 通道配置与凭据

- 保留现有 `webhook_notification` 通道用于单向通知兼容。
- 新增长连接模式 `feishu_ws`、`dingtalk_stream`、`wecom_ws`。
- 平台凭据以结构化 JSON 整体使用 AES-256-GCM 加密保存，API 永不返回密文或明文，只返回是否已配置、连接状态和凭据末尾掩码。
- Gateway 启动后从内部 API 拉取启用通道，凭据只在进程内存中解密；通道停用或更新时立即断开旧连接并清除内存引用。
- Gateway 每 30 秒上报连接状态、最近入站、最近出站和最近错误；Backend 不把 Secret 写入日志或审计 payload。
- 本地中心重启后直接使用数据库中保存的凭据重连，不要求客户重新绑定。

## 首次绑定体验

1. 系统管理员在本地中心选择飞书、钉钉或企业微信。
2. 页面按平台展示创建企业自建应用/机器人的中文步骤和所需权限。
3. 管理员填写该客户自己的应用凭据并点击“测试并连接”。
4. Gateway 必须完成真实平台鉴权和长连接握手后才能显示“已连接”，不能只校验字段非空。
5. 管理员生成 10 分钟有效、单次使用的六位绑定码。
6. 客户用户在机器人会话发送 `绑定 123456`，本地中心把平台 sender ID 绑定为“操作员”或“审批人”。
7. 管理员在本地中心确认绑定结果；解绑后该 sender ID 立即失去权限。

第一版不依赖扫码登录。扫码只有在三家平台都提供稳定的企业应用授权协议后再作为体验增强，不影响真实长连接能力。

## 消息规范化与幂等

Gateway 把平台事件转换为统一消息：

```text
platform
channel_id
external_message_id
conversation_id
sender_id
sender_name
conversation_type
text
received_at
reply_context
```

- 数据库对 `(channel_id, external_message_id)` 建唯一约束。
- Gateway 在平台要求的时限内完成 ACK，把业务处理投递到 Redis；AI 分析、SSH 和 Playbook 不在平台回调线程执行。
- 重复事件返回已接收状态，不再次创建审批或执行动作。
- 每个会话串行处理消息，跨会话可以并行。
- 过期消息和 Gateway 重连后的历史重推只记录审计，不触发动作。

## 身份与权限

- `operator`：查看异常、查看巡检状态、发起 AI 分析、创建 Playbook 审批。
- `approver`：拥有 operator 权限，并可以批准或拒绝审批。
- 未绑定用户只能使用 `帮助` 和 `绑定`。
- 审批决定必须校验 sender ID、通道、审批组、审批状态和平台会话；审计记录平台身份和本地绑定身份。
- 同一审批只能从 `pending` 转换一次。重复批准必须返回“该审批已处理”，不得创建第二个 ActionRun。

## 指令与执行边界

第一版支持：

- `查看异常`
- `查看巡检`
- `分析 inc_xxx`
- `给出修改建议 inc_xxx`
- `在 web-01 上执行 nginx_config_test`
- `执行 nginx_reload inc_xxx`
- `批准 apr_xxx`
- `拒绝 apr_xxx`
- `帮助`

资产名必须在数据库中唯一匹配；事件指令使用事件关联资产。任何执行请求都只创建审批，不直接 SSH。只允许已经安装、内容签名有效、风险为 R1、资产类型匹配的 Playbook；不支持任意 Shell、自然语言生成命令和绕过审批。

执行前再次检查许可证、通道权限、审批状态、目标资产、SSH 主机指纹和 Playbook 内容签名。执行结果包含每一步退出码、标准输出摘要、标准错误摘要和 postcheck 验证，并回复原会话。

## 主动通知与回复

- 新事件主动推送到管理员选择的会话或群组。
- 飞书使用消息 API 回复原消息或会话；钉钉优先使用 session webhook/Stream 回复；企微使用 WebSocket reply/stream reply。
- 回复发送失败进入有限重试，超过次数后写入可查询的失败记录。
- 对审批类消息使用结构化卡片时，卡片按钮仍进入同一审批幂等服务，不能拥有独立执行逻辑。

## API 和界面

- 通道创建表单按平台动态显示字段，不再把所有平台都表现为 Webhook URL。
- 通道列表展示：平台、模式、连接状态、最近连接、最近入站、最近出站、绑定用户数和最近错误。
- 提供连接、断开、重连、发送真实测试消息、生成绑定码、查看/撤销用户绑定功能。
- 内部 API 独立放在 `/api/internal/im/*`，不被前端导航或 OpenAPI 客户接口展示。
- 客户可见错误全部中文化，并给出平台控制台配置定位信息。

## 运行与恢复

- Gateway 对每个通道独立维护连接、心跳和指数退避重连，一个平台失败不影响另外两个平台。
- 凭据错误停止快速重试并显示“认证失败”；网络错误保持退避重连。
- 同一通道默认只允许一个活跃连接实例，Docker Compose 固定单副本；未来横向扩展前使用 Redis 租约选主。
- Gateway、Backend 或 Redis 重启后，未完成消息从持久队列恢复；已经完成或已审批消息不得重复执行。

## 真实验收

每个平台分别完成以下真实测试，缺少对应客户凭据时该平台状态只能是“代码完成，未验收”：

1. 使用客户企业自建应用的真实凭据连接，后台显示真实鉴权成功。
2. 在真实单聊和群聊中发送 `绑定`、`查看异常`、`分析`并收到原会话回复。
3. 发送执行请求，确认只创建审批；由绑定审批人批准后在真实 SSH 资产运行固定 Playbook。
4. 重复投递相同平台消息、重复发送批准，确认只产生一个审批决定和一个 ActionRun。
5. 断网、重启 Gateway、重启本地中心后恢复连接，凭据无需重新填写。
6. 检查数据库、容器日志、API 和浏览器响应，确认不存在 App Secret、Client Secret、Bot Secret、SSH 密码和私钥。

## 非完成条件

- 只支持群机器人出站 Webhook。
- 通过手工调用 `/api/im/commands` 模拟平台消息。
- 使用 fake sender、fake SSH executor 或 monkeypatch 平台请求作为平台验收。
- 收到消息但不能回复原会话。
- 可以重复批准、未校验发送者身份或允许任意 Shell。
