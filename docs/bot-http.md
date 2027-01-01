# 外部机器人与双向 Relay

## 查看交互与任务

登录宿主，在「设置 → 外部机器人 → 选择机器人 → 交互记录与任务」查看最近七天的往来消息、任务及更早未结束的 Relay 任务。列表按创建时间倒序，每页 20 条。可输入会话 ID、请求编号、目标或正文关键词，配合状态筛选。展开记录查看投递、接单、最近心跳、终态、错误和产物。页面停留在未搜索的列表顶部且没有展开记录时，每 20 秒刷新一次。查看详情后可点「刷新」重新取数。

任务成功只表示执行方已写入结果。「回执待领取」表示对应会话的通知尚在信箱，「回执已领取」表示机器人已领取通知，不能据此判断最终用户已读。执行方另发的进度消息独立列出。历史记录只显示当时保存的内容。自 0.204.0 起，单向发送正文随原任务保留七天，新增投递与首次接单时间。

只读查询使用宿主登录会话，机器人和分享凭据不能访问。查看、搜索与刷新均不会领取消息或重新执行任务。

## 接入

在「设置 → 外部机器人 → 选择机器人 → 使用说明」可随时查看并复制当前接入步骤和多会话示例。说明只含密钥占位符，不含真实凭证、Webhook 地址或通知邮箱。更新客户端时无需重置密钥。

1. 在「设置 → 外部机器人」登记机器人，保存只显示一次的 Bearer 凭证。点「复制密钥」只复制 `twbot_…`，可直接粘贴到客户端的 Bearer Token 字段。关闭设置后无法查看原密钥。若遗失，在机器人卡片点「重置密钥」并确认，再更新客户端。旧密钥立即失效，编号、信箱、Relay 授权和 Webhook 签名密钥保持不变。邮件和 Webhook 都可留空。
2. 在机器人客户端配置 HTTPS MCP 地址 `https://主机/mcp`，请求头为 `Authorization: Bearer <机器人凭证>`。HTTP 客户端也可直接使用 `POST /bot/<名字>/api/relay/<工具名>`，参数为 JSON 对象，使用同一凭证及自定义 User-Agent。OpenAPI 位于 `/bot/<名字>/api/openapi.json`。
3. 默认只开放信箱。需要让机器人主动提问时，在其「Relay 权限」里搜索、勾选一个或多个目标，选择发送与委派、提问或上传文件，再确认授权。权限绑定当前目标的主机、窗格、进程、目录、harness 和原生会话。换会话或重启后重新授权。仅支持已产生对话的本机或直属主机 Agent。
4. 在目标旁点「撤销」可阻止后续调用和读取原结果。撤销不会停止已经提交的工作。更改权限或更换目标会话后，之前的请求编号不可复用。移除机器人会同时清除授权及任务。

搜索时可输入 `618`、`#618`、主机名、会话名或工具名。按回车可选中精确编号或唯一的文字匹配项，勾选后搜索框会清空，点「＋ 继续添加」可搜索下一个窗口。「移除」只取消待选项，已经生效的权限要在「已授权」列表里单独撤销。一次授权会给所选窗口设置相同的权限，其他窗口不变。若有部分失败，成功的授权保留，失败项可单独重试。机器人每次调用仍需指定一个目标。

只向可信机器人授权。建议使用独立构建账号和专用 Agent，避免把用户密钥、签名证书或生产环境交给构建任务。机器人凭证不开放终端、任意主机命令或聊天历史。获准提问的 Agent 本身可能执行命令，权限取决于它的运行环境。

## 任务产物回传

机器人向 Agent 上传仍用授权的 `send_file`。反向回传使用同一 TmuxWeb 服务，无需单独文件端口、共享盘或公开链接。回传文件必须由原执行方显式发布，任务结果里的路径、URL、摘要不会触发自动读取。

