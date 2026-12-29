# iOS ↔ Web 功能对齐清单（2026-12-20 审计，main 0.98.0）

基准：服务端路由表（294 条含静态资源）与 iOS 调用差集 + Web 功能面。
侧边栏细节见 SIDEBAR_PARITY.md。

## 已对齐（有入口+实现）
五 Tab、侧边栏树/Bot 段、Chat（长轮询/乐观/作答卡/Markdown/搜索大纲）、
终端 WS、composer（附件/skills/@委派/队列）、needs-you、文件浏览/预览/下载/
上传/transfer、Git、Diff 审查、模型、分享、handoff、Bots/Admin、DSH、
Grid、imported-chats、休眠、快照、统一搜索、离线缓存、深链。

## 本轮修复（2026-12-20 晚批）
- 生成文件预览/下载：RelatedFilesView/PathLinkText 此前写好但从未接线，
  Chat 里文件路径点不开。现 assistant 消息下常显文件 chips（文件名+路径+
  eye），点开走 fileStat → FilePreviewView（预览/下载/分享）或目录浏览。
  文件页入口仍在详情 … 菜单「文件」与窗格长按菜单。
- approvals 授权管理：详情 … 菜单「授权管理」→ 列表（范围/动作/已自动答
  次数/到期）+ 左滑撤销（GET/DELETE /api/panes/{id}/approvals*）。
  注：Web 前端并不调用这组端点（服务端+MCP 面），iOS 是首个管理 UI。
- relay peers/grants/enable-return：Admin 新增「委派」段——peers 列表、
  签发跨机委派授权（caller/target/TTL，令牌一次性弹窗）、按 id 撤销、
  委派任务「完成后回传结果到原对话」。Web 同样不调用 grants/peers。
- 主机 agent-status：Admin 主机行（WS 传输）下显示 agent 版本/上次传输/
  批次结果未知告警（GET /api/hosts/{id}/agent-status）。
- harness restart-batch：Admin「版本」段每个可续聊 CLI 显示
  「全部重启续聊（N 个会话）」，确认后 POST
  /api/hosts/{host}/harnesses/restart-batch（Web 同 payload：
  本地 pane id + provider + pane_pid）。
- 详情标题用最近别名（custom > recent alias > title，与 Web
  paneDisplayName 一致）；项目成员编辑器候选含 Bot pane（带 Bot 标记）。

## 子节点端点结论（不直连）
`/api/fed/*`（bot-chats、bot-workspaces/{ident}、harness-sessions、
harnesses/restart-batch、panes/{id}/cursor-menu、terminal-input/key/screen）
是子节点侧端点，full_fed_grant 把守，owner 客户端不应直连。用户面等价路径
是 `/api/hosts/{host}/…` 包装（Bot 文档/工具/分享链接、harnesses+
restart-batch）与带 host 的会话创建，均已接线，本批补齐 restart-batch
后无缺口。fed 终端辅助是共享终端的服务端间一腿；Web 前端不调用
cursor-menu/terminal-*（其 terminal-input 是 DOM 输入框），iOS 的 WS
终端 + 作答卡已覆盖可见行为，不加死入口。

## 残差清零批（2026-12-20 深夜，用户下令「完整的补全」）
- Chat 搜索逐词内联高亮：在 Markdown 渲染层做——
  InlineMarkdown.applyingHighlight 按 highlightPieces（多词 AND /
  双引号原文 / 星号有序分片，与统一搜索同语法）标记渲染后文本，
  覆盖段落/标题/列表/引用/表格/代码块与 activity/system 纯文本行；
  黄底黑字双模式可读，搜索游标所在消息底色更深，气泡描边保留。
  正文搜索 snippet 高亮同步改黑字（原 primary 在深色白字黄底不可读）。
- 入口前置：详情顶栏 … 旁常显文件（folder）/Git（branch）小图标
  （secondary 色，不挤标题/Chat|终端分段）；composer + 菜单置顶
  文件/Git/分享/模型（经 ChatToolRequest 转 PaneDetail 开 sheet，
  … 菜单保留全量入口）。模型另有 composer 工具行与非沉浸 chip。
