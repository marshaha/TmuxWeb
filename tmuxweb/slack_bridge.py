"""Run on the TmuxWeb server: python -m tmuxweb.slack_bridge dot --origin https://host --apply"""
import argparse
from contextlib import suppress
from getpass import getpass
import json
import os
import re
import sys
import time
from urllib.parse import urlsplit

import httpx

from tmuxweb import bot_mailbox, slack_setup


class SetupError(Exception):
    pass


class MissingMessage(SetupError):
    pass


def manifest(name, base, kind, *, events):
    path = base + "/api/ext-bots/" + name + "/slack"
    result = {
        "display_information": {"name": "TW Bridge " + name},
        "features": {"bot_user": {"display_name": "tw-" + name, "always_online": False}},
        "oauth_config": {"scopes": {"bot": slack_setup.scopes(kind)}, "redirect_urls": [path + "/oauth"]},
    }
    if events:
        result["settings"] = {"event_subscriptions": {
            "request_url": path + "/events",
            "bot_events": ["message.groups" if kind == "private" else "message.channels"]}}
    return result


def target(link):
    """Only use the channel and exact timestamp. Never fetch a user-provided URL."""
    url = urlsplit(link.strip())
    match = re.fullmatch(r"/archives/([CG][A-Z0-9]{5,20})/p([0-9]{10})([0-9]{6})/?", url.path)
    if (url.scheme != "https" or not re.fullmatch(r"[a-z0-9-]+\.slack\.com", url.netloc)
            or not match or "thread_ts=" in url.query):
        raise SetupError("请使用目标成员在频道中发送的顶层消息链接。")
    return match[1], match[2] + "." + match[3]


def slack(client, method, *, token="", auth=None, **fields):
    # No redirects, no provider bodies in exceptions, no implicit retry of writes.
    headers = {"Authorization": "Bearer " + token} if token else {}
    if method == "conversations.history":
        response = client.get(method, params=fields, headers=headers)
    else:
        response = client.post(method, data=fields, headers=headers, auth=auth)
    if response.status_code != 200:
        raise SetupError(f"Slack {method} HTTP {response.status_code}，请先核对应用状态。")
    data = response.json()
    if not isinstance(data, dict) or data.get("ok") is not True:
        code = data.get("error") if isinstance(data, dict) else None
        allowed = ("invalid_auth", "missing_scope", "channel_not_found", "not_in_channel",
                   "invalid_manifest", "token_expired", "invalid_code", "bad_redirect_uri",
                   "ratelimited", "not_allowed_token_type", "restricted_action")
        raise SetupError(f"Slack {method} 失败 · {code if code in allowed else 'request_failed'}")
    return data


def local(server, path, method="POST", **payload):
    response = server.request(method, path, json=payload)
    if response.status_code != 200:
        raise SetupError(f"TmuxWeb HTTP {response.status_code}。请检查宿主登录、版本、机器人和已有连接。")
    return response.json()


def create_app(provider, name, base, kind, config_token):
    created = slack(provider, "apps.manifest.create", token=config_token,
                    manifest=json.dumps(manifest(name, base, kind, events=False)))
    app = created.get("app_id")
    if not isinstance(app, str) or not re.fullmatch(r"A[A-Z0-9]{5,20}", app):
        raise SetupError("Slack 未返回有效的 App ID，请先查看应用列表。")
    return app, created["credentials"]


def update_app(provider, name, base, kind, config_token, app):
    updated = slack(provider, "apps.manifest.update", token=config_token, app_id=app,
                    manifest=json.dumps(manifest(name, base, kind, events=True)))
    if updated.get("app_id") != app:
        raise SetupError("Slack 应用更新结果不匹配，已停止。")
    return app


def exchange(provider, app, kind, redirect, client_id, client_secret, code):
    oauth = slack(provider, "oauth.v2.access", auth=(client_id, client_secret),
                  code=code, redirect_uri=redirect)
    token, team = oauth["access_token"], oauth["team"]["id"]
    if (oauth.get("app_id") != app or oauth.get("token_type") != "bot"
            or set(oauth.get("scope", "").split(",")) != set(slack_setup.scopes(kind))
            or not re.fullmatch(r"T[A-Z0-9]{5,20}", team)
            or not re.fullmatch(r"xoxb-[\w.-]{10,500}", token, re.ASCII)):
        raise SetupError("安装的应用、凭证或权限与预期不符，未启用。")
    return token, team, oauth.get("bot_user_id")


def lookup(provider, token, link):
    channel, ts = target(link)
    data = slack(provider, "conversations.history", token=token, channel=channel,
                 oldest=ts, latest=ts, inclusive="true", limit=1)
    rows = data.get("messages", [])
    if len(rows) != 1 or rows[0].get("ts") != ts or rows[0].get("thread_ts", ts) != ts:
        raise MissingMessage("未找到该条消息，未连接其他成员。")
    peer = rows[0].get("user")
    return channel, peer


