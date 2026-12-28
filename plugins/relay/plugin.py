"""The cross-server relay HTTP surface, as a plugin.

The plumbing lives in the core (it needs the tmux backends, the SSH runners and the hosts snapshot); what
moved here is the *feature*: its four endpoints. Disable the plugin and they are simply not there, which is
the point of the plugin system — a feature you can leave out.

The MCP side of the relay (``mcp_relay.py``) still calls ``services.relay_ask`` directly, so the two share
one implementation.
"""

import asyncio

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from plugin_api import Plugin


class RelayPlugin(Plugin):
    def setup(self, ctx):
        # Imported inside setup (tmux_web is what loads us) — that works only because this module does NOT
        # enable `from __future__ import annotations`: FastAPI resolves handler annotations against the
        # module globals, and a local name would not be found there (the body would be read as a query arg).
        from tmux_web import RelayAskRequest, RelayMessageRequest, RelayTimeoutError

        services = ctx.services
        app = ctx.app
        auth = services.require_auth

        @app.get("/api/relay/peers")
        async def relay_peers(request: Request):
            auth(request)
            peers = await asyncio.to_thread(services.collect_pane_states)
            # Harness chats have no pane, but they are addressed by the same #N.
            for name in ("dsh", "muse"):
                chats = ctx.manager.loaded.get(name) if ctx.manager.is_enabled(name) else None
                if chats is not None:
                    peers = peers + await chats.peers()
            return {"peers": peers}

        @app.post("/api/relay/ask")
        async def relay_ask(request: Request, payload: RelayAskRequest):
            auth(request)
            try:
                return await services.relay_ask(payload)
            except RelayTimeoutError as exc:
                return JSONResponse({"detail": str(exc), "tail": exc.tail, "target": payload.target,
                                     "call": exc.call, "reason": exc.reason},
                                    status_code=504)

        @app.post("/api/relay/message")
        async def relay_message(request: Request, payload: RelayMessageRequest):
            auth(request)
            return await services.relay_message(payload)

        @app.get("/api/relay/log")
        async def relay_history(request: Request):
            auth(request)
            return {"events": list(services.relay_log)}
