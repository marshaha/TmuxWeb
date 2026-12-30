# muse-link — Muse 常驻 daemon

把 TmuxWeb 服务端的 prompt 实时桥接到本机 Muse：daemon 常驻一条
WebSocket 长连接，收到 prompt 落文件到 `inbox/`，Muse hook 被唤醒后
处理并把流式输出/最终结果写回 `outbox/`，daemon 再回传服务端。

纯 Python 标准库实现（沙箱无 `websockets` 库）：手写 WS 握手、帧编解码、
ping/pong、分片重组；经 `HTTPS_PROXY` 的 HTTP CONNECT 隧道连 `wss://`。
附件（双向，见「附件」）走同一条代理路径的普通 HTTP GET/PUT 传输，
不进 WS 帧。会话文件（见「会话文件」）则走 WS 帧本身
（`file.op`/`file.chunk`/`file.result`）。

## 架构

```
TmuxWeb server ──wss──▶ daemon.py ──▶ inbox/<id>.json ──hook wake──▶ Muse
     ▲                      │                                          │
     └──── delta/done ──────┴◀── outbox/<id>.delta/.done/.error ◀─────┘
```

## 契约帧（JSON，`type` 判别）

daemon → server：

| type | 字段 |
|---|---|
| `hello` | `agent`, `version: 1`, `muse_id`, `name`, `capabilities: ["chat", "relay"]`, `channels: [{channel_id, kind, title}]`（无通道时 `[]`） |
| `ack` | `id`（通道 job 另带 `channel_id`，下同） |
| `state` | `session`, `running`, `label` |
| `delta` | `session`, `id`, `text`（增量） |
| `done` | `session`, `id`, `text`（全文）[, `attachments: [{id, name, mime, size, sha256}]`] |
| `error` | `session`, `id`, `error` |
| `channels` | `channels: [{channel_id, kind, title}]`（仅 active；注册表热加载/池领取后推送，pooled 永不出现） |
| `channel.created` | `request_id`, `channel_id`, `title` |
| `channel.error` | `request_id`, `error` |
| `message` | `channel_id`, `session`（可为 `null`）, `id`, `text`[, `attachments: [{id, name, mime, size, sha256}]`]（agent 主动发送，见「旁聊通道」） |
| `file.result` | `request_id`, `ok`, `data`[, `error: {code, message}`]（`file.op` 的应答，见「会话文件」） |
| `file.chunk` | `request_id`, `offset`, `data`（base64；download 数据块，在其 `file.result` 之前发） |
| `ping` | —（20s 心跳） |

server → daemon：`hello_ok{queued}`、
`prompt{session,id,text,source,caller[,channel_id][,attachments:[{id,name,mime,size,sha256}]]}`、
`cancel{id}`、`channel.create{request_id,title}`、
`file.op{request_id,session,op,path[,channel_id][,name][,recursive][,hidden][,size][,sha256]}`、
`file.chunk{request_id,offset,data}`（upload 数据块）、`pong`。
主聊 job 的回程帧不带 `channel_id`（旧帧形状不变）；通道 job 带。
无附件时 `done`/`message`/inbox 的形状与旧版完全一致（不带
`attachments` 键）。hello 的 `chat_capabilities` 中
`attachments: true`、`files: true`。

连接头带 `X-Muse-Link-Token: <token>`。断线指数退避重连（1s→30s + jitter），
重连 hello 后重发所有未完成 job 的 `state running=true`；70s 无入站帧判定
连接已死并重连。

## 多 Muse 注册

多个 Muse 可以同时连到同一个 TmuxWeb 服务端，各自是一条独立的
daemon 长连接。服务端靠 hello 里的 `muse_id` 区分它们，靠
`capabilities` 决定能把什么活派给谁：

```json
{"type": "hello", "agent": "muse", "version": 1,
 "muse_id": "<稳定 id>", "name": "巨妍",
 "capabilities": ["chat", "relay"]}
```

- `capabilities: ["chat", "relay"]` — `chat` 表示可接收聊天 prompt，
  `relay` 表示可作为 agent 间委派/中继的目标。服务端只应把对应类型
  的工作路由给声明了该能力的 Muse。
- `name` 只是展示名（`MUSE_LINK_NAME`，默认 `巨妍`），可以重名；
  路由与历史归属一律以 `muse_id` 为准，不要拿 name 当身份。

### 管理虚拟 Muse 的直连密钥

账号模式在服务器登录，无需安装 daemon。虚拟会话使用以下步骤。

