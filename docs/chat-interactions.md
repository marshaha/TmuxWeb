# Chat 里的 harness 交互

「交互通知」显示 harness 最近报告的待办，点「实时作答」可在 Chat 内操作当前 pane 的原生界面。方向键、Tab 和 Enter 均可点击，也可以输入文字。「提问记录」保存会话文件中出现过的问题，保留原来的顺序。重看一条旧问题不会触发按键或重新发起请求。

| Harness | Chat 能显示什么 | 何时清除通知 |
| --- | --- | --- |
| Codex | 工具审批、同步提问，以及核对过所属窗格和轮次的异步选项卡片 | 收到用户回复、原轮次中断或结束后收起旧题。审批完成到 Stop 之间可能仍显示审批通知 |
| Claude Code | PermissionRequest、AskUserQuestion 的题干和选项、MCP Elicitation；会话中的 AskUserQuestion 也进入历史 | 匹配的工具结果、ElicitationResult、Stop 或 SessionEnd |
| Kimi Code | 本机新建会话选「结构化 Chat（ACP）」后，工具审批、单选和多选题在 Chat 内提交。普通 TUI 用 PermissionRequest hook 显示通知 | ACP 请求按会话与请求 ID 结束；TUI 通知随 PermissionResult 等结束事件清除 |
| Hermes | human-input hook 的 clarify、approval、sudo。澄清显示题干，sudo 只显示需要到终端输入密码 | human-input resolved 中相同的 request_id |
| Gemini CLI | Notification 的 ToolPermission 提醒 | AfterAgent 或 SessionEnd；工具获准后到回合结束之间可能仍显示提醒 |
| OpenCode | TUI 插件读取当前路由的 permission 和 form 列表，显示每项审批或填表提醒 | 项目从原生列表移除、切换会话，或插件心跳过期 |

从 Codex rollout 推断尚未返回的同步提问时，只有 pane 的 resume 会话 ID 对得上才显示待办。按标题或工作目录找到的记录只进历史。

Codex 异步提问需要当前终端的待答队列和所属会话本轮已发出的结构化问题相符。Chat 允许先改选，再点「提交全部答案」。首次未匹配时，浏览器会在约 3 秒后复查一次，也可点「重新核对」。复查只读状态，不会替用户按键。仅有聊天历史、控制连接不可用或无法确认归属时，请查看实时终端。旧问题不会发送到新轮次。

原生通知按主机、tmux pane ID、pane PID 和 harness 匹配。接收器按会话和请求保存状态。Chat 共享服务器已有的状态轮询。原生事件可以在没有屏幕菜单时显示；操作在 harness 的原生界面完成。OpenCode 插件仅适用于提供下列 TUI 接口的版本。OpenCode 和 Gemini 的完整聊天历史尚无适配器。

已核实的交互默认使用「聊天内显示」。手动「查看交互」默认关闭，设置里不再提供它的开关（「实验性」一节已移除）。待答卡片和展开的实时作答区跟在最新消息下方，可直接点选或用键盘作答。开启实验开关后，聊天工具栏会显示位置选择器，可切到「浮窗显示」或选择「仅手动查看」可收起自动卡片，需要时再点「查看交互」。该偏好保存在当前浏览器。自动通知与手动查看共用一张卡片。

Chat 中的「实时终端」默认展开，显示当前 pane 最近 12 行非空输出，保留终端文字的颜色。桌面上点击输出区后，可用物理方向键、数字、Tab、Enter、Esc 和常见编辑键操作当前 pane。Shift+Esc 将焦点移回标题。点标题可收起或展开，收起、暂停或切到后台时停止读取。实验开关开启后，「查看交互」位于终端标题旁，终端片段不可用时，入口回到输入框工具栏。默认的内嵌卡片直接接在输出下方。原生请求和当前画面匹配时显示 ↑、↓ 和 Enter，多题的 Hermes 卡片还可用 ⇤ 和 Tab ⇥ 切题。

实时终端的键盘默认收起。点击左下角的键盘图标，按键向右展开，再点即可收起。单行键盘首屏显示 ↑、↓、←、→、Tab、Enter 和 Esc，向左滑可使用 Shift+Tab、Space、Ctrl+C、Ctrl+D。点击直接向当前 pane 发送对应的终端按键，按键顺序与点击顺序一致。收起实时终端时键盘也会收起。

