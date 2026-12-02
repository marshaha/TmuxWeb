"""Read public stable-channel metadata once per channel for all connected users."""
import asyncio
from http.client import HTTPException
import json
import time
from urllib.request import Request, urlopen

from tmuxweb.harness_maintenance import PACKAGES, VERSION

CHANNELS = {name: ("https://registry.npmjs.org/-/package/" + package + "/dist-tags", "latest")
            for name, package in PACKAGES.items() if name != "kimi"}
CHANNELS.update({
    "hermes": ("https://api.github.com/repos/NousResearch/hermes-agent/releases/latest", "tag_name"),
    "kimi": ("https://code.kimi.com/kimi-code/latest", ""),
    "kimi-python": ("https://pypi.org/pypi/kimi-cli/json", "info.version"),
})


def read_release(channel):
    url, field = CHANNELS[channel]
    request = Request(url, headers={"User-Agent":"TmuxWeb-version-check"})
    with urlopen(request, timeout=5) as response:
        raw = response.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024:
        raise ValueError("release metadata too large")
    if field:
        value = json.loads(raw)
        for key in field.split("."):
            value = value[key]
    else:
        value = raw.decode().strip()
    match = VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("invalid release version")
    return match[1]


class ReleaseCache:
    def __init__(self):
        self.values = {}
        self.pending = {}

    async def get(self, channel):
        expires, previous = self.values.get(channel, (0, {}))
        if time.monotonic() < expires:
            return previous

        async def refresh():
            try:
                version = await asyncio.to_thread(read_release, channel)
                result, ttl = {"version":version, "checked_at":int(time.time())}, 900
            except (OSError, ValueError, KeyError, TypeError, EOFError, HTTPException):
                result, ttl = dict(previous, unavailable=True), 30
            finally:
                self.pending.pop(channel, None)
            self.values[channel] = (time.monotonic() + ttl, result)
            return result

        if channel not in self.pending:
            self.pending[channel] = asyncio.create_task(refresh())
        return await asyncio.shield(self.pending[channel])
