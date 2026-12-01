"""Imported share links and the bounded, share-only HTTPS relay client."""
import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
from urllib.parse import urlsplit, urlunsplit

from cryptography.fernet import InvalidToken

SLUG = re.compile(r"/share/[a-z0-9][a-z0-9-]{2,47}")
KEY = re.compile(r"[rw]\.[a-f0-9]{64}")
MAX_REPLY = 512 * 1024
SCHEMA = """CREATE TABLE IF NOT EXISTS imported_chats (
    id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE, name TEXT NOT NULL, credential TEXT NOT NULL)"""


# These rows hold no passwords or Relay credentials. Only the initiating tab has the sealed draft.
IMPORT_TTL = 600
CHECK_SCHEMA = """CREATE TABLE IF NOT EXISTS share_import_checks (
    state TEXT PRIMARY KEY, url TEXT NOT NULL, expires REAL NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0)"""


def web_origin(value):
    if not value or len(value)>512 or any(ord(c)<33 or ord(c)>126 for c in value):
        raise ValueError("无效导入来源")
    base, _ = import_link(value + "/share/check")
    origin = base.removesuffix("/share/check")
    if origin != value:
        raise ValueError("无效导入来源")
    return origin


def import_link(value):
    if not value or len(value) > 2048 or any(ord(ch) <= 32 or ord(ch) >= 127 or ch == "\\" for ch in value):
        raise ValueError("请填写完整的 HTTP(S) 分享链接")
    url = urlsplit(value)
    if (url.scheme not in ("https", "http") or not url.hostname or url.username is not None
            or url.password is not None or not SLUG.fullmatch(url.path) or url.query):
        raise ValueError("分享链接格式应为 https://主机/share/分享名")
    host = url.hostname
    if ":" in host:
        host = "[" + str(ipaddress.IPv6Address(host)) + "]"
    elif not re.fullmatch(r"[a-z0-9.-]+", host):
        raise ValueError("无效主机名")
    port = url.port
    if port == 0 or "%" in host:
        raise ValueError("无效分享地址")
    if port and port != (443 if url.scheme == "https" else 80):
        host += ":" + str(port)
    key = ""
    if url.fragment:
        if not url.fragment.startswith("relay=") or not KEY.fullmatch(url.fragment[6:]):
            raise ValueError("无法识别 Relay 导入凭证")
        key = url.fragment[6:]
        if url.scheme != "https":
            raise ValueError("Relay 凭证须通过 HTTPS 使用；普通分享网址可直接收藏")
    return urlunsplit((url.scheme, host, url.path, "", "")), key


def credential(secret, row, scope):
    data = json.dumps(["chat-relay-v1", row["id"], row["expires_at"], row["password_hash"], scope])
    return scope + "." + hmac.new(secret.encode(), data.encode(), hashlib.sha256).hexdigest()


def import_proof(key, state):
    """A proof for this import only. The browser never forwards the reusable Relay key."""
    return key[0] + "." + hmac.new(key.encode(), ("share-import:" + state).encode(), hashlib.sha256).hexdigest()


def seal(fernet, url, key):
    if not key:
        return ""
    encrypted = fernet.encrypt(json.dumps([url, key]).encode()).decode()
    return key[0] + "." + encrypted


def unseal(fernet, row):
    record = dict(row)
    value = record["credential"]
    if value:
        try:
            url, key = json.loads(fernet.decrypt(value[2:].encode()))
        except (InvalidToken, ValueError) as exc:
            raise ValueError("无法解密凭证，请重新导入") from exc
        if url != record["url"] or not KEY.fullmatch(key) or value[0] != key[0]:
            raise ValueError("凭证与分享不匹配，请重新导入")
        record["credential"] = key
    return record


def _timeout(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def request_chat(row, text=None, *, trusted_origins=()):
    url = urlsplit(row["url"])
    key = row["credential"]
    if not key or url.scheme != "https":
        raise ValueError("请从原分享页复制 Relay 导入链接")
    if text is not None and not key.startswith("w."):
        raise PermissionError("此导入凭证只读")
    # Connect to the checked address. SNI and certificate verification use the original host.
    # No ambient proxy, credentials, cookies or redirects. Only the fixed share API is reachable.
    trusted = urlunsplit((url.scheme, url.netloc, "", "", "")) in trusted_origins
    addresses = socket.getaddrinfo(url.hostname, url.port or 443, type=socket.SOCK_STREAM)
    private_ranges = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"),
                      ipaddress.ip_network("192.168.0.0/16"), ipaddress.ip_network("100.64.0.0/10"),
                      ipaddress.ip_network("fc00::/7"))
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        public = ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback
                                       or ip.is_link_local or getattr(ip, "sixtofour", None))
        if not public and not (trusted and any(ip in net for net in private_ranges)):
            raise PermissionError("内网 Relay 须先登记相同 HTTPS 地址的联邦子节点")
    if not addresses:
        raise ValueError("无法解析分享主机")
    family, socktype, proto, _, address = addresses[0]
    conn = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=8)
    context = ssl.create_default_context()
    timer = None
    try:
        with socket.socket(family, socktype, proto) as sock:
            sock.settimeout(8)
            sock.connect(address)
            conn.sock = context.wrap_socket(sock, server_hostname=url.hostname)
            timer = threading.Timer(12, _timeout, (conn.sock,))
            timer.start()
            body = json.dumps({"text": text}).encode() if text is not None else None
            conn.request("POST" if body else "GET", url.path + "/api/relay", body,
                         {"Authorization": "Bearer " + key, "Content-Type":"application/json",
                          "Accept-Encoding":"identity"})
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("分享端返回 HTTP %d" % response.status)
            raw = response.read(MAX_REPLY + 1)
            if len(raw) > MAX_REPLY:
                raise ValueError("分享响应超过大小限制")
            result = json.loads(raw)
            if not isinstance(result, dict) or (("status" if body else "messages") not in result):
                raise ValueError("分享端未返回有效的 Chat 响应")
            return result
    finally:
        if timer is not None:
            timer.cancel()
        conn.close()
