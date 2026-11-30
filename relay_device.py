"""Device-side signing and stdio MCP transport for a TmuxWeb host relay."""
import argparse
import hashlib
import ipaddress
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

CLOCK_SKEW = 60


def signing_input(token, body, stamp, nonce):
    fields = ("TmuxWeb-device-v1", "POST", "/mcp", hashlib.sha256(token.encode()).hexdigest(),
              stamp, nonce, hashlib.sha256(body).hexdigest())
    return "\n".join(fields).encode("ascii")


def signed_headers(key, token, body):
    stamp, nonce = str(int(time.time())), secrets.token_hex(16)
    signature = key.sign(signing_input(token, body, stamp, nonce))
    return {"Authorization": "Bearer " + token, "Content-Type": "application/json",
            "X-TmuxWeb-Time": stamp, "X-TmuxWeb-Nonce": nonce, "X-TmuxWeb-Signature": signature.hex()}


def verify_proof(public_key, token, body, headers):
    stamp = headers.get("x-tmuxweb-time", "")
    nonce = headers.get("x-tmuxweb-nonce", "")
    sig = headers.get("x-tmuxweb-signature", "")
    if (not re.fullmatch(r"[0-9]{1,12}", stamp) or abs(time.time() - int(stamp)) > CLOCK_SKEW
            or not re.fullmatch(r"[a-f0-9]{32}", nonce) or not re.fullmatch(r"[a-f0-9]{128}", sig)):
        raise ValueError("invalid device proof")
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key))
    try:
        key.verify(bytes.fromhex(sig), signing_input(token, body, stamp, nonce))
    except InvalidSignature as exc:
        raise ValueError("invalid device proof") from exc
    return nonce, int(stamp) + CLOCK_SKEW


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def endpoint(url):
    parts = urlsplit(url)
    if (not parts.hostname or parts.path != "/mcp" or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment):
        raise ValueError("expected the host relay URL ending in /mcp")
    if parts.scheme == "https":
        return url
    if parts.scheme == "http":
        try:
            addr = ipaddress.ip_address(parts.hostname)
        except ValueError:
            addr = None
        if addr and (addr.is_loopback or addr in ipaddress.ip_network("100.64.0.0/10")
                     or addr in ipaddress.ip_network("fd7a:115c:a1e0::/48")):
            return url
    raise ValueError("use HTTPS, a loopback tunnel or a direct Tailscale address")


def serve(source, sink, opener, url, key, token):
    for line in source:
        request_id = None
        try:
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError("expected an MCP request")
            request_id = payload.get("id")
            req = Request(url, data=line, headers=signed_headers(key, token, line))
            with opener.open(req, timeout=640) as res:
                if request_id is None:
                    continue
                reply = json.load(res)
        except (HTTPError, URLError, OSError, ValueError) as exc:
            if request_id is None:
                continue
            status = exc.code if isinstance(exc, HTTPError) else "transport error"
            reply = {"jsonrpc": "2.0", "id": request_id, "error": {
                "code": -32000, "message": f"Host relay request failed ({status})"}}
        sink.write((json.dumps(reply, ensure_ascii=False) + "\n").encode())
        sink.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("keygen", "public-key", "stdio"))
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--url")
    parser.add_argument("--token-file", type=Path)
    args = parser.parse_args()
    if args.action == "keygen":
        key = Ed25519PrivateKey.generate()
        with os.fdopen(os.open(args.key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
            stream.write(key.private_bytes_raw())
    else:
        key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    if args.action != "stdio":
        print(key.public_key().public_bytes_raw().hex())
        return
    if not args.url or not args.token_file:
        parser.error("stdio requires --url and --token-file")
    token = args.token_file.read_text().strip()
    if not re.fullmatch(r"twrelay_[a-f0-9]{64}", token):
        parser.error("expected a scoped host relay credential")
    serve(sys.stdin.buffer, sys.stdout.buffer, build_opener(ProxyHandler({}), NoRedirect()),
          endpoint(args.url), key, token)


if __name__ == "__main__":
    main()
