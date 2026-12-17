#!/usr/bin/env python3
"""WorkBuddy worker：常驻子进程，stdin/stdout JSON 行协议。

对话、任务、模型、附件上传全部走 headless HTTP（wb_http：站内 REST + ACP over SSE）。
浏览器只保留三件事：从 Chrome 上下文取/保鲜 cookie、screen 截图、input 人工操作。
所有命令串行执行。

环境变量（plugin.py 注入）：
  WB_PROFILE_DIR / WB_DATA_DIR / WB_BASE_URL / WB_HEADLESS /
  WB_CHROMIUM_PATH / WB_MODEL / WB_VIEWPORT
"""
import base64
import json
import mimetypes
import os
import re
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import wb_http

PROFILE_DIR = os.environ.get("WB_PROFILE_DIR") or str(Path.home() / ".workbuddy-profile")
DATA_DIR = Path(os.environ.get("WB_DATA_DIR") or PROFILE_DIR)
BASE_URL = os.environ.get("WB_BASE_URL") or "https://www.workbuddy.ai/app?locale=zh-CN"
HEADLESS = os.environ.get("WB_HEADLESS", "1") != "0"
CHROMIUM_PATH = os.environ.get("WB_CHROMIUM_PATH") or None
MODEL = os.environ.get("WB_MODEL") or ""
CDP_URL = os.environ.get("WB_CDP_URL") or ""
PROXY = os.environ.get("WB_PROXY") or ""
IGNORE_HTTPS_ERRORS = os.environ.get("WB_IGNORE_HTTPS_ERRORS") == "1"
# 测试用：允许额外 cookie 域名（逗号分隔）。生产不要设，默认只认 WorkBuddy。
EXTRA_COOKIE_DOMAINS = {d.strip().lstrip(".") for d in
                        (os.environ.get("WB_COOKIE_DOMAINS") or "").split(",") if d.strip()}
_vp = (os.environ.get("WB_VIEWPORT") or "1280x800").lower().split("x")
VIEWPORT = {"width": int(_vp[0]), "height": int(_vp[1])}

# 输入框占位文字：中文/英文界面都要认（账号语言是 en-US 时整站都是英文）
COMPOSER_HINT = re.compile(r"今天帮你做些什么|Ask anything|添加上下文")
NEW_TASK_TEXT = re.compile(r"新建任务|New task")
# 未登录时登录/注册页上的文字（中文、英文两套）
LOGIN_SCREEN_TEXT = re.compile(
    r"使用 Google (注册|登录)|使用 GitHub (注册|登录)|Sign in with Google|Continue with Google"
    r"|Sign up with Google|Log in to|注册/登录")
# 新版会话页的消息节点：用户 .cr-user-content，助手 [data-assistant-content=true]
MESSAGE_SELECTOR = ".cr-user-content, [data-assistant-content=true]"


