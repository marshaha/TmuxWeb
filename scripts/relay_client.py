#!/usr/bin/env python3
"""TmuxWeb relay client.

Talks to a TmuxWeb server over HTTP with an API token, so an agent (or a shell)
on one server can drive agent panes on any host that server manages.

    export TMUXWEB_URL=https://tmux.example.internal
    export TMUXWEB_TOKEN=...
    ./relay_client.py peers
    ./relay_client.py ask '%12' '总结一下 hermes 会话里的部署结论' --timeout 240
    ./relay_client.py send 'build01~%3' '请先跑一遍单元测试'

The pane reference is either ``%pane`` (localhost) or ``<host_id>~%pane``; use
``peers`` to discover both.
"""
from __future__ import annotations

import argparse
import hashlib
import secrets
import re
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class RelayError(RuntimeError):
    """A failed call, carrying the HTTP status and any pane tail the server sent.

    ``offset`` is the server's byte position when an upload is rejected with
    409 (the far side already has that many bytes); a chunked uploader resumes
    from it instead of starting over.
    """

    def __init__(self, message: str, status: int = 0, tail: str = "",
                 offset: int | None = None, call: str = "", reason: str = ""):
        super().__init__(message)
        self.status = status
        self.tail = tail
        self.offset = offset
        self.call = call
        self.reason = reason


def base_url() -> str:
    return (os.environ.get("TMUXWEB_URL") or "http://127.0.0.1:8787").rstrip("/")


def token() -> str:
    value = os.environ.get("TMUXWEB_TOKEN") or os.environ.get("TMUX_WEB_API_TOKEN") or ""
    if not value:
        raise RelayError("set TMUXWEB_TOKEN to the server's TMUX_WEB_API_TOKEN")
    return value


def request_raw(path: str, data: bytes, *, timeout: float = 120.0,
                method: str = "PUT") -> Any:
    """Send a body as-is (file upload); JSON helpers cannot express that."""
    request = urllib.request.Request(base_url() + path, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token()}")
    request.add_header("Accept", "application/json")
    request.add_header("Content-Type", "application/octet-stream")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode(errors="replace") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        offset = None
        try:
            detail = json.loads(body)
            message = detail.get("detail") if isinstance(detail, dict) else body
            if isinstance(detail, dict) and detail.get("offset") is not None:
                offset = int(detail["offset"])
        except (json.JSONDecodeError, TypeError, ValueError):
            message = body.strip()
        raise RelayError(f"{message}", status=exc.code, offset=offset)
    except urllib.error.URLError as exc:
        raise RelayError(f"cannot reach {base_url()}: {exc.reason}")


def request(path: str, payload: dict | None = None, *, timeout: float = 30.0,
            method: str | None = None, headers: dict | None = None) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    verb = method or ("POST" if data is not None else "GET")
    request = urllib.request.Request(base_url() + path, data=data, method=verb)
    # A twroom_ room grant is a complete credential for the room tools
    # and grant-scoped create_session: stdio must not need the broad
    # owner/API token for those calls (#413).  Send the token when one
    # is configured; omit Authorization entirely when only the grant
    # header is present.
    grant_header = any(name.lower() == "x-tmuxweb-room-grant" and value
                       for name, value in (headers or {}).items())
    configured = (os.environ.get("TMUXWEB_TOKEN")
                  or os.environ.get("TMUX_WEB_API_TOKEN") or "")
    if configured or not grant_header:
        request.add_header("Authorization", f"Bearer {token()}")
    for name, value in (headers or {}).items():
        if value:
            request.add_header(name, value)
    request.add_header("Accept", "application/json")
    if data:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        try:
            detail = json.loads(body)
        except json.JSONDecodeError:
            detail = {"detail": body.strip()}
        message = detail.get("detail") if isinstance(detail, dict) else body
        tail = detail.get("tail", "") if isinstance(detail, dict) else ""
        raise RelayError(f"{message}", status=exc.code, tail=tail,
                         call=detail.get("call", "") if isinstance(detail, dict) else "",
                         reason=detail.get("reason", "") if isinstance(detail, dict) else "")
    except urllib.error.URLError as exc:
        raise RelayError(f"cannot reach {base_url()}: {exc.reason}")
    return json.loads(body or "{}")


