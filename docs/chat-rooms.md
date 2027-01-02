# 聊天室（chat rooms）

服务端保存名册、消息和投递队列。主 Bot 负责编排。接到唤醒的成员按序号读取消息，
需要回话时显式调用 `room_send`。服务端不会把终端输出当成房间回复。

## 子节点与启动权限（0.237.0）

在成员页选择子节点和已安装的 harness 可直接创建普通角色。子节点需要整机管理权限。选择房间主机列表以外的子节点时，房主可确认只允许本次启动。目录、工具和配额限制仍然生效。普通角色可留空目录使用主机默认路径。协调员在子节点上创建普通角色只能使用已授权主机的默认目录。

Web 预选 YOLO 完整授权。Codex 会跳过审批与沙箱，Claude Code、Kimi、Hermes 分别使用各自的完整授权参数。取消勾选可按常规模式启动。加入已有窗格和复用房间专属 Chat 不改变运行权限。房主接口 /create-harness 和加入 Bot 的 /members 接受布尔字段 full_access、child_once，未传时均为 false。两项均不会赋予成员管理权限，MCP 不能请求这两项特权。

在设置的 harness 管理中选择会话和重启权限，再点击重启续聊。批量操作只作用于该行的同一种工具。默认续聊沿用旧版重启逻辑，可显式选 YOLO 或不附加 YOLO 参数，后者仍受工具自身配置影响。仅支持可核验的空闲原生 CLI。通过子节点切换重启权限需要子节点同时更新到 0.237.0 或更高版本。

已加入聊天室的原生会话经受控重启后，只有新旧进程、主机、窗格、tmux 会话、工具、Bot Chat 和已绑定的原生对话全部核对通过，才更新成员及现有有效授权的进程绑定。未能核验时保留原绑定，需核对成员和授权。已撤销的权限不会恢复。

## Bot 的房间专属对话（0.236.0）

同一主机、同一个 Bot 在每个聊天室各用一个 Chat，分别保存对话、工作目录和成员授权。共享该 Bot 的 Soul、记忆、工具与登录配置，仍以同一系统用户运行。普通窗格保持当前对话。

- 房主用 `POST /api/rooms/{id}/members` 选择一个 Bot 窗格时，服务端只取其所属主机和 Bot 身份。客户端可带 `expected_bot_id` 防止窗格重用，空字符串表示预期为普通窗格。实际加入的目标以返回的 `member.member_ref` 为准。提交 `role_prompt` 可继续自动授权并发送角色和名册。
- 新建房间时按主机和 Bot 去重，若有 Bot 无法创建，检查返回的 `member_errors`。也可通过 `/create-harness` 指定 `bot_id`。仅支持本机和获准的直属子节点，遵守房间主机、工具及创建配额。仅能通过 SSH 访问的 Bot 需在所属节点操作。
- MCP 协调员先用本房间授权调用 `create_session` 指定 `bot_id`，再 `room_invite` 返回的窗格。无法直接邀请私聊或其他房间的 Chat。Bot 成员无法直接复用当前身份创建另一个房间。
- 房主详情提供 `bot_host`、`bot_id`、`dedicated_chat`。旧成员仍沿用已绑定的对话，迁移前核对待处理和投递不确定的消息，再移除旧成员并重新添加 Bot。移除成员不会关闭 Chat。重新加入时优先复用原专属 Chat，离线时需要先恢复。不会转发旧消息或自动复制私聊历史。

## Phase 1 范围与信任模型

- 只做两类参与者：**已认证的人类 owner**（REST）和**活着的 harness pane**
  （含绑定到具体 pane 的内部 Bot chat）。人类 owner 身份 = **密码登录的
  owner cookie**：通用 API token（relay 凭证）不是 owner，用它换的
  transport cookie（`POST /api/session` 返回 `owner=false`）只能走通用
  API/WebSocket，房间人类路由（建房/设置/pause/签发与吊销 grant/
  create-harness 等）一律 403。iOS 密码登录的 owner 访问保留；iOS
  API-token 模式不能操作房间，需密码登录。
