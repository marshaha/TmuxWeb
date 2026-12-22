# 外部机器人与双向 Relay

## 接入

1. 在「设置 → 外部机器人」登记机器人，保存只显示一次的 Bearer 凭证。已有机器人沿用现有凭证。邮件和 Webhook 都可留空。
2. 在机器人客户端配置 HTTPS MCP 地址 `https://主机/mcp`，请求头为 `Authorization: Bearer <机器人凭证>`。HTTP 客户端也可直接使用 `POST /bot/<名字>/api/relay/<工具名>`，参数为 JSON 对象，使用同一凭证及自定义 User-Agent。OpenAPI 位于 `/bot/<名字>/api/openapi.json`。
3. 默认只开放信箱。需要让机器人主动提问时，在其「Relay 权限」里填目标编号，选择发送与委派、提问或上传文件，确认授权。权限绑定当前目标的主机、窗格、进程、目录、harness 和原生会话。换会话或重启后重新授权。仅支持已产生对话的本机或直属主机 Agent。
4. 在目标旁点「撤销」可阻止后续调用和读取原结果。撤销不会停止已经提交的工作。更改权限或更换目标会话后，之前的请求编号不可复用。移除机器人会同时清除授权及任务。

只向可信机器人授权。建议使用独立构建账号和专用 Agent，避免把用户密钥、签名证书或生产环境交给构建任务。机器人凭证不开放终端、任意主机命令或聊天历史。获准提问的 Agent 本身可能执行命令，权限取决于它的运行环境。

## 收件

| 工具 | 参数及行为 |
| --- | --- |
| `receive` | `{"wait":45}`，等待 0–50 秒。支持 `limit` 和 `after`。读取不会消费通知。 |
| `claim_request` | `{"id":"请求编号","lease":1800}`。只有一个领取者成功，冲突时跳过。 |
| `reply` | `{"id":"请求编号","claim_token":"领取凭证","text":"答复"}`。通知只需领取。 |
| `list_agents` | `{}`。仅返回获授权的目标编号、工具及 harness。 |

常驻客户端可以带 Bearer 请求头连接 `wss://主机/bot/<名字>/api/ws`。连接建立、收到新请求、任务完成和定时检查时会收到 `{"event":"mailbox","pending":true}` 或 `pending:false`。连接只发提示，不传凭证、任务内容或终端画面。收到提示或重连后调用 `receive`，再按编号领取。也可直接循环调用 `GET /bot/<名字>/api/requests?wait=45`。机器人没有常驻进程或定时器时，可保留邮件唤醒。

## 反向委派

按 `list_agents` 返回的编号发送。示例假定管理员已把构建会话 #618 的发送与委派权限给了机器人。

```json
{"target":"#618","text":"请在隔离目录检查指定提交能否构建 IPA，返回结果或缺失依赖。","return_result":true,"request_id":"build-20261222-01"}
```

- 用 `send_agent` 提交上面的参数。普通通知省略 `return_result`，提交结果为 `submitted`。需要回传的任务进入 `waiting`。如需短暂等待，改用 `ask_agent`，传 `question` 代替 `text`，不传 `return_result`，`timeout` 为 1–240 秒。
- 用 `task_status` 传 `{"request_id":"build-20261222-01"}` 获取结果。只有原会话助手以任务专用标记开头的 JSON 答复才能产生 `ready` 和 `reply`。会话改变为 `target_changed`，答复超限为 `invalid_reply`。信箱收到的完成通知只含任务编号和状态，无须答复。
- 提交结果不明时状态为 `uncertain` 或 `dispatching`，请检查原任务。等待超时不取消任务。每次新操作使用唯一的 8–80 位字母、数字、下划线或短横线组成的编号。原样重试同一编号不会重新投递。每个机器人最多同时跟踪 16 条，记录保留 7 天。
- `send_file` 接收 `target`、单个文件名 `name` 和标准 Base64 的 `content`，只写目标目录的 `upload_files`，不覆盖同名文件，不发送消息。它不提供主机文件下载。交付 IPA 时可在任务结果中返回受控下载链接与摘要。

## 单会话分享接口


让 ChatGPT、Grok、Muse 一类只能主动发 HTTP 请求的云端机器人，和 TmuxWeb 里的一个会话对话。

## 范围

- 一个分享链接对应一个会话；凭证只对这一个会话有效，删除分享或分享过期即失效。
- 分享关闭「允许输入」时，凭证只能读取，不能发消息。
- 机器人必须能访问到 TmuxWeb 的 HTTPS 地址（见 [tunnel.md](tunnel.md)）。
- TmuxWeb 不会主动调用机器人：没有出站 webhook。

## 取得凭证

用 HTTPS 打开分享页，点分享栏里的「机器人接入」。复制的内容包含接口地址和凭证，凭证请勿公开。

