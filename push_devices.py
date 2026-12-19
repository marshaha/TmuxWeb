"""APNs push devices: registry + sender for needs-you notifications.

The web console has no Web Push (see needs_you_inbox.py); the native
iOS client is the first consumer that can actually be woken up, so
this module is the server half of that: a device registry plus an
APNs sender fired when a needs-you lighting is recorded.

Store shape follows needs_you_inbox.NeedsYouInbox: one sqlite file,
one connection behind an RLock, WAL. One row per device token;
re-registering the same token refreshes platform/bundle/last_seen
(the app re-registers on every launch, tokens rotate).

Sender configuration is environment-only (the .p8 key never touches
the repo or the database):

    APNS_KEY_PATH   path to the AuthKey_XXXX.p8 file
    APNS_KEY_ID     the 10-char key id
    APNS_TEAM_ID    the 10-char Apple team id
    APNS_BUNDLE_ID  default topic when a device row has none
    APNS_ENV        "sandbox" (default) or "production"

Without the full set the sender is a no-op that logs once — the
registry endpoints still work, so the client can register before
the operator finishes the Apple Developer side.

Transport is HTTP/2 (APNs has no HTTP/1.1 endpoint). httpx[http2]
is the transport when installed; it is an optional dependency, and
its absence degrades to the same logged no-op rather than a crash.
The ES256 provider JWT is signed with `cryptography`, already a
hard dependency. A transport callable can be injected for tests:
``transport(token, headers, payload_bytes) -> (status, body_dict)``.

Dead tokens: APNs answers 410 (Unregistered) or 400 BadDeviceToken
for tokens that will never work again; those rows are deleted on
the spot so the registry does not accumulate corpses.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path

LOGGER = logging.getLogger("tmux_web.push")

MAX_TOKEN_LEN = 512
PLATFORMS = {"ios"}
# APNs provider tokens are valid for an hour; Apple asks for no more
# than one refresh per 20 minutes. 50 minutes sits inside both.
JWT_TTL_SECONDS = 50 * 60


def _now() -> float:
    return time.time()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class PushDeviceStore:
    """One row per device token, upserted on every registration."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        with self._lock:
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS push_devices (
                       token TEXT PRIMARY KEY,
                       platform TEXT NOT NULL DEFAULT 'ios',
                       bundle_id TEXT NOT NULL DEFAULT '',
                       created_at REAL NOT NULL,
                       last_seen REAL NOT NULL
                   )""")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def register(self, *, token: str, platform: str = "ios",
                 bundle_id: str = "") -> dict:
        token = (token or "").strip()
        if not token or len(token) > MAX_TOKEN_LEN:
            raise ValueError("token must be 1..512 chars")
        platform = (platform or "ios").strip().lower()
        if platform not in PLATFORMS:
            raise ValueError(f"platform must be one of {sorted(PLATFORMS)}")
        now = _now()
        with self._lock:
            self._conn.execute(
                """INSERT INTO push_devices
                       (token, platform, bundle_id, created_at, last_seen)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(token) DO UPDATE SET
                       platform = excluded.platform,
                       bundle_id = excluded.bundle_id,
                       last_seen = excluded.last_seen""",
                (token, platform, (bundle_id or "").strip()[:200], now, now))
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM push_devices WHERE token = ?", (token,)).fetchone()
        return dict(row)

    def unregister(self, token: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM push_devices WHERE token = ?", ((token or "").strip(),))
            self._conn.commit()
            return cursor.rowcount > 0

    def list_devices(self, *, masked: bool = True) -> list[dict]:
        """Newest-seen first. Masked by default: the list endpoint is
        for humans checking "is my phone registered", and a full
        device token is a capability nobody needs to read back."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM push_devices ORDER BY last_seen DESC").fetchall()
        devices = []
        for row in rows:
            item = dict(row)
            if masked and len(item["token"]) > 12:
                item["token"] = item["token"][:6] + "…" + item["token"][-4:]
            devices.append(item)
        return devices

    def all_tokens(self) -> list[dict]:
        return self.list_devices(masked=False)


class APNsConfig:
    def __init__(self, *, key_path: str = "", key_id: str = "",
                 team_id: str = "", bundle_id: str = "",
                 env: str = "sandbox") -> None:
        self.key_path = key_path
        self.key_id = key_id
        self.team_id = team_id
        self.bundle_id = bundle_id
        self.env = "production" if (env or "").strip().lower() == "production" else "sandbox"

    @classmethod
    def from_env(cls, environ: dict | None = None) -> "APNsConfig":
        env = os.environ if environ is None else environ
        return cls(
            key_path=env.get("APNS_KEY_PATH", ""),
            key_id=env.get("APNS_KEY_ID", ""),
            team_id=env.get("APNS_TEAM_ID", ""),
            bundle_id=env.get("APNS_BUNDLE_ID", ""),
            env=env.get("APNS_ENV", "sandbox"),
        )

    @property
    def configured(self) -> bool:
        return bool(self.key_path and self.key_id and self.team_id)

    @property
    def host(self) -> str:
        return ("api.push.apple.com" if self.env == "production"
                else "api.sandbox.push.apple.com")


