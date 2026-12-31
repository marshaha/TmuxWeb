# 客户端契约（五端共享）

从服务端 `main` @ `b5a4d5f`（0.92.5）代码核对，非推测。
字段只列客户端要用的；服务端加字段时客户端必须容忍未知字段。

## 认证

两条路径，客户端优先 token：

1. **API token**（推荐）：请求头 `Authorization: Bearer <token>`
   （或 `X-TmuxWeb-Token`）。token 是服务端 `.env` 的 api_token，
   长期有效，存各平台安全存储。WebSocket 握手带不了 Authorization
   头，先 `POST /api/session`（带 token 头）换一个 7 天 session
   cookie，再用 cookie 连 WS。
2. **密码**：`POST /login`（form 字段 `password`），303 + Set-Cookie
   （httponly、SameSite=strict、7 天）。适合没配 api_token 的部署；
   cookie 过期后需重新输密码，所以只作兜底。

401 = 凭据失效，回到服务器配置页；不要无限重试（登录有速率限制）。

## 请求关联 id

每请求一个 id 贯穿客户端日志与服务端日志：客户端可发
`X-Request-Id`（`[A-Za-z0-9][A-Za-z0-9._-]{7,127}`，如 UUID），
服务端原样透传；不发或格式不合规时服务端生成（16 位 hex）。
每个 HTTP 响应（含 401/404/500 与 WS 握手）都带回
`X-Request-Id` 响应头；服务端日志行带 `[<id>]`，未处理 500 的
`detail` 末尾与响应体 `request_id` 字段也带同一 id。客户端网络
日志应记录响应头里的 id，报障时凭它 grep 服务端日志。

## 核心接口（P0）

| 用途 | 接口 | 说明 |
|---|---|---|
| 版本 | `GET /api/version` | 启动时探活 + 兼容性提示 |
| 主机与 pane 树 | `GET /api/hosts`（`?refresh=1` 强刷） | `{hosts:[{id,name,kind,status,error,panes:[…]}]}`，侧栏数据源 |
| 本机 pane | `GET /api/panes` | `{panes:[…]}` |
| Chat 记录 | `GET /api/panes/{id}/transcript` | 见下长轮询 |
| 发消息 | `POST /api/panes/{id}/input` | `{text, submit}`；`submitted:false,retrying:true` 表示已粘贴、后台重试回车，不要重发 |
| 中断 | `POST /api/panes/{id}/interrupt` | 服务端按 provider 选键（hermes=C-q，其余 Escape） |
| 按键 | `POST /api/panes/{id}/key` | `{key}`，白名单：Escape/Enter/Tab/方向键/C-c 等 + 单字符 |
| 当前菜单 | `GET /api/panes/{id}/prompt?inspect=1` | `{prompt, screen:[…]}` |
| 菜单作答 | `POST /api/panes/{id}/prompt/choose` | `{index\|key, revision}`；revision 必带，409=菜单已变，重新拉取 |
| needs-you | `GET /api/needs-you/inbox`、`GET …/inbox/count` | 默认只列还开着的；`count` 是铃铛数字 |
| 终端 | `WS /ws/terminal/{id}?cols=&rows=` | 见下 |
| 抓屏流 | `WS /ws/panes/{id}` | JSON `{type:"capture",content}`，只读预览用 |

pane 对象关键字段：`id`（含主机作用域的引用，如 `%12` 或
`host~%12`，URL 里要 percent-encode）、`number`（#编号）、
`host_id/host_name`、`session/window/window_name/index`、`title`、
`custom_name`、`command`、`path`、`provider`
（claude/codex/kimi/hermes，可空）、`capabilities`
（`{transcript,terminal,relay,native_form,share}`——用它决定
显示 Chat 还是只有终端，不要试错 409）。

transcript 消息：`{id, role, text, timestamp, …}`，role 含
user/assistant/tool 等；顶层还有 `signature`、`waiting`、
`has_more`、`before_cursor`、`session_id`。

## transcript 长轮询（Chat 的心跳，0.231.2 windowed）

`GET /api/panes/{id}/transcript?limit=40&windowed=1&sig=<上次signature>&since=<最后一条id>&wait=20`

- 实时读永远 `windowed=1`、只取最近 40 条（服务端封顶 40，
  单页字节封顶 1MiB，整行丢弃不截断）；切换/预取/刷新都不
  许自动放大。`sig` 必须带服务端下发的 `page-` 标签才被
   才生效，否则 sig/since 被清掉按新基线返回尾页。
