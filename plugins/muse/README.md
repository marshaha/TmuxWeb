# Muse 直连插件（多 Muse 注册）

多个 Muse daemon（`clients/muse-link/`）各自出站连到本插件并注册，
每个 Muse 以 harness chat 形态出现在侧边栏：`chat_hosts` 里每个 Muse
一行（`id="muse:<muse_id>"`），其会话为 `muse:<session>`（session id 全局
唯一），可被 relay 按 `#N` / `muse:<session>` 寻址（peers / ask / message），
ask/message 按会话所属 Muse 路由。每个 Muse 首次 hello 时创建默认会话
（`muse:main`「巨妍」为隐式 default Muse 的默认会话；显式 muse_id 的默认
会话为 `muse:<muse_id>-main`，标题为该 Muse 的名字）。

## 配置与注册

未配置 token 时插件完全静默：侧边栏不装饰、`/api/muse/link` 拒绝连接、
`/api/muse/sessions` 返回空。token 配置方式：

- 共享 token：环境变量 `MUSE_LINK_TOKEN=<token>`，或插件配置
  `plugins/muse/config.json` 的 `{"token": "<token>"}`（也可用
  `TMUX_WEB_PLUGIN_MUSE_CONFIG='{"token":"<token>"}'`）。
  共享 token 正确时，未注册的 `muse_id` 在首次 hello 时自动注册。
- 每 Muse 独立 token：插件配置 `{"tokens": {"<muse_id>": "<token>", ...}}`。
  hello 的 `muse_id` 必须与所呈 token 对应，否则拒绝（4401）；
  未在 `tokens` 里的 muse_id 不能用别人的 token 注册。
- 两者可并存：共享 token 可注册任意 muse_id，独立 token 只能注册自己。

daemon 连接 `WS /api/muse/link`，请求头 `X-Muse-Link-Token: <token>`，
首帧注册：

```json
{"type":"hello","muse_id":"juyan","name":"巨妍","version":1,
 "capabilities":{"chat":true}}
```

`muse_id` 为稳定标识（`[A-Za-z0-9][A-Za-z0-9_-]{0,63}`）；省略时为隐式
`default`（兼容单 Muse 旧 daemon，此时 `name` 可用旧字段 `agent`）。
服务端 registry 持久化每个 Muse 的 `id/name/online/last_seen/capabilities`；
同 `muse_id` 重连替换旧连接（旧连接关闭码 4409），不同 `muse_id` 并存。
会话带 `muse_id`，侧边栏 chat_sessions 行带 `muse_id/muse_name`。

可选配置 `data_dir` 覆盖 registry/会话/消息/离线队列 JSON 的存放目录
（默认插件 data dir 下的 `state.json`，权限 0600）。

## 链路协议

- daemon → server：`hello{muse_id,name,capabilities,version,channels?}`、
  `delta{session,id,text}`、`done{session,id,text}`、
  `error{session,id,error}`、`state{session,running,label}`、`ack{id}`、`ping`，
  以及通道帧（见下节）。daemon 只能为自己名下的会话发帧，跨 Muse 的帧会被忽略。
- server → daemon：`hello_ok{queued}`（queued 为该 Muse 的待下发数）、
  `prompt{session,id,text,source,caller,channel_id?}`、
  `cancel{session,id,channel_id?}`、`channel.create{request_id,title}`、`pong`。
  `source` 为 `chat`
  （Chat 界面）、`relay`（relay ask/message）或 `delegate`（预留）。
- prompt 先落盘入队再按会话所属 Muse 路由下发；该 Muse 离线时排队，
  其 hello 后按序下发，`ack` 后标记 sent，`done`/`error` 后出队。
  投递是 at-least-once：未完成的 prompt 在重连后会重发，daemon 按
  prompt `id` 去重。
- 拒绝连接的关闭码：4401 token 错误或与 muse_id 不匹配、4404 插件关闭、
  4503 未配置 token、4409 被同 muse_id 的更新连接顶替。

## 两种会话模式

两种模式并存、都是一等公民，按创建方式区分：