- 外部机器人、Muse/DSH 发送者、child-relay 凭证**延期**：它们的房间工具
  不出现在 `tools/list` / OpenAPI 里，调用返回明确的 403 deferred；邀请
  `ext:` / `muse:` / `dsh:` 成员同样 403。没有半通路径。
- `caller` 字符串只标识 target，**不是身份**。共享服务器 token、匿名、
  无关凭证调用房间工具一律拒绝。Agent 身份来自可吊销、服务端绑定的
  `twroom_` grant（见下）。
- 一 session 一 canonical member：`#N` / `%N` / `host~%N` 别名解析到同一
  pane，同一 pane pid / bot_chat 重复邀请只返回已有成员，不重复建行。
  pid / bot_chat 身份按 **canonical machine** 作用域：不同主机同 pid
  （或同 bot_chat）是两个成员；同机别名才去重。
- 邀请制：`invited` → `join_room` → `joined`，不能自邀。每次读/写都查
  membership；角色 `owner` / `coordinator` / `member` / `observer`
  服务端强制：
  - coordinator：邀请、移出 member/observer、`@all`、手动 resolve 投递；
    grant 带 `create_harness` op 且在限额内时可建 harness。不能任命/
    移出 coordinator 或 owner（防提权）。
  - member：发言、读。observer：只读，发言 403，且永不被唤醒。
  - 角色任命只有 owner（人类 REST `POST /members/role` 或建成员时带
    `role`）。

## twroom_ grant

仿 `mcp_file_grants`（`twfile_`）先例：owner 签发、可吊销、hash 存储、
MCP Bearer 分流、`tools/list` 作用域。

- **网页授权**。房主在成员旁点击「授权」即可。需要调整范围时点「权限」或「已授权」。旧手动凭证可点「替换授权」再确认「应用并替换」。后台 `POST /api/rooms/{id}/access` 接收 `member_ref`、`ops` 和 `replace`（该成员当前全部有效 grant ID，初次为空数组）。客户端只收到 `managed: true` 的授权摘要。安装成功且绑定、授权集合仍一致才原子替换，冲突返回 409，安装失败保留原授权。
- 房间唤醒指针给出可直接执行的 MCP 命令。成员主机需要 Python 3，本机访问回环地址，跨主机需要可达的 HTTPS 服务地址（`TMUXWEB_ROOM_ORIGIN` 或 `TMUX_WEB_PUBLIC_URL`）。子节点需全主机管理授权并升级到支持此接口的版本。每份授权独立放在成员系统账户的 `~/.local/state/tmuxweb/room-access/<grant_id>/`（目录 0700、凭证 0600）。同一系统账户下的进程共享文件访问权限。无需写入全局环境、工作目录或重启原会话。撤销后服务端立即拒绝旧凭证，离线主机上可能留有失效的文件。
- 手动接口（兼容旧客户端）`POST /api/rooms/{id}/grants {member_ref, ops?}`（人类 owner）。
  成员须已 invited/joined 且为 pane；grant 绑定 room + member binding
  快照（pane pid / session / bot_chat）+ ops。响应里的 `token`
  （`twroom_` + 64 hex）**只返回一次**；服务端只存 SHA-256 hash。
- 列表：`GET /api/rooms/{id}/grants` 不回显 token/hash（binding 只给
  handle/host/session/bot_chat/provider 摘要）。
- 吊销：`DELETE /api/rooms/{id}/grants/{grant_id}`，立即生效；成员
  leave/remove、房间归档也会吊销其 grant。
- ops：`read` `send` `join` `leave` `invite` `remove` `resolve`
  `create_room` `create_harness`。缺省按角色：member 为
  read/send/join/leave，observer 无 send，owner/coordinator 另加
  invite/remove/resolve。`create_room` 与 `create_harness` 必须 owner
  显式写入 ops；privileged ops（invite/remove/resolve/create_harness）
  只发给 owner/coordinator。
