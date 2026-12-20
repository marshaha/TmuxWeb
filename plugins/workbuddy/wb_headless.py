"""WorkBuddy 的纯 HTTP 客户端原型（headless，不依赖浏览器）。

从 Kasm Chrome 的抓包里抽出来的三件事：
  1. 对话创建：POST /console/as/conversations/v2 （带 www.workbuddy.ai 的 session cookie）
     返回 data.session.{link, token} —— 每个对话一个 ACP 沙箱端点和一张 JWT。
  2. ACP 协议（JSON-RPC 2.0 over HTTP）：
     GET  <link>（Accept: text/event-stream） 拿一条 SSE 流，响应头里有 acp-connection-id；
     POST <link>（带 Authorization: Bearer <token> + acp-connection-id）发 initialize、
       session/load、session/set_mode、session/set_model、session/prompt；
     事件经 SSE 回来，sessionUpdate=agent_message_chunk 的 content.text 就是正文。
  3. 打出来的字看 /tmp/wb_headless_events.txt 这份样例。

用法见文件底部 __main__。cookie 从 CDP 现取，不落盘。
"""
import sys
import json
import threading
import time
import urllib.error
import urllib.request
import uuid

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/140.0.0.0 Safari/537.36")
HOST = "https://www.workbuddy.ai"


def cookies_from_cdp(cdp_url="http://172.21.0.2:9223"):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(cdp_url)
        cookies = browser.contexts[0].cookies("https://www.workbuddy.ai")
    return "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies)


def request(cookie, path, payload=None, headers=None, timeout=120):
    h = {"cookie": cookie, "user-agent": UA, "accept": "application/json, text/plain, */*",
         "accept-language": "en-US,en;q=0.9", "origin": HOST,
         "referer": HOST + "/app?locale=zh-CN"}
    h.update(headers or {})
    data = None
    if payload is not None:
        h["content-type"] = "application/json"
        data = json.dumps(payload).encode()
    req = urllib.request.Request(HOST + path, data=data, headers=h,
                                 method="GET" if payload is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode(errors="ignore")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="ignore")


def create_conversation(cookie, prompt, model="deepseek-v4.1-flash"):
    body = {
        "type": "cloud", "prompt": prompt, "model": model, "conversationOrigin": "agents",
        "addonSelection": {"version": 1, "welcomeMode": "working", "interactionMode": "craft"},
        "plugins": [{"name": "welcomemode-work", "marketplace": "workbuddy-builtin"},
                    {"name": "interactionmode-craft", "marketplace": "workbuddy-builtin"},
                    {"name": "prompt-common", "marketplace": "workbuddy-builtin"}],
        "extraInfo": {"clientCreateRequestId": "cloud-create-" + str(uuid.uuid4()),
                      "traceId": uuid.uuid4().hex},
    }
    status, text = request(cookie, "/console/as/conversations/v2", body)
    data = json.loads(text)["data"]
    return data["id"], data["session"]["link"], data["session"]["token"]


def session_for(cookie, conversation_id):
    """已有对话的 link/token。"""
    status, text = request(cookie, f"/console/as/conversations/{conversation_id}/session")
    data = json.loads(text)["data"]
    return data["link"], data["token"]


