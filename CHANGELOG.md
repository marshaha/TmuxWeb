# Changelog

## 0.241.4

- 修复原生 Agy 聊天室消息粘贴后未按回车的问题。兼容输入时隐藏快捷键提示的布局，逐行核对换行后的内容和当前会话，每次投递最多按一次回车。

## 0.241.3

- 修复聊天室把 shell 下运行的原生 Antigravity 误判为普通终端的问题。本机 Linux 核对 Agy 会话锁、前台进程和空输入框后才投递。新建聊天室 Agy 优先使用 ACP，保留显式原生设置。
- Agy 成员需要有效的房间读取权限。结构化会话通过 ACP 检查身份、草稿和忙碌状态，不再依赖终端最后一行。

## 0.241.2

- 手机 Web Chat 把附件、翻译设置和模型选择收进输入框左侧的「+」，翻译启用时显示小圆点。桌面端保留原有按钮。
- 修复上一轮仍在运行时，只发附件可能触发停止操作或无响应的问题。

## 0.241.1

- Web Chat 输入区改为单行布局，附件、翻译和模型选择与输入框并排，输入多行文字时自动增高。已选附件横向滚动，手机保留大触控区域。

## 0.241.0

- iOS 聊天室可查看阻塞队列的旧消息并重试或跳过。支持编辑角色提示词、选择 Bot 专属对话、确认子节点单次创建，角色发送失败可对已加入成员重试。
- iOS 的 Harness 管理支持单个或批量重启续聊时选择权限模式。切换主机或窗格后重新选择，避免沿用上个会话的授权。
- iOS 外部机器人支持查看 Slack 连接状态、合成测试和确认断开。创建与授权在系统浏览器的 HTTPS 设置页完成。

## 0.240.0

- Slack 通信支持直接在网页发起后台创建，自动配置回调、办理授权换证并识别频道与目标成员。可返回设置继续，确认目标后才启用转发。已有连接保持不变。

## 0.239.0

- 外部机器人新增 Slack 接入向导，按频道类型生成最小权限清单，分步展示授权、回调、测试发布和原线程答复。
- 在设置里复制服务器 CLI 命令，可自动创建独立 Slack 应用、配置事件回调并办理 OAuth 授权，支持从一条频道消息链接识别目标成员。保留手动接入方式。

## 0.238.0

- 外部机器人可在 Web 设置中单独连接 Slack，用频道线程收发主聊消息，支持发送测试和查看最近状态。
- 服务端校验回调签名、工作区、频道、成员与线程，分聊保持原路由。Slack 明确拒收时可从信箱领取，结果不明时保留待核对。

## 0.237.0

- 聊天室可在有整机管理权限的子节点上直接创建已安装的 harness。房主可单次确认使用子节点，保留原有的协调员授权和创建配额。
- Web 新建聊天室角色默认勾选 YOLO 完整授权，可取消。设置中的 harness 管理可对单个会话或同一工具的一批会话切换启动权限并续聊。
- 交互检测先检查前台工具与菜单信号，保留问题、必要审批及手动查看。

## 0.236.0

- 选择 Bot 加入聊天室时，为每个房间分配独立对话和工作目录，沿用 Bot 的配置和记忆。重试时校验完整 Chat 身份，禁止误投到私聊。
- 成员搜索合并同一个 Bot 的多个窗格，标记房间专属对话和旧会话。保留已有成员、投递队列和普通窗格绑定。

## 0.235.0

- 聊天室支持在加入或新建会话时编辑角色提示词、开通基础权限并投递成员名册。现有成员可单独分配角色。
- 允许房主的角色提示作为已验证空会话的首轮输入。普通消息保留原生会话核验，直送文本同步最新名册。

## 0.234.0

- 聊天室向已授权的内部 Bot 直接提交文本和限量增量背景，省去额外取信。附件和超限消息保留按序号读取。
- 收件 Bot 回复指定序号时确认对应直送消息，区分提交与接单。

## 0.233.0

- 聊天室成员接单时自动获取限量增量背景，保留任务原文和附件，避免把历史消息再次当作任务。
- Web 在排队消息下显示需要核对的旧投递，可展开查看并单独重试或跳过。补充 Kimi 新会话提示。

## 0.232.3

- 聊天室在核对成员和输入框期间遇到服务重启会自动恢复排队。已进入发送阶段的消息仍保留待核对状态，防止重复执行。

## 0.232.2

- 修复 Codex 的 Bot 目录换行后聊天室误判空闲输入框的问题。通过实时光标、空输入提示和窗格身份核验后继续投递。

## 0.232.1

- 修复 SSH 访问 Bot 时误查主机默认会话的问题。聊天室自动核对 Bot 身份和原生会话，沿用已有授权，无需重新添加成员。
- 等待连接和重试耗尽分别显示进度和操作提示，避免重复要求已开始对话的成员初始化。

## 0.232.0

- iOS 增加协作对象、往来记录和按时间排列的回执。打开聊天先取最近 40 条，较早记录按需分页读取，并限制本地缓存。
- iOS 聊天室支持成员授权、附件上传与预览下载、翻译、头像和投递状态。草稿按账户、服务器和房间隔离。
- iOS 分享访客页限制读取条数，分享被撤销后清除相关内容。

## 0.231.5

- 修复手机键盘遮住聊天室成员搜索的问题，保持搜索框和匹配结果可见。
- 成员退出或移除后从名册和提及列表消失，保留历史消息并允许重新添加。删除 Bot 后同步刷新管理和绑定列表。

## 0.231.4

- 在聊天室成员旁直接授权或撤销，按房间隔离。替换时旧凭证在新配置就绪后失效，无需复制密钥或重启会话。

## 0.231.3

- 聊天室复用 Chat 的分块附件、预览下载和翻译功能，支持自定义 Bot 和房间成员头像，气泡按发言人着色。
- 普通聊天附件使用绝对路径。聊天室文件按房间独立存放，接收端先校验共享路径，必要时通过 relay 分块传输，校验通过才签收。
- 桌面 Chat 与聊天室并排显示，切换对话、成员和设置时保留草稿。成员选择显示 Codex、Kimi 等工具名称。
- 标出尚未初始化的会话和缺少的读取授权。成员准备好后可重新检查原投递队列，不重复建单。

## 0.231.2

- 网页切换会话、预取和刷新只请求最近 40 条。向前翻页按游标每次最多取 40 条，最多展开 500 条。提供同一套分页接口供 iOS 接入。
- 限制大文件倒读、远端缓存和浏览器本地会话缓存的大小，修复 Hermes 刚好读满一页时无法继续翻页的问题。

## 0.231.1

- 同一个窗格通过 SSH 和联邦两种方式接入时，往来记录和协作对象按唯一匹配的在线窗格合并，保留原始收发方向。

## 0.231.0

- 带 Python 3 的 SSH 节点按可见消息回读 Codex 大会话，保留增量跟读。大量工具输出不再挤掉可上滑加载的早期聊天。
- 网页顶栏的协作记录可切换往来记录、协作对象和操作日志。宽屏停靠在右侧，按发送时间显示多次往来与方向。

## 0.230.1

- 网页 Chat 将发出的协作回执按发送时间插回对话，按调用编号去重。当前时间范围以外仍在处理的协作可展开查看，旧回执不再堆在最新回复下方。

## 0.230.0

- 宿主可按会话和通知编号批量归档无需答复的历史通知。归档从待领取列表和重连补投中移除，保留原任务、文件及领取记录。
- 外部机器人交互记录新增已归档通知筛选，任务结果与通知归档分别显示。

## 0.229.0

- 外部机器人可同时监听指定分聊，领取响应丢失时可用原 claim_key 安全重试。任务查询增加信箱领取状态与时间。
- 任务通知与慢主机探测独立执行，任务提交和完成后立即唤醒调度器。缩短旧版异步回复检查间隔。
- 服务更新时中断的收信长轮询返回重连提示。客户端重新连接 MCP 即可获取新增参数。

## 0.228.0

- 外部机器人分会话信箱优先列出最新通知，支持按原任务编号查找。翻页时原样回传 next。主信箱保留先进先出顺序。
- 通知和任务查询直接提供完整答复、错误和已发布文件的编号、大小、摘要。过期的领取凭证不能提交回复。
- Relay 自动核对绑定会话的任务活性，执行方无需定时上报。重新连接 MCP 获取新的路由和结果提交指令。

## 0.227.0

- 聊天室唤醒只发序号和成员信息，正文通过 room_read 按需读取。成员接单时可显式确认开始，单纯提交不会改动已读位置。
- 会话身份未确认、原生状态忙或等待人工处理时延后投递。保留现有 tmux、Bot 和结构化客户端模式。
- 房间授权创建会话必须提供幂等键。重复消息编号更改正文、收件人或回复目标时明确拒绝。使用新参数前请重新连接 MCP。

## 0.226.8

- 从接收方返回发送方时，如果聊天已压缩且无法定位原消息，仍会显示并定位到对应回执。
- 优化协作消息历史轮询，记录未变化时只读取编号和版本。并发更新时，版本和消息内容来自同一个数据库快照。
- 缩减状态查询中读取的长文本，保留完整文件路径。已核验的 relay 回执可复用，消息内容或绑定变化后重新核验。

## 0.226.7

- 主页搜索框获得焦点时自动收起悬停预览，避免遮挡动态列表。手动固定的预览保持打开。
- 主页的动态、收藏和最近访问卡片更紧凑，悬停时保持原位。顶栏改用不透明背景，窄屏保留紧凑间距。
- 状态标签和搜索焦点框跟随主题配色。运行标记保持常亮，开启「减少动态效果」时缓存提示停止闪动。

## 0.226.6

- Web Bot 侧栏在桌面上排得更紧凑，触屏保留 44 像素点击区域。待答和运行标记更易区分，深色主题打开管理窗口时背景变暗。
- 主机列表支持条件请求。内容未变时只返回 304，减少重复传输和压缩。主机刷新后立即淘汰旧结果，较慢的目录请求不会覆盖新数据。

## 0.226.5

- 聊天轮询只查询目标窗格，减少多会话主机上的进程扫描和远程往返。等待状态直接读取已定位的会话文件。
- Claude 在原窗格切换会话后会重新确认记录归属。即使进程号和消息编号相同，也不会沿用旧会话的签名。

## 0.226.4

- Web「最近」和「等你回答」在桌面上显示更紧凑，触摸屏保留原有点击区域。提高置顶信息、未读提醒和状态文字的对比度，深色主题下打开抽屉时背景变暗。

## 0.226.3

- Web 聊天和多窗口预览中的附件更紧凑，移除按钮完整显示，上传失败提示在浅色和深色主题下更清晰。开启「减少动态效果」时缩略图占位保持静止。

## 0.226.2

- 加快对话记录、联邦对话和主机列表的 JSON 响应，减少多人同时读取长对话时的重复处理。特殊类型和内部字段仍沿用 FastAPI 的转换与过滤规则。

## 0.226.1

- 新建交接目标时会等待主机列出对应会话。等待期间禁用预览，手动选择其他目标或取消后，迟到的响应不会覆盖新选择。

## 0.226.0

- Web 和 iOS 侧边栏在 Bot 右侧新增「聊天室」。可邀请会话、查看成员、回复消息和检查投递状态。普通消息静默记录，只有明确提及才会唤起对应成员。
- 使用宿主密码登录后可管理房间、暂停自动讨论或撤销成员授权。MCP 通过房间专用凭证参与，创建新会话需单独授权并遵守主机与工作目录限制。
- 本次发布同时包含交接界面、自动快照去重和最近使用的分页排序。

## 0.225.0

- 横向分页栏（Web/iOS）：标签按最近使用排序，最近使用的在最右边（A→B→C→A 变 B、C、A）；服务端 tabs 管成员、recent 管顺序，两端 load/sync 按 recent 重排（去重、过滤非成员、缺失成员前置），飞行中的本地激活/移除不被迟到同步覆盖，十个上限淘汰最旧，关闭左/右/其他跟随可见顺序；只有用户激活才更新最近使用。
- iOS：🤝 交接按钮左侧加 Web 同款折叠/展开分页栏按钮，删除横屏条下方的下拉箭头把手；分页栏竖屏/横屏都显示在标题行下方（默认展开，折叠状态跨旋转保留），激活时自动滚到当前标签；侧边栏 chips 同序。DSH 会话不在分页列表内，不显示该按钮。
- 修分页栏双击目标漂移（Web）与并发同步乱序（iOS）：Web 指针手势期间冻结标签视觉顺序（关闭留同宽占位），首次激活立即生效、手势结束后重排并 reveal，双击不再点中滑入的标签或关闭按钮；键盘/长按/异点快点不变。iOS 改为一个共享串行 sync owner：稳定 key 意图按序发送、失败保留同 key 重试、只确认已提交批次并重放后续意图、接受另一设备清空（当前对话不关）、首跑 seed 与权威清空区分、onAppear 不再记录访问。

## 0.224.1

- 会话快照增量去重：自动布局快照与同 boot 最新一份的恢复相关状态（会话/窗口/窗格身份、布局、尺寸、工作目录、harness、原生会话 ID、标签、活动窗口、焦点、恢复资格）完全相同时，只刷新其确认时间并复用原编号，不新建快照包、不占保留份数。手动保存（含无标签）与历史/数据库备份仍是独立恢复点，跨 boot 不去重，before_boot 不被覆盖；最新包损坏时照常新建。指纹只算规范化布局状态，不哈希对话记录、不扫数据库。

## 0.224.0

- 交接界面重排（Web/iOS 同步）：交接方式、摘要模型/压缩会话、交接请求、预览交接与确认在上，目标会话搜索筛选限高并放最下面（Web 列表限高滚动，iOS 只渲染前 8 个匹配、搜索收窄）。目标区新增「新建会话作为目标」：复用主机新建会话界面选主机与 harness，创建后只选为目标、不自动发送，来源/请求/方式保留，目标变化作废旧预览并撤回同意。
- 摘要模型扩充：APIRouter 可信线路内置别名 DeepSeek Flash（默认）/DeepSeek V4 Pro/GLM 5.3（均经合成摘要验证；glm-5.3-flash 当日 429 未上架）；`TMUXWEB_HANDOFF_MODELS` 新增 `{"router": true, "model": "..."}` 条目引用同一可信线路，无需复制密钥，原 HTTPS 条目兼容不变。

## 0.223.4

- 外部机器人可从原会话的信箱通知直接读取完整回复或错误。已发布的文件附带 file_id 和 SHA-256，可用原 chat_id 和 request_id 补查。撤销授权会清除对应的结果通知。

## 0.223.3

- Web 聊天的「引用」按钮改用带双引号的圆角对话气泡，与 iOS 风格一致，图标随主题变色。

## 0.223.2

- 修 iOS Muse 账号 headless 开关报 404：0.222.0 扩展中心新增的请求构造与通用 extRequest 同名，单参调用（Muse 账号/设置、主机 agents、models、skills 等 GET）被重载劫持、路径误拼 /api/extensions/v1/ 前缀。扩展中心构造改名 extCenterRequest，契约测试钉住 extRequest 只能有一个定义。

## 0.223.1

- 修正 Muse 设置 headless 文案（Web/iOS 同步）：只有 Noise 才能直连 side chat 并产生原生轮次，headless 只是 worker 无浏览器运行的方式、不是另一条直连通道；开关改名「启用 Noise 直连（headless worker）」，账号开关改「Noise 直连」，关闭时明示账号 side chat 不能直连。API 字段 `headless_enabled` 不变。

## 0.223.0

- 扩展中心上架 8 款新内置主题（深色：墨蓝、紫夜、曜石、晚霞；浅色：樱粉、抹茶、纸墨、海盐），连同松林、晴港共 10 款主题加「引用与复制」动作，全部通过配色对比度校验，已有数据库升级自动登记。
- 扩展中心做分类（Web/iOS 同步）：按 kind 与 theme.base 派生「全部 / 深色主题 / 浅色主题 / 动作」筛选按钮，可与页签、搜索叠加，分类标签可搜索；「发现」页全部时按组显示并带计数。清单格式 v1 与签名目录兼容不变。
- Web 扩展中心入口美化突出：插件页顶部改为全宽精选卡（图标、主题·动作副标题、迷你色板、箭头），主题卡片加色板条预览；保留原预览、安装、启用、回滚流程，插件启用数单独显示，隐藏缺失的版本号，键盘切换分类后保留焦点。

## 0.222.1

- 修 0.222.0 编译失败：安装预览 sheet 的 ExtPlan 缺 Identifiable、文件导入回调为单 URL。

## 0.222.0

- iOS 适配插件扩展中心（Web 自 0.198.0 已有，此前 iOS 无入口）：设置 → 插件顶部「扩展中心」入口（带已启用计数），发现/已安装/更新/开发者四页与 Web 同形态——搜索、安装计划预览（权限/配色/SHA-256，确认后默认停用）、启用/停用、应用主题（写共享偏好，Web 跟随；iOS 按内置主题同规则只取强调色与明暗）、回滚/卸载确认、本地清单与签名目录导入、在线同步、操作记录。启用引用动作后 Chat 消息底部出现「引用」按钮（与 Web 一致，复制全部始终可用）。

## 0.221.1

- iOS 补齐 0.221.0 Muse 直连管理（此前只有 Web）：Muse 账号页顶部「Muse 直连 · 添加 Muse / 管理密钥」折叠区，添加并签发独立密钥、可选绑定未配置 Webhook 的外部机器人、轮换/重新签发（撤销后可重新绑定）/撤销带 revision 守卫，密钥仅显示一次（复制后点完成清除并解除变更锁定），与 Web muse-accounts.js 同形态。核查 main 0.218.0–0.220.0（主页按项目分组/清空撤销、MCP 调用列表、外部机器人改名/邮件通知开关）iOS 已随各版适配；插件商店服务端与 Web 均不存在，无可移植面。

## 0.221.0

- Muse 虚拟会话支持独立密钥与外部机器人绑定。在线通过 WSS 推送，离线可通过信箱领取或重连补发。

## 0.220.0

- 外部机器人可单独开关邮件通知。默认关闭，保留既有设置，暂停时取消旧邮件重试。Webhook、MCP 和 HTTP 收件不受影响。

## 0.219.1

- 设置中点击外部机器人名称旁的铅笔即可原位编辑，保存或取消后收起输入框。

## 0.219.0

- 主页仅展示发布动态的项目和会话，支持按组清空和撤销。可展开查看近 24 小时 MCP 调用，外部机器人支持修改显示名称，保留原编号、密钥和接入地址。

## 0.218.0

- Web 和 iOS 主页按项目展开会话与进度，重复提醒合并展示。支持一键清空全部已发布卡片并撤销，新到的动态不会被误删。

## 0.217.1

- 修 CI：test_ios_debug_server 的 swiftc 编译清单漏 SplashQuoteLogic.swift（0.213.2 起 main.swift 引用），与 test_ios_focus_logic 清单对齐。

## 0.217.0

- iOS 远程调试允许局域网接入（用户 2026-12-29）：来源放行局域网（RFC1918、链路本地、ULA）与 tailnet，公网/loopback 仍拒绝，Bearer token、默认关、只读、限流不变；设置开关改名「远程调试服务（局域网 / tailnet）」并明示局域网明文风险；ios-debug-mcp 封装同步放行局域网地址（公网仍拒绝发 token）。
- iOS Harness 管理主机改列表选择（同 Web harness-host 下拉）：Picker 列 tmux 主机（排除 Muse/WorkBuddy 账号行），切换即重新查询，不再手动输入主机 id。
- iOS 新建分享的分享对象改搜索筛选列表：复用侧边栏搜索语法（PaneContentSearch 多词 AND、#N 精确编号、短语/通配、简繁变体，同一 haystack），点选 pane，不再手动输入 pane id；已选有回显，列表截断 50 并提示总数。

## 0.216.0

- 外部机器人可通过原会话与任务领取文件，宿主 send_file 支持回传，机器人用 get_file 或同源鉴权下载。支持 SHA-256、续传、撤权和过期清理。

## 0.215.0

- 改名用户可见文案：「主机与直连」→「主机管理」（iOS 设置入口、Web 设置菜单）；「联邦」→「子节点」（iOS 子节点 tab/子节点令牌、内容搜索路由标签、Web 子节点区/主机图标/搜索路由、子节点连接只读提示、服务端错误文案、README/docs）。内部标识符/文件名/协议字段（federation.py、fed_*、kind=fed）不变，改名契约测试钉住可见面。
- WorkBuddy 多账号 UI 对齐 Muse 账号页（iOS/Web 同步）：账号行 = 名称粗体 + 右侧启停开关 + 灰色状态行（id/登录方式/任务数/连接状态）+「编辑 检测连接状态 删除」小按钮，下方「添加账号」区不变。后端 accounts 注册表加 enabled（默认启用、旧数据兼容），PATCH 支持 enabled；停用账号不出现在主机列表、不可新建任务（409 明说）；新增 POST /api/workbuddy/accounts/{id}/probe 真实探活（清缓存真拉模型列表，返回 ok/state/detail 并落 last_probe，不回显凭据）。

## 0.214.1

- 修 0.214.0 iOS 编译错误：Cookie 导入视图与 API 模型同名 WorkBuddyCookieImport 重声明（#614 exit 65），视图改名 WorkBuddyCookieImportRows，静态契约钉住。

## 0.214.0

- WorkBuddy 多账号 UI 与 Muse 保持一致（iOS/Web 同步）：单个「账号」区紧凑行（名字+状态一行+编辑/刷新状态/删除），逐账号改名/登录/Cookie 导入/删除收进编辑 sheet/弹窗；添加区即登录区（名字+Headless 登录主按钮，添加即登录，只添加为备选），Cookie 导入折叠为备选登录方式；用词统一「账号」。iOS 设置页拆独立文件 WorkBuddyAccountsView.swift 与 MuseAccountsView.swift 对位，静态契约钉住两面形态。

## 0.213.4

- 修 iOS 插件列表 WorkBuddy 名称错行（尾字母 y 被挤到第二行）：名称单行优先布局，齿轮行隐藏列表箭头。
- 关闭/开启插件后主机列表立即刷新（iOS 侧边栏、Web shell/console），不再等 20 秒轮询或重启才消失/出现；WorkBuddy 账户添加/改名/删除/登录后主机行同步即时跟随。

## 0.213.3

- 修 iOS 编译错误：chatAttachmentData 缺 return（#614 exit 65）。

## 0.213.2

- 修 0.213.0 引入的 iOS 编译错误：chatAttachmentData 缺 return（#614 exit 65），附件预览包随此版出。

## 0.213.2

- iOS 启动页名人格言：冷启动覆盖显示每日格言，设置 → 通用 → 外观与侧栏可设停留时间（默认 3 秒，0 关闭，最长 10 秒）；倒计时结束自动跳过，点击任意处强制跳过，右上角显示跳过倒计时。格言只是覆盖层，内容在下面并行加载，不拖慢启动；回前台不重播。

## 0.213.1

- 附件点击可预览下载（复用其他 Chat 的 FilePreviewView）：Muse 生成文件 chip（remote_files，md 此前只显示「点击下载」进分享页）、历史附件 chip、pane 上传附件 chip 点按统一进共享预览——图片/md 渲染与源码/html/pdf/视频/文本预览，预览页工具栏可下载分享，长按 chip 直接分享/保存；交付文件 md 改渲染显示。静态契约钉住三面接线。

## 0.213.0

- WorkBuddy 多账户：插件设置（Web/iOS）可添加更多账户、逐账户 Headless 登录/cookie 导入/改名/删除，凭据、模型、任务按账户隔离（默认账户沿用旧文件，新账户独立目录）。主机列表每账户一行（登录了即使零任务也显示，修此前刚登录不在主机 list 的问题），账户名即主机名可重命名，行上可新建该账户任务。iOS 补 WorkBuddy chat provider（此前回落 dsh 点开 404），任务按账户分组显示。

## 0.212.5

- 删除旧 WorkBuddy 浏览器方案残留：侧边栏插件页按钮与静态页、截图/输入转发与 worker 重启路由全部移除，登录只走设置齿轮（Headless/cookie），任务只在主机列表出现；robo 旧 Kasm Chrome 服务与浏览器 profile 一并清理。

