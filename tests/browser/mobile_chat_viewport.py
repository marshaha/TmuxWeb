"""Chat remains visible on mobile launch/restore and its drawer survives rotation."""
import os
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
            browser = getattr(pw, os.getenv("TMUXWEB_TEST_BROWSER", "chromium")).launch()
            host = "a1b2c3d4e5f60718"
            pane = dict(fixture.tmux.panes[0], id=host+"~%4", number=32, provider="codex",
                        prefix="old", host_id=host, capabilities={"files":True, "attachments":True})
            sample = b"x"*300000 + b"tail"

            def route(request):
                path = urlsplit(request.request.url).path
                if path == "/" or path.startswith("/assets/"):
                    response = client.get(path)
                    return request.fulfill(body=response.content, content_type=response.headers["content-type"])
                if path == "/api/hosts":
                    return request.fulfill(json={"hosts": [{"id":host, "kind":"fed", "prefix":"old", "panes":[pane]}]})
                if path.endswith("/files/upload") and request.request.method=="PUT":
                    query = parse_qs(urlsplit(request.request.url).query)
                    uploads.append((unquote(path), query))
                    return request.fulfill(json={"status":"uploaded"})
                if path.endswith("/transcript"):
                    return request.fulfill(json={"messages": [{"id": "1", "role": "user", "text": "手機聊天測試"}],
                                                 "provider": "hermes", "signature": "test"})
                return request.fulfill(json={"items": [], "panes": [], "prefs": {}, "messages": []})

            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=True,
                                        has_touch=True, service_workers="block")
                page.route("**/*", route)
                page.route_web_socket("**/*", lambda ws: None)
                page.add_init_script("""
                    localStorage.setItem('tmux-sidebar-collapsed', '1');
                    // WebKit's request interception omits XHR Blob bodies.
                    window.chunks = [];
                    const send = XMLHttpRequest.prototype.send;
                    XMLHttpRequest.prototype.send = function(body) {
                        if (body instanceof Blob) window.chunks.push(body);
                        return send.call(this, body);
                    };
                    window.testHeight = 170;
                    Object.defineProperty(visualViewport, 'height', {get: () => window.testHeight});
                """)
                uploads = []
                page.goto("http://fixture.test/?pane="+host+"~%254", wait_until="domcontentloaded")
                message = page.get_by_text("手機聊天測試", exact=True).first
                expect(message).to_be_in_viewport()
                composer = page.locator(".composer-card")
                assert composer.bounding_box()["y"] > 600, (width, composer.bounding_box())
                if width == 390:
                    page.evaluate("""() => {
                        window.testHeight = 0;
                        window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}));
                        visualViewport.dispatchEvent(new Event('resize'));
                    }""")
                    expect(message).to_be_in_viewport()
                    page.evaluate("window.testHeight = 480")
                    field = page.locator("#input")
                    field.focus()
                    expect(page.locator(".app")).to_have_css("height", "480px")
                    field.blur()
                    # iOS can retain the keyboard's last measurement through blur.
                    page.wait_for_function("""() => Math.abs(
                        document.querySelector('.app').getBoundingClientRect().height - 844) < 1""")
                    page.set_viewport_size({"width": 874, "height": 402})
                    close = page.get_by_role("button", name="折叠侧边栏", exact=True)
                    if page.locator(".app.sidebar-collapsed").count():
                        page.locator("#menu").click()
                    close.click()
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.locator("#menu").tap()
                    page.wait_for_function("""() => {
                        const close = document.getElementById('sidebar-close');
                        const {x,y,width,height} = close.getBoundingClientRect();
                        return close.contains(document.elementFromPoint(x+width/2, y+height/2));
                    }""")
                    close.tap()
                    expect(page.locator("#drawer-backdrop")).to_be_hidden()
                    page.locator("#menu").tap()
                    expect(page.locator("#drawer-backdrop")).to_be_visible()
                    page.touchscreen.tap(382, 400)
                    expect(page.locator("#drawer-backdrop")).to_be_hidden()
                    expect(message).to_be_in_viewport()
                    assert page.locator("#menu").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                    # A drawer interrupted mid-close (e.g. by iOS suspending the page)
                    # must no longer receive taps on the composer and menu below it.
                    page.locator("#menu").tap()
                    expect(page.locator("#sidebar.open")).to_be_visible()
                    page.wait_for_timeout(260)
                    def hit():
                        return page.evaluate("""() => ['menu','input'].map(id=>{
                            const el=document.getElementById(id), r=el.getBoundingClientRect();
                            const hit=document.elementFromPoint(r.x+25, r.y+r.height/2);
                            return el.contains(hit) ? id : (hit?.id || hit?.className || 'blocked');
                        })""")
                    page.evaluate("""() => {
                        const drawer=document.getElementById('sidebar');
                        drawer.style.transitionDuration='2s';
                        document.getElementById('sidebar-close').click();
                        drawer.getBoundingClientRect();
                        for(const a of drawer.getAnimations()) {a.pause(); a.currentTime=100;}
                    }""")
                    assert hit()==["menu","input"],hit()
                    field.tap(position={"x":25,"y":20})
                    expect(field).to_be_focused()
                    page.locator("#chat-corner-menu").tap()
                    expect(page.locator("#sidebar.open")).to_be_visible()
                    expect(page.locator("#drawer-backdrop")).to_be_visible()
                    page.evaluate("""() => {
                        const drawer=document.getElementById('sidebar');
                        drawer.style.transitionDuration='';
                        for(const a of drawer.getAnimations()) a.finish();
                    }""")
                    close.tap()
                    page.wait_for_timeout(240)
                    assert hit()==["menu","input"], hit()
                attach = page.locator("#attach")
                if width == 390: page.locator("#composer-plus").tap()
                expect(attach).to_be_visible()
                expect(attach).to_be_enabled()
                with page.expect_file_chooser() as picker:
                    attach.tap()
                picker.value.set_files({"name":"test.bin","mimeType":"application/octet-stream","buffer":sample})
                expect(page.locator("#uploads .cf-item:not(.busy):not(.failed)")).to_have_count(1)
                assert [params["offset"][0] for _,params in uploads] == ["0", "262144"]
                assert page.evaluate("() => new Blob(window.chunks).text()") == sample.decode()
                for path, params in uploads:
                    assert path == "/api/panes/"+pane["id"]+"/files/upload"
                    assert params["dir"] == [pane["path"]+"/upload_files"] and params["total"] == [str(len(sample))]
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
