# Web vs iOS 侧边栏对等清单

基线：Web `web/assets/console-app.js`（renderList）、`sidebar-bots.js`、
`recents.js`、`workspace-tabs.js`、`console-base.css`/`shell.css`；
iOS `clients/ios/TmuxWeb/Views/RootView.swift`。
状态：✅ 已对齐 / 🔧 本次改 / ⚠️ 仍差。

## 结构与密度

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 视图切换 | 主机 / 项目 / Bot 三段 | 同三段 segmented，持久化 | ✅ |
| 列表密度 | 行高 32px、行距 1px、紧凑树 | `.plain` + minRowHeight 30 + 紧凑 insets（原 insetGrouped 大卡片） | 🔧 |
| 树层级 | host → session → window → pane，单 pane window 摊平 | 同 | ✅ |
| 缩进 | session 10px、window 13px、pane 内缩 | leading 10 / 13 / 21 | 🔧 |
| 展开记忆 | treeOpen 持久化，默认折叠 | sidebarExpanded 持久化，默认展开（在线主机） | ⚠️ 默认展开策略不同（移动端少点按，保留） |
| 展开/折叠全部 | 搜索行旁按钮 | 分组栏旁按钮 | ✅ |
| 页脚 | `N hosts · M panes` + 设置 | 底部条同计数（设置在 Tab 栏） | 🔧 |
| 工具条 | 聊天/主页/多窗口/文件/服务器/分享/收件箱/刷新/折叠 | `…` 菜单 + Tab 栏承载 | ⚠️ 形态不同，入口齐 |
| 行数预算分页 | treePage 全局 120 行预算 | 全量渲染 | ⚠️ 长列表性能待真机看 |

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
| 标题行 | custom_name > 最近别名 > title > window_name | custom > title > window（最近别名只在最近行） | ⚠️ 别名未覆盖树标题 |
| 路径行 | path 单行 | path 单行中段截断 | ✅ |
| 选中态 | `.selected` 高亮 | 抽屉当前 pane 高亮+勾；列表页 push 无选中概念 | ⚠️ |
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
| 新建 chat | name=chat、agent=catalog、chat_id 失败重试复用 | name=chat、agent=catalog；chat_id 每次新生成 | ⚠️ 重试复用未做 |
| 主机/项目模式 bot 可见性 | 树含 bot session，Bot 独立 panel | Bot 只在 Bot 段（用户定的三段形态） | ⚠️ 形态差异，保留 |

## 最近 / 收藏

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 最近上限 | 8 行，置顶/普通分区，相对时间 | 8 行 + 展开全部；pin 图标区分；无相对时间 | 🔧/⚠️ |
| 操作 | pin/改名/收藏/移除/清空 | 同 + 预览（长按，移动端悬停等价） | 🔧 |
| 刷新 | 事件驱动刷新 | 20s 轮询连带 loadAux（原只拉一次） | 🔧 |
| 收藏 | 星标 + 主页 | 收藏段 + 行内星 | ✅ |

## Workspace tabs

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 标签 | 编号+标题+关闭×，上限 10，服务端同步 | 同（原关闭只在长按） | 🔧 |
| 长按菜单 | 关闭左/右/其他 | 同 | 🔧 |
| 新增 | ＋ | ＋ 新建会话 | 🔧 |
| 选中态 | 当前 tab 高亮 | 无 | ⚠️ |

## 搜索

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 元数据多词 AND / `#N` 精确 | 有 | 有 | ✅ |
| 正文搜索 + snippet 高亮 | 有 | 有（进度/路由汇总） | ✅ |
| 命中计数 | `命中 N 个` | 同 | 🔧 |
| 空结果 | `没有匹配的会话` | 同 | 🔧 |
| 搜索强制展开 | 有 | 有 | ✅ |

## 抽屉 vs 列表页

| 项 | Web | iOS | 状态 |
|---|---|---|---|
| 同一侧边栏滑入 | 移动端同一 DOM | 抽屉为扁平快速切换（收藏/最近优先），行组件与列表共用 PaneRow、密度统一；完整树入口在抽屉内 | ⚠️ 非同一实现，快速切换定位保留 |
| 抽屉数据新鲜度 | 实时 | 打开时拉一次 | ⚠️ |

## 仍差汇总（下一轮候选）

1. 最近别名覆盖树内标题；最近相对时间、置顶分区。
2. tabs 当前选中态；抽屉轮询/与列表共享状态。
3. 新建 bot chat 的 chat_id 失败重试复用。
4. 项目成员编辑器（批量勾选）、项目改名/删除。
5. DSH 按 workspace 分组与管理操作；导入分享进树。
6. 长列表行数预算分页（性能）。
7. 默认展开策略与 Web 对齐与否（产品决策）。