## 0.212.4

- 修 GitHub CI 7 例：python-multipart 进 requirements（WorkBuddy 附件上传 request.form() 缺它即崩）；iOS Keychain 用 canImport(Security) 平台门控、非 Apple 平台内存兜底，纯逻辑用例可在 Linux swiftc 编译运行，debug 用例编译清单补齐 WidgetLogic/Keychain/AccountProfiles；codex 新会话测试子进程改 prctl 改名（复制 sleep 在多调用 coreutils 上以 unknown program 'codex' 立即退出）。

## 0.212.3

- 增量发布未更改控制台脚本时，按目标节点现有脚本校验。缺少脚本时在打包阶段停止。

## 0.212.2

- 联邦会话收到的回复恢复「翻译」按钮。子节点未声明翻译能力时由主机为已有对话提供翻译，保留明确禁用和各会话的翻译设置。

## 0.212.1

- 修 WorkBuddy 设置 403：iOS 齿轮与 Web 齿轮的写请求（Headless 登录/取消/cookie 导入）没带服务端 CSRF write_guard 要求的 `X-Tmuxweb-Workbuddy: page` 标记头，点登录即报「请从 WorkBuddy 插件页面或控制台 Chat 提交」。两面写请求统一带标记头（iOS 经 wbWriteRequest），服务端提示文案补「设置」，静态契约钉住两面标记头。

## 0.212.0

- 插件系统支持嵌入原生设置：插件在 plugin.toml 声明 `[settings] native = "<id>"`（可选 title），`/api/plugins` 透出声明，iOS「插件」列表每行出现齿轮，点进原生设置页（未知 id 显示升级占位，不留死按钮）。WorkBuddy 登录入口进设置（状态/Headless 授权/cookie 导入兜底），Muse 账号从设置顶层挪进 muse 插件齿轮，智能翻译齿轮改为同一声明驱动（去掉特判）。Web 同步：WorkBuddy 注册进插件设置齿轮（此前只有 muse/translate 有），登录面板与 App 一致。

## 0.211.1

- Chat 直接复制原文并显示「复制成功」，失败时可手动复制。启用引用扩展后，独立「引用」按钮可一键追加到草稿。

## 0.211.0

- 最近按项目和 Bot 分组，列出项目的所有当前成员，标出每组最近访问的会话。Bot 手动名称与自动话题按主机和分 Chat 身份保存，恢复时识别自动编号。
- 待办按当前分类搜索，支持简繁、组合词、会话编号和时间。双方往来合并为可折叠的组，时间显示到秒。
- 快照主机选择器显示连接状态，离线时禁止保存，刷新后可重新检测。设置内的确认对话框改为紧凑布局。

## 0.210.1

- WorkBuddy token 刷新查漏补缺（对照开源 workbuddy2api）：刷新三重单飞——进程内锁 + `token.json.lock` 跨进程文件锁（持锁做网络刷新）+ 回读采纳（TokenStore 按文件 stamp 察觉外部轮换、等待者醒来采纳新 token、刷新失败也回读），防旧 refresh token 并发轮换吊销整个家族；刷新提前量 5→10 分钟，响应缺 expiresIn 时保留旧过期时间防刷新风暴。auth 路径出站身份对齐官方桌面端：三段式 UA `WorkBuddy/<v> WorkBuddy AI/<v> CLI/<cli>`（版本环境变量可覆盖）+ Origin/Referer/X-CodeBuddy-Request + 按 uid 稳定派生的 X-Machine-ID/X-Session-ID 指纹；console 网页 REST 仍浏览器 UA 不变。

## 0.210.0

- WorkBuddy Headless 登录（类 Muse）：官方客户端 state 轮询授权——插件页点「Headless 登录」生成授权链接，用户在自己浏览器用 Google/GitHub/X 等完成登录，服务端自动拿到 Bearer token（探活 /console/account 通过才落盘 token.json 0600，到期自动刷新、单飞轮换），不用再导出 cookie，也没有常驻浏览器。cookie 导入保留为兜底，token 失效自动回退 cookie。
- WorkBuddy cookie 静默续期：REST 请求手动跟随同域 302 链并逐跳收集 Set-Cookie（此前 urllib 默认跟随会丢中间跳的新 session），过期网关 session 可凭 Keycloak SSO cookie 自动换新；POST 重定向/落登录页明确报 401。

## 0.209.0

- WorkBuddy 插件纯 headless 落地：零浏览器、零常驻子进程，任务/对话/模型/附件走站内 REST + ACP（进程内执行）。登录改 cookie 导入（0600 落盘、Set-Cookie 合并保鲜、过期自动剔除），无 cookie 时默认启用但显示未登录；截图/输入转发接口返回 501 说明改用 cookie 导入，旧重启路由改为清连接/模型缓存。
- WorkBuddy 任务进入控制台 Chat 与侧栏分组（独立 WorkBuddy 组，不进 dsh 组）：可打开、发送、附件、切模型、停止、改名、归档；relay peers 遍历全部 chat provider，`#编号` 寻址与 ask 可用。

## 0.208.0

- 每台主机分别配置两种手动快照的保留份数，默认仅快照 10 份、含聊天记录副本 5 份。仅在成功保存后清理同类超额快照，不影响定时快照和重启前保护。
- Chat、主页和多窗口侧栏新增独立「最近」视图。固定会话优先，显示主机、窗口编号、所属项目和 Bot，支持按名称、编号和归属筛选。
- 「待办」与 Bot 同列。待处理问题与文件申请、委派任务、会话动态分开展示。打开抽屉时回到待处理，已读后保留仍待处理的数量。

## 0.207.1

- 修复 iOS 多账号切换后服务器列表不切换：主界面身份按账号 profileId 重建，侧边栏主机列表、轮询、当前会话与标签全部随新账号刷新（此前 SwiftUI 复用旧 @State 与旧 client 的轮询任务）。
- iOS 启动/空画布不再显示「从侧边栏选择一个会话」，改为每日格言（按自然日轮换，全天同一条）。

## 0.207.0

- 大壮评审 0.199–0.206 落实：翻译结果标明引擎（模型/Harness/免费接口），回退时 Web 与 iOS 可见「已回退至免费接口 X」（iOS 预览页与译文下小字）；服务端响应新增 engine 字段。
- receipts 去重终态：关闭跟踪只标记 delivery=closed，不再覆盖终态或丢弃 reply，重复关闭幂等；终态重放不重复记日志，外部通知原子认领防重复。
- Muse 账号同步健康：last_success_at/连续失败计数/超时告警（连续失败 ≥3 或 600s 无成功），账号列表与 Web 设置可见，告警只记一次日志、成功清零。
- Python 3.11 核查：全仓语法 feature_version 3.11 通过，无 3.12+ API；生产解释器 3.11.9 回归验证。

## 0.206.1

- 修复 0.205.0 设置折叠改造误删 SettingsView 结构体头导致的编译失败（#614 exit 65），恢复彩色图标行与设置状态声明。

## 0.206.0

- 修复 Muse side chat 顺序与官方网页不一致、main chat 丢失：服务 PATH 缺 ~/.local/bin 时 headless worker 找不到 node，账号同步静默停止，remote_kind/remote_order 永不落盘。node 发现增加 ~/.local/bin 等兜底位置。
- 排序真相改为上游官方列表位置 remote_order（主聊置顶，其余按官方顺序），最后使用时间只作同位/无位置行的次序；服务端、Web 两面、iOS 三面一致，本地发送即时置前。

## 0.205.0

- iOS 设置与 Web 一致默认折叠：顶层只显示分组菜单行（通用：外观与侧栏/会话与分享；账号与服务器；主机与连接；插件与 Bot；Agent 调用；系统：修改密码/导入导出/服务器信息/日志反馈/系统诊断与 MCP 调试），点击推入下一级菜单，不再把主题、布局、默认会话界面、推送、账号列表和诊断项展开在设置首页。功能入口一个不少，轮换 token 确认框随按钮移入诊断页。

## 0.204.0

- 设置 → 外部机器人 → 交互记录与任务。宿主可按会话、请求编号、关键词或状态筛选，展开查看任务、双向消息、回执、错误和产物。
- 执行完成和机器人领取分别显示。仅查看不消费信箱，保留新的单向消息正文及任务投递、接单时间。

## 0.203.0

- iOS 设置对齐 Web 风格：彩色圆角方块图标底块（复用 Web 配色）、顶部「通用」组收纳主题/布局/默认会话界面/推送、主机与直连/子节点接入/公网地址与插件/外部机器人/委派按 Web 粒度拆分入口、邮件通知归入插件与 Bot、退出登录底部居中红色。
- 修复多账号点击「添加账号」退出设置：添加账号与修改密码改 NavigationLink 推入（不再在 fullScreenCover 内的 Form Section 上挂 sheet），删除账号确认框改锚定具体行；添加成功后自动返回。

## 0.202.1

- 修复结构化编译回执未被接收导致后续任务阻塞的问题。支持对象、数组答复和可选构建备注，按原生会话与回执标记回查历史。
- MCP 和 HTTP 任务状态提供队列位置及阻塞原因，外部机器人无法读取前序任务的身份或内容。

## 0.202.0

- 精简免费翻译设置，增加服务商连接测试和译文来源提示。公开接口回退默认关闭，需要单独启用，绑定冲突时不回退。
- 修复部分免费服务丢失 Markdown 标题与列表标记、外部 Bot 翻译参数不匹配的问题。

## 0.201.0

- 翻译自动回退免费渠道：未定义模型/Harness/Bot 或主引擎异常时自动改用免费接口（默认 Google2，可指定其他免费渠道，也可只指定免费渠道）；每次回归探活五家免费节点连通性。

## 0.200.0

- DeepL Free 改用官方扩展/iOS 的 oneshot 端点（匿名 Authorization: None），旧 JSON-RPC iOS 伪装已被服务端强制升级拦截；双向实测通。

## 0.199.0

- 翻译新增免费接口引擎（KISS Translator）：Microsoft / Google / Google2 / Yandex Free / DeepL Free，无需密钥，设置中折叠选择；Web/iOS 同步。

## 0.198.0

- 修复 Codex 长记录、题目折行或窗格改名后待答卡片缺失。首读未匹配时自动复查一次，已中断或已回复的旧题不再提示去终端作答。
- 新增扩展中心，支持声明式主题与消息动作、本地导入、签名目录、安装预览、版本回滚和审计。安装后默认停用。
- 按当前会话和消息校验引用操作，主题沿用账号偏好。修复插件路由停用、加载失败残留注册和 MCP 工具重名问题。

## 0.197.0

- iOS 多账号登录与切换：可保存多个服务器/账号（同服务器不同凭据可共存），设置页与登录页点按快速切换、左滑删除、添加账号可命名；凭据按账号存 Keychain，旧单服务器配置自动迁移为第一个账号。切换失败保留原账号，缓存按账号隔离。

## 0.196.4

- 外部机器人接入说明、OpenAPI 和 MCP 区分机器人发起任务与执行方另发通知。机器人误传执行方专用的 `in_reply_to` 时返回具体用法。补充双向 MCP 回归，验证进度通知和最终结果只进入原会话。

## 0.196.3

- 外部机器人可复制的接入说明、MCP 工具和 HTTP 文档明确公共信箱与会话回信的区别。约定由机器人端配置唯一的主聊收件入口，禁止按安装窗口或当前窗口推断路由。服务端投递规则保持不变。

## 0.196.2

- 联邦子节点按实际文件和输入权限显示本机窗格的 Chat 附件入口。分块上传传递完整大小，校验偏移，避免后续分块覆盖前文。
- 手机侧栏收起时立即释放触摸与焦点，避免关闭动画被打断时误挡左上角菜单和输入框。打开侧栏时同步恢复键盘布局。

## 0.196.1

- 设置中的每个外部机器人都能随时查看和复制使用说明，包含多会话委派、收件及回报示例。说明不含 Bearer 密钥、Webhook 签名密钥、回调地址和通知邮箱。创建时可单独保存两种密钥。

## 0.196.0

- 外部机器人通过 MCP 或 HTTP 发起任务必须传入原会话的 `chat_id`。任务、回执、状态查询和信箱领取按会话匹配。旧版未标记的任务仍在独立的公共信箱中，客户端升级后请重新加载工具列表。
- 支持执行方通过 `send_agent` 带原 `chat_id` 与 `in_reply_to` 回报，核对原任务、授权和执行会话。修复任务完成后长轮询可能持续空转的问题。

## 0.195.3

- 统一设置按钮、导入控件和触控间距。Muse 选择导出文件后仅显示文件名，支持移除和重新选择。
- 联邦节点的 TS、局域网、CF 改为等宽分段控件。修复点击不切换和误标 SSH 的问题，按服务器保存的优先顺序展示地址，切换失败保留原选项。

## 0.195.2

- Muse 后端和账号选项改用同行开关。导入的分享改为分组表单，统一链接、显示名称、导入按钮和列表的样式，窄屏保留完整触控区域。

## 0.195.1

- Codex 单条命令审批合并为一个提交按钮。选好后确认，仅发送一次对应按键（Y 仅本次、P 记住前缀、Esc 拒绝）。多个待审批请求仍按请求编号提交。

## 0.195.0

- 设置内的默认会话界面下拉框等宽对齐。主机列表、联邦子节点、分享管理、快照与休眠都在详情区内切换。外部机器人支持按名称或编号筛选，逐级进入单个机器人和 Relay 权限，返回时恢复列表位置。
- 修复已授权切换模型的分享访客看不到模型选择器的问题。

## 0.194.0

- Muse side chat 排序 stamp 不再回滚（0.193 续）：排序 stamp 与历史导入水位共用 `remote_updated_at` 时，list-only 刷新/延后或失败的历史导入会把 stamp 回滚，刚用过的对话顺序不更新。分离为排序 stamp（永远推进）+ `remote_history_at` 导入水位（成功才推进、延后仍重试）；服务端 chat_sessions 下发 `remote_updated_at`，Web 两面与 iOS 组内按 stamp 降序（稳定排序）。

## 0.193.0

- Muse side chat 排序与官方客户端一致（按最后使用时间）：worker 保留上游 sessions.list 顺序（order）并补 last_activity/last_used 等时间戳别名；服务端侧边栏主聊置顶、其余按 remote_updated_at 降序、同戳/无戳按上游顺序；本地发送即 bump 最后使用时间，不等下次同步。Web/iOS 保序渲染无需改。

## 0.192.0

- Muse 文件交付真根因修复（0.190 只处理正文 sandbox 链接，真机 Gnoix IPA 仍只显示文件名）：live history 实证文件交付是独立 `delta.presentation` 事件，`payload.kind=file`、`data.file.path=sandbox://workspace/...`，display_text 只有裸文件名。worker 新增 extractFiles 提取结构化 files（history 行 + send done 帧，fallback_text 兜底），服务端 sanitize 后合并进 remote_files 并清除裸文件名文本，存量消息下次 sync 原地补 chip。

## 0.191.0

- 设置按通用、主机与连接、插件与 Bot、系统分组。桌面左右分栏，手机逐级进入并返回原位置，插件配置沿用同一导航。合并偏好读取，主机地址和子节点授权改为按需加载。
- 修复极简布局中更多操作列表为空，以及缓存先显示时翻译权限到达后按钮仍缺失的问题。

## 0.190.0

- Muse chat 附件呈现实际文件（真机：IPA/md 只显示文件名、没有文件）：根因是 muse 交付文件以 markdown sandbox 链接 `![name](sandbox://workspace/...)` 写在回复正文里，history 导入与 settle 只带 text/widgets，Web/iOS markdown 渲染只剩文件名。服务端提取 sandbox 链接为结构化 `remote_files [{name,path}]` 并剥除标记（路径 jail workspace/、穿越不提取、描述性标签保留为正文），存量消息下次 history sync 原地刷新补上；Web/iOS 渲染文件 chip 接会话文件网关（files/download 下载、files/raw 预览，图片缩略图+全屏，md/txt/pdf 预览链接），增量签名纳入 remote_files 防旧行不刷新。

## 0.189.1

- 外部机器人授权选择器保留联邦别名，打开时刷新目录，目录更新后自动重筛并保留已选目标。完整别名精确匹配，授权仍使用直属编号。iOS 同步支持搜索别名。

## 0.189.0

- Relay 窗格任务持久化，支持同号重试、忙时排队、执行端心跳、不可覆盖的结果和续等。MCP、HTTP 与 CLI 共用状态，结果写入与通知发起方的记录一起提交。用法见 [Relay 任务](docs/relay-tasks.md)。
- 同一窗格的直属编号和联邦编号可交叉搜索，外部机器人选择器仍只授权经过校验的直属目标。

## 0.188.0

- Relay 编译错误及时回传（用户问「#614 报了编译错误，有没有及时返回给 muse」）：查 robo agent_calls.db 实证此前没有——编译 relay ask 几乎全是 600s 超时、reply 为空（0.170–0.184 连续 timeout），agent 已报错/idle 或卡在等输入时也要等满超时，超时 tail 只有 60 行且 CLI 拿到 tail 却不打印，409 busy 不带 tail，超时后晚到的标记回复无人回收。修：relay.ask 新增提前 no-reply 判定（turn 跑过后 pane idle 且画面稳定 15s / 卡等输入 30s / 从未开始 90s，立即带 200 行 pane tail 原文返回，reason=idle/blocked/unstarted）；超时/提前返回后服务端后台盯标记 30 分钟，晚到回复落 call 记录可轮询 `GET /api/agents/calls/{id}`；504/409 响应带 tail+call+reason（HTTP 插件、MCP pane_tail、锁占用 409 均带 tail）；relay_client CLI 错误打印 tail 原文+call+reason，新增 `result <call> --wait N` 轮询晚到结果、`ask --wait-late N` 超时后自动轮询。回归：test_relay 提前返回四例（idle 错误原文/blocked/busy tail/画面变化不误触发）、test_relay_client 三例、test_tmux_web 504 call/reason 与 409 tail 断言。

## 0.187.0

- 侧边栏 Muse 账号刷新按钮（真机：新 side chat 没 list 在上面）：根因是账号列表同步靠 60s 节流的后台 sync 驱动，Web 侧边栏 Muse 行只有编辑+新建、没有刷新按钮，iOS 刷新按钮只拉 /api/hosts 不强制同步。Web 两面（shell/console）Muse 账号行新增刷新按钮，iOS 刷新按钮对账号行先强制 list-sync 再拉 hosts（带转圈防重复点）；sync 端点新增 `?history=0` 快速模式只拉列表不导入历史（新对话立即上侧边栏，历史打开时/下轮后台同步补），按钮回报新增个数，失败明示。静态契约回归断言三面都接线防漏面。

## 0.186.0

- Muse 账号文件下载（list/show/download）：此前只有 daemon 虚拟会话有文件管理，账号（headless side/main chat）生成的文件在 TmuxWeb 里看不到下不了。先在 robo 用已配置账号实测协议（凭据只走 stdin、只看元数据）：Noise 网关 `POST /fs/list {path}`→`{path,entries:[{name,type:"directory"|"file",size?,modifiedAt,read_only}]}`、`POST /fs/read {path,offset,len}`→`{path,offset,len,eof,data_base64,read_only}`（单次上限 2MiB、offset 越界钳制、不存在 404、目录/穿越/绝对路径 400；GET /fs/list 被 ACL 拒 403），`workspace/side-chats/<sessionId>` 确有生成文件。实现：网关加 fs.list/fs.read 路由；vendor 客户端 `listGeneratedFiles({sessionId,directory})`（默认该会话生成目录、隐式目录不存在回空列表）/`statWorkspaceFile`/`readWorkspaceFile`（2MiB 分段拼完整、逐段校验 offset/len、默认上限 512MiB）；worker 加 files_list/files_stat/files_read（≤512KiB 分片 emit、错误分型 not_found/invalid_params/too_large、全 pre_send、连接重试 6 次）；服务端账号网关 `GET /api/muse/accounts/{id}/files?session_id=&directory=` + `.../files/stat|show|download?path=`（show inline、download attachment、路径 jail 只允许 workspace/、单文件上限 64MiB、list/read 打日志）；账号会话 caps.files 打开，复用既有会话文件 UI 只读浏览（根=该会话生成目录、无生成回退 workspace 根，listing 带 readonly，Web/iOS 藏上传/新建/改名/删除/勾选，服务端写端点 501 兜底），静态契约回归防漏面。

## 0.185.0

- Muse TLS 抖动根因定位 + 发送重试加深（真机：重试 3 次仍失败、手动再发即通）：robo 实测 muse.ai/metaaivm.com 的 DOMAIN-SUFFIX→GPT 规则根本没命中——更早的 RuleSet(ProxyGFW) 把两者送进 PROXY[us_t0]，其 hysteria2 服务器拨号 ~65% 在恰好 5.03s 超时（curl muse.ai 2/10、ingress 4/10 成功；mihomo 日志 `dial PROXY ... context deadline exceeded`；CONNECT 立即回 200，客户端只看到 ClientHello 后 TLS EOF）。单次成功率 ~35% 时 3 次全败概率 ~27%，手动再发即通是概率不是时序。代理侧已把 PROXY/GPT 选择器切到健康节点 us_p1（store-selected 持久）：curl 16/16 成功，TLS 0.65s→0.24s、总耗时减半。代码侧防下个坏节点：用户发送/widget/授权决策的发送前连接与 history baseline 重试 3→6 次（全败 ~7.5%），退避 1s/2s 改 0.3/0.6/1.2/2.4/4s（失败本身已烧 ~5s 拨号超时）；后台 list/history/probe 保持 3 次防死节点堆积同步 worker。重试仍只在 sendMessage 前，耗尽仍 pre_send 不重复发送。

## 0.184.0

- 移除旧 daemon 入口（用户定版）：删除 Web/iOS 设置开关「显示 daemon 入口（旧）」与 `muse_daemon_hosts` 偏好，服务端侧边栏不再渲染 daemon 注册的 `muse:<id>` 分组（无账号时也不再有占位分组）。虚拟会话在账号下「直连模式」照常显示（含文件管理），daemon 连接、委派、离线队列与 sessions API 全部保留。

## 0.183.0

- Muse 账号信息显示邮箱（本人账号完整显示）：登录标识为邮箱时存为账号元数据，凭据 bundle 含 email 字段时提取，别名本身是邮箱的存量账号直接显示；手机号标识不存不显。Web 账号列表/编辑、iOS 账号列表/编辑均显示邮箱行。Probe 改中文「检测连接状态」（用途：检测该账号当前能否连上 Muse、凭据是否有效），Web/iOS 按钮与状态文案同步。

## 0.182.0

- iOS 远程调试 token 兜底明示（对方评审）：设置页新增「token 存储」行，明示实际位置与保护等级（Keychain AfterFirstUnlock / 兜底容器文件 CompleteUntilFirstUserAuthentication）；兜底文件排除 iCloud/iTunes 备份（旧兜底读到即补排除，此前默认进备份）；轮换先清除旧兜底文件再落新 token，落盘失败不留旧 token 有效。契约测试强制覆盖新面披露/备份排除/轮换清兜底，删任一即红。

## 0.181.0

- iOS 远程调试 MCP 端口可配 + token 持久（真机：8765 连不上疑冲突、token 变了）：设置 → 系统 · MCP 调试新增监听端口输入（1024–65535 校验，持久保存，开启中应用即原地重启监听；冲突/启动失败在设置页明示当前端口与错误，不再静默 refused）；MCP 客户端用既有 `TMUXWEB_IOS_DEBUG_PORT` 对齐。token 不再每次刷新：已有 token 开关/重启/打开设置都不动，只有主动轮换（新增二次确认）才换；落盘改 Keychain 写后回读校验，sideload 丢 Keychain 权限时兜底 App 容器数据保护文件（此前回读不到会每次开启新生成）；设置页显示 token 状态与生成时间。纯逻辑回归覆盖端口校验/回退与 token keep 决策。

## 0.180.0

