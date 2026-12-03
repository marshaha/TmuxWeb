# Bot 与分 Chat

在 Chat 侧边栏点击主机的 **＋**，在「会话归属」选择「新建 Bot」，填写名称并选择本机已安装的 harness。创建时会同时打开第一个 Chat。随后可以点击该 tmux 会话的 **＋**，也可以从主机 **＋** 选择已有 Bot。每个新 Chat 都有自己的窗口和工作目录。关闭所有窗口后，Bot 仍可从主机的列表中选取。

所属节点在 `~/.local/share/tmuxweb/bots/<bot-id>/` 保存 Bot。可以用服务环境变量 `TMUXWEB_BOTS_DIR` 指定存储根目录。已有 Bot 需连同目录一起迁移。创建窗口选中已有 Bot 时会显示其完整 home。

| 项目 | 位置 |
| --- | --- |
| 人格、跨 Chat 约定 | `SOUL.md`、`MEMORY.md` |
| 每个分 Chat 的初始工作目录 | `chats/<chat-id>/` |
| Hermes、Kimi、Codex、Claude Code 的专属状态 | 所选工具对应的 `.hermes/`、`.kimi-code/`、`.codex/` 或 `.claude/` |

启动器分别设置 `HERMES_HOME`、`KIMI_CODE_HOME`、`CODEX_HOME` 或 `CLAUDE_CONFIG_DIR`，系统用户的 `HOME` 继续供 Git、SSH 和其他工具使用。新配置目录首次使用时，若 harness 提示登录，可在该 Bot 的终端完成。运行身份和文件访问权限沿用该节点的用户设置。Bot home 用于组织状态，不提供操作系统级沙箱。

可直接在所属节点编辑人格和长期约定。Hermes 使用自己的记忆文件；其余工具的 Bot 指令会引导读取共享的 `MEMORY.md`，各工具仍按原生规则维护会话历史与自动记忆。需要同时编辑长期约定的多个 Chat 应协调写入。网页创建的分 Chat 分配新目录；在 harness 内执行 `/new` 沿用当前工作目录。

本机和更新后的联邦 TmuxWeb 节点提供 Bot 创建入口。联邦操作需要子节点开放整机 admin 授权，目录和进程均属于子节点。仅通过 SSH 导入的主机继续使用普通 tmux 会话。
