"""Check all three sidebar toolbars and the composer at the supported widths."""
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests
from tmux_web import pane_metadata

MODEL = "openai/gpt-5.2-codex-extra-long-model-name"
WIDTHS = (1440, 1180, 1024, 900, 834, 768, 390)


def sidebar(page, console):
    frame = page.locator(".sidebar-tool-frame")
    row = frame.locator(":scope > div")
    close = page.get_by_role("button", name="折叠侧边栏", exact=True)
    open_button = page.locator("#menu" if console else "#side-open")
    if console and page.viewport_size["width"] == 390:
        expect(page.locator("#sidebar:not(.open)")).to_have_css("box-shadow", "none")
    if open_button.is_visible():
        open_button.click()
    identity = page.locator("#sidebar header.brand > div:first-child" if console else "#sidebar .side-head > .brand")
    expect(identity).to_be_visible()
    # The brand width changes during the drawer transition.
    page.wait_for_function("""el => {
        const mark = getComputedStyle(el, '::before');
        return mark.backgroundImage.includes('app-icon.svg') && mark.width === '32px' &&
            el.scrollWidth <= el.clientWidth + 1;
    }""", arg=identity.element_handle())
    expect(row.locator("[data-plugin-button]")).to_have_count(10)
    expect(frame).to_have_class(re.compile("more-right"))
    assert row.evaluate("el => new Set([...el.children].map(b => b.offsetTop)).size === 1")
    close.click(trial=True)
    initial = close.bounding_box()
    if page.viewport_size["width"] == 390:
        box = row.bounding_box()
        x, y = box["x"] + box["width"] - 15, box["y"] + box["height"] / 2
        touch = page.context.new_cdp_session(page)
        touch.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        for distance in (16, 45, 80, 120):
            touch.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x-distance, "y": y}]})
        touch.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        touch.detach()
    else:
        row.hover()
        page.mouse.wheel(0, 160)
    page.wait_for_function("() => document.querySelector('.sidebar-tool-frame > div').scrollLeft > 0")
    row.locator("a").last.focus()
    expect(frame).not_to_have_class(re.compile("more-right"))
    expect(frame).to_have_class(re.compile("more-left"))
    assert abs(close.bounding_box()["x"] - initial["x"]) < 1
    close.click()
    expect(open_button).to_be_visible()


def manual_inspection(page):
    button = page.locator("#inspect-interaction")
    placement = page.locator("#interaction-placement")
    expect(button).to_be_hidden()
    expect(placement.locator('option[value="manual"]')).to_have_js_property("disabled", True)

    def change_setting(enabled):
        # Settings no longer carries this switch; the saved preference still decides.
        page.evaluate("""async on => {
            await fetch('/api/prefs',{method:'PUT',headers:{'Content-Type':'application/json'},
                body:JSON.stringify({manual_inspect:on?'on':'off'})});
            window.dispatchEvent(new CustomEvent('tmuxweb:manual-inspect',{detail:on}));
        }""", enabled)

    expect(placement).to_be_hidden()
    page.evaluate("localStorage.setItem('tmux-interaction-placement','popup')")
    page.reload(wait_until="domcontentloaded")
    expect(placement).to_be_hidden()
    expect(placement).to_have_value("inline")
    change_setting(True)
    expect(placement).to_be_visible()
    expect(placement).to_have_value("popup")
    placement = page.get_by_label("交互卡片显示方式", exact=True)
    placement.select_option("popup")
    if page.viewport_size["width"] == 390:
        expect(page.locator("#placement-short")).to_have_text("浮窗")
    expect(page.locator("#interaction-popup #interaction-cards")).to_have_count(1)
    placement.select_option("inline")
    expect(page.locator("#interaction-inline #interaction-cards")).to_have_count(1)
    expect(button).to_be_visible()
    placement.select_option("manual")
    page.reload(wait_until="domcontentloaded")
    expect(placement).to_have_value("manual")
    button.click()
    expect(page.locator("#prompt-card")).to_be_visible()
    change_setting(False)
    expect(placement).to_be_hidden()
    expect(button).to_be_hidden()
    expect(page.locator("#prompt-card")).to_be_hidden()
    expect(placement).to_have_value("inline")
    if page.viewport_size["width"] == 390: page.locator("#composer-plus").click()
    page.locator("#model-toggle").click()
    page.get_by_role("button", name="打开原生模型菜单").click()
    expect(page.locator("#chat-reply-panel iframe")).to_be_visible()
    expect(page.locator("#prompt-card")).to_be_hidden()
    page.locator("#chat-reply-close").click()
    expect(page.locator("#live-tail-toggle")).to_be_focused()


