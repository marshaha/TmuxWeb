# TmuxWeb

Open your existing tmux workspace from a phone or desktop browser. [中文](README.md)

## Features

- **Chat and terminal.** Read Codex, Claude Code, Hermes and Kimi conversations, send messages, upload files or switch to the pane's live terminal. Answer supported approval prompts and selection menus in Chat.
- **Hosts and projects.** Connect machines over SSH, a WebSocket connector or a federated child node. Group sessions by project, save favorites and search conversations.
- **Sharing and relay.** Share a single pane with an optional password and separate permissions for input, terminal access and model switching. Agents can ask another session a question and receive its reply through the MCP relay.

## Install and sign in

Use Linux or macOS with Python 3.11+ and tmux. Run these commands as the user who owns the sessions.

```sh
git clone https://github.com/marshaha/TmuxWeb.git
cd TmuxWeb
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

On the first installation, create a private configuration file. The command prints the browser password and stores the session signing secret in the file. It stops if `.env` already exists.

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

Open <http://127.0.0.1:8787> and sign in with the generated password. To create a first session, run `tmux new -s work` in another terminal. Change the password in Settings. The saved password takes precedence over the initial value in `.env`. Keep `TMUX_WEB_SESSION_SECRET` stable across restarts. [.env.example](.env.example) lists the address, port and other options.

## Connect from another device

| Network | Setup |
| --- | --- |
| Local network | Set `TMUX_WEB_HOST` in `.env` to the server's LAN address. Restart and open `http://<LAN-IP>:8787`. Restrict the port to trusted devices. |
| Tailscale | Join the server and phone to the same tailnet. Keep TmuxWeb on `127.0.0.1`, run `tailscale serve --bg 8787` on the server and open the HTTPS address it prints. [Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve) |
| Cloudflare Tunnel | Install `cloudflared` on the server and open the public address section in Settings to start a temporary HTTPS URL. For a stable hostname, configure a named tunnel to `http://127.0.0.1:8787`. The TmuxWeb login still applies. [Tunnel setup](docs/tunnel.md) · [Cloudflare documentation](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/) |

## Further reading

[User guide](docs/guide-en.md) · [Federation and permissions](docs/federation.md) · [Chat interactions](docs/chat-interactions.md) · [Changelog](CHANGELOG.md) · [License](LICENSE)