### 把对话交给另一个 harness（试用）

在来源 Chat 的「选择模型 → 交接到其他会话」选择已经打开的目标，输入下一步请求并预览。新启动的本机结构化 Claude Code 和 Kimi ACP 支持「确认发送」；普通 TUI 和子节点目标使用「打开目标草稿」，核对后按 Chat 的发送按钮。交接需要两边都能读取原生会话 ID。普通 TUI 的已有草稿会保留。

每次按需从两端各读取最近 500 条记录，最多选取约 12 KB 用户与助手正文。预览会标出节选；附件、工具状态、权限请求以及工作目录不会随消息传送。目标原生记录中出现已签名的用户消息后，下次才按相同来源及目标会话补增量。切回时保留上次交接附带的用户请求，避免逐次嵌套历史。超出可读范围的游标回退到有限历史预览。

### 手动启动的 TUI 如何在 Chat 点选

在 tmux 中照常启动 CLI。完整菜单出现后，Chat 会标出「终端当前」的选项。点单选项或修改复选框可以先改主意。点「定位到此选项」或「同步勾选到终端」才会移动终端高亮、同步勾选。点「打开实时终端」后可用 Enter 确认、Tab 切题或填写 Other。识别到原生待答请求时，优先显示可直接提交的原生表单。

下列菜单可以在 Chat 里直接提交，按钮显示为「确认提交」或「提交回答」：Claude Code 的 AskUserQuestion（单选、多选、多题和最后的回答确认页）、Kimi 的缓存过期提示、Kimi 切换模型或推理强度前的「Switch model?」确认。提交时服务器仍然逐键核对终端画面：单选先移动高亮再按 Enter；多选先同步勾选，再移到 Submit / Next 行按 Enter；多题逐题提交，最后在确认页提交全部回答。填写自定义文字（Type something else）仍需在实时终端完成。画面在提交途中发生变化时停止操作并提示重新查看。

| 手动打开的菜单 | 已验证的定位范围 |
| --- | --- |
| Kimi Code | 单选与多选问题、模型选择、切换模型或推理强度前的确认、缓存过期提示、目录信任、命令审批 |
| Codex | 模型、推理等级、权限设置、命令审批、单题和多题中的当前问题 |
| Hermes | clarify 的当前问题，支持新版 TUI 的多题和多选 |
| Claude Code | 模型选择、AskUserQuestion 单选、多选、多题与回答确认页（2.1.345 的「Ask · 标题」布局与此前的布局） |

其他菜单在同时具备可见光标、明确高亮、方向键提示和相邻输入框时可以定位。窗格启用同步输入，或相同的历史菜单遮住了当前高亮的识别依据时，只展示选项。窗口裁切、布局改变、焦点不明或另一个人先改了选择时，请查看实时终端。子节点需启用窗格输入权限，旧版节点和只读授权只能查看。后台识别只读取画面，点击定位后的每一步都在窗格所在主机上核对。Linux 也能核对由 Node 或 Python 启动的受支持 CLI。无法核对前台进程及其启动身份时（包括目前的 macOS 节点），菜单只供查看，可在实时终端操作。

### 按主机启用

把仓库的 `plugins/agent/hooks/observe.py` 安装到运行 TUI 的用户的 `~/.config/tmuxweb-agent/hooks/observe.py`，文件模式设为 0755。每台主机仅需一份。选择目录中与 harness 匹配的配置片段，合并到已有设置：

| 模板 | 目标 |
| --- | --- |
| claude-interactions.json | ~/.claude/settings.json |
| codex-interactions.json | ~/.codex/hooks.json，按 CLI 的 /hooks 流程信任配置 |
| kimi-interactions.toml | ~/.kimi-code/config.toml |
| hermes-interactions.yaml | ~/.hermes/config.yaml，按 Hermes 的首次使用流程授权 hook |
| gemini-interactions.json | ~/.gemini/settings.json |
| opencode/ | OpenCode v2 TUI 本地插件包，在 cli.json 的 plugins 数组里添加该包的绝对路径 |

