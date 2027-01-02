"""Add, rename and remove dsh workspaces and chats from the sidebar, against a stateful fake gateway."""
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, unquote, urlsplit
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_plugins import make_app, PASSWORD


class Gateway:
    """What the plugin would answer: the directory and the six changes, kept in memory."""

    def __init__(self):
        self.workspaces = [dict(id="w1", title="alpha", path="/srv/alpha"), dict(id="w2", title="empty", path="/srv/empty")]
        self.chats = [dict(id="s1", title="设计说明", workspace="w1", blank=False),
                      dict(id="s2", title="还在跑", workspace="w1", blank=False, running=True),
                      dict(id="old", title="旧对话", workspace="", blank=False)]
        self.calls, self.made, self.visits = [], 0, []
        self.numbers = {"s1": 41, "s2": 42, "old": 43}

    def hosts(self):
        titles = {row["id"]: row["title"] for row in self.workspaces}
        sessions = [dict(id="dsh:" + c["id"], session="dsh", provider="dsh", command="dsh", target="Robo", path="",
                         **({"number": self.numbers[c["id"]]} if c["id"] in self.numbers else {}),
                         title=c["title"], workspace=titles.get(c["workspace"], "未指定工作区"),
                         workspace_id=c["workspace"] if c["workspace"] in titles else "loose",
                         managed=c["workspace"] in titles, active=bool(c.get("running")), capabilities={"terminal": False, "transcript": True, "model_switch": True, "model_label": True, "attachments": True, "rename": True, "archive": True})
                    for c in self.chats if not c["blank"]]
        return {"hosts": [{"id": "localhost", "name": "Robo", "kind": "local",
                           "panes": [dict(id="%1", session="real", window=1, command="codex", provider="codex", title="Codex", path="/tmp", number=7)],
                           "chat_sessions": sessions, "dsh_workspaces": self.workspaces,
                           "dsh_drafts": ["dsh:" + c["id"] for c in self.chats if c["blank"]],
                           "dsh_new": [dict(id="dsh:" + c["id"], workspace_id=c["workspace"]) for c in self.chats if c["blank"]]}]}

    def handle(self, request):
        """Return (status, body) for a management call, or None when the path is not one."""
        url = urlsplit(request.url)
        parts = [unquote(p) for p in url.path.split("/") if p][2:]
        method = request.method
        if not parts or parts[0] not in ("workspaces", "sessions") or method == "GET":
            return None
        if parts[0] == "sessions" and (len(parts) != 2 or method not in ("PATCH", "DELETE")):
            return None
        assert request.headers.get("x-tmuxweb-dsh") == "chat", "management calls must carry the Chat header"
        body = request.post_data_json if request.post_data else None
        self.calls.append((method, "/".join(parts), body, url.query))
        if parts == ["workspaces"]:
            if not body["path"].startswith("/srv/"):
                return 422, {"detail": "文件夹路径无效，或无法在 dsh 所在服务器上创建"}
            found = next((w for w in self.workspaces if w["path"] == body["path"]), None)
            if not found:
                found = dict(id="w%d" % (len(self.workspaces) + 1), title=body["path"].rsplit("/", 1)[1], path=body["path"])
                self.workspaces.append(found)
                return 201, {"workspace": found["id"], "created": True}
            return 201, {"workspace": found["id"], "created": False}
        if parts[0] == "workspaces":
            row = next(w for w in self.workspaces if w["id"] == parts[1])
            if len(parts) == 3:
                self.made += 1
                sid = "new%d" % self.made
                self.chats.append(dict(id=sid, title="新对话", workspace=row["id"], blank=True))
                return 201, {"session": sid, "pane": "dsh:" + sid}
            if method == "PATCH":
                row["title"] = body["title"]
                return 200, {"title": body["title"]}
            self.workspaces.remove(row)
            return 200, {"deleted": True}
        chat = next(c for c in self.chats if c["id"] == parts[1])
        if method == "PATCH":
            chat["title"] = body["title"]
            return 200, {"title": body["title"]}
        if chat.get("running") and parse_qs(url.query).get("stop") != ["1"]:
            return 423, {"detail": "这个对话还在运行"}
        self.chats.remove(chat)
        return 200, {"archived": True}


MODELS = {"provider": "dsh", "catalog_source": "provider", "presets": [], "groups": [
    {"provider": "apirouter", "models": ["deepseek-flash", "deepseek-v4-pro"]},
    {"provider": "deepseek-official", "models": ["deepseek-flash", "deepseek-v4-pro"]}]}