def call(path: str, payload: dict | None = None, *, timeout: float = 30.0) -> Any:
    """Backwards-compatible alias for ``request``."""
    return request(path, payload, timeout=timeout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-server relay for TmuxWeb agent panes")
    parser.add_argument("--url", default=None, help="server URL (default: $TMUXWEB_URL)")
    parser.add_argument("--token", default=None, help="API token (default: $TMUXWEB_TOKEN)")
    commands = parser.add_subparsers(dest="command", required=True)

    peers = commands.add_parser("peers", help="list agent panes on every managed host")
    peers.add_argument("--all", action="store_true", help="include panes that are not agent CLIs")

    ask = commands.add_parser("ask", help="ask one agent pane and wait for its answer")
    ask.add_argument("target")
    ask.add_argument("question")
    ask.add_argument("--request-id")
    ask.add_argument("--caller", default=os.environ.get("TMUXWEB_CALLER",""))
    ask.add_argument("--max-wait", type=int)
    for name in ("status", "wait", "heartbeat", "finish"):
        sub = commands.add_parser(name)
        sub.add_argument("request_id")
        if name == "wait":
            sub.add_argument("--max-wait", type=int)
        if name == "finish":
            sub.add_argument("status", choices=("succeeded","failed","cancelled"))
            sub.add_argument("--exit-code", type=int, required=True)
            sub.add_argument("--artifact")
            sub.add_argument("--reply")
            sub.add_argument("--error", help="use - to preserve raw stdin")
    ask.add_argument("--timeout", type=int, default=180)
    ask.add_argument("--force", action="store_true", help="send even if the pane looks busy")
    ask.add_argument("--source", default="", help="label shown to the target agent")
    ask.add_argument("--wait-late", type=int, default=0,
                     help="on no-reply, poll the call record this many seconds for a late reply")

    result_cmd = commands.add_parser("result", help="poll a relay call record for its (late) reply")
    result_cmd.add_argument("call_id")
    result_cmd.add_argument("--wait", type=int, default=0, help="seconds to keep polling")

    send = commands.add_parser("send", help="send a message without waiting")
    send.add_argument("target")
    send.add_argument("text")

    capture = commands.add_parser("capture", help="print the current pane text")
    capture.add_argument("target")
    capture.add_argument("--lines", type=int, default=80)

    transcript = commands.add_parser("transcript", help="print the structured transcript as JSON")
    transcript.add_argument("target")
    transcript.add_argument("--limit", type=int, default=50)

    args = parser.parse_args(argv)
    if args.url:
        os.environ["TMUXWEB_URL"] = args.url
    if args.token:
        os.environ["TMUXWEB_TOKEN"] = args.token

    try:
        return _run_command(args)
    except RelayError as exc:
        detail = f" ({exc.status})" if exc.status else ""
        lines = [f"error{detail}: {exc}"]
        if exc.reason:
            lines.append(f"reason: {exc.reason}")
        if exc.call:
            lines.append(f"call: {exc.call}  (late reply: relay_client.py result {exc.call} --wait 1800)")
        if exc.tail:
            lines.append("--- pane tail (original output) ---")
            lines.append(exc.tail.rstrip())
        raise SystemExit("\n".join(lines)) from None


def _poll_result(call_id: str, wait: int) -> int:
    deadline = time.monotonic() + max(0, wait)
    while True:
        record = call(f"/api/agents/calls/{urllib.parse.quote(call_id, safe='')}")
        if record.get("reply"):
            print(record["reply"])
            return 0
        if record.get("status") not in ("running", "timeout") or time.monotonic() >= deadline:
            print(json.dumps({k: record.get(k) for k in ("id", "status", "error", "progress")},
                             ensure_ascii=False), file=sys.stderr)
            return 1
        time.sleep(min(10, max(0.1, deadline - time.monotonic())))


def _task_path(rid):
    if not re.fullmatch("[a-zA-Z0-9_-]{1,80}", rid):
        raise RelayError("Invalid request_id")
    return "/api/relay/tasks/" + rid


def _wait_job(rid, seconds, result=None):
    deadline = None if seconds is None else time.monotonic() + max(0, seconds)
    path = _task_path(rid)
    warned = False
    retry = 1
    while True:
        try:
            left = None if deadline is None else max(0, deadline-time.monotonic())
            result = result or call(path, timeout=30 if left is None else min(30, max(1, left)))
            retry = 1
        except (RelayError, TimeoutError, ConnectionError) as exc:
            if isinstance(exc, RelayError) and exc.status not in (0, 408, 429, 502, 503, 504):
                raise
            # Only repeat reads. Outages cannot establish the task's terminal state.
            left = None if deadline is None else deadline-time.monotonic()
            if left is not None and left <= 0:
                print(json.dumps(dict(request_id=rid, wait="still-running", status="unknown")))
                return 3
            print(f"{rid} status unavailable, retrying", file=sys.stderr)
            time.sleep(retry if left is None else min(retry, left))
            retry = min(20, retry * 2)
            continue
        if not result["still_running"]:
            if result["status"] == "succeeded" and result.get("reply") and not result.get("artifact"):
                print(result["reply"])
            else:
                print(json.dumps(result, ensure_ascii=False))
            return 0 if result["status"] == "succeeded" else 1
        if result.get("stale") and not warned:
            print(f"{rid} stale heartbeat, still waiting", file=sys.stderr)
            warned = True
        if deadline is not None and time.monotonic() >= deadline:
            print(json.dumps(dict(result, wait="still-running"), ensure_ascii=False))
            return 3
        time.sleep(3 if deadline is None else min(3, max(0, deadline-time.monotonic())))
        result = None


def _run_command(args) -> int:
    if args.command in ("status", "wait", "heartbeat", "finish"):
        path = _task_path(args.request_id)
        if args.command == "wait":
            return _wait_job(args.request_id, args.max_wait)
        if args.command == "status":
            print(json.dumps(call(path), ensure_ascii=False))
            return 0
        data = {"receipt": os.environ.get("TMUXWEB_TASK_RECEIPT", "")}
        if not data["receipt"]:
            raise RelayError("Set TMUXWEB_TASK_RECEIPT from the executor prompt")
        if args.command == "finish":
            data.update(status=args.status, exit_code=args.exit_code, reply=args.reply or "",
                        error=sys.stdin.read() if args.error == "-" else args.error or "")
            if args.artifact:
                digest = hashlib.sha256()
                try:
                    with open(args.artifact, "rb") as stream:
                        for chunk in iter(lambda: stream.read(1024*1024), b""):
                            digest.update(chunk)
                except OSError as exc:
                    raise RelayError(str(exc)) from exc
                data.update(artifact=args.artifact, sha256=digest.hexdigest())
        print(json.dumps(call(path + "/" + args.command, data), ensure_ascii=False))
        return 0
    if args.command == "peers":
        peers_data = call("/api/relay/peers")["peers"]
        if not args.all:
            peers_data = [item for item in peers_data if item["provider"]]
        if not peers_data:
            print("no agent panes found", file=sys.stderr)
        for item in peers_data:
            print(f"{item['id']:<24} {item['status']:<8} {str(item['provider'] or '-'):<8} "
                  f"{item['host_name']:<16} {item['target']:<24} {item['title']}")
        return 0
    if args.command == "ask":
        rid = args.request_id or secrets.token_hex(16)
        _task_path(rid)
        print("request_id=" + rid, file=sys.stderr)
        start = time.monotonic()
        try:
            result = call("/api/relay/ask", {"target": args.target, "question": args.question,
                                             "request_id":rid, "caller":args.caller,
                                             "max_wait":0,
                                             "timeout": args.timeout, "force": args.force,
                                             "source": args.source or "relay_cli"},
                          timeout=args.timeout + 30)
        except RelayError as exc:
            if not (exc.call and args.wait_late > 0):
                raise
            print(f"no reply yet ({exc.reason or exc.status}); polling call {exc.call} "
                  f"for up to {args.wait_late}s", file=sys.stderr)
            if exc.tail:
                print("--- pane tail (original output) ---\n" + exc.tail.rstrip(), file=sys.stderr)
            return _poll_result(exc.call, args.wait_late)
        if result.get("request_id"):
            left = None if args.max_wait is None else args.max_wait - (time.monotonic()-start)
            return _wait_job(result["request_id"], left, result)
        print(result["reply"])
        return 0
    if args.command == "result":
        return _poll_result(args.call_id, args.wait)
    if args.command == "send":
        print(json.dumps(call("/api/relay/message", {"target": args.target, "text": args.text}),
                         ensure_ascii=False))
        return 0
    if args.command == "capture":
        result = call(f"/api/panes/{urllib.parse.quote(args.target, safe='')}/capture?history={args.lines}")
        print(result["content"], end="" if result["content"].endswith("\n") else "\n")
        return 0
    result = call(f"/api/panes/{urllib.parse.quote(args.target, safe='')}/transcript?limit={args.limit}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