- **虚拟会话（原模式，默认）**：`chat.create` / `POST /api/muse/sessions`
  不带 `channel_id`（可显式带 `mode:"virtual"`）。TmuxWeb 侧创建即
  完成，纯服务端 + daemon，不建 side chat、不经任何现有对话中转；
  Muse app 里看不到这个会话，上下文靠 daemon 本地
  `sessions/<sid>.md`，prompt 不带 `channel_id`、落默认（主聊）
  inbox 由主聊 hook 处理。
- **side chat 通道（新模式）**：会话绑定一个真实可见的 side chat
  （`channel_id` 非空），prompt 带 `channel_id` 路由到该通道专属
  inbox，hook 只唤醒该 side chat。新建通道走 daemon 预创建池领取
  （见下），不依赖任何现有会话同步中转；agent 只参与异步补池。

`chat.create` / `POST /api/muse/sessions` 可带
`mode:"virtual"|"side_chat"`（可选，缺省即虚拟；带 `channel_id`
时缺省或 `side_chat` 都是绑定会话，响应带回 `mode`）。
`mode:"side_chat"` 但不带 `channel_id` → `422`，提示新建 Side Chat
用 `POST /api/muse/channels {title, muse_id?}`（池空时排队等待补池，
API 长等待最长 600s，该 Muse 离线 → `503`）；`mode:"virtual"` 带
`channel_id` → `422` 冲突；非法 `mode` → `422`。

Web 两处新建入口（console 侧栏与 shell 侧栏的「+」）点击后先弹模式
选择：虚拟会话（预选，说明「Muse app 不可见，由主聊处理（默认）」）
或 Side Chat（「绑定真实对话，隔离唤醒」），取消不创建。选 Side Chat
走 `POST /api/muse/channels`，等待期间按钮禁用并提示排队补池，
成功打开返回的 `muse:<session>`，离线（503）提示「Muse 离线，
无法创建 Side Chat」。模型 chip 只读：`model_switch` 关闭时 Web 不
出现模型选择器（选择器隐藏且切换入口有 guard），不新增选择器。

## 通道（side chat）

daemon 可在 hello 里声明它持有的通道（服务端只见不透明的 `channel_id`，
不见 daemon 侧的 chat_id），也可随时用 `channels` 帧热更新注册表：

```json
{"type":"hello","muse_id":"juyan","name":"巨妍",
 "channels":[{"channel_id":"side-1","kind":"side_chat","title":"支线一"}]}
{"type":"channels","channels":[{"channel_id":"side-2","kind":"side_chat","title":"支线二"}]}
```

- 通道表持久化在该 Muse 的 registry 行 `channels` 字段；会话行带
  `channel_id`（`null` = 主聊/普通会话），旧 state 无此字段按 `null` 加载。
  注册只增不删：通道从后续 hello/`channels` 帧消失时，通道表与绑定会话都
  保留（历史可读、prompt 仍排队下发，daemon 若已无此通道以 error 帧结算）。
- 每个通道确保一个默认绑定会话：无未归档的绑定会话时自动创建（标题为
  通道 title，空则「直连」），已有则不重复建。`chat.list` 的 item、
  `chat.history`、侧边栏 chat_sessions 行都带 `channel_id`；registry 行
  带 `channels:[{channel_id,kind,title}]`。
- 绑定会话的 `prompt`/`cancel` 帧带 `channel_id`（每次下发时从会话行取，
  离线排队、重启后重发都带）。反向严格校验：绑定会话的
  `state`/`delta`/`done`/`error` 必须带匹配的 `channel_id`，普通会话的
  帧不得带 `channel_id`，不符整帧忽略（旧 daemon 不会收到通道 prompt，
  故缺失即串帧）。`ack` 不变。
- side chat 主动发言：`{"type":"message","channel_id":"side-1","id":"…",
  "text":"…","session":"<可选>"}`。通道须属于该 Muse；`session` 缺省落到
  通道默认绑定会话，指定时须属于该 Muse 且绑定该通道，否则忽略。
  追加为 assistant 消息并走 `message`/`message.done` 事件，按 `id` 在
  会话内去重，空 text 忽略。