1. 宿主打开「设置 → 插件与机器人 → Muse → Muse 直连」，为每台设备填写新部署 ID，例如 `mars`。可绑定一个未设置 Webhook 的外部机器人。每个机器人只能绑定一台设备。已有旧部署须使用新 ID，旧 ID 的历史不会自动合并。
2. 点击「添加并签发」，复制仅展示一次的密钥。服务器保存摘要。进入目标机器更新后的 `clients/muse-link` 目录，运行下列命令。将示例域名和部署 ID 换成实际值，并为自动启动环境保留这两个非机密变量。

```bash
unset MUSE_LINK_TOKEN
export MUSE_LINK_ID=mars
export MUSE_LINK_URL=wss://your-server.example/api/muse/link
python3 daemon.py --install-token
./run.sh restart
```

3. 在终端隐藏输入提示中粘贴密钥。安装会原子替换当前用户的 `~/.muse-link-token`，权限为 0600。同机多部署使用各自的系统用户和 HOME。刷新直连列表确认在线。轮换会断开旧连接，保持相同 ID 重新安装新密钥。撤销会解除绑定，待答请求回到信箱。重新签发时再次选择目标机器人。

**消息路由**　启用 `delegate` 且声明 `relay` 的在线连接直接接收外部机器人请求、任务和文件通知。每条请求先持久化，使用稳定的 `mail-<id>`，附带 `needs_reply` 与 `request_id`。有答复要求时，`done` 回填原请求。普通通知也需以 `done` 完成，不会把内容再次投递给发起方。执行有副作用的操作时请按投递 ID 去重。

无 `chat_id` 的消息交给默认虚拟会话。指定旁聊时只匹配已登记且唯一的 active 通道，无法匹配时留在对应旁聊的信箱。已有聊天无需等待通道池。只有创建新的旁聊仍可能等待预创建通道。离线期间照常长轮询。重连补发绑定后新建、尚未被领取的请求，已通过直连派发的在途请求沿用原 ID。旧环境变量仅适用于旧版密钥。无需开放其他端口。

### chat.* 协议面（服务端）

服务端对上层（Web/iOS/其他 agent）暴露以 `muse_id` 寻址的
chat 协议面；daemon 不直接实现这些方法，只承接最终落到自己
连接上的 prompt 帧：

| 方法 | 语义 |
|---|---|
| `chat.create` | 在指定 `muse_id` 下新建会话，返回 session id |
| `chat.list` | 列指定 Muse 的会话（可按 Muse 过滤/汇总全部在线 Muse） |
| `chat.history` | 读某 session 的历史消息 |
| `chat.send` | 向某 session 发一条消息；服务端转成 `prompt{session,id,text,source,caller}` 下发给该 `muse_id` 的 daemon，离线则排队、hello 后按序补发 |

daemon 侧回程不变：`ack` → `state running=true` → `delta`（增量）
→ `done`/`error` + `state running=false`，服务端据此更新
`chat.history` 并把流式输出推给发起方。也就是说，多 Muse
只是把「prompt 发给哪条连接」变成按 `muse_id` 路由，文件桥
协议（inbox/outbox）每个 Muse 各一份、互不干扰。

## 文件桥协议（Muse / agent 侧）

目录 `MUSE_LINK_HOME`（默认 `~/workspace/muse-link`）：

- `inbox/<id>.json` — daemon 原子写入的 prompt：
  `{id, session, text, source, caller, received_at}`；带附件时另有
  `attachments: [{name, mime, size, sha256, path}]`（`path` 为绝对
  路径，见「附件」）。只读，不要改。
- `outbox/<id>.delta` — 流式输出：**追加**写。daemon 每 0.2s 轮询，
  把新增字节作为 `delta` 帧转发（UTF-8 安全，半个多字节字符不会被拆坏）。
- `outbox/<id>.done` — 最终全文。**必须原子写**（先写临时文件再 rename），
  daemon 读到即发 `done` + `state running=false` 并清理
  inbox/delta/done/error 全部文件。`.done` 为空时用 `.delta` 全文兜底。
  要回传附件时写 JSON 信封 `{text, attachments: [路径, ...]}`
  （见「附件」）；不带 `attachments` 键的 JSON 仍按纯文本原文发送。
- `outbox/<id>.error` — 错误信息，同样原子写；daemon 发 `error` 帧收尾。
- `sessions/<sid>/files/`、`channels/<cid>/files/` — 会话文件根
  （见「会话文件」），agent 把产物放这里供用户在 TmuxWeb 浏览/下载。

注意：

- `id` 含路径不安全字符时文件名会被消毒（`[^A-Za-z0-9._-]` → `_`），
  agent 应以 inbox 文件名为准推导 outbox 文件名（同 stem）。
