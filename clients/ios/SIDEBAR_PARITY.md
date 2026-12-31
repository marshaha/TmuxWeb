# Web vs iOS 侧边栏对等清单

基线：Web `web/assets/console-app.js`（renderList）、`sidebar-bots.js`、
`recents.js`、`workspace-tabs.js`、`console-base.css`/`shell.css`；
iOS `clients/ios/TmuxWeb/Views/RootView.swift`。
状态：✅ 已对齐 / 🔧 本次改 / ⚠️ 仍差。

## 结构与密度

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 视图切换 | 主机 / 项目 / Bot / 聊天室 / 最近 / 待办（Host\|Project\|Bot\|聊天室\|Recent\|Inbox） | 主机 / 项目 / Bot / 聊天室 / 最近五段 segmented（GroupMode case 重排、rawValue 中文标签持久化不变），底部栏无障碍标签同步 | 🔧 |
| 列表密度 | 行高 32px、行距 1px、紧凑树 | `.plain` + minRowHeight 30 + 紧凑 insets（原 insetGrouped 大卡片） | 🔧 |
| 树层级 | host → session → window → pane，单 pane window 摊平 | 同 | ✅ |
| 缩进 | session 10px、window 13px、pane 内缩 | leading 10 / 13 / 21 | 🔧 |
| 展开记忆 | treeOpen 持久化，默认折叠 | sidebarExpanded 持久化，默认展开（在线主机） | ⚠️ 默认展开策略不同（移动端少点按，保留） |
| 展开/折叠全部 | 搜索行旁按钮 | 分组栏旁按钮 | ✅ |
| 页脚 | `N hosts · M panes` + 设置 | 底部条同计数（设置在 Tab 栏） | 🔧 |
| 工具条 | 聊天/主页/多窗口/文件/服务器/分享/收件箱/刷新/折叠 | `…` 菜单 + Tab 栏承载 | ⚠️ 形态不同，入口齐 |
| 行数预算分页 | treePage 全局 120 行预算、逐级分页 | 超预算（pane+收藏+最近>120）时各展开段截 30 行 +「展开更多（还有 N）」每次 +30；搜索不截断；段头不计数、非精确全局预算 | 🔧 |

## 主机 / session / window 头

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 主机头 | 图标块 + 状态点（绿/红）+ 名 + 计数 + 缓存标 + 新建/刷新 | 图标块 + 状态点 + 名 + 聚合点 + 计数 + 列表缓存/不可达徽标 + 新建/刷新 | 🔧 |
| session 头 | 名 + `N windows` + 改名✎ + 新建 pane＋ | 同（原 pane 数、工具只在长按） | 🔧 |
| window 头 | `window: window_name` + pane 数 + 改名✎ | 同 | 🔧 |
| 聚合状态 | —（靠叶行状态点） | 聚合点（待答橙/忙蓝） | ✅ iOS 额外 |

## Pane 行

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 第一行 | active 点 + `#编号` + 等你 + target（单 pane: `window: name`；多 pane: `pane index · command`）+ 星 + 状态点 | 同构成（原 provider 胶囊+忙碌小点已去） | 🔧 |
| active 字段 | 服务端 `active` | Models 新增解码 | 🔧 |
| 标题行 | custom_name > 最近别名 > title > window_name | 同优先级（paneTitle：别名=最近 label 否则收藏 title；树/收藏/tab strip 共用） | 🔧 |
| 路径行 | path 单行 | path 单行中段截断 | ✅ |
| 选中态 | `.selected` 高亮 | 抽屉同一棵树内当前 pane accent 底+勾（最近/收藏/树/Bot 话题行）；列表页 push 无选中概念 | 🔧 |
| 未读点 | — | 蓝点 | ✅ iOS 额外 |
| 长按/右键菜单 | 改名/收藏/预览等 | 打开/收藏/改名/文件/Git/模型/分享/项目/置顶/预览/关闭 | ✅ |

