# TmuxWeb

在手机或桌面浏览器里打开自己的 tmux 工作区。已有的终端和 AI CLI 会话可以直接接入。[English](README_EN.md)

## 可以做什么

- **Chat 和终端**。浏览 Codex、Claude Code、Hermes 和 Kimi 的聊天记录，发送消息、上传文件，或切到同一个 pane 的实时终端。支持的审批和选择题可直接在 Chat 作答。
- **多主机与项目**。通过 SSH、WebSocket 连接器或联邦子节点集中查看会话，按项目分组、收藏和搜索。
- **分享与协作**。为单个会话生成可设密码的分享链接，分别授权输入、终端和模型切换。Agent 可通过 MCP relay 跨会话提问并接收回复。

## 安装与登录

需要 Linux 或 macOS、Python 3.11+ 和 tmux。在需要管理会话的系统账户下运行：

```sh
git clone https://github.com/marshaha/TmuxWeb.git
cd TmuxWeb
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

首次安装时创建私有配置。命令会打印浏览器登录密码，并把会话签名密钥写入同一份配置；已有 `.env` 时会停止，避免覆盖。

```sh
(umask 077; python - <<'PY'
import secrets
password = secrets.token_urlsafe(24)
with open(".env", "x") as config:
    print(f"TMUX_WEB_PASSWORD={password}", file=config)
    print(f"TMUX_WEB_SESSION_SECRET={secrets.token_hex(32)}", file=config)
print(password)
PY
)
./start_tmux_web.sh
```

打开 <http://127.0.0.1:8787>，用刚生成的密码登录。可以先在另一个终端运行 `tmux new -s work` 创建第一个会话。以后在「设置 → 修改密码」更换密码；设置里保存的密码优先于 `.env` 的初始密码。保留 `TMUX_WEB_SESSION_SECRET` 以维持登录会话。监听地址、端口等选项见 [.env.example](.env.example)。

## 从手机或另一台机器访问

| 场景 | 配置方式 |
| --- | --- |
| 同一局域网 | 在 `.env` 中将 `TMUX_WEB_HOST` 设为服务器的局域网 IP，重启后访问 `http://该IP:8787`。将端口访问范围限制在可信网络。 |
| Tailscale 虚拟组网 | 手机和服务器加入同一 tailnet。服务保持监听 `127.0.0.1`，在服务器运行 `tailscale serve --bg 8787`，用它显示的 HTTPS 地址访问。[Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve) |
| Cloudflare Tunnel | 服务器安装 `cloudflared` 后，在「设置 → 公网地址（零配置）」开启临时 HTTPS 地址。长期使用可创建命名隧道，把固定域名转发到 `http://127.0.0.1:8787`。公网入口同样需要 TmuxWeb 登录密码。[隧道配置](docs/tunnel.md) · [Cloudflare 文档](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/) |

## 更多

[使用手册](docs/guide-zh.md) · [扩展与主题](docs/extensions/README.md) · [Bot 与分 Chat](docs/bots.md) · [多主机与联邦授权](docs/federation.md) · [Chat 交互](docs/chat-interactions.md) · [更新记录](CHANGELOG.md) · [许可证](LICENSE)