- iOS canvas no longer depends on the keyboard safe area:
  backgrounding with the keyboard up left a stuck inset on
  return (sidebar/chat top ~60%, blank below, log
  20261227-175337-6091fa). Canvas ignores keyboard safe
  area, chat lifts by measured keyboard overlap, stale
  lift cleared on scene-active.

## 0.179.0

- Muse 发送连接抖动重试+错误友好化（真机截图：`VM request failed: Client network socket disconnected before secure TLS` 原始英文落气泡）：根因 robo mihomo 7890 代理首连 muse.ai 000/5s、紧接着重试 200/1.4s，代理节点抖动；worker 每次新连接且发送前失败零重试。现 worker 发送前 coreFactory+connect、history baseline，及 list/history/probe/approvals 共用 connectClient（只读操作一并）对瞬时连接错误（connect_failed/VM request/TLS/socket disconnected/timeout/ECONNRESET/REFUSED/ETIMEDOUT/EAI_AGAIN 等）有界重试 3 次（退避 1s/2s，sleep 可注入测试）；auth/session expired/read-only/validation 不重试。重试只在 sendMessage 之前，耗尽仍 phase=pre_send，绝不 post_send 误判、绝不重复发送。耗尽时气泡中文友好文案「连接 Muse 失败（代理/TLS 抖动，已重试 3 次），消息未发送，请再发一次」，code/attempts 保留、原始英文 detail 只进服务端日志不进气泡；服务端 settle/_raise_worker_error 同映射兜底旧 worker。

## 0.178.0

- Muse 选项点击乐观显示（iOS 两面）：此前点选项要等上游两步 respond 返回才高亮选中，用户气泡与生成中状态更要等 history 同步，数秒死寂。现 MuseWidgetsView 点击同帧置 chosen 并回调父视图立即加用户气泡+生成中胶囊（DSHChatView 与 pane ChatView 共用同一回调契约，token 标识气泡）；本地生成中覆盖桥接 tap 到服务端 running/waiting（同步可迟数秒、回复完整落行时甚至永不置 running），服务端接管或新 assistant 行到达即交接清除，150s 安全过期防卡死；respond 失败回滚 chosen（按钮恢复可点）/气泡/状态并显示错误。DSH 面服务端用户行是新 id，echo 按文本+时间窗替换乐观气泡防重复；pane 面复用既有 optimistic reconcile。回调不进 DSHRowView/ChatRowsView/MessageRow 的 Equatable 比较（只动父 @State 存储），行渲染性能不变。Web 同样乐观气泡+生成中、失败回滚。重复回显气泡根因：上游 incomplete assistant 占位行 text 等于用户选项文本，history 同步当真回复导入（真机 seq148 user/seq149 assistant 同文）——现不导入回显、已存同 remote_id 行 sync 时清理发 snapshot，真回复 complete 后正常导入。生成中 25m 卡住根因：widget reply sync 见新 assistant id 即停、remote_running 不清——现 poll 到 complete（有界 15min），超时 finally 强制清状态 publish；respond 成功即置生成中。

## 0.177.0

- Muse 选项按钮 IPA 仍不显示真根因（真机复报）：Muse 账号会话在 iOS 走 DSHChatView 表面，而 widget 渲染只加在 pane ChatView，DSHRow 解码直接丢弃服务端 snapshot 已带的 widgets——按钮在实际表面根本不存在。现抽共享 MuseWidgetsView 两面共用，DSHRow 解码 widgets/remote_id，行内剥 token；授权卡同样只有 pane Chat 有，一并以共享 MuseApprovalsBar 补到 Muse 会话面。静态契约回归防再漏面。

## 0.176.0

- Muse 选项按钮在 IPA 仍不出现根因修复（真机 0.175 后复报）：transcript 轮询签名只有 mtime|条数|末 id，widgets 补到已有尾行时三者都不动，服务端一直回 unchanged，iOS 长轮询（无 SSE）永远拿不到按钮，只能重开全量；且 iOS 增量合并按 id 过滤已知行，更新行即使送达也被丢。现签名纳入 widgets 摘要（变化强制全量回包），iOS 增量合并改为已知行原地替换。Web 走 SSE publish 不受影响。延迟链量化（真机行时间戳）：用户 14:54:33 发、回复 14:54:42 落行、14:56 仍无按钮、约 15:03 才出——widget payload 可晚于文本完成，done 先 settle；其后唯一同步触发是 Web 打开（60s 节流）/手动同步，iOS 从不触发。加速：worker 见 token 无 payload 时 grace 轮询最长 15s 等 payload 同帧 done；服务端账号 settle 后 3s 强制 history 同步绕节流并 publish；iOS 2s 轮询签名变化即全量。目标同帧至秒级。

## 0.175.0

- Muse 选项按钮延迟数分钟才出现根因修复（真机：官方有按钮，IPA/Web 先只有文本、数分钟后才出）：发送路径 worker 回复捕获只发 done{text}，widgets 只在 history 同步时补；settle 落行无 widgets/remote_id；同步匹配未链接行时静默补 widgets 不 publish，实时客户端只能等下次同步（60s 节流）+ 重开/重连 snapshot。现 worker done 同帧带 widgets+remote_id（纯 widget 回复也可完成），服务端 settle 落行并 publish，同步补齐也 publish。按钮随回复同帧出现，不再等同步。Web/iOS 同因同修。

## 0.174.0

- Muse 状态真实接线核查补齐：此前只有本地发送 dispatched→running、settle→idle，授权等待/远程轮次/工具运行不反映。现单一状态模型 `_session_state`（waiting_approval > running > idle）：pending 授权数按账号缓存并 publish_state（Web 胶囊显示等待授权并立即刷新授权卡，iOS 胶囊优先等待授权）；history 未完成 assistant 消息（worker 透传 status/complete/tool，空文本状态行保留）推导 remote_running + 工具运行中/生成中标签；账号发送 sent→thinking、首 delta→生成中；state frame/_item/transcript 带 state/state_label。

## 0.173.0

- Muse 授权请求卡集成（此前未集成，仅 CLI 核心有 approvals 能力）：worker 新增 approvals/approval_decide（CLI egress.approvals / egress.approval.decide，决策前只读预检、decision 必须在服务端 decision_options 内、持久授权 scope 用服务端返回的 scope 不本地编造、未确认不重发），服务端账号会话端点 GET approvals / POST approvals/{id}/decide（只读会话阻止决策、审计落账），Web/iOS 在 composer 上方渲染授权卡（用途 + method/host/path + 按 decision_options 的允许/拒绝按钮），15s 轮询待处理。

## 0.172.0

- Muse 结构化 widget 渲染（按 CLI 结构化数据）：history 的 `payload.widgets` option 组件不再以原始 `[[hatch_widget:...]]` token 显示——worker 剥 token 并结构化透传 options/selected 状态，服务端同步落行（已有行原地刷新文本与 widget 状态）、transcript 带 widgets/remote_id，Web/iOS 气泡内渲染虚线选项按钮（已选高亮禁用），未知 widget 显示占位。点击走 CLI 两步协议（chat.stream 带 options_widget origin 发选项文本 + widgets.state.set），main/side chat 均可（respond 改 sendChat 通用 ack），只读会话拦截，未确认回 409 不重发；服务端标记已选、落用户行并后台同步历史等回复。客户端另有 token 剥离兜底（旧缓存行）。

## 0.171.0

- Muse main chat + 只读 chat 修复（headless vendor 增量 re-vendor，仅代码、未读未抄账号/会话文件）：main 回执不一定重复 `is_primary`，ack 校验改按期望类型（sendChat 通用接受非 thread main 回执、sendSideChat/create 严格 side），异常回执带脱敏字段摘要且不自动重发；harness 副本同步。只读（peer）会话 `can_send_messages:false`：worker list 透传 read_only/reason/channel，服务端同步落行、侧边栏/history 带 read_only 标记，发送在落盘前 403 明确阻止（不留假气泡），worker 发送前预检 `MUSE_CHAT_READ_ONLY` 兜底（list 失败不阻断，stream ack 为准）。登录文件新包早于本地 nodeId 适配，未取。

## 0.170.0

- Muse main chat 发送打通（headless vendor 增量 re-vendor，仅代码、未读未抄账号/会话文件）：新版核心 `listChats()` 同时返回 main（`is_primary:true, is_thread:false`）与 side chat，`sendChat()` 接受 main 的非 thread 回执，`listSideChats/sendSideChat` 保留 side-only 别名。此前 0.166 起 main 只列得出、发不出（旧 ack 校验只认 thread，main 发送必报未确认）；现 adapter/worker 改走 `listChats/sendChat`，worker 行标 `kind: main/side`，本地 `includePrimary` 选项退役。harness 旧副本同步同一语义（list 带 kind、send 走 sendChat）。登录文件新包版本早于本地 nodeId 适配，未取。回归：headless main-chat 用例（list 分型/别名 side-only/main ack 接受/非主非 thread 拒绝）、worker list kind 断言（修 0.166 遗留过期期望）、harness main 用例。

## 0.169.0

- 设置重组（Web/iOS 同步，定版层次）：主机与连接（主机列表排序、点开单服务器下一级：agent 安装/token、WS 切换、harness 版本升级、重启恢复；联邦、隧道、导入的分享）、插件与 Bot（插件、Bots/外部机器人、Muse 账号含 daemon 开关）、会话（休眠、快照、分享链接）、Agent 调用、系统（邮件配置、版本/服务器信息、MCP 调试、日志反馈）。系统深度拆解归位，每功能一个入口，不删功能；localhost 亦有服务器详情页（harness/重启）。
- 默认会话界面动态列 harness：补 Codex（Hermes 已在列），服务端 `harness_catalog` 随 `/api/prefs` 下发，插件在 `plugin.toml` 声明 `[harness]` 后自动出现在 Web/iOS 设置与新建会话「跟随默认」中，禁用插件即移除；Codex/插件 harness 只有新建默认、无会话内模式切换端点。新建 codex 会话改走 `interface_mode` 沿用默认。

## 0.168.0

- 修 0.167.0 iOS 编译错误（museGroups 重复 @ViewBuilder）。

## 0.167.0

- Muse 层次定版：账号顶层，账号下「主聊 / Side Chat（服务器加载）/ 直连模式（虚拟会话）」三层；直连按账号绑定、无未绑定组，通道会话隐藏、新建移除通道入口保留虚拟。

## 0.166.0

- Muse 侧边栏层次：账号同步带回 main 主聊（此前只列 side chat），账号组内分「主聊 / Side Chat」两层，主聊置顶；直连（daemon）会话按账号加「直连 · <账号>」层。服务端会话行新增 group_kind/group_label，Web/iOS 同步分组渲染。

## 0.165.0

- iOS 远程调试 MCP 对方评审四项补齐：限流/连接数上限（并发 8，tailnet 超出回 429 不静默关闭、非 tailnet 无回复 fail-closed；每来源 120 请求/60s 含鉴权失败防 token 猜测，/screenshot 20/60s，超限 429 rate_limited + Retry-After，/health 暴露连接数/限流参数/计数）；logs 脱敏字段列明与敏感明示（/logs 响应带 redacted_fields/sensitive_fields，README 与工具描述列清脱敏什么、仍含什么标识与状态）；token 轮换断旧连接（轮换即断全部现有连接、在途失效，listener 保持，新连接须新 token）；后台挂起 MCP 错误分型（后台未挂起除 /health 外 503 app_background，挂起时 MCP 按拒绝/超时/重置分型 debug_disabled_or_suspended/background_suspended_or_unreachable/connection_reset，429/401/403 同名，带处置提示）。纯逻辑用例新增连接上限/限流窗口/截图严限/字段披露，MCP 单测新增分型。服务端无改动，robo 仅同步 VERSION。

## 0.164.0

- iOS 远程调试 MCP MVP（客户端放 tailnet 环境时远程直接分析调试）：App 内置只读 debug server（8765 端口），**默认关、每次启动 App 回到关**（per-session 授权，不自动恢复监听）；设置 → 远程调试（MCP）开关随时关，关闭即取消 listener、断开现有连接、终止在途请求，关后端口不可达。开启时逐连接校验来源仅放行 Tailscale tailnet（100.64.0.0/10、fd7a:115c:a1e0::/48，含 v4-mapped），局域网/公网/loopback/无法判定一律 fail-closed 拒绝；另需 Keychain 中的 Bearer token（设置页生成/复制/轮换，常量时间比较，轮换后旧 token 立即失效，不进日志）。只读 GET 路由：/health、/state（版本/scene/当前表面与会话/canvas/键盘焦点/cover/内存/最近网络）、/logs（AppLog 脱敏 tail）、/perf（PerfProbe 摘要）、/network（REST 决策链环，无 query/header/body）、/screenshot（key window PNG，含用户内容，同等门控）。仓库新增 `clients/ios-debug-mcp/` 零依赖 Node stdio MCP 封装（ios_debug_list/state/read_logs/perf/network/screenshot，host/token 走环境变量，拒绝把 token 发往非 tailnet）。纯逻辑 `DebugLogic.swift` 用例覆盖网段边界/鉴权拒绝/只读/默认关/重启关/轮换（Tests/main.swift 第 12 组，44 条），MCP 单测 6 条，robo 回归 `tests/test_ios_debug_server.py` 守接线。服务端无改动，robo 仅同步 VERSION。真机 tailnet 实连（含关后端口不可达）待用户环境验收；#614 无模拟器截图。

## 0.163.0

- iOS 账号会话发送显示两遍修复：乐观气泡 prompt id 是大写 UUID、服务端解析后回显小写，精确字符串去重永不命中，气泡与回显并存（实际只发一次）。现 prompt id 统一小写铸造，id 匹配大小写不敏感，远端 history 行另有带时间窗、逐条消费的文本兜底（重复发同一句不误删）；纯逻辑 `MessageDedupeLogic` 用例覆盖大小写回显、远端文本兜底、早先同文保留、重复发送逐条消费。

## 0.162.0

- iOS 手势仲裁修复（设置页「主机与系统」顶部 tab 横滑误触发面板滑动）：根因是全屏页 cover 的 simultaneous DragGesture 左滑任意位置都拖页、且不查横向滚动区排除，tab 条左滑同时滚 tab 又拖页（>80pt 直接关页）。现仲裁抽为纯逻辑 `CanvasLogic.pageDragOffset`（起点在排除区整段触摸归滚动区、其余左滑任意/右滑仅左边缘、|dx|>2|dy| 方向锁定），排除注册表按 canvas/page 分域（页面滚动区残帧不挡画布、反之亦然），「主机与系统」tab 条与 Bots chips 行注册 page 排除；纯逻辑用例覆盖 tab 左右滑不拖页、页外手势不变、方向锁定与关闭阈值。
- Muse 旧 daemon 入口收口（服务端+Web+iOS，不删功能）：最早的服务器列表是 daemon 持 link token 出站连 `/api/muse/link`、hello 注册 muse_id 后服务端在侧边栏加 `muse:<muse_id>` 分组；headless 账号方案下与 `muse-account:<id>` 账号分组同为一个 Muse 的两个入口而重复。现服务端 `with_chat_sessions` 默认隐藏 daemon 分组（有账号分组时），无账号分组时始终显示（唯一入口）；设置开关「显示 daemon 入口（旧）」（Web Muse 账号设置 + iOS 设置，共用 `/api/prefs` 的 `muse_daemon_hosts`）可恢复。daemon 连接、虚拟/side-chat 会话、委派、离线队列与 sessions API 全部保留，daemon 分组行加 `mode:"daemon"`+icon 标记。

## 0.161.0

- Muse 图标纠正（Web+iOS）：此前 Muse 账号/会话图标误用四角星 sparkle（Gemini/agy 标记，紫蓝粉橙渐变）；换为官方 Muse 蓝色手绘 squiggle「M」（#0082FB，同 muse.ai app-squiggle favicon 样式，矢量重绘）。iOS `MuseLogo` 资产、Web shell/console 两处内联 `MUSE_ICON_SVG` 同步替换，侧边栏账号组头/会话行/新建入口全表面一致；JS 侧边栏测试标记由旧 sparkle id 改为品牌色断言。

## 0.160.0

- Muse 账号纯 headless 验证码登录成为默认登录（服务端+Web+iOS）：vendor `muse-headless-login.cjs`+session exporter（仅代码、无账号/会话文件，playwright-core pin 1.66.1），`login-worker.mjs` 经 stdin 收 identifier/OTP、stdout 回 stage/need_otp/done/error JSON 行，错误文本脱敏。服务端 `plugins/muse` 新增 headless-login 会话 API（POST start 201 / GET {id}+{id}/status / POST {id}/otp / POST {id}/cancel）：同时只跑一个登录（新 start 替换旧会话即重发），经 `_headless_proxy`（默认 7890）出网，Chromium 取配置或 Playwright 缓存，成功经 gateway 白名单校验后加密入库（新建 source=headless_login，重登原地 patch）；identifier/OTP 不入日志/审计/磁盘/响应。Web 设置页与侧边栏账号对话框默认两步手机/邮箱+验证码流程（重发冷却、错码原地重试、过期/超时/错误态、页面关闭服务端取消），导入 session 与 kVNC 服务器浏览器登录降为折叠兜底，新建会话选择器加「添加账号」入口。iOS 同一验证码 sheet 共用于设置添加、侧边栏编辑重登（account_id）、侧边栏新建（首账号），WKWebView 导出与 noVNC 降兜底；轮询 sheet-local 1.5s、状态不变不触 @State、离开取消服务端会话。

## 0.159.0

- Muse 账号会话附件打通（vendor+worker+服务端+Web/iOS）：附件增量 re-vendor 进 `clients/muse-link/headless/vendor/`（新增 `muse-attachments.cjs`，`muse-side-chat.js` 加 `prepareAttachments` 分发，`node-noise-gateway.cjs` 加 `fs.write`/`fs.stat`/`fs.rename`/`fs.delete` 路由；小文件 inline、大文件/HEIC 经 `fs.write`+`file_ref`，准备/校验错误标 `pre_send` 不回退防重复）。worker `send` 请求新增 `attachments:[{path,filename,mime,kind?}]`（至多 8 项形状校验，附件-only 时空白文本归一为空）。服务端账号行 caps 开 `attachments`（session files 仍无 worker 路径保持关），移除账号带附件的 422，发送时把附件 store 的 blob 路径+真实文件名/mime 交 worker，blob 已消失则可见结算报错不静默改发文字。Web 新建账号会话的合成首屏行用账号 caps 模板（附件开、files 关），目录刷新翻 caps 时附件按钮 title 同步； iOS 无 caps 行 fallback 按账号会话开 attachments/interrupt/model_label，虚拟会话仍 fail-closed 等 daemon 声明。

## 0.158.0

- Muse 账号可修改，设置页与侧边栏双入口（Web+iOS 同步）：账号编辑面统一为别名/绑定 muse_id/启用开关/headless 开关/每账号代理/重新登录/Probe/删除确认。服务端账号行新增 `proxy`（http/https/socks5 校验、拒绝内嵌账号密码，留空清除回服务器默认），probe/sync/history/send 的 worker 调用优先用账号代理；重新登录替换凭据原地进行（PATCH credential、服务器浏览器导出带 `account_id`），不产生第二账号行。Web 设置账号行加「编辑」打开共用编辑对话框，侧边栏账号组头加铅笔按钮打开同一对话框（shell 与 console 双侧边栏）；iOS 设置账号行与侧边栏账号组头同理共用 `MuseAccountEditView` sheet，重新登录走 WKWebView 导出替换。

## 0.157.0

- Muse 账号侧边栏（服务端+Web+iOS 整合）：每个 headless 账号的 side chat 列表同步为侧边栏账号分组（`muse-account:<id>` chat-host 行，icon muse），会话为 `mode=account` 行（account_id/remote_chat_id）；手动 `POST /api/muse/accounts/{id}/sync` + 侧边栏读取驱动的 60s 节流后台 sync，远端 history 打开/sync 时增量导入、按远端消息 id 去重。新建可选账号原生 side chat（`POST /api/muse/sessions {mode:account, account_id}`，预分配远端 uuid 首发即创建），发送在服务端 spawn worker、delta/done 走共享 publish/pending 路径结算，取消杀 worker；worker 新增 list/history 请求（ingress 白名单、凭据只走 stdin，不入响应/审计/state/日志）。Web 与 iOS 侧边栏均按账号分组渲染（Muse logo 向量资产、状态点保留），新建对话框提供虚拟会话/账号原生两种模式与账号选择，账号归属解码时填充不拖渲染。
- iOS DSH 层次与图标恢复：侧边栏此前丢了中间 dsh 节点（host → workspace → chat），把 DSH workspace 组压平进 host 的 tmux 会话；现恢复 host → DSH → workspace → session（在所属 host 段内、不另起顶层段，与 Web dshTree 一致），DSH 节点可折叠（复用 `dsh-groups:<host>` 键、展开/收起全部同驱）、带加 workspace 动作，workspace/chat 行逐级缩进（32/48），reveal-current 展开 host → DSH → workspace。自绘 DeepSeek 鲸鱼向量资产（DSHLogo，品牌蓝）领 DSH 节点、每行 dsh、dsh 列表行与 dsh-gateway host 头。
- iOS ACP 结构化选项不再丢失：新建会话 TUI/ACP 选择此前 ACP 半边可能被 localhost `structured_chat` 上报门控、创建时 override 被丢、chat-host 行（Muse 分组/dsh gateway）可被选为/默认 host、选项只标裸「结构化」；现 Kimi/agy/Claude/codex 恒显示「原生 TUI vs ACP 结构化 Chat」，选 ACP 提交 `interface_mode=structured`（+ legacy structured_chat 标志），服务端建 ACP Chat 或回可读 422 不再静默建 TUI，chat host 不进 host 选择器（默认落 localhost），对话框与设置标签统一「ACP 结构化 Chat」。

## 0.156.0

- Muse 账号删除加确认（iOS）：此前 iOS「删除」按钮无确认且紧邻 headless 开关/Probe，误触即删账号及加密凭据（Web 端本有 confirm）；现弹 confirmationDialog 二次确认，与 Web 对齐。headless wake 补连接失败重试：休眠 VM 502 之外，被 wake/refresh 轮换取代的 access token 会让 Noise WS 握手直接失败（`WebSocket connection failed`），此前不触发 wake/refresh 导致 probe 误报 network_blocked；现与 502 同走 wake+cookie 刷新重试一次（pre-send 有界）。

## 0.155.0

- 插件账号 probe 改走 headless worker + 宿主机 7890 代理（与实连发送同一路径）：此前 probe 做本机直连 TLS 检查，robo 无 IPv6/egress 路由时误报 `network_blocked`，与 worker 实连成功不一致，设置页状态误报。现 spawn `clients/muse-link/headless/worker.mjs` `{type:"probe"}`（凭据只走 stdin，代理 config `headless_proxy`/env `HTTPS_PROXY`/默认 `http://127.0.0.1:7890`），`connected` 即 `auth_verified`，结果带 `via:"worker"`+代理；worker 缺失/超时分别报 `worker_missing`/`worker_timeout` 不再冒充网络阻断。

## 0.154.0

- Noise core vendor 进仓（用户批准，去凭据）：`clients/muse-link/headless/vendor/` 落地核心 JS（muse-side-chat/node-noise-gateway/lib noise-xx+protocol/muse-session/muse-client-metadata/muse-vm）+ TmuxWeb 适配层 `index.cjs`（账号包/会话导出两种凭据、cookie 内存刷新 token、休眠 VM 502 wake+刷新重试一次、gateway 白名单 `*.metaaivm.com`），依赖 pin 版 package.json/lock，daemon 主机 `npm ci`。worker 回复捕获对齐真实 history 形状（`event_name`/`display_text`/`payload.status=completed`，此前只认 type/text 会等到超时）。robo 端到端 trial 实证（测试账号+7890 代理）：connect 1.2s、create side chat 原生 user 轮次（history message.user 原文）+ assistant「vendorOK」、worker 发送 sent→delta→done「workerOK」3.9s、取消杀 worker 生效、坏凭据 pre_send 回退 hook。headless 仍默认关（`MUSE_HEADLESS_ENABLED=1` 启用）。

## 0.153.0