## Bot

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| Bot 名来源 | catalog `bots[].name`（/api/hosts/{host}/agents） | 接 catalog（原用 session 名，中文名 bot 显示 `bot-<id10>`） | 🔧 |
| Bot 行 | 头像首字（hue=host/botId 哈希）+ 名 + `host · agent` + 活动计数 + ＋ | 同 | 🔧 |
| 活动计数 | `N 待答` / `N 运行` / `N Chat`，点开活动视图 | 同文案/配色，点开活动页 | 🔧 |
| 活动视图 | 等你回答/运行中/空闲/状态未知四段，16/页，待答带问题标题 | 同 | 🔧 |
| 话题命名 | custom > topic（仅通用 window_name）> window_name > title | 同规则（原 topic 无条件覆盖 custom） | 🔧 |
| 话题行 | 单行 + 状态 + ✎ 改名 | 单行 + 状态点 + 等你 + 未读 + ✎ | 🔧 |
| 话题分页 | 8 起，每次 +24，收起 | 同（原 8 后全展开） | 🔧 |
| 零 chat 的 bot | catalog 渲染，可见 | catalog 补行可见 | 🔧 |
| Bot 管理入口 | panel 内管理（新建/文档/工具/分享/删除） | Bot 段头「管理」进 BotsView | 🔧 |
| 新建 chat | name=chat、agent=catalog、chat_id 失败重试复用 | 同；chat_id 单槽 pending（成功/换 bot 清除，无窗格响应也算失败保留），失败横幅带「重试」 | 🔧 |
| 主机/项目模式 bot 可见性 | 树含 bot session，Bot 独立 panel | Bot 只在 Bot 段（用户定的分段形态） | ⚠️ 形态差异，保留 |

## 聊天室

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 分段位置 | Bot 与最近之间（Host\|Project\|Bot\|聊天室\|Recent\|Inbox） | GroupMode 顺序 主机/项目/Bot/聊天室/最近（rawValue 不变），listSections 显式 .room 分支（不落项目段）；reveal 展开 `rooms`/`room:<id>` 不依赖段序 | 🔧 |
| 房间列表 | 房间行 + 新建 | collapseHeader「聊天室」段 + 新建按钮；行 = 头像首字 + 名 + 成员数/topic/已暂停 meta + 相对时间，选中 accent 底；展开 key `room:<id>` 显示 topic/项目/成员/消息 seq + 进入按钮；行数预算 cappedCount + 展开更多；搜索按名/topic/项目多词 AND | 🔧 |
| 打开房间 | 群聊面 | 拼接画布原地换入（currentRoom，与 pane/chat 互斥），不弹 sheet，左滑回侧栏与 pane 一致；冷启动 lastSurfaceKind=room 恢复；列表页 push | 🔧 |
| 消息流 | 群消息 + sender 名 + system 样式 | 实色气泡（自己 accent 右、他人 secondary 左 + sender 名/头像、system 居中胶囊）、Markdown 正文、回复引用行、长按回复/@/复制；Equatable 行 + 行数上限 500 | 🔧 |
| 发送/轮询 | composer + 增量拉取；默认 explicit mentions（无 @ 静默 note、@all owner） | composer 焦点状态机复用（ChatComposerModel 隔离草稿、FocusCoverState、侧栏开合 resign/restore）；状态标签明示「@成员唤醒，无 @ 为静默记录」/将唤醒名单，@ 候选 chips 含 @all；client_msg_id 发送、失败同 id 重试；latest 有界首屏 + 连续 cursor after_seq 追尾轮询仅房间打开且前台时（3s，roster 15s），投递未 settle 行按 seqs 独立刷新（不拖 cursor），submitted 显示「已提交」；草稿按房间隔离，精确 mention token（@%40 不唤醒 %4）；无变化不写状态 | 🔧；附件（≤8 件/32MiB、4MiB 分块、token 稳定重试 409 offset 续传、wrapped receipt、file_ids+stable client_msg_id、卡片预览/下载走房间文件端点）；草稿译英可编辑且提及集合不变才替换、气泡译中 inline 双语（room: source，不继承相邻 pane） |
| 暂停/投递/授权 | agent_paused 横幅+恢复、deliveries 聚合+blocker 原因/重新检查、managed access 一键授权/权限/替换/撤销 | 群聊面暂停横幅 + owner 恢复；投递聚合（含 started_at 才计已接单）+ blocker 行（原因/打开 Chat/去授权/重新检查 pending、uncertain/failed 重试/跳过）；成员行一键「授权」（basic ops）、手动「替换授权」确认后以 exact active grant ids replace、managed「已授权」、「权限」高级 ops（privileged/observer/invited 过滤、read/join 锁定）、撤销；token 不进 UI/存储/日志，无手动 grant 回退 | 🔧 |
| 成员管理 | 列表/手动添加/移除/新建 harness；provider/has_read_grant/avatar；Phase1 仅 live harness panes（含 Bot chats） | 成员 sheet：头像（16 预设+默认重置）/harness 名（Codex/Kimi…）/role/ref/未授权读取 + 打开 Chat + 移出；添加只列 live panes/Bot Chat；新建 harness idempotency_key 按 intent 复用。Bot 管理同样 16 预设头像（PUT bot avatar） | 🔧；0.231.5 名册：left/removed 退出名册与提及、历史消息保留 sender、可重新添加，detail revision 防旧响应复活，添加成员搜索常显，删 Bot 立即退 catalog 且旧 GET 不回填 |
| 房间设置 | 改名/暂停/归档/附件目录（mention-only 服务端强制，无开关） | 改名/topic + 仅@唤醒说明 + 暂停/恢复 + 聊天室附件目录（detail directory，可复制）+ 归档二次确认；分享面无聊天室入口。房间人类路由需密码登录 owner cookie，API-token 模式 403 明示 | 🔧 |
| 数据新鲜度 | — | OfflineCache rooms 槽首绘；loadAux 仅聊天室段显示时拉 + 切入时拉，赋值前 Equatable 比较 | 🔧 |

