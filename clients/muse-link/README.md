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
| `hello` | `agent`, `version: 1` |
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
| `HTTPS_PROXY`/`HTTP_PROXY`/`NO_PROXY` | — | CONNECT 隧道代理 |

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

## Hook 接入（唤醒 Muse）

`hook.sh` 是 Muse hook detector 模板：`inbox/` 出现未唤醒过的新文件时
`wake`（payload 含 `ids` 与文件路径），否则 `silent`；已唤醒 id 集存在
hook state 里防重复唤醒，job 完成文件被清理后 id 自动从集合剔除（同 id
复用可再次唤醒）。注册为 hook 时脚本路径指向本文件即可，轮询间隔按
hook 配置；`MUSE_LINK_HOME` 需与 daemon 一致。

## 自测

```bash
python3 -m unittest discover -s clients/muse-link/tests -v
```

覆盖：帧编解码（掩码/长度分档 125·126·65535·65536/逐字节增量喂入）、
分片+交错 ping、以及完整文件桥集成（本地假服务端发 prompt → 验
ack/state/inbox 落盘 → 写 delta 两段 → 原子 done → 验回传帧与清理，
含 error 路径与 token 不落日志）。