- daemon 重启后会从残留 `inbox/*.json` 恢复未完成 job 并重发 state；
  `.delta` 会从头重发一遍，服务端应按 `id` 幂等处理 delta/done。
- 同一 `id` 重复 prompt 只重发 `ack`+`state`，不覆盖已在处理的文件。

## 附件（双向）

限制（双向一致）：每条消息最多 **8** 个附件，单个最多 **32MiB**。
附件本体走普通 HTTP（不进 WS 帧），与 WS 连接走**同一条代理路径**
（`HTTPS_PROXY`/`HTTP_PROXY`/`NO_PROXY` 的判定与 WS 完全相同，
urllib `ProxyHandler` 实现），请求头带 `X-Muse-Link-Token`。
HTTP 基址由 WS URL 推导：`ws→http`、`wss→https`，路径去掉
`/api/muse/link/ws` 后缀（旧默认 URL 的 `/api/muse/link` 同样剥掉，
前缀保留）。单次传输超时 60s，失败重试 1 次。

### 入站（用户 → agent）

`prompt` 帧可带 `attachments: [{id, name, mime, size, sha256}]`。
daemon 逐个拉取
`GET {http_base}/api/muse/link/attachments/{session}/{id}`，
校验 `size` 与 `sha256` 后落盘，再写 inbox（顺序保证 hook 醒来时
文件已就绪）：

- 主聊/虚拟通道：`attachments/<job_id>/<文件名>`（daemon home 下）；
  通道 job：`channels/<cid>/attachments/<job_id>/<文件名>`。
- 文件名消毒：只取 basename（`/` 与 `\` 都算分隔符），拒绝
  `..`/`.`/空名与控制字符；重名自动加序号（`a.txt`、`a-1.txt`、…），
  也不覆盖同 job id 旧附件。
- inbox record 另带
  `attachments: [{name, mime, size, sha256, path}]`，`name` 是消毒/
  去重后的最终文件名，`path` 是绝对路径。与普通 pane session
  （upload_files + 消息首行）一致，落盘绝对路径同时写进 prompt
  正文首行 `user uploaded file “<path>”`（每文件一行），AI 在
  会话里直接看到路径，不依赖 hook 措辞。
- **fail-closed**：超限（>8 个、单个 >32MiB）、元数据不合法、下载
  失败（重试 1 次后）、size/sha256 校验不符，任一发生都回 `error`
  帧拒绝整个 job（错误信息写明哪个附件、什么原因），**不写 inbox、
  不建 job**，本次已落盘的附件一并删除。无附件 prompt 形状不变。
- 附件文件在 job 完成后**保留**在原地（daemon 不自动清理），
  需要时由 agent/运维自行删除。

### 出站（agent → 用户）

回复带附件时，`outbox/<id>.done` 写 JSON 信封（仍须原子写）：

```json
{"text": "好了，图在附件里",
 "attachments": ["/abs/path/chart.png", "note.txt"]}