## 最近 / 收藏

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 最近上限 | 置顶全显 + 普通 8 行，置顶/普通分区，相对时间（仅普通行） | 同分区（置顶绿底+semibold+分隔线，普通 8 行+展开全部）；相对时间 刚刚/N 分钟/N 小时/N 天 | 🔧 |
| 操作 | pin/改名/收藏/移除/清空（清空保留置顶） | 同 + 预览（长按，移动端悬停等价）；清空只清普通 | 🔧 |
| 刷新 | 事件驱动刷新 | 20s 轮询连带 loadAux（原只拉一次） | 🔧 |
| 收藏 | 星标 + 主页 | 收藏段 + 行内星 | ✅ |

## Workspace tabs

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 标签 | 编号+标题+关闭×，上限 10，服务端同步 | 同（原关闭只在长按） | 🔧 |
| 长按菜单 | 关闭左/右/其他 | 同 | 🔧 |
| 新增 | ＋ | ＋ 新建会话 | 🔧 |
| 选中态 | 当前 tab 高亮（aria-current + accent 顶边） | accent 底+描边+semibold，滚入可见；抽屉取 current、列表页取最近打开（tabs 末位） | 🔧 |

## 搜索

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 元数据多词 AND / `#N` 精确 | 有 | 有 | ✅ |
| 正文搜索 + snippet 高亮 | 有 | 有（进度/路由汇总） | ✅ |
| 命中计数 | `命中 N 个` | 同 | 🔧 |
| 空结果 | `没有匹配的会话` | 同 | 🔧 |
| 搜索强制展开 | 有 | 有 | ✅ |

## 项目管理

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 成员编辑器 | 项目头成员按钮进编辑器，搜索（多词 AND / `#N`）、成员在前、40/页、非 live 成员保留可移出，点按即时 PATCH | 项目头成员按钮/长按进编辑器，同搜索/排序/分页/非 live 成员；勾选本地暂存，「保存」按 diff 逐 pane PATCH，部分失败停留并重读 | 🔧 形态差：批量保存 vs 即时生效 |
| 候选范围 | 全部 pane（含 Bot） | 全部 pane（含 Bot，带 Bot 标记，447cffd） | 🔧 |
| 单 pane 分配 | 未归入行＋进单 pane 分组勾选 | 长按菜单「项目」子菜单加入/移出（保留） | ✅ |
| 改名/删除 | 无（Web 无入口） | 编辑器内改名/删除走服务端 PATCH/DELETE /api/pane-projects（原子改名无空壳、删除晋升主项目）；旧服务端自动回落成员迁移/移成员 | 🔧 服务端端点随 PR #49 部署后生效 |