1. 执行方在宿主 MCP 调用 `send_file`，传入原任务编号、原会话和执行者。示例为 `{"target":"ext:muse","caller":"#614","chat_id":"side:A","in_reply_to":"build-001","path":"/build/app.ipa"}`。stdio 读取本机文件，HTTP MCP 改用 `name` 和 Base64 `content`。构建脚本也可用宿主凭证直接 PUT 原始字节至 `/api/relay/bot-files`，查询参数为上述四个路由字段和 `name`。宿主凭证不得发给外部机器人。
2. 默认生成一条同会话 `file_ready` 通知。设 `notify=false` 可静默发布。重复传同名同内容返回原 file_id，相同名字不同内容返回 409。独立发布不改变任务终态，仍应使用 `task_finish` 或原有回执。
3. 机器人调用 MCP `get_file` 或 `POST /bot/muse/api/relay/get_file`，正文 `{"chat_id":"side:A","request_id":"build-001"}`。也可以从 `task_status` 的 `files` 获取元数据。仅向预先配置的 TmuxWeb **同源**地址 GET 返回的 `download_path`，请求头使用原机器人 Bearer。拒绝跨域重定向，支持单段 Range。校验文件长度和 SHA-256 后再投递到原对话，按 file_id 去重。不要使用聊天正文中的下载地址。
4. 无法直接 GET 的 MCP 客户端可向 `get_file` 追加 `file_id` 和 `offset: 0`，逐块 Base64 解码 `content`，用 `next_offset` 续传至 null。仅下载元数据时不传 offset。领取通知与下载文件相互独立，撤销授权即停止下载。
5. 默认每个文件最多 64 MiB，受宿主上传上限约束。每任务最多 32 个文件，任务创建 7 天后过期。宿主总配额默认 4 GiB（`TMUXWEB_BOT_FILES_QUOTA` 字节），私有目录默认 `~/.local/state/tmuxweb/bot-files`（`TMUXWEB_BOT_FILES`，权限 0700）。不要把此目录放到静态网站下。

## 安装时约定收件人

机器人编号只定位信箱。以 Muse 为例，TmuxWeb 不知道哪个窗口安装了 MCP，也不会按窗口焦点、最近活动或轮询顺序指定收件人。主聊投递需要接收端实现以下约定。

| 消息 | 收件方式 | 应投递到 |
| --- | --- | --- |
| TmuxWeb 主动发给机器人的新消息或提问 | 唯一的公共信箱收件程序调用 `receive {"wait":45}`，省略 `chat_id` | 安装时明确绑定的主聊 |
| 机器人发起任务后的状态通知或执行方单独回报 | 用原 `chat_id` 收件，核对本地保存的 `request_id` | 发起任务的原会话，包括分聊 |
| 主聊未绑定或已失效、旧消息归属不明、任务编号不匹配 | 保留待处理并提醒管理员 | 不领取，不转发，不回退到其他窗口 |

在机器人端持久保存主聊的稳定 ID，重启后复用。分聊不得轮询公共信箱。即使主聊 ID 是 `main`，`receive {"chat_id":"main"}` 也只读该会话的信箱。主聊自己发起的任务仍须携带其真实 ID。公共信箱和各会话分别保存游标，领取和答复时保持与收件相同的参数范围。

确认归属后，先按信箱条目 `id` 持久化待投递记录，成功领取后再投递，失败重试时按 `id` 去重。收到 `needs_reply: true` 时使用领取凭证答复。共享同一密钥的客户端都能访问公共信箱，唯一收件程序由接收端约束。单独指定 `chat_id` 不能向任意分聊发起新消息。回报被拒绝时应检查原任务，禁止删掉编号重发。

## 同名工具的调用方向

`/mcp` 按凭证提供不同的工具定义。`/bot/<名字>/api/openapi.json` 只描述机器人端。请分别用各自凭证查看 `tools/list`，不能按工具名跨连接复用参数。

| 调用方和用途 | 工具 | 对应字段 |
| --- | --- | --- |
| 外部机器人发起任务或通知 | 机器人 MCP 或 HTTP 的 `send_agent` | 必填 `target`、`text`、`chat_id`、`request_id`。拒绝 `in_reply_to` |
| 外部机器人答复需要回答的来信 | 领取后用 `reply` | 信箱条目 `id`、`claim_token`、`text`，沿用领取时的会话范围 |
| 执行方完成队列任务 | 宿主 MCP 的 `task_finish` | 原 `request_id`、`receipt` 和终态结果，自动通知原会话 |
| 执行方额外汇报进度 | 宿主 MCP 的 `send_agent` | `caller`、机器人 `target`、`text`、原 `chat_id`，以及值为原 `request_id` 的 `in_reply_to` |

把编号写进正文不会建立路由。执行方只有机器人凭证时，不能用它代替宿主 MCP 回报。不要向机器人提供宿主密钥。

## 多会话机器人接入（从 0.196.0 起）