```

- `attachments` 是本地路径数组：绝对路径直接用；相对路径先按
  通道目录（通道 job 的 `channels/<cid>/`）找，再按 daemon home
  找，哪个存在用哪个（主聊只按 home）。
- daemon 逐个读文件，生成 `aid`（uuid4），
  `PUT {http_base}/api/muse/link/attachments/{session}/{aid}?name=<urlencoded basename>`
  原始 body 上传；`done` 帧带
  `attachments: [{id, name, mime, size, sha256}]`（`mime` 本地按
  扩展名 guess，服务端返回的 meta 字段优先合并）。
- 单个文件失败不拖垮回复：超限（第 9 个起、单个 >32MiB）、不存在、
  不是文件、上传失败（重试 1 次后）的文件被跳过，并在回复文本
  **末尾**追加一行明确说明，如
  `[附件发送失败：missing.txt（文件不存在或不可读）]`。全部失败时
  `done` 仍发送（文本含失败说明，不带 `attachments` 键）。
- 主动发送同样支持：`channels/<cid>/outbox/send/<msg>.json` 写
  `{session, id?, text, attachments: [路径, ...]}`，daemon 先上传
  再发带 meta 的 `message` 帧；相对路径规则同上。带附件的 send
  **必须带 `session`**（上传 URL 需要它）；缺失时附件跳过并在文本
  末尾注明，消息本身仍发送。附件-only 的 send（无 `text`）也允许。

### Hook 指令（必须告知 agent）

注册 hook / 写 agent 指令时必须包含附件约定，否则 agent 不会去读
文件、也不会回传文件：

> inbox JSON 若带 `attachments`，逐个打开其中 `path` 指向的本地
> 文件再回答——**不要只看文件名猜内容**；图片用读图工具看，
> 文本/文档用读文件工具读。回复需要给用户文件时，把文件路径写进
> `outbox/<id>.done` 的 JSON 信封 `attachments` 数组（或主动发送
> JSON 的 `attachments`），daemon 会上传并附到消息上。

## 会话文件（files）

每个会话一个文件根，用户在 TmuxWeb 里浏览/下载/上传/改名/删除，
agent 把产物放进去即可被用户取走（与附件的区别：附件随消息走，
文件根是会话级常驻目录）。hello 的 `chat_capabilities.files: true`。

### 文件根

- 帧带 `channel_id`（绑定通道会话）→ `channels/<cid>/files/`；
  未知或 pooled 通道 **fail-closed** 回 `forbidden`，绝不回落虚拟根，
  也不为未知通道建目录。
- 帧不带 `channel_id`（虚拟/主聊会话）→
  `sessions/<sid>/files/`，`<sid>` 是 session id 经 `safe_stem`
  消毒（`[^A-Za-z0-9._-]` → `_`，再剥掉开头的 `.`）后的结果，
  均相对 daemon home。
- 根不存在时 daemon 逐级创建（新建组件权限 0700）；根路径任一组件
  是符号链接则拒绝（`forbidden`），jail 不会锚到 home 之外。
  同一 session id 的通道根与虚拟根互不相通。

### 帧契约

server → daemon：

- `file.op{request_id, session, channel_id?, op, path, name?,
  recursive?, hidden?, size?, sha256?}`，`op` ∈
  `list|stat|rename|delete|mkdir|download|upload_begin|
  upload_commit|upload_abort`，`path` 是根内相对路径（根为 `""`）。
- `file.chunk{request_id, offset, data}` — upload 数据块，
  `data` 为 base64。

daemon → server：每个 `file.op` 恰回一帧
`file.result{request_id, ok, data[, error: {code, message}]}`；
`code` ∈ `not_found|forbidden|conflict|too_large|invalid|io`。
download 先发若干 `file.chunk{request_id, offset, data}`（每块
256KiB 原始字节，base64 后约 341KiB，远低于帧上限），再发
`file.result`。upload 的 chunk 成功**不回帧**（结果帧属于
begin/commit/abort）；chunk 出错（offset 乱序/越界、base64 不合法）
回 `file.result ok=false, code=invalid` 并 abort 该上传、删临时文件。
大文件传输在主循环同步进行（与附件一致），期间其他帧排队。

各 op 的 `data`：

| op | data / 语义 |
|---|---|
| `list` | `{path, parent（相对路径，根为 null）, entries: [{name, path（相对）, type: dir\|file\|link, size, mtime（秒，float）, mode（八进制字符串如 "0644"）}], truncated}`。目录优先、名称排序（链接到根内目录的条目随目录排序，`type` 仍为 `link`）；上限 2000 条，超出 `truncated: true`；`hidden: true` 才显示点文件（默认隐藏） |
| `stat` | `{name, path, type, size, mtime, mode, exists}`。不存在仍 `ok` 且 `exists: false`（`type: null, size: 0, mtime: 0.0, mode: "0000"`）；符号链接 `type: link`（lstat 口径） |
| `rename` | `{path, name}`。同目录改名（`name` 为单个文件名），不覆盖已有文件（冲突 `conflict`）；改成同名是无操作成功；根目录不可改名（`forbidden`） |
| `delete` | `{deleted: [path], failed: [{path, error（消息字符串）, code}]}`。单个 path（服务端逐个发 op 再汇总）；文件系统层失败（不存在 `not_found`、非空目录未带 `recursive` 时 `conflict`、逃逸链接 `forbidden`）进 `failed[]` 且 `ok: true`，路径穿越/根目录/未知通道才是顶层 error。根目录不可删除 |
| `mkdir` | `{path, name}`。帧形 `mkdir{path: 父目录, name: 新目录名}`（服务端拆分其 API 路径）；不带 `name` 时 `path` 即目标全相对路径，两种都接受。父目录不存在逐级创建（0700）；已存在 `conflict` |
| `download` | 先 chunk 后 `{size, sha256, name, mime}`。文件 >32MiB 回 `too_large` 且不发任何 chunk；目录/非普通文件 `invalid` |
| `upload_begin` | `{path, size}`。`path` 为目标相对路径，`size` ≤32MiB（超限 `too_large`）；**父目录不存在自动创建**（0700，同 mkdir）；目标是已存在目录 `conflict`；同 `request_id` 重复 begin 替换（abort）旧上传 |
| `upload_commit` | `{path, name, size, sha256}`。校验已收字节数与帧带 `sha256`（begin 时声明的 sha256 若有也须一致）后，把隐藏临时文件（目标目录内 `.muse-upload-*.tmp`，0600）fsync 并原子 rename 到位；**覆盖同名文件允许**。校验失败 abort 并删临时文件，原文件原样保留 |
| `upload_abort` | `{path}`。清理临时文件；无进行中上传时也 `ok`（幂等） |

upload 的 `request_id` 贯穿 begin→chunk→commit/abort 全程；
chunk 必须按 offset 严格顺序到达。commit/abort 不复查
`path`/`session`（事务已在 begin 时授权），但帧若带 `channel_id`
仍须是已知 active 通道且与 begin 的根一致。连接断开或 30 分钟无
chunk 的上传被 abort（临时文件删除、目标不动），服务端重试需重新
begin。上传落盘文件权限 0600（覆盖已有文件时权限随之变为 0600）。

### 路径 jail

- 拒绝绝对路径与 `..` 段（`forbidden`）；拒绝空段（`a//b`、
  尾随 `/`）、`.` 段与控制字符（`invalid`）。根就是 `""`。
