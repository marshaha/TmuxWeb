"""Gzip for the text a browser downloads: scripts, styles, pages and JSON.

The console is used from phones on slow links. Its script is a third of a
megabyte and a transcript can be as large; both shrink to a fifth. Only
complete 200 answers of a known size and a text type are touched: ranges,
media, streams and sockets pass through as they are.
"""
import gzip

MINIMUM = 1024
MAXIMUM = 16 * 1024 * 1024
TEXT = ("text/", "application/json", "application/javascript", "application/manifest+json", "image/svg+xml")
KEEP = 48


class TextCompression:
    def __init__(self, app):
        self.app = app
        self.stored = {}            # (path, query, etag) -> bytes, for files that never change under one URL

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "GET":
            return await self.app(scope, receive, send)
        accepts = b""
        for name, value in scope.get("headers", ()):
            if name == b"accept-encoding":
                accepts = value
        if b"gzip" not in accepts.lower():
            return await self.app(scope, receive, send)
        held = {"start": None, "parts": [], "plain": False}

        async def relay(message):
            if held["plain"]:
                return await send(message)
            if message["type"] == "http.response.start":
                headers = {name.lower(): value for name, value in message.get("headers", ())}
                kind = headers.get(b"content-type", b"").decode("latin-1").lower()
                try:
                    size = int(headers.get(b"content-length", b"-1"))
                except ValueError:
                    size = -1
                if (message["status"] != 200 or b"content-encoding" in headers or b"content-range" in headers
                        or not MINIMUM <= size <= MAXIMUM or not kind.startswith(TEXT)
                        or kind.startswith("text/event-stream")):
                    held["plain"] = True
                    return await send(message)
                held["start"] = message
                return
            if message["type"] != "http.response.body" or held["start"] is None:
                return await send(message)
            held["parts"].append(message.get("body", b""))
            if message.get("more_body"):
                return
            start, body = held["start"], b"".join(held["parts"])
            headers = [(name, value) for name, value in start.get("headers", ())
                       if name.lower() not in (b"content-length", b"content-encoding")]
            etag = next((value for name, value in headers if name.lower() == b"etag"), None)
            # An ETag already identifies the body, query or not: /api/hosts
            # (no query on the poll) was re-gzipped on every request.
            key = (scope.get("path"), scope.get("query_string"), etag, len(body)) if etag else None
            packed = self.stored.get(key) if key else None
            if packed is None:
                packed = gzip.compress(body, compresslevel=6 if key else 4, mtime=0)
                if key:
                    if len(self.stored) >= KEEP:
                        self.stored.pop(next(iter(self.stored)))
                    self.stored[key] = packed
            vary = [value for name, value in headers if name.lower() == b"vary"]
            headers = [(name, value) for name, value in headers if name.lower() != b"vary"]
            headers += [(b"content-encoding", b"gzip"), (b"content-length", str(len(packed)).encode()),
                        (b"vary", b", ".join([*vary, b"Accept-Encoding"]))]
            await send(dict(start, headers=headers))
            await send({"type": "http.response.body", "body": packed})

        await self.app(scope, receive, relay)
