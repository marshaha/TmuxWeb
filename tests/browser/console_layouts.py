"""Browser regression for independent, responsive console layouts."""
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests
from tests.test_share_console import ShareConsoleTests


def check(browser, client, width):
    client.put("/api/prefs", json={"theme": "orca", "layout": "auto"}).raise_for_status()
    page = browser.new_page(viewport={"width": width, "height": 844},
                            has_touch=width <= 760, service_workers="block")
    page.set_default_timeout(7000)
    page_errors = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    def route(r):
        url = urlsplit(r.request.url)
        if url.path == "/api/prefs" and r.request.method == "PUT":
            response = client.put(url.path, json=json.loads(r.request.post_data))
        elif url.path in ("/", "/api/hosts", "/api/prefs") or url.path.startswith("/assets/"):
            response = client.get(url.path, params=url.query)
        elif url.path.endswith("/transcript"):
            return r.fulfill(json={"provider": "codex", "signature": "theme-test",
                "messages": [{"role":"user", "id":"1", "text":"Test prompt"},
                             {"role":"assistant", "id":"2", "text":"A reply.\n\n```text\nTest line\n```"}]})
        else:
            return r.fulfill(json={"prefs":{}, "items":[], "panes":[], "hosts":[]})
        r.fulfill(status=response.status_code, body=response.content,
                  content_type=response.headers.get("content-type", "application/octet-stream"),
                  headers={k:v for k,v in response.headers.items() if k == "set-cookie"})

    def open_settings():
        if (width <= 760 and not page.locator('#sidebar').evaluate("el => el.classList.contains('open')")) or (width > 760 and page.locator('#menu').is_visible()):
            page.locator('#menu').click()
        page.locator('#settings-open').click()
        page.locator('#ts-theme-toggle').click()

    def close_settings():
        page.keyboard.press('Escape')
        if width <= 760 and page.locator('#sidebar.open #sidebar-close').count():
            page.locator('#sidebar.open #sidebar-close').click()

    def color(theme):
        button=page.locator(f'#ts-themes [data-theme="{theme}"]')
        with page.expect_response(lambda r: r.url.endswith('/api/prefs') and r.request.method == 'PUT'):
            button.click()
        expect(button).to_have_attribute("aria-pressed", "true")

    try:
        page.route("**/*", route)
        page.route_web_socket("**/*", lambda _: None)
        page.goto("http://tmuxweb.test/?pane=%254", wait_until="load")
        html = page.locator('html')
        toolbar = page.locator('.top-actions')
        classic_order = toolbar.evaluate("el => [...el.children].filter(x=>x.id).map(x=>x.id)")
        layout = page.locator('#ts-layout')
        expect(html).to_have_attribute('data-console-layout','classic')
        open_settings()
        expect(layout).to_have_value('auto')
        color('momo')
        expect(html).to_have_attribute('data-console-layout','compact' if width <= 760 else 'classic')
        layout.select_option('classic')
        expect(html).to_have_attribute('data-console-layout','classic')
        color('studio')
        expect(html).to_have_attribute('data-console-layout','classic')
        close_settings()
        page.reload(wait_until='load')
        expect(html).to_have_attribute('data-console-layout','classic')
        open_settings()
        expect(layout).to_have_value('classic')
        if width <= 760:
            layout.select_option('compact')
        else:
            layout.select_option('auto')
        close_settings()
        expected='compact' if width<=760 else 'workbench'
        expect(html).to_have_attribute('data-console-layout',expected)
        if width <= 760:
            expect(page.locator('#chat-search-button')).to_be_hidden()
            more=page.locator('#layout-more')
            expect(more).to_be_visible()
            assert page.locator('#selected-title').bounding_box()['width'] > 45
            more.click()
            sheet=page.get_by_role('dialog',name='会话操作')
            expect(sheet).to_be_visible()
            page.keyboard.press('Escape')
            expect(sheet).to_be_hidden()
            expect(more).to_be_focused()
            more.click()
            sheet.get_by_role('button',name='分享',exact=True).click()
            expect(page.locator('#share-dialog')).to_be_visible()
            page.locator('#share-cancel').click()
            expect(sheet).to_be_hidden()
            assert html.evaluate("el => el.scrollWidth <= innerWidth")
            page.locator('#terminal-mode-button').click()
            expect(page.locator('#terminal-host .xterm')).to_be_visible()
            page.locator('#chat-mode').click()
            expect(more).to_be_visible()
            more.click()
            page.set_viewport_size({'width':1280,'height':844})
            expect(html).to_have_attribute('data-console-layout','classic')
            expect(sheet).to_be_hidden()
            page.set_viewport_size({'width':width,'height':844})
            expect(html).to_have_attribute('data-console-layout','compact')
        else:
            assert toolbar.evaluate("el => [...el.children].filter(x=>x.id).slice(0,2).map(x=>x.id)") == ['chat-search-button','fullscreen']
            expect(page.locator('#sidebar')).to_be_in_viewport()
            page.locator('#chat-search-button').click()
            expect(page.locator('#chat-search')).to_be_visible()
        # The layout follows the account: a device that never chose one shows the same choice.
        assert client.get("/api/prefs").json()["prefs"]["layout"] == ('compact' if width <= 760 else 'auto')
        client.put("/api/prefs", json={"layout": "workbench" if width > 760 else "compact"}).raise_for_status()
        other = browser.new_page(viewport={"width": width, "height": 844}, has_touch=width <= 760, service_workers="block")
        other.route("**/*", route)
        other.route_web_socket("**/*", lambda _: None)
        other.goto("http://tmuxweb.test/?pane=%254", wait_until="load")
        other.wait_for_function("want => window.TmuxTheme.getLayout().preferred === want", arg="workbench" if width > 760 else "compact")
        expect(other.locator('html')).to_have_attribute('data-console-layout', expected)
        other.close()
        open_settings()
        with page.expect_response(lambda r: r.url.endswith('/api/prefs') and r.request.method == 'PUT'):
            layout.select_option('classic')
        close_settings()
        assert client.get("/api/prefs").json()["prefs"]["layout"] == "classic"
        expect(html).to_have_attribute('data-console-layout','classic')
        assert toolbar.evaluate("el => [...el.children].filter(x=>x.id && x.id!=='layout-more').map(x=>x.id)") == [x for x in classic_order if x!='layout-more']
        print(width, "layout precedence, reload, original controls and reset OK",flush=True)
        assert not page_errors,page_errors
    finally:
        page.close()