def _sign_jwt(config: APNsConfig, *, now: float | None = None) -> str:
    """ES256 provider token. cryptography is a hard dependency."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    header = {"alg": "ES256", "kid": config.key_id, "typ": "JWT"}
    claims = {"iss": config.team_id, "iat": int(_now() if now is None else now)}
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode())
        + "." + _b64url(json.dumps(claims, separators=(",", ":")).encode()))
    key = serialization.load_pem_private_key(
        Path(config.key_path).read_bytes(), password=None)
    der = key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return signing_input + "." + _b64url(raw)


def _httpx_transport(config: APNsConfig):
    """Default transport, or None when httpx[http2] is unavailable."""
    try:
        import httpx
        import h2  # noqa: F401  (httpx[http2] extra; bare httpx has no h2)
    except ImportError:
        return None

    def send(token: str, headers: dict, payload: bytes):
        url = f"https://{config.host}/3/device/{token}"
        try:
            with httpx.Client(http2=True, timeout=10.0) as client:
                response = client.post(url, headers=headers, content=payload)
        except Exception as exc:  # h2 missing raises at client build
            raise RuntimeError(f"httpx http2 transport unavailable: {exc}") from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        return response.status_code, body

    return send


class APNsSender:
    """Fan one notification out to every registered device.

    ``notify`` never raises: push is a courtesy wake-up, the inbox
    row is the record. Failures are logged and counted in the
    returned summary; 410/BadDeviceToken rows are pruned.
    """

    def __init__(self, store: PushDeviceStore, config: APNsConfig | None = None,
                 transport=None) -> None:
        self.store = store
        self.config = config or APNsConfig.from_env()
        self._transport = transport
        self._jwt: str | None = None
        self._jwt_at = 0.0
        self._warned_unconfigured = False
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.config.configured

    def _provider_token(self) -> str:
        with self._lock:
            if self._jwt is None or _now() - self._jwt_at > JWT_TTL_SECONDS:
                self._jwt = _sign_jwt(self.config)
                self._jwt_at = _now()
            return self._jwt

    def notify(self, *, title: str, body: str, pane_id: str = "",
               badge: int | None = None) -> dict:
        summary = {"sent": 0, "pruned": 0, "failed": 0, "skipped": False}
        if not self.enabled:
            summary["skipped"] = True
            if not self._warned_unconfigured:
                self._warned_unconfigured = True
                LOGGER.info(
                    "APNs not configured (APNS_KEY_PATH/APNS_KEY_ID/APNS_TEAM_ID); "
                    "push notifications are a no-op")
            return summary
        transport = self._transport or _httpx_transport(self.config)
        if transport is None:
            summary["skipped"] = True
            if not self._warned_unconfigured:
                self._warned_unconfigured = True
                LOGGER.warning(
                    "httpx[http2] not installed; APNs push is a no-op "
                    "(pip install 'httpx[http2]')")
            return summary
        aps: dict = {"alert": {"title": title[:120], "body": body[:300]},
                     "sound": "default"}
        if badge is not None:
            aps["badge"] = max(0, int(badge))
        payload = json.dumps(
            {"aps": aps, "pane_id": pane_id}, ensure_ascii=False).encode()
        try:
            provider = self._provider_token()
        except Exception:
            LOGGER.warning("APNs provider token signing failed", exc_info=True)
            summary["failed"] = len(self.store.all_tokens())
            return summary
        for device in self.store.all_tokens():
            headers = {
                "authorization": f"bearer {provider}",
                "apns-topic": device.get("bundle_id") or self.config.bundle_id,
                "apns-push-type": "alert",
                "apns-priority": "10",
                "content-type": "application/json",
            }
            try:
                status, response_body = transport(device["token"], headers, payload)
            except Exception:
                LOGGER.warning("APNs send failed", exc_info=True)
                summary["failed"] += 1
                continue
            reason = str((response_body or {}).get("reason") or "")
            if status == 200:
                summary["sent"] += 1
            elif status == 410 or reason in ("Unregistered", "BadDeviceToken"):
                self.store.unregister(device["token"])
                summary["pruned"] += 1
                LOGGER.info("APNs pruned dead device token (%s %s)", status, reason)
            else:
                summary["failed"] += 1
                LOGGER.warning("APNs rejected push: %s %s", status, reason)
        return summary

    def notify_needs_you(self, *, title: str, summary: str, pane_id: str,
                         badge: int | None = None) -> dict:
        return self.notify(
            title=title or "TmuxWeb 需要你",
            body=summary or "有窗格在等你回答",
            pane_id=pane_id, badge=badge)
