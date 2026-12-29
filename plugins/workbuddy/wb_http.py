"""WorkBuddy headless 会话：纯 HTTP（站内 REST + ACP JSON-RPC over SSE）驱动。

从浏览器抓包里抽出来的完整链路，插件进程内直接用它替代页面 DOM 操作
（零浏览器：登录态是导入的 cookie，靠每次响应的 Set-Cookie 保鲜）：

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
import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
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


def upload_file(cookie, name, data, mime="application/octet-stream", **callbacks):
    """上传一个附件到 WorkBuddy 的 COS，返回可直接塞进 prompt 的 resource_link 块。

    POST /console/as/support/presigned_url {object_keys:[...]} → 带签名的 upload/download URL；
    PUT upload_url（Content-Type 必带）→ 200；块的结构照页面发出的 sourceContentBlocks 抄。
    """
    key = f"uploads/{int(time.time() * 1000)}-{_alnum(8)}-{name}"
    status, text = request(cookie, "/console/as/support/presigned_url", {"object_keys": [key]}, **callbacks)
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _auth_headers(auth):
    """auth: cookie 头字符串，或 {authorization: Bearer ...} dict。"""
    if isinstance(auth, dict):
        return {str(k).lower(): v for k, v in auth.items() if v}
    return {"cookie": auth} if auth else {}


def request(auth, path, payload=None, headers=None, timeout=120,
            on_set_cookie=None, on_response=None):
    """One REST call. ``auth`` is a cookie header string or an auth-header
    dict (Bearer from the headless login). ``on_set_cookie`` fires for
    every response hop that carries Set-Cookie -- including each 302 in
    the silent-renewal chain (expired gateway session + live Keycloak
    SSO cookie bounces through authorize and comes back with a fresh
    ``session``), which urllib's default redirect following used to
    drop. GET redirects are followed manually (same host only); a POST
    redirect or a landing on the login page is reported as 401.
    ``on_response(method, path, status)`` feeds the netlog. Neither
    callback ever sees the request auth header."""
    h = {"user-agent": UA, "accept": "application/json, text/plain, */*",
         "accept-language": "zh-CN,zh;q=0.9,en;q=0.8", "origin": HOST,
         "referer": HOST + "/app?locale=zh-CN"}
    h.update(_auth_headers(auth))
    h.update(headers or {})
    data = None
    if payload is not None:
        h["content-type"] = "application/json"
        data = json.dumps(payload).encode()
    method = "GET" if payload is None else "POST"

    def note(status, response_headers):
        if on_response is not None:
            try:
                on_response(method, path, status)
            except Exception:  # noqa: BLE001
                pass
        if on_set_cookie is not None and response_headers is not None:
            try:
                raw = response_headers.get_all("Set-Cookie") or []
            except Exception:  # noqa: BLE001
                raw = []
            if raw:
                try:
                    on_set_cookie(list(raw))
                except Exception:  # noqa: BLE001
                    pass

    url = HOST + path
    for _hop in range(8):
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                status, resp_headers = resp.status, resp.headers
                text = resp.read().decode(errors="ignore")
        except urllib.error.HTTPError as exc:
            status, resp_headers = exc.code, exc.headers
            text = exc.read().decode(errors="ignore")
        except urllib.error.URLError as exc:
            note(0, None)
            raise HttpError(0, f"连不上 WorkBuddy：{exc}") from exc
        note(status, resp_headers)
        # 续期链中间跳下发的新 session 必须带进下一跳，否则最后回到
        # /console/* 时网关看到的还是旧的过期 cookie，又 302 一圈。
        if resp_headers is not None and "cookie" in h:
            jar = {}
            for pair in h["cookie"].split(";"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    jar[k.strip()] = v.strip()
            for raw in resp_headers.get_all("Set-Cookie") or []:
                first = raw.split(";", 1)[0]
                if "=" in first:
                    k, v = first.split("=", 1)
                    if v.strip():
                        jar[k.strip()] = v.strip()
                    else:
                        jar.pop(k.strip(), None)
            h["cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
        if status not in (301, 302, 303, 307, 308):
            # 落到登录页 HTML = SSO 也死了，明说 401，别把页面当 JSON 解析。
            landed = urllib.parse.urlsplit(url).path
            if status == 200 and (landed.startswith("/auth/")
                                  or landed.startswith("/login")):
                return 401, text
            return status, text
        location = resp_headers.get("Location") if resp_headers else None
        if not location or method != "GET":
            return 401, text
        nxt = urllib.parse.urljoin(url, location)
        host = (urllib.parse.urlsplit(nxt).hostname or "").lower()
        if not (host == "workbuddy.ai" or host.endswith(".workbuddy.ai")):
            return 401, text
        url = nxt
    return 401, ""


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


def create_conversation(cookie, prompt, model_id, **callbacks):
    body = {
        "type": "cloud", "prompt": prompt, "model": model_id, "conversationOrigin": "agents",
        "addonSelection": {"version": 1, "welcomeMode": "working", "interactionMode": "craft"},
        "plugins": [{"name": "welcomemode-work", "marketplace": "workbuddy-builtin"},
                    {"name": "interactionmode-craft", "marketplace": "workbuddy-builtin"},
                    {"name": "prompt-common", "marketplace": "workbuddy-builtin"}],
        "extraInfo": {"clientCreateRequestId": "cloud-create-" + str(uuid.uuid4()),
                      "traceId": uuid.uuid4().hex},
    }
    status, text = request(cookie, "/console/as/conversations/v2", body, **callbacks)
    data = _json(status, text, "新建对话")
    session = data.get("session") or {}
    if not data.get("id") or not session.get("link"):
        raise HttpError(status, f"新建对话没有返回会话地址：{text[:300]}")
    return data["id"], session["link"], session["token"]


def session_for(cookie, conversation_id, **callbacks):
    status, text = request(cookie, f"/console/as/conversations/{conversation_id}/session", **callbacks)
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


def list_models(cookie, **callbacks):
    """页面下拉里的模型表：[{name, credits, badge, id}]（同名的留带促销徽标的那个）。"""
    status, text = request(cookie, "/console/enterprises/personal/models", **callbacks)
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
        self.send_error = ""         # 最近一次发送失败的原因（state() 之外的补充信息）
        self._optimistic = None      # 乐观插入的那条 user 消息（失败时回滚用）
        self._warm = threading.Event()
        self._warm.set()             # 没在预热就不用等
        self._prep_lock = threading.Lock()
        parts = urllib.parse.urlsplit(link)
        self._host, self._port = parts.hostname, parts.port or 443
        self._path = parts.path or "/"
        self._idle = []              # 复用 HTTPS 连接（每次新建要一趟 TLS ~0.85s）
        self._idle_lock = threading.Lock()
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
    def _conn(self, timeout):
        with self._idle_lock:
            if self._idle:
                conn = self._idle.pop()
                conn.timeout = timeout
                return conn
        return http.client.HTTPSConnection(self._host, self._port, timeout=timeout)

    def _drop(self, conn):
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    def _give_back(self, conn):
        with self._idle_lock:
            if len(self._idle) < 4:
                self._idle.append(conn)
                return
        self._drop(conn)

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
        last = None
        for attempt in (0, 1):
            conn = self._conn(timeout)
            try:
                conn.request("POST", self._path, body=body, headers=headers)
                resp = conn.getresponse()
                status = resp.status
                resp.read()
                self._give_back(conn)
                return status
            except Exception as exc:  # noqa: BLE001 —— 连接被掐/超时：换一条连接重试
                self._drop(conn)
                last = exc
                if isinstance(exc, TimeoutError):
                    break
        raise HttpError(0, f"ACP 请求失败（{method}）：{last}")

    def initialize(self, load=True):
        st = self.rpc("initialize", INIT_PARAMS)
        if not self._applied(st):
            raise HttpError(st, f"ACP initialize 失败（HTTP {st}）")
        if load:
            return self.load()
        return self

    def load(self):
        """session/load 回放历史。实测不用先 initialize 也能用（省一次 2-3s 的 RPC）。"""
        st = self.rpc("session/load", {"sessionId": self.cid, "cwd": "/workspace",
                                       "mcpServers": []}, load=True)
        if not self._applied(st):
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

    @staticmethod
    def _applied(status):
        """ACP 的 POST 偶尔会被前置网关掐断（Cloudflare 522/525），但动作其实已生效。
        4xx 才是明确被拒。"""
        return status is None or status < 400 or status >= 500

    def warmup(self, model_id):
        """Conv 建好后先把 set_mode / set_model 打掉，别让第一条消息等它们（各 ~1.3-5s）。"""
        self._warm.clear()
        try:
            self._prepare(model_id)
            # thought_level 一律不碰：默认就是深度思考（high），由用户在页面上自己控制
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._warm.set()

    def _prepare(self, model_id):
        """set_mode / set_model 各自 ~1.3s；已生效的跳过，两个都要发时并发。"""
        with self._prep_lock:
            jobs = []
            if not self._mode_set:
                jobs.append(("mode", "session/set_mode",
                             {"sessionId": self.cid, "modeId": "default"}))
            if model_id and model_id != self._model_set:
                jobs.append(("model", "session/set_model",
                             {"sessionId": self.cid, "modelId": model_id}))
            if not jobs:
                return True

            def call(method, params):
                try:
                    return self.rpc(method, params)
                except HttpError:
                    return 0

            if len(jobs) == 1:
                key, method, params = jobs[0]
                st = call(method, params)
                if key == "mode" and self._applied(st):
                    self._mode_set = True
                elif key == "model" and self._applied(st):
                    self._model_set = model_id
                return True
            results = {}

            def run(key, method, params):
                results[key] = call(method, params)

            threads = [threading.Thread(target=run, args=job, daemon=True) for job in jobs]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            if self._applied(results.get("mode")):
                self._mode_set = True
            if self._applied(results.get("model")):
                self._model_set = model_id
            return True

    def prompt(self, text, model_id, blocks=None, wait=True):
        """发一条消息。wait=False 时把 ACP 请求丢到后台线程，立刻返回（状态看 state()）。

        blocks = 附件块（resource_link）。会先把用户消息乐观写进 messages，
        这样 UI 在等服务器回显的这几秒里也能立刻看到自己发出去的话。
        """
        with self._lock:
            self.running = True
            self.send_error = ""
            self._optimistic = None
            if text or blocks:
                row = {"id": "", "role": "user", "text": text}
                self.messages.append(row)
                self._optimistic = row
        if wait:
            self._send_prompt(text, model_id, blocks)
        else:
            threading.Thread(target=self._run_prompt, args=(text, model_id, blocks),
                             daemon=True).start()
        return True

    def _run_prompt(self, text, model_id, blocks):
        try:
            self._send_prompt(text, model_id, blocks)
        except Exception:  # noqa: BLE001 —— 已经在 _send_prompt 里记进 send_error
            pass

    def _send_prompt(self, text, model_id, blocks):
        try:
            self._prepare(model_id)
            attachment = list(blocks or [])
            content = attachment + [{"type": "text", "text": text}]
            prompt_blocks = attachment + [{"type": "text", "text": text,
                                           "_meta": {"codebuddy.ai": {"mode": "craft",
                                                                      "model": model_id}}}]
            payload = {
                "sessionId": self.cid,
                "prompt": prompt_blocks,
                "_meta": {"codebuddy.ai": {"extra": {"sourceContentBlocks": content}}},
            }
            before_events = self._event_count
            before_msgs = len(self.messages)
            st = 0
            for attempt in (1, 2):
                try:
                    st = self.rpc("session/prompt", payload, timeout=25)
                except HttpError:
                    st = 0
                if 0 < st < 400:
                    break
                if 400 <= st < 500:            # 明确被拒，不重试
                    break
                # 5xx / 连接被掐：POST 的返回不可信（Cloudflare 522/525 时服务端通常已受理）。
                # 盯一眼 SSE：事件进来了就算发成功，否则重试一次。
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    if self._event_count > before_events or len(self.messages) > before_msgs:
                        break
                    time.sleep(0.1)
                if self._event_count > before_events or len(self.messages) > before_msgs:
                    st = 202
                    break
            if st == 0 or st >= 400:
                raise HttpError(st or 502, f"发送消息失败（HTTP {st}）")
        except Exception as exc:  # noqa: BLE001
            message = getattr(exc, "message", None) or str(exc)
            with self._lock:
                self.running = False
                self.send_error = message[:300]
                if self._optimistic is not None and self._optimistic in self.messages \
                        and not self._optimistic.get("id"):
                    self.messages.remove(self._optimistic)
                self._optimistic = None
            raise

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