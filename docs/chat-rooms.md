# 聊天室（chat rooms）

服务端持有名册、消息日志与投递队列；主 bot 只负责编排。成员之间靠服务端推送的
类型化信封互相感知，回复只能走显式的 `room_send`——服务端不扫描 pane 里的标记，
成员不回就是不回，不会自己循环起来。

## 模型

- 成员：pane（`#N` / `%N` / `host~%N` / `child#N`）、外部机器人（`ext:name`）、
  原生对话（`muse:<session>` / `dsh:<session>`）、人类（`human:owner`）。
  加入时存一份 binding 快照（pane pid / session / provider），投递前重验，
  防 `%N` 复用后投错人。
- 状态：`invited` → `joined`（`join_room`，邀请制，不能自邀）；`left` / `removed`
  后需重新邀请。邀请与移出仅 owner（人类 REST 视为 owner）。外部机器人是邀请制
  表面：不能邀请他人、不能建 harness、建房时不能带成员。
- 消息：每房单调 `seq`，`(room, sender, client_msg_id)` 幂等；相同正文 30 秒内
  去重。`room_send` 事务写消息 + 投递行后立即返回 seq。
- 投递：outbox 状态机 `pending/dispatching/submitted/uncertain/failed/skipped`。
  后台 dispatcher 按成员 FIFO 队首投递，与 ask/send 共用 relay 锁；忙碌 defer，
  积压合并成一条 digest 信封；`uncertain`（可能已粘贴）绝不盲重发，重启时
  `dispatching` 也转 `uncertain`。pane 走 transport，`ext:` 走 mailbox 通知
  （`needs_reply=false`），`muse:`/`dsh:` 走插件 submit（运行中 defer），
  人类无投递行。投递记 calls 边 `source=room:<id>`。

## 信封

```
[成员名册 v3: #1 codex[%4](owner), #2 claude[%5], ext:demo[ext:demo](invited)]
[TMUXWEB_ROOM room=room_ab12 name="brainstorm" seq=7 from=#1 codex mentions=#2 claude reply_to=-]
正文……
[回复请用 room_send(room=room_ab12)，无补充不要回复]
```

名册行只在 `roster_version` 变化后第一次投递时附带；join/leave/invite 有
system 消息；`room_members` / `room_read` 是拉取兜底。

## 防循环与成本

房间 `settings`（PATCH 可调）：`hop_limit` 默认 8（agent 链深度，人类发言清零）、
`rate_per_min` 默认 10/成员、`mention_only` 默认关（开启后非 owner 只收被 @ 的）、
`max_members` 默认 32、`agent_streak_limit` 默认 12（连续 agent 消息无人类参与
则暂停 agent 间投递并 system 提示，人类发言恢复；消息仍记录可 `room_read`）。
正文上限 20000。`observer`（只收不发）/ `muted`（不投递）为预留字段。

## 接口

REST（`require_auth`，人类 owner 视角）：`GET/POST /api/rooms`、
`GET/PATCH/DELETE /api/rooms/{id}`（DELETE 为归档）、
`POST /api/rooms/{id}/members`（手动添加，直接 joined）、
`POST /api/rooms/{id}/members/remove`、
`GET/POST /api/rooms/{id}/messages`、
`POST /api/rooms/{id}/create-harness`（建 session 后加成员；
`bot_name` 时建内部 Bot chat）。

MCP（宿主面，`caller` 必填，自报信任模型与 `send_agent` 一致）：
`list_rooms`、`create_room`、`join_room`、`leave_room`、`room_invite`、
`room_members`、`room_send`、`room_read`、`room_create_harness`。
外部机器人面（bot relay）同名工具，身份取凭证 bot 名；host-relay 面不开放。

数据在 `rooms.db`（`TMUX_WEB_ROOMS_DB` 可改路径）。