- realpath 解析后必须在根内：任一中间或最终组件是符号链接且指向
  根外 → `forbidden`。逃逸链接可在 `list` 中显示为 `link` 条目，
  但 `stat`/`download`/`rename`/`delete`/`mkdir`/`upload` 经它
  一律拒绝；**删除逃逸链接本身也拒绝**（保守选择，进
  `delete` 的 `failed[]`），递归删除含逃逸链接的目录树整体拒绝、
  什么都不删。根内链接正常跟随：download 读目标、delete 只删
  链接本身、upload 覆盖链接本身（不写穿到目标）。
- 限制汇总：单文件双向 ≤32MiB、list ≤2000 条、download chunk
  256KiB。没有总量配额，根内文件由 agent/用户自行清理。

### Hook 指令（必须告知 agent）

注册 hook / 写 agent 指令时必须包含文件根约定，否则 agent 不知道
把产物放哪、用户也无从下载：

> 需要给用户留文件（报告、图、数据、构建产物等）时，把文件放进
> 本会话的 files 目录，用户即可在 TmuxWeb 里浏览下载：通道会话是
> `<daemon home>/channels/<channel_id>/files/`，虚拟/主聊会话是
> `<daemon home>/sessions/<sid>/files/`（`<sid>` 为 inbox record
> 的 `session` 经 `[^A-Za-z0-9._-]` → `_`、剥开头 `.` 消毒）。
> 目录不存在就自己建（或等用户首次打开文件页时 daemon 建）。
> 不要在 files 里放指向目录外的符号链接——用户侧所有操作都会被
> jail 拒绝。随消息即时回传的文件仍走附件（done/send JSON 的
> `attachments`），files 目录适合常驻、可反复取用的产物。

## 旁聊通道（side chat）

同一条 daemon 长连接可多路复用主聊（默认通道）与多个旁聊通道。
通道注册表是 daemon home 下的 `channels.json`，由本机控制面与 daemon
（领取写回）共同维护：

```json
{"version": 1, "channels": {
  "chan-1": {"kind": "side_chat", "chat_id": "<本机旁聊 id>",
             "title": "旁聊一", "hook_id": "<hook id>",
             "state": "active", "title_synced": true,
             "created_by_request": "<可选，建通道的 request_id>"},
  "pool-1": {"kind": "side_chat", "chat_id": "<预创建旁聊 id>",
             "title": "<占位标题>", "hook_id": "<hook id>",
             "state": "pooled", "title_synced": true}}}
```

- `state: "pooled"` 是**预创建池**：agent 提前建好旁聊、注册 hook 并
  以 pooled 登记，daemon 在 `channel.create` 到达时直接领取（见下）。
  pooled 通道**不出现在 hello/`channels` 广告里**，prompt 路由到它按
  未知通道 fail-closed。`state` 缺失默认 `active`（旧注册表兼容）；
  `title_synced` 缺失默认 `true`，领取后 daemon 置 `false`，表示
  side chat 本体还没改名到领取标题，等 agent 异步改名后置回 `true`。
- 注册帧仅公布 active 通道的 `{channel_id, kind, title}`。托管直连还会附上
  `route_tag`（本机 `chat_id` 的 SHA-256 十六进制摘要）供服务端精确匹配。
  注册帧不含原始 `chat_id` 或 `hook_id`。通知正文可能包含原任务自带的 ID。
- `channel_id` 须匹配 `[A-Za-z0-9][A-Za-z0-9_-]{0,127}`（它同时是
  目录名）；非法条目忽略并记 warning。文件不存在 = 无通道（旧行为）。
  mtime 变化即热加载，服务端可见列表变化时推 `channels` 帧（pooled
  增减不推）；解析失败保留旧注册表、记 warning、不崩。
