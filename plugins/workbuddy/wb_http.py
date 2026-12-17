"""WorkBuddy headless 会话：纯 HTTP（站内 REST + ACP JSON-RPC over SSE）驱动。

从浏览器抓包里抽出来的完整链路，worker 用它替代页面 DOM 操作（浏览器只留着
登录/保鲜 cookie）：

  1. POST /console/as/conversations/v2         新建会话 → data.session.{link, token}
     GET  /console/as/conversations/<id>/session 已有会话的 link/token
  2. ACP：GET <link>（text/event-stream）拿 SSE 流与 acp-connection-id，
     再 POST <link>（Bearer token + acp-connection-id）发 JSON-RPC：
     initialize → session/load（回放历史）→ session/set_mode → session/set_model
     → session/prompt；停止用 session/cancel。
  3. 事件（session/update）：
     user_message_chunk / agent_message_chunk 的 content.text 按 messageId 拼接，
     历史回放是一整条、流式是逐段 delta，拼法一样；
     session_info_update 的 _meta.codebuddy.ai.status 给 planning/working/completed，
     isFinalStop=true 表示这一轮结束。
  4. 模型表：/console/enterprises/personal/models（含 credits / 促销 / 档位徽标）。
"""
import json
import threading
import time
import urllib.error
import urllib.request
import uuid

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/140.0.0.0 Safari/537.36")
HOST = "https://www.workbuddy.ai"

INIT_PARAMS = {
    "protocolVersion": 1,
    "clientCapabilities": {
        "fs": {"readTextFile": False, "writeTextFile": False},
        "elicitation": {"form": {}, "pluginAuthCard": True},
        "_meta": {"codebuddy.ai": {"question": True, "terminalOutput": True,
                                   "terminalOutputChunk": True}},
    },
}


class HttpError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _alnum(n):
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    return "".join(__import__("random").choice(alphabet) for _ in range(n))


