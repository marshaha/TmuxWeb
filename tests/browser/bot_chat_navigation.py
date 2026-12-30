"""Bot links reuse the current Chat, carry its active marker, and bound a large sidebar."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    bot = "b" * 24
    panes = [dict(fixture.tmux.panes[0],id=f"%{i}",number=i,bot_chat=f"{bot}/{i}",custom_name=f"第 {i} 个 Chat",
                  provider="hermes",window_name="chat") for i in range(4,124)]
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            for width in (1440,1180,1024,900,834,768,390):
                page=browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,
                                      service_workers="block",reduced_motion="reduce")
                write=[]
                reads=[]
                errors=[]
                page.on("pageerror", lambda e:errors.append(str(e)))
                states=[{"id":"%92","status":"busy","needs_input":True,"prompt":{"title":"请检查截图"}},
                        {"id":"%91","status":"busy"}]
                def route(r):
                    path=urlsplit(r.request.url).path
                    if path=="/" or path.startswith("/assets/"):
                        res=client.get(path)
                        return r.fulfill(body=res.content,status=res.status_code,content_type=res.headers["content-type"])
                    if r.request.method in ("POST","PUT","DELETE") and path.endswith(("/keys","/send","/input","/sessions")):
                        write.append(path)
                    if path=="/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"测试主机","panes":panes}]})
                    if path.endswith("/agents"):
                        return r.fulfill(json={"bots":[{"id":bot,"name":"审阅助理","agent":"hermes"}],"agents":[]})
                    if path=="/api/panes/status":
                        return r.fulfill(json={"panes":states})
                    if path.endswith("/bot-topic"):
                        reads.append(path)
                    if path.endswith("/transcript"):
                        return r.fulfill(json={"provider":"hermes","session_id":path,"messages":[
                            {"role":"user","id":"a","text":"核对测试"},{"role":"assistant","id":"b","text":"记录完成"}]})
                    return r.fulfill(json={"hosts":[],"panes":[],"items":[],"nodes":[],"prefs":{}})
                page.route("**/*",route)
                page.route_web_socket("**/*",lambda ws:None)
                page.goto("http://tmuxweb.test/?pane=%25120")
                expect(page.locator("#workspace-tabs [aria-current]")).to_have_attribute("data-open","%120")
                field=page.locator("#input")
                field.fill("保留草稿")
                page.evaluate("window.documentMarker='same-document'")
                def show_sidebar():
                    if width<=760 and not page.locator("#sidebar").evaluate("el=>el.classList.contains('open')"):
                        if field.evaluate("el=>el===document.activeElement"):
                            page.locator("#transcript-messages .assistant-body").first.tap()
                        # Editing hides the full toolbar until navigation returns.
                        opener = "#chat-corner-menu" if page.locator(".app.mobile-chat-compact").count() else "#menu"
                        page.locator(opener).tap()
                        expect(page.locator("#sidebar.open")).to_be_visible()
                show_sidebar()
                page.locator("#bot-view").click()
                nav=page.locator("#bot-list .bot-group nav")
                links=nav.locator("a")
                expect(links).to_have_count(8)
                page.evaluate("rows=>TmuxBotSidebar.setStates(rows)",states)
                expect(nav.locator('[aria-current="page"]')).to_have_text("第 120 个 Chat")
                question=nav.locator('a[data-bot-pane="%92"]')
                expect(question).to_have_attribute("aria-description","等你回答")
                question.focus()
                node=question.element_handle()
                states[1]["status"]="idle"
                page.evaluate("rows=>TmuxBotSidebar.setStates(rows)",states)
                expect(question).to_be_focused()
                assert question.evaluate("(a,b)=>a===b",node)
                (question.tap if width==390 else question.click)()
                expect(page.locator("#workspace-tabs [aria-current]")).to_have_attribute("data-open","%92")
                assert page.evaluate("window.documentMarker")=="same-document"
                show_sidebar()
                expect(nav.locator('[aria-current="page"]')).to_have_text("第 92 个 Chat")
                more=nav.locator(".bot-chat-more")
                for want in (32,56,80,104,120):
                    more.click()
                    expect(links).to_have_count(want)
                nav.locator('a[data-bot-pane="%120"]').click()
                expect(field).to_have_value("保留草稿")
                show_sidebar()
                more.click()
                expect(links).to_have_count(8)
                expect(nav.locator('[aria-current="page"]')).to_have_text("第 120 个 Chat")
                assert page.locator("#bot-panel button:visible").evaluate_all("xs=>xs.every(x=>x.scrollWidth<=x.clientWidth+1)")
                assert page.locator("*").count()<=12000
                assert not errors and not write and not reads,(errors,write,reads)
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