- 每通道一套文件桥：`channels/<cid>/{inbox,outbox,sessions}/`
  （daemon 建目录），协议与主聊相同，inbox record 另含 `channel_id`。
  prompt 带已知 active `channel_id` 落该通道 inbox；带未知或 pooled
  `channel_id` **fail-closed**：回
  `error{session,id,channel_id,error:"未知通道"}`，不落任何 inbox、
  不建 job，绝不回落主聊。不带 `channel_id` 即主聊，路径与帧形状
  完全不变。重启恢复扫描主聊 + 各通道 inbox，channel 以目录为准。
- **建通道（预创建池，daemon 秒回）**：服务端发
  `channel.create{request_id,title}`，**创建不依赖任何 chat side 在线
  或被唤醒**——daemon 自己完成，全程不写 `control/inbox`、不唤醒
  chat：
  1. 已有 active 通道 `created_by_request == request_id` → 立即回
     `channel.created`（重试幂等，不重复领取）；
  2. 池里有 pooled 通道 → 原子领取一个：`state`→`active`、
     `title`=请求标题（空则保留占位标题）、
     `created_by_request`=`request_id`、`title_synced`=`false`，
     合并原始 JSON 原子写回 `channels.json`（0600，其他条目全部
     字段保留），先发 `channels` 更新帧、再发 `channel.created`；
     并发多个 create 领取不同通道；
  3. 池空 → 请求持久化排队到
     `control/queue/<request_id 消毒名>.json`
     （`{request_id,title,received_at}`，同 `request_id` 不重复入队），
     **不回 error**；补池落地后 daemon 在 poll 时按 `received_at`
     顺序逐个领取完成（发 `channels`+`channel.created` 后删队列
     文件）。daemon 重启后队列仍在，scan/poll 自动恢复。
- **异步补池（agent 唯一参与点）**：池目标 `MUSE_LINK_POOL_TARGET`
  （默认 3，0=禁用）。pooled 数低于目标持续
  `MUSE_LINK_REPLENISH_DELAY_SECS`（默认 120s，避免领取瞬间唤醒控制
  chat）后，daemon 写补池请求
  `control/inbox/replenish-<epoch>.json`
  （`{type:"replenish",pooled,target,needed,requested_at}`）；有排队
  create 时立即写（紧急）。已有未过期（<15min）的 `replenish-*.json`
  不重复写；过期的先删再写新 id（hook 按文件名 stem 去重，新 id 才能
  再唤醒）。控制面被唤醒后预创建 `needed` 个 side chat、登记 pooled
  通道与 hook、删掉请求文件即可；daemon 不等结果，热加载发现 pooled
  恢复后自动停写。agent 的另一项异步职责是把 `title_synced: false`
  的已领取 side chat 改名为领取标题并置回 `true`。
- **旧控制面路径（兼容）**：预创建池上线前在途的 create 仍可由控制面
  在 `control/outbox/` 原子写 `<request>.done`（`{channel_id,title}`）
  或 `<request>.error`（`{"error": "..."}` 或纯文本）；daemon 转发为
  `channel.created`/`channel.error` 后清理 request+result 文件，
  发送失败不清理、下轮重试。新 create 不再走这条路。
- **主动发送**：agent 把 `{session?, id?, text, attachments?}` 原子写到
  `channels/<cid>/outbox/send/<msg>.json`（`id` 缺省用文件名 stem），
  daemon 转发 `message{channel_id,session,id,text[,attachments]}` 后
  删文件；`attachments` 路径数组先上传（见「附件」，带附件必须带
  `session`，失败在文本末尾注明、消息仍发）。JSON 坏或 `text` 为空
  且无附件则记 warning 并改名 `.bad`（留盘备查、防死循环）。
