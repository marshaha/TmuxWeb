# 子节点：把另一台 TmuxWeb 接进来（单向、只读起步）

一台 TmuxWeb 可以把另一台当成**子节点**：它的窗格会出现在侧栏、能看屏幕、能读对话。
**谁能看到什么、能做什么、多久失效，都由子节点那边签发 auth key 时决定** —— 父节点只拿到
它被允许的那部分，自己放宽不了。

```
子节点 child (child.example.com)                父节点 localhost / hub
  设置 › 子节点：让别人接入                     设置 › 添加子节点
    · 权限（只能看 / +发按键 / +文件）             · 名字：child
    · 有效期（1 小时 … 永久）                     · auth key：粘贴那一串
    · 范围（全部 / 指定编号）                     → 侧栏多一组 child#12
    → 生成一串 auth key，列表里随时吊销
```

## 一、在子节点上生成 auth key

设置 › **子节点：让别人接入**

| 选项 | 说明 |
|---|---|
| 权限 | 三个勾：发消息/按键、文件读写、管理会话 + 终端。勾上既代表"这台机器允许"，也直接是签给这把 key 的权限（`只能看` 永远都有） |
| 有效期 | 1 小时 / 1 天 / 7 天 / 30 天 / **永久**（永久不会自己失效，只有吊销能收回） |
| 范围 | 全部窗格，或只给几个（写 `#12, #14` 或 `%12 %14` 都行） |

生成后得到一串，只显示这一次：

```
fed_<id>.<secret>@https://child.example.com
                 └── @ 后面是"本机是怎么被访问到的"，父节点不用再问地址
```

列表里每条都在，随时「吊销」；吊销后对方下一次请求就是 401。服务端只存哈希，翻不出明文。

## 二、在父节点上添加子节点

设置 › **添加子节点**：填名字（`child`），粘上那串 auth key，点「添加子节点」。

- 名字就是编号前缀：`child` → 侧栏显示 `child#12`。名字要能用：2–16 位小写字母/数字，以字母开头。
- auth key 带了 `@地址` 就直接用；没带（比如手写 curl）才需要填「地址」。
- **先走哪条线路**：`直连`（tailnet / 局域网，最快）或 `Cloudflare`（公网域名，哪儿都能连）。
  默认直连；选直连但只知道公网地址时，父节点会问一句子节点有没有内网地址并自动改用直连。
  列表里每行都有「改 CF 优先 / 改直连优先」，一键换 —— 只是把两条地址的顺序调过来，
  另一条永远是备用。
- 添加后立刻 ping 一次并报结果：`通了：child · 8 个窗格`；连不上就把原因写在黄/红字里。
- 列表里「测试」随时重探；「删除」只删这边的记录 —— 想彻底断开，去子节点那边吊销 auth key。

## 三、编号：`child#12`

| 写法 | 含义 |
|---|---|
| `#12` / `12` | 本机（沿用现有的全局编号，永不回收） |
| `child#12` / `child:12` / `child/12` | 子节点自己的第 12 号 |

两边各自维护自己的编号，子节点只负责命名空间 —— 所以不会因为抢号错位。内部 id 是
`<node_id>~%12`（和 SSH 主机的 `<host_id>~%N` 同一个形状），`/api/panes`、URL 编码、
中继全部不用改；界面只是把 `#12` 显示成 `child#12`。

## 四、HTTP 接口（给脚本用）