- Muse headless side chat 后端（插件形态，默认关）：`plugins/muse` 账号 API（GET/POST/PATCH/DELETE/probe `/api/muse/accounts`，凭据 Fernet 加密 0600 存储、永不回显、ingress 白名单 `hatch.metaaivm.com`、全操作审计）；Web 设置 Muse 插件页账号列表/导入/删除/probe/开关，iOS 设置「Muse 账号」列表 + WKWebView 登录导出 bridge（cookie+storage 直达服务器，不落本机）。daemon Noise worker（`clients/muse-link/headless/worker.mjs`，`MUSE_HEADLESS_ENABLED=1` 才启用）：chat.history 回复捕获流式 delta，发送前失败回退 hook、发送后不回退防重复；Noise core 待 vendor（契约见 headless/vendor/README.md，未 vendor 时 pre-send 回退 hook）。可选服务器浏览器登录（默认关）：一次性登录容器（headful Chromium+Xvfb+x11vnc+websockify/noVNC，经宿主机 7890 代理），仅 owner 鉴权+tailnet，Web/iOS 内嵌 VNC 用户亲自登录，CDP 导出会话进加密账号库后销毁容器/profile（不持久化，下个账号新容器）；缺 runtime/镜像按名报告。live 实证通过（robo+7890 代理：status connected、create ack、chat.history message.user/message.assistant 捕获，全程 5.6s）；直连仍受沙箱 egress 403/robo 无 IPv6 限制。

## 0.152.0

- 后台拉起输入法唤醒加速：前台 restore 去掉固定 350ms 等待，active 边立即聚焦（keyboardHiding/covered/not-active 守卫不变，不触发收起动画分叉白屏），光标恢复提前到 50/300ms。wake 耗时埋点：日志 `wake activeToFocusMs/focusToWillShowMs/activeToDidShowMs`（Chat/DSH），WakeTiming 纯逻辑+回归用例。

## 0.151.0

- muse-harness keepalive：serve 常驻定期 probe（默认 5min，`MUSE_HARNESS_PROBE_INTERVAL_S` 可配、0 关闭）查登录态+gateway，gateway 掉线 reload 一次恢复，需重登明确 `needs_login` 状态；`/health` 返回 state/last_probe_at/detail。probe 与发送共用浏览器锁串行。登录态/gateway 闲置失效时长未实测，待 macmini 实测校准间隔。

## 0.150.0

- 下半屏白屏再修（真机日志 20261226-101444-aa30b1 决策链）：① 前台 restore 在键盘 willHide 与 didHide 之间触发聚焦，SwiftUI 键盘 inset 预留但 IME 未渲染，回来下半屏整片白。修：FocusCoverState 跟踪 keyboardHiding，restore/refocus 在收起动画中延后/拦截，didHide 边落地恢复，Chat/DSH 同步。② settings cover 视图被 SwiftUI 重建（appear 两次），无配对 disappear 把 coverDepth 2->1 泄漏、键盘升到设置页上。修：cover 按 surface 身份记账（sidebar/page:<name>），重复 appear 幂等、无配对 restore 不减 depth。回归用例覆盖两条时序（Tests/main.swift 8/9 组）。

## 0.149.0

- 验证/可调试矩阵与变体 parity 自动化（PR #128 整合）：新增 `docs/verification-and-debugging.md` 按域矩阵（证据分单测/编译/真机/PerfProbe 不互替）；transport 签名 parity 与 caps 声明 parity 用例守本地/SSH/联邦/DSH/Muse 各变体同一接口，修出真缺口——联邦 FedTransport 缺 `delete_file`/`wake_sleeping`（补齐/可读报错）、FedClient/FedTransport 与 DSH/Muse Courier 的 send 未带 source/client_id、FedTransport.create_session/ping 签名漂移、iOS Multifaced 解码漏 queue/attach 字段、联邦唤醒失败未纳入可读异常。request_id 贯穿：每请求生成/透传 `X-Request-Id`（响应头、CORS allow/expose、服务端日志 context、500 详情与 body 带 request_id 可回引），iOS 网络决策链日志带同一 id，`.env.example` 与 CONTRACT 同步。无新增轮询/渲染。

## 0.148.0

- 修远程 pane Chat 发送 500：0.140.0 ACP 多面给 send_input 加 source/client_id 后，SSHRunner.send 未同步签名，远程主机 pane 发送抛 TypeError（终端正常、本地 pane 正常）。SSHRunner 对齐本地 transport 签名。全局未处理异常返回脱敏可读详情（异常类型+消息，路径/凭据/长串打码）并记 traceback，不再「500 无详情」。iOS 日志补网络决策链（方法/路径/状态码/耗时/错误详情，脱敏；写请求与失败全记、成功 GET 仅慢请求），日志编号点按复制+已复制反馈。

## 0.147.0

- muse-harness gateway 模式整合（用户提供解析方案 muse-side-chat.js，入库 clients/muse-link/harness/）：Playwright persistent profile 登录后 evaluate 注入，页面 gateway chat.stream + 新 session_id UUID 创建 side chat 原生 user 轮次、sendSideChat 续发、sessions.list 列举，替代 DOM 点击（--mode dom 保留兜底）。回复捕获探 history 类 gateway 方法（probe 枚举方法名、waitForReply 轮询），DOM 文本 diff 兜底；serve 接口不变（POST /send 兼容 chat_title，新增 session_id）。护栏不变：DISABLED 停用、凭据不读不存、试验 chat 先行、生产通道不动。JS 10 测试 + Python 单测。

## 0.146.0

- Muse scope 默认策略收紧：新注册 Muse 必须在 `hello.scopes` 声明四级 scope（`chat/delegate/delegate_out/files`），未声明回 `error{code:"scope_required"}` 并以 4403 关闭、不入 registry；声明含未知 scope/类型错误回 `scope_invalid`。已注册 legacy（scope 字段出现前持久化的行）保留全开，`scopes_source:"legacy_default_open"` 暴露于 registry/hello_ok，未声明 hello 记审计 `legacy_default_open` + 警告日志；主人 `PUT /api/muse/muses/{id}/scopes` overrides 可收紧 legacy/declared。undeclared 占位行生效 scope 全关（发送/文件/委派回 `403 scope_denied`），daemon 声明后转 `declared`。daemon 已同步声明（`MUSE_LINK_SCOPES` 可调）。

## 0.145.0

- Muse 插件验收缺口落地：① 心跳超时判定——daemon 20s ping，服务端 75s（可配 `heartbeat_timeout_s`）无帧即判半开连接过期，关闭码 4408、`muse.offline` 带 `reason=heartbeat_timeout`、保留真实 last_seen，online 全表面同一 `_is_online` 判断。② 四级 scope 服务端字段 `chat/delegate/delegate_out/files`：hello.scopes 声明（dict/list）、registry/hello_ok 暴露、服务端强制（chat 关拒主人 prompt、delegate 关拒 relay、delegate_out 关拒该 Muse 发起委派、files 关拒 file.op 与附件链路），主人可 `PUT /api/muse/muses/{id}/scopes` 覆盖开关（持久化、优先于声明）；旧 daemon 未声明保持全开不破生产。③ 显式共享审计：`POST /api/muse/sessions/{sid}/share` 授予/撤销（撤销只挡 relay、主人 Chat 不受影响）、通道首次注册、scope 变更均记审计（持久化保留 500，`GET /api/muse/audit`）。④ 跨 Muse/未知会话/通道不符/未知 prompt/未知帧型不再静默丢弃，回 `error{code}` 帧（cross_muse_frame/unknown_session/channel_mismatch/unknown_prompt/unknown_frame_type），daemon 记日志不盲重试；本地取消后的重复结算仍安静。daemon hello 声明 scopes（`MUSE_LINK_SCOPES` 可调）。无新增轮询。

## 0.144.0

- 测试补强（用户指出用例不足）：焦点/cover/scene 状态机抽成纯逻辑 `FocusLogic.swift`（无 UIKit/SwiftUI），Chat/DSH 两 composer、AppLog sanitize/tail、画布 rubber-band/手势取消吸附/旋转清 transient 全部走同一决策函数。回归用例 `clients/ios/Tests/main.swift` 覆盖已发货白屏根因：inactive→active→background flap restore 取消且意图 rearm、cover 嵌套二次 resign 不覆盖 resume、covered entry 不聚焦、refocus 非 active 拦截且已聚焦幂等、restore 被 cover 转交、日志逐行 sanitize 保留最新不截断、画布取消吸附与旋转清 offset。macOS CI（ios.yml）与 #614 执行 Swift 用例，robo/Linux 回归以 `tests/test_ios_focus_logic.py` 守逻辑纯度与接线不回退。行为不变，无新增轮询/渲染。

## 0.143.0

- 输入法白屏剩余根因正面修复（真机日志 20261225-215835 决策链）：① 前台 restore 触发时 scenePhase 闭包读数滞后——app 已 background 仍聚焦、键盘在后台升起，回来安全区预留但 IME 窗口未渲染。修：restore/refocus 一律以 UIApplication.applicationState==.active 为准，inactive/background 边取消 pending restore（bump generation）并 rearm，resume 标志只在真触发时消费，fire 时非 active 记 restore-cancelled 并保留意图等下次真 active。② cover 状态无单一真相——sidebar resign 后 settings 二次 resign 把 resumeAfterCover true 覆盖成 false，且 Chat entry onAppear 直达聚焦绕过 cover、键盘升到设置页上。修：coverDepth 单一真相（resign 增、restore 减，sidebar->settings 嵌套关闭内层不揭外层），covered 时 entry/refocus 不聚焦并记 covered-block、意图留待最终 uncover，二次 resign 不覆盖 resume=true；restore 窗口内被 cover 时意图转交 cover restore。DSH composer 同步同一所有权（entry/focusTick/send/cover/foreground restore 全走守卫 refocus）。无自恢复 toggle、无新增轮询，性能零增量。

## 0.142.0

- 输入法白屏正面修复（删 0.141 自检恢复补锅）：根因是焦点所有权分裂——侧边栏/全屏页全局 resignFirstResponder 绕过 FocusState，refocus 再 false→true toggle 打断键盘升起动画，IME 窗口占位未渲染（光标在、安全区预留、键盘区整片白）；画布滑动中 onAppear 立即聚焦、sheet 关闭无交还后点按走 toggle、.inactive 瞬态全拆全建同理。修：FocusState 唯一真相，外部表面经通知请 owner resign/恢复，refocus 幂等永不 toggle，入口聚焦等画布滑动完成，sheet 关闭 onDismiss 恢复，scene 只在 .background resign；DSH composer 同步所有权（此前无后台 resign）。画布手势取消（无 onEnded）用 GestureState 吸附回 settled，不再半开停在键盘安全区上。诊断日志上传修复 sanitize 截断（此前只剩最旧 600 字）。旋转时清 transient drag offset（画布/page cover 同一 settled 状态源），防日志页与 Chat 重叠几何错位。

## 0.141.0

- 输入法白屏自检恢复（真机 #369 hermes：composer 已聚焦、键盘区整片白）：跟踪 willShow frame 与 didShow，聚焦后键盘未出现/frame 高度异常（<120 或 >65% 屏高）/safe area 已预留但 IME 未渲染时，自动 resign+refocus 一次恢复（10s 限频、避开后台恢复窗口），决策链记入诊断日志，不再只靠用户传日志。

- 默认界面与切换安全：设置页每 harness 默认界面（Claude/Kimi/agy 原生 TUI/结构化，Hermes 终端/网关发送）存账号 prefs `interface_defaults`，Web/iOS 同步；新建会话沿用、可单次覆盖，Hermes 网关默认身份可核时自动应用且终端不关。模式切换服务端权威 mode+revision+锁，多端同时切败者 409；忙/待审批/队列明示 blockers，等排队完成或明确取消队列二选一、不静默丢，草稿警告；失败回滚原模式续接；`mode_changed` 事件+pane `interface_revision` 靠既有轮询广播各端刷新。切到终端后台 owner/队列/事件继续，手机/Web 仍可看可控。
- 模型 sheet 恒显当前界面模式+切换入口，不 eligible 明说原因（旧托管进程/非本机/休眠/agy 运行中不可切），不再静默隐藏；provider 分组可折叠/展开，当前模型所在组默认展开、其余折叠，折叠状态记住，Web/iOS 同步。性能：无新增轮询，折叠组不构建模型行。

## 0.140.0

- TUI+ACP 并发实证与 caps 声明：Hermes gateway、Codex shared app-server 可与原生 TUI 并发同一会话；Claude/Kimi/agy 结构化为 stdio 子进程、无 attach 运行中 TUI 入口，不双写，单一 owner 镜像终端（Claude 原生 TUI 另有 hook 审批并发）。`capabilities.multiface.attach` 新增 gateway/app_server/hook/owner_mirror/tui_only。

- Claude 结构化会话补齐多面共看共控（与 Kimi/agy 同等，不再 terminal=view）：stream-json 单一 owner 三面同时共控——Web/iOS/终端发送进同一 FIFO 队列（上限 8、client_id 去重、忙时排队不拒绝），终端镜像回显来源 `[web]/[ios]/[terminal]`，工具步骤 `[tool]` 与待审批选项终端可见，终端可直接输入、`/a <序号>` 作答单选/审批（先答只解一次，多选多题仍 Chat）、`/cancel` 发 interrupt 控制帧并清队列、`/exit` 退出；owner seq 事件日志 `{"events": since}` 断线补齐，caps multiface terminal=control+events=seq。Web/iOS 发送带 source/client_id，停止按钮对 Claude 结构化走 owner cancel。原生 TUI 不变：tmux TUI 是通用底座，结构化是增强层不替代 TUI、不降级终端控制。性能：事件增量、无新增轮询。

## 0.139.0

- ACP 多面共看共控第一批（Kimi/agy）：单一 owner 持有 ACP 连接，Web/iOS/终端三面同一会话——任一面发送都在终端镜像回显（带来源）、工具步骤与待审批三面可见；忙时不再拒绝，prompt 进 owner FIFO 队列（上限 8）顺序执行，client_id 去重；审批先答生效只解一次，终端可用 `/a <序号>` 作答单选/审批（多选多题仍用 Chat）；owner 事件日志 seq 编号（user_prompt/tool/approval/turn_done/cancelled，保留 500），IPC `{"events": since}` 断线补齐，`{"cancel": true}` 停止并清队列。caps 新增 `multiface` 声明每 harness 多面能力：Kimi/agy terminal=control+events=seq，Claude 结构化 terminal=view，Codex shared steer=turn，普通 TUI 终端主控。性能：事件增量、无新增轮询。

## 0.138.0

- Muse 会话（虚拟/Side Chat）附件与普通 session 一致：Web/iOS 导入附件先上传服务器存档，daemon 拉取验 sha256 落盘到对应通道 attachments 目录，落盘绝对路径写进 prompt 正文首行 `user uploaded file “<path>”`（每文件一行，同 pane upload_files 惯例），AI 在会话里直接看到路径打开文件，不再只靠 inbox JSON sidecar 与 hook 措辞。无附件 prompt 形状不变。性能：仅附件消息拼几行文本，无新增轮询/渲染。

## 0.137.0

- iOS muse/dsh 会话与普通 pane（如 hermes）同一拼接画布：侧边栏点击不再弹出 sheet/fullScreenCover，原地换入主画布并左右滑出，左边缘滑回侧边栏、点/拖露出切片、横屏分栏、冷启动恢复上次会话、打开侧边栏展开定位当前行、选中高亮互斥，全部与 pane Chat 一致；除无终端面外一模一样（顶栏无返回键，滑动即返回）。新建 muse/dsh 对话与 # 编号跳转同走画布入口。性能：无新增轮询/呈现层，冷启动无上次会话不拉 hosts。

## 0.136.0

- Web Muse/dsh Chat 与普通 pane Chat 统一续：交接入口不再被 CSS 藏死（caps.handoff_source 门控，muse 可作交接/翻译目标）；队列条 caps.queue 驱动接 muse queue 端点（排队/运行状态、取消）；Stop caps.interrupt 驱动（muse 取消 running 回合，dsh 不露死按钮）；模型只读 chip caps.model_label（Muse Spark 显示、不可点）；乐观气泡+失败重发 harness 与 pane 同管线；compact 布局 native 不再例外、更多 sheet 跳过隐藏项；侧边栏 muse/dsh 行补收藏星与 busy/idle；新建空白会话合成行带完整 caps 模板；dsh files cap 纠正为 false（无端点不声明）；全部 data-cap-* 属性统一导出、目录刷新同步 caps。性能：队列轮询仅 caps.queue 会话 4s、隐藏跳过，compact 菜单打开才测可见性。

## 0.135.0

- Muse/dsh Chat 交互 UI 与普通 pane Chat 统一复用共享组件（ChatSharedUI：ComposerShell 状态胶囊、MessageFooter、TopBar、PlusSheet、SidebarRow），终端不显示，其余 caps 驱动同形态；补分享/交接/Stop 入口。

## 0.134.0

- Muse 会话文件管理（虚拟会话与 Side Chat 通道均支持）：每会话文件根在 Muse 本机（通道 channels/<cid>/files、虚拟 sessions/<sid>/files），服务端经 daemon file.op/file.chunk 请求-响应帧代理 list/stat/download/raw 预览/upload/rename/delete/mkdir，Web/iOS 复用现有文件浏览器（入口「会话文件」）。单文件 ≤32MiB、分片传输、路径 jail 在根目录内、符号链接逃逸拒绝、根目录不可删改。
- daemon 声明 files=True；旧 daemon 未声明时 API 501、UI 不渲染入口（fail-closed）；daemon 离线 503、超时 504、错误 code 映射 404/403/409/413/422。

## 0.133.0

- Muse 会话附件双向（虚拟会话与 Side Chat 通道均支持）：Web/iOS composer「+」上传图片/文件（单文件 ≤32MiB、每消息 ≤8 个、分片上传），服务端存档并在历史中预览/下载；prompt 帧带附件元数据，daemon 用 link token 拉取、验 sha256 后落到对应通道 attachments 目录，inbox JSON 列本地路径供 agent 读图/读文件，校验失败 fail-closed 明确 error。离线排队附件随 prompt 持久化、上线投递。
- agent 回复可回传文件（outbox done JSON 信封 attachments 路径清单），daemon 上传服务端存档，历史渲染图片预览/文件下载 chip；主动 send 同样支持。跨 session 附件隔离、文件名消毒防穿越、done 附件 sha 不符拒绝并在文本提示。
- daemon 声明 attachments=True（files 仍 False，文件管理下一版）；旧 daemon caps 不变、UI 不渲染附件入口。

## 0.132.0

- Muse 通道预创建池：channel.create 由 daemon 原子领取预建 pooled side chat 通道秒回，零 agent 中转、不唤醒任何现有对话；池目标 3，低于水位异步补池（控制 agent 只做补池与改名维护），池空请求排队等待补池自动完成。pooled 通道不广告、服务端不建会话。
- Web/iOS 创建 Muse 会话可选模式、默认虚拟会话：虚拟会话 Muse app 不可见由主聊处理，Side Chat 绑定真实对话隔离唤醒；API mode 参数默认 virtual，side_chat 无 channel 时 422 指引 /api/muse/channels。离线/排队状态明确提示。
- 模型只读标签默认 Muse Spark（provider Muse，env 可覆盖、显式设空隐藏），model_switch 保持 False 无选择器。

## 0.131.1

- Muse 通道创建超时默认 120s→600s：实测 Muse 侧创建 side chat+注册表+hook 约 4 分钟，120s 会把最终成功的创建报成 504。

## 0.131.0

- Muse side chat 通道：同一 muse-link daemon 多路复用主聊默认通道与本地 channels.json 注册的 side chat 通道（channel_id 不透明，chat_id 只存 Muse 本地、绝不发服务端）。hello/channels 帧注册通道，服务端为每通道自动建绑定会话（侧边栏可见），prompt/cancel 带 channel_id 路由到该通道专属 inbox/outbox 与 hook（delivery 到对应 side chat），未知通道 fail-closed 回 error 不落主聊；state/delta/done/error 严格校验通道绑定，跨通道帧忽略。POST /api/muse/channels 经 control 面在 Muse 侧新建 side chat+通道+hook 并返回绑定会话（离线 503、超时 504、request_id 幂等）；chat.create 可带 channel_id 建绑定会话；side chat 可经 outbox/send 主动发消息进绑定会话历史（按 id 去重）。旧 daemon 无 channels 时行为不变。

## 0.130.0

- Muse Chat 统一实现：服务端合并下发同构 capabilities（terminal/transcript/translate/share/handoff_source/handoff_target/model_label/model_switch/attachments/files/queue/interrupt/prompt_card/rename/archive），pane 与 dsh 行补同名字段，旧 daemon 缺字段 fail-closed 隐藏；客户端只认 cap 不认 id 前缀。Web 放行译 chip/share/fav/compact 菜单（CSS 整片隐藏改 cap 属性），状态 elapsed；队列 GET/DELETE 取消（daemon cancel 帧）、交接源读 muse history/目标 direct submit、分享适配（快照=muse messages、输入=submit、allow_terminal/model 强制 false）、needs-you done/error 进 inbox、@委派目标按 cap 放行；model 只读 chip（hello 带 provider/model/effort）。附件/文件/作答卡/工具步骤/steer/终端/Git/Diff 无 cap 不显示。
- iOS 同一 Chat 按 cap 显隐：草稿持久化（draft-muse:<sid>，300ms 防抖）、搜索/大纲（打开才索引）、气泡复制/引用/编辑、状态胶囊（单一 SSE activity + elapsed）、标题改名/归档、+菜单（附件/翻译/快捷语/队列）、翻译全套（TranslationStore，chatKey muse:<sid>）、乐观气泡/重发、队列取消、model 只读 chip。delta 100ms 节流、Equatable 行不变。
- muse-link daemon 自启：5s inbox hook 开头幂等拉起 supervisor（VM 重启后自恢复，显式 stop 不复活），run.sh 兜底代理环境（凭据只从环境/egress profile 取，不进仓库）。

## 0.129.0

- 新增 Muse 直连（plugins/muse，多 Muse 注册）：daemon 出站 WebSocket 接入 /api/muse/link，hello 带 muse_id/name/capabilities 注册（共享 token 自动注册或每 Muse 独立 token），registry 持久化，侧边栏每个 Muse 一行 Chat（muse:<session>，默认会话「巨妍」），支持流式 delta、按 Muse 路由的离线队列与重连按序下发；chat.create/list/history/send HTTP 面与 /api/muse/events 状态事件 SSE；relay peers/ask/message 可按 #N 或 muse:<session> 寻址并路由到所属 Muse。未配置 token 时不装饰侧边栏、link 端点拒绝连接。

## 0.128.0

- iOS 对齐 main 0.127.3 第一批（续）：dsh 补齐会话目录、命令/技能、模型切换、交付文件预览/下载与附件上传；dsh/translate 插件未启用、加载失败与真 404 分开提示，禁用后页面降级、重新启用回前台恢复。

## 0.127.4

- iOS 适配 0.124–0.127.3：外部机器人密钥重置（保留编号/信箱/Relay 授权，409 不自动重试）、结构化 Chat 创建与 Claude/Kimi/Hermes 界面切换、空会话清错误缓存、队列后台任务/未确认呈现、agy 标签。
- iOS 新增默认关闭的性能采样（设置→诊断）：帧直方图/hitch、输入到 vsync、body 计数、内存，10 秒汇总进诊断日志；DSH 行 Equatable 防打字重渲染。

## 0.127.3

- 外部机器人创建后自动定位到一次性密钥，可单独复制密钥或完整接入说明。管理员可重置遗失的密钥，保留编号、信箱和 Relay 授权，旧密钥立即失效。

## 0.127.2

- 修复同目录新建 Codex 窗格串入其他 Chat 历史的问题。根据当前进程持有的会话锁查找记录，首条消息写入前保持空白。联邦转发保留空会话状态，客户端可清除错误缓存。

## 0.127.1

- 修复非交互式 tmux 启动 agy 时缺失主机网关配置的问题。新建原生终端和 ACP Chat 沿用网关可用的默认模型，保留显式选择和续聊模型。

## 0.127.0

