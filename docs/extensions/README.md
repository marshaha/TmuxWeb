# TmuxWeb 扩展中心 v1

从 0.198.0 起，宿主登录后可在「设置 → 插件 → 扩展中心」管理主题与消息动作。已有 Python 模块继续使用独立的[可信插件 API](../../plugins/README.md)。

## 快速体验

1. 在「发现」按「全部 / 深色主题 / 浅色主题 / 动作」分类浏览，或搜索「墨蓝」「樱粉」等主题名。打开预览，核对作者、版本、配色、许可和摘要。返回会丢弃预览。
2. 确认安装后到「已安装」点启用，再点应用主题。账户通过 `/api/prefs` 记住选择。停用、卸载或撤回当前主题会恢复 Orca。布局、标签页、终端 ANSI 颜色和字号独立。
3. 安装并启用「引用与复制」。在普通 Chat 消息底部点「引用」将原文逐行引用到草稿，旁边的「复制全部」可直接复制 Markdown 并提示结果。已有草稿会保留。引用不会发送，复制失败可手动选取。分享页、审批控件、Relay 回执和外部机器人接口不显示引用按钮。
4. 「开发者」可导入本地 JSON、导入签名目录、查看最近 100 条成功操作。安装、升级和回滚都会停用该包，需要重新核对后再启用。卸载保留已登记版本和审计记录。不同主机独立授权。

内置主题共 10 款：深色有松林、墨蓝、紫夜、曜石、晚霞，浅色有晴港、樱粉、抹茶、纸墨、海盐，另有「引用与复制」动作包。

## 开发与预检

下载[清单 Schema](manifest.v1.schema.json)，参考[主题](examples/pine.json)或[动作](examples/quote.json)。可在仓库根目录离线预检，预检不会生成文件。

```sh
python3 -c 'from pathlib import Path; from tmuxweb.extension_manifest import *; print(digest(validate(parse(Path("docs/extensions/examples/quote.json").read_bytes()))))'
```

清单是单个 UTF-8 JSON 对象，上限 32 KiB。宿主检查深度、重复键、字段类型、不可见控制字符、唯一命令、版本、颜色与对比度。ID 格式为 `publisher.slug`，版本只接受三段非负整数。清单按键排序并压缩成 UTF-8 JSON 后计算 SHA-256。同一 ID 和版本只能对应一份内容。内置包保留 `tmuxweb` 和 `system` 前缀，目录还保留 `example`。请给本地试验使用独立前缀，避免与目录中的同名包冲突。

| 声明 | 宿主执行的行为 |
| --- | --- |
| `theme.base` | 选择 `light` 或 `dark`，基础色板由宿主提供 |
| `theme.tokens` | 必填 page、surface、ink、muted、accent、onAccent。其他颜色见 Schema。仅接受六位十六进制。展开后文字在普通、悬浮、气泡等背景上对比度至少 4.5，焦点环至少 3 |
| `actions[].slot` | 仅接受 `chat.message.menu`。相同命令合并为一个宿主按钮，复制始终可用 |
| `composer.quote` | 点击时复核原窗格、标签切换代次、会话、消息 ID、可写状态和正文，逐行引用到草稿 |
| `clipboard.copyMarkdown` | 仅复制当前已可复制消息的原文。没有剪贴板读取权限 |

包不执行作者提供的代码，不接受 CSS、HTML、URL、模板表达式、任意按键和命令。作者无法获得会话正文、数据库、文件或凭证。新增命令需要宿主实现、测试和发版。普通消息复用原有复制按钮。启用引用后，宿主显示独立引用按钮，点击时才复核扩展状态。

## 投稿和审核

市场服务可选，独立于控制台。下面的命令在仓库根目录运行。上线时把审核密钥放在投稿进程不可读的位置，用独立系统身份执行审核命令。数据库目录限制为审核方与投稿服务可用。示例服务只监听本机，公开时由运维提供 HTTPS 和限流。作者令牌文件用 0600 权限，格式为发布者到独立随机令牌的 JSON 对象。每个令牌为 32–128 位 URL 安全字符。

```sh
python3 -m tmuxweb.extension_market --db /srv/market/market.db serve /srv/market/authors.json --port 8791
# 以下在审核环境执行，keygen 只执行一次，输出为 Base64 公钥
python3 -m tmuxweb.extension_market keygen /secure/reviewer.key
python3 -m tmuxweb.extension_market --db /srv/market/market.db list
python3 -m tmuxweb.extension_market --db /srv/market/market.db list "$TICKET"
python3 -m tmuxweb.extension_market --db /srv/market/market.db approve "$TICKET" --key /secure/reviewer.key
python3 -m tmuxweb.extension_market --db /srv/market/market.db export /srv/market/index.json
```

