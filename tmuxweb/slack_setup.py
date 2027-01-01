"""Short-lived Slack setup for Web and CLI. Configuration tokens never enter stored jobs."""
import asyncio
import hmac
import re
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse

HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
TTL = 15 * 60


def origin(text):
    if not isinstance(text, str) or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/?", text):
        raise ValueError("Expected an HTTPS origin")
    url = urlsplit(text)
    if not url.hostname or not url.hostname.strip(".") or url.port == 0:
        raise ValueError("Invalid origin")
    return text.rstrip("/").lower()


def scopes(kind):
    return ["chat:write", "groups:history" if kind == "private" else "channels:history"]


@dataclass(repr=False)
class Setup:
    created: float
    base: str
    kind: str
    ticket: str = field(default_factory=lambda: secrets.token_hex(32))
    deadline: float = field(default_factory=lambda: time.monotonic() + TTL)
    secret: str = ""
    client_id: str = ""
    callback_at: float = 0
    state: str = ""
    code: str = ""
    consumed: bool = False
    public_id: str = field(default_factory=lambda: secrets.token_hex(16))
    phase: str = ""
    error: str = ""
    app: str = ""
    client_secret: str = ""
    token: str = ""
    team: str = ""
    own: str = ""
    channel: str = ""
    peer: str = ""


def provider(operation, *args):
    import httpx
    with httpx.Client(base_url="https://slack.com/api/", timeout=12, follow_redirects=False, trust_env=False) as client:
        return operation(client, *args)


def safe_error(exc, default):
    if not isinstance(exc, ImportError):
        from tmuxweb.slack_bridge import SetupError
        if isinstance(exc, SetupError):
            return str(exc)
    return default