def check_progress_and_model(page, chosen):
    """What the chat is doing shows in the strip above the composer, its steps in the timeline."""
    feed = "frame=>live.onmessage({data:JSON.stringify(frame)})"
    page.evaluate(feed, {"type": "snapshot", "messages": [
        {"seq": 1, "role": "user", "text": "修一下 NEON 路径", "time": 1},
        {"seq": 2, "role": "activity", "text": "运行命令 再次运行动态参数名 JNI", "time": 2},
        {"seq": 3, "role": "activity", "text": "上一步返回了错误", "failed": True, "time": 3},
        {"seq": 4, "role": "activity", "text": "运行命令 打印 NEON 失败上下文 " + "很长的说明 " * 40, "time": 4}]})
    label, strip = page.locator("#agent-progress-label"), page.locator("#agent-progress")
    expect(label).to_have_text("idle")
    steps = page.locator("#transcript-messages .chat-activity")
    expect(steps).to_have_count(3)
    expect(steps.first).to_contain_text("运行命令 再次运行动态参数名 JNI")
    expect(page.locator("#transcript-messages .chat-activity.failed")).to_have_count(1)
    # A long step stays on one line inside the chat column.
    assert steps.last.evaluate("el=>{const t=el.querySelector('.chat-activity-text');return t.scrollWidth>t.clientWidth&&el.getBoundingClientRect().height<32&&el.getBoundingClientRect().right<=innerWidth}")
    page.evaluate(feed, {"type": "state", "running": True, "since": 1, "label": ""})
    expect(label).to_have_text("thinking")
    expect(strip).to_be_visible()
    expect(strip).to_have_class(__import__("re").compile("working"))
    page.evaluate(feed, {"type": "state", "running": True, "since": 1, "label": "运行命令 打印 NEON 失败上下文"})
    expect(label).to_have_text("运行命令 打印 NEON 失败上下文")
    page.evaluate(feed, {"type": "message", "message": {"seq": 5, "role": "assistant", "text": "修好了", "time": 5}})
    expect(label).to_have_text("运行命令 打印 NEON 失败上下文")
    page.evaluate(feed, {"type": "state", "running": False, "since": None, "label": ""})
    expect(label).to_have_text("idle")
    expect(strip).not_to_have_class(__import__("re").compile("working"))

    # The model menu lists the harness's catalog and records the choice through it.
    toggle = page.locator("#model-toggle")
    if page.viewport_size["width"] == 390: page.locator("#composer-plus").click()
    expect(toggle).to_be_visible()
    toggle.click()
    menu = page.locator("#model-menu")
    expect(menu.locator(".model-item.is-current")).to_have_text("deepseek-flash")
    expect(menu.get_by_text("自定义模型")).to_have_count(0)
    menu.locator('.model-group[data-provider="deepseek-official"] .model-group-head').click()
    menu.locator('.model-item[data-provider="deepseek-official"][data-model="deepseek-v4-pro"]').click()
    expect(page.locator("#model-current")).to_have_text("deepseek-official · deepseek-v4-pro")
    expect(page.locator("#toast")).to_contain_text("从下一步开始生效")
    assert chosen[-1] == ("deepseek-official", "deepseek-v4-pro"), chosen
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")


