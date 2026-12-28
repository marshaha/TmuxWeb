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
  通道帧与文件帧（`file.result`/`file.chunk`，见下两节）。
  daemon 只能为自己名下的会话发帧，跨 Muse 的帧回 `error{code:cross_muse_frame}`（未知会话/通道不符/未知 prompt/未知帧型同理回码，不静默丢弃）。
- server → daemon：`hello_ok{queued}`（queued 为该 Muse 的待下发数）、
  `prompt{session,id,text,source,caller,channel_id?}`、
  `cancel{session,id,channel_id?}`、`channel.create{request_id,title}`、
  `file.op`/`file.chunk`（会话文件，见下节）、`pong`。
  `source` 为 `chat`
  （Chat 界面）、`relay`（relay ask/message）或 `delegate`（预留）。
- prompt 先落盘入队再按会话所属 Muse 路由下发；该 Muse 离线时排队，
  其 hello 后按序下发，`ack` 后标记 sent，`done`/`error` 后出队。
  投递是 at-least-once：未完成的 prompt 在重连后会重发，daemon 按
  prompt `id` 去重。
- 拒绝连接的关闭码：4401 token 错误或与 muse_id 不匹配、4404 插件关闭、
  4503 未配置 token、4409 被同 muse_id 的更新连接顶替。

## 三种会话模式

三种模式并存、都是一等公民，按创建方式区分（账号模式见下文「账号侧边栏」）：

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
`mode:"virtual"|"side_chat"|"account"`（可选，缺省即虚拟；带 `channel_id`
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

## 会话文件（files）

文件在 Muse 本机，服务端只做代理：浏览器调
`/api/muse/sessions/{sid}/files*`，服务端把操作以 `file.op` 帧发给该
会话所属 Muse 的 daemon，按 `request_id` 的 Future 等 `file.result`。
daemon 须在 hello 的 `chat_capabilities` 里声明 `files:true` 才服务；
未声明（旧 daemon）在线时 API 返回 `501 该 Muse 未声明文件管理`，
该 Muse 离线时 `503 Muse 不在线，无法访问文件`（离线优先于未声明：
无连接时无从知道当前 daemon 的声明）。声明按当次连接记录，重连的
hello 不带 `files` 即视为未声明，不继承上一次连接的声明。会话不存在
或已归档 → `404`。读操作需 owner 登录，写操作另需
`X-Tmuxweb-Muse: chat` 同源头（同 chat.*）。

路径一律相对会话根目录的 POSIX 相对路径（`""` 为根）。服务端先做基本
校验：绝对路径、`..` 段、控制字符 → `422`，不发帧；daemon 再把路径
jail 在会话根内（软链逃逸等由 daemon 拒绝，回 `forbidden`）。

### 帧契约

server → daemon：

```json
{"type":"file.op","request_id":"<uuid>","session":"<sid>",
 "channel_id":"<仅绑定会话带，虚拟会话省略此键>",
 "op":"list|stat|rename|delete|mkdir|download|upload_begin|upload_commit|upload_abort",
 "path":"<相对路径>","name":"<rename/mkdir 用>","recursive":false,
 "hidden":false,"size":123,"sha256":"<upload_commit 用>"}
{"type":"file.chunk","request_id":"<uuid>","offset":0,"data":"<base64>"}
```

- 各 op 的字段：`list{path,hidden}`、`stat{path}`、`download{path}`、
  `rename{path,name}`（name 为新 basename）、`delete{path,recursive}`
  （一帧一个路径，多路径删除由服务端逐个发帧聚合）、
  `mkdir{path,name}`（path 为父目录、name 为新目录名，服务端把 API 的
  相对路径拆成这两段）、`upload_begin{path,size}`（path 为目标全相对
  路径）、`upload_commit{path,sha256}`、`upload_abort{path}`。
- 上传是一个事务：`upload_begin` → 若干 `file.chunk`（原始字节
  ≤256KiB/块，offset 顺序递增）→ `upload_commit`，三段共用同一
  `request_id`；daemon 只回**一个** `file.result`（commit 后，或
  begin/commit 出错时立即回，之后同 id 的 chunk/commit 忽略）。
  服务端推送超时会发同 id 的 `upload_abort`（不等待其 result）。
