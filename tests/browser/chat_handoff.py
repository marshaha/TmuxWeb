"""Exercise the Chat handoff entry point at every supported test width."""
from pathlib import Path
from unittest.mock import patch
import sys
import re
import time
from urllib.parse import urlsplit, parse_qs

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_chat_handoff import Fixture, message
from tests.test_federation import federation_app, memory_stores


def create_flow(browser, behavior):
    """Real create-new-target flow against the isolated fixture.

    Source %4 (path /work/source) is deliberately not the
    first pane: %5 (path /work/unrelated) is. Creation must
    default to the source host/path, adopt only the exact
    created pane %7, and never auto-send.
    """
    owner = Fixture()
    owner.panes.append(dict(owner.panes[0], id="%6", pane_id="%6", pane_pid="12006",
                            command="kimi", provider="kimi", session="worker",
                            bot_chat="test/chat"))
    owner.records["%6"] = owner.records["%5"][:]
    paths = {"%4": "/work/source", "%5": "/work/unrelated", "%6": "/work/worker"}
    for pane in owner.panes:
        pane["path"] = paths[pane["id"]]
    owner.panes = [owner.panes[1], owner.panes[0], owner.panes[2]]
    client = TestClient(federation_app(owner, *memory_stores()))
    client.post("/login", data={"password": "unit-test-admin-password"})
    page = browser.new_page(viewport={"width": 1024, "height": 840})
    writes, sessions = [], []
    state = {"created": False, "refreshes": 0}

    def add_created():
        if any(p["id"] == "%7" for p in owner.panes):
            return
        pane = dict(owner.panes[1], id="%7", pane_id="%7", pane_pid="12007",
                    provider="claude", command="claude", session="late-provider",
                    target="late-provider:0.0", title="late", path="/work/source")
        pane.pop("bot_chat", None)
        owner.panes.append(pane)
        owner.records["%7"] = [message(7, "新目标记录")]

    def route(req):
        url = urlsplit(req.request.url)
        method = req.request.method
        if method == "POST":
            writes.append(url.path)
        if url.path == "/api/search/pane-content":
            batch = req.request.post_data_json
            return req.fulfill(json={"results": [{"pane": row["pane"]} for row in batch]})
        if url.path == "/api/hosts/localhost/agents":
            return req.fulfill(json={"agents": [{"name": "codex", "label": "Codex"},
                                                {"name": "hermes", "label": "Hermes"}]})
        if method == "POST" and url.path == "/api/sessions":
            body = req.request.post_data_json
            sessions.append(body)
            state["created"] = True
            if behavior == "ordinary":
                return req.fulfill(json={"session": {"session": body["name"]}, "panes": [{
                    "id": "%8", "pane_id": "%8", "pane_pid": "12008", "number": 8,
                    "target": body["name"] + ":0.0", "session": body["name"],
                    "window": "0", "window_name": "shell", "index": "0",
                    "command": "zsh", "title": "shell", "path": "/work/source",
                    "active": True, "host_id": "localhost",
                    "capabilities": {"terminal": True}}]})
            if behavior == "successful":
                add_created()
                return req.fulfill(json={"session": {"session": "late-provider"}, "panes": [{
                    "id": "%7", "pane_id": "%7", "pane_pid": "12007", "number": 7,
                    "target": "late-provider:0.0", "session": "late-provider",
                    "window": "0", "window_name": "claude", "index": "0",
                    "command": "claude", "provider": "claude", "title": "late",
                    "path": "/work/source", "active": True, "host_id": "localhost",
                    "capabilities": {"terminal": True, "transcript": True,
                                     "handoff_source": True, "handoff_target": True}}]})
            # delayed / absent / manual / reopen: created, but
            # no pane reported and the first inventory refresh
            # is unchanged (the #413 wrong-target fixture).
            return req.fulfill(json={"session": {"session": "late-provider"}, "panes": []})
        if url.path == "/api/hosts" and state["created"] and \
                parse_qs(url.query).get("refresh") == ["1"]:
            state["refreshes"] += 1
            if behavior in ("delayed", "manual", "reopen") and state["refreshes"] >= 2:
                if behavior in ("manual", "reopen"):
                    time.sleep(1.5)  # late completion window
                add_created()
        if url.path in ("/", "/api/hosts", "/api/chat/handoff", "/api/chat/handoff/options") \
                or url.path.startswith("/assets/") \
                or url.path.endswith(("/transcript", "/models", "/input")):
            response = client.request(method, url.path, params=url.query,
                                      json=req.request.post_data_json if method == "POST" else None)
            return req.fulfill(status=response.status_code, body=response.content,
                               content_type=response.headers["content-type"])
        return req.fulfill(json={"panes": [], "items": [], "messages": [], "prefs": {}})

    page.route("**/*", route)
    page.route_web_socket("**/*", lambda _: None)
    page.goto("http://tmuxweb.test/?pane=%254", wait_until="domcontentloaded")
    page.wait_for_function("document.querySelector('#handoff-open').disabled===false")
    if behavior == "ordinary":
        page.locator("[data-new-session]").first.click()
        expect(page.locator("#session-dialog")).to_be_visible()
        page.locator("#session-name").fill("shell-one")
        page.locator("#session-path").fill("")
        expect(page.locator("#session-agent")).to_have_value("")
        page.locator("#session-create").click()
        expect(page.locator("#session-dialog")).not_to_be_visible()
        assert sessions and sessions[0]["agent"] == "", sessions
        assert not owner.sent
        page.close()
        client.close()
        print("create-flow ordinary-shell pass", flush=True)
        return
    page.locator("#handoff-open").click()
    panel = page.locator("#handoff-dialog")
    expect(panel).to_be_visible()
    page.locator("#handoff-mode").select_option("quick")
    page.locator("#handoff-request").fill("检查波形")
    expect(page.locator("#handoff-target")).to_have_value("%5")
    expect(page.locator("#handoff-review")).to_be_enabled()
    page.locator("#handoff-create-target").click()
    expect(page.locator("#session-dialog")).to_be_visible()
    # Source host/path, not the first unrelated pane's path.
    expect(page.locator("#session-path")).to_have_value("/work/source")
    expect(page.locator("#handoff-review")).to_be_disabled()
    if behavior == "cancelled":
        page.locator("#session-cancel").click()
        expect(page.locator("#session-dialog")).not_to_be_visible()
        expect(panel).to_be_visible()
        expect(page.locator("#handoff-target")).to_have_value("%5")
        expect(page.locator("#handoff-request")).to_have_value("检查波形")
        expect(page.locator("#handoff-review")).to_be_enabled()
        assert "/api/sessions" not in writes and "/api/chat/handoff" not in writes
        assert not owner.sent
        page.close()
        client.close()
        print("create-flow cancelled pass", flush=True)
        return
    page.locator("#session-name").fill("late-provider")
    if behavior == "successful":
        # Handoff path rejects a plain shell, sends nothing.
        page.locator("#session-create").click()
        expect(page.locator("#session-status")).to_contain_text("纯 shell")
        expect(page.locator("#session-dialog")).to_be_visible()
        assert "/api/sessions" not in writes
    page.locator("#session-agent").select_option("codex")
    page.locator("#session-create").click()
    expect(page.locator("#session-dialog")).not_to_be_visible()
    if behavior == "successful":
        expect(page.locator("#handoff-target")).to_have_value("%7")
        expect(page.locator("#handoff-status")).to_contain_text("已新建目标会话")
        expect(page.locator("#handoff-request")).to_have_value("检查波形")
        expect(page.locator("#handoff-review")).to_be_enabled()
        assert sessions[0]["agent"] == "codex" and sessions[0]["path"] == "/work/source"
        assert writes.count("/api/chat/handoff") == 0 and not owner.sent
        page.locator("#handoff-review").click()
        expect(page.locator("#handoff-preview")).to_contain_text("编译通过")
        expect(page.locator("#handoff-confirm")).to_be_visible()
        assert writes.count("/api/chat/handoff") == 1 and not owner.sent
    elif behavior == "delayed":
        expect(page.locator("#handoff-target")).to_have_value("%7", timeout=10000)
        expect(page.locator("#handoff-request")).to_have_value("检查波形")
        expect(page.locator("#handoff-review")).to_be_enabled()
        assert writes.count("/api/chat/handoff") == 0 and not owner.sent
    elif behavior == "manual":
        # Explicit pick during delayed polling wins; the
        # late completion must not override it.
        page.locator("#handoff-target").select_option("%6")
        expect(page.locator("#handoff-review")).to_be_enabled()
        page.wait_for_timeout(3500)
        expect(page.locator("#handoff-target")).to_have_value("%6")
        expect(page.locator("#handoff-request")).to_have_value("检查波形")
        assert writes.count("/api/chat/handoff") == 0 and not owner.sent
    elif behavior == "reopen":
        page.keyboard.press("Escape")
        expect(panel).not_to_be_visible()
        page.locator("#handoff-open").click()
        expect(panel).to_be_visible()
        page.locator("#handoff-mode").select_option("quick")
        page.locator("#handoff-request").fill("新的请求")
        page.wait_for_timeout(3500)
        expect(page.locator("#handoff-request")).to_have_value("新的请求")
        expect(page.locator("#handoff-target")).to_have_value("%5")
        assert "已新建目标会话" not in page.locator("#handoff-status").text_content()
        assert writes.count("/api/chat/handoff") == 0 and not owner.sent
    elif behavior == "absent":
        expect(page.locator("#handoff-status")).to_contain_text("预览已禁用", timeout=15000)
        # Never the unrelated %5: selection cleared, gated.
        expect(page.locator("#handoff-target")).to_have_value("")
        expect(page.locator("#handoff-review")).to_be_disabled()
        expect(page.locator("#handoff-request")).to_have_value("检查波形")
        assert writes.count("/api/chat/handoff") == 0 and not owner.sent
        # Compressor eligibility recalculates with no target,
        # then again after an explicit pick.
        page.locator("#handoff-mode").select_option("harness")
        options = page.locator("#handoff-compressor option").evaluate_all(
            "rows=>rows.map(r=>r.value)")
        assert "%5" in options and "%6" in options, options
        page.locator("#handoff-target").select_option("%5")
        page.wait_for_function(
            "[...document.querySelectorAll('#handoff-compressor option')]"
            ".every(o=>o.value!=='%5')")
        page.locator("#handoff-consent").check()
        expect(page.locator("#handoff-review")).to_be_enabled()
        assert writes.count("/api/chat/handoff") == 0 and not owner.sent
    page.close()
    client.close()
    print(f"create-flow {behavior} pass", flush=True)