def upload_file(cookie, name, data, mime="application/octet-stream"):
    """上传一个附件到 WorkBuddy 的 COS，返回可直接塞进 prompt 的 resource_link 块。

    POST /console/as/support/presigned_url {object_keys:[...]} → 带签名的 upload/download URL；
    PUT upload_url（Content-Type 必带）→ 200；块的结构照页面发出的 sourceContentBlocks 抄。
    """
    key = f"uploads/{int(time.time() * 1000)}-{_alnum(8)}-{name}"
    status, text = request(cookie, "/console/as/support/presigned_url", {"object_keys": [key]})
    payload = _json(status, text, "获取上传地址")
    items = payload.get("items") or []
    if not items:
        raise HttpError(status, f"没有拿到上传地址：{text[:200]}")
    item = items[0]
    req = urllib.request.Request(item["upload_url"], data=data, method="PUT",
                                 headers={"Content-Type": mime, "user-agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            if resp.status >= 400:
                raise HttpError(resp.status, f"附件上传失败（HTTP {resp.status}）")
    except urllib.error.HTTPError as exc:
        raise HttpError(exc.code, f"附件上传失败（HTTP {exc.code}）") from exc
    except urllib.error.URLError as exc:
        raise HttpError(0, f"附件上传失败：{exc}") from exc
    now = int(time.time() * 1000)
    return {
        "type": "resource_link", "uri": item["download_url"], "name": name, "title": name,
        "mimeType": mime,
        "_meta": {
            "blockId": f"block-{now}-{_alnum(7)}", "blockStatus": "completed",
            "attachmentTransport": "cloud",
            "displayAsContext": False, "displayAsPhrase": True, "displayText": name,
            "fileName": name, "filename": name, "originalFilename": name,
            "icon": "file", "mentionType": "file", "size": len(data),
            "timestamp": now, "title": name, "type": "file",
            "codebuddy.ai": {"mode": "craft", "model": "auto",
                             "attachmentAvailability": "available",
                             "originalUri": item["download_url"]},
        },
    }


def request(cookie, path, payload=None, headers=None, timeout=120):
    h = {"cookie": cookie, "user-agent": UA, "accept": "application/json, text/plain, */*",
         "accept-language": "zh-CN,zh;q=0.9,en;q=0.8", "origin": HOST,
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
    except urllib.error.URLError as exc:
        raise HttpError(0, f"连不上 WorkBuddy：{exc}") from exc


def _json(status, text, what):
    try:
        body = json.loads(text)
    except ValueError as exc:
        raise HttpError(status, f"{what} 返回不是 JSON（HTTP {status}）：{text[:200]}") from exc
    if status == 401:
        raise HttpError(401, "WorkBuddy 登录态已失效，请重新登录")
    if status >= 400 or body.get("code") not in (0, None):
        raise HttpError(status, f"{what} 失败（HTTP {status}）：{text[:300]}")
    return body.get("data") or {}


def create_conversation(cookie, prompt, model_id):
    body = {
        "type": "cloud", "prompt": prompt, "model": model_id, "conversationOrigin": "agents",
        "addonSelection": {"version": 1, "welcomeMode": "working", "interactionMode": "craft"},
        "plugins": [{"name": "welcomemode-work", "marketplace": "workbuddy-builtin"},
                    {"name": "interactionmode-craft", "marketplace": "workbuddy-builtin"},
                    {"name": "prompt-common", "marketplace": "workbuddy-builtin"}],
        "extraInfo": {"clientCreateRequestId": "cloud-create-" + str(uuid.uuid4()),
                      "traceId": uuid.uuid4().hex},
    }
    status, text = request(cookie, "/console/as/conversations/v2", body)
    data = _json(status, text, "新建对话")
    session = data.get("session") or {}
    if not data.get("id") or not session.get("link"):
        raise HttpError(status, f"新建对话没有返回会话地址：{text[:300]}")
    return data["id"], session["link"], session["token"]


def session_for(cookie, conversation_id):
    status, text = request(cookie, f"/console/as/conversations/{conversation_id}/session")
    data = _json(status, text, "获取对话会话")
    if not data.get("link"):
        raise HttpError(status, "对话没有可用的会话地址")
    return data["link"], data["token"]


def credits_text(raw):
    """'x0.15' → '0.15x'，'x1.33 credits' → '1.33x'（跟页面下拉一致）。"""
    s = (raw or "").strip()
    if not s:
        return ""
    s = s[1:] if s[:1] in ("x", "X") else s
    s = s.replace("credits", "").replace("credit", "").strip()
    return (s + "x") if s else ""


def list_models(cookie):
    """页面下拉里的模型表：[{name, credits, badge, id}]（同名的留带促销徽标的那个）。"""
    status, text = request(cookie, "/console/enterprises/personal/models")
    data = _json(status, text, "读取模型列表")
    tiers = {}
    for tier in data.get("modelTiers") or []:
        if not tier.get("enabled", True):
            continue
        badge = (tier.get("badge") or {}).get("labelEn") or ""
        for mid in tier.get("modelIds") or []:
            tiers[mid] = badge
    promos = {}
    for promo in data.get("modelPromotions") or []:
        if not promo.get("enabled", True):
            continue
        badge = (promo.get("badge") or {}).get("labelEn") or promo.get("badge", {}).get("label") or ""
        for mid in promo.get("modelIds") or []:
            promos[mid] = badge
    rows = []
    for model in data.get("models") or []:
        credits = credits_text(model.get("credits"))
        if not credits:
            continue  # 图片/视频这类不是对话模型，页面下拉里也没有
        mid = str(model.get("id") or "")
        rows.append({"name": str(model.get("name") or ""),
                     "credits": credits,
                     "badge": promos.get(mid) or tiers.get(mid) or "",
                     "id": mid})
    # 同名重复（免费促销版 + 原价版）：留下带徽标的
    picked = {}
    order = []
    for row in rows:
        name = row["name"]
        if name not in picked:
            picked[name] = row
            order.append(name)
        elif row["badge"] and not picked[name]["badge"]:
            picked[name] = row
    return [picked[name] for name in order]


class Conv:
    """一个对话的 ACP 连接：SSE 事件吞吐 + 消息拼接 + 运行状态。"""

    def __init__(self, cid, link, token):
        self.cid, self.link, self.token = cid, link, token
        self.connection_id = ""
        self.messages = []          # [{id, role, text}]
        self._by_id = {}
        self.running = False
        self.loaded = False
        self.error = ""
        self.closed = False
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._id_lock = threading.Lock()
        self._id = 10
        self._load_id = None
        self._mode_set = False       # session/set_mode 已生效，不必每条消息重发（每条 RPC ~1.3s）
        self._model_set = None       # 当前会话上已设置的 modelId
        self._last_event = 0.0
        self._event_count = 0
        threading.Thread(target=self._listen, daemon=True).start()
        if not self._ready.wait(20):
            raise HttpError(0, "ACP 连接超时（没有拿到 acp-connection-id）")

    # ---------------------------------------------------------------- SSE
    def _listen(self):
        headers = {"authorization": "Bearer " + self.token, "origin": HOST,
                   "referer": HOST + "/", "x-teams-mode": "true",
                   "accept": "text/event-stream", "user-agent": UA}
        req = urllib.request.Request(self.link, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=3600) as resp:
                self.connection_id = resp.headers.get("acp-connection-id") or ""
                self._ready.set()
                for raw in resp:
                    line = raw.decode("utf-8", "ignore").strip()
                    if line.startswith("data:"):
                        self._handle(line[5:].strip())
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            self._ready.set()
        finally:
            self.closed = True

    def _handle(self, payload):
        self._event_count += 1
        self._last_event = time.time()
        try:
            frame = json.loads(payload)
        except ValueError:
            return
        if self._load_id is not None and frame.get("id") == self._load_id and "result" in frame:
            self.loaded = True
            return
        if frame.get("method") != "session/update":
            return
        update = (frame.get("params") or {}).get("update") or {}
        kind = update.get("sessionUpdate")
        if kind in ("user_message_chunk", "agent_message_chunk"):
            role = "user" if kind == "user_message_chunk" else "assistant"
            text = (update.get("content") or {}).get("text") or ""
            if not text:
                return
            mid = str(update.get("messageId") or update.get("uuid") or "")
            with self._lock:
                if mid and mid in self._by_id:
                    self._by_id[mid]["text"] += text
                    return
                last = self.messages[-1] if self.messages else None
                if last is not None and not last["id"] and last["role"] == role:
                    # 流式先来一条没有 messageId 的（附件会被渲染成 @file:///root/uploads/...），
                    # 随后历史里又补一条带 id 的正式文本 —— 合并成一条，文本以带 id 的为准。
                    last["text"] = text
                    if mid:
                        last["id"] = mid
                        self._by_id[mid] = last
                    return
                row = {"id": mid, "role": role, "text": text}
                self.messages.append(row)
                if mid:
                    self._by_id[mid] = row
        elif kind == "session_info_update":
            meta = (update.get("_meta") or {}).get("codebuddy.ai") or {}
            if meta.get("isSnapshot"):
                return  # 历史快照（session/load 回放）不代表当前在不在跑
            with self._lock:
                if meta.get("isFinalStop"):
                    self.running = False
                elif meta.get("status"):
                    self.running = meta["status"] not in ("completed", "cancelled",
                                                          "failed", "error")

    # ---------------------------------------------------------------- RPC
    def rpc(self, method, params, timeout=120, load=False):
        with self._id_lock:
            self._id += 1
            ident = self._id
            if load:
                self._load_id = ident
        body = json.dumps({"jsonrpc": "2.0", "id": ident, "method": method,
                           "params": params}).encode()
        headers = {"authorization": "Bearer " + self.token, "origin": HOST,
                   "referer": HOST + "/", "x-teams-mode": "true",
                   "accept": "application/json, text/event-stream",
                   "content-type": "application/json", "user-agent": UA,
                   "acp-connection-id": self.connection_id}
        req = urllib.request.Request(self.link, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            return exc.code
        except urllib.error.URLError as exc:
            raise HttpError(0, f"ACP 请求失败（{method}）：{exc}") from exc

    def initialize(self, load=True):
        st = self.rpc("initialize", INIT_PARAMS)
        if st >= 400:
            raise HttpError(st, f"ACP initialize 失败（HTTP {st}）")
        if load:
            st = self.rpc("session/load", {"sessionId": self.cid, "cwd": "/workspace",
                                           "mcpServers": []}, load=True)
            if st >= 400:
                raise HttpError(st, f"ACP session/load 失败（HTTP {st}）")
        return self

    def wait_loaded(self, timeout=20, quiet=1.2):
        """等历史回放完。session/load 的结果有时不回来，所以「安静 quiet 秒」也算到齐。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.loaded:
                return True
            if self._event_count and time.time() - self._last_event >= quiet:
                return True
            time.sleep(0.2)
        return False

    def set_model(self, model_id):
        if model_id and model_id != self._model_set:
            st = self.rpc("session/set_model", {"sessionId": self.cid, "modelId": model_id})
            if st < 400:
                self._model_set = model_id
            return st < 400
        return True

    def _prepare(self, model_id):
        """set_mode / set_model 各自 ~1.3s；已生效的跳过，两个都要发时并发。"""
        jobs = []
        if not self._mode_set:
            jobs.append(("mode", "session/set_mode",
                         {"sessionId": self.cid, "modeId": "default"}))
        if model_id and model_id != self._model_set:
            jobs.append(("model", "session/set_model",
                         {"sessionId": self.cid, "modelId": model_id}))
        if not jobs:
            return True
        if len(jobs) == 1:
            key, method, params = jobs[0]
            st = self.rpc(method, params)
            if key == "mode" and st < 400:
                self._mode_set = True
            elif key == "model" and st < 400:
                self._model_set = model_id
            return True
        results = {}

        def run(key, method, params):
            try:
                results[key] = self.rpc(method, params)
            except Exception:  # noqa: BLE001
                results[key] = 500

        threads = [threading.Thread(target=run, args=job, daemon=True) for job in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        if results.get("mode", 400) < 400:
            self._mode_set = True
        if results.get("model", 400) < 400:
            self._model_set = model_id
        return True

    def prompt(self, text, model_id, blocks=None):
        """发一条消息（立即返回；后续内容看 state()）。blocks = 附件块（resource_link）。"""
        with self._lock:
            self.running = True
        self._prepare(model_id)
        attachment = list(blocks or [])
        content = attachment + [{"type": "text", "text": text}]
        prompt_blocks = attachment + [{"type": "text", "text": text,
                                       "_meta": {"codebuddy.ai": {"mode": "craft",
                                                                  "model": model_id}}}]
        st = self.rpc("session/prompt", {
            "sessionId": self.cid,
            "prompt": prompt_blocks,
            "_meta": {"codebuddy.ai": {"extra": {"sourceContentBlocks": content}}},
        })
        if st >= 400:
            with self._lock:
                self.running = False
            raise HttpError(st, f"发送消息失败（HTTP {st}）")
        return True

    def cancel(self):
        st = self.rpc("session/cancel", {"sessionId": self.cid})
        with self._lock:
            self.running = False
        return st < 400

    def state(self):
        with self._lock:
            return ([dict(m) for m in self.messages], bool(self.running))

    def alive(self):
        return self._ready.is_set() and not self.error and not self.closed