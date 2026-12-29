# Bot 与分 Chat

侧边栏点 **Bot**，即可浏览本机和已启用子节点的 Bot 与 Chat。点 Bot 旁的 **＋** 直接开新对话。点 **Bot 管理**，选择所属服务器，可新建 Bot、编辑 Soul / Memory 或删除 Bot。删除前需关闭它的所有 Chat，所属节点将原目录归档为同级的 `.deleted-*`，保留历史和共享凭证。

也可以在 Chat 侧边栏点击主机的 **＋**，在「会话归属」选择「新建 Bot」，填写名称并选择本机已安装的 harness。创建时会同时打开第一个 Chat。随后可以点击该 tmux 会话的 **＋**，也可以从主机 **＋** 选择已有 Bot。每个新 Chat 都有自己的窗口和工作目录。关闭所有窗口后，Bot 仍可从主机的列表中选取。

所属节点在 `~/.local/share/tmuxweb/bots/<bot-id>/` 保存 Bot。可以用服务环境变量 `TMUXWEB_BOTS_DIR` 指定存储根目录。已有 Bot 需连同目录一起迁移。创建窗口选中已有 Bot 时会显示其完整 home。

| 项目 | 位置 |
| --- | --- |
| 人格、跨 Chat 约定 | `SOUL.md`、`MEMORY.md` |
| 每个分 Chat 的初始工作目录 | `chats/<chat-id>/` |
| Hermes、Kimi、Codex、Claude Code 的专属状态 | 所选工具对应的 `.hermes/`、`.kimi-code/`、`.codex/` 或 `.claude/` |

启动器分别设置 `HERMES_HOME`、`KIMI_CODE_HOME`、`CODEX_HOME` 或 `CLAUDE_CONFIG_DIR`，系统用户的 `HOME` 继续供 Git、SSH 和其他工具使用。从 0.54.0 开始，新 Bot 在所属节点读取该工具的 provider 和模型设置，之后可以单独修改。已有配置的 Bot 继续使用原有设置。从 0.55.1 开始，早期创建且没有独立模型或登录配置的 Hermes Bot，在启动新 Chat 或恢复 Hermes 时也会补齐节点的模型与 provider。运行身份和文件访问权限沿用该节点的用户设置。Bot home 用于组织状态，不提供操作系统级沙箱。

登录方式取决于节点上的 harness：

- Hermes 的真实数据目录位于节点的 `profiles/tmuxweb-…/`，Bot 目录中的 `.hermes` 指向它。CLI 和 gateway 均复用主机运行环境。备份或迁移时要包含该原生 profile；归档 Bot 会保留它。旧版同文件系统的 profile 在使用时原子迁移，跨文件系统的旧数据需停用后迁移。Hermes 使用命名 profile 的原生 OAuth 回退。创建时写入主机模型、选中的自定义端点及该端点引用的 API key；节点上的环境变量也可供 CLI 使用。
- Codex 的文件登录沿用节点的 `auth.json` 和刷新锁。仅保存在系统钥匙圈、按 `CODEX_HOME` 区分的账号可能仍需在 Bot 首次登录。
- Claude Code 通过 `CLAUDE_SECURESTORAGE_CONFIG_DIR` 选用节点现有的登录库，`CLAUDE_CONFIG_DIR` 继续指向 Bot。此方式需要支持该变量的 Claude Code 版本。
- Kimi 继承选中的模型、provider 和 API key 配置。Kimi 把模型 OAuth 和 MCP OAuth 放在同一个 `credentials/` 目录。使用 OAuth 的新 Bot 默认共用该节点的整个原生凭证目录和刷新锁，包含 MCP 登录。仅用 API key 的 Bot 保留独立凭证目录。在某个节点设置 `TMUXWEB_KIMI_SHARE_CREDENTIALS=0` 可关闭该节点之后新建 Bot 的 OAuth 库共享。使用共享登录库时，在 CLI 中切换或退出共享账号会影响使用该登录的其他会话。

模型配置在创建时写入权限为 `0600` 的文件，OAuth 由相应 CLI 的登录库维护。分 Chat 共用本 Bot 的配置。父节点只接收 Bot 和窗格元数据。

新 Bot 的 Soul 以 Bot 名称为标题，提示填写用途、说话方式和绝不能做的事，沿用 [Orca 的起始 Soul 结构](https://github.com/stablyai/orca/blob/aa7691f73aa8a758b11a862f4bfc41e8213ff783/src/shared/bot-soul.ts)。在 **Bot 管理 → Soul** 可将提示改成自己的约定。开新的分 Chat 沿用同一份 Soul。

可直接在所属节点编辑人格和长期约定。Hermes 使用自己的记忆文件；其余工具的 Bot 指令会引导读取共享的 `MEMORY.md`，各工具仍按原生规则维护会话历史与自动记忆。需要同时编辑长期约定的多个 Chat 应协调写入。网页创建的分 Chat 分配新目录；在 harness 内执行 `/new` 沿用当前工作目录。

本机和更新后的 TmuxWeb 子节点提供 Bot 创建入口。子节点操作需要子节点开放整机 admin 授权，目录和进程均属于子节点。仅通过 SSH 导入的主机继续使用普通 tmux 会话。

新建 Hermes Bot 时可以分别勾选「继承主机 Skills」和「继承主机 MCP」，两项默认开启。主机技能目录通过 Hermes 的 external_dirs 引用，Bot 仍在自己的目录创建技能。MCP 定义和显式引用的环境变量在导入时复制。已有 Bot 可在「Bot 管理 → 导入工具」补齐缺少的条目，保留同名的 Bot 配置。新 Chat 会读取最新配置。

Bot 列表使用近期用户消息的首行生成简短标题。点分 Chat 行末的编辑按钮，或打开 Chat 双击顶栏名称，可固定手动标题，清除手动名称后恢复自动显示。
