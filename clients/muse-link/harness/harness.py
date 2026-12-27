#!/usr/bin/env python3
"""muse-harness: 外部浏览器 harness，模拟用户在 muse.ai 发送消息。

用途：TmuxWeb prompt 以真实 user 轮次注入目标 side chat（Muse 自带
浏览器被策略拦截 muse.ai，故用 macmini 上的 Playwright persistent
profile）。登录态只存在本机 profile 目录，凭据不进代码/日志/仓库。

命令：
  login            有头打开 muse.ai，等用户手动登录（一次性）
  status           检查登录态 + gateway 可用性
  list             gateway sessions.list 列 side chat（id/标题）
  create           gateway 新建 side chat 并发首条（原生 user 轮次）
  send             gateway 续发（--session-id 优先，或 --chat-title 解析），
                   回复经 history 探针捕获，DOM 文本 diff 兜底；
                   --mode dom 走旧 DOM 点击路径
  probe            枚举 gateway 方法名 + history 候选（不含凭据）
  dump             保存页面文本/DOM 摘要供选择器校准（不含凭据）
  serve            HTTP 接口供 daemon 转发：POST /send、GET /health

gateway 模式用同目录 muse-side-chat.js（页面 gateway chat.stream +
新 session_id UUID 创建 side chat），evaluate 注入，不读不存凭据。

停用开关：$MUSE_HARNESS_HOME/DISABLED 文件存在即拒绝一切发送/服务；
删除 profile 目录即彻底注销登录态。
"""
import argparse
import hmac
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOME = Path(os.environ.get("MUSE_HARNESS_HOME", "~/.muse-harness")).expanduser()
PROFILE = HOME / "profile"
TOKEN_FILE = HOME / "token"
DISABLED = HOME / "DISABLED"
BASE_URL = os.environ.get("MUSE_HARNESS_URL", "https://muse.ai")
# keepalive probe 间隔（秒），默认 300，0 关闭。登录态/gateway 闲置失效
# 时长未实测，5min probe 兼作 wake 与失效发现，实测后调。
PROBE_INTERVAL_S = int(os.environ.get("MUSE_HARNESS_PROBE_INTERVAL_S", "300"))
_BROWSER_LOCK = threading.Lock()  # persistent profile 同一时刻只开一个 context
_STATE = {"state": "unknown", "last_probe_at": None, "detail": "",
          "probe_interval_s": PROBE_INTERVAL_S}


def classify_probe(logged: bool, gateway: bool, is_disabled: bool) -> str:
    """probe 结果分类。纯函数，可单测。"""
    if is_disabled:
        return "disabled"
    if logged and gateway:
        return "ok"
    if not logged:
        return "needs_login"
    return "gateway_down"


def health_state() -> dict:
    return {"ok": _STATE["state"] == "ok", "disabled": disabled(),
            **_STATE}


def ensure_home() -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    os.chmod(HOME, 0o700)
    PROFILE.mkdir(parents=True, exist_ok=True)
    os.chmod(PROFILE, 0o700)
    if not TOKEN_FILE.exists():
        TOKEN_FILE.write_text(secrets.token_urlsafe(32))
        os.chmod(TOKEN_FILE, 0o600)


def disabled() -> bool:
    return DISABLED.exists()


def check_token(given: str) -> bool:
    if not TOKEN_FILE.exists():
        return False
    return hmac.compare_digest(given or "", TOKEN_FILE.read_text().strip())


def validate_send(payload) -> str:
    """返回错误信息；空串表示合法。纯函数，可单测。"""
    if not isinstance(payload, dict):
        return "payload must be object"
    title = payload.get("chat_title")
    session_id = payload.get("session_id")
    text = payload.get("text")
    if not (isinstance(title, str) and title.strip()) and \
            not (isinstance(session_id, str) and session_id.strip()):
        return "chat_title or session_id required"
    if not isinstance(text, str) or not text.strip():
        return "text required"
    if len(text) > 100_000:
        return "text too long"
    return ""


def new_text(before: str, after: str) -> str:
    """页面全文 diff 的粗提取：去掉公共前缀后剩余部分。纯函数，可单测。"""
    i = 0
    limit = min(len(before), len(after))
    while i < limit and before[i] == after[i]:
        i += 1
    return after[i:].strip()