class Fail(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class Worker:
    def __init__(self):
        self.pw = None
        self.context = None
        self.page = None
        self.netlog = []
        self.registry_path = DATA_DIR / "tasks.json"
        self.convs = {}
        self._models = None
        self._models_at = 0.0
        self.model_name = self._load_model()

    # ---------------------------------------------------------- 默认模型
    def _model_file(self):
        return DATA_DIR / "model.txt"

    def _load_model(self):
        try:
            saved = self._model_file().read_text().strip()
        except OSError:
            saved = ""
        return saved or (MODEL.split(" · ")[0].strip() if MODEL else "Deepseek-V4.1-Flash")

    def _save_model(self, name):
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            self._model_file().write_text(name)
        except OSError:
            pass

    # ---------------------------------------------------------- 登录态 / cookie
    def cookie_header(self):
        """从浏览器上下文现取 workbuddy cookie（浏览器只负责登录和保鲜）。"""
        self.ensure_page()
        ctx = self.context
        cookies = ctx.cookies("https://www.workbuddy.ai") if ctx is not None else []
        if not any(c.get("name") == "session" and c.get("value") for c in cookies):
            raise Fail("not_logged_in", "WorkBuddy 未登录（或登录已过期），请在插件页面完成登录")
        return "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies if c.get("value"))

    def conv_for(self, task, cookie=None):
        """task → 常驻 Conv（没有就 session_for + session/load 把历史回放出来）。"""
        cid = task["id"]
        conv = self.convs.get(cid)
        if conv is not None and conv.alive():
            return conv
        cookie = cookie or self.cookie_header()
        try:
            link, token = wb_http.session_for(cookie, cid)
            conv = wb_http.Conv(cid, link, token)
            conv.load()                      # 直接 session/load，省掉 initialize 那趟 RPC
            conv.wait_loaded(20)
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc
        self.convs[cid] = conv
        # 建好就开始预热 set_mode/set_model，别让第一条消息等它们
        threading.Thread(target=self._warm, args=(conv, cookie), daemon=True).start()
        return conv

    def _warm(self, conv, cookie):
        try:
            conv.warmup(self.model_id(cookie))
        except Exception:                  # noqa: BLE001
            pass

    @staticmethod
    def _fail(exc):
        if exc.status in (401, 403):
            return Fail("not_logged_in", exc.message)
        return Fail("http_error", exc.message)

    def conv_state(self, conv, task):
        messages, running = conv.state()
        for row in messages:
            row.pop("id", None)
        raw = "\n\n".join(m["text"] for m in messages)[-60000:]
        return {**task, "messages": messages, "raw_text": raw,
                "running": running, "logged_in": True,
                "send_error": getattr(conv, "send_error", "")}

    def list_models(self, cookie):
        """模型表缓存 300s。"""
        now = time.time()
        if self._models and now - self._models_at < 300:
            return self._models
        rows = wb_http.list_models(cookie)
        rows = [r for r in rows if r["id"] != "quick-answer"]
        self._models = rows
        self._models_at = now
        return rows

    def model_id(self, cookie, name=None):
        """显示名 → modelId（默认取 WB_MODEL / 配置里的模型）。"""
        want = (name or self.model_name or "").split(" · ")[0].strip()
        rows = self.list_models(cookie)
        for row in rows:
            if row["name"] == want:
                return row["id"]
        if want:
            raise Fail("model_switch_failed", f"模型列表里没有 {want}")
        return "deepseek-v4.1-flash"

    # ---------------------------------------------------------- 浏览器
    def ensure_page(self):
        if self.page is not None and not self.page.is_closed():
            return self.page
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise Fail("playwright_missing",
                       "服务器上没有 Playwright：在 TmuxWeb 的 venv 里执行 "
                       "`pip install playwright && playwright install chromium`，"
                       "或在插件配置里把 python 指向装了 Playwright 的解释器") from exc
        if self.pw is None:
            self.pw = sync_playwright().start()
        if CDP_URL:
            # 控制外部真实 Chrome（如 KasmVNC 容器里的 Chrome，用户在
            # VNC 网页里亲自登录，worker 通过 CDP 驱动同一个浏览器）。
            try:
                browser = self.pw.chromium.connect_over_cdp(CDP_URL)
            except Exception as exc:
                raise Fail("cdp_unreachable",
                           f"连不上 Chrome 的 CDP（{CDP_URL}）：{exc}") from exc
            self.context = browser.contexts[0] if browser.contexts else browser.new_context()
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
            self.page.on("response", self._on_response)
            self.page.on("websocket", lambda ws: self._log("WS", ws.url, 0))
            if "workbuddy" not in self.page.url:
                self.page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60000)
                self.page.wait_for_timeout(1500)
            return self.page
        try:
            self.context = self.pw.chromium.launch_persistent_context(
                PROFILE_DIR,
                headless=HEADLESS,
                executable_path=CHROMIUM_PATH,
                viewport=VIEWPORT,
                args=["--no-first-run", "--disable-dev-shm-usage",
                      "--disable-blink-features=AutomationControlled"],
                locale="zh-CN", timezone_id="Asia/Shanghai",
                proxy={"server": PROXY} if PROXY else None,
                ignore_https_errors=IGNORE_HTTPS_ERRORS,
            )
        except Exception as exc:
            raise Fail("browser_launch_failed",
                       f"Chromium 启动失败：{exc}。若是缺浏览器二进制，执行 "
                       "`playwright install chromium`；缺系统库则 `playwright install --with-deps chromium`") from exc
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self.page.on("response", self._on_response)
        self.page.on("websocket", lambda ws: self._log("WS", ws.url, 0))
        if self.page.url in ("", "about:blank"):
            self.page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60000)
            self.page.wait_for_timeout(1500)
        return self.page

    def _log(self, method, url, status):
        parts = urlsplit(url)
        if "workbuddy" not in (parts.hostname or ""):
            return
        self.netlog.append({"method": method, "host": parts.hostname,
                            "path": parts.path, "status": status,
                            "at": int(time.time())})
        del self.netlog[:-300]

    def _on_response(self, response):
        try:
            self._log(response.request.method, response.url, response.status)
        except Exception:
            pass

    # ---------------------------------------------------------- 页面状态
    def logged_in(self, page):
        try:
            if page.get_by_placeholder(COMPOSER_HINT).count() or page.locator(MESSAGE_SELECTOR).count():
                return True
            body = page.inner_text("body")
            if LOGIN_SCREEN_TEXT.search(body):
                return False
            return bool(NEW_TASK_TEXT.search(body))
        except Exception:
            return False

    # ---------------------------------------------------------- 任务注册表
    def registry(self):
        try:
            return json.loads(self.registry_path.read_text())
        except (OSError, ValueError):
            return []

    def save_registry(self, tasks):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = self.registry_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(tasks, ensure_ascii=False))
        tmp.replace(self.registry_path)

    def register(self, url, title):
        tasks = self.registry()
        task_id = self._id_from_url(url) or uuid.uuid4().hex[:16]
        now = int(time.time())
        for task in tasks:
            if task["id"] == task_id or (url and task.get("url") == url):
                task.update({"url": url or task.get("url"), "updated_at": now})
                if title:
                    task["title"] = title
                self.save_registry(tasks)
                return task
        task = {"id": task_id, "url": url, "title": title or task_id,
                "created_at": now, "updated_at": now}
        tasks.append(task)
        self.save_registry(tasks)
        return task

    @staticmethod
    def _id_from_url(url):
        parts = [p for p in urlsplit(url or "").path.split("/") if p]
        if "conversation" in parts:
            i = parts.index("conversation")
            if i + 1 < len(parts):
                return parts[i + 1]
        for part in reversed(parts):
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{7,127}", part) \
                    and part not in ("app", "experts", "connectors", "space", "home"):
                return part
        return None

    def find_task(self, task_id):
        for task in self.registry():
            if task["id"] == task_id:
                return task
        raise Fail("unknown_task", f"未知任务 {task_id}（只认经 TmuxWeb 创建/打开过的任务）")

    # ---------------------------------------------------------- 命令
    def cmd_status(self, args):
        page = self.ensure_page()
        logged_in = False
        note = ""
        try:
            cookie = self.cookie_header()
            self.list_models(cookie)
            logged_in = True
        except Fail as exc:
            note = exc.message
        except wb_http.HttpError as exc:
            note = exc.message
        return {"logged_in": logged_in, "url": page.url, "model": self.model_name,
                "note": note,
                "viewport": {"w": VIEWPORT["width"], "h": VIEWPORT["height"]},
                "base_url": BASE_URL}

    def cmd_screen(self, args):
        page = self.ensure_page()
        shot = page.screenshot(type="jpeg", quality=65)
        return {"image": base64.b64encode(shot).decode(),
                "media_type": "image/jpeg", "url": page.url,
                "logged_in": self.logged_in(page)}

    def cmd_input(self, args):
        page = self.ensure_page()
        kind = args.get("kind")
        if kind == "click":
            page.mouse.click(float(args["x"]), float(args["y"]))
        elif kind == "type":
            page.keyboard.insert_text(args.get("text", ""))
        elif kind == "key":
            page.keyboard.press(args["key"])
        elif kind == "goto":
            page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60000)
        else:
            raise Fail("bad_input", f"未知输入类型 {kind}")
        page.wait_for_timeout(700)
        return {"url": page.url, "logged_in": self.logged_in(page)}

    def cmd_tasks(self, args):
        tasks = sorted(self.registry(), key=lambda t: -t.get("updated_at", 0))
        return {"tasks": tasks}

    def upload_blocks(self, cookie, files):
        """把本地附件上传到 WorkBuddy 的 COS，返回 prompt 用的 resource_link 块。

        多个文件并发上传（单条链路 ~250-480 KB/s，并发实测 ~1.6x）。
        """
        if not files:
            return []
        items = []
        for path in files:
            file = Path(path)
            if not file.is_file():
                raise Fail("attach_failed", f"附件不存在：{path}")
            data = file.read_bytes()
            if len(data) > 100 * 1024 * 1024:
                raise Fail("attach_failed", f"附件 {file.name} 超过 100MB")
            mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            items.append((file.name, data, mime))

        def one(item):
            name, data, mime = item
            return wb_http.upload_file(cookie, name, data, mime)

        if len(items) == 1:
            try:
                return [one(items[0])]
            except wb_http.HttpError as exc:
                raise self._fail(exc) from exc
        try:
            with ThreadPoolExecutor(max_workers=min(4, len(items))) as pool:
                return list(pool.map(one, items))
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc

    def blocks_for(self, cookie, args):
        """附件块 = 调用方预上传好的 blocks（plugin 在收件时已异步传完） + 现传的 files。"""
        blocks = list(args.get("blocks") or [])
        files = args.get("files") or []
        if files:
            blocks = blocks + self.upload_blocks(cookie, files)
        return blocks

    def cmd_cookie(self, args):
        """给 plugin 进程的预上传用：现取一份 cookie（不落盘、不回显到日志）。"""
        return {"cookie": self.cookie_header()}

    def cmd_create(self, args):
        files = args.get("files") or []
        prompt = args.get("prompt") or ""
        try:
            cookie = self.cookie_header()
            model_id = self.model_id(cookie)
            blocks = self.blocks_for(cookie, args)
            title_src = prompt or (Path(files[0]).name if files else "")
            cid, link, token = wb_http.create_conversation(cookie, title_src, model_id)
            conv = wb_http.Conv(cid, link, token)
            self.convs[cid] = conv
            threading.Thread(target=self._warm, args=(conv, cookie), daemon=True).start()
            # 新对话没有历史：initialize / session/load 都不必等（prompt 线程会等预热完）
            conv.prompt(prompt, model_id, blocks=blocks, wait=False)
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc
        title = (title_src or "附件任务").strip().splitlines()[0][:60]
        task = self.register(f"https://www.workbuddy.ai/app/conversation/{cid}", title)
        return {**self.conv_state(conv, task), "model": self.model_name}

    def cmd_task(self, args):
        task = self.find_task(args["task_id"])
        conv = self.conv_for(task)
        return self.conv_state(conv, task)

    def cmd_send(self, args):
        task = self.find_task(args["task_id"])
        try:
            cookie = self.cookie_header()
            blocks = self.blocks_for(cookie, args)
            conv = self.conv_for(task, cookie)
            conv.prompt(args.get("prompt", ""), self.model_id(cookie), blocks=blocks, wait=False)
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc
        return {**self.conv_state(conv, task), "model": self.model_name}

    def cmd_stop(self, args):
        task = self.find_task(args["task_id"])
        try:
            conv = self.conv_for(task)
            return {"stopped": bool(conv.cancel())}
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc

    def cmd_import_cookies(self, args):
        """导入用户从自己浏览器导出的 workbuddy cookies，建立登录态。

        Google 登录在自动化浏览器里常被拦（passkey 也走不了），cookie 导入
        是绕开它的正道：用户在自己 Chrome 里已登录，导出 workbuddy.ai 的
        cookie 粘到插件页面即可。只接受 WorkBuddy 域名的 cookie。
        """
        page = self.ensure_page()
        cookies = args.get("cookies") or []
        clean = []
        for c in cookies:
            domain = str(c.get("domain") or "").lstrip(".")
            allowed = ("workbuddy.ai", "workbuddy.cn") + tuple(EXTRA_COOKIE_DOMAINS)
            if not any(domain == d or domain.endswith("." + d) for d in allowed):
                continue
            item = {"name": str(c["name"]), "value": str(c["value"]),
                    "domain": "." + domain, "path": str(c.get("path") or "/"),
                    "httpOnly": bool(c.get("httpOnly")), "secure": bool(c.get("secure", True))}
            # Cookie-Editor 对 session cookie 给 session:true、无过期时间；
            # 原样导入的话浏览器一关登录态就没了。给它一个 30 天期限，
            # 这正是"服务器上保持登录"要的语义。
            expires = c.get("expires") or c.get("expirationDate")
            try:
                item["expires"] = float(expires) if expires else time.time() + 30 * 86400
            except (TypeError, ValueError):
                item["expires"] = time.time() + 30 * 86400
            if c.get("sameSite") in ("Strict", "Lax", "None"):
                item["sameSite"] = c["sameSite"]
            clean.append(item)
        if not clean:
            raise Fail("no_cookies", "没有可用的 workbuddy cookie（检查导出的是 workbuddy.ai 域名）")
        self.context.add_cookies(clean)
        self._models = None
        self.convs.clear()
        page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2000)
        return {"imported": len(clean), "logged_in": self.logged_in(page), "url": page.url}

    def cmd_models(self, args):
        try:
            rows = self.list_models(self.cookie_header())
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc
        names = [{"name": r["name"], "credits": r["credits"], "badge": r["badge"]}
                 for r in rows]
        return {"current": self.model_name, "models": names}

    def cmd_model(self, args):
        want = str(args.get("model") or "").split(" · ")[0].strip()
        if not want:
            return {"current": self.model_name}
        try:
            rows = self.list_models(self.cookie_header())
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc
        if not any(r["name"] == want for r in rows):
            raise Fail("model_switch_failed", f"模型列表里没有 {want}")
        before, self.model_name = self.model_name, want
        self._save_model(want)
        return {"current": want, "previous": before, "model": want}

    def cmd_netlog(self, args):
        return {"entries": self.netlog[-200:]}


def main():
    worker = Worker()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            frame = json.loads(line)
        except ValueError:
            continue
        rid = frame.get("id")
        try:
            handler = getattr(worker, "cmd_" + str(frame.get("cmd")), None)
            if handler is None:
                raise Fail("unknown_cmd", f"未知命令 {frame.get('cmd')}")
            result = handler(frame.get("args") or {})
            out = {"id": rid, "ok": True, "result": result}
        except Fail as exc:
            out = {"id": rid, "ok": False,
                   "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:  # 页面结构变了之类：把真实错误带回去，别吞
            traceback.print_exc(file=sys.stderr)
            out = {"id": rid, "ok": False,
                   "error": {"code": "page_error",
                             "message": f"{type(exc).__name__}: {exc}"[:500]}}
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    # stdin 关闭 = 插件让退出：优雅关浏览器，把 cookie/profile 落盘。
    try:
        if worker.context is not None and not CDP_URL:
            worker.context.close()
        if worker.pw is not None:
            worker.pw.stop()
    except Exception:
        pass


if __name__ == "__main__":
    main()
