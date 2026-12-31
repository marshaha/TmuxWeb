"""Preserve the live reader position while 500 transcript rows arrive on a slow connection."""
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit, parse_qs

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def swipe(cdp, page, x, y, dx, dy):
    def dispatch(kind, points):
        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})
    dispatch("touchStart", [{"x":x, "y":y}])
    for step in range(1, 7):
        dispatch("touchMove", [{"x":x + dx*step/6, "y":y + dy*step/6}])
        page.wait_for_timeout(20)
    dispatch("touchEnd", [])


def check_notice_navigation(page, width):
    # An error used to start at y=58 even when tabs pushed the menu down to y=44..81.
    # Tap the actual coordinates. Locator.tap() could wait for the notice to vanish.
    notice = page.locator("#error")
    notice.evaluate("""el => { el.textContent='连接中断，正在重试'; el.style.display='block'; }""")
    header = page.locator("#chat-navigation").bounding_box()
    assert notice.bounding_box()["y"] >= header["y"] + header["height"] - 1, width
    if width == 390:
        for button in ("#menu", "#chat-corner-menu"):
            if button == "#chat-corner-menu":
                page.locator("#input").focus()
            target = page.locator(button)
            rect = target.bounding_box()
            x, y = rect["x"] + rect["width"]/2, rect["y"] + rect["height"]/2
            assert target.evaluate("(el,pt)=>el.contains(document.elementFromPoint(...pt))", [x,y])
            page.touchscreen.tap(x, y)
            expect(page.locator("#drawer-backdrop")).to_be_visible()
            page.locator("#sidebar-close").tap()
            expect(notice).to_be_visible()
    notice.evaluate("""el => { el.textContent=''; el.style.display='none'; }""")