- 检测 Antigravity CLI（agy），支持新建原生终端或本机结构化 Chat。ACP 支持按 ID 续聊、模型列表和切换、工具活动及选项审批。未变化的消息复用已核对的缓存。

## 0.126.0

- Kimi 本机托管会话支持在模型菜单切换 ACP 和原生终端，核对原会话后续聊。ACP 支持休眠唤醒与多个待答请求。
- Hermes 支持按会话切换网关发送和终端发送，保留 TUI。兼容新版网关逐题返回的 clarify 请求，收不到发送回执时不会再向终端粘贴。

## 0.125.0

- 本机 Linux 新建 Claude Code 和 Bot 对话保留原生终端，通过 PermissionRequest 在 Chat 作答和逐次审批。手动终端作答仍然可用，不修改全局设置。
- 托管的 Claude 对话可在模型菜单切换原生终端和结构化 Chat，重启时使用原会话 ID。切换前核对草稿、待答和后台活动，整合休眠和唤醒验证。

## 0.124.0

- Linux 本机新建 Codex 可选「结构化 Chat + 终端」，共用每个窗格独立的 App Server。Chat 支持原生排队、绑定回合的追加消息、审批与问答，显示后台终端摘要。普通会话保持原有入口。
- 持久队列在提交之前记录投递阶段，跨进程互斥领取。崩溃或回执丢失时标记「发送未确认」，避免重复输入。切换 Chat 后忽略旧窗格的迟到响应。
- 委派结果回送前核对原会话，可唤醒匹配的休眠会话。跟踪期限参考最新回执，已开始回送却未确认的结果仅核对记录。

## 0.123.1

- iOS shared PaneActivity status model: sidebar and Chat use one judgement (needs-answer/busy/idle/unknown), Chat enriches with transcript waiting; fixes Chat idle while sidebar busy.
## 0.123.0

- Chat 发送和接收共用服务端语言占比判断。目标语言达到 80% 或没有可译正文时跳过模型及 Harness 调用，网页保留原文，省去重复预览和双语气泡。

## 0.122.1

- iOS 图片编辑画笔坐标修复：画笔层经 .position 放置后手势坐标是整个画布空间，此前未减显示图片左上角偏移，竖图两侧留边时墨迹整体偏右（横图偏下）；现按图片原点归一化，落点与触摸一致。单击留圆点。
- 交互确认 fresh 核对读不到时自动重试两次再提示（iOS 与 Web）；命令或选项真变化仍立即中止不重试，POST 提交绝不重试。

## 0.122.0

- 休眠检查区分历史回执与仍需处理的委派。按最近一次状态变化计算七天窗口，保留原始收发记录。
- Kimi 恢复原对话时识别启动阶段的缓存选择菜单和已完成的压缩。保留用户选择，压缩中、未发送输入、其他审批和身份不明时继续阻止休眠。

## 0.121.1

- iOS 待处理点开改走主导航（此前无关闭按钮的全屏页退不出来，标题还是原始窗格 id），兜底全屏页补关闭按钮；服务端待处理读时清理过期项（超过 12 小时未决自动标已过期，不再等新记录才清理），已处理历史不再冒充正在等。

## 0.121.0

- 会话翻译绑定所选 Harness 的原生会话与进程，网页选择目标时提示确认。排队期间复查设置，防止串发、自译与超时重发，翻译内容不再重复写入中继记录。
- 修复翻译插件设置的状态提示与搜索加载竞态，保留模型线路、外部 Bot、DSH 和 iOS 的设置兼容性。

## 0.120.3

- iOS 待作答卡修复 #32 实况：prefix_choice 同响应解码不再二次读取（联邦窗格超时进核对中断），中断后有界自动重新核对恢复，命令票据核对失败自动重读一次；卡高收紧、长命令详情限行，不再占大半屏。

## 0.120.2

- iOS 互动交互卡美化：实色暖渐变气泡背景、连续圆角、轻阴影与橙色描边，标题图标渐变，选项卡圆角加大、选中轻阴影（无毛玻璃，性能第一）。

## 0.120.1

- iOS 待作答卡：无待答不再残留显示（提交后/核对为空自动收起，页内卡加关闭按钮，不再展开整屏原文）；确认分发对齐 Web（Hook 已验证选项走 prompt/choose，仅未验证或记住前缀走 position 核对），修复联邦窗格点确定显示无法确认且未提交。

## 0.120.0

- 翻译不止指定模型：新增引擎选择，可指定 Harness 或 Bot 会话翻译（Web/iOS 设置页搜索选择，含外部 Bot 与 DSH；目标只取已保存设置，忙/超时明确报错，旧模型配置保留可切回）。

## 0.119.2

- iOS 同步 main 0.111–0.119.1：发送翻译（译按钮、本对话/全局默认、可编辑预览、双语气泡、自动/手动回复翻译、插件设置、偏好跨设备同步、直接发送重试）、交互确认改 Chat 页内卡（不再弹窗，未经验证/只读按 Web 分级快捷键）、交接撤销/模型摘要/搜索选择。

## 0.119.1

- 修复交接目标和压缩会话无法按聊天正文、待答提示搜索的问题。两处均复用侧边栏的缓存和在线检索，分别显示搜索进度。
- 分享右侧的交接按钮改为随主题变色的单色握手图标。

## 0.119.0

- Chat 顶栏在分享右侧新增 🤝🏻 交接入口。接收方和压缩会话共用侧边栏搜索，支持编号、主机、Bot 名称、简繁体和多个关键词。
- 智能压缩默认通过服务端 APIRouter 调用 DeepSeek Flash，也可指定独立 Harness 或 Bot Chat。预览生成可下载的 handover.md，确认时复用摘要。保留快速交接和按需回查。

## 0.118.0

- Chat 的「译」改为圆角底色，背景高度缩小约三分之一，保留原点击区域。
- 「翻译后直接发送」立即显示原文和翻译状态，清空输入框供继续编辑。同窗格按顺序发送，翻译暂时失败最多自动重试三次。消息下方可重发或移除，发送结果不明时避免自动重复提交。

## 0.117.0

- Codex 命令审批可以在 Chat 选好后直接发送一次 Y、P 或 Esc。明确显示按键与作用，不再要求先进入终端。保留原生审批选项。
- 单条命令的原生请求暂时读不到时仍可改选和直接按键。已结束、只读、多个请求无法区分或上次提交结果不明时不代发。
- 联邦按键先选路再写入，响应丢失时不自动切换地址重复发送。

## 0.116.0

- 主控制台的翻译默认值和对话覆盖保存到服务器。首次导入版本匹配的旧偏好，切换设备后可同步使用。并发修改时提示重新打开，保留较新的保存结果。
- 只同步原文缓存的开关，原文仍留在各设备上。翻译设置页的下拉框随字号调整高度，超长模型名换行显示，Chat 把继承的默认值单独列出。

## 0.115.0

- Chat 支持直接确认更多 Hermes、Kimi、Claude Code 和 Codex 菜单。Gemini 和 OpenCode 的标准选项菜单在可核对前台进程、光标及确认提示时也可作答。保留只读授权，无法核对时可展开实时终端。
- Hermes 支持多题、勾选及完整命令审批。Kimi 勾选后进入复核页，用户另行确认。发送按键后检查画面变化，不自动重发。
- 输入栏「译」与附件等高。可设置此浏览器的全局翻译默认值或单独覆盖当前对话，支持翻译后直接发送，默认保留预览。

## 0.114.0

- Codex 命令审批在没有匹配 Hook 时也可在 Chat 选好后确认。仅对有输入权限、可核实前台进程和完整菜单的窗格开放，支持联邦转接。
- 原生表单和审批卡片可以直接选择「批准并记住命令前缀」。仅显示与当前命令匹配的前缀，不保存为下次默认选项。
- 提交前核对命令、选项、光标和窗格，逐步核实移动，确认后检查审批画面是否消失。结果不明时不自动重发。

## 0.113.1

- Chat 中已核实的待答题和命令审批不再因页面倒计时自动收起。终端或原生请求读取中断时保留选择，允许重新核对，核对期间暂停提交。
- 区分 Codex 请求回放超时、查询失败和审批结束。联邦原生表单提交前选择线路，提交结果不确定时避免重发。需要在 Codex 中确认的选项会直接标明。

## 0.113.0

- Chat 输入框上方新增「译」，每个对话可分别选择发送和接收的翻译方式与单双语展示，支持跟随默认。
- 智能翻译设置移入插件开关旁的齿轮。可分别编辑英译和中译提示词，发送前默认预览、编辑和确认译文，取消后保留草稿。
- 新发送的英译消息支持在同一浏览器显示中文原文，最多缓存 100 条。回复译文保留 Markdown 标题、列表、表格和代码样式。

## 0.112.0

- 网页 Chat 新增[智能翻译插件](docs/chat-translation.md)。可独立开启发送前英译和最新回复自动中译，也可以在复制按钮旁按条翻译。支持模型选择、译文风格、双语对照和仅看中文，自动翻译默认关闭。

## 0.111.0

- 网页 Chat 新增快速、按需、智能压缩三种交接方式。默认按需交接，来源额度耗尽时仍可从已有对话生成交接。确认提交后，接收会话可在 30 分钟内通过 MCP 查询只读快照，支持搜索、分页和撤销。
- 支持绑定设备的跨节点回查。智能压缩需配置摘要模型并单独同意，确认时复用预览结果。配置与范围见 [交接说明](docs/chat-handoff.md)。

## 0.110.6

- iOS 性能扫描第二轮（审计 P0）：OfflineCache 加内存 memo——SwiftUI 每次构造 View 都重算 @State 默认值，侧边栏拖拽 60–120 次/秒曾每次同步读盘+解码至多 12 个缓存文件，现为字典命中，save/remove/换服务器保持一致；Chat 搜索 currentSearchHitId 逐行重跑全量 filter 的二次方（200 条约 4 万次全文扫描/body）改只算一次；Shell 提示符/token 正则与 RelayWire 正则静态化缓存（800 行 capture 原每帧约 800 次正则编译）；主页 plainPreview 只处理前 300 字。App 版本 0.110.6。

## 0.110.5

- iOS 全面性能扫描（性能第一）：文件目录排序移至解码时一次完成（原每击键在主线程对至多 5000 条做 locale 比较排序）；全部 12 处逐行新建 DateFormatter/ISO8601/Relative formatter 改共享静态，文件类型 Set 提静态；BotRelay filtered 每 body 由 6 次降为 1 次、grantedTargets 不再逐行重建 Set，Bots 计算属性同样只算一次；Chat @/技能补全与终端历史搜索分词每击键只算一次（原逐候选重算）；网格/工作区/侧边栏状态扫/待处理角标/设置版本轮询加相等守卫，未变化不重渲染；剩余 15 处毛玻璃材质改实色半透明，消除滚动/终端上方的 backdrop 重采样；全部图片改降采样解码（长边 ≤2048，预览 ≤4096，原 48MP 图约 192MB 位图）并加 NSCache；终端输出每 tick 喂入预算 128KB（原单帧至多 1.5MB），armed 键只在置位时清零避免每键整屏重渲染；设置日志分享改点击才生成（原 body 内同步读 512KiB+3 条正则），预览只存尾部 6000 字；PDF 预览 updateUIView 加文档身份守卫。加载/空状态新增名人格言与文学思辨轮换（静态表、按时钟分桶，零定时器零网络）。另对齐 Web 可爱主题：气泡下时间旁显示主题小图标，绒紫·可爱为小兔（Web --momo-avatar 矢量重绘，零图片解码），其余主题各有小图标。App 版本 0.110.5。

## 0.110.3

- iOS 修复 Chat 输入框打字卡顿：根因是 draft 每击键重跑整个 Chat body，非懒尾部约 40 条消息逐块重做 inline Markdown 解析、代码高亮与只读 UITextView 的 NSAttributedString 重建/全量比较，另有每秒 tick 整页重渲染与时间线逐条新建日期 formatter。消息行与 shell 对话改 Equatable 跳过未变化重渲染；inline Markdown、代码高亮、ANSI 与时间戳解析加内容缓存；SelectableText 未变化不重建；秒级 tick 只在 thinking 时运行，剪贴板状态改打开 + 菜单时采样。全局打开卡顿一并修：气泡去 ultraThinMaterial 改实色半透明（约 40 个毛玻璃气泡的 backdrop 采样）、初始尾窗 40→24、长轮询/队列/账本/WS 抓屏赋值加相等守卫、transcript 缓存落盘与 shell 正则解析移出主线程、未变化抓屏帧跳过全文扫描。App 版本 0.110.3。

## 0.110.2

- iOS 吸收 main 0.109.4–0.110.1：shell Chat 双行提示符上下文分组（用户/主机/目录/时间在命令上方）、sudo/SSH/git 等前台程序保留命令输出对话、Bash 版本提示符/csh/tcsh/BeanShell、tmux 光标区分 Shell 等待输入/命令编辑中；光标位于服务端核实的确认/继续/普通输入提示时显示内嵌作答卡（选择后手动确认提交、409 画面已变化提示，不自动重试），密码提示锁定输入框并提示切终端。抓屏改走 WebSocket（服务端 digest 退避，空闲不发帧）替代 1.5 秒 REST 轮询；大型 Codex 对话尾部增量解析、联邦读取合并与超时为服务端性能项随 main 吸收。终端输出批量喂入 SwiftTerm 并封顶积压；Markdown 解析与 shell 解析加缓存。无结构化 Chat 的窗格首次打开默认终端（手动选择按窗格保留，Chat 仍可手动打开看 shell 对话）；超长消息（>64K）直接纯文本显示不构造 Markdown 树。
- iOS Chat 局部选中复制/引用：正文改只读 UITextView，长按选中若干单词可复制，edit menu 新增「引用」把选区以 Markdown 引用块追加到输入框并聚焦；移除抢长按的气泡背景菜单，整条复制/编辑保留在气泡右下角。App 版本 0.110.2。

## 0.110.1

- Codex 大会话优先从文件尾部按块读取，确认最近轮次、模型和用户消息后按需补齐历史。缺少依据时回退完整解析。按内存预算复用增量缓存，合并同窗格的并发联邦读取。超过 8 MiB 的单行记录跳过并提示，原文件不变。
- 无结构化 Chat 的窗格首次打开默认使用终端。保留手动视图选择和分享权限。超长消息直接显示纯文本，避免先构造大型 Markdown 页面。

## 0.110.0

- 终端 Chat 支持 Bash 版本提示符、BSD csh、tcsh 和 BeanShell。光标位于明确的确认、继续或普通输入提示时，显示内嵌作答卡。选择后需手动提交，服务端复核画面和窗格，不自动重试。密码与敏感输入请使用终端。

## 0.109.5

- 终端 Chat 支持双行 Shell 提示符，将用户、主机、目录和时间显示在对应命令上方，避免混入上一条输出。结合 tmux 光标位置区分等待输入和正在编辑的命令，兼容本机、SSH、WS 和联邦抓屏。

## 0.109.4

- 大型 Codex 对话按追加内容更新，联邦读取为首次解析留出时间。区分子节点连接失败、权限不足和窗格不存在，避免刷新时出现内部错误。
- 普通终端在 sudo、SSH 等前台程序执行时保留命令与输出对话。末行提示确认、继续或密码时显示提醒，密码提示期间暂停 Chat 输入，请切到终端操作。

## 0.109.3

- iOS thinking/idle 状态标签去白色方块背景，改圆角半透明胶囊（ultraThinMaterial + 状态色细描边）；与上面对话气泡间距收紧（滚动区底 10→2、输入框顶 10→4）。App 版本 0.109.3。

## 0.109.2

- iOS 跟随 main 0.109.0 shell-chat：普通 shell 的 Chat 按提示符把抓屏分成命令气泡与输出块，高亮命令/参数/管道/字符串，可切换「查看原文」，无法识别时保留 ANSI 抓屏；状态行显示已同步/画面有更新/画面暂无变化/重连中。thinking/idle 改由输入区外框表达：状态嵌在圆角框上边中间、线条断开，idle 部分线条绿色，thinking 橘黄色且 … 在上边线条游动，去掉输入框下独立状态行。App 版本 0.109.2。

## 0.109.1

- iOS 横屏分页栏折叠/展开（对齐 Web #tabs-toggle）：横屏 horizontal tab 条下方加居中胶囊把手，点按折叠分页栏给 Chat/终端全高（折叠后只剩把手行并显示「分页栏」字样提示，点按展开回来），spring 动画，折叠状态持久化（landscapeTabsHidden，对应 Web tmux-tabs-hidden）。吸收 main 0.109.0。App 版本 0.109.1。

## 0.109.0

- 普通 shell 的 Chat 根据提示符分开展示命令和输出，高亮命令、参数和管道。可切换原文，无法识别时保留抓屏。画面更新提示沿用已有 WebSocket，不增加轮询。

## 0.108.30

- 修复普通 shell 在 Chat 中显示抓屏后切走，静止画面仍在后台反复读取的问题。切换会话时取消旧帧和重连，页面隐藏时暂停抓屏，首帧到达后停止加载计时。
- 远端终端的 SSH 初始化移出 Web 事件循环，挂接期间取消连接也会回收随后创建的终端。

## 0.108.29

- 修复远端 `$HOME` 目录 shell word 与测试期望不一致（HomeDirectoryWordTests 2 FAIL）：余段统一单引号拼成 `"$HOME"'/workspace'`（此前 `shlex.quote` 对安全余段不加引号），含单引号路径正确转义。App 版本 0.108.29。

## 0.108.28

- iOS 侧边栏新建入口（对齐 Web 会话对话框）：tmux session 行（如 sysenv）右侧加 +，在该会话内新建对话，工作目录预填该 session 当前路径（active pane 的 path）可改，窗口名可选（空默认工具名/shell），走 POST /api/panes/{id}/windows 带 path/full_access；Bot 会话不显示（走 Bot 区 +）。服务器/host 行右侧 + 新建会话预选该主机、工作目录默认预填 `$HOME/workspace` 可改（此前 + 不预选主机、路径为空）。服务端展开 `$HOME`/`${HOME}`：本机 create_session 展开为本机 home，SSH 远端拼 `"$HOME"`+引号余段由远端 shell 展开其 home（`~/` 同理，trust 目录换 `~` 形式），联邦转发对端本地展开——不再建字面 `$HOME` 目录。App 版本 0.108.28。

## 0.108.27

- iOS Chat 气泡复制（参考 Web .msg-actions）：气泡下方页脚行——时间在左，用户消息带「编辑」、右下角「复制全部」按钮（透明底、muted 11pt + doc.on.doc 图标，复制整条原文含代码/表格源码，成功变绿「已复制」1.4 秒后恢复）；助手/工具行页脚撑满，复制按钮对齐气泡右下角。局部选中复制：正文 Markdown 文本（标题/段落/列表/引用/代码/表格单元格）启用 textSelection，长按正文选局部复制；整行长按菜单改为挂在气泡背景层与页脚上，长按气泡内边距/块间空隙/页脚仍出「复制全部 / 编辑重发」菜单，链接点击与代码块/表格复制按钮不受影响。App 版本 0.108.27。

## 0.108.26

- iOS 图片编辑器 UI：裁剪改为可拖动框——四角 L 形手柄 + 四边胶囊手柄（大热区）、框内拖动移动、框外暗化、三分网格（拖动时加深）；比例预设（自由/原图/1:1/4:3/16:9/3:4/9:16）为圆角胶囊 chips，锁定比例后四角/四边仍可拖拽缩放（角锚定对角、边保持对边并居中）。标注工具栏圆角胶囊 + 柔和阴影：颜色圆点（选中白圈放大）、粗细圆点、圆形撤销按钮；主工具栏（重置框/旋转/画笔）同为浮动胶囊，选中态 accent 高亮。标注改为图片坐标存储，改裁剪框/旋转后墨迹不漂移；上传流程不变。App 版本 0.108.26。

## 0.108.25

- iOS 外部机器人管理补全（对照 Web/server 路由）：Bots 与 Admin 共用详情页——状态/信箱等待/最近来取/Webhook、通知邮箱编辑（PATCH）/测试/按请求重发、最近请求时间线（存入/邮件/领取/答复）+释放领取、发信邮箱配置入口、删除确认（Admin 滑动删除此前无确认）；创建后显示 Web 同款完整接入说明（MCP/长轮询/WebSocket/OpenAPI/领取答复/邮件/Webhook），名称/邮箱前端校验。Relay：已有授权点按载入编辑、撤销全部、全选当前筛选/清空/全选三权限、授权行显示会话名、MCP 工具清单说明。App 版本 0.108.25。

## 0.108.24

- iOS 文件路线选项：预览页路线菜单按可用候选列出局域网 / Tailscale / 中转 / CF（Cloudflare，存在时），另有自动（Tailscale 优先）；选择持久化，按钮显示当前实际路线。App 版本 0.108.24。

## 0.108.23

- iOS 文件下载统一直连优先：Chat 文件 chips/附件/预览/Markdown 图片 raw 读取统一走直连票据，失败回落主站；文件预览页工具栏加路线切换按钮（直连/主站），显示当前实际路线，切换重新加载。App 版本 0.108.23。

## 0.108.22

- iOS Chat + 菜单重排：选文件/选图片/粘贴图片/模型管理/快捷语放最上面；分享/文件/Git/搜索/大纲/窗格/交接/Diff/Agent/授权移到右上角 Chat|终端右边的 … 菜单（Chat 与终端都显示）。App 版本 0.108.22。
- + 菜单参考 Muse：顶部最近图片横排预览，相机/添加照片/添加视频/添加文件；选图先进编辑器（裁剪比例+缩放平移/旋转/画笔标注撤销）再上传。

## 0.108.20

- iOS Chat 输入框 + 菜单改可滚动 sheet：旧 SwiftUI Menu 约 15 项锚在底部，永远拉到最底、上面选不中拖上去也弹回。改 List sheet（中/大 detent）自由滚动每行可点，动作在 sheet 关闭后执行避免呈现被吞。App 版本 0.108.20。

## 0.108.19

- iOS Chat 状态条移到输入框下面：空间受限的下条做成居中紧凑一行，小动画头像（idle 绿色呼吸光晕、thinking 三点环绕+核心脉冲，类似 Muse 中间头像）+ idle / thinking… provider · model + 耗时。App 版本 0.108.19。

## 0.108.18

- iOS Chat 状态行抄 Web reader-controls：输入框上方常显 idle（绿点）/ thinking… provider · model + 耗时，此前只在滚动区尾部 waiting 时显示，idle 无状态、thinking 易滚出视野。含 0.108.17 网格手势返回/长按预览 Markdown/侧边栏展开当前/双击改名。App 版本 0.108.18。

## 0.108.17

- iOS 网格页手势返回 + 长按预览 Markdown 统一：全屏页支持左边缘右滑返回（iOS 基础手势，方向锁定不与页内横滚/代码块冲突），左滑关闭保留；网格页去掉左上角 ×，靠手势返回。从 Chat 打开侧边栏默认展开当前对话所在主机/会话/窗口（项目/Bot 模式同展开对应组）并滚动定位到该行。双击 Chat 上方标题改对话名（标题区双击改名，Chat 顶部文字区双击回顶不变，不冲突）。长按「预览」不再裸露 Markdown 源码：优先拉结构化 transcript 以 Chat/网格同款 MarkdownView 渲染（角色标签+本地图片解析），无结构化对话时尾部输出也走 MarkdownView。App 版本 0.108.17。

## 0.108.16

- iOS 移除 Chat/终端左右滑动切换（真机误触发太多）：删除 PaneDetailView 的 mode swipe 手势及设置中的开关，只保留顶栏 Chat|终端按钮切换；侧边栏拼接滑动、workspace tabs 横滚等其他手势不变。App 版本 0.108.16。

## 0.108.15

- iOS 后台拉回输入法闪退修复（真机必现：拉回时输入法拉起又退出闪一下）：恢复改单次状态机——generation 令牌保证每次后台只调度一次恢复，恢复 in-flight 窗口内 refocusComposer（onAppear/生成完成/侧边栏通知）一律跳过，不再在 focus=true 与 willShow 之间 toggle 收/升键盘；scenePhase 回 active 且无待恢复时不再无条件 resign（此前前台抖动的第二次 active 边会把刚拉起的输入法退出）；inactive 抖动不覆盖 pending 恢复。日志新增 restore-scheduled/fired/deferred、active-no-resume、refocus-skipped-* 决策记录。App 版本 0.108.15。