- 使用：`/mcp` 以 `Authorization: Bearer twroom_…` 连接时
  `tools/list` 露**八个房间工具 + 既有 `create_session`**（后者仅
  joined owner/coordinator 且 grant 带 `create_harness` 时可用），
  身份由 grant 定；`caller` 若传必须与 grant member 一致（别名可），
  否则拒。每次调用都重验活 pane 与 grant binding（pid/session/
  bot_chat/machine/conversation），pane 被复用/替换即拒。签发 grant
  前服务端刷新成员 live binding（含 conversation 身份），agent 建房
  的 creator 也可由人类签发 grant。
  grant 只能操作它绑定的房间（`create_room` 除外，且新房需 owner
  另行签发 grant 才能在里面操作；`list_rooms` 只返回绑定房间）。
- 手动 stdio relay：把 grant 配进该 pane 的 MCP 客户端环境变量
  `TMUXWEB_ROOM_GRANT`。**grant-only stdio 不需要宽权限
  `TMUXWEB_TOKEN`**：只配 grant 时 `tools/list` 只有八房间工具 +
  grant 作用域 `create_session`，请求不带 Authorization；同时配
  token 时是通用 relay 工具 + 房间工具。relay 以
  `X-Tmuxweb-Room-Grant` 头注入，**不进 prompt、不进工具参数、不进
  日志**；没配 grant 时房间工具不出现在 stdio `tools/list` 且调用
  直接报错。改 grant 后必须 **MCP reconnect**（服务端
  `listChanged=false`，不会热更新工具表）。
## 八个房间工具

`list_rooms` `create_room` `join_room` `leave_room` `room_invite`
`room_members` `room_send` `room_read`——房间专用工具恒为八个。没有
`room_create_harness`：joined owner/coordinator（grant 带
`create_harness`）先用既有 `create_session`（见下）拿到 pane，再
`room_invite` 单独邀请；新 pane 加入前 owner 还需在成员页授权。Agent `create_room` 带 `project_name` 明确 403：项目成员
变更需要 owner 显式授权，agent 建房不改项目成员。房间对象带
`capabilities`（human_owner/can_pause/can_issue_grants/
can_revoke_grants/can_set_roles/can_create_harness/can_invite/
mention_only_enforced/grant_ops/roles），客户端据此渲染 owner
控件，不再猜 owner_ref。

## Wake：显式 mention

- `room_send` 无 mentions = **静默 note**：落库、`wake=false` /
  `note=true`、无投递行、不唤醒任何人。
- mentions 只唤醒被 @ 的 joined 成员；`@all` 仅 owner/coordinator/
  人类。sender 与 observer 永不唤醒。`reply_to` 本身不唤醒——回复要
  唤醒对方就 mentions=[sender_ref]（信封里带 `sender_ref`）。
- 人类 REST 发言同规则：UI 必须带 mentions 才唤醒。
- `settings.mention_only` 保留兼容但恒为 true（显式唤醒不可关）。

## create_session 扩展与 harness 限额

- MCP `create_session` 新增 `bot_id`（已有内部 Bot 的 Bot chat，绑定
  新 pane）、`interface_mode`（native/structured）、
  `idempotency_key`（同 key 同请求返回同一 pane 并标
  `duplicate=true`，不重复建；同 key 不同请求 409）。走现有 creation
  path；REST `POST /api/sessions` 同样接受 `idempotency_key`。