def composer(page, width):
    actions = page.locator(".top-actions")
    if width == 390:
        expect(actions).to_have_class(re.compile("scrolls"))
    if "scrolls" in actions.get_attribute("class").split():
        assert actions.evaluate("""el => {
            const edge=getComputedStyle(el), icon=getComputedStyle(el.querySelector('.share-btn'));
            return edge.borderTopLeftRadius === icon.borderTopLeftRadius &&
                edge.borderBottomLeftRadius === icon.borderBottomLeftRadius &&
                parseFloat(icon.borderTopLeftRadius) > 0 && edge.boxShadow !== 'none';
        }""")
    expect(page.locator("#submit-enter")).to_have_count(0)
    if width == 390:
        expect(page.locator(".composer-foot")).to_be_hidden()
        bottom = page.locator(".composer-card").bounding_box()
        assert 0 <= 844 - bottom["y"] - bottom["height"] <= 8
    page.evaluate("() => { for (let i=0; i<3; i++) window.versionPoll(); }")
    toast = page.locator("#toast")
    expect(toast).to_have_text("有新版本刷新稍后")
    assert toast.evaluate("""el => {
      const box = el.getBoundingClientRect();
      return box.left >= 0 && box.right <= innerWidth && [...el.children].every(child => {
        const r = child.getBoundingClientRect();
        return r.left >= box.left && r.right <= box.right && child.scrollWidth <= child.clientWidth + 1;
      });
    }""")
    if width == 390:
        assert toast.bounding_box()["y"] < page.locator("#input").bounding_box()["y"]
    toast.get_by_role("button", name="稍后").click()
    expect(toast).to_be_hidden()
    model = page.locator("#model-toggle")
    plus = page.locator("#composer-plus")
    if width == 390:
        expect(model).to_be_hidden()
        expect(page.locator("#attach")).to_be_hidden()
        assert plus.bounding_box()["width"] == plus.bounding_box()["height"] == 44
        page.locator("#input").fill("keep my draft")
        plus.tap()
        expect(plus).to_have_attribute("aria-expanded","true")
        expect(page.locator("#attach")).to_be_visible()
        page.locator("#input").tap()
        expect(plus).to_have_attribute("aria-expanded","false")
        plus.press("ArrowDown")
        expect(page.locator("#attach")).to_be_focused()
        page.keyboard.press("End")
        expect(model).to_be_focused()
        page.keyboard.press("Escape")
        expect(plus).to_be_focused()
        expect(model).to_be_hidden()
        plus.tap()
        page.set_viewport_size({"width":844,"height":390})
        expect(plus).to_be_hidden()
        expect(model).to_be_visible()
        page.set_viewport_size({"width":390,"height":844})
        expect(model).to_be_hidden()
        expect(page.locator("#input")).to_have_value("keep my draft")
        page.locator("#input").fill("")
        plus.tap()
    else:
        expect(plus).to_be_hidden()
    model.click()
    expect(model).to_contain_text(MODEL)
    first_menu = page.locator("#model-menu").bounding_box()
    assert first_menu["x"] >= 0 and first_menu["x"] + first_menu["width"] <= width
    page.locator("#model-filter").press("Escape")
    if width == 390:
        expect(plus).to_be_focused()
        plus.tap()
        assert page.locator("#composer-tools").evaluate("""e=>{
          const r=e.getBoundingClientRect();
          return r.x>=0 && r.right<=innerWidth && r.y>0 && e.scrollWidth<=e.clientWidth+1 &&
            r.bottom<=document.querySelector('.composer-card').getBoundingClientRect().top;
        }""")
    else:
        assert model.bounding_box()["height"] <= 36
    bar = page.locator(".cf-bar").bounding_box()
    expect(page.locator("#live-tail-head #inspect-interaction")).to_be_hidden()
    for selector in ("#attach", "#model-toggle"):
        ctl = page.locator(selector)
        box = ctl.bounding_box()
        if width == 390:
            assert box["height"]>=44 and box["x"]>=0 and box["x"]+box["width"]<=width
            assert ctl.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            continue
        assert box["x"] >= bar["x"] - 1 and box["x"] + box["width"] <= bar["x"] + bar["width"] + 1, selector
        assert abs(box["y"] + box["height"]/2 - bar["y"] - bar["height"]/2) <= 2, selector
        assert ctl.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), selector
    model.click()
    menu = page.locator("#model-menu")
    expect(menu).to_be_visible()
    expect(menu).to_contain_text(MODEL)
    box = menu.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    page.locator("#model-filter").press("Escape")
    if width == 390: page.locator("#composer-plus").click()
    with page.expect_file_chooser():
        page.get_by_role("button", name="添加附件", exact=True).click()
    field = page.locator("#input")
    compact = page.locator(".composer-card").bounding_box()
    assert compact["height"] <= 54, (width, compact)
    if width == 390:
        assert page.locator("#send").evaluate("""b=>{
          const r=b.getBoundingClientRect();
          return [r.left-5,r.right+5].every(x=>document.elementFromPoint(x,r.y+r.height/2)===b);
        }""")
    assert field.bounding_box()["width"] >= (260 if width==390 else 130), (width,field.bounding_box())
    assert field.evaluate("el=>el.rows===1 && el.scrollHeight<=el.clientHeight+1")
    field.fill("line one\nline two\nline three\nline four\nline five")
    assert compact["height"] < page.locator(".composer-card").bounding_box()["height"] <= 94
    field.fill("first")
    assert page.locator(".composer-card").bounding_box()["height"] <= 54
    card = page.locator(".composer-card")
    for theme in ("night", "warm"):
        page.evaluate("(theme) => window.TmuxTheme.set(theme)", theme)
        expect(card).to_have_css("outline-style", "solid")
        expect(card).to_have_css("outline-width", "2px")
        assert card.evaluate("el => getComputedStyle(el).outlineColor === getComputedStyle(el.querySelector('textarea')).color")

    field.press("Enter" if width == 390 else "Shift+Enter")
    field.press("End")
    field.press("x")
    expect(field).to_have_value("first\nx")
    with page.expect_request(lambda req: req.method == "POST" and req.url.endswith("/input")) as sent:
        if width == 390:
            page.get_by_role("button", name="发送", exact=True).tap()
        else:
            field.press("Enter")
    assert sent.value.post_data_json == {"text": "first\nx", "submit": True}
    expect(field).to_have_value("")
    if width == 390:
        # The compact header keeps the corner menu after a mobile send.
        page.locator("#chat-corner-menu").tap()
        expect(page.locator("#sidebar.open")).to_be_visible()
        page.locator("#sidebar-close").tap()
        expect(page.locator("#menu")).to_be_visible()


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            pane = pane_metadata(dict(fixture.tmux.panes[0], provider="codex", command="codex"))
            buttons = [dict(label=f"插件 {n}", icon="grid", href="/grid", plugin=str(n)) for n in range(10)]

            def route(r):
                path = urlsplit(r.request.url).path
                if path in ("/", "/home", "/grid") or path.startswith("/assets/"):
                    resp = client.get(path)
                    return r.fulfill(status=resp.status_code, body=resp.content,
                                     content_type=resp.headers.get("content-type", "application/octet-stream"))
                if path == "/api/prefs":
                    response = (client.put(path, json=r.request.post_data_json) if r.request.method == "PUT"
                                else client.get(path))
                    return r.fulfill(status=response.status_code, json=response.json())
                if path.endswith("/prompt"):
                    return r.fulfill(json={"prompt": None, "screen": ["Fixture"]})
                if path == "/api/version":
                    return r.fulfill(json={"version": "next-fixture-build"})
                if path == "/api/plugins":
                    return r.fulfill(json={"buttons": buttons})
                if path == "/api/hosts":
                    return r.fulfill(json={"hosts": [{"id": "localhost", "name": "本机", "panes": [pane]}]})
                if path.endswith("/transcript"):
                    return r.fulfill(json={"provider": "codex", "model": MODEL, "messages": [{"id": "1", "role": "assistant", "text": "完成"}]})
                if path.endswith("/model"):
                    return r.fulfill(json={"command": "/model"})
                if path.endswith("/models"):
                    return r.fulfill(json={"current": MODEL, "current_provider": "openai", "presets": [MODEL], "native_picker": True})
                return r.fulfill(json={"items": [], "panes": [], "messages": [], "favorites": [], "prefs": {}})

            for width in WIDTHS:
                for url in ("/?pane=%254", "/home", "/grid"):
                    page = browser.new_page(viewport={"width": width, "height": 844}, has_touch=width == 390,
                                            service_workers="block")
                    page.add_init_script("""const schedule = window.setInterval;
                        window.setInterval = function(fn, delay, ...args) {
                          if (delay === 20000) window.versionPoll = fn;
                          return schedule.call(this, fn, delay, ...args);
                        };""")
                    page.route("**/*", route)
                    page.route_web_socket("**/*", lambda ws: ws.close())
                    page.goto("http://tmuxweb.test" + url, wait_until="domcontentloaded")
                    if url.startswith("/?"):
                        manual_inspection(page)
                        composer(page, width)
                    sidebar(page, url.startswith("/?"))
                    page.close()
                print(f"{width}px pass", flush=True)
            assert not fixture.tmux.sent and not fixture.tmux.keys
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