## 0.108.14

- iOS Chat 尾部窗口非懒渲染（ui41：自检能检出空白但自动恢复无效，进入/切换/旋转自动定位全落空白，手动下滑才见内容）：只渲染最新 40 条于普通 VStack，行全部物化、contentSize 真实，不再有 LazyVStack 高度估算把 offset 推过内容末端；「加载更早消息」先展开窗口（锚定当前首行）再拉服务端历史，搜索时显示全部。白屏提示文案改「正在恢复…」。App 版本 0.108.14。

## 0.108.13

- iOS 进 Chat 空白视口钳制（carryseed ui40 复现：冷启 #32、侧边栏进 #4 正文全黑，下滑才见最新；点回到最新空白）：LazyVStack 估算 contentSize 在尾部行物化后收缩，contentOffset 落在真实内容末尾之外。实测 dist 负大值（past-bottom）立即钳回真实底部，repin 校验不再把负大 dist 当成功。白屏自检：可见消息数为 0 且 msgs>0 持续 1.2s 判定白屏，自动恢复升级（钳偏移→定位最后一条→强制重渲染）+日志（blank detected/recovered）+「检测到空白，已自动恢复」提示。App 版本 0.108.13。

## 0.108.12

- iOS 后台输入处理参考 Muse：进后台前（scenePhase active→inactive）若正在输入框编辑，先退出输入框并记住光标位置（草稿本就逐字持久化），拉回前台后再弹起输入法并恢复光标；进后台前不在输入区，拉回后也不进入输入区。替代 0.108.11 的回前台强制 resign/重升键盘（持 first responder 跨挂起正是第三方输入法区域白屏的形状）；后台期间生成完成等 refocus 不再试图升键盘。日志新增 background-resign / cursor-restored 决策记录。横屏改为 Web PC 分栏：侧边栏与右侧 Chat 上方横向 tab 同时存在，侧边栏划出时 Chat 收缩到剩余宽度（tab 条完整可见可点，不再被推出右边缘截断），横屏点选会话侧边栏保持打开。白屏换机制（新日志 msgs=58 dist 全程 nil、分步 repin attempt 0–3 全 nil verify-fail）：哨兵几何根本不报，废弃哨兵偏好+scrollTo(哨兵)，改 UIKit 桥接实测 backing UIScrollView 的 contentOffset/contentSize 算距底，repin/流式跟随直接 setContentOffset 到真实内容底部，pinned 时内容增长自动重座；DSH 聊天同改。App 版本 0.108.12。

## 0.108.11

- iOS Chat 白屏根因修复（用户日志 0.108.10：msgs=37 pinned=true、多次 repin 但 dist=nil 始终、视口 703→662；%566 视口塌陷 46pt、键盘 willShow/willHide 高频抖动）：LazyVStack 底部哨兵未物化时 scrollTo(哨兵) 是 no-op，改系统级定位——defaultScrollAnchor(.bottom) 让底部先物化（ScrollPosition(edge:) 为 iOS 18 API、部署目标 17 不可用），repin 以最后一条消息 id 强制物化并在校验时重试（dist 采样日志 repin-sample / dist nil↔值跃迁）；refocusComposer 不再无条件 toggle 收/升键盘（focused 且键盘已升起直接 no-op），消除视口高度抖动与 repin 风暴；视口塌陷帧（<80pt）只记日志不 repin。DSH 结构化聊天同改。输入法白屏修复：切后台再回来键盘窗口不恢复（第三方输入法区域空白）时，scenePhase 回到 active 强制 resign/重新升起键盘，键盘可见标志不再跨后台陈旧。横屏侧边栏可划出（整面方向锁定右滑，不再只靠 28pt 边缘条），宽度可在设置「布局与偏好」调节（220–420pt，实时预览横屏分栏比例）。App 版本 0.108.11。

## 0.108.10

- iOS 诊断日志与一键反馈（白屏复现定位）：App 本地滚动日志（512KB 轮转）记录决策链——Chat 进入/消息数变化、transcript 全量/增量/空页忽略/错误与回落、滚动 atBottom/pinned/哨兵距离/repin 与校验失败、键盘显示隐藏高度/输入框焦点/视口高度；只记计数与几何，不记消息全文，写入与上传双重脱敏（token/password/Bearer 抹除）。设置「功能」新增「日志反馈」：预览尾部、一键上传到服务器（POST /api/client-logs，服务端再脱敏限 256KB 落盘 client-logs/ 并返回日志编号）、分享日志、清空。App 版本 0.108.10。

## 0.108.9

- iOS Bots 页简洁化：只列已有机器人（跨主机平铺，副标题带 Agent · 主机），不再按服务器列一堆空白段；外部机器人放上面可折叠，已创建机器人可折叠；两个创建选项并列——「创建新机器人」（多主机时选主机）与「创建新外部机器人」（创建后显示凭据）。App 版本 0.108.9。

## 0.108.8

- iOS Chat 三处截图自检修复：transcript 请求失败（500 等）不再空白——空页响应不再覆盖已显示消息、也不再毒化离线缓存（此前 messages=[]+has_more 的 200 会把缓存尾巴冲掉，下次进入只剩「加载更早消息」+空白），失败时回落缓存尾巴，错误改浮层小提示（不再挤占横屏键盘下的对话区），空 body 文案补全为「服务器返回 500（无详情），请稍后重试」；409 新会话灰色空状态不变。顶栏渐隐带收至标题行底边为止，不再伸入对话区把首条可见行切一半（标题仍贴灵动岛、对话空间不减）。「回到最新」判定改哨兵几何距离 + pinned 意图：键盘升起/旋转/展开实时终端后自动复位到底且 pill 立即消失，真正到底不显示，拖向历史才出现。App 版本 0.108.8。

## 0.108.7

- iOS 进入任何 Chat（窗格 Chat 与 DSH 结构化聊天）默认定位到最后一条消息：首帧/缓存刷新后复位到底，不再停在缓存尾巴顶部；点击输入框键盘升起后复位到最新消息，修复键盘 inset 后 LazyVStack 停在内容外空白（白屏+回到最新）。App 版本 0.108.7。

## 0.108.6

- iOS 横屏 workspace tabs 条加 zIndex，不再被 Chat 顶栏渐隐带溢出覆盖到几乎不可见。App 版本 0.108.6。

## 0.108.5

- iOS 修复 chips 行手势排除 frame 在侧边栏打开后 x 坐标陈旧（画布滑动是渲染 offset，preference 不重发）：排除判定改用 offset 不变的 y 带 + 侧边栏表面范围，chips 行/分组分段起始拖动绝不翻页。App 版本 0.108.5。

## 0.108.4

- iOS 修复 workspace tabs（chips）行滑动仍触发侧边栏/Chat 切换：排除改为起始点几何判定（chips 行与分组分段注册全局 frame，画布手势拒绝起始点落在其中的整次触摸），不再只靠与画布手势竞态的 suppress 标志；被排除/垂直触摸松手也不再按预测位移翻页。
- iOS 横屏：侧边栏不再钉死，恢复与竖屏一样的滑动收起/展开；侧边栏变窄（最宽 300，像 Web PC）；Chat 上方新增 Web 式 horizontal workspace tabs 横排（点选切换、× 关闭、拖动只滚 tabs 不滑画布，与侧边栏 chips 双向同步）。App 版本 0.108.4。

## 0.108.3

- iOS 网格工作区对话格子复用 Chat 的 Markdown 渲染（加粗/代码块/表格/列表/图片不再裸露源码），窄格紧凑字号、代码与表格横滚不破版；最大化格子用标准字号。App 版本 0.108.3。

## 0.108.2

- iOS 侧边栏底部「分组」图标换成 rectangle.stack（展开时填充），与主页/宫格/提醒/设置同一线宽风格。
- iOS Bots 页新增「外部机器人」区，每行进 Relay 权限：已授权列表与逐个撤销、搜索（#618/618 前缀、名称/主机/工具多词）多选目标会话、待授权 chips 可移除、三项权限（发送与委派/提问/上传文件）批量授权逐个 PUT 并报告成功/失败，文案与 Web 对齐（含 MCP 地址与安全提示）。App 版本 0.108.2。

## 0.108.1

- 修复外部机器人 Relay 勾选后仍只显示原搜索结果的问题。新增「＋ 继续添加」，区分待授权和已授权会话，支持逐个移除或撤销。

## 0.108.0

- 外部机器人 Relay 支持搜索、连续勾选多个会话并批量授权。带或不带 `#` 的编号都可以搜索，也可按主机、名称和工具筛选。单独撤销不影响其他会话，批量授权失败的目标保留供重试。

## 0.107.0

- 外部机器人可用原凭证连接 MCP、HTTP 长轮询和 WebSocket。设置中按会话授权提问、异步委派与文件上传。默认只收件，邮件通知保持可选。
- 反向任务按请求编号去重，跟踪原会话的指定回复。超时后可查结果。修复 HTTP MCP 的 Agent 列表漏掉外部机器人的问题。

## 0.106.5

- iOS 侧边栏分组多一个「最近」tab（主机/项目/最近/Bot，置顶逻辑不变）；列表默认更紧凑，设置「布局与偏好」可调列表密度（紧凑/标准/宽松）并实时预览。App 版本 0.106.5。

## 0.106.4

- iOS 侧边栏拼接画布橡皮筋有界（最多 28pt，不再拖出大白边）；底部「搜索」改为「分组」按钮，点击展开/收起「主机|项目|Bot」一行，展开/折叠全部移到「会话」标题后；workspace chips 横滚不再触发侧边栏/Chat 切换；设置里 Bots 白屏修复（hosts 为空时自行拉取，打开 Chat 能跳转）。App 版本 0.106.4。

## 0.106.3

- iOS 窗口与设置改真全屏（fullScreenCover，不再是 .large sheet 的圆角半屏），左滑返回对话，关闭改小 ×。侧边栏打开时收起 Chat 键盘（不再挤占半屏），滑回对话自动重新激活输入框。Chat/终端顶栏渐隐带缩短，首行不再被切一半。App 版本 0.106.3。

## 0.106.2

- iOS 侧边栏左下主机|项目|Bot 分段支持左右滑动切换，选中指示块滑动动画跟随。App 版本 0.106.2。

## 0.106.1

- iOS Chat 新鲜度：首轮 transcript 全量立即刷新（不再带缓存 since 长轮询），增量合并后落盘缓存，进 #32 不再总显示昨天信息。输入框进入/发送后/生成完成自动重新激活。侧边栏去掉 # 编号跳转与更多，展开/折叠全部移到主机|项目|Bot 分段右侧；分享/Bots 移入设置功能区并置顶，服务器信息折叠。窗口与设置 sheet 全屏不再半高。虚拟键盘 enter 与 ctrl+s 置首常显不用滑动。App 版本 0.106.1（吸收 main 0.106.0）。

## 0.106.0

- Hermes 预检和休眠复核检查当前会话及压缩前的后台命令记录。按进程启动时间排除复用的 PID，明确提示仍有后台命令或无法核实，不影响唤醒。

## 0.105.2

- iOS 网格窄格子头部改为标题与控件两行堆叠，不再竖排单字；网格内对话 409（无 transcript）显示灰色空状态，不再报红错。App 版本 0.105.2。

## 0.105.1

- iOS 跟随 main 0.104.0–0.105.0：新建 harness 尚未生成消息时显示新会话引导（新的 X 对话 +「开始提问」聚焦输入框），409 未启动类响应不再报红错，读取失败仍单独提示；Kimi 标题为 Greeting 时 Chat 与侧边栏优先手动名/窗口名；休眠预检/接管诊断文案补齐 0.104–0.105 新增 reason 标签（hermes_workers_unknown、kimi_incomplete 等），休眠面板走同一 API 无需新 UI。App 版本 0.105.1。

## 0.105.0

- 旧 Hermes 没有终端登记时，接管预检交叉核对前台 CLI、打开的数据库、唯一可恢复会话及近期对话。Bot 输入框识别绑定的 profile 前缀和被截短的空闲提示。
- 旧 Kimi 结合欢迎框、进程时间、目录和近期对话预检。区分工具发现、技能刷新与真实输入，无法证实上一轮结束时保留进程。
- 普通消息回执仅在追踪期内阻止休眠。异步委派及待返还结果仍受保护。单个窗格与批量预检使用相同的诊断。

## 0.104.2

- iOS 侧边栏瘦身（下半屏原则）：会话/窗口/dsh 工作区与对话行右侧的铅笔/垃圾桶/+ 三件套删除（长按菜单保留改名/新建/移除/归档，# 搜索替代）；… 菜单只留分享链接/Bots/项目与展开/折叠全部，主机与系统/系统深度/会话休眠/对话快照/导入的分享/Agent 调用/打开分享链接移入设置「功能」区；待处理与网格在侧边栏底部栏（新增网格 tab，格子默认对话模式），结构化聊天不再单独套层——主机树内去掉中间 dsh 行，工作区/对话直接显示，添加工作区在工作区行长按菜单。
- iOS 顶部去 +：侧边栏头与工作区标签条尾部的新建 + 删除（新建会话保留主机头 +）；创建会话双取消修复（去掉外层重复包装）。
- iOS 控件下移：主机|项目|Bot 分段、# 跳转与 … 移到侧边栏底部栏上方；各 sheet 默认半屏可拉全屏；Chat 顶栏只留标题与 Chat|终端，文件/Git/分享/模型/搜索/大纲/待作答/窗格管理/交接/Diff/Agent 调用/授权管理全部移入输入框 + 菜单（终端模式无输入框，… 仍保留在顶栏）。App 版本 0.104.2（吸收 main 0.104.1 后顺延）。

## 0.104.1

- 旧版 Hermes 缺少后台任务表时，预检明确说明原因并保留进程。已知的活动任务仍阻止接管，原会话的唤醒校验不受影响。

## 0.104.0

- 新建 harness 尚未生成消息时展示新会话引导，「开始提问」直接聚焦输入框。已有会话的读取失败、身份冲突继续单独提示。
- 服务器管理的会话休眠增加本机 Linux 预检。旧 Hermes 和 Kimi 对话通过检查后可勾选并确认重启续聊。提交前复核状态，恢复后核对原对话。
- 新建和重启的 Hermes Bot 支持托管。休眠和唤醒检查 Bot 的独立数据目录，忽略已退出的僵尸进程。Kimi Bot 从自己的目录核对会话，空会话单独提示。
- Kimi 动态标题为 Greeting 时，Chat 和侧边栏优先显示手动名称和窗口名，不修改原始对话。

## 0.103.2

- Codex `exec` 是 custom tool，命令藏在 JS input 的 `tools.exec_command({cmd: ...})` 里，此前活动预览仍只显示「运行命令 · exec」；现在服务端提取首条命令并走同一过滤，#32 类 pane 显示真实命令预览，App 版本 0.103.2。

## 0.103.1

- 活动预览补上 `exec` / `run_command` / `execute_command` 工具名：这类 pane（如 #32）此前每步只显示「调用工具 · exec」，现在 Web 与 iOS 都显示过滤后的命令预览和程序标签。
- iOS 顶栏渐隐改为盖在对话之上，滚动文字不再与标题行重叠碰撞，App 版本 0.103.1。

## 0.103.0

- Web Chat 的最近活动增加简短预览，可见常用命令和参数、文件名或子 Agent 的任务开头，最多 56 个字符。检测到常见敏感字段时省略预览。分享页和联邦转发继续只显示动作摘要。
- Hermes 在源端过滤 SQLite 预览。仅有 sqlite3 命令行的节点保留原有摘要。
- iOS 同步活动预览：活动卡摘要与展开行显示服务端过滤后的 preview（命令/文件名/子 Agent 任务开头），App 版本 0.103.0。

## 0.102.1

- Web Chat、主页和多窗口的侧边栏搜索框在有输入时显示 ×，点击可清空关键词、停止当前搜索并恢复列表，焦点留在输入框。
- iOS 对齐：侧边栏与全局搜索已有清除 ×，Chat 内搜索补上 × 清空（焦点留在输入框），App 版本 0.102.1。

## 0.102.0

- Web Chat 只在最新一轮末尾显示一张工具与子 Agent 活动卡。显示最近动作、距上次活动的时间、返回耗时和未返回数。发出下一条消息时立即移除上一轮活动。工作中超过 90 秒没有新工具事件时提示「等待更新」。
- 识别 Hermes 的 tool_call 包装和后台进程操作，区分常用程序、子 Agent 委派和等待。只提取白名单内的程序名、动作和数量，不传命令参数、路径、任务正文或执行输出。
- iOS 同步活动卡：只在最新一轮末尾显示一张，摘要含工作中/等待更新/最近活动、距上次活动时间、步数、未返回与失败数，展开含返回耗时；标签映射（程序/后台进程/子 Agent）与 Web 一致，App 版本 0.102.0。

## 0.101.0

- Codex、Claude Code、Kimi 和 Hermes 的 Chat 在最近一轮显示工具执行步骤。摘要显示最近的动作和失败数，点开可查看最近 32 次调用的名称、时间和返回状态。仅展示原生事件，不显示参数、命令正文、工具输出或思考内容。
- 步骤独立于聊天消息和回执。只有工具状态变化时可增量刷新，保留展开状态，不占 500 条消息名额。
- iOS 同步工具步骤：Chat 最近一轮显示可折叠步骤卡（摘要步数/最近动作/失败数，展开最近 32 次调用的名称、状态和时间），标签映射与 Web 一致；App 版本随本发布为 0.101.0。

## 0.100.2

