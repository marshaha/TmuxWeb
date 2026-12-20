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

## 联邦端点结论（不直连）
`/api/fed/*`（bot-chats、bot-workspaces/{ident}、harness-sessions、
harnesses/restart-batch、panes/{id}/cursor-menu、terminal-input/key/screen）
是子节点侧端点，full_fed_grant 把守，owner 客户端不应直连。用户面等价路径
是 `/api/hosts/{host}/…` 包装（Bot 文档/工具/分享链接、harnesses+
restart-batch）与带 host 的会话创建，均已接线，本批补齐 restart-batch
后无缺口。fed 终端辅助是共享终端的服务端间一腿；Web 前端不调用
cursor-menu/terminal-*（其 terminal-input 是 DOM 输入框），iOS 的 WS
终端 + 作答卡已覆盖可见行为，不加死入口。

## 未对齐
### 部分实现
- Chat 搜索逐词内联高亮未做（气泡描边标命中消息）——本批未做，留残差
- 快照面板 carryseed 点开验证：待本批装包后截图（ui9-snapshots）
- 正文搜索不覆盖 dsh 对话：与 Web 一致（Web searchCandidates 同样跳过
  dsh:，服务端 pane-content 对 dsh 无 transcript 路径），非缺口
- 默认展开策略与 Web 不同（产品决策）
### 入口深
- 文件/Git/模型/分享等在详情 … 菜单内（已加消息内文件 chips 缓解文件一项）
### 需签名才能验
- APNs 真推送（服务端未部署+需 entitlement 签名）、WidgetKit 小组件
### 服务端无端点
- 项目改名/删除（iOS 以建新迁移/移成员实现，留空项目壳）
### 不适用
- client-trace、events/inflight（Web 遥测）、静态 assets、bot openapi/claim（外部 bot 用）
