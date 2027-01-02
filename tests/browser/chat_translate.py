"""Console plugin tests with simulated model, fake panes and intercepted sends."""
from pathlib import Path
import sys
import re
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_plugins import make_app, PASSWORD
from plugins.translate import provider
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
            patch.dict(os.environ,TMUXWEB_TRANSLATE_KEY="test-only"), patch("tests.test_plugins.FakeTmux",return_value=owner), \
            patch.object(provider, "call", side_effect=AssertionError("unexpected model request")), \
            patch("relay.ask",return_value={"reply":"Please translate.","elapsed":1}) as relay_ask, \
            make_app(plugins="translate") as plugin:
        plugin.post("/login",data={"password":PASSWORD})
        browser = playwright.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":840}, has_touch=width==390)
            page.set_default_timeout(5000)
            page.on("pageerror", lambda exc: print(str(exc)[:180], flush=True))
            calls, writes, held = [], [], []
            (Path(folder)/"translate.json").unlink(missing_ok=True)
            long_model="provider/"+"complex-name-"*8
            headers={"X-Tmuxweb-Translate":"chat"}
            path="/api/translate/preferences"
            if width==390:
                page.add_init_script("""if(!sessionStorage.migrated){
                    localStorage.setItem("tmuxweb.translation.v1",JSON.stringify({revision:"initial",tone:"literal"}));
                    localStorage.setItem("tmuxweb.translation.chats.v1",JSON.stringify([['["%9","other"]',{incoming:'off'}]]));
                    sessionStorage.migrated='yes';
                }""")

            def route(req):
                url = urlsplit(req.request.url)
                method = req.request.method
                if url.path == "/api/plugins":
                    return req.fulfill(json={"plugins":[{"name":"translate","enabled":True,"display_name":"智能翻译"}]})
                if url.path in (path,"/api/translate/options","/api/translate/settings"):
                    result=plugin.request(method,url.path,params=url.query,headers=headers,content=req.request.post_data)
                    return req.fulfill(status=result.status_code,json=result.json())
                if url.path == "/api/hosts/localhost/agents":
                    return req.fulfill(json={"bots":[{"id":"lingua","name":"测试译员","agent":"hermes"}]})
                if url.path == "/api/translate/models":
                    return req.fulfill(json={"models":["deepseek-flash","another", long_model]})
                if url.path == "/api/translate":
                    data = req.request.post_data_json
                    calls.append(data)
                    if data.get("source") or data["text"] in ("API 已经恢复", "已有回复", "Keep this in English."):
                        result=plugin.post("/api/translate",headers=headers,json=data)
                        return req.fulfill(status=result.status_code,json=result.json())
                    if data["text"] in ("等一下","直接发送"):
                        held.append(req)
                        return
                    if data["text"] == "回执丢失":
                        return req.fulfill(json={"text":"Once only."})
                    if data["text"] == "禁止翻译":
                        return req.fulfill(status=400,json={"detail":"内容不可翻译"})
                    if data["text"] == "测试失败" or (data["text"] == "反复失败" and
                            sum(c["text"]=="反复失败" for c in calls)<=4):
                        return req.fulfill(status=502,json={"detail":"翻译失败"})
                    return req.fulfill(json={"text":"## 编译通过\n\n- **结果** <b>文本</b>\n\n```py\nprint(1)\n```\n\n| A | B |\n|---|---|\n|1|2|\n\n[新链接](https://invalid.test/) ![图](https://invalid.test/i)" if data["target"]=="zh" else "Please test."})
                if method=="POST" and url.path.endswith(("/input","/queue")):
                    writes.append(req.request.post_data_json)
                    if writes[-1]["text"]=="Once only.":
                        return req.fulfill(status=502,json={"detail":"Unknown delivery"})
                    return req.fulfill(json={"submitted":True,"pending":1})
                if url.path in ("/","/api/hosts") or url.path.startswith("/assets/") or url.path.endswith(("/transcript","/models")):
                    response = client.request(method,url.path,params=url.query)
                    if url.path.endswith("/transcript") and writes and "254" in url.path:
                        data=owner.transcript("%4")
                        data["messages"].append(message(6,writes[0]["text"]))
                        return req.fulfill(json={**data,"waiting":True})
                    return req.fulfill(status=response.status_code,body=response.content,content_type=response.headers["content-type"])
                return req.fulfill(json={"panes":[],"items":[],"messages":[],"prefs":{}})

            page.route("**/*", route)
            page.route_web_socket("**/*", lambda _:None)
            page.goto("http://tmuxweb.test/?pane=%254", wait_until="domcontentloaded")
            btn = page.locator('[data-translate="2"]')
            expect(btn).to_be_visible()
            assert not calls
            btn.click()
            expect(page.locator(".chat-translation h2")).to_have_text("编译通过")
            expect(page.locator(".chat-translation li strong")).to_have_text("结果")
            expect(page.locator(".chat-translation pre code")).to_have_text("print(1)")
            expect(page.locator(".chat-translation tbody td")).to_have_count(2)
            expect(page.locator(".chat-translation :is(a,img)")).to_have_count(0)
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
            gear=page.locator('[data-configure=translate]')
            expect(gear).to_be_visible()
            assert gear.evaluate("""g=>g.nextElementSibling.matches('[role=switch]') &&
                g.getBoundingClientRect().right<=g.nextElementSibling.getBoundingClientRect().left""")
            expect(panel).to_have_count(0)
            gear.click()
            expect(page.locator('#ts-form')).to_be_hidden()
            expect(panel).to_be_visible()
            if width==390:
                expect(panel.locator("[name=tone]")).to_have_value("literal")
                assert plugin.get(path,headers=headers).json()["chats"]['["%9","other"]']=={"incoming":"off"}
            panel.locator("[data-prompts] summary").click()
            panel.locator("[name=en]").fill("Custom")
            panel.locator("[data-defaults]").click()
            expect(panel.locator("[name=en]")).to_have_value(plugin.get("/api/translate/options",headers=headers).json()["defaults"]["en"])
            panel.locator("[name=zh]").fill("保留术语")
            panel.locator('[name=route]').select_option("custom")
            expect(panel.locator('[name=translation-key]')).to_be_visible()
            panel.locator('[name=route]').select_option("default")
            panel.locator('[data-models]').click()
            panel.locator('[name=choices]').select_option(long_model)
            expect(panel.locator('[data-model-full]')).to_have_text(long_model)
            assert panel.evaluate("""p=>p.scrollWidth<=p.clientWidth+1 && [...p.querySelectorAll('select,button')].every(
                n=>!n.clientWidth||n.clientHeight>=parseFloat(getComputedStyle(n).fontSize)*1.4+
                parseFloat(getComputedStyle(n).paddingTop)+parseFloat(getComputedStyle(n).paddingBottom)-1)""")
            if width==390:
                page.set_viewport_size({"width":320,"height":700})
                larger=page.add_style_tag(content=".tr-options :is(label,button,select,.ts-hint){font-size:20px!important}")
                assert panel.evaluate("""p=>[p,...p.querySelectorAll('label,button,select,.ts-hint,[data-model-full]')].every(
                    n=>n.scrollWidth<=n.clientWidth+1 && n.scrollHeight<=n.clientHeight+1)""")
                larger.evaluate("n=>n.remove()")
                page.set_viewport_size({"width":390,"height":840})
            panel.locator('[name=choices]').select_option("another")
            expect(panel.locator('[name=translation-model]')).to_have_value("another")
            panel.locator('[name=translation-model]').fill("deepseek-flash")
            panel.locator('[name=view]').select_option("only")
            panel.locator('[name=tone]').select_option("technical")
            for name in ("outgoing","incoming"):
                panel.locator(f'[name={name}]').check()
            expect(panel.locator("[name=preview]")).to_be_checked()
            assert panel.evaluate("""p=>[p,...p.querySelectorAll('label,input,button,select')].every(n=>
                n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth+1)""")
            panel.locator('[data-save]').click()
            expect(panel.locator('.ts-state[role=status]')).to_have_text("已保存")
            options=plugin.get("/api/translate/options",headers=headers).json()
            assert options["prompts"]["zh"]=="保留术语"
            page.keyboard.press("Escape")
            expect(gear).to_be_visible()
            page.keyboard.press("Escape")
            expect(page.locator('.translation-only')).to_be_visible()
            assert [c["text"] for c in calls]==["Build passed."]*2
            same = page.locator('[data-translate="0"]')
            same.click()
            expect(same).to_have_text("无需翻译")
            expect(same).to_be_disabled()
            expect(page.locator('[data-id="0"] .chat-translation')).to_have_count(0)
            expect(page.locator('[data-id="0"]')).to_contain_text("API 已经恢复")
            assert same.evaluate("b=>b.scrollWidth<=b.clientWidth+1 && b.getBoundingClientRect().right<=innerWidth+1")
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
            preview=page.locator(".tr-preview")
            page.locator("#send").click()
            expect(preview).to_be_visible()
            assert not writes
            page.keyboard.press("Escape")
            expect(preview).to_have_count(0)
            expect(field).to_have_value("请测试")
            assert not writes
            page.locator("#send").click()
            expect(preview.locator("textarea")).to_have_value("Please test.")
            assert preview.evaluate("""p=>[p,...p.querySelectorAll('label,button,textarea')].every(n=>
                n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth+1)""")
            preview.locator("textarea").fill("Please test again.")
            preview.locator("[type=submit]").click()
            expect(page.locator(".tr-original").first).to_have_text("请测试")
            expect(field).to_have_value("")
            for _ in range(25):
                if writes:
                    break
                page.wait_for_timeout(50)
            assert len(writes)==1 and writes[0]["text"]=="Please test again." and writes[0]["submit"]
            assert calls[-1]=={"target":"en","tone":"technical","text":"请测试","revision":options["revision"]}
            if width == 1440:
                expect(page.locator('[data-id="6"] .tr-original')).to_have_text("请测试")
                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(350)
                expect(page.locator('[data-id="6"] .tr-original')).to_have_text("请测试")
                field.fill("排队测试")
                page.locator("#send").click()
                preview.locator("[type=submit]").click()
                expect(field).to_have_value("")
                assert writes[-1]=={"text":"Please test.","mode":"queue","submit":True}
                count = len(calls)
                field.fill("/help")
                page.locator("#send").click()
                expect(field).to_have_value("")
                assert len(calls)==count and writes[-1]["text"]=="/help"
            control=page.locator('#tr-chat-options')
            plus=page.locator("#composer-plus")
            def reveal_translation():
                if width==390:
                    plus.click()
                expect(control).to_be_visible()
            if width==390:
                expect(control).to_be_hidden()
                reveal_translation()
                assert control.evaluate('''b=>getComputedStyle(b,'::after').content.includes("聊天翻译设置")''')
            expect(control).to_be_visible()
            if width!=390:
                assert control.evaluate("""b=>{
                    const pill=getComputedStyle(b,'::before');
                    return parseFloat(pill.height)<=b.clientHeight*2/3+0.1 &&
                           parseFloat(pill.borderRadius)>b.clientHeight/2 && b.clientHeight>=24;
                }""")
                assert control.evaluate("b=>b.offsetHeight<=document.getElementById('attach').offsetHeight")
            assert control.evaluate("""b=>b.scrollWidth<=b.clientWidth+1 && b.parentElement.scrollWidth<=b.parentElement.clientWidth+1""")
            if width==390:
                assert control.evaluate("b=>b.clientWidth>=44 && b.clientHeight>=44")
                plus.tap()
            metrics = page.evaluate("""() => {
              const card = document.querySelector('.composer-card');
              const rects = ['composer-plus','attach','tr-chat-options','model-toggle','input','send']
                .map(id=>document.getElementById(id)).filter(el=>el.offsetWidth)
                .map(el=>el.getBoundingClientRect());
              return {height:card.offsetHeight, input:document.querySelector('#input').clientWidth,
                fits:card.scrollWidth<=card.clientWidth+1 && rects.every((r,i)=>
                  Math.abs(r.y+r.height/2-rects[0].y-rects[0].height/2)<2 &&
                  (!i || r.x>=rects[i-1].right-1))};
            }""")
            print(width, "composer", metrics, flush=True)
            assert metrics["height"]<=54 and metrics["input"]>=130 and metrics["fits"],metrics
            if width==390:
                assert metrics["input"]>=260
            reveal_translation()
            control.click()
            chat=page.locator('.tr-chat')
            expect(chat).to_be_visible()
            assert chat.evaluate("""p=>[p,...p.querySelectorAll('label,button,select')].every(n=>
                n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth+1)""")
            if width==390:
                page.set_viewport_size({"width":320,"height":700})
                larger=page.add_style_tag(content=".tr-chat :is(label,button,select,span){font-size:20px!important}")
                assert chat.evaluate("""p=>[p,...p.querySelectorAll('label,button,select,span')].every(
                    n=>n.scrollWidth<=n.clientWidth+1 && (n===p||n.scrollHeight<=n.clientHeight+1))""")
                larger.evaluate("n=>n.remove()")
                page.set_viewport_size({"width":390,"height":840})
            chat.locator('[name=outgoing]').select_option('off')
            chat.locator('[name=incoming]').select_option('off')
            chat.locator('[name=sentView]').select_option('only')
            chat.locator('[type=submit]').click()
            expect(btn).to_be_hidden()
            expect(page.locator(".tr-original").first).to_be_hidden()
            if width in (1440,390):
                count=len(calls)
                field.fill("本地原样")
                page.locator("#send").click()
                expect(field).to_have_value("")
                assert len(calls)==count and writes[-1]["text"]=="本地原样"
                page.goto("http://tmuxweb.test/?pane=%255",wait_until="domcontentloaded")
                expect(page.locator('[data-translate="30"]')).to_have_text("无需翻译")
                expect(page.locator('[data-id="30"] .chat-translation')).to_have_count(0)
                expect(page.locator('[data-id="30"]')).to_contain_text("已有回复")
                field.fill("另一个对话")
                page.locator("#send").click()
                expect(preview).to_be_visible()
                preview.locator('[type=button]').click()
                expect(preview).to_have_count(0)
                page.goto("http://tmuxweb.test/?pane=%254",wait_until="domcontentloaded")
                expect(page.locator('[data-id="6"]')).to_be_visible()
                expect(page.locator(".tr-original").first).to_be_hidden()
            reveal_translation()
            control.click()
            expect(chat.locator('[name=incoming]')).to_have_value("off")
            chat.locator('[name=incoming]').select_option('manual')
            chat.locator('[name=sentView]').select_option('both')
            chat.locator('[type=submit]').click()
            expect(btn).to_be_visible()
            expect(page.locator(".tr-original").first).to_be_visible()
            reveal_translation()
            control.click()
            chat.locator('[name=outgoing]').select_option('')
            chat.get_by_role("button",name="全局默认").click()
            expect(chat.locator('[name=outgoing]')).to_have_value("on")
            chat.locator('[name=review]').select_option('direct')
            chat.locator('[type=submit]').click()
            expect(chat).to_have_count(0)
            before=len(writes)
            def sent(response):
                return response.request.method=="POST" and response.url.endswith(("/input","/queue"))

            field.fill("Keep this in English.")
            with page.expect_response(sent):
                page.locator("#send").click()
            expect(preview).to_have_count(0)
            assert len(writes)==before+1 and writes[-1]["text"]=="Keep this in English."
            before+=1
            field.fill("直接发送")
            with page.expect_request(lambda r:r.url.endswith("/translate")):
                page.locator("#send").click()
            expect(field).to_have_value("")
            expect(preview).to_have_count(0)
            pending=page.locator(".pending").filter(has_text="直接发送")
            expect(pending.locator(".tr-delivery")).to_have_text("翻译中…")
            assert len(writes)==before
            field.fill("下一条草稿")
            with page.expect_response(sent):
                held[-1].fulfill(json={"text":"Please test."})
            expect(field).to_have_value("下一条草稿")
            assert len(writes)==before+1 and writes[-1]["text"]=="Please test."
            if width==1440:
                field.fill("直接发送")
                with page.expect_request(lambda r:r.url.endswith("/translate")):
                    page.locator("#send").click()
                field.fill("回执丢失")
                page.locator("#send").click()
                expect(page.locator(".tr-delivery").filter(has_text="等待翻译")).to_have_count(1)
                assert not any(c["text"]=="回执丢失" for c in calls)
                held[-1].fulfill(json={"text":"First."})
                failed=page.locator(".tr-delivery.failed")
                expect(failed).to_contain_text("发送未确认")
                assert [w["text"] for w in writes[-2:]]==["First.","Once only."]
                before+=2
                failed.locator("[data-tr-dismiss]").click()
            if width==390:
                field.fill("反复失败")
                page.locator("#send").click()
                failed=page.locator(".tr-delivery.failed")
                expect(page.locator(".tr-delivery")).to_contain_text("翻译重试")
                expect(failed).to_be_visible(timeout=10000)
                assert sum(c["text"]=="反复失败" for c in calls)==4 and len(writes)==before+1
                assert failed.evaluate("""b=>[b,...b.querySelectorAll("button")].every(n=>
                    n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth)""")
                field.fill("保留草稿")
                with page.expect_response(sent):
                    failed.locator("[data-resend]").click()
                expect(field).to_have_value("保留草稿")
                assert len(writes)==before+2 and writes[-1]["text"]=="Please test."
                before+=1
                field.fill("禁止翻译")
                page.locator("#send").click()
                expect(failed).to_contain_text("内容不可翻译")
                failed.locator("[data-tr-dismiss]").click()
                expect(failed).to_have_count(0)
                assert sum(c["text"]=="禁止翻译" for c in calls)==1 and len(writes)==before+1
            reveal_translation()
            control.click()
            chat.locator('[name=review]').select_option('preview')
            chat.locator('[type=submit]').click()
            # The modal keeps the composer inert until the server confirms the save.
            expect(chat).to_have_count(0)
            field.fill("本次先预览")
            expect(field).to_have_value("本次先预览")
            page.locator("#send").click()
            expect(preview).to_be_visible()
            page.keyboard.press("Escape")
            expect(preview).to_have_count(0)
            assert len(writes)==before+1
            if width in (1440,390):
                page.goto("http://tmuxweb.test/?pane=%255",wait_until="domcontentloaded")
                reveal_translation()
                if width==390: plus.click()
                field.fill("其他对话默认直接发送")
                with page.expect_response(sent):
                    page.locator("#send").click()
                expect(field).to_have_value("")
                expect(preview).to_have_count(0)
                assert writes[-1]["text"]=="Please test."
            if width==390:
                other=browser.new_page(viewport={"width":390,"height":840})
                other.route("**/*",route)
                other.route_web_socket("**/*",lambda _:None)
                other.goto("http://tmuxweb.test/?pane=%254",wait_until="domcontentloaded")
                expect(other.locator('[data-id="6"]')).to_be_visible()
                other.locator("#composer-plus").click()
                other.locator("#tr-chat-options").click()
                dialog=other.locator(".tr-chat")
                expect(dialog.locator('[name=review]')).to_have_value("preview")
                dialog.get_by_role("button",name="全局默认").click()
                expect(dialog.locator('[name=review]')).to_have_value("direct")
                reveal_translation()
                control.click()
                chat.locator('[name=outgoing]').select_option('off')
                dialog.locator('[name=review]').select_option('preview')
                dialog.locator('[type=submit]').click()
                expect(dialog).to_have_count(0)
                chat.locator('[type=submit]').click()
                expect(chat).to_have_count(0)
                reveal_translation()
                control.click()
                expect(chat.locator('[name=outgoing]')).to_have_value('')
                chat.get_by_role("button",name="全局默认").click()
                expect(chat.locator('[name=review]')).to_have_value("preview")
                other.close()
            page.goto("http://tmuxweb.test/?pane=%254",wait_until="domcontentloaded")
            reveal_translation()
            if width==390: plus.click()
            page.evaluate("window.TmuxSettings.open()")
            page.locator("#ts-plugin-toggle").click()
            gear.click()
            panel.locator("[name=engine]").select_option("harness")
            expect(panel.locator("[name=translation-model]")).to_be_hidden()
            panel.locator("[name=harness-search]").fill("hermes 測試")
            choice=panel.locator("[name=harness-choices]")
            expect(choice.locator('option[value="%5"]')).to_have_count(1)
            expect(choice).to_have_value("")
            choice.select_option("%5")
            panel.locator("[data-save]").click()
            expect(panel.locator(".ts-state")).to_contain_text("请确认")
            panel.locator("[name=allow-worker]").check()
            panel.locator("[name=incoming]").uncheck()
            panel.locator("[data-save]").click()
            expect(panel.locator(".ts-state")).to_have_text("已保存")
            expect(choice).to_have_value("%5")
            assert panel.evaluate("""p=>[p,...p.querySelectorAll("label,select,button,.ts-hint")].every(
                n=>!n.clientWidth||n.scrollWidth<=n.clientWidth+1)""")
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")
            field.fill("请翻译")
            page.locator("#send").click()
            expect(preview.locator("textarea")).to_have_value("Please translate.")
            assert relay_ask.call_args.args[1]=="%5" and calls[-1]["source"]=="%4"
            page.keyboard.press("Escape")
            before, invoked = len(writes), relay_ask.call_count
            field.fill("Keep this in English.")
            with page.expect_response(sent):
                page.locator("#send").click()
            expect(preview).to_have_count(0)
            assert len(writes)==before+1 and writes[-1]["text"]=="Keep this in English."
            assert relay_ask.call_count==invoked
            page.goto("http://tmuxweb.test/?pane=%255",wait_until="domcontentloaded")
            expect(page.locator("#selected-title")).to_be_visible()
            expect(page.locator("html")).to_have_class(re.compile("tr-replies-off"))
            if width == 390: page.locator("#composer-plus").click()
            expect(control).to_be_hidden()
            assert not owner.sent
            page.close()
            print(f"{width}px pass",flush=True)
        browser.close()


if __name__=="__main__":
    main()
