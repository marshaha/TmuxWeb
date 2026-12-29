"""Independent staged terminal requests and bounded results during large fleet updates."""
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
from playwright.sync_api import expect,sync_playwright

sys.path.insert(0,str(Path.cwd()))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture=TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client,sync_playwright() as pw:
            fixture.login()
            browser=pw.chromium.launch()
            assets={}
            req={"request_id":"A","revision":"rev-1","title":"需要确认"}
            def item(pane,ident):
                return {"id":ident,"pane_id":pane,"pane_alive":True,"created_at":1761000137,"title":"测量","requests":[req]}
            entries=[item("alpha~%1",5),item("beta~%1",4),item("alpha~%1",3)]
            states=[{"id":f"fleet~%{i}","provider":"codex","status":"idle","status_source":"session","title":f"运行记录 {i}",
                     "completion_id":f"demo-{i}","finished_at":1761000000+i} for i in range(1,1501)]
            for width in (1440,1180,1024,900,834,768,390):
                page=browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,service_workers="block")
                page.set_default_timeout(7500)
                errors,writes=[],[]
                page.on('pageerror',lambda e:errors.append(str(e)))
                def route(r):
                    url=urlsplit(r.request.url);path=url.path
                    if path=="/" or path.startswith("/assets/"):
                        if path not in assets:
                            res=client.get(path)
                            assets[path]=res.status_code,res.headers["content-type"],res.content
                        status,mime,data=assets[path]
                        return r.fulfill(status=status,content_type=mime,body=data)
                    if path=="/api/relay/results":
                        return r.fulfill(json={"items":[dict(id=str(n),parent="alpha",child="beta",question=q,
                            created=1761000137+n,finished=1761000160+n,task_stage="delivered",status="ok")
                            for n,q in enumerate(["较早记录","最新记录"])]})
                    if path=="/api/relay/tasks":
                        return r.fulfill(json={"items":[dict(id=str(n),parent=a,child=b,question=q,
                            created=1761000137+n,task_stage="working",status="ok",source="message")
                            for n,(a,b,q) in enumerate([("alpha","beta","編譯報告"),("beta","alpha","完成上传"),
                                                        ("other","alpha","检查结果")])]})
                    if path=="/api/needs-you/inbox":
                        if parse_qs(url.query).get('before'):
                            return r.fulfill(json={"items":[item("alpha~%1",2),item("gamma~%1",1)]})
                        return r.fulfill(json={"items":entries,"next_cursor":3})
                    if r.request.method!="GET" and path.endswith(("/keys","/send","/input","/sessions")):writes.append(path)
                    return r.fulfill(json={"hosts":[],"items":[],"panes":[],"prefs":{},"nodes":[]})
                page.route("**/*",route);page.route_web_socket("**/*",lambda _:None)
                page.goto("http://tmuxweb.test/",wait_until="domcontentloaded")
                page.evaluate("TmuxNeedsYouInbox.open()")
                rows=page.locator("#inbox-list button[data-pane]")
                expect(rows).to_have_count(2)
                assert rows.evaluate_all("xs=>xs.map(x=>x.dataset.pane)")==["alpha~%1","beta~%1"]
                page.locator("#inbox-more").click()
                expect(rows).to_have_count(3)
                assert rows.evaluate_all("xs=>xs.map(x=>x.dataset.pane)")==["alpha~%1","beta~%1","gamma~%1"]
                expect(rows.first.locator("time")).to_have_attribute("datetime","2025-10-20T22:42:17.000Z")
                search=page.locator("#inbox-search")
                search.fill("gamma")
                expect(page.locator('#inbox-list [data-pane]:visible')).to_have_count(1)
                search.fill("")
                page.locator('[data-inbox-tab="tasks"]').click()
                pair=page.locator("#inbox-delegated details")
                expect(pair).to_have_count(1)
                expect(pair.locator("summary")).to_contain_text("alpha ↔ beta")
                expect(pair.locator("article")).to_have_count(2)
                pair.locator("summary").click()
                expect(pair.locator("article").first).to_contain_text("完成上传")
                expect(pair.locator("time").first).to_have_text(re.compile(r"2025-10-\d\d \d\d:\d\d:\d\d"))
                pair.locator("summary").click()
                search.fill("alpha 编译 报告")
                expect(pair.locator("article:visible")).to_have_count(1)
                expect(pair.locator("article:visible")).to_contain_text("編譯報告")
                search.fill("")
                expect(pair.locator("article").first).to_be_hidden()
                page.evaluate("s=>TmuxNeedsYouInbox.setStates(s)",states)
                page.locator('[data-inbox-tab="results"]').click()
                relay=page.locator("#inbox-results")
                expect(relay.locator("article:visible")).to_contain_text("最新记录")
                expect(relay.locator("details article")).to_be_hidden()
                search.fill("较早")
                expect(relay.locator("article:visible")).to_contain_text("较早记录")
                search.fill("")
                activity=page.locator("#inbox-activity")
                recent=activity.locator(".inbox-item")
                expect(recent).to_have_count(20)
                expect(recent.first).to_contain_text("运行记录 1500")
                search.fill("运行记录 1471")
                expect(recent).to_have_count(1)
                search.fill("")
                advance=activity.get_by_role("button",name="完成未读 · 下一页")
                advance.click()
                expect(advance).to_be_focused()
                expect(recent.first).to_contain_text("运行记录 1480")
                recent.first.focus()
                row=recent.first.element_handle()
                # An older completion changes off-screen and a live refresh arrives.
                other=[dict(states[0],title="更新备注"),*states[1:]]
                page.evaluate("s=>TmuxNeedsYouInbox.setStates(s)",other)
                expect(recent.first).to_be_focused()
                assert recent.first.evaluate("(a,b)=>a===b",row)
                assert activity.locator("*").count()<180
                assert page.locator("button:visible").evaluate_all("xs=>xs.filter(x=>x.closest('#inbox-drawer')).every(x=>x.scrollWidth<=x.clientWidth+1)")
                assert not writes and not errors,(writes,errors)
                page.close();print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