class Acp:
    """一次 ACP 连接：开 SSE 流、抓 connection id、发 JSON-RPC。"""

    def __init__(self, link, token, session_id=""):
        self.link, self.token, self.session_id = link, token, session_id
        self.connection_id = ""
        self.events = []
        self.infos = []
        self._ready = threading.Event()
        threading.Thread(target=self._listen, daemon=True).start()
        self._ready.wait(20)

    def _headers(self, accept="application/json, text/event-stream"):
        h = {"authorization": "Bearer " + self.token, "origin": HOST,
             "referer": HOST + "/", "x-teams-mode": "true", "accept": accept, "user-agent": UA}
        if self.connection_id:
            h["acp-connection-id"] = self.connection_id
        return h

    def _listen(self):
        req = urllib.request.Request(self.link, headers=self._headers("text/event-stream"))
        try:
            with urllib.request.urlopen(req, timeout=900) as resp:
                self.connection_id = resp.headers.get("acp-connection-id") or ""
                self._ready.set()
                buf = b""
                while True:
                    chunk = resp.read(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n\n" in buf:
                        block, buf = buf.split(b"\n\n", 1)
                        for line in block.decode(errors="ignore").splitlines():
                            if line.startswith("data: "):
                                payload = line[6:]
                                self.events.append(payload)
                                if "session_info_update" in payload and "isFinalStop" in payload:
                                    self.infos.append("final")
        except Exception as exc:  # noqa: BLE001
            self.infos.append("sse_error: %s" % exc)

    def rpc(self, ident, method, params, timeout=120):
        body = json.dumps({"jsonrpc": "2.0", "id": ident, "method": method,
                           "params": params}).encode()
        h = self._headers()
        h["content-type"] = "application/json"
        req = urllib.request.Request(self.link, data=body, headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                print("rpc", method, resp.status, file=sys.stderr)
                return resp.status
        except urllib.error.HTTPError as exc:
            print("rpc", method, exc.code, exc.read()[:200], file=sys.stderr)
            return exc.code

    def prompt(self, text, model="deepseek-v4.1-flash", timeout=240):
        """发一条消息，等 agent_message_chunk 拼出回复（isFinalStop 或超时）。

        session/load 会把历史消息的 chunk 也回放一遍，而且可能晚于 session/prompt 才到；
        所以只收「本次 message_started」之后的 chunk。
        """
        mark = len(self.events)
        self.rpc(3, "session/set_mode", {"sessionId": self.session_id, "modeId": "default"})
        self.rpc(4, "session/set_model", {"sessionId": self.session_id, "modelId": model})
        self.rpc(5, "session/prompt", {
            "sessionId": self.session_id,
            "prompt": [{"type": "text", "text": text,
                        "_meta": {"codebuddy.ai": {"mode": "craft", "model": model}}}],
            "_meta": {"codebuddy.ai": {"extra": {"sourceContentBlocks": [{"type": "text", "text": text}]}}},
        })
        deadline = time.time() + timeout
        parts = []
        while time.time() < deadline:
            time.sleep(1)
            events = self.events[mark:]
            start = 0
            for i, raw in enumerate(events):
                if '"type":"message_started"' in raw or '"type": "message_started"' in raw:
                    start = i + 1
            parts = []
            for raw in events[start:]:
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                update = (data.get("params") or {}).get("update") or {}
                if update.get("sessionUpdate") == "agent_message_chunk":
                    parts.append((update.get("content") or {}).get("text") or "")
            if self.infos and self.infos[-1] == "final":
                break
        return "".join(parts)


def ask(prompt, model="deepseek-v4.1-flash", timeout=60):
    """建一个新对话、发问题、返回回复文本（cookie 现从浏览器取）。"""
    cookie = cookies_from_cdp()
    cid, link, token = create_conversation(cookie, prompt, model)
    acp = Acp(link, token, cid)
    acp.rpc(0, "initialize", {"protocolVersion": 1, "clientCapabilities": {
        "fs": {"readTextFile": False, "writeTextFile": False},
        "elicitation": {"form": {}, "pluginAuthCard": True},
        "_meta": {"codebuddy.ai": {"question": True, "terminalOutput": True,
                                   "terminalOutputChunk": True}}}})
    acp.rpc(1, "session/load", {"sessionId": cid, "cwd": "/workspace", "mcpServers": []})
    print("conn:", acp.connection_id[:20], "events:", len(acp.events), file=sys.stderr)
    reply = acp.prompt(prompt, model, timeout=timeout)
    print("events after:", len(acp.events), "infos:", acp.infos[-3:], file=sys.stderr)
    return {"id": cid, "reply": reply}


if __name__ == "__main__":
    import sys

    text = sys.argv[1] if len(sys.argv) > 1 else "只回一个字：好"
    print(json.dumps(ask(text), ensure_ascii=False))
