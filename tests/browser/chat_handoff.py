"""Exercise the Chat handoff entry point at every supported test width."""
from pathlib import Path
from unittest.mock import patch
import sys
import re
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_chat_handoff import Fixture
from tests.test_federation import federation_app, memory_stores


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
                    expect(page.locator("#handoff-status")).to_contain_text("尚未")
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
        browser.close()
    client.close()


if __name__=="__main__":
    main()
