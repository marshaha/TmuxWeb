"""Exercise pending results, keyboard focus and a slow request across drawer visits."""
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            pane = dict(fixture.tmux.panes[0], number=59, title="审阅设计", provider="codex")
            item = {"id":7, "pane_id":pane["id"], "pane_alive":True, "title":"批准读取报告？",
                    "summary":"批准读取报告？ — 读取设计团队的文件并比较输出。", "revision":"rev-7", "created_at":1699790400}
            browser = pw.chromium.launch()
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width":width, "height":844},
                                        has_touch=width==390, reduced_motion="reduce", service_workers="block")
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                mode = "error"
                def route(r):
                    path = urlsplit(r.request.url).path
                    if path == "/" or path.startswith("/assets/"):
                        res = client.get(path)
                        return r.fulfill(body=res.content,status=res.status_code,content_type=res.headers["content-type"])
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"本机","panes":[pane]}]})
                    if path == "/api/needs-you/inbox":
                        if mode == "error":
                            return r.fulfill(status=503,json={"detail":"主机暂时无响应"})
                        return r.fulfill(json={"items":[item]})
                    return r.fulfill(json={"items":[],"panes":[],"messages":[],"prefs":{}})
                page.route("**/*",route)
                page.route_web_socket("**/*",lambda ws:None)
                page.goto("http://tmuxweb.test/?pane=%254")
                expect(page.locator("#workspace-tabs [aria-current]")).to_be_visible()
                # Keep a deterministic opener even on widths where the bell moves into a scrolling strip.
                opener = page.locator("#workspace-open-jump")
                opener.focus()
                page.evaluate("TmuxNeedsYouInbox.open()")
                panel = page.locator("#inbox-drawer")
                pending = panel.locator('[data-inbox-tab="pending"]')
                results = panel.locator('[data-inbox-tab="results"]')
                expect(pending).to_be_focused()
                expect(panel.locator("#inbox-retry")).to_be_visible()
                assert panel.evaluate("el=>el.matches(':modal')") == (width < 1180)
                (results.tap if width==390 else results.click)()
                expect(panel.locator("#relay-no-results")).to_be_visible()
                expect(panel.locator("#inbox-state")).to_be_hidden()
                expect(panel.locator("#inbox-retry")).to_be_hidden()
                pending.click()
                mode = "success"
                panel.locator("#inbox-retry").click()
                row = panel.locator("#inbox-list button")
                expect(row).to_have_count(1)
                expect(row.locator(".inbox-meta")).to_contain_text("#59")
                expect(row.locator(".inbox-summary")).to_have_text("读取设计团队的文件并比较输出。")
                assert panel.evaluate("el=>getComputedStyle(el).borderRadius") == "12px 0px 0px 12px"
                assert pending.bounding_box()["height"] >= (44 if width == 390 else 32)
                row.focus()
                with page.expect_response(lambda r: "/inbox?limit=" in r.url):
                    page.evaluate("TmuxNeedsYouInbox.noticeChanged()")
                expect(row).to_be_focused()
                if width==1440:
                    page.set_viewport_size({"width":390,"height":844})
                    page.wait_for_function("document.querySelector('#inbox-drawer').matches(':modal')")
                    expect(row).to_be_focused()
                    page.set_viewport_size({"width":1440,"height":844})
                    page.wait_for_function("!document.querySelector('#inbox-drawer').matches(':modal')")
                assert panel.locator("button:visible").evaluate_all("xs=>xs.every(x=>x.scrollWidth<=x.clientWidth+1)")
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                row.press("Escape")
                expect(panel).to_be_hidden()
                if width<1180:
                    expect(opener).to_be_focused()
                # Emulate a transport returning the older visit after close+reopen even if aborted.
                page.evaluate("""() => {
                    const original=window.fetch;
                    window.fetch=(url,opts)=>{
                        if (!String(url).startsWith('/api/needs-you/inbox?')) return original(url,opts);
                        window.fetch=original;
                        return new Promise(resolve=>window.lateInbox=()=>resolve(new Response(JSON.stringify({items:[
                            {pane_id:'%6',pane_alive:true,title:'过期的题',revision:'old'}]}))));
                    };
                    TmuxNeedsYouInbox.open();
                }""")
                page.wait_for_function("typeof window.lateInbox==='function'")
                page.evaluate("TmuxNeedsYouInbox.close()")
                page.evaluate("TmuxNeedsYouInbox.open()")
                page.evaluate("async()=>{window.lateInbox();await new Promise(r=>setTimeout(r,0))}")
                expect(row).to_have_text(re.compile("批准读取报告"))
                expect(panel.get_by_text("过期的题",exact=True)).to_have_count(0)
                if width==390:
                    page.mouse.click(2,100)
                    expect(panel).to_be_hidden()
                assert not errors, errors
                assert not fixture.tmux.keys
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