## DSH

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 分组 | host → `dsh` 根 → workspace 组（harness 顺序、空组保留、重名加 `· id前6`）→ 对话；非 managed 按 workspace_id/名归组 | 同（原扁平「结构化聊天」一层；Host 新增解码 `dsh_workspaces`） | 🔧 |
| 管理操作 | 根＋添加工作区（预填相邻路径）；managed 组改名/移除/新建对话；managed 对话改名/归档，423 时问停止并归档；移除/归档确认文案 | 同，侧边栏与 DSH 独立页两处；独立页分组键由标题改 workspace_id | 🔧 |
| 搜索 | 对话作为 pane 被过滤、组强制展开 | 按标题/workspace/provider/`#N` 过滤，空组搜索时隐藏 | 🔧 正文搜索不覆盖 dsh |
| 新对话后打开 | 创建后直接打开新对话 | 同（创建接口回 `{session,pane}`，侧边栏与独立页都直接 push） | 🔧 |

## 导入分享

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 树内段 | 主机视图树底「导入的分享」，项目视图不显示，搜索按名+url 过滤并计入命中数，行是外链 | 同位置/过滤/计数；relay（r/w）行进 App 内消息页，普通行开浏览器；空段也显示（带导入入口，Web 隐藏空段） | 🔧 |
| 导入 | hosts 页粘贴链接+浏览器验证 | 树段＋/长按粘贴导入（复用既有验证流）；深链 `tmuxweb://import?url=<encoded>` 预填表单 | 🔧 Web 无深链，iOS 额外 |
| 移除 | hosts 页删除 | 树内长按/左滑移除+确认（Web 树内无移除） | 🔧 iOS 额外 |

## 抽屉 vs 列表页

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 同一侧边栏滑入 | 移动端同一 DOM | 抽屉即 PaneListView embedded 模式（同一棵树：搜索/五段/最近/收藏/tabs），inline 标题+关闭，点 pane 回调原地切换并关抽屉；Bot 管理/DSH/…菜单在抽屉内 push | 🔧 |
| 抽屉数据新鲜度 | 实时 | 打开即刷新 + 20s hosts/9s 状态轮询（与列表页同节奏），关闭取消；与列表页同开时两份轮询并行 | 🔧 |

## 仍差汇总（下一轮候选）

1. ~~最近别名覆盖树内标题；最近相对时间、置顶分区~~（第二轮第2批已做）。
2. ~~tabs 当前选中态；抽屉轮询/与列表共享状态~~（第二轮第1批已做；抽屉与列表是两个实例，展开/分组/tabs 靠持久化 + 每轮 load 重读同步，非共享 @State）。
3. ~~新建 bot chat 的 chat_id 失败重试复用~~（第二轮第2批已做；BotsView 新建 Bot/Chat 仍每次新 id，未纳入）。
4. ~~项目成员编辑器（批量勾选）~~（第二轮第3批已做）；~~项目改名/删除服务端端点~~（残差清零批已做，旧服务端回落迁移）；编辑器候选含 Bot pane（447cffd）。
5. ~~DSH 按 workspace 分组与管理操作；导入分享进树~~（第二轮第3批已做）；正文搜索不覆盖 dsh 对话。
6. ~~长列表行数预算分页~~（第二轮第1批已做按段截断；精确全局预算与真机性能待看）。
7. 默认展开策略与 Web 对齐与否（产品决策）。

## 0.95–0.98 main 同步（2026-12-20）

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 会话休眠面板 | 服务器管理：托管/未托管、阻塞原因、256 条记录、本地诊断 | Admin「休眠」段 + 窗格页 … 菜单入口；`GET /api/hibernation`、诊断 `GET /api/panes/{id}/hibernation` | 🔧 |
| 对话快照与恢复 | 服务器管理：选主机保存（名称/副本）、预览恢复（匹配依据）、删除、定时+开机恢复 | Admin「快照」段 + … 菜单入口；`POST /api/hosts/{host}/snapshots` 全 action | 🔧 |
| 统一搜索语法 | 多词全命中、双引号原文、星号跨段、Home `re:`、Chat 逐词高亮跳转 | 侧边栏/正文搜索/DSH/导入分享同语法（quote-aware 分词+有序通配）；Home 传 `syntax=shared`（含 `re:`）；Chat 按消息跳转、气泡描边标命中 + Markdown 渲染层逐词内联高亮（游标消息更深） | 🔧 |
| Hermes 休眠/唤醒 | 服务端行为（0.98） | 无客户端改动，Chat 打开即读原记录由服务端放行 | ✅ |