def setup(server, provider, name, base, kind, config_token, *, channel=None, peer=None,
          prompt=input, output=print, sleep=time.sleep):
    path = "/api/ext-bots/" + name + "/slack"
    bootstrap = path + "/bootstrap"
    ticket = local(server, bootstrap, action="reserve", origin=base, kind=kind)["ticket"]
    done = False
    try:
        output("将新建独立的 Slack 应用。若创建时网络中断，请先查 Slack 应用列表，避免重复。")
        app, creds = create_app(provider, name, base, kind, config_token)
        output("已创建 " + app + "。若后续中断，保留该应用，可在 Web 向导继续手动接入。")
        local(server, bootstrap, action="arm", ticket=ticket, client_id=creds["client_id"],
              secret=creds["signing_secret"])
        update_app(provider, name, base, kind, config_token, app)
        output("用宿主账号打开以下地址并批准 Slack 安装（15 分钟内完成）\n" + base + path + "/install")
        for _ in range(slack_setup.TTL // 2):
            receipt = local(server, bootstrap, action="poll", ticket=ticket)
            if receipt["code"]:
                break
            sleep(2)
        else:
            raise SetupError("安装超时，请在 Web 向导中继续。")
        token, team, own = exchange(provider, app, kind, base+path+"/oauth", creds["client_id"],
                                    creds["client_secret"], receipt["code"])
        output(f"工作区 {team}。请先将 tw-{name} 和目标成员邀请进专用频道。")
        if not channel:
            for attempt in range(3):
                link = prompt("粘贴目标成员在该频道的任一顶层消息链接（留空取消）：")
                if not link:
                    raise SetupError("已取消。")
                try:
                    channel, peer = lookup(provider, token, link)
                except MissingMessage:
                    raise
                except SetupError as exc:
                    if attempt == 2:
                        raise
                    output(str(exc))
                    continue
                break
        if (not peer or not re.fullmatch(r"[UW][A-Z0-9]{5,20}", peer) or peer == own
                or not re.fullmatch(r"[CG][A-Z0-9]{5,20}", channel)):
            raise SetupError("目标成员或频道无效。")
        output(f"ext:{name} → {team} / {channel} / {peer}。启用后频道成员可阅读新的主聊消息。")
        if prompt("确认启用？输入 yes：").strip() != "yes":
            raise SetupError("已取消，未启用转发。")
        saved = local(server, path, "PUT", channel=channel, peer=peer, channel_type=kind,
                      token=token, secret=creds["signing_secret"], revision="", setup_ticket=ticket)
        done = True
        output("已连接。"+("已响应 URL 验证。" if saved.get("callback_at") else
                       "尚未收到 URL 验证，请在 Slack 检查事件订阅。"))
        output("请在 Web 设置的 Slack 通信中发送合成测试，确认目标 Bot 能在原线程答复。")
    finally:
        if not done:
            with suppress(SetupError, httpx.HTTPError, ValueError):
                local(server, bootstrap, action="cancel", ticket=ticket)


def main(argv=None):
    parser = argparse.ArgumentParser(description="为已有 TmuxWeb 外部机器人创建独立 Slack Bridge。默认仅预览。")
    parser.add_argument("bot", help="外部机器人 ID，例如 dot")
    parser.add_argument("--origin", type=slack_setup.origin, required=True, help="公开 HTTPS 站点根地址")
    parser.add_argument("--public", action="store_true", help="使用公开频道，默认私密")
    parser.add_argument("--apply", action="store_true", help="实际创建 Slack 应用并发起 OAuth")
    parser.add_argument("--port", type=int, default=os.getenv("TMUX_WEB_PORT", "8787"))
    parser.add_argument("--channel", help="可选，搭配 --peer 替代消息链接")
    parser.add_argument("--peer", help="可选，Slack 成员 ID")
    args = parser.parse_args(argv)
    if not bot_mailbox.NAME.fullmatch(args.bot) or not 1 <= args.port <= 65535:
        parser.error("机器人或端口无效")
    if (args.channel is not None or args.peer is not None) and not (
            re.fullmatch(r"[CG][A-Z0-9]{5,20}", args.channel or "") and
            re.fullmatch(r"[UW][A-Z0-9]{5,20}", args.peer or "")):
        parser.error("--channel 和 --peer 必须配对使用")
    kind = "public" if args.public else "private"
    if not args.apply:
        print(json.dumps(manifest(args.bot, args.origin, kind, events=True), indent=2))
        print("仅预览。加 --apply 创建并安装。")
        return 0
    try:
        if not sys.stdin.isatty():
            raise SetupError("请在交互式终端运行，密钥不能作为命令行参数。")
        with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", trust_env=False,
                          follow_redirects=False, timeout=20) as server, httpx.Client(
                              base_url="https://slack.com/api/", trust_env=False,
                              follow_redirects=False, timeout=20) as provider:
            password = os.getenv("TMUX_WEB_PASSWORD") or getpass("本机 TmuxWeb 宿主密码：")
            login = server.post("/login", data={"password": password})
            if login.status_code != 303:
                raise SetupError("TmuxWeb 登录失败。")
            token = getpass("Slack App Configuration Access Token（隐藏输入）：").strip()
            if not token or not token.isascii() or any(c.isspace() for c in token):
                raise SetupError("配置令牌格式错误。")
            setup(server, provider, args.bot, args.origin, kind, token,
                  channel=args.channel, peer=args.peer)
        return 0
    except SetupError as exc:
        print(str(exc), file=sys.stderr)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, EOFError, KeyboardInterrupt):
        print("安装中断或响应异常，请先核对 Slack 应用和 TmuxWeb 连接状态。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