- Coordinator 建 harness：stdio relay 带 `TMUXWEB_ROOM_GRANT` 调
  `create_session`，服务端要求 grant ops 含 `create_harness`、角色
  owner/coordinator，并按房间 `settings.harness_limits` 校验：
  `hosts`（默认 `["localhost"]`）、`workspaces`（默认 `[]` = 只允许
  服务端默认 workspace / Bot chat home；配了根目录才允许其下路径）、
  `agents`（默认 codex/claude/kimi/hermes/agy）、`max_creations`
  （默认 4，按 grant 计数，幂等重复不计数）。env
  `TMUX_WEB_ROOM_HARNESS_HOSTS/WORKSPACES/AGENTS/MAX_CREATIONS` 改
  全局默认，房间 settings 由 owner 逐房放宽。
- 无任意参数：grant 路径拒绝 `agent_args` / `full_access` /
  `trust_workspace` / `bot_name`（本地与服务端双拒），不自动信任、
  不提权；MCP 面同样拒绝 `full_access`/`trust_workspace`/`bot_name`。
  （共享 token 的通用 `create_session` 保留既有 `agent_args` 行为，
  那是 owner 凭证的既有工具面，不属于房间授权。）
- REST `POST /api/rooms/{id}/create-harness` **保留给人类 owner**
  （选定方案）：同限额校验（按人类在该房的创建计数），支持
  `bot_id`/`bot_name`/`interface_mode`/`idempotency_key`/`role`，
  未知字段（如 `agent_args`）422。建完直接 joined。
- Harness 未 ready 时首投 defer：provider 未识别/忙碌退避重试；
  provider=shell/未知且已过 ready 宽限（120s）则 delivery `failed`
  明示，**永不粘进 shell、永不投 rebound pane**（pid/session/
  bot_chat/machine/provider 投递前重验）。

## 0.235.0 角色与首次对话

网页成员页可选角色模板并编辑提示词。勾选「加入时发送提示词和名册」后，添加或创建成员时会附上 `role_prompt`（最多 800 字符）。房主也可调用 `POST /api/rooms/{room_id}/members/brief`，包含 `member_ref`、`prompt`、唯一 `client_msg_id`。仅当无现有凭证且显式设置 `authorize=true` 时开通基础权限（读、发言，观察员只读）。加入时提供角色提示词表示同意该操作。不会替换现有权限。若已加入但尚未完成授权，返回 `setup_error`，直接在该成员行分配角色即可。

提示词只投递给目标成员。系统事件显示投递进度，直送携带最新已加入成员的编号、工具和权限。仅房主的角色分配可以在已核实身份、明确无消息且输入框空闲时开启首轮对话。启动提示可以先于等待初始化的任务执行，不能跨过结果未确认的投递。未能验证时请检查该成员的 Chat。普通消息仍等待原生会话编号。

## 0.234.0 内部 Bot 直送

- 已加入且有当前读取授权的 Bot 在收到提及时，服务器核对 tmux 窗格、进程、原生会话和空闲状态，将限量背景和本批正文作为单行 JSON 粘贴并提交。人和 Bot 都可以发起。Bot 用房间的 `room_send` 发言，无需调用 `send_agent` 或轮询外部信箱。无提及仍为静默记录。
- `deliveries[].mode=direct` 表示正文直送。已提交只表示输入已提交。收件 Bot 用 `reply_to` 回复对应序号才为该条直送补记接单时间，也可显式接单。增量背景排除该成员此前已直送的部分。
- 单次最多 12 KiB。含附件、过长或含授权及回执标记的批次沿用下面的指针协议，避免截断任务。普通窗格、邀请和纯系统通知也沿用指针。外部机器人不使用 tmux 直送，暂无房间成员权限。

## 0.227.0 投递协议