- **通道 hook**：每个通道注册一个 hook，环境
  `MUSE_LINK_INBOX_DIR=<home>/channels/<cid>/inbox` +
  `MUSE_LINK_CHANNEL_ID=<cid>`（payload 带 `channel_id` 与 inbox 路径）；
  `MUSE_LINK_HOME` 仍是 daemon home（自愈逻辑不变）。每个 hook 必须
  有自己的 hook id/state，否则已唤醒 id 集会互相修剪导致重复唤醒。
  hook prompt 按 `channel-hook-prompt.md` 模板生成：worker 最终汇报
  只能是 `[TmuxWeb 问答同步 job=<id>]` 同步块（用户原文+完整回复），
  delivery 原样贴进对应 side chat，TmuxWeb 每轮问答在 Muse app
  可见；job 标记防重复，同步块不写 inbox/outbox/send 防回环。

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `MUSE_LINK_URL` | `wss://tmux.122990.xyz/api/muse/link` | 服务端 WS 地址 |
| `MUSE_LINK_TOKEN` | 读 `~/.muse-link-token` | 鉴权 token，绝不打印/落日志 |
| `MUSE_LINK_HOME` | `~/workspace/muse-link` | 文件桥 + 日志 + pid/lock 目录 |
| `MUSE_LINK_AGENT` | `muse` | hello 里的 agent 名 |
| `MUSE_LINK_ID` | 读/生成 `~/.muse-link-id` | 本 Muse 的注册 id（见「多 Muse 注册」） |
| `MUSE_LINK_NAME` | `巨妍` | hello 里的展示名，仅展示、不作路由键 |
| `HTTPS_PROXY`/`HTTP_PROXY`/`NO_PROXY` | — | CONNECT 隧道代理，附件 HTTP 传输走同一判定；run.sh 在缺失时 source 平台 egress profile 兜底（代理 URL 可能含凭据，只从环境/profile 运行时取，绝不进仓库/日志） |
| `MUSE_LINK_PROVIDER`/`MUSE_LINK_MODEL`/`MUSE_LINK_EFFORT` | `Muse` / `Muse Spark` / — | 只读 model 标签（hello.model），Chat 模型 chip 展示，无选择器（model_switch=False）；env 可覆盖，provider 与 model 显式设空隐藏 chip。标签是静态声明，运行时模型变更时改默认值或 env |
| `MUSE_LINK_POOL_TARGET` | `3` | 预创建 pooled 通道目标数；`0` 禁用补池请求（池空 create 仍排队） |
| `MUSE_LINK_REPLENISH_DELAY_SECS` | `120` | pooled 低于目标持续多久才写补池请求；有排队 create 时立即写 |

## 运行

```bash
# 先按上面的步骤安装密钥并配置部署 ID 和 WSS 地址
./run.sh start     # 幂等；supervisor 保活，daemon 退出自动拉起
./run.sh status
./run.sh stop
./run.sh restart
```

- 单实例：daemon 持 `daemon.lock` flock，重复启动直接退出报错。
- 日志：`$MUSE_LINK_HOME/daemon.log`，滚动 1MB×3；不含 token、不含 prompt 全文。
- **自启/自愈（0.130.0）**：supervisor+daemon 没有 init，VM 重启后靠
  5s inbox hook 自恢复——`hook.sh` 每轮开头检查 supervisor pidfile，
  死了就幂等 `run.sh start`（后台拉起，不占 hook 预算）；活着只做
  一次 pidfile 读 + `kill -0`。显式 `./run.sh stop` 写下的 `.stop`
  标记会被尊重，hook 不会把故意停掉的 daemon 复活。
- **token 单一来源**：只保留一处——`~/.muse-link-token`（0600）为
  权威副本，daemon 运行时读它；不要再在 shell rc / 环境变量 /
  其他文件里各存一份（双处冗余会在轮换时一处更新一处过期，表现为
  hello 4401）。`MUSE_LINK_TOKEN` 环境变量仅兼容旧版密钥。
  轮换：服务端换新 token → 覆写 `~/.muse-link-token` →
  `./run.sh restart`，`muse_id` 不变，历史与排队 prompt 延续。

## Hook 接入（唤醒 Muse）

`hook.sh` 是 Muse hook detector 模板（兼 daemon 自愈，见「运行」）：
`inbox/` 出现未唤醒过的新文件时
`wake`（payload 含 `ids` 与文件路径），否则 `silent`；已唤醒 id 集存在
hook state 里防重复唤醒。被唤醒的 agent 指令必须包含「附件」一节的
hook 约定：读 inbox `attachments[].path` 的文件（图片用读图工具），
回传文件写 done/send JSON 的 `attachments` 路径数组。
job 完成文件被清理后 id 自动从集合剔除（同 id
复用可再次唤醒）。注册为 hook 时脚本路径指向本文件即可，轮询间隔按
hook 配置；`MUSE_LINK_HOME` 需与 daemon 一致。被唤醒的 agent 指令
还必须包含「会话文件」一节的 hook 约定：产物放本会话 files 目录
（通道 `channels/<cid>/files/`、虚拟 `sessions/<sid>/files/`）
供用户在 TmuxWeb 下载。旁聊通道 hook 另设
`MUSE_LINK_INBOX_DIR`/`MUSE_LINK_CHANNEL_ID`（见「旁聊通道」）；
控制面 hook 设 `MUSE_LINK_INBOX_DIR=<home>/control/inbox`，只会被
`replenish-<epoch>.json` 补池请求（及旧在途 create）唤醒——池空排队的
create 在 `control/queue/`，不唤醒任何 chat，补池后由 daemon 自行
领取完成。

