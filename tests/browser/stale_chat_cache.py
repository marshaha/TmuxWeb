"""A cached conversation must not outlive the session it came from.

A pane id can be handed to a new pane, and a remote reader can briefly match the
wrong session. Once the server says the pane's session is empty, the Chat has to
drop the cached copy instead of keeping another conversation on screen.
"""
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_federation import make_client

KEY = "tmuxweb.cache.tx.%73"


def main():
    client, _, _ = make_client()
    client.post("/login", data={"password": "unit-test-admin-password"})
    pane = dict(id="%73", host_id="localhost", pane_pid="1073", session="hermes", provider="hermes",
                number=73, command="python3", path="/work/new", title="hermes", window="0")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            page = browser.new_page(viewport={"width": width, "height": 844}, service_workers="block")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            phase = "unreachable"

            def route(r):
                url = urlsplit(r.request.url)
                path = unquote(url.path)
                if path == "/" or path.startswith("/assets/"):
                    res = client.get(path)
                    return r.fulfill(status=res.status_code, body=res.content,
                                     content_type=res.headers.get("content-type", "text/plain"))
                if path == "/api/hosts":
                    return r.fulfill(json={"hosts": [{"id": "localhost", "kind": "local",
                                                       "name": "Local", "panes": [pane]}]})
                if path == "/api/panes/%73/transcript":
                    if phase == "unreachable":
                        return r.fulfill(status=503, json={"detail": "fixture storage unavailable"})
                    return r.fulfill(status=409, json={"detail": "this session has no messages yet"})
                return r.fulfill(json={"hosts": [], "panes": [], "items": [], "cards": [],
                                       "prefs": {}, "recent": [], "favorites": []})

            page.route("**/*", route)
            page.route_web_socket("**/*", lambda _: None)
            page.add_init_script("""localStorage.setItem(%r, JSON.stringify({at: Date.now(), mtime: 1,
                provider: 'hermes', panePid: '', sig: 'old', messages: [
                {id: 'old', role: 'assistant', text: 'someone else conversation'}]}))""" % KEY)
            page.goto("http://tmuxweb.test/?pane=%2573", wait_until="domcontentloaded")
            messages = page.locator("#transcript-messages")
            # While the server cannot be read, the cached copy is the best there is.
            expect(messages).to_contain_text("someone else conversation")
            phase = "empty"
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(messages).to_be_empty(timeout=15000)
            expect(page.locator("#transcript-notice")).to_contain_text("新的 Hermes 对话")
            assert page.evaluate("k => localStorage.getItem(k)", KEY) is None
            assert not errors, errors
            page.close()
            print(f"{width}px pass", flush=True)
        browser.close()
    client.close()


if __name__ == "__main__":
    main()