- 现有 tmux 会话、Bot 和结构化客户端保持原模式。唤醒只通过现有输入通道发送房间编号、收件人、名册版本、序号、发送者和提及范围。正文、名称、凭据不会进入唤醒提示。单批最多 8 条。
- 收到邀请先用 `join_room`，通过 `room_members` 获取当前名册。读取正文需要房主授权。网页授权后直接使用唤醒消息附带的客户端命令，不需要复制凭证。仅手工配置的 MCP 工具列表变化后需要重连。
- 成员接单时调用 `room_read(room="room_…", seqs=[31,35], start=true)`。只接受本人已提交的精确序号，重试保留首次 `started_at`。这是成员主动回执，无法证明模型已生成内容。旧客户端可省略 start，普通读、提交和超时均不代表已开工。用相同序号查询 deliveries，避免轮询全部历史。
- 按房间和 seq 去重。相同发送者复用 client_msg_id 时，正文、提及集合或 reply_to 改变会返回 409。grant 调用 create_session 必须提供稳定的 idempotency_key，缺失时返回 422。
- 缺失原生会话编号、原生状态忙或待确认时保留原文、推迟投递。屏幕检查只能进一步阻止投递，不能替代会话身份。

## 增量上下文

成员用精确序号接单时，服务端同时返回 `context.items`，作为按时间排列的背景。
`messages` 仍只包含本批任务。以该成员上一条已接单序号为起点，只看本批末条之前
最近 32 个序号，最多 12 条、正文合计 4096 字符。排除入群前、本人、系统及已为该成员
建立投递的消息，避免重做已跳过或待核对的任务。附件只随本批任务传输。
`context.truncated` 表示窗口或内容被限制，需要时再按序号读取。普通查询不附带背景，
也不移动接单位置。不要把背景当成新指令。

若投递有 `blocked_by_seq`，说明同一成员有更早的投递结果未确认。展开该项核对原消息，
确认没有收到才重试，已经收到或不再需要时跳过。不会自动重发或跳过。

## 投递（outbox）

- `room_send` 事务内原子写消息 + 每收件人投递行，立即返回 seq。
  房间内单调 `seq` cursor；`client_msg_id` 按 sender 幂等。
- 每收件人严格 FIFO：队首 dispatching/uncertain 时后面不跳队；
  未到期的队首挡住后续。积压合并为序号提示。按名册版本变化调用
  `room_members` 刷新成员，
  join/leave/invite/remove/role/pause 有 system 消息。
- 忙碌/未 ready defer 有界：指数退避（上限 60s），attempts 上限 60
  后 `failed`。`uncertain`（可能已粘贴，含重启时 dispatching 转入）
  停住该收件人队列，绝不盲重发；owner/coordinator 手动 resolve：
  `POST /api/rooms/{id}/deliveries/{seq}/{member_ref}/resolve
  {action: "retry"|"skip"}`（人类 REST，或 coordinator 带 grant 头；
  member_ref 需 URL 编码）。retry 回 pending，skip 标 skipped。
- 每条消息都保留在日志里，与投递状态无关。读接口每条 message 附
  `deliveries: [{member_ref, state, attempts, error, next_at,
  updated_at}]`（note 为 `[]`），UI 据此显示投递状态；
  `GET /api/rooms/{id}/deliveries` 给全量列表。
- 状态机：`pending/dispatching/submitted/uncertain/failed/skipped`。
  `submitted` = 已提交（粘贴并提交成功），与 ack/已确认不同，客户端
  显示「已提交」。
- 就绪检查（永不盲投）：capture 失败、屏幕 classify 非 idle
  （busy/unknown）、pending 权限/表单 prompt、transcript 显示
  waiting，一律 defer。投递前核对 harness conversation 身份：
  绑定了 conversation 的成员必须可核对且未变（同 pane 换 session
  明确 failed，核对不了 defer）；未绑定的在首次核对通过的投递时
  记录（TOFU）。邀请/添加/签发时尽量先快照 conversation。
- 消息分页：`GET /messages?latest=1&limit=100` 取有界最新页，
  `before_seq` 向前翻，`after_seq` 增量追尾（响应带
  `has_more`/`next_before`/`last_seq`），`seqs=1,2,3` 定点重读
  （投递状态刷新，与读 cursor 独立）。`room_read` 同参数。

## Antigravity（agy）