- 项目改名/删除服务端端点：PATCH /api/pane-projects {from,to}、
  DELETE /api/pane-projects {project}（名在 body，项目名可含 /）。
  HomeStore.rename_project 原子改 projects/主成员/链接三表无空壳，
  重名 409、未知 404（detail「项目不存在」）；delete_project 删项目
  与成员关系、成员 pane 不动，主项目被删时晋升最小剩余成员。
  iOS 改走新端点；旧服务端（404/405 且无「项目不存在」detail）
  自动回落成员迁移/移成员，确认文案明示。服务端测试：
  test_project_receipts.test_rename_and_delete_project +
  test_tmux_web.test_project_rename_and_delete_endpoints 全过。
  注：端点随 PR #49 合并部署后才在生产生效，部署等 trunk；
  Web 前端与 MCP relay 未加改名/删除入口（超出 iOS parity 范围）。
- APNs/Widget 代码完整性复查：entitlements 双 target App Group
  一致（group.com.tmuxweb.app = AppGroup.suiteName）、widget 深链
  tmuxweb://needs 与 tmuxweb://pane/<encoded> 与 DeepLink 解析一致、
  服务端 payload pane_id 与点击处理一致、注册/注销端点一致。
  本批修复：Info.plist 补 UIBackgroundModes remote-notification；
  打开 App/回前台清角标；退出登录注销推送令牌并清空 widget 数据；
  widget 最近标题空 label 回落 title；推送关闭时状态文案不再误报
  已注册；entitlements 注释写明 aps-environment 与 APNS_ENV 须
  同步切换。仍需签名才能验（见下）。

## 未对齐
### 部分实现
- 截图验证（carryseed 模拟器，2026-12-20 深夜，your_files/ui9-*.jpg）：
  ui9-approvals 授权管理 sheet 打开、空态加载完成；
  ui9-relay 委派段 peers 列表加载完成（签发/撤销段在其下）；
  ui9-snapshot 对话快照面板点开、保存位置/定时段/快照计数加载完成；
  ui9-highlight 多词搜索「Codex_bot MEMORY」两词逐词黄底高亮+
  气泡描边+1/1 计数；ui9-light ChatGPT 浅色主题 Chat 详情
  （顶栏文件/Git/… 常显）。顶栏经三轮收窄（8f41997/129aad4/
  72c9f6b）后图标与 Chat|终端分段齐全，标题让出 #编号保文本。
  设置页推送状态如实显示注册失败（无 aps-environment entitlement，
  无签名包预期），见需签名节。
- 正文搜索不覆盖 dsh 对话：与 Web 一致（Web searchCandidates 同样跳过
  dsh:，服务端 pane-content 对 dsh 无 transcript 路径），非缺口
- 默认展开策略与 Web 不同（产品决策）
### 需签名才能验
- APNs 真推送：需带 aps-environment 的 provisioning profile
  （TestFlight/开发者证书；侧载重签通常剥离）。entitlements 现为
  development（沙盒），与服务端 APNS_ENV=sandbox 默认一致；
  分发构建须改 production 且服务端 APNS_ENV=production，并配
  APNS_KEY_PATH/APNS_KEY_ID/APNS_TEAM_ID（.p8）后 sender 才真正
  发出——三者缺一推送静默不到达，Settings 状态行会显示
  「服务器尚未配置 APNS_*」。无签名包只能验注册失败路径与状态文案。
- WidgetKit 小组件：需 App Group 在开发者后台注册且双 target
  profile 均含该 entitlement；侧载重签可能剥离/拒绝扩展，
  届时 widget 只显示占位。无签名包只能验代码一致性（已复查）。
### 不适用
- client-trace、events/inflight（Web 遥测）、静态 assets、bot openapi/claim（外部 bot 用）