- 下载：daemon 先发若干 `file.chunk`（同上 ≤256KiB/块、offset 顺序），
  再回 `file.result{ok:true,data:{size,sha256,name,mime}}`；服务端
  组装后校验 size 与 sha256，不符 → `502`。

daemon → server：

```json
{"type":"file.result","request_id":"<uuid>","ok":true,"data":{...}}
{"type":"file.result","request_id":"<uuid>","ok":false,
 "error":{"code":"not_found|forbidden|conflict|too_large|invalid|io",
          "message":"..."}}
```

- `data` 形状：list `{path,parent（相对或 null）,entries:[{name,path,
  type:"dir"|"file"|"link",size,mtime,mode}],truncated}`；
  stat `{name,path,type,size,mtime,mode,exists}`；
  rename `{path,name}`；delete `{deleted:[...],failed:[{path,error}]}`；
  mkdir `{path}`；download 见上；upload_commit `{path,name,size}`。
- 上限：单文件 32MiB（download/upload 双向），list 2000 条
  （服务端再截断一次并置 `truncated:true`）。
- 校验：只接受当前连接的该 Muse 对其 pending `request_id` 的
  `file.*` 帧；未知/迟到/跨 Muse/被顶替旧连接的帧一律忽略。等待期间
  断线或被同 muse_id 新连接顶替 → 该请求以 `503` 结算。超时：
  list/stat/rename/delete/mkdir 30s、download/upload 120s → `504`
  （插件配置 `file_op_timeout` / `file_transfer_timeout` 秒可调）。

### HTTP API 与错误映射

| 操作 | HTTP | 请求 | 响应 |
|---|---|---|---|
| list | `GET /api/muse/sessions/{sid}/files?path=&hidden=0` | `hidden=1` 显示隐藏文件 | list data + `session` |
| stat | `GET .../files/stat?path=` | | stat data |
| download | `GET .../files/download?path=` | | 附件下载（`filename*=UTF-8''` RFC5987、nosniff、CSP sandbox） |
| raw | `GET .../files/raw?path=` | | inline 预览（daemon mime 或按名猜，nosniff + CSP sandbox 同附件） |
| upload | `PUT .../files/upload?name=&dir=&offset=&total=` | 分片 body，块 ≤4MiB | 中间回 `{offset}`，跳块 `409 {offset}` + `X-Upload-Offset`，完成回 `{path,name,size}` |
| rename | `POST .../files/rename` | `{path,name}` | `{path,name}` |
| delete | `POST .../files/delete` | `{paths:[...],recursive}` | `{deleted:[...],failed:[{path,error}]}`，逐路径失败收集不整批失败 |
| mkdir | `POST .../files/mkdir` | `{path}` 相对路径 | `{path}` |

upload 分片语义仿附件 uploads：服务端缓冲（未完成 900s 过期），收齐后
才经帧推给 daemon；daemon 离线/未声明在**完成时**才以 `503`/`501`
明确报错，缓冲保留，重试最后一片（`offset=total` 空 body）即可重新
推送；成功后缓冲即忘，同名再传是真重传。`total` 超 32MiB 或单块超
4MiB → `413`。

daemon `error.code` → HTTP：`not_found→404`、`forbidden→403`（越界）、
`conflict→409`、`too_large→413`、`invalid→422`、`io→502`（未知 code
同 io）。delete 的逐路径错误不走此映射，而是进 `failed` 列表（但离线/
未声明在发帧前先行检查，仍回 `503`/`501`）。

### 账号会话文件（只读，0.186.0）

账号（headless side/main chat）会话走同一会话文件面，只读：服务端
spawn worker 的 `files_list/files_stat/files_read`，经 Noise 网关
`fs.list/fs.stat/fs.read`（POST `/fs/*`，形状 2026-12-28 实测：
`fs.list{path}`→`{path,entries:[{name,type:"directory"|"file",
size?,modifiedAt,read_only}]}`；`fs.read{path,offset,len}`→
`{path,offset,len,eof,data_base64,read_only}`，单次上限 2MiB 按
offset 分段拼完整；`fs.stat{path}`→`{kind,size,modified_ms,path,
read_only}`）。vendor 客户端对应 `listGeneratedFiles({sessionId,
directory})` / `statWorkspaceFile(path)` /
`readWorkspaceFile(path,{maxBytes,onChunk})`（默认上限 512MiB，
HTTP 网关收紧到 64MiB）。