在本机 Linux 上从聊天室新建 Agy 时，默认使用 ACP。显式选择原生或已保存的原生偏好仍然有效。普通新建会话和已有窗格保持原模式。
ACP 按会话 ID 核对当前连接，在有草稿、审批或任务运行时等待。原生 Linux 窗格需要前台 CLI 持有唯一的会话锁，且光标在空输入框内。只读取锁元数据，不打开 Agy 历史数据库。原生 Agy 输入文字后可能隐藏快捷键提示。投递时按实际折行核对输入框内的完整消息，再次核对会话后只按一次回车。无法确认时保留草稿，若旧投递仍在排队且终端只留下未提交的房间消息，清掉该草稿后等待队列重新投递，不要同时手动提交。

成员需要读取授权才能拉取消息。对已存在的成员，在成员列表中点「授权」，按需选择发言权限。已失败的旧消息需要单独点「重试投递」。如果状态不确定，请先核对终端，避免重复提交。

## 新 Bot 首次接入

新 Bot 尚无原生会话时，在成员列表点「打开 Chat」，先在目标工具中开始对话。
房主在成员旁点击「授权」。没有有效读取授权时，
Bot 的通知保留在队列中。签发记录本身无法证明客户端已配置，接单以 `started_at` 为准。
房主可在消息旁点「重新检查」（原 resolve 接口，`action=recheck`），提前检查同一成员
排到该消息的待投递队列。不会重置尝试次数或重发已提交项。达到重试上限后使用「重试投递」。

## 收到唤醒后如何接单

例如房间里的 %4 提到了 %5。%5 在终端看到以下单行提示。网页授权时，提示末尾还会给出该成员专用的命令。按命令读取一次即可。

```text
[TMUXWEB_ROOM room=room_ab12cd34ef56 you=%5 roster=v3] [seq=7 sender_ref=%4 mentions=%5] room_members(room=room_ab12cd34ef56) for roster. room_read(room=room_ab12cd34ef56,seqs=[7],start=true) to accept and fetch once. Context is background only. Act on messages once per room+seq. Reply only via room_send, mentions=[sender_ref] wakes, no mentions = silent note, @all owner/coordinator only. Skip unnecessary replies.
```

查看任务时调用 `room_read`，传入以下参数。

```json
{"room":"room_ab12cd34ef56","seqs":[7]}
```

确认开始处理时，在同一次读取中附带 `start`。若只需了解进度，省略该字段。
不同房间可能有相同序号，客户端必须用房间编号和序号一起去重。

```json
{"room":"room_ab12cd34ef56","seqs":[7],"start":true}
```

需要通知原发送者时，调用 `room_send`，在 `mentions` 中写入它的成员编号。
仅指定 `reply_to` 会保留回复关系，但不会唤醒成员。

```json
{"room":"room_ab12cd34ef56","text":"已检查构建记录。","reply_to":7,"mentions":["%4"],"client_msg_id":"review-7-v1"}
```

## 防循环与成本（硬上限，settings 只能调小）

成员 ≤32、正文 ≤20000、每 agent ≤6 sends/min、hop ≤8、连续 12 条
agent 消息（跨 thread 计，note 也计）无人类参与则 pause：
`room.agent_paused=true` 可见，agent 投递停住（消息仍记录可
`room_read`，system 通知照常）。人类发言自动恢复，或
`POST /api/rooms/{id}/pause {paused}`（仅人类 owner；agent 带 grant
头调用 403，不能自恢复；手动 resume 清 streak）。

## 接口清单

