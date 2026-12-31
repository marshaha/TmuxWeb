"""A user can open the full text of a board card using the served Home page."""
from pathlib import Path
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
            browser = pw.chromium.launch()
            body = "\n\n".join([f"对照结果第 {i} 行" for i in range(1, 25)] + ["末行已读取"])
            card = {"id":"sample", "title":"查看完整结果", "kind":"result",
                    "body":body, "created_at":1761000000}
            static = {}
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width":width,"height":844},
                                        has_touch=width==390, service_workers="block")
                writes = []
                import time
                stamp = int(time.time())-120
                member = dict(id="%4",status="busy",host="Studio",title="打包与验证",ref="#24")
                members = [member, dict(member,id="node~%2",ref="old#2",title="Update " + "a"*100,status="needs")]
                project = dict(id="project:Client", name="移动客户端", members=members, needs=1, busy=1, alerts=0)
                milestone = dict(card, id="progress", title="已完成构建，等待真机验收", pane_id="%4",
                                 progress=dict(done=2,total=3,next="真机测试"),created_at=stamp,body="- [x] 编译\n- [x] 签名\n- [ ] 真机测试")
                alerts = [dict(card, id=str(i), kind="alert", title="定时任务重试",created_at=stamp-i*300,
                               body="等待构建节点恢复后重试。") for i in range(199)]
                cards = [milestone, *alerts]
                snapshot = {"stats":{"panes":24,"busy":3,"idle":21,"favorites":1,"cards":200},
                            "favorites":[dict(pane="%4",title="构建与回归",provider="codex",status="busy",
                                              preview=dict(text="正在运行回归测试",role="assistant"))],
                            "recent":[dict(pane="%4",title="构建与回归",host="Studio",status="busy",visited_at=stamp)],
                            "mcp_calls":[dict(id="abc",sender="助手",target="#24",tool="send_agent",
                                              created=stamp,status="submitted",pane="%4",sender_id="ext:a",target_id="%4"),
                                         dict(id="def",sender="#42",target="#43",tool="ask_agent",created=stamp,
                                              status="ok",pane="%3",sender_id="%2",target_id="%3")],
                            "cards":cards, "activity":[dict(project,ids=["progress"]),dict(id="alert",ids=[a["id"] for a in alerts])]}
                response_board = {"stats":{"panes":2},"cards":[card]}
                def route(request):
                    nonlocal response_board
                    path = urlsplit(request.request.url).path
                    if path == "/home" or path.startswith("/assets/"):
                        if path not in static:
                            response = client.get(path)
                            static[path] = dict(status=response.status_code, body=response.content,
                                                content_type=response.headers["content-type"])
                        return request.fulfill(**static[path])
                    if request.request.method != "GET":
                        writes.append((request.request.method, path))
                    if path == "/api/home":
                        return request.fulfill(json=response_board)
                    if path == "/api/home/cards/clear":
                        if request.request.post_data_json.get("project"):
                            assert request.request.post_data_json == {"ids":["progress"],"project":"移动客户端"}
                            response_board = dict(snapshot,cards=alerts,activity=snapshot["activity"][1:])
                            return request.fulfill(json={"undo":"sample","removed":1})
                        assert request.request.post_data_json == {"ids":[item["id"] for item in cards]}
                        response_board = dict(snapshot,cards=[],activity=[])
                        return request.fulfill(json={"undo":"sample","removed":200})
                    if path == "/api/home/cards/undo":
                        assert request.request.post_data_json == {"undo":"sample"}
                        response_board = snapshot
                        return request.fulfill(json={"restored":200})
                    return request.fulfill(json={"hosts":[], "panes":[], "cards":[], "items":[], "prefs":{}})

                page.route("**/*",route)
                page.route_web_socket("**/*",lambda _:None)
                page.goto("http://tmuxweb.test/home")
                target = page.locator('#cards [data-card="sample"] .card-title')
                if width==390:
                    target.tap()
                else:
                    target.click()
                drawer = page.locator("#preview-drawer")
                expect(drawer).to_be_visible()
                expect(drawer).to_have_attribute("aria-label","卡片详情")
                expect(drawer.locator("#pd-text")).to_contain_text("末行已读取")
                expect(drawer.locator("#pd-frame")).to_be_hidden()
                expect(drawer.locator("#pd-open-pane")).to_be_hidden()
                assert drawer.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                close = page.get_by_role("button",name="关闭预览")
                if width==390:
                    close.tap()
                else:
                    page.keyboard.press("Escape")
                expect(drawer).to_be_hidden()
                expect(page.locator("#pd-backdrop")).to_be_hidden()
                assert not writes, writes
                response_board = snapshot
                page.reload()
                project_el = page.locator('#cards details').first
                expect(page.locator('#cards details')).to_have_count(2)
                expect(project_el.locator("progress")).to_have_attribute("value","2")
                expect(project_el.locator("summary")).to_contain_text("下一步 · 真机测试")
                # Exercise the shipped styles together, including theme.css loaded after Home.
                page.emulate_media(reduced_motion="reduce")
                for theme in ("claude", "night"):
                    page.evaluate("""theme => {
                        const root = document.documentElement;
                        root.removeAttribute("data-orca");
                        root.dataset.theme = theme;
                    }""", theme)
                    favorite = page.locator("#favorites .card").first
                    favorite.hover()
                    styles = page.evaluate("""() => {
                        const style = selector => getComputedStyle(document.querySelector(selector));
                        const top = style("header.top"), card = style("#favorites .card");
                        return [top.backdropFilter, top.backgroundColor, top.gap, card.transform,
                            card.boxShadow, card.padding, card.borderRadius, style("#cards details").borderRadius,
                            style("#favorites .state.busy i").animationName, card.transitionDuration];
                    }""")
                    assert styles[0] == "none" and styles[1].startswith("rgb("), (theme, styles)
                    if width == 390:
                        assert styles[2] == "7px", styles
                    assert styles[3:] == ["none", "none", "11px 12px", "10px", "10px", "none", "0s"], styles
                    search = page.locator("header.top .search")
                    before = search.evaluate("e=>getComputedStyle(e).borderColor")
                    page.locator("#q").focus()
                    expect(page.locator("#hover-preview")).to_be_hidden()
                    assert search.evaluate("e=>getComputedStyle(e).borderColor") != before
                    page.locator("#q").blur()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.locator("#home-calls summary").click()
                expect(page.locator("#call-rows")).to_contain_text("助手 → #24")
                page.locator("#call-filter").select_option("%4")
                expect(page.locator("#call-rows .member")).to_have_count(1)
                expect(page.locator("#call-rows")).to_contain_text("助手 → #24")
                project_el.locator("summary").click()
                expect(project_el.locator(".member")).to_have_count(2)
                expect(project_el.locator(".member").last).to_have_attribute("href","/?pane=node~%252")
                assert page.locator("#cards [data-card]").count()==1
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                assert page.locator("#board button:visible").evaluate_all(
                    "buttons=>buttons.every(b=>b.scrollWidth<=b.clientWidth+1 && b.scrollHeight<=b.clientHeight+1)")
                page.evaluate("load()")
                expect(project_el.locator(".member").first).to_be_visible()
                page.locator('#cards details').last.locator("summary").press("Enter")
                expect(page.locator("#cards [data-card]")).to_have_count(9)
                page.locator(".feed-more").click()
                expect(page.locator("#cards [data-card]")).to_have_count(25)
                page.locator("#clear-cards").click()
                expect(page.locator("#clear-cards")).to_be_hidden()
                expect(page.locator("#cards details")).to_have_count(0)
                expect(page.locator("#favorites .card")).to_have_count(1)
                page.locator("#undo-clear").click()
                expect(page.locator("#cards details")).to_have_count(2)
                assert writes == [("POST","/api/home/cards/clear"),("POST","/api/home/cards/undo")],writes
                if not project_el.evaluate("el=>el.open"):
                    project_el.locator("summary").click()
                project_el.locator(".clear-group").click()
                expect(page.locator("#cards details")).to_have_count(1)
                expect(page.locator("#cards")).to_contain_text("定时任务重试")
                expect(page.locator("#call-rows")).to_be_visible()
                page.locator("#undo-clear").click()
                expect(page.locator("#cards details")).to_have_count(2)
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