- 作者带 `Authorization: Bearer <作者令牌>` 向 `POST /v1/submissions` 提交 `{"manifest":{…},"source":"https://…","changes":"更新说明"}`。只能提交自己前缀下的版本。服务不会抓取源码地址。返回的 `id` 可用作 `GET /v1/submissions/{id}` 的查询号，只有原作者能查。
- 审核方核对清单、源码、许可、变更和视觉效果。用 `reject "$TICKET" --reason "原因"` 退稿，允许修正重提。用 `revoke "$TICKET" --reason "原因" --key /secure/reviewer.key` 撤回已发布版本。已审核版本不可覆盖。审核和撤回都在事务内验证上一份签名，签发新序号并更新在线目录。
- 公开查询支持 `GET /v1/packages?q=…&kind=theme&api=1&offset=0&limit=30` 与 `GET /v1/packages/{id}/versions/{version}`。安装以 `GET /v1/index` 的完整签名索引为准，包含 `sequence,packages,revoked,signature`。Ed25519 签名覆盖去掉 signature 后的规范 JSON，撤回按包摘要处理。
- 宿主用 `TMUX_WEB_MARKET_PUBLIC_KEY` 固定公钥，可在「开发者」离线导入目录。另配 `TMUX_WEB_MARKET_URL=https://market.example.org/v1/index` 会在「更新」显示同步按钮。只在管理员主动同步时读取，最多 1 MiB，整体限时 8 秒，不跟随跳转，不带凭证。断网、签名不符、序号回退或包冲突均保留旧目录。离线节点在下次成功同步后处理撤回。

## 宿主 HTTP 接口

统一前缀为 `/api/extensions/v1`。需要已登录宿主 Cookie。分享链接、外部 bot、子节点与通用 API token 无管理权。POST 使用同源 application/json。除 plan 外，修改操作带 `If-Match: "7"`（当前数字 revision）和 `Idempotency-Key`（8–80 位字母、数字、下划线或短横线）。同号同参数返回首次结果，重用编号改变参数为 409，版本冲突或过期计划为 412。出错后先刷新列表再生成计划。

| 接口 | 用法 |
| --- | --- |
| GET /catalog | 已启用主题和动作，支持 ETag、304。偏好接口附带同一份快照 |
| GET /installed | 本机目录、来源、摘要、当前版本、可更新和可回滚版本 |
| POST /plan | `{"id":"tmuxweb.pine","version":"1.0.0"}` 或 `{"manifest":{…}}`，返回五分钟计划、权限及配色预览 |
| POST /apply | `{"planId":"…"}`，按计划绑定版本安装 |
| POST /{id}/{operation} | 空对象，操作为 enable、disable、rollback 或 uninstall |
| POST /index、POST /sync | 分别接收签名目录对象、空对象 |
| GET /audit、GET /events?after=0 | 最近操作、按 revision 增量读取最多 100 条变更。事件不返回正文或令牌 |

宿主注册表默认存于 `extensions.db`，可设置 `TMUX_WEB_EXTENSION_DB`。SQLite 使用 WAL，写操作串行，版本变更与成功审计同事务提交。主题通过已有偏好存储同步。当前控制台是单宿主账户，审核人记录为 owner。iOS 原生设置页（设置 → 插件 → 扩展中心）已集成同一安装流程。

## 内置适配与验证

- 可信 Python 模块提供有参数的 HTTP 路由、WebSocket、Chat 目录、受控后台任务、MCP 工具及私有状态。翻译与 Muse 通过 `TmuxExtensions.registerSettings` 注册已有二级设置页。DSH 与 Muse 并行返回各自会话，保留主机与工作区归属。
- 第三方代码运行时、自动审批、任意文件访问、跨节点授权和独立服务 RPC 均未对市场开放。外部机器人仍走[现有协议](../bot-http.md)。CLI 适配使用 [providers](../../providers/README.md) 和 [transcript](../transcript-adapters.md)。
- 隔离副本中运行 `python3 -m unittest discover -s tests -p test_extensions.py` 和 `python3 tests/browser/extensions.py`。浏览器测试使用内存账户和模拟会话，按七档宽度验证控件边界、主题回退、草稿和零发送。整站沿用[性能预算](../perf-budget.md)。