def check_guest(browser):
    fixture = ShareConsoleTests()
    fixture.setUp()
    try:
        base = fixture.share("layout-guest", allow_input=False)
        page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, service_workers="block")
        def route(r):
            u = urlsplit(r.request.url)
            if r.request.method != "GET":
                return r.fulfill(status=403)
            response = fixture.guest.get(u.path, params=u.query)
            r.fulfill(status=response.status_code, body=response.content,
                      content_type=response.headers.get("content-type", "application/octet-stream"))
        page.route("**/*", route)
        page.route_web_socket("**/*", lambda _: None)
        page.add_init_script("localStorage.setItem('tmux-theme','momo'); localStorage.setItem('tmux-console-layout','compact')")
        page.goto("http://tmuxweb.test" + base)
        expect(page.locator('#transcript-messages')).to_contain_text('欢迎')
        assert page.locator('html').get_attribute('data-console-layout') is None
        expect(page.locator('#layout-more')).to_have_count(0)
        expect(page.locator('#share-button')).to_be_hidden()
        page.close()
        print('guest: saved owner layout is not applied', flush=True)
    finally:
        fixture.tearDown()

def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch(executable_path=os.environ.get("TMUX_BROWSER_EXECUTABLE"))
            for width in (320, 390, 1280):
                check(browser, client, width)
            check_guest(browser)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