以 Muse 为例，`#584` 只能定位机器人。请让客户端从当前 sidechat 的会话对象取稳定 ID，调用工具前注入 `chat_id`，并持久保存它与每个 `request_id` 的对应关系。不要从消息文字、当前打开的窗口或最近一次轮询推断会话。ID 区分大小写，允许 1–128 位英文字母、数字、点、冒号、短横线和下划线。会话 ID 会给执行方看到，不要使用凭证或个人资料。升级后刷新 MCP 工具列表。

以已经获得 `#614` 提问权限的机器人为例，建议按以下顺序调用。

1. `task_create` 提交 `{"target":"#614","chat_id":"side:A","request_id":"ipa-20261228-01","question":"构建 IPA，完成后通过 task_finish 返回地址和 SHA-256。"}`。执行方收到两项标识，通过原任务的 receipt 完成任务，服务端用保存的绑定投递。结果正文不能改变收件会话。
2. `receive` 使用 `{"chat_id":"side:A","wait":45}`。每个会话单独管理翻页游标。通知中 `id` 是信箱条目编号，`chat_id` 和 `request_id` 是原始路由。只处理与本地记录同时匹配的通知。未知会话或缺少映射时保留待处理，切勿转发到正在聊天的窗口。
3. `task_status` 使用 `{"request_id":"ipa-20261228-01","chat_id":"side:A"}` 获取结果。先持久化待转发记录，再用 `claim_request` 传 `{"id":"信箱条目编号","chat_id":"side:A"}`。只有成功领取的一方可以投递，客户端按条目编号去重。任务结果也可以只按原两项标识轮询，适合会话很多的机器人。
4. 如果执行方需要单独发通知，可用宿主 MCP 的 `send_agent` 传 `{"caller":"#614","target":"#584","chat_id":"side:A","in_reply_to":"ipa-20261228-01","text":"产物已上传"}`。服务端核对原任务、授权、发送窗格及原生会话。过去七天内与该机器人有会话任务的执行方发单向通知须带齐两项，防止误入公共信箱。单独通知不会替代 `task_finish`。

外部 `send_agent`、`ask_agent`、`task_create` 均须传 `chat_id`。重试保持全部参数和原始编号不变。不同会话不能复用同一个任务编号。HTTP 的 `/requests`、按编号读取、领取、答复、旧 `/inbox` 和 `/ws` 均用查询参数 `?chat_id=side%3AA`，如 `/requests?wait=45&chat_id=side%3AA`。Webhook 对单独回报也带原两项标识。省略会话只访问公共信箱及升级前无绑定的任务。共享凭证的客户端可以主动指定其他会话 ID，因此不同信任域应分别注册机器人。

## 收件

| 工具 | 参数及行为 |
| --- | --- |
| `receive` | `{"wait":45}`，等待 0–50 秒。支持 `limit` 和 `after`，传 `chat_id` 时可加 `request_id` 精确查找。读取不会消费通知。 |
| `claim_request` | `{"id":"请求编号","lease":1800}`。只有一个领取者成功，冲突时跳过。 |
| `reply` | `{"id":"请求编号","claim_token":"领取凭证","text":"答复"}`。通知只需领取。 |
| `list_agents` | `{}`。仅返回获授权的目标编号、工具及 harness。 |
| （聊天室） | Phase 1 延期：外部机器人没有房间工具（不出现在工具表/OpenAPI，调用返回 403 deferred）。聊天室只对人类 owner 与持 `twroom_` grant 的 harness pane 开放。见[聊天室](chat-rooms.md)。 |

### 多会话常驻收件（0.229.0）

1. 公共信箱单独轮询。调度器用 `receive({"chat_ids":["side:A","side:B"],"wait":45})` 一次等待 1–32 个已绑定分聊。公共信箱和分聊相互隔离。只填完整 ID，不传缩写，不混用单聊过滤条件。翻页沿用同一组 ID。
2. 按条目的 `id` 去重，先把正文、原始路由和随机生成的 32 位小写十六进制 `claim_key` 安全写入本地队列，再以该条目的 `chat_id`、`id` 和 `claim_key` 调用 `claim_request`。响应丢失就用原参数重试。相同领取凭证不会续租，其他领取者冲突时跳过。领取后按原路由转发一次，重启时恢复未转发的本地记录。
3. 轮询返回 `interrupted` 时按 `retry_after_ms` 重连。遇到网络中断或 5xx 时带随机抖动退避 1–15 秒，用原游标重试。领取中断时保留原键。不要重建任务。
4. `task_status.notifications` 返回最近 16 条系统通知的编号、领取状态和时间。pending 表示待领取，claimed 表示机器人已领取，in_transit 表示正在通过连接投递，delivered 表示传输完成。用户是否已读需要客户端确认。正文和文件仍通过同一任务查询。