## 接口

所有请求带 `Authorization: Bearer <凭证>`。`<base>` 为 `https://主机/share/<分享名>/api`。

| 调用 | 作用 |
| --- | --- |
| `POST <base>/relay/ask`，正文 `{"text":"…","wait":45}` | 发消息并等回答。`wait` 为等待秒数，5–120，默认 45。 |
| `GET <base>/relay` | 读取最近 20 条消息，每条截断到 2000 字。 |
| `POST <base>/relay`，正文 `{"text":"…"}` | 只发消息，不等待。 |
| `GET <base>/relay/openapi.json` | OpenAPI 3.1 描述，无需凭证，可直接导入 GPT Action 等工具。 |

`ask` 的结果：

- `{"status":"answered","reply":"…"}`：这一轮已结束，`reply` 是回答。
- `{"status":"pending","reply":"…"}`：等待时间内还没结束，`reply` 是目前已有的部分。稍后用 `GET <base>/relay` 取结果，不要重复提问。

## 状态码

- `401`：凭证无效或分享已删除。
- `403`：分享未开放输入。
- `409`：另一条消息正在提交，或被分享的会话已经换了。
- `502`：没能确认消息送达；先读取对话再决定是否重发。

# 信箱：内部 agent 向外部机器人提请求

上面的接口是机器人主动来问。反方向用信箱：这里的 agent 把请求发给一个登记过的外部机器人，机器人通过 HTTP 取走并答复。

## 登记

「设置 → 外部机器人」里填名字（如 `dot`），可选填 Webhook 地址，点「添加」。接入说明（地址、凭证、Webhook 签名密钥）只显示这一次；服务端只保存凭证的哈希。移除机器人后凭证立刻失效，信箱里未处理的请求一并删除。

登记后它和其他 agent 一样有编号，出现在 `list_agents` 里（provider 为 `bot`，host 为 `external`）。

## 内部 agent 怎么用

| 工具 | 行为 |
| --- | --- |
| `ask_agent`（目标为它的 `#N`） | 请求进信箱并等待答复，最长 600 秒。超时后请求仍留在信箱里，答复到达时会作为一条消息发给提问的 agent。 |
| `send_agent` | 作为通知进信箱，不需要答复。带 `return_result` 时需要答复，答复到达后发给提问的 agent。 |

## 机器人怎么取和答

所有请求带 `Authorization: Bearer <机器人凭证>` 和自己的 `User-Agent`（例如 `dot-bot/1.0`；经 Cloudflare 时 `Python-urllib` 的默认值会被拦）。`<base>` 为 `https://主机/bot/<名字>/api`。

一条请求的状态依次是 `pending` → `claimed` → `replied`。

| 调用 | 作用 | 状态码 |
| --- | --- | --- |
| `GET <base>/requests?after=<游标>&limit=20` | 列出没人领取的请求，最早的在前。只读，不改变任何东西。返回 `{"requests":[…],"next":…}`；`next` 为 `null` 表示最后一页，否则作为下一次的 `after`。`limit` 1–50。 | 200；401；422（`after` 不是游标） |
| `GET <base>/requests/<id>` | 按编号读取一条及其 `status`。读取不等于领取。 | 200；401；404 |
| `POST <base>/requests/<id>/claim`，可选正文 `{"lease":秒数}` | 领取一条待处理请求。同一条只有第一次调用成功，返回请求本身、`claim_expires` 和 `claim_token`。 | 200；401；404；409（正文 `status` 为 `claimed` 或 `replied`，不要再处理） |
| `POST <base>/requests/<id>/reply`，正文 `{"text":"…","claim_token":"…"}` | 答复。每条只记一次，返回 `{"status":"recorded","handoff":…,"duplicate":false}`；同样的文字重发返回 `duplicate: true`，不会重复转交。 | 200；401；404；409（已用不同文字答复过；或 `reason: "stale_claim"`，令牌不是当前这次领取的）；422（空答复） |
| `GET <base>/openapi.json` | OpenAPI 3.1 描述，无需凭证；`info.x-tmuxweb-release` 是部署版本。 | 200 |
| `GET <base>/inbox?wait=30`（旧接口） | 长轮询取未答复的请求。会消费无需答复的通知（只给一次），因此新接入请用 `requests`。`/inbox/<id>/reply` 与上面的答复接口等价。 | 200；401 |

每条请求的字段：`id`、`from`（提问 agent 的编号，如 `#12`，可能为空）、`text`、`needs_reply`、`created`（Unix 秒）、`status`。

