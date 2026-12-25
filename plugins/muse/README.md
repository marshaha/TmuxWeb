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

- daemon → server：`hello{muse_id,name,capabilities,version}`、
  `delta{session,id,text}`、`done{session,id,text}`、
  `error{session,id,error}`、`state{session,running,label}`、`ack{id}`、`ping`。
  daemon 只能为自己名下的会话发帧，跨 Muse 的帧会被忽略。
- server → daemon：`hello_ok{queued}`（queued 为该 Muse 的待下发数）、
  `prompt{session,id,text,source,caller}`、`pong`。`source` 为 `chat`
  （Chat 界面）、`relay`（relay ask/message）或 `delegate`（预留）。
- prompt 先落盘入队再按会话所属 Muse 路由下发；该 Muse 离线时排队，
  其 hello 后按序下发，`ack` 后标记 sent，`done`/`error` 后出队。
  投递是 at-least-once：未完成的 prompt 在重连后会重发，daemon 按
  prompt `id` 去重。
- 拒绝连接的关闭码：4401 token 错误或与 muse_id 不匹配、4404 插件关闭、
  4503 未配置 token、4409 被同 muse_id 的更新连接顶替。

## chat.* 协议面（HTTP）

写操作需 owner 登录 + 请求头 `X-Tmuxweb-Muse: chat`（同源校验同 dsh）；
读操作需 owner 登录。原 `/api/muse/sessions*` 端点保留兼容
（`POST /api/muse/sessions` 可带 `muse_id`，省略时落到主会话所属 Muse）。

| 操作 | HTTP | 请求 | 响应 |
|---|---|---|---|
| `chat.create` | `POST /api/muse/chats` | `{muse_id, title?}` | `201 {session, pane, muse_id, muse_name, title}` |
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
- `session.created{session, muse_id, muse_name, title}`
- `session.state{session, muse_id, muse_name, running, state:"running"|"idle", label}`
- `message.delta{session, muse_id, muse_name, id, text, text_length}`
  （text 为增量摘要，上限 500 字；全文走会话流）
- `message.done{session, muse_id, muse_name, id, seq, text, text_length, error?}`
  （text 为回复摘要，上限 500 字；error 帧时带 `error`）

慢读者丢 `message.delta`、保 snapshot；keepalive 注释行每 15 秒一帧。