def open_context(headed: bool):
    from playwright.sync_api import sync_playwright  # 延迟导入，单测无需安装

    pw = sync_playwright().start()
    kwargs = dict(
        user_data_dir=str(PROFILE),
        headless=not headed,
        viewport={"width": 1280, "height": 900},
    )
    try:
        ctx = pw.chromium.launch_persistent_context(channel="chrome", **kwargs)
    except Exception:
        ctx = pw.chromium.launch_persistent_context(**kwargs)
    return pw, ctx


def first_page(ctx):
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    if "muse.ai" not in page.url:
        page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60_000)
    return page


def find_composer(page):
    for sel in (
        "textarea",
        "[contenteditable='true']",
        "[role='textbox']",
    ):
        loc = page.locator(sel).last
        try:
            if loc.count() and loc.is_visible():
                return loc
        except Exception:
            continue
    return None


def logged_in(page) -> bool:
    page.wait_for_timeout(3000)
    return find_composer(page) is not None


def cmd_login(_args) -> int:
    ensure_home()
    pw, ctx = open_context(headed=True)
    try:
        page = first_page(ctx)
        print("浏览器已打开 muse.ai，请在窗口里完成登录。")
        print("看到聊天列表和输入框后，回到终端按回车。")
        input()
        ok = logged_in(page)
        print("LOGIN_OK" if ok else "LOGIN_NOT_DETECTED")
        return 0 if ok else 1
    finally:
        ctx.close()
        pw.stop()


def cmd_status(_args) -> int:
    ensure_home()
    pw, ctx = open_context(headed=False)
    try:
        page = first_page(ctx)
        ok = logged_in(page)
        print(json.dumps({"logged_in": ok, "gateway": gateway_ready(page),
                          "disabled": disabled(), "url": page.url}))
        return 0 if ok else 1
    finally:
        ctx.close()
        pw.stop()


CLIENT_JS = Path(__file__).with_name("muse-side-chat.js")


def resolve_title(sessions: list, title: str):
    """sessions.list 结果按标题唯一解析 session_id。纯函数，可单测。"""
    hits = [s for s in sessions
            if (s.get("title") or s.get("name") or "") == title]
    if len(hits) != 1:
        return None, f"title matches {len(hits)} side chats: {title}"
    sid = hits[0].get("session_id") or hits[0].get("id")
    return (sid, "") if sid else (None, "session missing id")


def gateway_eval(page, expr: str, arg=None):
    """注入 muse-side-chat.js 后在页面执行 async 表达式。"""
    page.evaluate(CLIENT_JS.read_text())
    return page.evaluate(
        """async (arg) => {
          const client = window.MuseSideChat.createClient();
          return await (%s)(client, arg);
        }""" % expr, arg)


def gateway_ready(page) -> bool:
    try:
        probe = gateway_eval(page, "async (c) => c.probeGateway()")
        return bool(probe.get("hasSendRequest") and probe.get("hasNodeId"))
    except Exception:
        return False


def probe_once() -> dict:
    """开 context 探登录态+gateway；gateway 不就绪 reload 一次再探。
    结果写入 _STATE 供 /health。需重登明确 needs_login，不自动登录。"""
    if disabled():
        _STATE.update(state="disabled", last_probe_at=time.time(),
                      detail="DISABLED file present")
        return health_state()
    ensure_home()
    with _BROWSER_LOCK:
        pw = ctx = None
        try:
            pw, ctx = open_context(headed=False)
            page = first_page(ctx)
            page.wait_for_timeout(3000)
            logged = find_composer(page) is not None
            gw = gateway_ready(page)
            if logged and not gw:  # 闲置后 gateway 掉线：reload 恢复一次
                page.reload(wait_until="domcontentloaded", timeout=60_000)
                page.wait_for_timeout(3000)
                logged = find_composer(page) is not None
                gw = gateway_ready(page)
            state = classify_probe(logged, gw, False)
            _STATE.update(state=state, last_probe_at=time.time(),
                          detail="" if state == "ok" else
                          "run: harness.py login" if state == "needs_login"
                          else "gateway not ready after reload")
        except Exception as e:
            _STATE.update(state="error", last_probe_at=time.time(),
                          detail=f"{type(e).__name__}: {str(e)[:200]}")
        finally:
            if ctx:
                ctx.close()
            if pw:
                pw.stop()
    return health_state()


