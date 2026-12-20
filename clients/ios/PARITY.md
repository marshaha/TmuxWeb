# iOS ↔ Web 功能对齐清单（2026-12-20 审计，main 0.98.0）

基准：服务端路由表（294 条含静态资源）与 iOS 调用差集 + Web 功能面。
侧边栏细节见 SIDEBAR_PARITY.md。

## 已对齐（有入口+实现）
五 Tab、侧边栏树/Bot 段、Chat（长轮询/乐观/作答卡/Markdown/搜索大纲）、
终端 WS、composer（附件/skills/@委派/队列）、needs-you、文件浏览/预览/下载/
上传/transfer、Git、Diff 审查、模型、分享、handoff、Bots/Admin、DSH、
Grid、imported-chats、休眠、快照、统一搜索、离线缓存、深链。

## 本轮修复
- 生成文件预览/下载：RelatedFilesView/PathLinkText 此前写好但从未接线，
  Chat 里文件路径点不开。现 assistant 消息下常显文件 chips（文件名+路径+
  eye），点开走 fileStat → FilePreviewView（预览/下载/分享）或目录浏览。
  文件页入口仍在详情 … 菜单「文件」与窗格长按菜单。

## 未对齐
### 缺失（服务端有端点，iOS 无入口）
- approvals 授权管理：`GET/DELETE /api/panes/{id}/approvals*`（授权列表/撤销/used）
- relay grants/peers：`/api/relay/grants*`、`/api/relay/peers`、tasks enable-return
- 联邦 Bot：`/api/fed/bot-chats`、`/api/fed/bot-workspaces/{ident}`
- 联邦 harness：`/api/fed/harness-sessions`、restart-batch（本机 harness 已有）
- 主机 agent-status：`/api/hosts/{host_id}/agent-status`
- 联邦终端辅助：fed cursor-menu / terminal-input/key/screen（WS 终端已覆盖主路径）
### 部分实现
- Chat 搜索逐词内联高亮未做（气泡描边标命中消息）
- 快照面板未在 carryseed 实际点开验证
- 正文搜索不覆盖 dsh 对话；项目成员编辑器候选不含 Bot pane
- 详情标题未用最近别名；默认展开策略与 Web 不同（产品决策）
### 入口深
- 文件/Git/模型/分享等在详情 … 菜单内（已加消息内文件 chips 缓解文件一项）
### 需签名才能验
- APNs 真推送（服务端未部署+需 entitlement 签名）、WidgetKit 小组件
### 服务端无端点
- 项目改名/删除（iOS 以建新迁移/移成员实现，留空项目壳）
### 不适用
- client-trace、events/inflight（Web 遥测）、静态 assets、bot openapi/claim（外部 bot 用）
