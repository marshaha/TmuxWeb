"""Console plugin tests with simulated model, fake panes and intercepted sends."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_chat_handoff import Fixture, message
from tests.test_federation import federation_app, memory_stores


def main():
    owner = Fixture()
    owner.records["%4"] = [message(0,"Old reply","assistant"), message(1,"编译"), message(2,"Build passed.","assistant")]
    client = TestClient(federation_app(owner, *memory_stores()))
    client.post("/login", data={"password":"unit-test-admin-password"})
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":840}, has_touch=width==390)
            page.set_default_timeout(5000)
            page.on("pageerror", lambda exc: print(str(exc)[:180], flush=True))
            calls, writes, held = [], [], []

            def route(req):
                url = urlsplit(req.request.url)
                method = req.request.method
                if url.path == "/api/plugins":
                    return req.fulfill(json={"plugins":[{"name":"translate","enabled":True,"display_name":"智能翻译"}]})
                if url.path == "/api/translate/options":
                    return req.fulfill(json={"custom":False,"ready":True,"model":"deepseek-flash","revision":"initial"})
                if url.path == "/api/translate/models":
                    return req.fulfill(json={"models":["deepseek-flash","another"]})
                if url.path == "/api/translate":
                    data = req.request.post_data_json
                    calls.append(data)
                    if data["text"] == "等一下":
                        held.append(req)
                        return
                    if data["text"] == "测试失败":
                        return req.fulfill(status=502,json={"detail":"翻译失败"})
                    return req.fulfill(json={"text":"编译通过 <b>文本</b>" if data["target"]=="zh" else "Please test."})
                if method=="POST" and url.path.endswith(("/input","/queue")):
                    writes.append(req.request.post_data_json)
                    return req.fulfill(json={"submitted":True,"pending":1})
                if url.path in ("/","/api/hosts") or url.path.startswith("/assets/") or url.path.endswith(("/transcript","/models")):
                    response = client.request(method,url.path,params=url.query)
                    if url.path.endswith("/transcript") and writes:
                        return req.fulfill(json={**response.json(),"waiting":True})
                    return req.fulfill(status=response.status_code,body=response.content,content_type=response.headers["content-type"])
                return req.fulfill(json={"panes":[],"items":[],"messages":[],"prefs":{}})

            page.route("**/*", route)
            page.route_web_socket("**/*", lambda _:None)
            page.goto("http://tmuxweb.test/?pane=%254", wait_until="domcontentloaded")
            btn = page.locator('[data-translate="2"]')
            expect(btn).to_be_visible()
            assert not calls
            btn.click()
            expect(page.locator(".chat-translation")).to_have_text("编译通过 <b>文本</b>")
            assert page.locator(".chat-translation b").count()==0
            btn.click()
            expect(page.locator(".chat-translation")).to_be_hidden()
            btn.click()
            assert len(calls)==1
            assert btn.evaluate("""b=>b.previousElementSibling.hasAttribute('data-msg-copy') &&
                b.scrollWidth<=b.clientWidth+1 && b.getBoundingClientRect().right<=innerWidth+1""")
            page.evaluate("window.TmuxSettings.open()")
            page.locator("#ts-plugin-toggle").click()
            panel = page.locator('.tr-options')
            expect(panel).to_be_visible()
            panel.locator('[name=route]').select_option("custom")
            expect(panel.locator('[name=translation-key]')).to_be_visible()
            panel.locator('[name=route]').select_option("default")
            panel.locator('[data-models]').click()
            panel.locator('[name=choices]').select_option("another")
            expect(panel.locator('[name=translation-model]')).to_have_value("another")
            panel.locator('[name=translation-model]').fill("deepseek-flash")
            panel.locator('[name=view]').select_option("only")
            panel.locator('[name=tone]').select_option("technical")
            for name in ("outgoing","incoming"):
                panel.locator(f'[name={name}]').check()
            assert panel.evaluate("""p=>[p,...p.querySelectorAll('label,input,button,select')].every(n=>
                n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth+1)""")
            panel.locator('[data-save]').click()
            expect(panel.locator('[role=status]')).to_have_text("已保存")
            page.keyboard.press("Escape")
            expect(page.locator('.translation-only')).to_be_visible()
            assert [c["text"] for c in calls]==["Build passed."]*2
            btn.click()
            expect(page.locator('.translation-only')).to_have_count(0)
            field = page.locator("#input")
            field.fill("测试失败")
            page.locator("#send").click()
            expect(page.locator("#send-state")).to_contain_text("草稿已保留")
            expect(field).to_have_value("测试失败")
            field.fill("等一下")
            page.evaluate("document.querySelector('#send').click();document.querySelector('#send').click()")
            for _ in range(25):
                if held:
                    break
                page.wait_for_timeout(50)
            assert len(held)==1
            field.fill("修改后的草稿")
            held[0].fulfill(json={"text":"Do not send"})
            expect(page.locator("#send-state")).to_contain_text("未发送")
            assert not writes
            field.fill("请测试")
            page.locator("#send").click()
            expect(field).to_have_value("")
            for _ in range(25):
                if writes:
                    break
                page.wait_for_timeout(50)
            assert len(writes)==1 and writes[0]["text"]=="Please test." and writes[0]["submit"]
            assert calls[-1]=={"target":"en","tone":"technical","text":"请测试","revision":"initial"}
            if width == 1440:
                field.fill("排队测试")
                page.locator("#send").click()
                expect(field).to_have_value("")
                assert writes[-1]=={"text":"Please test.","mode":"queue","submit":True}
                count = len(calls)
                field.fill("/help")
                page.locator("#send").click()
                expect(field).to_have_value("")
                assert len(calls)==count and writes[-1]["text"]=="/help"
            assert not owner.sent
            page.close()
            print(f"{width}px pass",flush=True)
        browser.close()


if __name__=="__main__":
    main()