- 会话面：`caps.files=true`，listing 带 `readonly:true`（Web/iOS
  据此藏上传/新建/改名/删除/勾选）；根 `path=""` 是该 side chat 的
  生成文件目录 `workspace/side-chats/<remote_chat_id>`（没生成过
  文件时上游无此目录 → 回退 workspace 根 `path="."`），listing
  路径为 workspace 相对路径，`path="."` 为 workspace 根；写操作
  （upload/rename/delete/mkdir）回 `501 账号会话文件只读`。
- 账号网关（owner 登录）：`GET /api/muse/accounts/{id}/files`
  （`?session_id=` 默认该会话生成目录，`?directory=workspace/...`
  覆盖；隐式会话目录不存在回空列表 + `missing:true`，显式目录
  不存在回 404）、`.../files/stat?path=`、`.../files/show?path=`
  （inline）、`.../files/download?path=`（attachment）。路径 jail：
  只允许 `workspace/`（含 `/workspace/` 拼写与裸相对路径），
  `..`/`.` 段、其它绝对路径、反斜杠、控制字符 → `422`。
- 错误分型：不存在 `404`、目录当文件/参数无效 `400/422`、超
  64MiB `413`、分段校验失败 `502`、连接失败走 worker 发送前
  重试（6 次）后友好文案。list/read 均打服务端日志
  （account/directory|path/条数|大小/耗时，不含凭据）。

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

## 心跳、scope 与审计（0.145.0，默认策略 0.146.0）

- 心跳：daemon 每 20s `ping`；服务端 75s（插件配置
  `heartbeat_timeout_s`，5–3600）无任何帧判半开连接过期，关闭码
  4408，`muse.offline` 事件带 `reason:"heartbeat_timeout"`，
  `last_seen` 保留最后真实收到帧的时刻。`hello_ok` 带
  `heartbeat_timeout_s` 与生效 `scopes`。online 状态所有表面
  （registry/peers/侧边栏/state 帧）同一判定：已连接且心跳窗内。
- 四级 scope：`chat`（主人 Chat prompt）/ `delegate`（他人 relay
  委派进来）/ `delegate_out`（该 Muse 主动委派别人）/ `files`
  （会话文件 + 附件链路）。daemon 在 `hello.scopes` 声明（dict 或
  list，`MUSE_LINK_SCOPES` 逗号列表调 daemon 侧）。默认拒绝：
  新注册未声明回 `error{code:"scope_required"}` + 关闭码 4403、
  不入 registry；声明含未知 scope/类型错误回 `scope_invalid`。
  只有 scope 字段出现前已持久化的 legacy 行保留全开
  （`scopes_source:"legacy_default_open"`，registry/hello_ok 暴露，
  未声明 hello 记审计 `legacy_default_open` + 警告日志）；已声明行
  可不重声明重连。服务端强制：关掉的 scope 对应入口回
  `403 scope_denied: …`。主人覆盖开关：
  `PUT /api/muse/muses/{muse_id}/scopes {delegate_out:false}`（部分
  更新，持久化 `scope_overrides`，优先于 hello 声明，registry 行
  `scopes` 为生效值）。
- 显式共享与审计：`POST /api/muse/sessions/{sid}/share
  {shared:false}` 撤销显式共享（relay 立即不可达回
  `403 share_revoked`，主人 Chat 不受影响；`shared:true` 恢复）。
  共享授予/撤销、通道首次注册（`channel.shared`）、scope 变更
  记入审计（持久化保留最近 500 条，`GET /api/muse/audit`，
  事件流 `muse.audit` 同步推送）。

## Headless 账号与 Noise 后端（0.153.0，默认关）

账号 = 一份从已登录浏览器导出的会话凭据（cookies/token），供 daemon 的
Noise worker 直连 side chat（`clients/muse-link/headless/`）。两级开关
都默认关：全局 `headless_enabled`（`PATCH /api/muse/headless/settings`）
与每账号 `headless_enabled`，都打开 daemon 才拿得到凭据。