def main():
    with make_app() as client, sync_playwright() as pw:
        client.post("/login", data={"password": PASSWORD})
        browser = pw.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            page = browser.new_page(viewport={"width": width, "height": 840}, has_touch=width == 390)
            gateway, errors, chosen = Gateway(), [], [("apirouter", "deepseek-flash")]
            page.on("pageerror", lambda e: errors.append(str(e)))

            def route(r):
                path = urlsplit(r.request.url).path
                if path == "/" or path.startswith("/assets/"):
                    res = client.get(path)
                    return r.fulfill(body=res.content, status=res.status_code, content_type=res.headers["content-type"])
                if path == "/api/hosts":
                    return r.fulfill(json=gateway.hosts())
                if path == "/api/home/recent":
                    if r.request.method == "POST":
                        gateway.visits.insert(0, r.request.post_data_json["pane"])
                        return r.fulfill(status=202, json={"status": "recorded"})
                    seen = list(dict.fromkeys(gateway.visits))
                    return r.fulfill(json={"pinned": [], "recent": [
                        dict(pane=pane, label="", pinned=False, favorite=False, title="", visited_at=9 - i,
                             number=gateway.numbers.get(pane[4:])) for i, pane in enumerate(seen)]})
                if path.endswith("/models"):
                    return r.fulfill(json=dict(MODELS, current=chosen[-1][1], current_provider=chosen[-1][0]))
                if path.endswith("/model") and r.request.method == "POST":
                    assert r.request.headers.get("x-tmuxweb-dsh") == "chat"
                    body = r.request.post_data_json
                    chosen.append((body["provider"], body["model"]))
                    return r.fulfill(json=dict(MODELS, current=body["model"], current_provider=body["provider"]))
                if path.startswith("/api/dsh/"):
                    answer = gateway.handle(r.request)
                    if answer:
                        return r.fulfill(status=answer[0], json=answer[1])
                return r.fulfill(json={"items": [], "panes": [], "messages": [], "hosts": [], "prefs": {}})
            page.route("**/*", route)
            page.route_web_socket("**/*", lambda ws: None)
            page.add_init_script("""localStorage.setItem('tmux-tree-open','["localhost","dsh-groups:localhost","dsh-groups:localhost/w1"]');
                window.EventSource=class {
                  constructor(url){this.url=url;if(url.includes('/api/dsh/'))window.live=this;}
                  addEventListener(){} close(){this.closed=true;}
                }""")
            page.goto("http://testserver/?pane=dsh%3As1&mode=chat")
            page.wait_for_function("window.live?.url.endsWith('s1/events')")
            check_progress_and_model(page, chosen)
            tree = page.locator("#pane-list")
            # Like any agent: a number in the header, and the title renames the chat (in dsh itself).
            expect(page.locator("#selected-number")).to_have_text("#41")
            title = page.locator("#selected-title")
            expect(title).to_have_text("设计说明")
            title.click()
            expect(page.locator("#file-dialog")).to_be_visible()
            page.locator("#fd-input").fill("NEON 设计")
            page.locator("#fd-ok").click()
            expect(title).to_have_text("NEON 设计")
            assert gateway.calls[-1][:3] == ("PATCH", "sessions/s1", {"title": "NEON 设计"}), gateway.calls
            assert "dsh:s1" in gateway.visits, gateway.visits   # opening it was recorded for 最近

            def sidebar():
                # On a phone the list is a drawer, and opening a chat closes it.
                shown = "el=>{const r=el.getBoundingClientRect();return r.width>0&&r.right>1&&r.left<innerWidth-1}"
                page.wait_for_timeout(400 if width == 390 else 0)  # let a closing drawer finish sliding
                if not tree.evaluate(shown):
                    page.locator("#menu").click()
                    page.wait_for_function("()=>{const r=document.querySelector('#pane-list').getBoundingClientRect();return r.left>=0&&r.right<=innerWidth+1}")
            sidebar()

            def reveal(row):
                # A mouse shows a chat's buttons on hover; a touch screen shows them all the time.
                if width != 390:
                    row.hover()
                expect(row.locator(".dsh-tool").first).not_to_have_css("opacity", "0")
            root = tree.locator('details[data-tree="dsh-groups:localhost"]')
            group = lambda wid: root.locator(f'details[data-tree="dsh-groups:localhost/{wid}"]')
            # It is on the recent list, numbered in the tree, and found by name or by number.
            page.locator("#recent-view").click()
            recent = page.locator('#recent-block [data-recent="dsh:s1"]')
            expect(recent).to_be_visible()
            expect(recent).to_contain_text("#41")
            expect(recent).to_contain_text("NEON 设计")
            page.locator("#host-view").click()
            row = tree.locator('[data-pane="dsh:s1"]')
            expect(row.locator(".pane-num")).to_have_text("#41")
            assert row.evaluate("el=>el.scrollWidth<=el.clientWidth+1&&el.querySelector('.pane-num').getBoundingClientRect().width>10")
            search = page.locator("#pane-search")
            for query, found in (("neon", "dsh:s1"), ("#42", "dsh:s2"), ("旧对话", "dsh:old")):
                search.fill(query)
                expect(tree.locator(f'[data-pane="{found}"]')).to_be_visible()
                expect(tree.locator("button.pane[data-pane]")).to_have_count(1)
            search.fill("")
            expect(tree.locator('[data-pane="dsh:s2"]')).to_be_visible()
            dialog, field = page.locator("#file-dialog"), page.locator("#fd-input")
            confirm = page.locator("#fd-ok")

            # The harness's own list: an empty workspace is shown, and a loose chat has no buttons.
            expect(group("w2").locator(":scope > summary .tree-label")).to_have_text("empty")
            expect(group("w2").locator(":scope > summary .tree-count")).to_have_text("0")
            expect(root.locator(":scope > summary .tree-count")).to_have_text("3")
            group("loose").locator(":scope > summary").click()
            expect(group("loose").locator(".dsh-chat")).to_have_count(0)
            expect(group("loose").locator(":scope > summary .dsh-tool")).to_have_count(0)
            expect(group("loose").locator('[data-pane="dsh:old"]')).to_be_visible()
            # Every button is a real target and none pushes the row wider than the sidebar.
            assert root.evaluate("""el=>[...el.querySelectorAll('.dsh-tool')].every(b=>{
                const r=b.getBoundingClientRect(); return r.width>=20&&r.height>=20&&b.getAttribute('aria-label');})
                && el.scrollWidth<=el.clientWidth+1""")

            # Add a workspace: a refused path keeps the list, a good one appears opened.
            root.locator(":scope > summary [data-dsh-new-workspace]").click()
            expect(dialog).to_be_visible()
            expect(field).to_have_value("/srv/")
            field.fill("/etc/nope")
            confirm.click()
            expect(page.locator("#toast")).to_contain_text("文件夹路径无效")
            expect(root.locator(":scope > .tree-children > details")).to_have_count(3)
            root.locator(":scope > summary [data-dsh-new-workspace]").click()
            field.fill("/srv/beta")
            field.press("Enter")
            expect(group("w3").locator(":scope > summary .tree-label")).to_have_text("beta")
            assert group("w3").evaluate("el=>el.open")

            # New chat in it: opens in Chat at once and is listed under that workspace while open.
            group("w3").locator(":scope > summary [data-dsh-new-chat]").click()
            page.wait_for_function("window.live?.url.endsWith('new1/events')")
            sidebar()
            fresh = group("w3").locator('[data-pane="dsh:new1"]')
            expect(fresh).to_have_text("新对话")
            expect(fresh).to_have_class(__import__("re").compile("selected"))
            assert "dsh%3Anew1" in page.url or "dsh:new1" in page.url

            # Rename a chat and a workspace.
            row = group("w1").locator('.dsh-chat:has([data-pane="dsh:s1"])')
            reveal(row)
            row.locator("[data-dsh-rename-chat]").click()
            expect(field).to_have_value("NEON 设计")
            field.fill("改过的名字")
            confirm.click()
            expect(group("w1").locator('[data-pane="dsh:s1"] .dsh-name')).to_have_text("改过的名字")
            group("w1").locator(":scope > summary [data-dsh-rename-workspace]").click()
            field.fill("gamma")
            confirm.click()
            expect(group("w1").locator(":scope > summary .tree-label")).to_have_text("gamma")
            assert group("w1").evaluate("el=>el.open"), "renaming must not fold the workspace"

            # Archive: cancel keeps it; a running chat asks again before it is stopped.
            row = group("w1").locator('.dsh-chat:has([data-pane="dsh:s2"])')
            reveal(row)
            row.locator("[data-dsh-archive-chat]").click()
            expect(page.locator("#fd-msg")).to_contain_text("记录保留")
            dialog.locator('[data-fd="cancel"]').click()
            expect(group("w1").locator('[data-pane="dsh:s2"]')).to_be_visible()
            before = len(gateway.calls)
            reveal(row)
            row.locator("[data-dsh-archive-chat]").click()
            confirm.click()
            expect(page.locator("#fd-title")).to_have_text("对话还在运行")
            confirm.click()
            expect(group("w1").locator('[data-pane="dsh:s2"]')).to_have_count(0)
            assert [c[3] for c in gateway.calls[before:]] == ["", "stop=1"], gateway.calls[before:]

            # Remove a workspace: the dialog says what is kept, and its chat moves to the loose group.
            group("w1").locator(":scope > summary [data-dsh-remove-workspace]").click()
            expect(page.locator("#fd-msg")).to_contain_text("文件夹、文件和对话记录都会保留")
            expect(page.locator("#fd-msg")).to_contain_text("1 个对话")
            confirm.click()
            expect(group("w1")).to_have_count(0)
            expect(group("loose").locator('[data-pane="dsh:s1"]')).to_be_visible()

            assert not errors, errors
            assert [c[:2] for c in gateway.calls] == [("PATCH", "sessions/s1"),   # the header title rename
                ("POST", "workspaces"), ("POST", "workspaces"), ("POST", "workspaces/w3/sessions"),
                ("PATCH", "sessions/s1"), ("PATCH", "workspaces/w1"), ("DELETE", "sessions/s2"),
                ("DELETE", "sessions/s2"), ("DELETE", "workspaces/w1")], gateway.calls
            page.close()
            print(f"{width}px pass", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