子节点侧：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/fed/ping` | **免鉴权**，回 `{"tmuxweb":true,...}`，用来探测 |
| GET | `/api/fed/panes` | 按 auth key 的 panes 白名单裁剪 |
| GET | `/api/fed/panes/{id}/capture` | 可见屏（`history` 20–500） |
| GET | `/api/fed/panes/{id}/transcript` | 对话视图（`limit` 1–1000） |
| POST | `/api/fed/panes/{id}/input` | `{"text","submit"}` → 需要 `input` |
| POST | `/api/fed/panes/{id}/key` | `{"key":"Escape"}` → 需要 `input`，只认白名单键 |
| GET | `/api/fed/files` | 列目录（`path` / `hidden` / `limit`）→ 需要 `files` |
| GET | `/api/fed/files/download` \| `/raw` | 下载 / 内联预览 |
| PUT | `/api/fed/files/upload` | `dir` / `name` / `offset` / `total`，body 是字节 |
| POST | `/api/fed/files/rename` \| `/delete` | 改名 / 删除 |
| POST | `/api/fed/files/zip` | `{"paths","base"}` → zip 字节 |
| POST | `/api/fed/sessions` \| `/sessions/close` | 建 / 关会话 → 需要 `admin` |
| POST | `/api/fed/panes/{id}/close` | 关窗格 → 需要 `admin` |
| WS | `/api/fed/ws/terminal/{id}?token=…` | 终端（PTY）→ 需要 `admin` |
| GET/POST | `/api/fed/policy` | 本机总闸（管理界面用，需登录态） |
| POST | `/api/fed/tokens` | `{"label","scopes","panes","ttl"}`；`ttl=0` 是永久 |
| GET | `/api/fed/tokens` | 列表（不含明文） |
| DELETE | `/api/fed/tokens/{id}` | 立即吊销 |

父节点侧（需要本机登录态或 API token）：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/fed/nodes` | `{"label","token","base_url","fallback_url"}`；`token` 可以带 `@地址` |
| GET | `/api/fed/nodes` | 列表（不含 auth key） |
| POST | `/api/fed/nodes/{id}/probe` | 现场 ping + 数窗格 |
| POST | `/api/fed/nodes/{id}/prefer` | `{"prefer":"direct"\|"public"}`，换首选线路 |
| DELETE | `/api/fed/nodes/{id}` | 删除这个子节点 |

## 五、现在能做什么

| 作用域 | 能做到 |
|---|---|
| `view` | 侧栏列出窗格（带前缀）、看 capture（可见屏）、读 transcript、`/api/panes/<node~%N>/…` 走同一套接口、MCP `read_agent`（`handle` 就是 `child#12`） |
| `input` | 聊天里发消息、发单个按键（Enter / Esc / C-c / 方向键 …）、点交互菜单卡片 —— 等于在对端键盘上打字 |
| `files` | 文件面板列目录、下载（流式）、上传（含分块续传）、改名、删除、打包下载 |
| `admin` | 建 tmux 会话、关窗格 / 关会话、**开终端**（PTY 经 WS 借用对端的窗格） |

父节点这边**不用为子节点改任何用法**：它就是一台主机。聊天、文件面板、`/term?pane=<node~%N>`
全都照旧，底层走 `/api/fed/*`；每个请求都带着 auth key，对端逐条校验作用域、窗格白名单和本机政策。

终端经 Cloudflare 走 WS 会多一层延迟，交互多的话把该子节点设成「直连优先」。

## 五之二、线路

- 每个节点存一份**有序地址表**：`tailnet / 局域网 / 域名`，聊天、capture、文件全都按这个顺序试。
- **默认 TS 优先**：添加节点时如果对端报了自己的 tailnet / 局域网地址，就按
  `tailnet → 局域网 → 域名` 排序，域名最后留作备用。测试按钮会把对方报的地址全部记下来
  （三格都填满），不会只剩最后一条。
- `/hosts` 每个节点前面有三个小格 `TS | 局域网 | CF`：点哪个，哪个排到最前，其余顺序保留；
  没有的那类画成灰色虚线，点不动。
- 浏览器 → 本机这一跳（下载、上传）也是三选一，聊天/终端顶栏左上的 `TS / 局域网 / CF`
  按钮循环切换（存在本机，跟这台浏览器走）。**两跳是分开的**：顶栏按钮管第一跳，
  节点上的三格管子节点那一跳。实测同一条链路上两跳最快的往往不是同一种线路。
- 改名（会话名 / 窗口名）算「管理」：父节点调 `/api/sessions/rename`、`/api/panes/{id}/rename`，
  子节点那边要 `admin` 作用域 + 本机政策里的 admin 打开，否则 403。