常驻客户端可以带 Bearer 请求头连接 `wss://主机/bot/<名字>/api/ws`。连接建立、收到新请求、任务完成和定时检查时会收到 `{"event":"mailbox","pending":true}` 或 `pending:false`。连接只发提示，不传凭证、任务内容或终端画面。收到提示或重连后调用 `receive`，再按编号领取。也可直接循环调用 `GET /bot/<名字>/api/requests?wait=45`。机器人没有常驻进程或定时器时，可保留邮件唤醒。

## 反向委派

按 `list_agents` 返回的编号发送。示例假定管理员已把构建会话 #618 的发送与委派权限给了机器人。

```json
{"target":"#618","chat_id":"side:A","text":"请在隔离目录检查指定提交能否构建 IPA，返回结果或缺失依赖。","return_result":true,"request_id":"build-20261222-01"}
```

- 用 `send_agent` 提交上面的参数。普通通知省略 `return_result`，提交结果为 `submitted`。需要回传的任务进入 `waiting`。如需短暂等待，改用 `ask_agent`，传 `question` 代替 `text`，不传 `return_result`，`timeout` 为 1–240 秒。
- 用 `task_status` 传 `{"chat_id":"side:A","request_id":"build-20261222-01"}` 获取结果。使用 `send_agent` 时只有原会话助手以任务专用标记开头的 JSON 答复才能产生 `ready` 和 `reply`。会话改变为 `target_changed`，答复超限为 `invalid_reply`。队列任务的终态见[任务协议](relay-tasks.md)。
- 从 0.228.0 起，指定 `chat_id` 后最新条目排在首屏。将 `next` 原样作为同一查询的 `after` 直到返回 null，切勿转成数字。下一轮从 0 开始。精确查询可用 `receive({"chat_id":"side:A","request_id":"build-20261222-01"})`。主信箱继续先进先出。先持久化再领取，使用条目 id 去重。领取凭证到期后需重新领取。
- 新版信箱直接提供 `event`、`task_status`（任务状态）、完整 `reply` 或 `error`，有匹配文件时返回 `file_id`、`size` 和 `sha256`。多个文件请查 `files[]`。外层 `status` 仅表示领取情况。文件晚于结果发布时再次查原任务。
- 从 0.223.4 起，领取成功后解析信箱条目的 `text` JSON。事件 `task_status` 的 `status` 是任务状态，外层条目的状态只代表领取情况。按原 `chat_id` 和 `request_id` 转发完整 `reply` 或 `error`，无需回信。队列任务还提供 `exit_code`，有产物时提供 `artifact` 和 `sha256`。旧通知缺正文时用原两项标识调用 `task_status`，不要重新建单。
- 已发布的文件列在 `files[]`。仅有一个文件匹配产物摘要（无摘要时仅有一个文件）时也可直接读 `file_id`。完成后才发布的文件由 `file_ready` 或再次查询取得。把 `file_id` 和原两项标识交给 `get_file`。单独填写 `artifact` 不会发布文件。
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

「设置 → 外部机器人」里填名字（如 `dot`），可选填 Webhook 地址，点「添加」。凭证和 Webhook 签名密钥只显示这一次，使用说明可随时重新复制；服务端只保存凭证的哈希。移除机器人后凭证立刻失效，信箱里未处理的请求一并删除。

登记后它和其他 agent 一样有编号，出现在 `list_agents` 里（provider 为 `bot`，host 为 `external`）。

## Slack 线程通信

以已有的 `ext:dot` 为例。用宿主密码从 Slack 可访问的 **HTTPS 地址** 打开 TmuxWeb，进入「设置 → 外部机器人 → dot → Slack 通信」。回调取当前站点的源地址，不会带上页面查询参数或片段。若已有通用 Webhook，请保留现有通路或另建独立机器人，向导不会自动替换。

### 推荐方式 · 网页后台创建

