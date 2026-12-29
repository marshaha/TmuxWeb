"""Exercise public translation controls with mocked providers and intercepted sends."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_plugins import make_app, PASSWORD
from plugins.translate import provider, free
from tests.test_chat_handoff import Fixture, message
from tests.test_federation import federation_app, memory_stores


def main():
    owner = Fixture()
    owner.records["%4"] = [message(0,"API 已经恢复","assistant"), message(1,"编译"), message(2,"Build passed.","assistant")]
    owner.panes[-1]["bot_chat"]="lingua/chat"
    client = TestClient(federation_app(owner, *memory_stores()))
    client.post("/login", data={"password":"unit-test-admin-password"})
    with sync_playwright() as playwright, TemporaryDirectory() as folder, \
            patch.object(provider,"directory",return_value=Path(folder)), \
            patch.dict(os.environ,TMUXWEB_TRANSLATE_KEY="",DEEPSEEK_API_KEY=""), patch("tests.test_plugins.FakeTmux",return_value=owner), \
            patch.object(free,"translate",side_effect=lambda name,masked,target: "构建通过。" if target=="zh" else "Please test.") as mt, patch.object(provider, "call", side_effect=AssertionError("unexpected model request")), \
            make_app(plugins="translate") as plugin:
        plugin.post("/login",data={"password":PASSWORD})
        browser = playwright.chromium.launch()
        assets={}
        for index,width in enumerate((390,1440,1180,1024,900,834,768)):
            page = browser.new_page(viewport={"width":width,"height":840}, has_touch=width==390)
            page.set_default_timeout(18000)
            expect.set_options(timeout=16000)
            page.on("pageerror", lambda exc: print(str(exc)[:180], flush=True))
            writes = []
            (Path(folder)/"translate.json").unlink(missing_ok=True)
            long_model="provider/"+"complex-name-"*8
            headers={"X-Tmuxweb-Translate":"chat"}
            path="/api/translate/preferences"
            def route(req):
                url = urlsplit(req.request.url)
                method = req.request.method
                if url.path == "/api/plugins":
                    return req.fulfill(json={"plugins":[{"name":"translate","enabled":True,"display_name":"智能翻译"}]})
                if url.path in (path,"/api/translate/probe","/api/translate/options","/api/translate/settings"):
                    result=plugin.request(method,url.path,params=url.query,headers=headers,content=req.request.post_data)
                    return req.fulfill(status=result.status_code,json=result.json())
                if url.path == "/api/hosts/localhost/agents":
                    return req.fulfill(json={"bots":[{"id":"lingua","name":"测试译员","agent":"hermes"}]})
                if url.path == "/api/translate/models":
                    return req.fulfill(json={"models":["deepseek-flash","another", long_model]})
                if url.path == "/api/translate":
                    data = req.request.post_data_json
                    result=plugin.post("/api/translate",headers=headers,json=data)
                    return req.fulfill(status=result.status_code,json=result.json())
                if method=="POST" and url.path.endswith(("/input","/queue")):
                    writes.append(req.request.post_data_json)
                    return req.fulfill(json={"submitted":True,"pending":1})
                if url.path in ("/","/api/hosts") or url.path.startswith("/assets/") or url.path.endswith(("/transcript","/models")):
                    if url.path.startswith("/assets/") and url.path in assets:
                        response=assets[url.path]
                    else:
                        response = client.request(method,url.path,params=url.query)
                        if url.path.startswith("/assets/"): assets[url.path]=response
                    if url.path.endswith("/transcript") and writes and "254" in url.path:
                        data=owner.transcript("%4")
                        data["messages"].append(message(6,writes[0]["text"]))
                        return req.fulfill(json={**data,"waiting":True})
                    return req.fulfill(status=response.status_code,body=response.content,content_type=response.headers["content-type"])
                return req.fulfill(json={"panes":[],"items":[],"messages":[],"prefs":{}})

            page.route("**/*", route)
            page.route_web_socket("**/*", lambda _:None)
            page.goto("http://tmuxweb.test/?pane=%254", wait_until="domcontentloaded")
            btn=page.locator('[data-translate="2"]')
            expect(btn).to_be_visible()
            page.evaluate("window.TmuxSettings.open()")
            page.locator("#ts-plugin-toggle").click()
            page.locator('[data-configure=translate]').click()
            panel=page.locator('.tr-options')
            expect(panel).to_be_visible()
            choice=panel.locator('[name=engine]')
            summary=panel.locator('[data-summary]')
            picker=panel.locator('[name=free-provider]')
            toggle=panel.locator('[name=allow-free]')
            expect(toggle).not_to_be_checked()
            expect(picker).to_be_hidden()
            expect(summary).to_contain_text("未配置")
            toggle.check()
            expect(picker).to_be_visible()
            # Cycle providers to respect the real per-provider cooldown.
            options = ('microsoft','google','google2','yandexfree','deeplfree')
            name = options[index % len(options)]
            picker.select_option(name)
            label = picker.locator('option:checked').inner_text()
            expect(panel.locator('#tr-privacy')).to_contain_text(label)
            probe=panel.locator('[data-probe]')
            probe.tap() if width==390 else probe.click()
            expect(panel.locator('[data-probe-state]')).to_contain_text('可用')
            assert mt.call_args.args==(name,'Hello world','zh')
            picker.select_option('google2' if name!='google2' else 'microsoft')
            expect(panel.locator('[data-probe-state]')).to_have_text('未测试')
            toggle.uncheck()
            choice.select_option('free')
            expect(picker).to_be_visible()
            expect(toggle).to_be_hidden()
            expect(summary).to_be_hidden()
            expect(panel.locator('[name=tone]')).to_be_hidden()
            expect(panel.locator('[data-prompts]')).to_be_hidden()
            for option in options:
                picker.select_option(option)
                bad=panel.evaluate("""p=>[p,...p.querySelectorAll('summary,select,button,label,.ts-hint')].filter(e=>e.clientWidth&&(e.scrollWidth>e.clientWidth+1||e.scrollHeight>e.clientHeight+1||e.getBoundingClientRect().right>innerWidth+1)).map(e=>[e.tagName,e.textContent.slice(0,15),e.clientWidth,e.scrollWidth])""")
                assert not bad,(width,option,bad)
            panel.locator("[name=outgoing]").check()
            panel.locator('[data-save]').click()
            expect(panel.locator('.ts-state[role=status]')).to_have_text('已保存')
            saved=plugin.get('/api/translate/options',headers=headers).json()
            assert saved['freeProvider']=='deeplfree' and saved['engine']=='free'
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")
            btn.click()
            expect(page.locator(".chat-translation")).to_contain_text("构建通过")
            expect(page.locator(".tr-source")).to_have_text("翻译来自 DeepL Free")
            assert mt.call_args.args[0]=="deeplfree"
            page.locator('#input').fill('请测试')
            page.locator('#send').click()
            preview=page.locator('.tr-preview')
            expect(preview.locator('textarea')).to_have_value("Please test.")
            assert mt.call_args.args[0]=="deeplfree" and not writes
            preview.locator('[type=submit]').click()
            expect(page.locator('#input')).to_have_value('')
            assert len(writes)==1 and writes[0]['text']=='Please test.'
            page.close()
            print(width,'px pass', flush=True)
        browser.close()

if __name__=='__main__': main()