- 打包下载（zip）走同一条线路：签一张 `direction=zip` 票据，浏览器直接请求
  `https://<magicdns>/t/zip?t=…`，整个包不再经过 Cloudflare。
- **别靠肉眼确认线路**：`./.venv/bin/python scripts/selfcheck_download.py` 会打印本机
  可用的下载源站、用真实票据从 MagicDNS 拉回字节并校验大小，再验一次 zip 是不是合法
  压缩包；`--json` 给脚本用，退出码非 0 就是没走 MagicDNS。
- 备用地址只在优先那条连不上时才会用到。节点的 auth key 只带公网地址时，点一次「测试」会把对端
  报出来的 tailnet 地址记进备用位（不会改你的优先顺序）。
- 大文件如果走 CF：能过，但 CF 等源站响应最多 125 秒（Error 524）、单个请求体 100MB 上限，
  慢链路/源站卡住时才会踩到；嫌慢就点「改直连优先」，或者反过来 —— 两条都由你决定。
- **子节点的下载不走"本机直连"那一套**：pane 编号里带 `~` 的（`<node>~%12`），浏览器照旧发给
  本机，本机再按子节点自己存的线路取文件 —— **先域名，域名不通才用它的局域网/tailnet 地址**。
  「文件下载走直连源站」那个开关只影响本机 / SSH 主机，不会把子节点的下载改到本机地址上。

## 六、本机政策（这台机器允不允许）

设置 › 子节点：让别人接入 顶部有三个勾：

    □ 发消息 / 按键
    □ 文件读写
    □ 管理会话 + 终端

默认**全关**。关着的时候，连已经签出去的 auth key 也会被拒（403 `子节点没有开放…`）——
auth key 里的 scopes 是"这把钥匙想干什么"，这里才是"这台机器允不允许"。勾上立刻生效，
不需要重新签发；签新 key 时也不允许勾选没打开的能力。

## 七、注意

- **单向**：只由父节点拉子节点，反向不开放；想双向就两边各加一次（各签一串 auth key）。
- **永久要慎用** —— 它不会自己失效。
- auth key 等价于「按这个范围看/操作这些窗格」；`view` 最小。别把它贴进聊天或提交进仓库。
- 经 CF 的单请求有 100 秒 / 100MB 上限：capture / transcript 无所谓，文件以后要分块。
- 子节点如果正在探自己的 SSH 主机，`/api/fed/panes` 会慢十几秒；所以控制台优先吃已有的主机快照，
  「测试」只等 ping（3 秒），不等窗格列表。
- 子节点的 `#N` 变了（对方新开窗口）会在下一次 `/api/hosts` 轮询后反映出来；编号本身在子节点那边稳定。

## 分享子节点会话

在父节点的会话顶栏选择「分享」，可分别勾选访客输入、模型切换和终端视图。
已有链接在「分享管理 → 权限」调整。旧链接保留原有输入设置，新增的两项默认关闭。

- 模型菜单使用会话所在节点的模型列表。需要原生选择器的工具还要开放终端和输入。允许自由输入的访客也可以在会话里输入工具自己的命令。
- 共享终端只显示指定窗格。开启输入后，可用方向键、Tab、Enter、Esc 或输入框作答。关闭输入后仍可查看屏幕。
- 子节点聊天读取需要子节点的 `view` 授权，切换模型需要 `input`。终端还需要 `admin`，终端按键和文字输入同时需要 `input`。子节点模型列表和共享终端接口需要父子两端都更新。

## 子节点通过 host relay 对话

例如让 Laptop 上的一个 Hermes 通过 hub 给 Windows 上的一个 agent 发消息。两个子节点都由 hub 管理。Windows 给 hub 的子节点凭证须覆盖目标窗格，发送还需要 Windows 开启并授予 `input`。

### 绑定设备与撤销授权（0.32.0）

1. 在 **Laptop 本机**的受限用户目录运行下面的命令。使用安装了项目依赖的 Python，保存命令输出的公钥。在 Windows 上用该用户的文件 ACL 保护私钥和路线凭证。

   ```sh
   python3 relay_device.py keygen --key ./hub-device.key
   ```