def main():
    owner = Fixture()
    owner.panes.append(dict(owner.panes[0],id="%6",pane_id="%6",pane_pid="12006",
                             command="kimi",provider="kimi",session="worker",bot_chat="test/chat"))
    owner.records["%6"]=owner.records["%5"][:]
    client = TestClient(federation_app(owner,*memory_stores()))
    client.post("/login",data={"password":"unit-test-admin-password"})
    with sync_playwright() as playwright, \
            patch("plugins.translate.provider.default_route",return_value={"key":"fake"}), \
            patch("plugins.translate.provider.call",return_value="## 状态\n已完成"), \
            patch("relay.ask",return_value={"reply":"## 进度\n待验证","elapsed":1}):
        browser = playwright.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":840}, has_touch=width==390)
            writes, searches = [], []
            def route(req):
                url = urlsplit(req.request.url)
                method = req.request.method
                if method=="POST":
                    writes.append(url.path)
                if url.path=="/api/sessions":
                    name=req.request.post_data_json["name"]
                    panes=[] if name=="delayed" else [dict(owner.panes[0],
                        id="%77",pane_id="%77",host_id="localhost",pane_pid="1077",session=name)]
                    return req.fulfill(json={"panes":panes,"session":{"session":name}})
                if url.path=="/api/search/pane-content":
                    batch=req.request.post_data_json
                    searches.append(batch)
                    hits=[]
                    for row in batch:
                        hit={"pane":row["pane"]}
                        if url.query:
                            hit["next"]="local"
                        elif row["terms"]==["mcphub"] and row["pane"] in ("%5","%6"):
                            hit.update(snippet="MCPHub <img>",source="chat",routes=["local"])
                        hits.append(hit)
                    return req.fulfill(json={"results":hits})
                if url.path=="/api/hosts/localhost/agents":
                    return req.fulfill(json={"agents":[{"name":"codex","path":"/mock/codex"}],"bots":[{"id":"test","name":"测试机器人","agent":"kimi"}]})
                if url.path in ("/","/api/hosts","/api/chat/handoff","/api/chat/handoff/options") or url.path.startswith("/assets/") or url.path.endswith(("/transcript","/models","/input")):
                    response=client.request(method,url.path,params=url.query,
                        json=req.request.post_data_json if method=="POST" else None)
                    return req.fulfill(status=response.status_code,body=response.content,content_type=response.headers["content-type"])
                return req.fulfill(json={"panes":[],"items":[],"messages":[],"prefs":{}})
            page.route("**/*",route)
            page.route_web_socket("**/*",lambda _:None)
            page.goto("http://tmuxweb.test/?pane=%254",wait_until="domcontentloaded")
            # The identical query must find the same *eligible* panes through both controls.
            page.wait_for_function("document.querySelector('#handoff-open').disabled===false")
            page.evaluate("""() => {
                TmuxPaneCache.saveTranscript('%5',{panePid:'12001',messages:[{text:'会话记录'}]});
                const q=document.querySelector('#pane-search');
                q.value='hermes mcphub'; q.dispatchEvent(new Event('input'));
            }""")
            expect(page.locator("#pane-search-progress")).to_contain_text("搜索完成")
            sidebar=page.locator("#sidebar button.pane").evaluate_all("rows=>rows.map(r=>r.dataset.pane)")
            assert sidebar==["%5"],sidebar
            searches.clear()
            assert page.locator("#share-button + #handoff-open").count()==1
            handoff=page.locator("#handoff-open")
            expect(handoff.locator("svg.ico use")).to_have_attribute("href","#i-handoff")
            assert handoff.evaluate("""el=>{
              const box=el.querySelector('svg').getBoundingClientRect();
              const share=document.querySelector('#share-button svg').getBoundingClientRect();
              return box.width===share.width && box.height===share.height && box.width>0 &&
                el.scrollWidth<=el.clientWidth+1 && document.querySelector('#i-handoff g').getAttribute('stroke')==='currentColor';
            }""")
            handoff.click()
            panel=page.locator("#handoff-dialog")
            expect(panel).to_be_visible()
            mode=page.locator("#handoff-mode")
            expect(mode).to_have_value("smart")
            expect(page.locator("#handoff-provider")).to_have_value("APIRouter · DeepSeek Flash")
            dest=page.locator("#handoff-target-search")
            dest.fill("hermes mcphub")
            expect(page.locator("#handoff-target")).to_have_value(sidebar[0])
            assert page.locator("#handoff-target option").count()==1
            assert page.locator("#pane-search").input_value()=="hermes mcphub"
            assert searches and page.locator("#handoff-target-row .handoff-search-progress").text_content()=="搜索完成"
            assert not any(r["pane"]=="%4" for batch in searches for r in batch)
            searches.clear()
            dest.fill("hermes 會話記錄")
            expect(page.locator("#handoff-target")).to_have_value("%5")
            dest.fill("no-match")
            expect(page.locator("#handoff-target")).to_have_value("")
            dest.fill("hermes")
            expect(page.locator("#handoff-target")).to_have_value("%5")
            page.locator("#handoff-request").fill("检查波形")
            mode.select_option("smart")
            expect(page.locator("#handoff-consent")).to_be_visible()
            expect(page.locator("#handoff-review")).to_be_disabled()
            page.locator("#handoff-consent").check()
            expect(page.locator("#handoff-review")).to_be_enabled()
            assert panel.evaluate("""e=>[e,...e.querySelectorAll('button,select,label,textarea,p')].every(n=>
                n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth+1)""")
            page.locator("#handoff-review").click()
            expect(page.locator("#handoff-preview")).to_contain_text("已完成")
            with page.expect_download() as download:
                page.locator("#handoff-download").click()
            assert download.value.suggested_filename=="handover.md"
            text=download.value.path().read_text()
            assert "# handover.md" in text and "已完成" in text and "检查波形" in text
            mode.select_option("harness")
            worker=page.locator("#handoff-compressor-search")
            worker.fill("hermes")
            expect(page.locator("#handoff-compressor")).to_have_value("")
            searches.clear()
            worker.fill("kimi mcphub")
            expect(page.locator("#handoff-compressor")).to_have_value("%6")
            assert searches and all(r["pane"]=="%6" for batch in searches for r in batch)
            worker.fill("kimi 測試")
            expect(page.locator("#handoff-compressor")).to_have_value("%6")
            page.locator("#handoff-consent").check()
            page.locator("#handoff-review").click()
            expect(page.locator("#handoff-preview")).to_contain_text("待验证")
            assert panel.evaluate("""e=>[e,...e.querySelectorAll('button,select,label,textarea,p')].every(n=>
                n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth+1)""")
            if width==390:
                dest.fill("")
                page.locator("#handoff-target").select_option("%6")
                expect(page.locator("#handoff-compressor")).to_have_value("")
                expect(page.locator("#handoff-confirm")).to_be_hidden()
                expect(page.locator("#handoff-consent")).not_to_be_checked()
                page.locator("#handoff-target").select_option("%5")
            mode.select_option("quick")
            expect(page.locator("#handoff-consent")).not_to_be_checked()
            page.locator("#handoff-review").click()
            expect(page.locator("#handoff-preview")).to_contain_text("编译通过")
            expect(page.locator("#handoff-confirm")).to_have_text("打开目标草稿")
            assert panel.evaluate("""e=>[e,...e.querySelectorAll('button,select,label,textarea,pre,p')].every(n=>
                n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth+1)""")
            page.keyboard.press("Escape")
            expect(panel).not_to_be_visible()
            assert page.locator("#share-button + #handoff-open").count()==1
            page.locator("#handoff-open").click()
            mode.select_option("quick")
            page.locator("#handoff-request").fill("保留请求")
            page.locator("#handoff-create-target").click()
            page.keyboard.press("Escape")
            expect(page.locator("#session-dialog")).not_to_be_visible()
            expect(panel).to_be_visible()
            for name in ("delayed","created"):
                page.locator("#handoff-create-target").click()
                page.locator("#session-name").fill(name)
                page.locator("#session-agent").select_option("codex")
                page.locator("#session-create").click()
                expect(page.locator("#session-dialog")).not_to_be_visible()
                expect(page.locator("#handoff-request")).to_have_value("保留请求")
                if name=="delayed":
                    expect(page.locator("#handoff-status")).to_contain_text("尚未",timeout=15000)
                    expect(page.locator("#handoff-target")).to_have_value("")
                    expect(page.locator("#handoff-review")).to_be_disabled()
                else:
                    expect(page.locator("#handoff-target")).to_have_value("%77")
                    expect(page.locator("#handoff-review")).to_be_enabled()
            assert writes.count("/api/sessions")==2 and writes.count("/api/chat/handoff")==3
            mode.select_option("demand")
            page.locator("#handoff-target").select_option("%5")
            page.locator("#handoff-request").fill("检查复位")
            page.locator("#handoff-review").click()
            expect(page.locator("#handoff-status")).to_contain_text("可回查")
            page.locator("#handoff-confirm").click()
            expect(panel).not_to_be_visible()
            expect(page.locator("#input")).to_have_value(re.compile(r"检查复位$"))
            assert writes.count("/api/chat/handoff")==5 and not owner.sent
            if width==390:
                try:
                    with page.expect_response(lambda res: res.url.endswith("/input"), timeout=6000) as posted:
                        page.locator("#send").click()
                except Exception as exc:
                    raise AssertionError((writes,page.locator("#send-state").text_content())) from exc
                assert posted.value.status==200 and len(owner.sent)==1 and owner.sent[0][0]=="%5"
            page.close()
            print(f"{width}px pass",flush=True)
        for behavior in ("successful", "delayed", "absent", "cancelled",
                         "manual", "reopen", "ordinary"):
            create_flow(browser, behavior)
        browser.close()
    client.close()


if __name__=="__main__":
    main()