def _keepalive_loop(stop: threading.Event) -> None:
    while not stop.wait(PROBE_INTERVAL_S):
        probe_once()


def do_gateway(op: str, text: str = "", session_id: str = "",
               chat_title: str = "", timeout_s: int = 300) -> dict:
    if disabled():
        return {"ok": False, "error": "harness disabled (DISABLED file present)"}
    ensure_home()
    pw, ctx = open_context(headed=False)
    try:
        page = first_page(ctx)
        page.wait_for_timeout(3000)
        if not gateway_ready(page):
            return {"ok": False,
                    "error": "gateway not ready; run: harness.py login"}
        if op == "probe":
            return {"ok": True, "probe": gateway_eval(
                page, "async (c) => c.probeGateway()")}
        if op == "list":
            sessions = gateway_eval(page, "async (c) => c.listChats()")
            return {"ok": True, "sessions": [
                {"session_id": s.get("session_id") or s.get("id"),
                 "kind": "main" if s.get("is_primary") is True else "side",
                 "title": s.get("title") or s.get("name")}
                for s in sessions]}
        before = page.inner_text("body")
        started = time.time()
        if op == "create":
            ack = gateway_eval(page,
                "async (c, a) => { const r = await c.createSideChat(a.text);"
                " return {sessionId: r.sessionId, messageId: r.messageId}; }",
                {"text": text})
        else:
            if not session_id:
                sessions = gateway_eval(
                    page, "async (c) => c.listChats()")
                session_id, err = resolve_title(sessions, chat_title)
                if err:
                    return {"ok": False, "error": err}
            ack = gateway_eval(page,
                "async (c, a) => { const r = await c.sendChat("
                "a.text, a.sessionId);"
                " return {sessionId: r.sessionId, messageId: r.messageId}; }",
                {"text": text, "sessionId": session_id})
        reply = gateway_eval(page,
            "async (c, a) => c.waitForReply(a.sessionId, a)",
            {"sessionId": ack["sessionId"],
             "afterMessageId": ack.get("messageId"),
             "timeoutMs": timeout_s * 1000, "pollMs": 2000})
        captured, source = reply.get("text", ""), reply.get("method")
        if not captured:  # DOM 兜底
            captured = new_text(before, page.inner_text("body"))
            source = "dom-diff" if captured else None
        return {"ok": True, "session_id": ack["sessionId"],
                "message_id": ack.get("messageId"),
                "captured_new_text": captured, "capture_source": source,
                "history_attempts": reply.get("attempts", []),
                "elapsed_s": round(time.time() - started, 1),
                "url": page.url}
    except Exception as e:  # 不回显页面凭据类内容，只给错误类型/消息截断
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}
    finally:
        ctx.close()
        pw.stop()


def do_send(chat_title: str, text: str, timeout_s: int = 300) -> dict:
    """打开标题匹配的 chat 并发送；等页面文本稳定后回抓新增文本。

    选择器为首版启发式，登录后用 dump 校准。回复的权威核对在
    Muse 侧 chat.read_messages，本函数回抓仅作兜底。
    """
    if disabled():
        return {"ok": False, "error": "harness disabled (DISABLED file present)"}
    ensure_home()
    pw, ctx = open_context(headed=False)
    try:
        page = first_page(ctx)
        if not logged_in(page):
            return {"ok": False, "error": "not logged in; run: harness.py login"}
        link = page.get_by_text(chat_title, exact=True).first
        if link.count() == 0:
            return {"ok": False, "error": f"chat title not found: {chat_title}"}
        link.click(timeout=15_000)
        page.wait_for_timeout(2000)
        composer = find_composer(page)
        if composer is None:
            return {"ok": False, "error": "composer not found"}
        before = page.inner_text("body")
        composer.click()
        composer.fill(text) if composer.evaluate("e => e.tagName") == "TEXTAREA" \
            else page.keyboard.insert_text(text)
        page.keyboard.press("Enter")
        deadline = time.time() + timeout_s
        last, stable = "", 0
        while time.time() < deadline:
            page.wait_for_timeout(2000)
            cur = page.inner_text("body")
            if cur == last and len(cur) > len(before):
                stable += 1
                if stable >= 3:
                    break
            else:
                stable = 0
            last = cur
        return {"ok": True, "captured_new_text": new_text(before, last),
                "url": page.url}
    finally:
        ctx.close()
        pw.stop()