class Pending:
    """All methods run on the app event loop. One installation per bot."""
    def __init__(self):
        self.jobs = {}

    def drop(self, name, job):
        if self.jobs.get(name) is job:
            job.token = job.client_secret = job.ticket = job.code = job.secret = job.state = ""
            del self.jobs[name]

    def current(self, name, bot):
        job = self.jobs.get(name)
        if job and (not bot or job.created != bot["created"] or bot["webhook_url"]
                    or job.deadline <= time.monotonic()):
            self.drop(name, job)
            return None
        return job

    def require(self, name, bot, ticket):
        job = self.current(name, bot)
        if not job or job.phase or not isinstance(ticket, str) or not ticket.isascii() or not hmac.compare_digest(job.ticket, ticket):
            raise HTTPException(409, "Setup unavailable")
        return job

    def public(self, name, bot):
        job = self.current(name, bot)
        if not job or not job.phase:
            return None
        return dict(id=job.public_id, phase=job.phase, kind=job.kind, app=job.app, team=job.team,
                    channel=job.channel, peer=job.peer, callback=bool(job.callback_at), error=job.error)

    def install(self, app, path, bridge, owner, body, decode, spawn, bind):
        def live(name, job):
            return self.current(name, bridge.box.get(name)) is job and not bridge.get(name)

        async def prepare(name, job, config):
            try:
                from tmuxweb import slack_bridge as api
                app_id, creds = await asyncio.to_thread(provider, api.create_app, name, job.base, job.kind, config)
                if not live(name, job):
                    return
                job.app = app_id
                if (not re.fullmatch(r"[0-9]{1,24}\.[0-9]{1,24}", creds["client_id"])
                        or not re.fullmatch(r"[!-~]{16,128}", creds["signing_secret"])
                        or not re.fullmatch(r"[!-~]{8,256}", creds["client_secret"])):
                    raise ValueError()
                # Arm signed URL verification before Slack checks the new event URL.
                job.client_id, job.secret = creds["client_id"], creds["signing_secret"]
                job.client_secret = creds["client_secret"]
                await asyncio.to_thread(provider, api.update_app, name, job.base, job.kind, config, app_id)
                if live(name, job):
                    job.phase = "install"
            except Exception as exc:
                # Provider exceptions can contain credentials. Only SetupError is sanitized.
                if live(name, job):
                    job.phase = "failed"
                    job.secret = job.client_secret = ""
                    job.error = safe_error(exc, "Slack 创建或回调配置未完成")

        async def exchange(name, job, code):
            try:
                from tmuxweb import slack_bridge as api
                redirect = job.base + path.format(name=name) + "/oauth"
                token, team, own = await asyncio.to_thread(provider, api.exchange, job.app, job.kind,
                                                            redirect, job.client_id, job.client_secret, code)
                if live(name, job):
                    job.client_secret = ""
                    job.token, job.team, job.own = token, team, own
                    job.phase, job.error = "channel", ""
            except Exception:
                if live(name, job):
                    job.phase, job.error = "install", "授权失败，请核对 Slack 工作区与权限后重试"

        @app.post(path + "/automatic")
        async def automatic(request: Request, name: str):
            owner(request, name)
            try:
                base = origin(request.headers.get("origin"))
            except ValueError:
                raise HTTPException(403, "请在本站 HTTPS 设置页操作") from None
            if (request.headers.get("host", "").lower() != urlsplit(base).netloc
                    or request.headers.get("content-type", "").split(";")[0] != "application/json"):
                raise HTTPException(403, "请在本站 HTTPS 设置页操作")
            data = decode(await body(request))
            bot = owner(request, name)
            if bot["webhook_url"] or bridge.get(name):
                raise HTTPException(409, "已有连接，请刷新")
            job = self.current(name, bot)
            action = data.get("action")
            if action == "start":
                if job:
                    raise HTTPException(409, "已有任务，请刷新")
                kind, config = data.get("kind"), data.get("config")
                if (kind not in ("private", "public") or not isinstance(config, str)
                        or not re.fullmatch(r"[a-zA-Z0-9_.-]{12,1024}", config)
                        or config.startswith(("xoxb-", "xoxe-1-", "xoxp-"))):
                    raise HTTPException(422, "请检查应用配置访问令牌和频道类型")
                job = self.jobs[name] = Setup(bot["created"], base, kind, phase="creating")
                asyncio.get_running_loop().call_later(TTL, self.drop, name, job)
                spawn(prepare(name, job, config))
                return JSONResponse({"ok": True}, status_code=202, headers=HEADERS)
            if not job or not job.phase or job.base != base or data.get("id") != job.public_id:
                raise HTTPException(409, "配置已变化，请刷新")
            if action == "cancel" and job.phase not in ("creating", "saving"):
                self.drop(name, job)
            elif action == "lookup" and job.phase in ("channel", "confirm"):
                from tmuxweb import slack_bridge as api
                link = data.get("link")
                if not isinstance(link, str) or len(link) > 2048:
                    raise HTTPException(422, "请提供消息链接")
                job.phase, job.error, job.channel, job.peer = "lookup", "", "", ""
                try:
                    channel, peer = await asyncio.to_thread(provider, api.lookup, job.token, link)
                    if not isinstance(peer, str) or not re.fullmatch(r"[UW][A-Z0-9]{5,20}", peer) or peer == job.own:
                        raise ValueError()
                except Exception as exc:
                    job.phase, job.error = "channel", safe_error(exc, "请检查频道、目标成员和消息链接")
                else:
                    job.channel, job.peer, job.phase = channel, peer, "confirm"
            elif (action == "confirm" and job.phase == "confirm"
                  and (data.get("channel"), data.get("peer")) == (job.channel, job.peer)):
                job.phase = "saving"
                try:
                    await bind(bot, "", job.token, job.secret, job.channel, job.peer, job.kind, job)
                finally:
                    if self.jobs.get(name) is job:
                        job.phase = "confirm"
            else:
                raise HTTPException(409, "配置已变化，请刷新")
            return JSONResponse({"ok": True}, headers=HEADERS)

        @app.post(path + "/bootstrap")
        async def bootstrap(request: Request, name: str):
            data = decode(await body(request))
            bot = owner(request, name)
            if bot["webhook_url"] or bridge.get(name):
                raise HTTPException(409, "Bot already connected")
            action = data.get("action")
            if action == "reserve":
                if self.current(name, bot):
                    raise HTTPException(409, "Setup in progress")
                if data.get("kind") not in ("private", "public"):
                    raise HTTPException(422, "Invalid channel type")
                try:
                    base = origin(data.get("origin"))
                except ValueError:
                    raise HTTPException(422, "Invalid HTTPS origin") from None
                job = self.jobs[name] = Setup(bot["created"], base, data["kind"])
                # A stale timer must never retire a newer setup.
                asyncio.get_running_loop().call_later(TTL, self.drop, name, job)
                return JSONResponse({"ticket": job.ticket}, headers=HEADERS)
            job = self.require(name, bot, data.get("ticket"))
            if action == "arm":
                client, secret = data.get("client_id"), data.get("secret")
                if (job.client_id or not isinstance(client, str) or not re.fullmatch(r"[0-9]{1,24}\.[0-9]{1,24}", client)
                        or not isinstance(secret, str) or not re.fullmatch(r"[!-~]{16,128}", secret)):
                    raise HTTPException(422, "Invalid application")
                job.client_id, job.secret = client, secret
            elif action == "cancel":
                self.drop(name, job)
            elif action == "poll":
                if job.consumed:
                    raise HTTPException(409, "Authorization already collected")
                code, job.code = job.code, ""
                job.consumed = bool(code)
                return JSONResponse({"code": code, "challenge": bool(job.callback_at)}, headers=HEADERS)
            else:
                raise HTTPException(422, "Unknown setup action")
            return {"ok": True}

        @app.get(path + "/install", include_in_schema=False)
        async def install(request: Request, name: str):
            target = path.format(name=name)
            try:
                bot = owner(request, name)
            except HTTPException as exc:
                if exc.status_code == 403:
                    return RedirectResponse("/login?" + urlencode({"next": target+"/install"}), 303, headers=HEADERS)
                raise
            job = self.current(name, bot)
            if (not job or job.phase not in ("", "install") or not job.client_id or job.code or job.consumed or bridge.get(name)
                    or request.headers.get("host", "").lower() != urlsplit(job.base).netloc):
                raise HTTPException(409, "No matching installation")
            job.state = secrets.token_urlsafe(32)
            params = dict(client_id=job.client_id, scope=",".join(scopes(job.kind)),
                          redirect_uri=job.base+target+"/oauth", state=job.state)
            response = RedirectResponse("https://slack.com/oauth/v2/authorize?"+urlencode(params),
                                        303, headers=HEADERS)
            response.set_cookie("tw_slack_install", job.state, path=target+"/oauth",
                                httponly=True, secure=True, samesite="lax", max_age=TTL)
            return response

        @app.get(path + "/oauth", include_in_schema=False)
        async def callback(request: Request, name: str):
            # OAuth returns from another site. The normal strict owner cookie
            # is intentionally absent. Require both our one-use state and the
            # matching browser's narrowly scoped Lax cookie.
            params = request.query_params
            request.scope["query_string"] = b""
            job = self.current(name, bridge.box.get(name))
            cookie = request.cookies.get("tw_slack_install", "")
            code = params.get("code", "")
            if (not job or not job.state or job.consumed or job.code or not cookie.isascii()
                    or not hmac.compare_digest(cookie, job.state)
                    or params.getlist("state") != [job.state] or bridge.get(name)
                    or request.headers.get("host", "").lower() != urlsplit(job.base).netloc):
                return PlainTextResponse("Invalid or expired Slack setup.", 403, headers=HEADERS)
            job.state = ""
            if params.get("error") or len(params.getlist("code")) != 1 or not re.fullmatch(r"[A-Za-z0-9._-]{1,512}", code):
                if job.phase:
                    job.error = "安装已取消，可重新授权"
                    return PlainTextResponse("安装已取消，请返回 TmuxWeb 设置重试。", 400, headers=HEADERS)
                return PlainTextResponse("Install cancelled. Reopen the CLI link to retry.", 400, headers=HEADERS)
            if job.phase:
                job.phase, job.error = "exchanging", ""
                spawn(exchange(name, job, code))
                return PlainTextResponse("已收到授权，请关闭此页，返回 TmuxWeb 设置确认频道和成员。", headers=HEADERS)
            job.code = code
            return PlainTextResponse("Slack authorization received. Return to the TmuxWeb CLI to finish.",
                                     headers=HEADERS)
