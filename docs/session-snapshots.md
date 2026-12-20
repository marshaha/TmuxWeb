# 对话快照与恢复

在「服务器管理 → 对话快照与恢复」选择主机。快照属于这台主机的登录用户。支持本机、已连接的 SSH 或 WebSocket 主机，以及开放全主机管理权限并已升级的联邦子节点。分享访客没有快照权限。

## 升级系统前后

1. 等当前工作写入磁盘，保存编辑器内容。选择「保存快照」，可自定义名称。升级前建议同时勾选记录副本，确认磁盘空间足够。
2. 点「预览恢复」核对会话、工作目录、对话 ID 和未识别项。原会话仍在运行时显示「已有同名会话」。有未识别项时请另外记下对应 CLI 的续聊 ID。
3. 快照留在原主机的 `~/.local/share/tmuxweb/snapshots/`。如果会清空磁盘，请另外安全备份工作目录、CLI 数据、配置和快照目录。
4. 重启登录后重新预览，勾选要恢复的会话并确认。结果列出新旧 tmux 窗格 ID。请进入 Chat 核对对话和登录状态，重新确认 TmuxWeb 编号及分享指向。

按会话重建窗口编号、分屏布局、工作目录和窗格名称。Kimi、Claude Code、Codex、Hermes 使用原对话 ID 和各自的续聊参数，从原记录的最新进度继续。原记录和可执行程序必须仍然存在。原 tmux ID、Chat 编号、进程内存、未提交输入、终端滚动记录和运行中任务均不保证延续。普通 Shell 或 SSH 窗格只重开本地 Shell。工具不会重放原始命令或添加跳过审批参数。

遇到同名会话、缺失目录、没有有效记录、Bot、自定义配置或无法确认的进程时，可能跳过整个会话。仅从近期回复交叉匹配或启动参数得到的候选需人工核对。启动过程中发生错误会保留已创建的窗格，请先检查再决定如何处理。

手动快照一直保留到删除。可选副本在对应编号下的 `records/`，按原始主目录的相对路径组织。Kimi 保存已识别的会话目录，Claude Code 和 Codex 保存对应 JSONL，Hermes 使用 SQLite 在线备份保存完整 state.db，可能包含其他对话。副本仅供手工找回，恢复按钮不会覆盖现有记录。副本没有单独加密，请妥善保管。

## 如何定位原对话

保存时无需退出 CLI。工具优先读取可信的进程登记、休眠记录等信息。缺少直接关联时，在目标主机上按工作目录筛选原记录，用最近两轮用户输入和回复核对终端中的先后顺序。提问已滚出屏幕时，允许用最后两段连续且不同的长回复。仅有一轮时需要同时匹配输入和回复。短文本、重复或多个候选命中都可能无法定位，工具不会按文件修改时间猜测。

如果你已经手动按 Ctrl+C 退出 CLI，保留终端末尾的续聊命令，立即手动保存。工具识别 Codex、Kimi、Claude Code 或 Hermes 的常见续聊提示，并检查原记录和路径。它不会主动中断程序、运行终端输出里的命令或把这些文字匹配用于自动启动。

检查使用有限的终端回滚和记录尾部，每份 JSONL 最多读取 3 MiB，单次最多对比 32 个候选。历史太多或终端内容已清空时请自行记录 ID。预览中会显示匹配依据。

## 定时保存与开机恢复

默认关闭。在同一面板选择 5、15、30 或 60 分钟，按需勾选开机恢复，点击「应用设置」。首次应用保存一份，后续只保存布局和关联信息，保留最近 12 份及上次启动前的一份。关闭任务会保留快照。

- macOS 使用用户 LaunchAgent `io.tmuxweb.snapshots`，需要图形桌面登录。Linux 使用 systemd 用户定时器 `tmuxweb-snapshots.timer`，在用户管理器启动后运行。主机需要 Python 3.9+ 和 tmux。仅支持该用户默认的 tmux 服务器。
- 安装后无需保持浏览器或 Web 服务在线。系统启动标识变化后第一次运行会尝试一次恢复，遇到冲突、未挂载目录、CLI 不可用或需要核对的会话会跳过。定时保存继续运行，面板显示启动检查和最近异常时间。单独退出 tmux 或重启 Web 服务不会触发自动恢复。
- 定时任务使用应用设置时安装的独立程序。升级后重新应用设置即可更新。启用开机恢复会自动启动符合条件的 CLI，建议先通过手动恢复核对环境。

## 在终端管理

在仓库根目录以目标用户执行。用 list 中返回的编号替换 ID，按需要重复 --session。操作结果以 JSON 输出。

```sh
python3 -m tmuxweb.snapshots inspect
python3 -m tmuxweb.snapshots save --label "升级前" --backup
python3 -m tmuxweb.snapshots list
python3 -m tmuxweb.snapshots plan ID
python3 -m tmuxweb.snapshots restore ID --session work --confirm
python3 -m tmuxweb.snapshots configure --interval 15 --recover --confirm
python3 -m tmuxweb.snapshots configure --interval 0 --confirm
python3 -m tmuxweb.snapshots delete ID --confirm
```

已安装过定时任务的主机也可以直接运行 `python3 -I ~/.local/share/tmuxweb/snapshots/snapshot.pyz list`，其余子命令相同。
