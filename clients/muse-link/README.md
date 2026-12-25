# muse-link — Muse 常驻 daemon

把 TmuxWeb 服务端的 prompt 实时桥接到本机 Muse：daemon 常驻一条
WebSocket 长连接，收到 prompt 落文件到 `inbox/`，Muse hook 被唤醒后
处理并把流式输出/最终结果写回 `outbox/`，daemon 再回传服务端。

纯 Python 标准库实现（沙箱无 `websockets` 库）：手写 WS 握手、帧编解码、
ping/pong、分片重组；经 `HTTPS_PROXY` 的 HTTP CONNECT 隧道连 `wss://`。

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
| `hello` | `agent`, `version: 1`, `muse_id`, `name`, `capabilities: ["chat", "relay"]` |
| `ack` | `id` |
| `state` | `session`, `running`, `label` |
| `delta` | `session`, `id`, `text`（增量） |
| `done` | `session`, `id`, `text`（全文） |
| `error` | `session`, `id`, `error` |
| `ping` | —（20s 心跳） |

server → daemon：`hello_ok{queued}`、`prompt{session,id,text,source,caller}`、`pong`。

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

### 每 Muse 独立 token / id

- **token**：每个 Muse 用服务端为其单独签发的 token
  （`MUSE_LINK_TOKEN` 或 `~/.muse-link-token`）。不要多个 Muse
  共用一个 token——共用就无法单独吊销/轮换某一个，也分不清连接
  归属。轮换 token 时保持 `muse_id` 不变，历史与排队 prompt
  才能延续到新连接。
- **id**：`MUSE_LINK_ID` 优先；未设时读 `~/.muse-link-id`；
  文件不存在/为空时生成 uuid4 并以 0600 持久化到该文件，
  之后重启复用同一 id。删掉该文件等于换一个新身份注册，
  旧 id 名下的会话历史不会自动迁移——备份/迁移机器时把
  `~/.muse-link-id` 一起带走，或显式设 `MUSE_LINK_ID`。
- **同机多 Muse**：除 token/id 外，`MUSE_LINK_HOME` 也必须
  各自独立（文件桥、daemon.lock、日志都在里面）；token 若走
  文件路径 `~/.muse-link-token`，同 HOME 下会撞车，这种情况
  改用 `MUSE_LINK_TOKEN` 环境变量分别注入。一个 `muse_id`
  部署上只跑一个 daemon。

```bash
# Muse A（默认：name=巨妍，id 读/生成 ~/.muse-link-id）
MUSE_LINK_TOKEN=<token-A> ./run.sh start

# Muse B（同机第二实例：id/name/home/token 全独立）
MUSE_LINK_ID=muse-b MUSE_LINK_NAME=<展示名> \
MUSE_LINK_HOME=~/workspace/muse-link-b \
MUSE_LINK_TOKEN=<token-B> ./run.sh start
```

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
  `{id, session, text, source, caller, received_at}`。只读，不要改。
- `outbox/<id>.delta` — 流式输出：**追加**写。daemon 每 0.2s 轮询，
  把新增字节作为 `delta` 帧转发（UTF-8 安全，半个多字节字符不会被拆坏）。
- `outbox/<id>.done` — 最终全文。**必须原子写**（先写临时文件再 rename），
  daemon 读到即发 `done` + `state running=false` 并清理
  inbox/delta/done/error 全部文件。`.done` 为空时用 `.delta` 全文兜底。
- `outbox/<id>.error` — 错误信息，同样原子写；daemon 发 `error` 帧收尾。

注意：

- `id` 含路径不安全字符时文件名会被消毒（`[^A-Za-z0-9._-]` → `_`），
  agent 应以 inbox 文件名为准推导 outbox 文件名（同 stem）。
- daemon 重启后会从残留 `inbox/*.json` 恢复未完成 job 并重发 state；
  `.delta` 会从头重发一遍，服务端应按 `id` 幂等处理 delta/done。
- 同一 `id` 重复 prompt 只重发 `ack`+`state`，不覆盖已在处理的文件。

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `MUSE_LINK_URL` | `wss://tmux.122990.xyz/api/muse/link` | 服务端 WS 地址 |
| `MUSE_LINK_TOKEN` | 读 `~/.muse-link-token` | 鉴权 token，绝不打印/落日志 |
| `MUSE_LINK_HOME` | `~/workspace/muse-link` | 文件桥 + 日志 + pid/lock 目录 |
| `MUSE_LINK_AGENT` | `muse` | hello 里的 agent 名 |
| `MUSE_LINK_ID` | 读/生成 `~/.muse-link-id` | 本 Muse 的注册 id（见「多 Muse 注册」） |
| `MUSE_LINK_NAME` | `巨妍` | hello 里的展示名，仅展示、不作路由键 |
| `HTTPS_PROXY`/`HTTP_PROXY`/`NO_PROXY` | — | CONNECT 隧道代理；run.sh 在缺失时 source 平台 egress profile 兜底（代理 URL 可能含凭据，只从环境/profile 运行时取，绝不进仓库/日志） |
| `MUSE_LINK_PROVIDER`/`MUSE_LINK_MODEL`/`MUSE_LINK_EFFORT` | — | 只读 model 标签（hello.model），Chat 模型 chip 展示；未设不显示 |

## 运行

```bash
# token 二选一：环境变量，或写入 ~/.muse-link-token（chmod 600）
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
  hello 4401）。`MUSE_LINK_TOKEN` 环境变量仅用于同机多 Muse 注入。
  轮换：服务端换新 token → 覆写 `~/.muse-link-token` →
  `./run.sh restart`，`muse_id` 不变，历史与排队 prompt 延续。

## Hook 接入（唤醒 Muse）

`hook.sh` 是 Muse hook detector 模板（兼 daemon 自愈，见「运行」）：
`inbox/` 出现未唤醒过的新文件时
`wake`（payload 含 `ids` 与文件路径），否则 `silent`；已唤醒 id 集存在
hook state 里防重复唤醒，job 完成文件被清理后 id 自动从集合剔除（同 id
复用可再次唤醒）。注册为 hook 时脚本路径指向本文件即可，轮询间隔按
hook 配置；`MUSE_LINK_HOME` 需与 daemon 一致。

## 自测

```bash
python3 -m unittest discover -s clients/muse-link/tests -v
```

覆盖：帧编解码（掩码/长度分档 125·126·65535·65536/逐字节增量喂入）、
分片+交错 ping、多 Muse 注册（env id 优先、id 生成持久化与重启复用、
空文件重生成、不可写时临时 id 兜底、hello 帧形状、name/capabilities
默认值），以及完整文件桥集成（本地假服务端验 hello 注册字段 → 发
prompt → 验 ack/state/inbox 落盘 → 写 delta 两段 → 原子 done → 验
回传帧与清理，含 error 路径与 token 不落日志）。