- 没变化：`{unchanged:true, signature, waiting, has_more}`，
  几十字节，立刻再挂下一次（服务端已 hold 住 wait 秒）。
  stub 的 has_more 描述尾页，不得覆盖已展开历史的状态。
- 有增量且带 `since=<最后一条消息id>`：`{incremental:true,
  messages:[新消息…], signature}`，只追加（展开总量封顶
  500）；增量里的 before_cursor/has_more 同样是尾页的，
  不得覆盖已展开历史的游标。
- 锚点失效（轮转/超出尾页）：返回 40 条尾页。已展开历史
  仅当 session 相同、持有游标、尾页 has_more 且首行与已
  加载行重叠（不桥接缺口、总量 ≤500）时才保留前缀
  （Web acceptTail），否则整体替换并采用尾页游标。
- 向前翻页（显式用户动作）：`?limit=<≤40>&windowed=1&
  before=<before_cursor>&cached_session=<session_id>`，
  不得再带 sig/since/wait/refresh/sent_relay（带了 422
  `invalid_transcript_cursor`）。响应 `{messages, has_more,
  before_cursor, session_id, provider}`，无 signature；
  每页 ≤40、展开总量 ≤500。409
  `transcript_session_changed`/`transcript_cursor_stale`
  表示基线已变：丢弃游标+signature，下一轮实时尾页作
  新基线，期间保留屏上内容。413
  `transcript_message_too_large` 为单行超字节封顶。
- `refresh=1` 立刻返回不挂起（手动下拉刷新用），仍是
  windowed 尾页。
- 远程 pane 不 hold（无本地 session 文件可探），客户端要自己
  节流：无 long_poll 标记时至少间隔 2s。
- 本地缓存只存尾页（≤40 条、≤128KiB payload/窗格、
  序列化 envelope ≤256KiB、7 天 TTL），transcript 与
  其他缓存隔离存放；跨所有 profile 聚合 ≤64 个文件 /
  ≤8MiB，过期/超限文件按属性删除不读内容，其余 LRU
  淘汰。单写者串行 + generation 校验，校验/合并后才
  写，只捕获最后 40 行，unchanged/被忽略响应不重写；
  seed 按 profile/server/host/pane/native session 与
  pane 复用指纹校验。丢行时 before_cursor 随锚点行
  一并失效，不得用截断后的缓存游标翻页；inline
  base64 二进制不入缓存。
- 访客分享是独立旧路由 `GET /share/{slug}/api/
  transcript?limit=40&sig=<rev>`（与 owner 游标 API
  区分，不带 before_cursor/windowed）：入口无 sig，
  轮询/刷新/发送后回显 sig，unchanged stub 保留已有
  行并应用权限变化；撤销/来源变化清本地状态。

## 终端 WS 协议

`WS /ws/terminal/{pane_id}?cols=100&rows=30`（cookie 认证）

- 服务端 → 客户端：**二进制帧**，裸 PTY 字节流，直接喂终端组件。
- 客户端 → 服务端：**文本帧 JSON**：
  `{"type":"input","data":"…"}`、`{"type":"resize","cols":N,"rows":N}`。
- 关闭码：4401 未认证（重新换 cookie）、4404 pane 不存在、
  4503 远程主机连不上。连接最长 900s，断开自动重连并恢复尺寸。
- 注意：连终端会 resize tmux window（服务端会记录并在断开时
  恢复几何）。客户端不要在后台保持终端连接。

## 服务端缺口（需要服务端配合，按优先级）

1. **推送注册端点**（P2 前置）：`POST /api/devices/push-token`
   `{platform, token}` + needs-you 事件时分发 APNs/FCM。
   现在没有，移动端只能靠前台轮询 + 系统后台刷新（不可靠）。
   这是原生客户端相对 Web 的主要增量价值，值得做。
2. **token 的获取 UX**：设置页目前只暴露 `api_token: bool`，
   用户要去服务器 `.env` 里抄。建议设置页加「显示/轮换客户端
   token」或一次性配对码（二维码），五端共用。
3. **bootstrap 聚合**（可选）：`GET /api/client/bootstrap`
   一次返回 version + hosts + needs-you count，冷启动少两个
   RTT（CF 慢链路上明显）。不做也能用。