| 操作 | HTTP | 说明 |
|---|---|---|
| 列表 | `GET /api/muse/accounts` | 脱敏行（指纹/cookie 数/域名/probe），永不回显凭据 |
| 导入 | `POST /api/muse/accounts {credential,name?,muse_id?,id?,source?,headless_enabled?}` | 写校验同 chat.*；ingress 字段白名单仅 `hatch.metaaivm.com`，cookie 域名限 metaaivm/muse.ai/meta.ai 等 |
| 详情 | `GET /api/muse/accounts/{id}` | 脱敏行 |
| 修改 | `PATCH /api/muse/accounts/{id}` | name/muse_id/enabled/headless_enabled/credential（整体轮换） |
| 删除 | `DELETE /api/muse/accounts/{id}` | 连同加密凭据删除 |
| Probe | `POST /api/muse/accounts/{id}/probe` | 只读：过期判定 + ingress 可达性（`expired/network_blocked/reachable`）；不声称登录态已验证，那需 worker 实测 |
| 设置 | `GET/PATCH /api/muse/headless/settings` | `headless_enabled`、`browser_login_enabled`，均默认 false |
| daemon 取凭据 | `GET /api/muse/link/accounts/{id}` | link token + `X-Muse-Id` 且账号绑定该 Muse、两级开关开；审计 `account.credential_fetched` |
| 同步 side chat | `POST /api/muse/accounts/{id}/sync` | 两级开关开时 worker `list` 拉远端 side chat 列表，按 `remote_chat_id` upsert 本地会话行（远端标题胜出）并导入新/变更会话历史（单次上限 20 个、其余下轮续）；回 `{created,updated,history_imported,history_deferred,items}`；审计 `account.synced` |
| 新建账号会话 | `POST /api/muse/sessions {mode:"account",account_id,title?}` | 本地行 + 预分配 remote uuid，远端 side chat 由首发创建；响应带 `mode/account_id/remote_chat_id` |

### 账号侧边栏（mode=account）

每个 headless 账号在侧边栏是一个独立 `chat_hosts` 组：行
`id="muse-account:<account_id>"`、`icon="muse"`、带 `account_id`，
其 `chat_sessions` 为该账号的 side chat（每行带
`mode:"account"`、`account_id`、`remote_chat_id`），与 daemon Muse
的组互不混排。账号会话行持久化 `account_id/remote_chat_id/mode`
（state.json），账号删除后行保留成组（offline，发送结算为可见错误）。

同步：手动 `POST .../sync` 立即执行；后台同步由侧边栏/会话列表读
驱动、每账号节流 60s（配置 `account_sync_interval_s`），仅两级
headless 开关都开时跑。打开账号会话（history 接口 / events 流）增量
导入远端 history 进消息 store（每会话节流 60s，配置
`account_history_sync_interval_s`），按 remote message id 去重、
与本地已结算的同文消息合并链接，不重复。

发送：账号会话不走 daemon，服务端直接 spawn headless worker
（`type:"send"`，凭据仅经 stdin、ingress 白名单
`hatch.metaaivm.com`、经 `headless_proxy`/7890），`delta/done/error`
进同一 publish/pending 结算；取消杀 worker（远端可能仍完成，之后
history 同步以远端为准）。同会话串行、全局并发上限 4（配置
`headless_max_workers`）。重启后未发出的账号 prompt 自动续发，
已发出未结算的不重发（结算为中断错误，靠 history 同步确认）。
附件与会话文件无 worker 路径，caps 关闭、入口明确拒绝。

存储：插件 data dir 下 `accounts.json`（Fernet 密文）+ `accounts.key`，
均 0600，已 gitignore；凭据文件绝不入库。创建/更新/删除/probe/设置/
取凭据/浏览器登录全记审计（`GET /api/muse/audit`，不含凭据材料）。

Web：设置 → 插件 → Muse 齿轮页（列表/导入/删除/probe/开关/浏览器登录）。
iOS：设置 →「Muse 账号」（列表/probe/删除/开关 + WKWebView 登录导出
bridge：用户亲自登录，cookie 含 httpOnly 与 storage 经 bridge 直达
服务器加密存储，不落本机）。