## 自测

```bash
python3 -m pytest clients/muse-link/tests/test_daemon.py -q
# 无 pytest 时：python3 -m unittest discover -s clients/muse-link/tests -v
```

覆盖：附件（http_base 推导、主聊/通道落盘路径与 inbox meta、
sha256/size 不符 fail-closed 不写 inbox 且删已落盘文件、超限拒绝不
下载、文件名消毒与重名序号、下载重试、出站 done/send 上传 meta
组装与服务端 meta 合并、相对路径 home/通道两种解析、失败说明追加
且 done/message 仍发、caps attachments=True/files=True、本地假
HTTP 验 GET/PUT 路径与 token 头、代理路径与 WS 一致）、
帧编解码（掩码/长度分档 125·126·65535·65536/逐字节增量喂入）、
分片+交错 ping、多 Muse 注册（env id 优先、id 生成持久化与重启复用、
空文件重生成、不可写时临时 id 兜底、hello 帧形状、name/capabilities
默认值）、旁聊通道（prompt 路由落通道 inbox 且回程帧带 channel_id、
未知通道 fail-closed 不落主聊、hello/channels 帧不含 chat_id、注册表
热加载与坏文件保留旧表、control 幂等与旧 done/error 转发清理、send/
主动消息转发与坏文件 .bad、scan_existing 恢复通道 job、主聊旧路径
不变、hook.sh 通道 inbox）、预创建池（pooled 不广告、领取写回不丢
chat_id/hook_id 且帧序 channels→created 不写 control/inbox、并发领取
不重、幂等重发不重复领取、池空入队+补池后 poll 按序自动完成、队列
重启恢复、补池去重与过期重写、延迟触发与排队紧急补池、领取不瞬间
唤醒控制面、目标 0 禁用、pooled prompt fail-closed、旧注册表无 state
默认 active、领取发送失败经队列恢复）、会话文件（list/stat/rename/
delete/mkdir 往返与冲突/failed[] 形状、hidden 与 truncated、
download 分片 offset+sha256、upload 分片+commit 覆盖与父目录自动建、
sha 不符保原文件、chunk 乱序/越界 abort 清临时文件、abort 幂等与
过期清理、../ 与绝对路径拒绝、符号链接逃逸拒绝而根内链接可用、
递归删除含逃逸链接整体拒绝、超限 too_large 不发 chunk、通道根与
虚拟根隔离、pooled/未知通道 forbidden、session 消毒、caps
files=True、daemon 帧分发），以及完整文件桥集成（本地假服务端验
hello 注册字段 → 发 prompt → 验 ack/state/inbox 落盘 → 写 delta
两段 → 原子 done → 验回传帧与清理，含 error 路径与 token 不落日志）。

## Headless Noise 后端（0.153.0，默认关）

`MUSE_HEADLESS_ENABLED=1` 后，带 `chat_id` 的 side-chat 通道 prompt
改走 `headless/worker.mjs`（Node，JSON lines）：worker 用账号凭据经
Noise 直连 `hatch.metaaivm.com`（白名单强制），发送前快照
`chat.history`，发送后轮询 history 捕获新 assistant 回复并流式回
delta/done。回退语义是硬契约：**发送前**失败（core 未 vendor、连接/
history/凭据获取失败）回退 hook inbox；**发送后**失败（已 sent、回复
超时）绝不回退，防重复发送，以 error 帧结算。主聊/虚拟会话/带附件
prompt 仍走 hook。取消会杀 worker。

凭据来源（二选一，都不落盘、不进日志）：插件账号库
（`MUSE_HEADLESS_ACCOUNT_ID` 或 channels.json 每通道 `account_id`，
daemon 以 link token 向 `GET /api/muse/link/accounts/{id}` 取，插件侧
两级开关默认关）或本地 0600 文件 `MUSE_HEADLESS_ACCOUNT_FILE`。
`MUSE_HEADLESS_WORKER` 可覆盖 worker 命令，
`MUSE_HEADLESS_TIMEOUT_SECS` 回复捕获超时（默认 600）。

Noise core 尚未 vendor：契约与 vendoring 规则见
`headless/vendor/README.md`。未 vendor 时 worker 回
`pre_send/core_missing`，daemon 回退 hook。live 实证已通过
（2026-12-26，robo + 宿主机 7890 代理）：status connected、create
side chat ack、chat.history `message.user`/`message.assistant`
事件捕获回复，全程 5.6s。直连仍受沙箱 egress 403 / robo 无 IPv6
限制，必须经 7890 代理。
