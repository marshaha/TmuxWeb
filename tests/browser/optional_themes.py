"""Browser regression for the two opt-in visual themes."""
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def check(browser, client, width):
    client.put("/api/prefs", json={"theme": "orca"}).raise_for_status()
    page = browser.new_page(viewport={"width": width, "height": 844},
                            has_touch=width == 390, service_workers="block")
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

    def settings(theme):
        if (width == 390 and not page.locator('#sidebar').evaluate("el => el.classList.contains('open')")) or (width != 390 and page.locator('#menu').is_visible()):
            page.locator('#menu').click()
        page.locator('#settings-open').click()
        page.locator('#ts-theme-toggle').click()
        choice = page.locator('#ts-themes [data-theme="' + theme + '"]')
        with page.expect_response(lambda r: r.url.endswith('/api/prefs') and r.request.method == 'PUT') as saved:
            choice.click()
        assert saved.value.ok and saved.value.json()["prefs"]["theme"] == theme
        expect(choice).to_have_attribute("aria-pressed", "true")
        page.keyboard.press('Escape')
        if width == 390 and page.locator('#sidebar.open #sidebar-close').count():
            page.locator('#sidebar.open #sidebar-close').click()

    try:
        page.route("**/*", route)
        page.route_web_socket("**/*", lambda _: None)
        page.goto("http://tmuxweb.test/?pane=%254", wait_until="load")
        html = page.locator("html")
        expect(html).to_have_attribute("data-theme", "night")
        expect(html).to_have_attribute("data-orca", "")
        assistant = page.locator("#transcript-messages .assistant-body")
        expect(assistant).to_contain_text("A reply.")
        original_modes = page.locator("#terminal-mode-button, #chat-mode").count()
        assert original_modes == 2
        for theme, accent in (("momo","#6541aa"), ("studio","#0a605b")):
            settings(theme)
            expect(html).to_have_attribute("data-theme", theme)
            assert html.get_attribute("data-orca") is None
            assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()") == accent
            assert page.locator("#terminal-mode-button, #chat-mode").count() == original_modes
            assert html.evaluate("el => el.scrollWidth <= innerWidth")
            assert page.evaluate("""() => {
                const fg=getComputedStyle(document.querySelector('.assistant-body')).color;
                const bg=getComputedStyle(document.querySelector('.assistant-body .block-wrap pre')).backgroundColor;
                return fg !== bg;
            }""")
            page.reload(wait_until="load")
            expect(html).to_have_attribute("data-theme", theme)
            assert client.get("/api/prefs").json()["prefs"]["theme"] == theme
            page.locator('#input').evaluate("""el => {
                el.value = 'Keep this draft';
                el.dispatchEvent(new Event('input', {bubbles: true}));
            }""")
            page.locator('#terminal-mode-button').click()
            expect(page.locator("#terminal-host .xterm")).to_be_visible()
            page.locator('#chat-mode').click()
            expect(page.locator('#input')).to_have_value('Keep this draft')
        settings("orca")
        expect(html).to_have_attribute("data-orca", "")
        expect(html).to_have_attribute("data-theme", "night")
        print(width, "settings → save → reload → original; terminal and draft retained", len(page_errors), "JS errors",flush=True)
        assert not page_errors, page_errors
    finally:
        page.close()


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch(executable_path=os.environ.get("TMUX_BROWSER_EXECUTABLE"))
            for width in (390, 1280):
                check(browser, client, width)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