- iOS 终端模式按 Termius 重做：深色底、绿色等宽无底色文字键行（esc tab ctrl alt ^C ^| ^S ^Z + 右侧四格按钮）；扩展垫 Keypad|Snippets|History|Themes 分段（Keypad 网格含 shift tab/附件/符号/home/pgUp/pgDn/end/paste/del/ins/F1-F12/^_/^L/Alt-r/^X^X 与 Customize/Password 行，Snippets 空态+Create 并接快捷语，History 搜索+本地命令历史，Themes 字号/字体/主题卡网格，Termius Dark/Light、Flexoki、Kanagawa、Dracula、Nord 等可选并生效终端配色）。
- iOS 左右滑动切换 Chat/终端保留，设置里可关闭；底部输入窗与快捷键区域手势排除，不再与快捷键盘拖动冲突。
- iOS 搜索同步简繁双向匹配（吸收 main 0.99.0 的 OpenCC 字表，本地打包无额外请求）：侧边栏、Chat 内搜索（含高亮原字形）、Home/全局搜索、交接目标、@选人、命令/skills 与项目成员搜索全覆盖，搜简体命中繁体、搜繁体命中简体，与 Web 一致。
- iOS 交接会话目标改可搜索列表：统一搜索语法（多词/引号/* 跨段/简繁）过滤目标会话，显示已选与匹配计数，不用在长列表里翻找。
- iOS Chat 双击滚动：顶部区域双击回第一条消息，composer 上方底部区域双击跳到最新消息；chip/按键行等交互区域不触发。
- iOS Chat 大模型回复加气泡：左对齐柔和中性气泡（浅材质淡底、圆角、发丝描边），与 user 玻璃气泡同语言但不带 accent 洗色以区分；代码块/表格/生成文件 chips 在气泡内排版，长文可读。此前 assistant 为去气泡全宽纯文本。
- 恢复 iOS Chat 内 mini 终端预览（对齐 Web #live-tail）：Chat 内常驻「实时终端」入口、默认折叠，展开后实时显示最后 12 行彩色输出并轮询刷新；键盘按钮展开 Web 同款按键条（↑↓←→ Tab Enter Esc Shift+Tab Space Ctrl+C/D/S），按键经 REST 队列顺序发送，不连终端 WebSocket、不 resize 窗口，与全屏终端互不冲突。此前预览只在 agent 忙碌且有输出时才出现，空闲时看不到。
- 修复 iOS Chat 内搜索跳转：输入查询即滚动到首个命中（此前只计数、只有上下箭头才滚动，1/1 命中也停在屏外），远距离命中在 LazyVStack 布局后补滚一次。
- iOS 终端快捷键盘按键密度对齐 Web（34×32、12px 等宽）：此前系统胶囊按钮过宽过高，Esc 被挤出首屏。

## 0.100.1

- 修复 iOS 终端快捷键盘消失：按键条改为终端模式常显（此前只在软键盘弹出通知时出现，带键盘从 Chat 切到终端时不再触发），按键集合/顺序/行为严格对齐 Web 端（主行 ↑↓←→ Enter Tab Esc ctrl alt ^C 粘贴 shift tab，右侧固定更多/键盘；扩展垫导航/控制/符号三组，ctrl/alt 粘滞组合）。

## 0.100.0

- 新增原生 iOS 客户端（`clients/ios`，SwiftUI + SwiftTerm，共享 `clients/CONTRACT.md` API 契约；Android/Windows/macOS/Linux 选型见 `clients/`）：Muse 式拼接侧边栏与 Chat 左右滑动切换（主机/项目/Bot/最近/收藏/workspace tabs 在侧边栏，主机排列严格对齐 Web，无底部 Tab 栏，冷启动直达上次对话）；Chat 全屏沉浸（标题先显示自身编号、Chat|终端小分段贴灵动岛下方无整行背景、玻璃气泡、Markdown/图片/生成文件预览下载、作答卡、composer 附件/skills/快捷语/@委派）；终端、文件、Git、模型、分享、待处理、休眠、快照、DSH 结构化聊天、统一搜索、离线缓存与深链。App 版本号与本发布号一致，设置页可见。
- 新增 APNs 推送服务端：`POST/DELETE /api/devices/push-token` 注册/注销 iOS 设备、`GET /api/devices` 脱敏列表；needs-you 新条目创建时向已注册设备发推送（payload 带 pane_id 深链）。配置走 `APNS_KEY_PATH/APNS_KEY_ID/APNS_TEAM_ID/APNS_BUNDLE_ID/APNS_ENV`，未配置只记日志不发；410/坏 token 自动清理；传输依赖 `httpx[http2]`。
- 新增项目改名/删除端点 `PATCH/DELETE /api/pane-projects`：原子改名（重名 409、未知 404），删除只删项目不动成员 pane。
- Chat 文件路径解析修复：`~/` 按 pane 所在主机 home 展开；相对路径后缀搜索新增 home 锚点加深到 8 层，本地搜索不再剪隐藏目录。

## 0.99.1

- 修复 Kimi 同目录恢复会话时 Chat 可能显示另一段历史的问题。本机和远程读取优先核对原生会话登记，切换会话后重新加载记录，避免把旧消息和新回复拼接在一起。
- Kimi 的快照与休眠唤醒现在可以在欢迎页滚出屏幕后核对会话。识别原生会话进程，未结束的后台任务、未确认的身份和草稿会阻止休眠。通过快照恢复的 Kimi 也能按设置自动休眠。

## 0.99.0

- 侧边栏、Chat 和 Home 支持简繁双向搜索。多词、引号短语和星号通配符均可混用简繁，结果保留原文并按原字形高亮。Home 的 `re:` 正则仍按原文匹配。
- 快速跳转、分窗选择、@ 选人、命令和模型过滤也能匹配简繁字形。使用本地 [OpenCC 字表](web/vendor/opencc/README.md)，无需额外网络请求。

## 0.98.1

- Chat 错误提示跟随聊天区域定位，分页栏展开时不再遮挡左上角的侧边栏按钮。收起顶栏后仍可用悬浮菜单。
- iPhone 和 iPad 的主屏幕应用内可通过系统分享菜单保存文件，取消或关闭后保留当前聊天。覆盖文件预览、DSH 交付、ZIP 和加密设置导出。超过 32 MB 或系统不支持时提示改用 Safari。

## 0.98.0

- [会话休眠](docs/session-sleep.md)支持本机和 SSH / WS 主机的标准 Hermes CLI。先校验终端、会话记录、草稿、审批和后台任务，只退出托管的 CLI。打开 Chat 可先读原记录，确认续聊成功再放行输入。
- 已有 Hermes 可通过重启续聊接入托管。新版本从快照恢复时也会保留托管进程，CLI 启动失败时保留窗格供排查。

## 0.97.1

- 快照支持用最近两轮问答核对 Kimi、Codex、Claude Code 和 Hermes 的原始会话，单次扫描复用候选结果。手动退出 CLI 后也可识别终端末尾的续聊提示。预览显示匹配依据，文字匹配仅供手动确认。

## 0.97.0

- 服务器管理新增[对话快照与恢复](docs/session-snapshots.md)，支持在目标主机保存 tmux 布局、关联原始对话、选存聊天记录副本，预览后按会话恢复。
- macOS 和 Linux 可选定时保存与重启后恢复，提供独立的终端命令。已有会话、无法验证的记录和需要手动核对的对话不会自动启动。

## 0.96.0

- 侧边栏、Chat 和 Home 统一搜索语法。空格分隔的词全部命中即可，双引号匹配原文，星号按顺序跨过中间内容。Home 可用 `re:` 前缀搜索正则。
- Chat 多词结果按消息跳转，分别高亮每个词。单词仍按出现位置跳转。正文搜索不跨消息，较长的摘要会保留两端的命中片段。

## 0.95.0

- 服务器管理新增「会话休眠」，展示托管范围、检查时间、阻塞原因及最近 256 条状态变化。本地托管会话可单独只读诊断，休眠请求和确认已休眠分开显示。
- 修复默认 Codex 启动参数未进入托管的问题。Kimi 按欢迎框会话 ID 核对原始记录，目录截短仍可识别，空会话或身份冲突保留运行。
- 空闲期默认 24 小时，可按节点配置 2、6、12、24 小时。未托管的旧会话和 Hermes 继续运行。

## 0.94.0

- 服务器管理区分主机连通性、窗格列表状态和 WS 客户端状态。通过 SSH 接入的主机不再因未安装 WS 客户端而显示离线。
- 展开「连接详情与历史」可查看最近成功时间、失败阶段、原因和耗时，或单独重新检测。每台主机最多保留 48 组结果，历史跨服务重载保存。

## 0.93.0

- 服务器管理新增和编辑主机时可指定 TmuxWeb 服务账号 `~/.ssh` 中的登录密钥，也可保留自动选择。测试、连接、跳板机和配置导入导出沿用同一选择。
- 可在保存前读取并选择服务器的 SSH 主机密钥，按算法和指纹区分。只改名称或登录方式时保留已固定的指纹。

## 0.92.5

- 远端主机上新建的 Hermes，Chat 不再显示别的会话的内容。此前新窗口的会话登记前的几秒里，读取会"退一步"挑到别的目录的旧对话（比如定时任务），在没有 `sqlite3` 命令的主机上甚至会挑到最早的一条；现在按 Hermes 自己记录的"这个终端开着哪个会话"精确匹配，会话还没建好时显示"等待首条消息"。
- 服务端确认会话还没有消息时，Chat 会丢掉浏览器里缓存的旧对话并清空画面，不再继续显示。

## 0.92.4

- 节点 agent 升到 1.3.2。1.3.0 及更早的 agent 在终端输出里遇到非法 UTF-8 字节后，会每 10 秒多开一个 tmux 监听客户端且从不回收，长期运行会把机器的进程和内存耗尽；请把仍在运行旧版的节点升级。1.3.2 相对 1.3.1 只包含 0.91.0 和 0.92.1 里对守护循环的修复，并更新了版本号以便区分。

## 0.92.3

- 由 TmuxWeb 启动、外面包着保活外壳的会话（例如从侧栏新建的 Kimi），它的选择框现在可以在 Chat 里选择和确认。此前 tmux 把这类会话的前台程序报成 `zsh`，选择框在 Linux 和 macOS 上都读不出来。
- Linux 和 macOS 现在用同一套规则核对"终端前台跑的是哪个 agent"，只是读取进程信息的方式不同。
- agent 升级后旧程序仍在运行时（Linux），不再因为原文件已被替换而认不出它。

## 0.92.2

- macOS 主机上的选择框（Kimi 的缓存过期/压缩提示、切换模型确认、信任目录等）现在可以在 Chat 里选择和确认。此前 Mac 上无法核对前台进程，所有选择框都只能看、不能点，提示"无法核对当前前台进程，请在实时终端选择"。

## 0.92.1

- 没有 systemd 的机器上，停止或重装 agent 时不再偶尔留下一个无人管理的 agent 进程：守护循环刚启动 agent、还没记下它的进程号就被停止时，现在也会把它一并停掉。
- 发布前的检查可以放到另一台机器上跑（`TMUXWEB_TEST_HOST=user@host scripts/publish_release.sh …`），不再占用发布机的 CPU。

## 0.92.0

- 新增两个可选主题：「绒紫 · 可爱」和「松墨 · 商务」，在「设置 → 主题」里选择；默认主题不变。
- 新增控制台布局选项（经典 / 极简 / 工作台）：极简用于窄屏，把顶栏的次要按钮收进「更多」菜单；工作台用于宽屏，把搜索和全屏放到前面。可跟随主题，也可单独指定；布局和主题一样随账号保存，换一台设备也是同一个选择（窄屏专用的布局在宽屏上自动退回经典，反之亦然）。分享页不受影响。（由外部机器人 dot 贡献）

## 0.91.1

- Chat 下方不再堆积旧的跨 agent 消息：只显示当前可见对话开始之后发出的，以及仍在等对方结果的；更早的属于上面的历史。此前上下文压缩后，过去一天发出的通知会全部列在对话下面。
- 外部机器人一行新增「重发上次通知」：把最近一条请求的通知邮件原样再发一次，用来检查机器人不会重复处理同一条请求。

## 0.91.0

- 外部机器人领取请求时会得到一个只属于这次领取的令牌，答复时需带上。领取超时后被重新领取、或被主人释放的请求，旧领取者的答复会被拒绝，不会覆盖当前处理者的结果。未领取直接答复的用法不变。
- 修复无 systemd 机器上 agent 守护循环的残留：它的目录被删除（卸载、测试或缓存清理）后循环会自行退出，不再留在后台不停重启；找不到 `sleep` 时也不会空转占满 CPU；停止循环会同时停掉它启动的 agent。已在运行的旧循环需重新安装 agent 才会换成新脚本。

## 0.90.1

- 外部机器人的通知邮箱直接在它那一行的输入框里填写和保存，格式不对时不能保存，不再弹窗。
- 通知邮件正文增加 `server` 一行（这台 TmuxWeb 的主机名），多台服务器上有同名机器人、又共用一个邮箱时可以区分。

## 0.90.0

- 外部机器人领取请求后不会永久占住：需要答复的请求领取后默认保留 30 分钟（机器人可指定 1 分钟到 24 小时），到期仍未答复会回到待处理；主人也可以提前释放。
- 机器人答复后得到的结果更准确：`recorded` 表示答复已记下，`handoff` 说明它是返回给了还在等待的提问、作为消息发给了提问的会话、发送失败，还是无人需要通知。

## 0.89.0

- 外部机器人可以被邮件叫醒：在「设置 → 外部机器人」填好发信邮箱（SMTP）并给机器人设通知邮箱后，每条请求会发一封只含请求编号的邮件，任务内容仍只在信箱里。发信失败会在 1、5、15 分钟后各重试一次，结果显示在机器人那一行；可点「测试通知」验证。
- 机器人接口补全：只读列出待处理请求（可翻页）、按编号读取、领取（多次唤醒只有一次成功）和 pending / claimed / replied 状态；同一答复重发不会重复送达。原有的 `inbox` 长轮询接口保留。详见 docs/bot-http.md。

## 0.88.0

- 外部机器人信箱：在「设置 → 外部机器人」登记一个 TmuxWeb 之外的机器人后，它和其他 agent 一样有编号，这里的 agent 可以用 `ask_agent` / `send_agent` 向它提请求。机器人通过 HTTP 长轮询取走请求并按编号答复，也可以登记带签名的 Webhook 即时接收。超时后才到的答复会转发给提问的 agent。详见 docs/bot-http.md。

## 0.87.0

- 云端机器人接入：分享页新增「机器人接入」按钮，复制接口地址和只对该会话有效的凭证。机器人一次 HTTP 调用即可向会话提问并拿到回答（`POST /share/<分享名>/api/relay/ask`），并提供可直接导入的 OpenAPI 描述。详见 docs/bot-http.md。

## 0.86.0

- 对话里“查看终端”的按键行，在 Ctrl+D 旁边新增 Ctrl+S（Kimi 用它把排队消息立刻送进当前这一轮）。

## 0.85.0

- 全屏改回一步：整个页面全屏并收起侧边栏，全屏中仍可展开侧边栏；退出全屏后侧边栏恢复原状。不再有“对话全屏 → 页面全屏”两级。
- 设置里移除「实验性」一节（其中的「手动查看交互」开关一并移除，该功能保持默认关闭）。

## 0.84.0

- Kimi 正忙时直接发进去、排在 Kimi 自己队列里的消息，现在也显示在输入框上方的排队条里，带 ⚡：点一下就是 Kimi 的 Ctrl+S，立刻送进当前这一轮，不打断。Kimi 提示“这一轮结束后发出”时不显示 ⚡。

## 0.83.0

- 首次打开更快：终端组件（占脚本一半以上）不再挡在对话前面，改为对话显示后后台载入，或切到终端时载入。弱网（750 kbit/s、300 ms 延迟）下首条消息从约 7.6 秒降到约 4.8 秒，首屏下载从 449 KB 降到 326 KB。
- 脚本还在下载时就先请求会话列表和当前对话，减少一次往返等待。
- 修复：读不到会话文件位置的对话，会让浏览器不停地重复请求对话记录（每秒几十次），现在按正常间隔轮询。
- 修复 0.82.0 引入的问题：控制台里的「设置」打不开。
- 修复：刚打开的对话有时不出现在「最近」列表里。
- 界面：顶栏工具改为安静的一排图标，悬停才出现底色；每条消息下的“编辑 / 复制全部”平时变淡，指向该消息时恢复；手机上会话标题占顶栏近一半宽度，不再被挤成几个字。

## 0.82.0

- dsh 对话的输入框现在支持 `/` 和 `@`：`/` 列出 dsh 自己的命令（如 `/compact`、`/goal`）和技能，命令直接由 dsh 执行并回显结果；`@` 列出其他 agent，选中后写入它的编号。
- 全屏按钮现在分三步：对话全屏（只有对话）→ 页面全屏（连同左侧边栏）→ 退出全屏。不支持元素全屏的浏览器（如 iPhone）仍是两步。
- 移除顶栏的「暂停实时刷新」按钮及其设置项和相关功能。

## 0.81.0

- 顶栏在 Chat / 终端切换按钮旁新增“分页栏”开关：一键收起或展开上方的会话分页，给对话和终端腾出整行高度；选择会记住，刷新后保持。

## 0.80.1

- 修复 Kimi 的“缓存已过期 / 压缩后继续”和切换模型确认在 Chat 里只能看、不能选的问题：刚发出的消息还显示在提示上方时，选项和确认按钮现在照常可用。

## 0.80.0

- Kimi 排队消息上的 ⚡ 现在用 Kimi 自己的 Ctrl+S：消息立刻送进正在跑的这一轮，不再打断它。其他 harness 的 ⚡ 仍是“打断并立刻发”。

## 0.79.1

- 修复在 macOS 节点（登录 shell 为 zsh）的已有 tmux 会话里新建窗口失败、提示 `zsh: <会话名>: not found` 的问题；任何 agent 和空窗口都受影响。

## 0.79.0

- dsh 对话现在和其他 agent 一样有 `#编号`：侧边栏、顶栏和“最近”里都显示，可以按编号或名字搜索，也出现在 agent 列表（`list_agents`）里。
- 其他 agent 可以直接和 dsh 对话通信：`send_agent` 发给 `#编号` 会作为一条消息送进该对话，`ask_agent` 会等这一轮结束并带回它的回答。dsh 对话没有终端，所以不支持“只粘贴不发送”和带回程的委派。
- dsh 对话会进入“最近”，可以固定，固定后双击可改显示名；点顶栏标题可以给对话改名（改的是 dsh 里的名字，两边一致）。

## 0.78.0

- DeepSeek Harness 的工作区和对话现在可以直接在侧边栏管理：`dsh` 行的加号添加工作区，工作区行可以新建对话、改名和移除，对话行可以改名和归档。新建的对话会立即在 Chat 打开。
- 侧边栏的 dsh 分组改为按 dsh 自己的工作区列表和顺序显示，空工作区也会列出；已归档的对话不再出现。
- 移除工作区只是从列表拿掉，文件夹、文件和对话记录都保留。dsh 没有删除对话的接口，所以对话是归档（可在 dsh 里恢复）；归档运行中的对话前会再确认一次。
- dsh 对话现在能看出是否在运行：输入框上方显示当前步骤（例如“运行命令 再次运行动态参数名 JNI”），没有工具在跑时显示 thinking，结束后显示 idle；本轮做过的步骤也按顺序列在对话里，出错的步骤标红。
- dsh 对话可以在模型菜单里切换模型，列表来自 dsh 自己的模型目录，从下一步开始生效。
- 修复模型切换：Claude 在已有回复的对话里会先问“Switch model?”，以前命令停在这个确认上没有生效，现在会替你确认。切换后以 agent 自己的回应为准，成功才显示“已切换”并立即更新当前模型，被拒绝时显示 agent 给出的原因。
- Codex 的模型列表在第一轮对话之前也能列出，并可以选择推理强度；当前模型在还没有回复时取启动参数或 CLI 的默认设置。
- 注意：Claude Code 自己会把 `/model` 选中的模型存成新会话的默认模型，切换成功的提示里会说明这一点。
- 新增 `scripts/remote_regression.sh`：把整套回归放到多核节点上并行跑（见 `docs/remote-regression.md`）。

## 0.77.0

- Claude Code 和 Codex 会话现在也会自动休眠和唤醒：从 TmuxWeb 新建或重启的会话，闲置 24 小时且没有待回答的提问、未发送的输入、后台任务、排队消息和已连接的终端时，进程退出并释放内存；打开 Chat 或在终端按键即恢复原会话。此前只有 Kimi 支持。手动在终端启动的会话不受影响，从 TmuxWeb 重启后才纳入。
- 服务重启不再把休眠推迟 24 小时：谁在什么时候看过哪个 Chat 的记录现在会保存下来。此前每次发布新版本都会让所有会话重新等一整天，实际上很少有会话能休眠。
- 休眠中的会话在 Chat 状态栏显示「已休眠 · 正在唤醒原会话」；只读分享的访客可以看历史，但不会唤醒会话。
- 没有用 `--resume` 启动的 Claude Code 会话，以及执行过 `/clear` 的会话，Chat 现在按进程实际打开的会话读取记录，不再靠屏幕内容猜测。

## 0.76.0

- Chat 里可以直接回答 Claude Code 的提问：识别 Claude Code 2.1.345 的新版提问界面，单选、多选、多题都能在 Chat 选好后点「确认提交」或「提交回答」，不必再切到终端按 Enter。自定义文字回答仍在实时终端填写。
- Kimi 切换模型时的「Switch model?」确认（新开会话 / 压缩后继续 / 保持原样 / 取消）现在会显示在 Chat 并可直接提交；默认权限模式下的缓存过期提示也能识别了。
- 对话记录里用一条分隔线标出上下文压缩（Claude Code 和 Kimi），Claude Code 的斜杠命令显示为输入的原文，例如 `/compact`。

## 0.75.0

- 弱网下打开更快：带版本号的脚本和样式保存在浏览器里，再次打开不再请求；脚本、样式、页面和对话数据以 gzip 传输。网络中断时，控制台和分享页仍能打开上次的页面并显示已保存的对话，恢复后自动更新；退出登录会清除这些保存内容。
- 分享页首屏更快：窗格列表随页面下发，访客用不到的读取不再发请求，对话在脚本下载期间就开始读取；访客终端只传输有变化的行。
- 分享页界面调整：单个会话的分享不再显示侧栏和分页条；顶部用标签标明「可输入 / 只读 / 终端」，网络不稳定或离线时给出提示；只读分享在输入框位置说明原因。密码页重新设计，可显示密码；已结束或不存在的分享显示说明页面。

## 0.74.0

- 分享页改用与控制台相同的 Chat 和终端界面。会话分享按授权显示对话、模型菜单和终端；Bot 分享在侧栏列出该 Bot 的 Chat，可编辑 Soul、User、Memory，新建、改名和关闭 Chat。访客只能访问被分享的会话或 Bot；终端只显示并操作该窗格。宿主调整权限后，已打开的分享页自动更新。

## 0.73.0

- Bot 管理支持带有效期和可选密码的协作或只读分享。访客可按授权查看与编辑 Soul、User、Memory，在该 Bot 中创建、改名、删除 Chat，读写对话、中断和选择可用模型。删除 Bot 仅限宿主。

## 0.72.0

- 文件预览支持折叠和展开，保留网页交互进度；桌面可拖动左侧分隔线或用方向键调宽，并记住上次宽度。

## 0.71.0

- Chat 的 HTML 链接和 dsh 交付文件在预览面板中直接显示网页，支持自包含页面的脚本交互和源码切换。

## 0.70.0

- 新建 harness 会话、窗口和 Bot Chat 时默认完整授权，创建表单可取消勾选。Kimi 使用 Never Ask，Codex 在此模式下独立运行，跳过审批与沙箱。

## 0.69.3

- 路径预览卡按服务端返回的路径类型打开目录或文件；点击「打开目录」仅在文件侧栏进入该目录。

## 0.69.2

- 侧栏显示 dsh 名称，展开箭头与相邻会话同形同尺寸，仅颜色使用主题强调色。

## 0.69.1

- 主机下的会话直接滚动浏览，超大目录按会话名称区间折叠。dsh 入口使用主题强调色的 > 展开标记。

## 0.69.0

- 顶部会话分页保存到服务器，保留最近访问的 10 个；切回旧分页时维持原有排列。长按或右键分页可关闭左侧、右侧，或仅保留所指分页。

## 0.68.0

- Chat 从服务端调用账本按发送时间恢复协作卡。收到回执后保留在对话时间线，刷新和重开页面也可查看。

- dsh Chat 可选择、拖入或粘贴附件，使用分块上传和重试。发送时自动引用 dsh 为当前对话签发的文件回执，支持仅发附件。

## 0.67.1

- 点击分页下方的当前 Chat 标题即可改名。标题和分页使用同一名称来源，确认框显示目标 pane，切换对话后会取消旧的改名。切换顶部会话分页时也保留按钮和桌面侧栏位置。

## 0.67.0

- 所有主题都显示顶部会话分页，可切换或关闭 Chat 和 Terminal 会话。宽屏可从分页栏打开右侧文件面板，手机可横向滑动分页。

## 0.66.1

- 文件预览的按钮、标题、引用和代码使用当前主题配色。dsh 和普通 Chat 共享 Markdown 与源码切换：文本默认按 Markdown 排版，代码文件显示带语言标签的可复制代码块。

## 0.66.0

- dsh 交付文件按原生事件列入聊天，点击后预览或下载。桌面右栏可边读文件边聊，手机使用可关闭的预览窗口。普通 Chat 可展开回复中的本地文件链接，代码、文本、图片和 PDF 复用同一预览布局。

## 0.65.3

- 手机 Chat 顶栏收起时，左上角保留半透明菜单键，单击即可打开侧栏。发送或收起键盘后继续显示精简视图，输入区恢复整行宽度。

## 0.65.2

- 手机 Chat 输入时保留「导航」入口。向上翻看历史或滑到最新消息可恢复顶栏，从消息区左侧向右滑可直接打开侧栏，输入草稿保留。

## 0.65.1

- 主机下的 dsh 对话默认折叠，按原生工作区分组并显示实际对话数。空白会话保留直达链接，工作目录和对话标题分别显示。

## 0.65.0

- dsh 原生会话归入网关所在主机的侧边栏，直接使用 Chat 的 Markdown 消息、搜索和输入框。切换及后台挂起会释放订阅，纯 Chat 会话隐藏终端入口；旧的 dsh 会话链接自动跳转。

## 0.64.0

- 侧边栏新增 DeepSeek Harness 入口。可浏览 dsh 原生会话和实时消息、发送文本并查看只读审批记录，支持通过已固定主机密钥的 SSH 访问网关所在节点。

## 0.63.0

- 本机和 SSH 主机上由 TmuxWeb 新建的原生 Kimi 会话可在连续空闲 24 小时后自动休眠，保留 pane、对话记录、模型环境和授权选项。打开 Chat 可先读原记录，再恢复同一会话；待答、活动终端、未完成的委派及缺失的判定信息阻止休眠。

## 0.62.1

- 节点连接器 1.3.1 串行管理同一主机的 tmux 控制客户端。并发轮询共享同一个客户端，重连和关闭会回收旧进程及管道，避免客户端长期累积。连接器意外退出时，私有控制终端挂断也会释放已挂接的客户端。

## 0.62.0

- 新建 tmux harness 可为本次会话选择原生完整授权。明确选择的工作目录和 Bot 分 Chat 目录使用各工具的工作区信任机制。

## 0.61.0

- Add authenticated per-pane hibernation assessments for Claude Code, Codex, Kimi and Hermes. Check native completion, identity, recent activity, open interactions and unsettled relay work. Report missing observations explicitly.

## 0.60.2

- Remember Chat or Terminal independently for each workspace pane, including federated panes and page reloads. A background terminal releases its connection and resumes in the same view when visible.

## 0.60.1

- Serve the Home board card detail script so tapping a result, note or alert opens its full text. Exercise the installed page's script and stylesheet URLs and the detail drawer across desktop and mobile widths.

## 0.60.0

- Retain the selected text when the mobile keyboard opens or the focus moves between fields. The keyboard's delayed layout adjustment scrolls only the current editor into view. Closing the keyboard keeps the last Chat message in view when following it. Tapping the jump button also keeps the editor focused in WebKit.

- Preserve readable Chat history and drafts when a node returns a temporary read error. A compact retry control shows the reason and the delay before the next attempt, and supports an immediate retry from the conversation.
- Space out repeated failed reads and stop background refreshes when the user pauses a conversation. Resuming, changing panes and a successful response reset the delay.
- Keep a pending request clickable while a neighboring item updates. A touch that began on an expired request cannot open the replacement. Keyboard focus follows the same request or returns to the pending tab.
- Jump to the latest Chat message without dropping an unfinished draft's selection. Activating the control with a keyboard moves reading focus to the latest message. Stack the button above the live status so both stay readable at larger text sizes.
- Keep a restarted tmux control client available for pending-request detection when the old reader exits late. Stale output cannot reset the new attachment’s quiet timer.
- Stop the temporary WebSocket connector before its unit-test home is removed. Running installer tests leaves the caller's configured connector alone.

- Chat distinguishes a directory that is loading, unreachable, empty or waiting for a requested pane. Browse available sessions, return to a recent conversation or create a first local session. Short windows prioritize these controls over the illustration. The composer and pane connection status appear when a conversation is selected.
- Reselecting the active Chat from its sidebar keeps its transcript and unsent draft. Slow directory polls now share an in-flight read. Focus, visibility and timer updates now share one transcript poll. Leaving a conversation cancels its pending transcript downloads, and an explicitly refreshed Chat ignores superseded responses.
- Bot activity pages keep large groups browsable by status, preserve keyboard focus and open at the current conversation. An empty Bot offers its first Chat directly, with the same retry identity as the sidebar plus button.
- The inbox distinguishes identical requests on different nodes, drops duplicates across pages, and shows exact times. Large fleets page through completed and running sessions without mounting every result.

- Switch local and federated sessions from Chat, Home and Grid with Ctrl/Cmd+K or the switcher button. Search uses the cached directory, ranks exact pane numbers first and keeps the field and selected result stable as the inventory changes. Enter accepts a typed target even before the first deferred paint.
- Home opens the selected Chat. Grid focuses or adds its tile. Bot chats open inside the current workspace, retain drafts and reader positions, and surface active and waiting conversations before older chats.
- Open the user-message outline from Chat search to jump to a loaded question. Loading older history and returning to a tab at a different width keep the same message in view.
- Dock the needs-you inbox beside Chat on wide screens, and contain keyboard focus on smaller screens. Pending-request errors can be retried without affecting results.
- Mount expanded directory and project members on demand. All visible branches share a row budget, and pages retain keyboard access, full-directory search and Grid selection. Selecting a pane dismisses its pending or visible hover preview.
- Reduce transcript action markup and keep copy and edit at touch size. Repeated copy preserves its label and keyboard focus. Edit places the original text in the composer.
- Isolate relay call data between test clients so receipt workers from another case cannot affect search and delivery checks.

## 0.59.0

- Show live Bot chat counts and a keyboard-accessible activity view grouped by pending answers, running, idle and unknown sessions. Wide Orca workspaces dock the Needs You inbox beside Chat. Narrow screens use a drawer, and navigation motion follows the device’s reduced-motion setting.

## 0.58.1

- Add original coastal artwork to the Orca workspace, with a shared sidebar masthead, illustrated session tabs and a resolution-aware empty state.

## 0.58.0

- Add the Orca workspace as the initial appearance, with local session tabs, a docked file browser on wide screens, and a mobile drawer. Saved theme preferences still apply.

## 0.57.1

- Read only the selected remote pane when opening Chat or its live terminal preview. On a connector reply timeout, these reads can use pinned SSH and reuse it briefly for subsequent polls.

## 0.57.0

- Validate MCP relay callers before delivery. Local stdio can infer its pane, dedicated stdio clients can bind a pane, and shared HTTP tools report how to supply a missing caller.
- Show local event times on Chat relay cards and order outgoing receipts from oldest to newest.

## 0.56.3

- Keep the mobile Chat transcript visible on launch and return from the background. Opening the mobile drawer after collapsing the desktop sidebar now shows its controls along with the backdrop.

## 0.56.2

- Refuse to archive a legacy Hermes Bot while its gateway owns the database, including when all Chat panes have closed.

## 0.56.1

- Keep a running Hermes Bot gateway at its original physical profile path so it can issue login tickets to new Chats. Migrate the profile after the gateway releases its runtime lock.

## 0.56.0

- Choose Hermes Bot skill and MCP inheritance separately, including imports into existing Bots. Bot Chat lists show conversation topics and respect manual names.

## 0.55.2

- Give Hermes Bots physical named profiles so gateway restarts reuse the node runtime and preserve the Bot’s own sessions.

## 0.55.1

- Give new Bots an editable Soul starter covering purpose, voice and boundaries.

- Initialize an existing blank Hermes Bot profile from its node when opening a Chat or resuming Hermes.

## 0.55.0

- Browse Bot chats across enabled nodes in one sidebar. Start a Chat from its Bot row and manage creation, documents and removal in Bot 管理. Removing an inactive Bot archives its local files.

## 0.54.0

- Seed new bots with model and provider settings on their owning node, preserving separate history, Soul and Memory. Reuse native login storage where supported.

## 0.53.1

- Launch Hermes bots as named profiles of the node’s installation so new chats, resumed sessions and interaction helpers reuse its Python environment. Existing bot data stays in place.

## 0.53.0

- Add a shared Bot sidebar to Chat, Home and Grid. Pick a node, start a bot or a child chat, and edit the bot’s Soul and Memory with revision checks. Registered child nodes gain a configurable bot creation switch. Existing enabled registrations retain access.

## 0.52.0

- Create a node-owned bot home for installed Hermes, Kimi, Codex and Claude Code. Each Chat starts in its own subdirectory, with native profile state shared within the bot. Open another Chat from the host or the bot session.

## 0.51.0

- Add durable asynchronous receipts to device-bound host relay. A stable request ID deduplicates submissions, and the originating device collects marked results for its original conversation after reconnecting.

## 0.50.3

- Let MCP callers request completion reports with the boolean `send_agent.return_result`. Normal clients receive an asynchronous result in the original agent session. Device-bound relay clients receive the marked answer in their tool call.

## 0.50.2

- Remove personal screenshots and replace private deployment details with example addresses and accounts in the host settings, documentation and test fixtures.

## 0.50.1

- Restore the project sidebar for returning browsers on Chat, Home and Grid by giving the shared toolbar script and stylesheet content-based cache keys.

## 0.50.0

- Rename the Settings section to harness管理. Show live installer output, follow the latest download line, and distinguish active, successful and failed upgrades. Collapsing the section dismisses the completed preview for that host and job.

## 0.40.4

- Clear the outbound Chat receipt once the originating conversation acknowledges its delegated reply. The original request and reply remain available in history.

## 0.40.3

- Restore inline pin, rename and favorite controls in Recent sessions, the green pinned group and the tinted active row.

## 0.40.2

- Put session names first in project lists and group recent-session actions under a single disclosure across Chat, Home and Grid.

## 0.40.1

- Show delegated answers once per Chat, in the reverse-direction MCP card. Keep the original request and its delivery status together.

## 0.40.0

- Return delegated replies to the originating agent conversation and render their direction in both Chats. The relay records the recipient turn, the result and the return submission separately.

## 0.39.0

- Delegate from Chat by selecting an agent with a leading @. The picker prioritizes shared projects and searches host, project and pane names. Delivery receipts and task results remain in the inbox.

## 0.38.0

- Share sidebar navigation, host/project views, host and pane totals, and the Settings footer across Chat, Home and Grid.
- Manage harness upgrades and session restarts inside Settings. Installed versions appear first, followed by cached stable-channel versions fetched from upstream.

## 0.37.3

- Resume native Hermes CLI conversations by their foreground terminal binding and exact database record, including gateway-backed local session IDs. Recheck the binding after respawn.

## 0.37.2

- Verify native Kimi restart and resume against its welcome box and transcript, including conversations ending in a failed user turn and Kimi processes that overwrite their launch arguments.

## 0.37.1

- Scope batch restart and resume to one harness on one host. Home names the harness in the confirmation and progress.
- Allow more time to detect Kimi on a cold start and show a retry action when version or updater detection fails.

## 0.37.0

- Restart and resume the selected host’s conversations in one batch, or choose all conversations for one CLI. Home keeps the controls in place while reporting upgrade output and individual restart outcomes.

## 0.36.0

- Inspect and upgrade installed harness CLIs by host from Home. Restart an idle CLI pane in place and verify the resumed conversation, including on administratively authorized federated nodes.

## 0.35.3

- Group backend modules under tmuxweb/ and command-line utilities under scripts/. Keep the existing launchers and data paths. Shorten both READMEs and move the full guides into docs/.

## 0.35.2

- Indent member rows beneath their project headings in the sidebar.

## 0.35.1

- Report a foreground shell at its prompt as idle even if a finished command left progress hints in the scrollback.

## 0.35.0

- Render matched structured relay replies as readable fields with the original JSON available. Return complete object and array answers over the relay while preserving legacy text replies.

## 0.34.1

- Fit outgoing relay receipts to their content inside the chat column on desktop and mobile.

## 0.34.0

- Support signed child relay routes to numbered panes on the host, with independent credentials and a check on the target pane identity.

## 0.33.1

- Discover the installed Hermes command registry in system lib and share prefixes as well as user installations.

## 0.33.0

- Search harness slash commands alongside installed skills. Discover Hermes CLI commands and aliases on the pane host and match underscore spellings to the canonical command. Page long suggestion lists.
- Display cached model choices immediately while refreshing in the background. Read federated model catalogs on the owning node and isolate concurrent Hermes provider lookups by host.

## 0.32.0

- Bind child relay routes to an administrator-enrolled device public key. Require a fresh signed MCP request for discovery and messaging, reject replay across workers and restarts, and ship a stdio signer. Reissue 0.31.0 bearer-only routes after device enrollment.
- Require MCP authentication on hosts with registered child nodes, including hosts previously configured for anonymous standalone use.

## 0.31.0

- Let a child harness use a revocable, expiring host MCP credential to discover, message and query one permitted sibling agent. Honor the destination’s federation policy and report denied input.
- Publish child-owned pane numbers in host relay discovery and resolve them without an open sidebar.

## 0.30.6

- Tighten and align spacing between rows in the Project and Host sidebar views while preserving touch target heights.

## 0.30.5

- Show the running server’s TmuxWeb release number in Settings. List the node connector as WebSocket Transport and remove the bundled demo plugin.

## 0.30.4

- Confirm Kimi cache-expiry choices directly in Chat after rechecking the live menu. Show MCP relay questions and matching replies with route and receipt cards.

## 0.30.3

- Use one import button for shared chats. Check the link at its owner and request the share password when required before adding the chat to the sidebar.

## 0.30.2

- Give server and child-node details the full card width on phones. Keep SSH fingerprints in an expandable disclosure and let users unlock password-protected shared chats at the owner before importing them.

## 0.30.1

- Rename the host management page to 服务器管理 and group servers, federation nodes and imported chats into independently collapsible sections with item counts.

## 0.30.0

- Distinguish connected servers, federation nodes and imported share links in the sidebar. Import a share for browser access, or use its scoped HTTPS Relay link to read and send chat messages over MCP.

## 0.29.0

- Show project members in horizontally scrollable single rows and open single-pane windows directly. Create a detached window and pane inside an existing session from its sidebar button. Chat aliases are shared by the sidebar and the tmux pane title.

## 0.28.4

- Choose a session before opening Chat from a project’s running or waiting count when multiple sessions match. A single match still opens directly.

## 0.28.3

- Recognize Kimi Code's idle-session cache expiry dialog in Chat and the Needs You inbox. Show its four choices, the idle duration and context size when visible, and preserve new drafts while Kimi waits for a decision.

## 0.28.2

- Open newly created panes directly from the creation result, even with a warm sidebar cache. Chat keeps the first outgoing message visible while waiting for a harness transcript, and updates the startup notice in place during retries.

## 0.28.1

- Open the Chat console on first visit and keep the Home sidebar’s Chat link usable without recent panes. Open the shared Settings dialog directly from the Home sidebar.

## 0.28.0

- Preview conversation history and a new request in Chat’s model menu, then continue in another existing harness session. Structured local Claude Code and Kimi sessions can accept directly. Ordinary terminal sessions open with a draft for manual sending. Confirmed target transcript entries provide the cursor for incremental handoffs.

## 0.27.0

- Select a destination or edit checkboxes in Chat for manually started terminal sessions. Kimi questions, approvals, model and trust menus, Codex questions, model, reasoning and command approval pickers, Hermes clarify questions and Claude Code model and question menus support verified positioning. Press Enter in the live terminal to confirm. Matched native forms keep their existing Chat submission flow.
- Recognize documented arrow and Space menus next to an editor when the foreground process, caret and highlighted option agree. Read-only viewers can inspect checkmarks and descriptions. Synchronized panes, ambiguous repeated menus and processes without a verifiable foreground identity stay read-only. Chat viewers share a short-lived sample for the same terminal output. Every write rechecks the pane identity and the selected row on its owning host. Direct SSH and WS execute the complete move on the owning host. Federation enforces the child’s input grant and avoids retrying an uncertain write.
- Restore verified Hermes choices when closing an embedded terminal temporarily clips the prompt on a phone. Add isolated tests with real terminal clients, loopback federation and seven browser widths.

## 0.26.0

- Match Codex command and file approvals to the pane hook and the outstanding request. File cards show affected paths and the patch.
- Offer structured Claude Code sessions with pane-owned permission callbacks, multi-select questions, plan review and cancellation.
- Show simultaneous requests in Chat and the inbox. Hermes polls the gateway with an incremental replay cursor and shares fresh snapshots between readers.

## 0.25.0

- New local Linux Kimi sessions can use structured Chat over ACP. The owning process maps live permission and multi-question requests to explicit Chat submissions. Federation uses the owning node's existing input grant.

## 0.24.0

- Register Codex and Hermes native form adapters independently. Verified requests retain their existing local and federated submission paths.
- Track delegated relay work through execution and delivery, with an incremental results feed and links back to the originating chat.
- Collect Git diff comments by hunk or line, verify the displayed patch revision, and submit the batch to a selected chat.
- Surface metadata-only file read/write requests on the destination server. Its signed-in browser user can decline or take the request for manual processing.
- Split the activity drawer into pending items and results on desktop and mobile.

## 0.23.4

- Show the WebSocket transport as WS in host management and sidebar search. Installation prompts identify the remote program as the WS client.

## 0.23.3

- Label the host connection program 节点连接器 in host management and sidebar search progress.

## 0.23.2

- Read remote Skill metadata over the same host’s pinned SSH connection when the agent cannot finish a scan.

## 0.23.1

- Reuse the fresh sidebar pane listing for remote Skill discovery. When a first slash-menu request encounters a busy node, retry once while the menu is still open.

## 0.23.0

- Sync a private MCPHub Skill group to opted-in host agents. Chat discovers verified local copies, and the hosts page shows the installed revision and synchronization status.

## 0.22.2

- Reuse verified relay locations and recent live Chat transcripts on return visits, then validate the session and transcript signature in the background.
- Report the installed TmuxWeb release in the HTTP and stdio MCP handshake.

## 0.22.1

- Follow relay links inside the live Chat timeline. The composer, live terminal, and incoming messages stay available while reading from the matched turn. Older turns load inline as you scroll.

## 0.22.0

- Open either side of a relay message at its verified incoming turn or exact outgoing receipt. Read subsequent Chat messages in bounded pages on local and federated panes.

## 0.21.0

- Confirm relay messages against user turns in the recipient transcript and persist the receipt. The sender can see delivery even if nobody opens the recipient Chat.
- Render matched incoming messages in their original Chat position with the relay route and a link back to the sender.

## 0.20.1

- Distinguish outgoing relay receipts in Chat with a green dashed frame, a color-coded sender and destination, and delivery status at the lower left.

## 0.20.0

- Double-click the chat title in the console to name that conversation. The name lives in a tmux pane option (`@tmuxweb_name`), so it neither fights the pane title the running program keeps rewriting nor the window name the sidebar shares; an empty name restores the default.
- Ask for one relay answer and wait for complete JSON before returning it. Fast replies use a short initial screen capture.
- Bound file resume conflicts, verify upload receipts and report whether the target's file notification was submitted. Default notifications include the path and size once.
- In structured Chat forms, submitting an incomplete answer focuses the first missing question. Choices stay fixed while the submitted answers are in flight.

## 0.19.0

- Issue revocable native MCP credentials limited to silent file delivery to a pinned pane and working directory. Existing filenames are preserved.

## 0.18.1

- Remove a pane directly from the current project with the member-row trash button. Ungrouped panes show an add button.

## 0.18.0

- Group host and project navigation under labeled icons and keep project creation inside the project view.
- Render Codex command approvals in Chat when the pane and its unique pending app-server request match. Review the command and explicitly submit a one-time decision.

## 0.17.0

- Manage members from each project heading and move a pane or share it across projects from its row. The sidebar editor supports touch and keyboard, and searches local host, session, pane and recent-name metadata together.

## 0.16.0

- Create named projects from the sidebar, including empty projects. One pane can belong to several projects; existing assignments are preserved.
- Expose list_projects, create_project, join_project, leave_project and remove_project_member through the stdio relay and HTTP MCP. Membership changes affect only the named project.

## 0.15.1

- Give screen-detected Codex command approvals one terminal action and show the waiting state in Chat. Read the pane owner’s hook over SSH or its connected agent. A matching live request upgrades the same card to an approval form.

## 0.15.0

- Show outgoing relay receipts in the sender’s Chat, including unconfirmed Enter, target activity, pending input and reply timeout. Link each receipt to its target. Relay observers share recorded progress and ask workers use short captures between full-history checks.
- Group panes across hosts into named projects in the console sidebar. Choose 项目, open a pane, enter a project name and save. Clear the name to remove it. Project membership follows the console account.
- Scripts can report working, blocked, done or idle with `python3 scripts/report_status.py STATE` from their own tmux pane. A report expires after one hour; long jobs may refresh it. Hooks may pipe a single OSC 7501 root record to `--osc`. Use `clear` to withdraw a report. Blocked, error and done appear in the inbox. Reports contain status only and never grant permission.

## 0.14.2

- Render Codex MCP tool permissions in Chat from the app server’s pending request. Show tool arguments and the available permission scopes. Changing a choice keeps it local until the user submits. An unmatched screen opens the terminal for manual review.

## 0.14.1

- Host reachability and pane inventory refresh independently. A connected agent, an SSH port (SSH command via a jump host), or a federation handshake can keep a host online while its pane list is slow. A failed refresh shows the previous list as cached, or an unverified count if no list has arrived.
- Concurrent sidebar requests share probes. Refreshing one host preserves other hosts' updates and does not postpone their next fleet refresh.
- Raise the remote agent's file-descriptor limit on startup when the operating system permits.

## 0.14.0

- Group the console inbox by pending requests, unread completed turns and working agents. Reading a completed turn acknowledges that specific result.
- Show linked parent and child sessions for relay assignments with their task, status and latest result.

## 0.13.2

- Fit recent sessions and their actions inside the left sidebar on landscape phones with display cutouts.
- Show radio choices for verified Codex command approvals as soon as the local terminal poll sees the matching hook. Screen-only approvals explain how to confirm in the terminal.

## 0.13.1

- Show queued Codex questions once in the Chat form. Remove the repeated read-only question and choices below the live terminal.

## 0.13.0

- Answer a verified Codex async follow-up in Chat using the same editable form as Hermes. Submission delivers a user message to the active Codex turn through its local daemon. Federated children verify and deliver their own forms.

## 0.12.3

- Surface queued Codex follow-up questions in Chat. Show the current turn’s latest delivered question as a read-only record, and expose the native Shift+Left shortcut for answering in the inline terminal.

## 0.12.2

- Show the choices and current selection of a recognized Codex command approval in Chat. A screen-only approval opens the inline terminal keyboard for the user to answer.

## 0.12.1

- The Hermes Chat card now opens the live terminal and its inline keyboard together, including after an answer has been submitted.

## 0.12.0

- Relay cursor-confirmed option lists from shared panes on compatible federation children. Show the question, choices and current selection as a read-only message in Chat.

## 0.11.0

- Surface a read-only Chat and inbox notice for a terminal option list when a visible cursor is on its selected row outside a recognizable editor. The check reads the physical viewport without sending a probe key.

## 0.10.3

- Keep each console tab on its own pane and Chat or Terminal view when refreshing after an update, including while a remote host list is still loading.

## 0.10.2

- Show live Codex command approval notices in the needs-you inbox immediately. Opening the inbox keeps pending requests counted until the dialog clears.

## 0.10.1

- Bound Chat search highlighting and scan long transcripts in slices without rewriting message text. Open chat images in a centered, zoomable dialog with the conversation visible around it.

## 0.10.0

- Use a physical keyboard in the focused desktop Chat terminal preview. Surface a complete live Codex command approval as a read-only notice when its native hook is unavailable.

## 0.9.2

- Select or revise Chat choices before confirming. Keep historical input outside the framed Hermes composer from triggering an extra Enter.

## 0.9.1

- Show verified Hermes requests as assistant messages in the active conversation. Chat checks the selected pane independently of the fleet status scan and folds the duplicate terminal preview while a form is open.

## 0.9.0

- Answer a native Hermes clarify batch or one-time command approval in Chat. The gateway validates the live request, and each browser tab restores its unfinished selections on refresh.

## 0.8.0

- Show cached skills immediately and refresh the catalog in the background. Mention numbered panes in the current conversation, with local and federated relay handles.
- Apply a shared iOS-inspired system palette, navigation materials and press feedback across the web UI, respecting transparency, contrast and motion preferences.

## 0.7.1

- Unify the Chat, Home and Grid sidebar headers and active pane styling. Distinguish conversation turns, theme the chat header, and keep keyboard focus visible in the composer and navigation.

## 0.7.0

- Browse installed skill manifests with `/` in Chat. The current pane supplies the skill catalog, including across agent, SSH and federation transports. Choosing a skill inserts its harness-specific invocation into the draft.

## 0.6.6

- Keep the selected pane or prompt visible when navigating composer suggestions with the arrow keys. Label slash suggestions as prompt templates.

## 0.6.5

- Keep server icons, status dots and actions aligned at the minimum console sidebar width. Long host names truncate in the remaining space.

## 0.6.4

- Keep the sub-agent and operation lists separate when switching tabs or panes. Make long lists scroll with readable rows on phones.

## 0.6.3

- Use the Primer Octicons git-branch-24 icon for the Git panel and share-24 for share controls in the console, home and grid.

## 0.6.2

- Fold the Chat terminal keyboard into a bottom-left button and reveal its keys to the right on demand. Round the left scroll shadow in the Chat header.
- Show the interaction card placement selector only when manual interaction inspection is enabled in experimental settings.

## 0.6.1

- Place four arrows, Tab, Enter and Esc in the first view of the live Chat keyboard and both terminal keyboards. The single Chat row scrolls to Shift+Tab, Space, Ctrl+C and Ctrl+D. Each tap sends its native key to the selected pane.

## 0.6.0

- Show a collapsible interaction keyboard directly below live terminal output. Verified menus share the card's selection and submission checks. Screen-only arrow keys move the terminal cursor after a fresh screen check, with confirmation in the native terminal, and the native keyboard can also be opened manually.

## 0.5.1

- Make manual interaction inspection an opt-in account preference under experimental settings. Verified choices and navigation remain available in Chat by default.

## 0.5.0

- Compact the mobile update prompt and move the Chat composer closer to the bottom safe area. Sending a Chat message submits it directly.
- Bring interaction inspection into the live terminal header. Verified native menus show touch navigation and confirmation, using the same revision checks as option clicks.

## 0.4.0

- Package tested changes with a versioned manifest, verify both running nodes, and retain per-release rollback files and deployment receipts.

- Limit the mobile web terminal keyboard to two rows. Expand navigation, control or symbol keys and swipe within each group. The letter keyboard pages sideways and the inline reply terminal keeps one row.
- Retire completed Codex approval cards. Verify the live command and native request before submitting a one-time choice from Chat.
- Expand the color terminal preview by default, keep the sidebar collapse control pinned, and compact the mobile composer toolbar.
- Expose the semantic release in the browser update marker so a deployment from the same Git revision still prompts open clients to refresh.

- Use bracketed paste for multiline messages and verify Enter against Kimi’s framed input. A queue item whose text was pasted but not submitted records the failure without pasting it again.

- Search browser and server caches before reading hosts. Sidebar progress shows completed sessions, elapsed time and the transports used, preferring a connected host agent before SSH.

- Share local and federated panes with separate controls for model selection, terminal view and guest input. Owners can update an existing link. Child nodes still enforce their own permissions.

- Search recent conversation text from the sidebar across local and remote panes. Results include a matching excerpt.

- Merge manual inspection and native interaction notices in one Chat card. Require an outstanding Hermes clarify hook and matching live questions for direct answers. Retire the experimental screen poll and automatic responses.

- Choose whether live interaction cards appear above the composer or after the latest Chat message. Each browser remembers its selection.

## 0.3.1

- Answer multi-question Hermes clarify dialogs in Chat with the mouse or keyboard. Switching questions refreshes the available choices. Reopening inspection dismisses the inline terminal and restores focus to the options.

## 0.3.0

- Answer a live Hermes single-choice question in Chat using its numbered shortcuts. Recheck the visible question before sending.
- Open the native interactive pane inside Chat for typed answers, approvals and multi-step forms.

## 0.2.0

- Show native interaction notices and recorded Codex and Claude questions in Chat. Track synchronous Codex questions until their matching result or turn end. Manual screen previews are read-only.
- Populate Codex model suggestions from the session host's visible catalog. Show the native picker when no catalog is available.
- Host agent 1.2.1 adds batched reads of native interaction notices.

## 0.1.0

- Track a release version independently of the deployed build ID.
- Inspect live TUI interactions in chat. Show option descriptions, boxed menus and supported checklists, with a terminal fallback and a fresh screen check before sending choices.
- Share in-flight transcript reads, waits and prompt captures. Render up to 500 chat messages with keyed DOM updates.