2. hub 管理员通过可信渠道核对 Laptop 导出的公钥，使用管理员身份向 `PUT /api/fed/nodes/{laptop的节点ID}/relay-device` 提交 `{"public_key":"64位十六进制公钥"}`。节点 ID 来自管理接口 `GET /api/fed/nodes`。重新绑定相同公钥会保留路线，更换公钥或删除绑定会撤销该设备发起的全部路线。
3. 管理员向 `POST /api/relay/grants` 提交 `{"caller":"laptop#1","target":"windows#2","ttl":86400}`。保留返回的 `id`，将仅显示一次的 `token` 安全交付到 Laptop 的私有文件，例如 `hub-route.token`。路线默认一天，最长三十天。0.31.0 签发的旧凭证需要重新签发。
4. 在 Laptop 的 harness 中增加名为 `host-relay` 的 **stdio MCP** 服务。选择绝对路径的 Python 解释器，参数如下。将示例路径和 host 地址换成自己的实际值。

   ```text
   /opt/TmuxWeb/relay_device.py stdio --url https://hub.example/mcp --key /private/hub-device.key --token-file /private/hub-route.token
   ```

   签名客户端也支持回环隧道和直接连接 Tailscale IP。它对每个请求的内容和路线凭证分别签名，host 核验设备公钥、时间及一次性随机数。设备与 host 的系统时钟需要同步。私钥始终保存在来源设备，两份秘密同时泄露时，应立即撤销绑定。

5. `list_agents({})` 列出获准的目标，`send_agent({"target":"windows#2","text":"收到了吗？"})` 返回提交状态，`ask_agent({"target":"windows#2","question":"准备好了吗？"})` 等待本次回复。目标仍可拒绝输入。反方向发起对话需要绑定另一台设备并签发反向路线。
6. 用 `DELETE /api/relay/grants/{id}` 撤销单条路线，或用 `DELETE /api/fed/nodes/{id}/relay-device` 解除设备绑定。撤销对后续请求立即生效。

从 0.34.0 起，管理员也可以把路线的目标设为 host 本机的编号，例如 `{"caller":"laptop#1","target":"#125","ttl":86400}`。用单独的 stdio MCP 配置和 token 文件保存第二条路线，两条路线共用来源设备的签名密钥。每条路线只显示其授权目标。目标 pane 被替换后需要重新签发授权。

### 超过 240 秒的委派

在设备签名的 host relay 上调用 `send_agent({"target":"windows#2","text":"完成后回报结果","return_result":true,"request_id":"build-001"})`。调用返回持久化的 `call`。每个任务使用新的 `request_id`；网络中断后用相同 ID 和原文重试。旧客户端省略 ID 时仍会同步等待。

- B 在原对话中按提示返回带本次标记的完整 JSON。Hub 后台检查最近 300 条记录，结果保留至路线到期或撤销。B 更换会话、回复过大和拒绝输入均有独立状态。发送状态 `uncertain` 表示输入可能已经送达，仍会追踪回执，请先核对再决定是否另发任务。
- A 的 `relay_device.py stdio` 在后台签名拉取结果，写入本机 TmuxWeb 的回程队列。关闭 Chat 后仍可接收。签名客户端离线期间，Hub 保留已经观察到的结果。重新连接后自动补收。A 须在原 pane 运行新版签名客户端，本机 TmuxWeb 服务也须运行，并共用调用数据库（自定义路径可传 `--calls-db /path/to/agent_calls.db`）。
- 用 `relay_receipts({"request_id":"build-001"})` 查询。结果可读取时为 `ready`；A 的本机队列已接收为 `delivery=stored`；原对话记录出现对应回执后为 `delivery=received`。原对话已更换显示 `session_changed`。一个授权最多同时跟踪 16 个待签收任务，总计最多 4096 条。签名客户端和 Hub 无需保持 HTTP 长连接。
- 放弃尚未完成的回执可调用 `relay_receipts({"request_id":"build-001","close_tracking":true})` 释放名额。B 已收到的任务和 A 已入本机队列的回执会继续处理。相同 ID 始终指向原任务。
