"""Short-lived rendezvous for the owner CLI. No Slack management token here."""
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


class Pending:
    """All methods run on the app event loop. One installation per bot."""
    def __init__(self):
        self.jobs = {}

    def drop(self, name, job):
        if self.jobs.get(name) is job:
            job.ticket = job.code = job.secret = job.state = ""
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
        if not job or not isinstance(ticket, str) or not ticket.isascii() or not hmac.compare_digest(job.ticket, ticket):
            raise HTTPException(409, "Setup unavailable")
        return job

    def install(self, app, path, bridge, owner, body, decode):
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
            if (not job or not job.client_id or job.code or job.consumed or bridge.get(name)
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
                return PlainTextResponse("Install cancelled. Reopen the CLI link to retry.", 400, headers=HEADERS)
            job.code = code
            return PlainTextResponse("Slack authorization received. Return to the TmuxWeb CLI to finish.",
                                     headers=HEADERS)