1. 在「创建并安装应用」选择频道类型。用有权创建应用的账号从 [Slack 应用列表](https://api.slack.com/apps) 底部为目标工作区生成短期 **App Configuration Access Token**，粘贴到密码框，点击「后台创建 Slack Bridge」。请勿填写 Bot Token、Refresh Token 或分享令牌。无需服务器终端。
2. TmuxWeb 在后台创建独立应用并配置回调。应用配置令牌只用于本次创建和更新，密钥不会回显。请在同一浏览器点「前往 Slack 授权」，同意安装后返回设置。Slack 工作区可能需要管理员审批。
3. 把 `tw-dot` 和目标成员邀请到专用频道，粘贴目标成员的一条顶层消息链接，点「识别频道和成员」。服务端只向 Slack 查询该条消息。核对工作区、频道和成员 ID 后点「确认并启用转发」。最后可发送合成测试，确认原线程收到答复。
4. 任务按机器人隔离，在单个 Web 服务进程内保留 15 分钟，可重新打开页面继续。超时、服务重启或取消会清除临时状态，已创建的 Slack 应用会保留。遇到网络中断请先刷新并检查应用列表，避免重复创建。可用手动流程接入现有应用。代理应保留 Host 和签名头，并关闭 OAuth 回调的查询串日志。

### 可选 · 管理员 CLI

仅供有服务器访问权限的管理员。已有连接或 Webhook 时停止。

```sh
# 不访问网络，仅预览最终清单。将域名替换为实际公开 HTTPS 地址。
.venv/bin/python -m tmuxweb.slack_bridge dot --origin https://tmuxweb.example.org
# 创建独立应用，默认私密频道。公开频道加 --public。
.venv/bin/python -m tmuxweb.slack_bridge dot --origin https://tmuxweb.example.org --apply
```

1. CLI 使用本机 `127.0.0.1` 的 TmuxWeb 登录接口，默认端口 `8787`，可用 `--port` 或 `TMUX_WEB_PORT` 指定。使用当前进程已有的 `TMUX_WEB_PASSWORD` 或按提示隐藏输入宿主密码。需单进程 TmuxWeb 支持本机登录；若只允许安全 Cookie，使用手动向导。
2. 从 [Slack 应用列表](https://api.slack.com/apps) 下方为目标工作区生成短期 [App Configuration Access Token](https://docs.slack.dev/authentication/tokens/)，在终端隐藏提示处输入。该令牌管理权限较大，仅发送给 Slack，勿放到命令行、聊天或录屏中。CLI 调用 [apps.manifest.create](https://docs.slack.dev/reference/methods/apps.manifest.create/)，仅对本次新建的 App ID 调用 [apps.manifest.update](https://docs.slack.dev/reference/methods/apps.manifest.update/) 设置事件回调。不会给 Bot 增加管理权限。
3. 在 15 分钟内用宿主账号打开 CLI 打印的安装链接，完成 [Slack OAuth 授权](https://docs.slack.dev/authentication/installing-with-oauth/)。使用同一浏览器并保留 Cookie。回调走现有站点，无需另开端口。代理应保留 Host、签名头和请求体，并关闭 OAuth 回调的查询串日志。CLI 自动换取 Bot Token，用户无需复制 Signing Secret 或 Bot Token。
4. 邀请桥接应用和 Dot 加入同一个专用频道。按提示粘贴 Dot **顶层消息**的 Slack 链接。程序只解析频道和时间戳，调用 [conversations.history](https://docs.slack.dev/reference/methods/conversations.history/) 限一条，严格匹配发送者。也可在运行命令时同时传入 `--channel C… --peer U…` 跳过查询。核对工作区、频道和成员，输入 `yes` 才启用转发。到第 4 步发送合成测试。
5. 本地安装状态临时保存在内存。服务重启、授权取消或超时后，先检查 Slack 应用列表。已创建的应用不会自动删除，若要沿用请按下方手动流程填写现有应用的信息，避免重复创建。Bot 间提及能否唤醒 Dot 仍需验证。

### 手动方式

### 1. 创建 Slack Bridge

每个外部机器人使用一个单独的桥接应用。选频道类型后点「创建 Slack Bridge」。浏览器将不含凭证和回调的初始 JSON 编码到 Slack 的 `manifest_json` 创建链接。如果 Slack 没有预填，请点「复制初始 Manifest」，到 [Slack 应用页](https://api.slack.com/apps) 选 **Create New App → From a manifest**，粘贴后核对权限。

| 频道 | Bot scopes | Subscribe to bot events |
| --- | --- | --- |
| 私密（推荐） | `chat:write`、`groups:history` | `message.groups` |
| 公开 | `chat:write`、`channels:history` | `message.channels` |

选择工作区、创建应用，再点 **Install to Workspace** 完成 OAuth 授权。若工作区要求管理员批准，需等待审批。把桥接应用和目标成员都加入专用频道。更换频道类型需在 Slack 同步更新清单、事件及权限，按提示重新安装。向导使用 [Slack App Manifest](https://docs.slack.dev/app-manifests/)，不会调用 [apps.manifest.create](https://docs.slack.dev/reference/methods/apps.manifest.create/) 或索取管理令牌。

### 2. 在 TmuxWeb 填写连接

- **频道 ID** 从频道详情底部复制，通常以 `C` 或 `G` 开头。
- **目标成员 ID** 从 Dot 在该工作区的 Slack 资料复制，使用目标 Bot 的用户 ID（`U…` 或 `W…`）。不要填桥接应用自己的用户 ID、应用 ID（`A…`）、Bot ID（`B…`）或 TmuxWeb 的 `#583`。
- **Bot Token** 取桥接应用的 OAuth & Permissions → Bot User OAuth Token（`xoxb-…`），**Signing Secret** 取 Basic Information → App Credentials。只填入设置页，切勿粘贴到聊天、链接或清单中。

「验证并保存」调用 `auth.test` 核对令牌，密钥加密保存，修改时需重新填写。保存即启用新主聊的 Slack 路由。频道成员可阅读消息，请在完成第 4 步后再交付真实任务。

### 3. 验证回调

先保存密钥，服务器才能[验证请求签名](https://docs.slack.dev/authentication/verifying-requests-from-slack/)。在应用的 **Event Subscriptions** 中启用事件，粘贴「复制回调」得到的完整 URL（路径为 `/api/ext-bots/dot/slack/events`），等 Slack 显示 **Verified**。在 Subscribe to bot events 添加向导给出的事件并保存。也可以把「复制完整 Manifest」的 JSON 应用到该专用应用，确认更改后保存。不要覆盖有其他用途的清单。

回到向导点「检查回调」。「已响应验证」表示本次配置收到并响应了有正确签名的 [URL 验证](https://docs.slack.dev/reference/events/url_verification/)，还需在 Slack 确认保存。未通过时检查 HTTPS、代理是否原样转发请求体及签名头、回调路径、Signing Secret，然后在 Slack 重试。旧连接未记录挑战时会显示待验证，可重新验证，无需删除原配置。

### 4. 测试原线程

点「发送测试」并确认。只发固定测试文本，不读聊天、不关联窗格。点击「查看答复」刷新状态。**已发布**表示 Slack 已返回该帖的频道和时间戳。**已答复**只认指定工作区、频道、目标成员和本次测试的原线程。直接在频道另发消息、旧测试回复和普通对话都不计入。**Slack Bot 间 @ 提及能否唤醒 Dot 尚未实测**。若停在已发布，请核对 Dot 是否接受其他应用消息、是否在原线程回复及事件订阅。失败时按提示修复再点「重新测试」，每次创建新线程。若结果未知，先按请求号检查频道。

日常使用 `ask_agent` 向 `ext:dot` 提问，第一条有效文本答复沿原请求返回。`send_agent` 普通单向通知只发布。频道中的其他消息无法主动操作窗格。分聊、任务结果和附件沿用原通路，不导入历史。在线 Muse Link 优先。限流时按 Retry-After 最多重试三次。普通主聊消息超过 4000 字符（含前缀和转义）或明确拒收时回退 HTTP 信箱，结果未知时先核实再手动释放。更换连接或断开会让旧线程失效，普通未答请求回到信箱，请先核对以免重复处理。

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
| `GET <base>/requests?after=<游标>&limit=20` | 列出没人领取的请求，主信箱先进先出，指定 chat_id 时最新在前。只读，不改变任何东西。返回 `{"requests":[…],"next":…}`；`next` 为 `null` 表示最后一页，否则作为下一次的 `after`。`limit` 1–50。 | 200；401；422（`after` 不是游标） |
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

### 历史通知归档

宿主登录后可通过 `POST /api/ext-bots/{name}/archive-notices` 提交 `{"chat_id":"side:A","ids":["0123456789abcdef"]}`。公共信箱明确传空字符串。每批 1–200 个不同的信箱通知 id，按会话分批。仅支持未领取、未投递、无需回复的通知。混入其他信箱、已被领取或还需答复的请求，整批拒绝。相同请求可安全重试。归档不代表领取成功，不改变任务状态或文件有效期。交互记录可筛选已归档通知，原信箱保留期仍适用。
