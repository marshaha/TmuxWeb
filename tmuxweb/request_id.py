"""Per-request correlation id: X-Request-Id in, X-Request-Id out, in every log line.

One id follows a request end to end so a line from the iOS network log
(or a 500 detail quoted by the user) can be grepped out of the server log:

- ``RequestIdMiddleware`` (pure ASGI, so streams and websockets pass
  through untouched) takes a well-formed inbound ``X-Request-Id`` as-is
  and otherwise mints one, stashes it in a contextvar plus
  ``request.state.request_id``, and stamps it on the response.
- A logging filter copies the contextvar onto every record and the
  installed formatter prints it, so any log line emitted while handling
  the request carries the id without call sites passing it around.
- The middleware also emits one completion line per request worth
  correlating (mutations, failures, slow reads -- the same policy as
  the iOS net log, so the two logs line up and polling GETs do not
  flood the server log).

The one response this middleware cannot stamp is an unhandled 500:
Starlette's ServerErrorMiddleware sits outside all user middleware, so
the exception handler in tmux_web.py adds the header (and the id in the
detail) itself, reading it from ``request.state`` -- by then the
contextvar here has already been reset as the exception unwound.
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
import os
import re
import secrets
import sys
import time

HEADER = "X-Request-Id"
_HEADER_BYTES = HEADER.lower().encode("latin-1")

# Inbound ids are echoed into response headers and log lines, so only a
# conservative token shape is trusted: no whitespace/control characters
# (log injection, header splitting) and a bounded length. Anything else
# is replaced with a fresh id rather than rejected -- correlation must
# never break the request itself.
_VALID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")

_current: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "tmuxweb_request_id", default=None)

LOGGER = logging.getLogger("tmux_web")


def new_request_id() -> str:
    """16 hex chars: short enough to quote, unique enough to grep."""
    return secrets.token_hex(8)


def valid_request_id(value: str | None) -> bool:
    return bool(value) and bool(_VALID.match(value))


def current_request_id() -> str | None:
    return _current.get()


def request_id_for_scope(scope) -> str:
    """The id the middleware assigned to this request.

    For code that runs outside the middleware's contextvar (the
    unhandled-500 handler): the scope still carries it. Falls back to
    the contextvar, then to a fresh id, so callers always have one to
    stamp on the response.
    """
    return (scope.get("tmuxweb.request_id")
            or (scope.get("state") or {}).get("request_id")
            or _current.get()
            or new_request_id())


@contextlib.contextmanager
def request_id_context(request_id: str | None):
    """Bind the contextvar for a block (the 500 handler runs outside the
    middleware, after its contextvar was reset during unwinding)."""
    token = _current.set(request_id)
    try:
        yield
    finally:
        _current.reset(token)


def resolve_request_id(headers) -> str:
    """The inbound X-Request-Id if well-formed, else a fresh one.

    ``headers`` is the ASGI iterable of (name, value) byte pairs.
    """
    for name, value in headers or ():
        if name.lower() == _HEADER_BYTES:
            candidate = value.decode("latin-1").strip()
            if valid_request_id(candidate):
                return candidate
            break
    return new_request_id()


class RequestIdLogFilter(logging.Filter):
    """Copy the in-flight request id onto each record ('-' outside one)."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _current.get() or "-"
        return True


# Logger trees whose lines should carry the id. "tmux_web" covers
# tmux_web.py and tmux_web.push; "tmuxweb" covers the tmuxweb package
# and tmuxweb.remote / tmuxweb.plugins / tmuxweb.agent.
_LOG_TREES = ("tmux_web", "tmuxweb", "federation", "relay_device")
_HANDLER_MARKER = "_tmuxweb_request_id_handler"


def install_logging(force: bool = False) -> None:
    """Give the server loggers a stderr handler whose format carries the id.

    Nothing else in the server configures logging (uvicorn only sets up
    its own loggers), so without this the app loggers' INFO lines go
    nowhere and WARNING+ falls to the bare last-resort handler.
    Idempotent: create_app runs per test, the handler is installed once.
    Propagation stays on so assertLogs at the root still captures.
    Under a test runner only the level is set -- create_app runs per
    test and a stderr handler would flood the regression output with
    completion lines (same guard as the federation test database).
    """
    level_name = os.environ.get("TMUX_WEB_LOG_LEVEL", "").strip().upper()
    level = getattr(logging, level_name, None)
    if not isinstance(level, int):
        level = logging.INFO
    under_test = "unittest" in sys.modules or "pytest" in sys.modules
    for name in _LOG_TREES:
        logger = logging.getLogger(name)
        if logger.level == logging.NOTSET:
            logger.setLevel(level)
        if under_test and not force:
            continue
        if any(getattr(handler, _HANDLER_MARKER, False)
               for handler in logger.handlers):
            continue
        handler = logging.StreamHandler(sys.stderr)
        setattr(handler, _HANDLER_MARKER, True)
        handler.addFilter(RequestIdLogFilter())
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"))
        logger.addHandler(handler)


class RequestIdMiddleware:
    """Outermost user middleware: assign/echo the id, log completions."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        request_id = resolve_request_id(scope.get("headers"))
        scope["tmuxweb.request_id"] = request_id
        scope.setdefault("state", {})["request_id"] = request_id
        started = time.monotonic()
        status = {"code": 0}

        async def send_with_id(message):
            if message["type"] == "websocket.close":
                status["code"] = message.get("code", 0)
            if message["type"] in ("http.response.start", "websocket.accept"):
                if message["type"] == "http.response.start":
                    status["code"] = message.get("status", 0)
                headers = [(name, value) for name, value
                           in message.get("headers", ())
                           if name.lower() != _HEADER_BYTES]
                headers.append((_HEADER_BYTES, request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        with request_id_context(request_id):
            try:
                await self.app(scope, receive, send_with_id)
            except Exception:
                # Unhandled: ServerErrorMiddleware turns this into the
                # 500 outside us. Log the completion here, while the
                # contextvar is still bound, then let it propagate.
                self._log_completion(scope, 500, started)
                raise
            self._log_completion(scope, status["code"], started)

    @staticmethod
    def _log_completion(scope, status: int, started: float) -> None:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        method = scope.get("method") or (
            "WS" if scope["type"] == "websocket" else "?")
        # Same policy as the iOS net log: mutations and failures always,
        # successful reads only when slow (transcript/status polling
        # would otherwise drown the log). A websocket logs only an
        # abnormal close (4403 auth reject, 1011, the 500 above), not
        # every clean disconnect.
        if scope["type"] == "websocket":
            if status in (0, 1000, 1001):
                return
        elif method == "GET" and status < 400 and elapsed_ms <= 2000:
            return
        LOGGER.info("%s %s -> %s %dms", method, scope.get("path", "?"),
                    status or "-", elapsed_ms)