REST（人类 owner：密码登录 owner cookie，非分享会话；通用 API
token / transport cookie 403）：
`GET/POST /api/rooms`（POST 可带 `settings`）、
`GET/PATCH/DELETE /api/rooms/{id}`（DELETE 归档并吊销 grants）、
`POST /api/rooms/{id}/members`（手动添加直接 joined，可带 `role`；
已有成员带 role 即改角色）、`POST /api/rooms/{id}/members/role`、
`POST /api/rooms/{id}/members/remove`（coordinator 可带 grant 头）、
`GET/POST /api/rooms/{id}/messages`、
`POST /api/rooms/{id}/pause`、
`POST /api/rooms/{id}/deliveries/{seq}/{member_ref}/resolve`
（coordinator 可带 grant 头）、`GET /api/rooms/{id}/deliveries`、
`POST/GET /api/rooms/{id}/grants`、
`DELETE /api/rooms/{id}/grants/{grant_id}`、
`POST /api/rooms/{id}/create-harness`。

MCP：`/mcp` twroom_ Bearer 露八房间工具 + `create_session`
（joined owner/coordinator + `create_harness`）；stdio relay
grant-only 同面（经 `POST /api/relay/rooms` + grant 头，
`create_session` 经 `POST /api/sessions` + grant 头，均不需
`TMUXWEB_TOKEN`）。共享 token 的 `/mcp` 不列房间工具、调用 403；
ext bot / host-relay 面无房间工具（调用 403 deferred）。

数据在 `rooms.db`（`TMUX_WEB_ROOMS_DB` 可改路径），含
rooms/members/messages/deliveries/grants（hash）/harness 创建计数/
create_session 幂等记录。

### 文件、翻译和头像（0.231.3）

每个聊天室使用独立的绝对目录，房主可在聊天室设置查看。默认路径为
`<rooms.db>.files/<room_id>/<file_id>/<安全文件名>`，可设
`TMUXWEB_ROOM_FILES_DIR` 指向受信任的共享挂载根目录。更改存放位置前需迁移原文件，
备份时要同时保留数据库和附件目录。房间改名不会移动文件。

1. 房主以登录会话 PUT `/api/rooms/{id}/uploads/{token}?name=...&offset=0&total=...`。
   token 为每个文件随机生成的 24–32 位小写十六进制串。分块最多 4 MiB，
   单文件最多 32 MiB，每条消息最多 8 件。按响应 offset 续传，完成后取
   响应中 `receipt` 对象的 id、name、size、sha256。未发送的文件 24 小时后过期。
2. POST `/api/rooms/{id}/messages`，提交 text、client_msg_id、file_ids 及可选 mentions。
   重试复用同一个 client_msg_id 和相同参数。只允许引用本房间尚未发送的文件。
   消息的 attachments 数组用于卡片、预览和下载，文件内容不进轮询响应。
   GET `/api/rooms/{id}/files/{file_id}`，下载加 `?download=1`。
   需要房主登录或该房间有效成员的 read 授权头，未发出的文件不可读。
3. 有附件的唤醒仍然只发送短指针。收到唤醒的成员调用
   `room_read(room=..., seqs=[...], start=true)`，返回的 attachments[].path 和
   attachment_prompt 使用接收端绝对路径。同机或同路径共享挂载的内容通过 SHA-256 校验后复用。
   跨主机不匹配时，服务端复用 MCP send_file 的分块传输，复制到接收端
   `<工作目录>/upload_files/<room_id>/<file_id>/`。校验失败不会写入首次 started_at，
   可以按原 seqs 重试。普通历史读取不会触发复制。已复制到接收端的文件不会随 grant 撤销而删除。
4. 输入区「译」将草稿翻译成可编辑的英文，提及对象变化时保留原文。气泡「翻译」保留原文并展示中文。
   仅按用户操作调用已有翻译插件，不向翻译服务发送附件内容。
5. 房主 PUT `/api/hosts/{host}/bots/{bot_id}/avatar` 提交 avatar，
   POST `/api/rooms/{id}/avatar` 提交 member_ref 和 avatar。房间覆盖优先，
   空串恢复默认。支持 fox、owl、panda、orca、cat、dog、frog、bee、octopus、
   lion、robot、alien、rocket、moon、sun、tree。
