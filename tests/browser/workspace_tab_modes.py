"""Keep Chat and Terminal choices with their own workspace tab and browser window."""
from pathlib import Path
import sys
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            local = dict(fixture.tmux.panes[0], id="%4", number=4, provider="codex", title="同名窗口")
            remote = dict(local, id="node~%4", prefix="node")
            siblings = [dict(local, id=f"%{n}", number=n) for n in range(5,13)]
            siblings[0].update(provider="kimi", title="Greeting", window_name="model-demo", custom_name="")
            siblings[1].update(provider="kimi", title="Greeting", window_name="other", custom_name="手动名称")
            hosts = [{"id":"localhost", "panes":[local,*siblings]}, {"id":"node", "panes":[remote]}]
            browser = pw.chromium.launch()
            for width in (1440,1180,1024,900,834,768,390):
                context = browser.new_context(viewport={"width":width,"height":844}, has_touch=width==390,
                                              service_workers="block")
                sockets = []
                name_writes = []
                def route(request):
                    path = urlsplit(request.request.url).path
                    if path == "/" or path.startswith("/assets/"):
                        res = client.get(path)
                        return request.fulfill(status=res.status_code, body=res.content,
                                               content_type=res.headers["content-type"])
                    if path.endswith("/name") and request.request.method == "POST":
                        name = request.request.post_data_json["name"]
                        name_writes.append((unquote(path), name))
                        return request.fulfill(json={"custom_name":name})
                    if path.startswith("/api/home/recent/pin/") and request.request.method == "PATCH":
                        name_writes.append((unquote(path), request.request.post_data_json["label"]))
                        return request.fulfill(json={})
                    if path == "/api/home/recent" and request.request.method == "GET":
                        return request.fulfill(json={"recent":[{"pane":pane,"title":"同名收藏","favorite":True} for pane in ("%4","node~%4")]})
                    if path == "/api/hosts":
                        return request.fulfill(json={"hosts":hosts})
                    if path.endswith("/transcript"):
                        return request.fulfill(json={"provider":"codex","signature":"sample",
                                                    "messages":[{"id":"a","role":"user","text":"模拟消息"}]})
                    return request.fulfill(json={"items":[],"panes":[],"prefs":{}})

                def socket(ws):
                    path = unquote(urlsplit(ws.url).path)
                    if path.startswith("/ws/terminal/"):
                        sockets.append(path)

                context.route("**/*",route)
                context.route_web_socket("**/*",socket)
                context.add_init_script("""if (!sessionStorage.getItem('tmux-workspace-tabs')) {
                    sessionStorage.setItem('tmux-workspace-tabs', JSON.stringify(['%4','node~%4','%5','%6','%7','%8','%9','%10','%11','%12']));
                }
                localStorage.setItem('tmux-web-mode','terminal');
                """)
                page = context.new_page()
                def mode(owner,pane,view):
                    expect(owner.locator('#workspace-tabs [aria-current]')).to_have_attribute('data-open',pane)
                    expect(owner.locator('#terminal-mode-button')).to_have_attribute('aria-pressed',str(view=='terminal').lower())
                    expect(owner.locator('#chat-mode')).to_have_attribute('aria-pressed',str(view=='chat').lower())
                    assert parse_qs(urlsplit(owner.url).query)['mode']==[view]
                    assert owner.locator('.app').evaluate("el=>el.classList.contains('terminal-view')")==(view=='terminal')
                def activate(selector):
                    control=page.locator(selector)
                    if width==390: control.tap()
                    else: control.press("Enter")

                page.goto("http://tmuxweb.test/?pane=%254&mode=chat")
                mode(page,"%4","chat")
                expect(page.locator('#workspace-tabs [data-open="%5"]')).to_contain_text("model-demo")
                expect(page.locator('#workspace-tabs [data-open="%6"]')).to_contain_text("手动名称")
                if width>=1024:
                    # Full screen is the whole page with the sidebar folded; the sidebar opens again inside it.
                    full=page.locator('#fullscreen')
                    app=page.locator('.app')
                    folded=lambda: app.evaluate("el=>el.classList.contains('sidebar-collapsed')")
                    expect(full).to_have_text('对话全屏')
                    assert not folded()
                    full.click()
                    expect(full).to_have_text('退出全屏')
                    assert page.evaluate("document.fullscreenElement===document.querySelector('.app')") and folded()
                    page.locator('#menu').click()
                    expect(page.locator('#sidebar-close')).to_be_visible()
                    assert not folded() and page.evaluate("!!document.fullscreenElement")
                    page.wait_for_function("document.querySelector('#sidebar').getBoundingClientRect().width>100", timeout=3000)
                    full.click()
                    expect(full).to_have_text('对话全屏')
                    assert page.evaluate("!document.fullscreenElement") and not folded()
                # The header toggle folds the tab strip away in Chat and in the terminal, and remembers it.
                toggle=page.locator('#tabs-toggle')
                tall=page.locator('.workspace-head').evaluate("el=>el.getBoundingClientRect().height")
                expect(toggle).to_have_attribute('aria-expanded','true')
                activate('#tabs-toggle')
                expect(page.locator('#workspace-strip')).to_be_hidden()
                expect(toggle).to_have_attribute('aria-expanded','false')
                expect(toggle).to_have_attribute('aria-label','显示分页栏')
                assert page.locator('.workspace-head').evaluate("el=>el.getBoundingClientRect().height")<tall-20
                page.reload()
                expect(page.locator('#selected-title')).to_be_visible()
                expect(page.locator('#workspace-strip')).to_be_hidden()
                activate("#terminal-mode-button")
                expect(page.locator('#workspace-strip')).to_be_hidden()
                host=page.locator('#terminal-host').evaluate("el=>el.getBoundingClientRect().height")
                activate('#tabs-toggle')
                expect(page.locator('#workspace-strip')).to_be_visible()
                expect(toggle).to_have_attribute('aria-label','隐藏分页栏')
                assert page.locator('#terminal-host').evaluate("el=>el.getBoundingClientRect().height")<host-20
                activate("#chat-mode")
                mode(page,"%4","chat")
                activate("#terminal-mode-button")
                mode(page,"%4","terminal")
                activate('#workspace-tabs [data-open="node~%4"]')
                mode(page,"node~%4","chat")
                page.locator('#input').fill('保留这份草稿')
                if width==390:
                    # Compact Chat keeps its navigation tucked away after editing.
                    page.locator('#input').blur()
                    expect(page.locator('#workspace-strip')).to_be_hidden()
                    page.locator('#chat-corner-menu').tap()
                    page.locator('#sidebar-close').tap()
                    expect(page.locator('#workspace-strip')).to_be_visible()
                activate('#workspace-tabs [data-open="%4"]')
                mode(page,"%4","terminal")
                activate('#workspace-tabs [data-open="node~%4"]')
                mode(page,"node~%4","chat")
                expect(page.locator('#input')).to_have_value('保留这份草稿')
                page.reload()
                before_reload_attach=len(sockets)
                mode(page,"node~%4","chat")
                activate('#workspace-tabs [data-open="%4"]')
                mode(page,"%4","terminal")
                # The mode button updates before the lazy xterm import and socket handshake.
                # Wait for this page's connection before simulating background suspension.
                for _ in range(200):
                    if len(sockets)>before_reload_attach: break
                    page.wait_for_timeout(25)
                assert len(sockets)==before_reload_attach+1, sockets
                assert '/ws/terminal/node~%4' not in sockets and '/ws/terminal/%4' in sockets, sockets
                if width in (1440,390):
                    page.evaluate("""() => {
                      const original=window.setTimeout;
                      window.setTimeout=(fn,ms,...args)=>ms===15000
                        ? original(()=>{fn(...args);window.didSuspend=true},1)
                        : original(fn,ms,...args);
                      Object.defineProperty(document,'hidden',{configurable:true,value:true});
                      document.dispatchEvent(new Event('visibilitychange'));
                    }""")
                    page.wait_for_function('window.didSuspend === true')
                    mode(page,"%4","terminal")
                    count=len(sockets)
                    page.evaluate("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")
                    for _ in range(80):
                        if len(sockets)>count: break
                        page.wait_for_timeout(25)
                    mode(page,"%4","terminal")
                    assert len(sockets)==count+1
                    other=context.new_page()
                    other.goto("http://tmuxweb.test/?pane=%254")
                    mode(other,"%4","chat")
                    mode(page,"%4","terminal")
                    other.close()
                    page.bring_to_front()
                    page.wait_for_function("!document.hidden && document.hasFocus()")
                activate('#workspace-tabs [data-dismiss="%4"]')
                mode(page,"node~%4","chat")
                page.goto("http://tmuxweb.test/?pane=%254")
                mode(page,"%4","chat")
                # Identical names and pane numbers on two hosts must keep distinct edit targets.
                page.evaluate("TmuxTheme.set('github')")
                if width > 760 and page.locator('.app.sidebar-collapsed').count():
                    page.locator('#menu').click()
                target = page.locator('#workspace-tabs [data-open="node~%4"]')
                target.evaluate("el => {window.savedTabButton=el}")
                tab_ids = lambda: page.locator('#workspace-tabs [data-open]').evaluate_all(
                    "els=>els.map(el=>el.dataset.open)")
                membership = tab_ids()
                assert len(membership) == 10, membership
                # Fixed-position double-click: the first click activates
                # immediately, and the pointer target must stay stable
                # across the gesture even though activation moves the
                # tab to the right tail (recent-use order) -- the second
                # click must not land on the tab (or dismiss button)
                # that would slide into its place.
                if width == 390:
                    # Double-click the visible end of a partially clipped tab, without re-locating.
                    point = target.evaluate("""el => {
                        const list=el.closest('#workspace-tabs');
                        list.scrollLeft=el.parentElement.offsetLeft+el.offsetWidth-40;
                        const box=el.getBoundingClientRect();
                        return [box.right-15,box.top+box.height/2];
                    }""")
                    page.mouse.dblclick(*point)
                else:
                    target.locator('span').dblclick()
                heading = page.locator('#selected-title')
                expect(heading).to_have_text('同名收藏')
                expect(heading).to_have_attribute('data-pane','node~%4')
                mode(page,"node~%4","chat")
                assert sorted(tab_ids()) == sorted(membership), tab_ids()
                # Once the gesture settles the selected tab is revealed
                # at the right tail.
                page.wait_for_function(
                    """() => {const els=[...document.querySelectorAll('#workspace-tabs [data-open]')];
                              return els.length===10 && els[els.length-1].dataset.open==='node~%4'}""",
                    timeout=3000)
                # Hit the actual title below the strip (including on touch layouts).
                if width == 390:
                    heading.tap()
                else:
                    heading.dblclick()
                expect(page.locator('#file-dialog')).to_be_visible()
                expect(page.locator('#fd-msg')).to_contain_text("node~%4")
                assert target.evaluate("el => el === window.savedTabButton")
                mode(page,"node~%4","chat")
                if width > 760:
                    assert not page.locator('.app.sidebar-collapsed').count()
                page.locator('#fd-input').fill('只改远端')
                page.locator('#fd-ok').click()
                expect(target).to_contain_text('只改远端')
                local_tab = page.locator('#workspace-tabs [data-open="%4"]')
                expect(local_tab).to_contain_text('同名收藏')
                assert name_writes == [('/api/panes/node~%4/name','只改远端'),
                                       ('/api/home/recent/pin/node~%4','只改远端')], name_writes
                # A selection change while editing must cancel, even with a valid new title.
                heading.press('Enter')
                expect(page.locator('#fd-msg')).to_contain_text('node~%4')
                local_tab.evaluate("el => el.click()")
                page.locator('#fd-input').fill('过期的改名')
                page.locator('#fd-ok').click()
                mode(page,"%4","chat")
                expect(heading).to_have_text('同名收藏')
                assert len(name_writes) == 2
                # If selection changes between press and release, the shared header DOM
                # must not resolve the gesture against its replacement pane.
                heading.hover()
                page.mouse.down()
                target.evaluate("el => el.click()")
                page.mouse.up()
                expect(page.locator('#file-dialog')).to_be_hidden()
                mode(page,"node~%4","chat")
                expect(heading).to_have_text('只改远端')
                # Double-clicking a dismiss button closes only that
                # tab: the second click at the same fixed point must
                # not dismiss (or activate) whatever slides under it.
                dismiss = page.locator('#workspace-tabs [data-dismiss="%12"]')
                point = dismiss.evaluate("""el => {
                    el.scrollIntoView({block:'nearest',inline:'center'});
                    const box=el.getBoundingClientRect();
                    return [box.left+box.width/2,box.top+box.height/2];
                }""")
                page.mouse.dblclick(*point)
                expect(page.locator('#workspace-tabs [data-open]')).to_have_count(9)
                assert '%12' not in tab_ids() and '%11' in tab_ids(), tab_ids()
                mode(page,"node~%4","chat")
                # Intentional fast clicks at different points still
                # activate each tab they land on.
                page.locator('#workspace-tabs [data-open="%5"]').click()
                page.locator('#workspace-tabs [data-open="%6"]').click()
                mode(page,"%6","chat")
                assert len(tab_ids()) == 9, tab_ids()
                # Keyboard activation is immediate and unstabilized.
                page.locator('#workspace-tabs [data-open="%7"]').press("Enter")
                mode(page,"%7","chat")
                page.wait_for_function(
                    """() => {const els=[...document.querySelectorAll('#workspace-tabs [data-open]')];
                              return els[els.length-1].dataset.open==='%7'}""",
                    timeout=3000)
                # No-selection gestures never snap back to the
                # selected tab (#413): native swipe (pointerdown
                # -> pointercancel, no click), mouse drag and
                # long-press menu keep the scroll position the
                # user left, asserted after the 450ms settle.
                strip = page.locator('#workspace-tabs')
                scroll_state = lambda: strip.evaluate(
                    "el=>[el.scrollLeft,el.scrollWidth-el.clientWidth]")
                _, max_scroll = scroll_state()
                if max_scroll > 40:
                    # Native touch swipe away from the selected
                    # (rightmost) tab via real CDP touch events.
                    strip.evaluate("el=>{el.scrollLeft=el.scrollWidth}")
                    start, _ = scroll_state()
                    box = strip.bounding_box()
                    y = box['y'] + box['height'] / 2
                    x0 = box['x'] + 70
                    cdp = context.new_cdp_session(page)
                    cdp.send('Input.dispatchTouchEvent', {
                        'type': 'touchStart',
                        'touchPoints': [{'x': x0, 'y': y, 'id': 1}]})
                    for step in range(1, 7):
                        cdp.send('Input.dispatchTouchEvent', {
                            'type': 'touchMove',
                            'touchPoints': [{'x': x0 + step * 30,
                                             'y': y, 'id': 1}]})
                        page.wait_for_timeout(30)
                    cdp.send('Input.dispatchTouchEvent', {
                        'type': 'touchEnd', 'touchPoints': []})
                    page.wait_for_timeout(120)
                    swiped, _ = scroll_state()
                    assert swiped < start - 40, (width, start, swiped)
                    page.wait_for_timeout(750)
                    settled, _ = scroll_state()
                    # Native inertia can continue towards older tabs.
                    # A forced reveal jumps in the opposite direction.
                    assert settled <= swiped + 2, \
                        (width, start, swiped, settled)
                    mode(page, "%7", "chat")
                    # Mouse drag across tabs activates nothing and
                    # keeps the left-scrolled position.
                    strip.evaluate("el=>{el.scrollLeft=0}")
                    box = strip.bounding_box()
                    y = box['y'] + box['height'] / 2
                    page.mouse.move(box['x'] + 60, y)
                    page.mouse.down()
                    page.mouse.move(box['x'] + 240, y, steps=12)
                    page.mouse.up()
                    page.wait_for_timeout(750)
                    dragged, _ = scroll_state()
                    assert dragged <= 2, (width, dragged)
                    mode(page, "%7", "chat")
                    # Long-press opens the menu on the frozen tab
                    # without selecting it or snapping back.
                    strip.evaluate("el=>{el.scrollLeft=0}")
                    box = strip.bounding_box()
                    y = box['y'] + box['height'] / 2
                    page.mouse.move(box['x'] + 60, y)
                    page.mouse.down()
                    page.wait_for_timeout(650)
                    page.mouse.up()
                    expect(page.locator('#workspace-tab-menu')).to_be_visible()
                    page.wait_for_timeout(750)
                    pressed, _ = scroll_state()
                    assert pressed <= 2, (width, pressed)
                    mode(page, "%7", "chat")
                    page.keyboard.press('Escape')
                    expect(page.locator('#workspace-tab-menu')).to_be_hidden()
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
                context.close()
                print(f"{width}px pass",flush=True)
            browser.close()
            assert not fixture.tmux.keys and not fixture.tmux.sent
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
