"""Exercise the Chat handoff entry point at every supported test width."""
from pathlib import Path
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
    client = TestClient(federation_app(owner,*memory_stores()))
    client.post("/login",data={"password":"unit-test-admin-password"})
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":840}, has_touch=width==390)
            writes = []
            def route(req):
                url = urlsplit(req.request.url)
                method = req.request.method
                if method=="POST":
                    writes.append(url.path)
                if url.path=="/api/chat/handoff/options":
                    return req.fulfill(json={"models":[{"id":"Test","host":"example.invalid","model":"small"}],"grants":[]})
                if url.path in ("/","/api/hosts","/api/chat/handoff") or url.path.startswith("/assets/") or url.path.endswith(("/transcript","/models","/input")):
                    response=client.request(method,url.path,params=url.query,
                        json=req.request.post_data_json if method=="POST" else None)
                    return req.fulfill(status=response.status_code,body=response.content,content_type=response.headers["content-type"])
                return req.fulfill(json={"panes":[],"items":[],"messages":[],"prefs":{}})
            page.route("**/*",route)
            page.route_web_socket("**/*",lambda _:None)
            page.goto("http://tmuxweb.test/?pane=%254",wait_until="domcontentloaded")
            page.locator("#model-toggle").click()
            page.locator("#handoff-open").click()
            panel=page.locator("#handoff-dialog")
            expect(panel).to_be_visible()
            mode=page.locator("#handoff-mode")
            expect(mode).to_have_value("demand")
            page.locator("#handoff-request").fill("检查波形")
            mode.select_option("smart")
            expect(page.locator("#handoff-consent")).to_be_visible()
            expect(page.locator("#handoff-review")).to_be_disabled()
            page.locator("#handoff-consent").check()
            expect(page.locator("#handoff-review")).to_be_enabled()
            assert panel.evaluate("""e=>[e,...e.querySelectorAll('button,select,label,textarea,p')].every(n=>
                n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth+1)""")
            mode.select_option("quick")
            expect(page.locator("#handoff-consent")).not_to_be_checked()
            page.locator("#handoff-review").click()
            expect(page.locator("#handoff-preview")).to_contain_text("编译通过")
            expect(page.locator("#handoff-confirm")).to_have_text("打开目标草稿")
            assert panel.evaluate("""e=>[e,...e.querySelectorAll('button,select,label,textarea,pre,p')].every(n=>
                n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth+1)""")
            page.keyboard.press("Escape")
            expect(panel).not_to_be_visible()
            page.locator("#model-toggle").click()
            page.locator("#handoff-open").click()
            page.locator("#handoff-request").fill("检查复位")
            page.locator("#handoff-review").click()
            expect(page.locator("#handoff-status")).to_contain_text("可回查")
            page.locator("#handoff-confirm").click()
            expect(panel).not_to_be_visible()
            expect(page.locator("#input")).to_have_value(re.compile(r"检查复位$"))
            assert writes.count("/api/chat/handoff")==3 and not owner.sent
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