def check_mobile_navigation(page, box, composer, reading):
    corner = page.locator("#chat-corner-menu")
    menu = page.locator("#menu")
    drawer = page.locator("#drawer-backdrop")
    cdp = page.context.new_cdp_session(page)
    composer.focus()
    expect(menu).to_be_hidden()
    expect(corner).to_be_in_viewport()
    assert not page.locator(".composer #chat-corner-menu").count()
    frame = corner.bounding_box()
    assert frame["x"] < 12 and frame["y"] < 12 and min(frame["width"],frame["height"]) >= 44, frame
    expect(corner).to_have_accessible_name("展开侧边栏")
    composer.blur()
    page.wait_for_function("!document.querySelector('.app').classList.contains('mobile-composing')")
    expect(menu).to_be_hidden()
    corner.tap()
    expect(drawer).to_be_visible()
    page.locator("#sidebar-close").tap()

    def center_y():
        area = box.bounding_box()
        return int(area["y"] + area["height"] / 2)

    composer.focus()
    reading.evaluate("el=>el.scrollIntoView({block:'center'})")
    expect(corner).to_be_visible()
    swipe(cdp, page, 180, center_y(), 0, 90)
    expect(menu).to_be_visible()
    assert box.evaluate("el => el.scrollHeight-el.scrollTop-el.clientHeight") > 200
    composer.focus()
    swipe(cdp, page, 38, center_y(), 115, 2)
    expect(drawer).to_be_visible()
    page.locator("#sidebar-close").tap()
    composer.focus()
    box.evaluate("el => el.scrollTop=el.scrollHeight")
    expect(corner).to_be_visible()
    swipe(cdp, page, 180, center_y(), 0, -85)
    expect(menu).to_be_visible()
    expect(composer).to_have_value("正在打字的草稿")

    # A mobile keyboard can retract without sending a blur event.
    composer.focus()
    page.evaluate("""() => {
        const setHeight = value => {
            Object.defineProperty(visualViewport,'height',{configurable:true,value});
            visualViewport.dispatchEvent(new Event('resize'));
        };
        setHeight(500);
        setHeight(540);
    }""")
    expect(corner).to_be_visible()
    page.evaluate("""() => {
        delete visualViewport.height;
        visualViewport.dispatchEvent(new Event('resize'));
    }""")
    expect(menu).to_be_hidden()
    expect(corner).to_be_visible()
    expect(composer).to_have_value("正在打字的草稿")
    # Submit through the normal button to a mocked pane endpoint.
    with page.expect_request(lambda req: req.method == "POST" and req.url.endswith("/input")):
        page.locator("#send").tap()
    expect(composer).to_have_value("")
    expect(menu).to_be_hidden()
    expect(corner).to_be_in_viewport()
    corner.focus()
    corner.press("Enter")
    expect(drawer).to_be_visible()
    expect(page.locator("#sidebar-close")).to_be_focused()
    page.locator("#sidebar-close").tap()
    expect(menu).to_be_visible()
    cdp.detach()


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            first = dict(fixture.tmux.panes[0],number=4,title="滚动测试",provider="codex")
            second = dict(first,id="%5",number=5,title="另一个会话")
            messages = [{"id":str(i),"role":"assistant","text":"检查第 "+str(i)+" 项记录。"+"比较浏览器和远程会话的输出。"*5,"timestamp":1700000000+i} for i in range(520)]
            browser = getattr(pw, os.getenv("TMUXWEB_TEST_BROWSER", "chromium")).launch()
            for width in (1440,1180,1024,900,834,768,390):
                page = browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,
                                        reduced_motion="reduce",service_workers="block")
                pending = []
                def route(r):
                    url = urlsplit(r.request.url)
                    path = url.path
                    if path == "/" or path.startswith("/assets/"):
                        res = client.get(path)
                        return r.fulfill(body=res.content,status=res.status_code,content_type=res.headers["content-type"])
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"开发服务器","panes":[first,second]}]})
                    if path.endswith("/transcript"):
                        q = parse_qs(url.query)
                        assert q.get("windowed") == ["1"] and int(q["limit"][0]) <= 40, url.query
                        if "before" in q:
                            depth = int(q["before"][0])
                            if depth == 40:
                                pending.append(r)
                                return
                            count = min(500-depth,40)
                            return r.fulfill(json={"provider":"codex","session_id":"reader",
                                "messages":messages[-depth-count:-depth],"has_more":True,"before_cursor":str(depth+count)})
                        if "since=" in url.query or "sig=" in url.query:
                            return r.fulfill(json={"unchanged":True,"has_more":True})
                        return r.fulfill(json={"provider":"codex","session_id":"reader","messages":messages[-40:],"before_cursor":"40",
                                               "signature":"initial","mtime":1,"has_more":True})
                    return r.fulfill(json={"items":[],"panes":[],"messages":[],"prefs":{},"hosts":[]})

                page.route("**/*",route)
                page.route_web_socket("**/*",lambda ws:None)
                page.goto("http://tmuxweb.test/?pane=%254")
                rows = page.locator("#transcript-messages .chat-message")
                expect(rows).to_have_count(40)
                check_notice_navigation(page, width)
                box = page.locator("#scroll")
                jump = page.locator("#jump")
                # Fetch older rows, then continue reading lower down while the server is busy.
                with page.expect_request(lambda r: "before=40" in r.url):
                    box.evaluate("""el=>{
                        el.scrollTop=0;
                        document.getElementById('load-earlier').click();
                    }""")
                for _ in range(100):
                    if pending:
                        break
                    page.wait_for_timeout(25)
                assert pending, "earlier-page request did not start"
                reading = page.locator('#transcript-messages [data-id="497"]')
                reading.evaluate("el=>el.scrollIntoView({block:'center'})")
                expect(jump).to_be_visible()
                offset = lambda: reading.evaluate("el=>el.getBoundingClientRect().top")
                progress = page.locator("#agent-progress")
                expect(progress).to_be_visible()
                # The status can wrap at enlarged text sizes. Its own height sets the jump offset.
                for size in ("", "21px"):
                    progress.evaluate("(el,size)=>{el.style.fontSize=size}",size)
                    status_box, jump_box = progress.bounding_box(), jump.bounding_box()
                    assert jump_box["y"] + jump_box["height"] + 4 <= status_box["y"], (width,size,jump_box,status_box)
                progress.evaluate("el=>el.style.removeProperty('font-size')")
                before = offset()
                pending.pop(0).fulfill(json={"provider":"codex","session_id":"reader","messages":messages[-80:-40],
                                             "before_cursor":"80","has_more":True})
                expect(rows).to_have_count(80)
                page.evaluate("()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
                assert abs(before-offset())<=2, (width,before,offset())
                for count in [*range(120,500,40),500]:
                    page.locator("#load-earlier").evaluate("b=>b.click()")
                    expect(rows).to_have_count(count)
                expect(page.locator("#load-earlier")).to_be_disabled()
                assert page.locator("*").count() <= 12000
                composer = page.locator("#input")
                composer.fill("正在打字的草稿")
                composer.evaluate("el=>{el.blur();el.focus();el.setSelectionRange(2,4)}")
                # Let the mobile keyboard's deferred focus and blur handlers both run.
                page.wait_for_timeout(280)
                assert composer.evaluate("el=>[el.selectionStart,el.selectionEnd]") == [2,4], "mobile focus rewrote the draft selection"
                expect(composer).to_be_focused()
                (jump.tap if width==390 else jump.click)()
                expect(jump).to_be_hidden()
                expect(composer).to_be_focused()
                assert composer.evaluate("el=>[el.selectionStart,el.selectionEnd]") == [2,4]
                expect(composer).to_have_value("正在打字的草稿")
                reading.evaluate("el=>el.scrollIntoView({block:'center'})")
                expect(jump).to_be_visible()
                jump.focus()
                jump.press("Enter")
                expect(jump).to_be_hidden()
                expect(rows.last).to_be_focused()
                if width == 390:
                    page.wait_for_function("!document.querySelector('.app').classList.contains('mobile-composing')")
                assert box.evaluate("el=>el.scrollHeight-el.clientHeight-el.scrollTop") < 3
                # A downward wheel at the end cannot leave the latest message.
                box.dispatch_event("wheel",{"deltaY":120})
                expect(jump).to_be_hidden()
                if width == 390:
                    check_mobile_navigation(page, box, composer, reading)
                else:
                    expect(page.locator("#chat-corner-menu")).to_be_hidden()
                if width in (1440,390):
                    reading.evaluate("el=>el.scrollIntoView({block:'center'})")
                    expect(jump).to_be_visible()
                    anchor = box.evaluate("""el=>{
                        const top=el.getBoundingClientRect().top;
                        const a=[...el.querySelectorAll('#transcript-messages > article')].find(n=>n.getBoundingClientRect().bottom>top+1);
                        return [a.dataset.id,a.getBoundingClientRect().top-top];
                    }""")
                    page.locator("#workspace-open-jump").click()
                    query = page.locator("#workspace-query")
                    query.fill("#5")
                    expect(page.locator("#workspace-matches [role=option]")).to_have_count(1)
                    query.press("Enter")
                    expect(page.locator("#workspace-tabs [aria-current]")).to_have_attribute("data-open","%5")
                    page.set_viewport_size({"width":390 if width==1440 else 1440,"height":844})
                    page.locator('#workspace-tabs [data-open="%4"]').click()
                    expect(rows).to_have_count(500)
                    page.wait_for_function("""expected=>{
                        const r=document.querySelector('#transcript-messages [data-id="'+expected[0]+'"]');
                        return r && Math.abs(r.getBoundingClientRect().top-document.querySelector('#scroll').getBoundingClientRect().top-expected[1])<3;
                    }""",arg=anchor,timeout=5000)
                    expect(jump).to_be_visible()
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()

if __name__=="__main__":
    main()