- 新建通道：`POST /api/muse/channels {title, muse_id?}`（写校验同 chat.*；
  `muse_id` 省略落到默认 Muse）。该 Muse 不在线 → `503 Muse 不在线，
  无法创建通道`；在线则下发 `channel.create{request_id,title}` 并等
  daemon 回 `channel.created{request_id,channel_id,title}`（成功后确保
  绑定会话存在，返回 `201 {channel_id,session,pane,muse_id,title}`）或
  `channel.error{request_id,error}`（→ `502` 带 error）。等待超时
  （默认 600s，插件配置 `channel_create_timeout` 秒可调）→ `504`，
  迟到的 `channel.created` 仍会注册通道；等待期间连接断开 → `503`。
- `chat.create` 与 `POST /api/muse/sessions` 可选带 `channel_id` 创建
  同通道的更多会话；通道不属于目标 Muse（或 id 非法）→ `422`。
  `POST /api/muse/sessions` 只给 `channel_id` 时落到其唯一所属 Muse。
- 旧 daemon（hello 无 `channels`）行为完全不变。

## chat.* 协议面（HTTP）

写操作需 owner 登录 + 请求头 `X-Tmuxweb-Muse: chat`（同源校验同 dsh）；
读操作需 owner 登录。原 `/api/muse/sessions*` 端点保留兼容
（`POST /api/muse/sessions` 可带 `muse_id`，省略时落到主会话所属 Muse）。

| 操作 | HTTP | 请求 | 响应 |
|---|---|---|---|
| `chat.create` | `POST /api/muse/chats` | `{muse_id, title?, channel_id?, mode?}` | `201 {session, pane, muse_id, muse_name, title, channel_id, mode}`；mode 与 channel_id 矛盾 → 422（见上） |
| 新建通道 | `POST /api/muse/channels` | `{title, muse_id?}` | `201 {channel_id, session, pane, muse_id, title, mode:"side_chat"}`；离线 503 / daemon 拒绝 502 / 超时 504 |
| `chat.list` | `GET /api/muse/chats?muse_id=` | `muse_id` 可选过滤 | `{items:[{id,title,muse_id,muse_name,running,blank,online}], muses:[{id,name,online,last_seen,capabilities}], online}` |
| `chat.history` | `GET /api/muse/chats/{sid}/history?before=&limit=` | `before` 为 seq 上界（不含），`limit` 默认 100、上限 500 | `{session, muse_id, muse_name, messages:[{seq,role,text,at,id}], has_more, next_before}` |
| `chat.send` | `POST /api/muse/chats/{sid}/send` | `{id: uuid, text}` | `{queued: bool, id}`，不阻塞；离线入队 |
| 会话流 | `GET /api/muse/sessions/{sid}/events` | SSE | `snapshot{messages}`、`message{message}`、`delta{id,text}`、`state{running,label}`，keepalive 注释行 |
| 状态事件 | `GET /api/muse/events` | SSE | 见下 |

`chat.create` 的 `muse_id` 未注册时先建占位 registry 行（offline），
daemon 之后 hello 会补上 name/capabilities 并接管其排队 prompt。

状态事件 SSE（`/api/muse/events`）先发一帧
`snapshot{muses, sessions}`，之后每帧带 `at`（epoch 秒）：

- `muse.online{muse_id, name, capabilities}`
- `muse.offline{muse_id, name, last_seen}`
- `muse.channels{muse_id, channels:[{channel_id,kind,title}]}`（`channels` 帧热更新时）
- `session.created{session, muse_id, muse_name, title, channel_id}`
- `session.state{session, channel_id, muse_id, muse_name, running, state:"running"|"idle", label}`
- `message.delta{session, channel_id, muse_id, muse_name, id, text, text_length}`
  （text 为增量摘要，上限 500 字；全文走会话流）
- `message.done{session, channel_id, muse_id, muse_name, id, seq, text, text_length, error?}`
  （text 为回复摘要，上限 500 字；error 帧时带 `error`）

慢读者丢 `message.delta`、保 snapshot；keepalive 注释行每 15 秒一帧。