### 可选服务器浏览器登录（默认关）

`browser_login_enabled` 打开后，owner 可在 Web/iOS 设置里启动一个
**一次性登录容器**（headful Chromium + Xvfb + x11vnc +
websockify/noVNC，镜像 `plugins/muse/browser-login/`），经宿主机
7890 代理（`host.docker.internal:7890`，配置
`browser_login_proxy` 可改）出网，内嵌画面里亲自登录 Muse。点导出后
经 CDP 把 cookie+storage 导入加密账号库，**容器随即销毁**
（`docker rm -f` + `--rm`、无 volume、profile 在 tmpfs、只读 rootfs），
profile 不持久化；下个账号启动全新容器。停止/超时（15 分钟）/离开
设置页同样销毁。门禁三层：开关默认关、owner 登录、来源 IP 必须在
tailnet（100.64.0.0/10 或 loopback，配置 `browser_login_allowlist`
可加可信反代网段；不信任转发头）；noVNC/CDP 端口只发布宿主机
127.0.0.1 并由插件反代。资源：仅会话期间占一个限额容器，闲置零占用。
部署需 robo 有 docker/podman 并预先构建镜像
`docker build -t tmuxweb-muse-login plugins/muse/browser-login`
（配置 `browser_login_image`/`browser_login_runtime` 可改）；缺
runtime/镜像在设置页按名报告（`browser_login.missing`），不自动
安装/构建。密码只进 Muse 登录页，服务器不存密码。

### Headless 登录（identifier + 验证码，无浏览器画面）

设置页可直接用手机号/邮箱 + 一次性验证码登录：服务端 spawn
`clients/muse-link/headless/login-worker.mjs`（vendored Playwright
core，干净 Chromium profile，经 `_headless_proxy` 即账号发送同一
7890 路由出网）驱动 muse.ai 登录流，客户端只被问验证码。API：
`POST /api/muse/headless-login/start {name,identifier,account_id?,muse_id?}`
→ 201 会话；`GET /api/muse/headless-login/{id}`（别名 `.../status`）
轮询 `state: starting→need_otp→verifying→done|error|cancelled`
（错码回 `need_otp` 且 `attempt`+1，最多 3 次）；`POST .../{id}/otp
{code}`；`POST .../{id}/cancel`。成功导出会话（含 nodeId，gateway
域名限 `*.metaaivm.com`）加密入账号库：新账号
`source="headless_login"` 且默认开 per-account headless（全局开关
仍管），带 `account_id` 则原地 patch 换凭据（重登录）。同时只跑一个
登录，新 start 顶替旧的。identifier/验证码只经请求体进 worker
stdin：不进 argv/日志/审计/落盘/响应，审计只有
`headless_login.started/completed/failed/cancelled`（id/状态）。
门禁同凭据导入（owner + chat 写校验，无 tailnet/设置开关）。
Chromium 查找：配置 `headless_login_chrome_path` > env
`MUSE_HEADLESS_CHROME_PATH`/`CHROME_PATH` > Playwright 缓存
（`~/.cache/ms-playwright/chromium-*/…`，新版优先）> 系统 Chrome；
找不到 start 回 501 按名报告。部署前提：vendor 目录 `npm ci`
（playwright-core 已 pin）+ 宿主机有 Playwright Chromium 缓存或
系统 Chrome。配置 `headless_login_worker`/`headless_login_timeout_ms`
可覆盖 worker 命令与总超时（默认 300s，含等验证码）。

### 已知 live 阻塞

live 实证已通过（2026-12-26，robo + 宿主机 7890 代理）：status
connected、create side chat ack、chat.history 事件
`message.user` 原文 + `message.assistant` 回复，全程 5.6s；回复捕获
走 chat.history 轮询已验证。沙箱直连仍 egress 403、robo 无 IPv6，
必须经 7890 代理。Noise core 尚未 vendor（见
`clients/muse-link/headless/vendor/README.md`），未 vendor 时 worker
pre-send 失败、daemon 回退 hook，不丢消息。