def cmd_send(args) -> int:
    text = Path(args.text_file).read_text() if args.text_file else args.text
    if args.mode == "dom":
        result = do_send(args.chat_title, text, args.timeout)
    else:
        result = do_gateway("send", text, args.session_id,
                            args.chat_title, args.timeout)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def cmd_create(args) -> int:
    text = Path(args.text_file).read_text() if args.text_file else args.text
    result = do_gateway("create", text, timeout_s=args.timeout)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def cmd_list(_args) -> int:
    result = do_gateway("list")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def cmd_probe(_args) -> int:
    result = do_gateway("probe")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def cmd_dump(args) -> int:
    ensure_home()
    pw, ctx = open_context(headed=False)
    try:
        page = first_page(ctx)
        page.wait_for_timeout(3000)
        out = {"url": page.url, "title": page.title(),
               "text": page.inner_text("body")[:20000]}
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2))
        print(f"dump written: {args.out}")
        return 0
    finally:
        ctx.close()
        pw.stop()


class Handler(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *a):  # 不记请求内容
        sys.stderr.write("harness %s\n" % (self.path,))

    def do_GET(self):
        if self.path == "/health":
            self._json(200, health_state())
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if self.path != "/send":
            return self._json(404, {"ok": False, "error": "not found"})
        if not check_token(self.headers.get("X-Harness-Token", "")):
            return self._json(401, {"ok": False, "error": "bad token"})
        try:
            payload = json.loads(self.rfile.read(
                int(self.headers.get("Content-Length", 0))))
        except Exception:
            return self._json(400, {"ok": False, "error": "bad json"})
        err = validate_send(payload)
        if err:
            return self._json(400, {"ok": False, "error": err})
        with _BROWSER_LOCK:
            result = do_gateway("send", payload["text"],
                            payload.get("session_id", ""),
                            payload.get("chat_title", ""),
                            int(payload.get("timeout", 300)))
        self._json(200 if result.get("ok") else 502, result)


def cmd_serve(args) -> int:
    ensure_home()
    if disabled():
        print("DISABLED file present; refusing to serve")
        return 1
    stop = threading.Event()
    if PROBE_INTERVAL_S > 0:
        threading.Thread(target=_keepalive_loop, args=(stop,),
                         daemon=True).start()
        threading.Thread(target=probe_once, daemon=True).start()
    server = ThreadingHTTPServer((args.bind, args.port), Handler)
    print(f"harness serving on {args.bind}:{args.port} (token: {TOKEN_FILE})")
    server.serve_forever()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login")
    sub.add_parser("status")
    sub.add_parser("list")
    sub.add_parser("probe")
    p = sub.add_parser("create")
    p.add_argument("--text", default="")
    p.add_argument("--text-file", default="")
    p.add_argument("--timeout", type=int, default=300)
    p = sub.add_parser("send")
    p.add_argument("--chat-title", default="")
    p.add_argument("--session-id", default="")
    p.add_argument("--mode", choices=("gateway", "dom"), default="gateway")
    p.add_argument("--text", default="")
    p.add_argument("--text-file", default="")
    p.add_argument("--timeout", type=int, default=300)
    p = sub.add_parser("dump")
    p.add_argument("--out", default="harness-dump.json")
    p = sub.add_parser("serve")
    p.add_argument("--bind", default="127.0.0.1",
                   help="tailnet 内访问时绑 macmini 的 100.x 地址，勿绑 0.0.0.0")
    p.add_argument("--port", type=int, default=8791)
    args = ap.parse_args()
    return {"login": cmd_login, "status": cmd_status, "send": cmd_send,
            "create": cmd_create, "list": cmd_list, "probe": cmd_probe,
            "dump": cmd_dump, "serve": cmd_serve}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