localhost 的服务器直接批量读取观察结果。通过 WebSocket agent 接入的主机需要使用仓库附带的 1.2.1 或更新版。纯 SSH 和子节点转发的 pane 仍可手动查看屏幕，结构化提问历史取决于其 transcript 适配器。观察器写入同一用户目录下的 interactions.sqlite3，普通事件一小时过期，OpenCode 心跳 40 秒过期。缺少回调、过期和主机暂时离线都会影响通知的及时性。

Hermes 的原生 clarify hook 会记录当前请求 ID 和按顺序排列的题干。主机上的观察器按 pane、进程和 provider 读取未结束的请求。只有单一待答请求的全部题干与当前 Hermes 画面匹配，卡片才启用选项。点选只改变当前选择，按「确认选择」时服务端重新读取 hook 和当前画面，核对请求、题目和选项版本。↑↓ 选择，←→ 切题，也可用 Tab 移到确认按钮。出现另一项审批、请求结束或更换进程后，原卡片的提交会被拒绝。

没有 hook、题干被截断或只有屏幕文字时，「查看交互」可核对原文，「实时作答」可操作原生终端。Codex 有明确会话归属的待答记录、其他 harness 的原生事件均可作为只读通知。旧实验开关和以前保存的应答规则不会触发按键。

Codex 命令审批在「查看交互」中显示待执行命令、仅批准一次、记住前缀（如有）和拒绝。前缀快捷键折到下一行也可识别。Codex 出现完整的命令授权画面时，Chat 显示命令和「在终端审批」按钮，点它会展开实时终端和按键。进度栏显示「等待命令审批」。通过 SSH 管理的窗格会在所属主机查询 hook。命令审批也支持从本机 Codex app-server 读取待处理请求，子节点场景由窗格所属服务器核对。同一线程、本轮请求与当前终端命令匹配后，Chat 显示命令、工作目录和原因，可改选后提交一次性批准或拒绝。持久授权在原生终端处理。收到原生权限请求时卡片自动出现；手动入口开启且仅有屏幕文字时，展开的实时终端识别到完整菜单后，实时终端标题旁的入口会变为「查看命令审批」，可手动查看。更新后的 Codex 观察器会为每次审批回调记录独立标识。只有一个待处理回调，且其命令摘要与屏幕一致时，选「仅批准这一次」或「拒绝」并点「确认选择」会重新核验当前审批，再发对应快捷键。记住前缀、旧版观察器或只有屏幕预览的选项标有「实时确认」，点「确认选择」后复核并进入 Chat 内原生审批。实时终端检测到菜单结束时收起对应卡片。

### 模型选择

打开 Chat 模型菜单时才读取目录。Codex 使用该会话 rollout 所在主机和目录对应的 models_cache.json，只展示 visibility 为 list 的模型。缓存是建议列表，账号权限、CLI profile 或服务端策略可能已变化。菜单也能打开该会话的原生 /model 选择器。缺少目录或对端不支持读取时，直接提供原生入口。Claude 的快捷项标为常用别名，Kimi 使用原生菜单，Hermes 展示对应主机的 provider 返回列表。Codex 当前模型来自最近的 turn_context；发出 /model 命令后，等会话记录更新再改变标记。

### 上游接口