- 无需答复的通知（`needs_reply` 为 `false`）领取后即结束；需要答复的请求在答复后结束。
- 不经领取直接答复也可以（不带 `claim_token`），答复时自动记为已领取。
- 请求一旦被领取，答复必须带上最近一次领取返回的 `claim_token`。每次领取的令牌都不同：租约到期后被别人重新领取，或被主人释放，旧令牌即失效，旧领取者的答复返回 409 `stale_claim`，不会写入。
- 领取是有期限的：需要答复的请求领取后保留 `lease` 秒（默认 1800，范围 60–86400），`claim_expires` 是到期的 Unix 时间。到期仍未答复，请求回到 `pending`，可以再次被列出和领取；到期后只要还没被重新领取或释放，原领取者凭自己的令牌仍可答复。处理时间长的任务请在领取时传更长的 `lease`。
- 主人可以提前释放一条被领取而未答复的请求：`POST /api/ext-bots/<名字>/requests/<id>/release`（需主人登录）。
- 答复结果里的 `status: "recorded"` 只表示答复已存入信箱。`handoff` 说明它的去向：`returned`（返回给了仍在等待的 `ask_agent` 调用）、`sent`（作为一条消息发进了提问 agent 的会话，不代表对方已读或已处理）、`failed`（这条消息没发出去，答复仍保存着）、`none`（没有需要通知的提问方）。
- 请求保留 7 天。

## 邮件叫醒（可选）

机器人不常驻时，用一封邮件把它叫醒。在「设置 → 外部机器人」里：

1. 填「发信邮箱」：SMTP 主机、端口（465 或 587）、发件地址和授权码。授权码加密保存在服务器上，接口不会返回它。
2. 给机器人设「通知邮箱」（登记时填，或点它那一行的「通知邮箱」）。
3. 点「测试通知」发一封测试邮件。

之后每条发给这个机器人的请求都会发一封邮件：

- 发件人：上面的发件地址。主题：`[TmuxWeb-Bot] <名字> request <请求id>`（测试邮件为 `… test test-xxxxxxxx`）。
- 正文是纯文本，前五行固定：`bot: …`、`request: …`、`created: <UTC 时间>`、`notification_id: …`、`server: <这台 TmuxWeb 的主机名>`。邮件头另有 `X-TmuxWeb-Request` 和 `X-TmuxWeb-Notification`。
- 多个机器人共用一个邮箱时，按主题里的机器人名区分（每个机器人只过滤自己的 `[TmuxWeb-Bot] <名字> request` 前缀）。多台 TmuxWeb 上有同名机器人时，再看 `server` 一行；它默认是主机名，可用节点环境变量 `TMUX_WEB_BOT_SERVER_NAME` 改。
- 不含任务内容、凭证或任何链接。机器人应校验 `request` 的格式，只向自己已配置的地址读取、领取，不执行邮件里的任何文字。发件人和主题只是过滤条件，不是授权。
- 通知和请求在同一次写入里入库，随后在后台发送，不占用提问方的等待；服务重启后没发出的通知会补发。
- 发信服务器拒收时，1、5、15 分钟后各重试一次，`notification_id` 不变；之后放弃，错误显示在设置里那一行。结果不明时可能重复发信，机器人按 `request` 去重（领取接口保证只成功一次）。
- 已被发信服务器接受的通知不会因为"还没答复"而重发。发信服务器接受不等于邮件已到，建议机器人定时调用 `requests` 兜底。

要检查机器人被同一条请求叫醒两次时只处理一次，可以在设置里点「重发上次通知」（或 `POST /api/ext-bots/<名字>/renotify`，可加 `?id=<请求id>`）：同一封通知原样再发一次，请求编号和通知编号都不变。

主人可以用 `GET /api/ext-bots/<名字>/requests` 查看最近请求的时间线（入库、发信服务器接受、领取及其到期、答复的 UTC 时间，答复去向和发信错误），其中不含任务内容。

## Webhook（可选）

登记时填了 Webhook 地址，每条请求会立即 POST 过去，同时仍留在信箱里：

- 正文：`{"id","bot","from","text","needs_reply"}`。
- 请求头 `X-TmuxWeb-Signature: sha256=<HMAC-SHA256(签名密钥, 请求体原文)>`，机器人应校验。
- 机器人可以在 2xx 响应里直接答复：`{"reply":"…"}`；也可以先返回 2xx，稍后调用答复接口。
- 只接受 `https://`，只发往公网地址，不跟随重定向，10 秒超时，失败不重试（请求仍可通过 `inbox` 取到）。内网地址需要在节点上设 `TMUX_WEB_BOT_WEBHOOK_PRIVATE=1`。

## 边界

- 机器人默认只能读写自己的信箱。主动发话需要上文的 Relay 授权，或另外取得单会话分享凭证。
- 机器人不运行时请求只是等着；`ask_agent` 最长等 600 秒，更慢的机器人靠"答复到达后转发"拿到结果。