- [Codex 原生模型选择器](https://developers.openai.com/codex/cli/slash-commands/) 和 [App Server](https://developers.openai.com/codex/app-server/)
- [Claude Code hooks](https://code.claude.com/docs/en/hooks) 和 [Kimi Code hooks](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/hooks.html)
- [Hermes 人工输入事件](https://hermes-agent.nousresearch.com/docs/user-guide/features/hooks) 和 [Gemini CLI hooks](https://geminicli.com/docs/hooks/reference/)
- [OpenCode TUI 的会话、权限与表单接口](https://opencode.ai/docs/build/plugins/cli/)

### Hermes 原生表单

选中 Hermes 会话时，Chat 在对话末尾以 Hermes 消息显示 gateway 当前开放的问题。等候出题期间可以留在 Chat。出题时实时终端自动收起，仍可手动展开。选好每道题后点「提交全部答案」，也支持多选和「其他」。同一浏览器标签页刷新可恢复未提交的选择。临时草稿按 pane 和请求版本隔离。另一个浏览器或原生终端先答时，Hermes 会关闭同一个请求。普通命令审批提供「仅允许这一次」和「拒绝」。

需要支持共享 gateway 与 terminal breadcrumb 的 Hermes CLI。Linux 主机用当前前台 Hermes 进程、TTY、进程启动时间和该终端的 Hermes 会话记录确认归属。有 hook 时还会核对其 session 和问题。服务只连接正在运行的本机 gateway。终端画面只能提示服务复查。旧版 Hermes、身份不匹配、密码、持久授权和文件编辑审批均可通过实时终端处理。

同一 pane、请求版本与答案重试可取回同一回执。主机端 SQLite 只保存答案摘要和结果，跨进程共享；不同答案无法覆盖先提交的决定。连接中断而结果尚未核实时会提示查看终端。

新版 Hermes 也会把问题按顺序放进网关的 `prompts`。Chat 按本次执行编号和问题 ID 提交当前答案，下一题由网关继续下发。原有一次多题的请求仍整批提交。

在本机 Linux 的模型菜单选择「切换到网关发送」，可让普通消息直接提交到当前 Hermes 会话。切换保留运行中的终端，斜杠命令仍经过终端。默认使用终端发送。启用时需要网关能核对当前空闲会话，切换由宿主操作，随同一窗格的原会话保留。网关无回执时请先查看原对话，系统不会自动再按 Enter。终端内换了会话时，请先切回终端发送，再为新对话开启。

### 接入新的原生表单

每个 harness 在 `providers/<name>.py` 中实现可选的 `native_form`。读取返回由实际请求生成的 revision 和问题。提交时适配器重新校验 pane 归属、请求身份和选项，并处理重复提交。支持托管主机时显式声明 `REMOTE_NATIVE_FORM`。浏览器在 `harness-interactions.js` 选择读取适配器，`native-form.js` 统一管理选项草稿和确认。子节点请求由所属节点校验输入权限。侧栏中的 `capabilities.native_form` 区分 owner、terminal 和只读的 view。


### Claude Code 原生终端和结构化 Chat

Linux 本机新建 Claude Code 终端或 Bot 对话默认保留原生界面。启动命令只给本次进程添加 PermissionRequest hook，不修改用户的全局配置。普通消息仍从 tmux 输入。选用完整授权时，Claude 自动放行的操作不会产生审批卡片。需要逐次审批时请取消完整授权。

- 收到工具审批或 AskUserQuestion，Chat 可选「仅允许这一次」、拒绝或提交问题答案。可以在原生终端先答，Chat 的旧卡片随即失效。
- 只对前台进程、原生会话和最近记录里唯一匹配的主线程调用开放作答。10 分钟后网页回调退出，未作答时由 Claude 原生界面继续处理。自定义 --settings、计划退出、子 Agent、内容过长或身份不明的请求保留原生处理。
- 在所属主机 Chat 输入框的模型菜单，选择「切换到结构化 Chat」或「切换到原生终端」。操作会重启这个窗格的 CLI，使用同一会话 ID 续聊。适用于有实际对话记录、空闲且没有草稿的新版托管会话。普通的 Chat / Terminal 视图切换不会重启进程。
- 结构化模式通过 stream-json 发送和作答。两种模式都由原休眠控制器核对会话，结构化模式另检查本轮完成、未决申请和后台任务。旧窗格不在运行时注入 hook。直接 SSH 启动和自定义参数不保证有切换入口。

### Antigravity CLI（agy）

在运行 TmuxWeb 的 Linux 主机上先运行 `agy` 完成登录。选择「新建 tmux 会话 → Antigravity CLI (agy)」，默认打开原生终端。选择「结构化 Chat」后，TmuxWeb 使用 [Antigravity ACP](https://antigravity.google/docs/cli/acp/) 连接当前会话，展示文本、最近一轮工具状态和 ACP 支持的选项审批。模型菜单读取当前会话的模型，切换仅作用于此会话。

使用自定义网关时，优先采用目标主机启动环境中的 `AGY_LLM_GATEWAY_*` 配置。环境中完全没有这些变量时，启动器可读取当前用户拥有、组和其他人不可写的普通文件 `~/.zshrc`，仅接受 HTTPS 网关和指定字段的静态 `export`，支持用 `$MM_API_KEY` 引用同文件前面导出的密钥。不会执行启动脚本、别名或命令替换。密钥通过 agy 子进程环境传递。远程主机需要 Python 3 才能使用此回退。

新会话优先使用 `~/.gemini/antigravity-cli/settings.json` 的 `defaultModel`，其次使用网关的 `TIER_PRO`，仅选择网关列表中存在的模型。已指定网关模型列表时，ACP 模型菜单只显示网关和当前会话都支持的模型。原生显式选择和已有会话的模型保持不变。

结构化终端显示会话 ID。结束会话后，在相同工作目录新建结构化 Chat 并填写 `--conversation ID`，可从 ACP 载入原对话。也可在原生终端用 `agy --conversation ID` 打开。请勿同时启动两个写入同一对话的客户端。登录、原生 TUI 专用交互和未支持的请求请用终端模式。

TmuxWeb 不扫描 Antigravity 私有对话库，不保存第二份聊天文件。内存中只保留最近 500 条消息，单条上限 256 Ki 个字符，每次传输最多约 2 MiB 文本。现有原生 agy 窗格不会自动转换。此版本不提供 agy 自动休眠、Bot 或运行中界面切换。

### Kimi 结构化 Chat

在运行 Kimi 的 Linux 节点打开「新建 tmux 会话」，选择 Kimi，再将「Kimi 界面」设为「结构化 Chat（ACP）」。需要已登录并支持 `kimi acp` 的 CLI，启动参数留空。既有 TUI 会话继续沿用终端。子节点端可以通过已有的输入授权操作所属节点上的 ACP 会话。

`kimi_acp.py` 持有子进程的 stdio。页面仅提交当前请求的 revision 和选项索引，所属进程将其映射成 Kimi 给出的 optionId 或问题值。新 Chat 和子节点端复用同一个请求。退出该 ACP 主进程会结束本次实时连接，已保存的会话记录仍在 Kimi 的存储中。

新版 Linux 本机托管的 Kimi 也可在输入框模型菜单切换原生终端和结构化 Chat。切换会关闭本窗格的 CLI 并用原会话 ID 续接，ACP 优先使用 `session/resume`，仅在没有该能力时使用 `session/load`。ACP 的终端是文字输入输出，切回原生终端后可使用完整 TUI。需要可核对的进程登记、已完成的对话、空闲状态且没有草稿和未结束的后台任务。启动参数、工作目录和原有信任选项保持不变。若 ACP 恢复失败，将尝试用原生 CLI 恢复同一 ID。已有旧版托管进程不会自动重启。

### 同时处理多个请求（v0.26.0）

Chat 的请求选择器和「等你回答」使用同一份实时队列。选择请求、勾选选项后，点击提交才会回传。另一设备已处理的请求会关闭。子节点连接需要所属节点授予该 pane 的输入权限。

- **Codex** 将 pane 的审批 hook 与 App Server 当前 thread、turn 和待处理请求匹配。命令卡支持本次允许和拒绝。文件卡先列全部路径（包括移动目标），随后展示补丁。审批上下文、请求身份或完整补丁无法核对时，请打开实时终端。
- **Claude Code** 在所属 Linux 节点新建会话时，选择 Claude Code 和「结构化 Chat」。MCP 的 `create_session` 可传 `agent="claude", structured_chat=true`。该进程通过 CLI 的双向 stdio 接收权限回调，支持工具审批、带选项的提问和附带计划正文的退出计划模式请求。回调包含子 agent ID 时，卡片会显示来源。现有终端会话继续用原入口。
- **Hermes** 由前台 CLI 和所属网关核对待办。本地和 SSH 读取均按会话及网关 epoch 保存事件游标。回放位置只用于省去已读事件，每次都从网关核对未完成的请求。

使用本机回环模型和独立 HOME，可以用 `python3 tests/codex_cli_smoke.py /absolute/path/to/codex` 验证两个实际的 App Server 审批请求。测试观察器提供 pane 绑定，Codex 产生待审批命令和两文件补丁，并接收拒绝决定。

开发回归可在隔离副本运行 `python3 tests/claude_cli_smoke.py /absolute/path/to/claude`。它使用独立 tmux socket、临时 HOME 和本机回环模型服务，验证真实 Claude Code 进程收到多选回答。

### 多面共看共控（0.139.0 ACP，0.140.0 Claude 补齐）

Kimi/agy（ACP）与 Claude Code（stream-json）结构化会话由 pane 内单一 owner 持有连接，手机、Web、终端是同一会话的三个面，不另起第二个 ACP 客户端，也不用切换时关 CLI 续接。任一面发送的 prompt 都会在终端镜像回显并标注来源，工具步骤、待审批与回合结束三面可见。忙时发送进入 owner 的 FIFO 队列（上限 8）按序执行，带 `client_id` 的重复发送去重。审批只能解一次、先答生效：Chat/手机点选，或终端输入 `/a <序号>` 回答单选与审批；多选、多题在 Chat 作答。owner 事件带 `seq` 编号保留最近 500 条，客户端可用 `{"events": since}` 断线补齐；`{"cancel": true}` 停止当前回合并清队列。`capabilities.multiface` 声明每 harness 的多面能力：Kimi/agy 与 Claude 结构化同为 terminal=control、events=seq、steer 不支持（排队代替）；Codex shared 支持 steer 进当前回合；普通 TUI 终端主控、Chat 镜像。Claude 终端面可直接输入进同一 FIFO 队列，`/a <序号>` 作答、`/cancel` 发 stream-json interrupt 并清队列、`/exit` 退出；Web/iOS 的停止按钮对 Claude 结构化会话走 owner cancel 而非往 pane 发 Escape。原生 TUI 与 Chat 多选/多题作答不变。定调：tmux TUI 是更通用的底座——任何 CLI 都能在 pane 里跑、终端永远可控；结构化（ACP/stream-json/app-server）是增强层，提供 Chat 气泡、结构化审批、队列与 seq 事件，不替代 TUI、不降级终端控制。单 owner 三面同时共控是与 HAPI 本地/远程接力、Orca structured/terminal 二选一的差异点，不退回模式切换；caps 中 terminal=control 表示终端面不因结构化而降级。

### TUI 与 ACP 能否同时开（2026-12-25 实证）

| harness | 原生 TUI + 结构化并发 attach 同一会话 | 机制 |
|---|---|---|
| Hermes | 能 | TUI 主控 + gateway 旁路发送/作答，不重启 |
| Codex | 能（shared opt-in） | TUI + app-server 同 thread，queue/steer/审批 |
| Claude | 不能 attach；TUI 时 hook 审批并发 | stream-json 是独立子进程，无 attach 运行中 TUI 的入口；结构化时单一 owner 镜像终端 |
| Kimi | 不能 | `kimi acp` 是 stdio 子进程，session/load/resume 是另起进程接管，TUI 同时写会双写 |
| agy | 不能 | `agy acp` stdio 子进程，无 --server attach；--conversation 是 resume 接管 |

结论：都开 TUI 的同时，只有 Hermes/Codex 有官方旁路通道；Claude/Kimi/agy 不双写同一对话，最接近方案是单一 owner 三面镜像（终端可看可输可作答，但不是原生 TUI）或原生 TUI + hook/transcript 观察审批。`capabilities.multiface.attach` 声明：gateway/app_server/hook/owner_mirror/tui_only。

### 默认界面与切换安全（0.141.0）

设置页可为每个 harness 设默认界面（Claude/Kimi/agy：原生 TUI / 结构化 Chat；Hermes：终端发送 / 网关发送），存账号 prefs `interface_defaults`，Web/iOS 同步。新建会话默认沿用，可单次覆盖（`interface_mode`）；Hermes 网关默认在会话身份可核时自动应用，终端不关。模式切换服务端权威：`GET .../{provider}-mode` 返回当前模式、`revision`、`eligible/reason`（不 eligible 也明说原因，如旧托管进程/非本机/agy 运行中不可切）与 `blockers`（队列/待答/重发/hook 审批）；模型 sheet 恒显当前模式与切换入口，不静默隐藏。`POST` 带 `revision` 与 `on_busy`（reject 明示 blockers / wait 等排队完成 / cancel 用户明确取消队列，不静默丢消息；草稿由客户端警告）。多端同时切换服务端锁串行化，败者 409；失败尝试回滚原模式同会话续接。成功/回滚都发 `mode_changed` 事件（`GET /api/interface-events?since=`）并 bump pane `interface_revision`，各端靠既有 hosts 轮询刷新。切到终端后后台 owner/队列/事件继续，手机/Web 仍可看可控。
