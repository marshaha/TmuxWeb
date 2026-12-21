"""Open a newly created harness from a stale sidebar and follow its first turn."""
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_federation import make_client


def main():
    client, _, _ = make_client()
    client.post("/login", data={"password": "unit-test-admin-password"})
    pane = dict(id="%72", host_id="localhost", pane_pid="1072", session="new-codex",
                number=72, command="bash", path="/work", title="new-codex", window="0")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            page = browser.new_page(viewport={"width": width, "height": 844}, service_workers="block")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            phase = "startup"
            sent = []

            def route(r):
                url = urlsplit(r.request.url)
                path = unquote(url.path)
                if path == "/" or path.startswith("/assets/"):
                    res = client.get(path)
                    return r.fulfill(status=res.status_code, body=res.content,
                                     content_type=res.headers.get("content-type", "text/plain"))
                if path == "/api/hosts":
                    return r.fulfill(json={"hosts": [{"id": "localhost", "kind": "local",
                                                       "name": "Local", "panes": []}]})
                if path == "/api/hosts/localhost/agents":
                    return r.fulfill(json={"agents": [{"name": "codex", "label": "Codex"}]})
                if path == "/api/sessions":
                    assert r.request.post_data_json["agent"] == "codex"
                    return r.fulfill(status=201, json={"session": {"session": pane["session"]}, "panes": [pane]})
                if path == "/api/panes/%72/input":
                    sent.append(r.request.post_data_json["text"])
                    return r.fulfill(json={"submitted": True})
                if path == "/api/panes/%72/transcript":
                    if phase == "startup":
                        return r.fulfill(status=409, json={"detail": "Codex transcript not found"})
                    if phase == "blank":
                        return r.fulfill(status=409, body="")
                    if phase == "conflict":
                        return r.fulfill(status=409, json={"detail":"会话身份冲突"})
                    if phase == "failed":
                        return r.fulfill(status=503, json={"detail": "fixture storage unavailable"})
                    messages = [] if phase == "empty" else [
                        {"id": "u1", "role": "user", "text": "first turn"},
                        {"id": "a1", "role": "assistant", "text": "first reply"}]
                    return r.fulfill(json={"messages": messages, "provider": "codex", "session_id": "test"})
                return r.fulfill(json={"hosts": [], "panes": [], "items": [], "cards": [],
                                       "prefs": {}, "recent": [], "favorites": []})

            page.route("**/*", route)
            page.route_web_socket("**/*", lambda _: None)
            page.goto("http://tmuxweb.test/")
            add = page.locator('[data-new-session="localhost"]').first
            page.evaluate("""TmuxPaneCache.saveTranscript('%72', {messages:[
                {id:'old', role:'assistant', text:'old conversation'}]})""")
            add.wait_for(state="attached")
            if page.locator("#menu").is_visible():
                page.locator("#menu").click()
            add.click()
            page.locator("#session-name").fill(pane["session"])
            page.locator("#session-agent").select_option("codex")
            page.locator("#session-create").click()
            notice = page.locator("#transcript-notice")
            expect(notice).to_contain_text("新的 Codex 对话")
            expect(notice).to_contain_text("这是一个新会话")
            ask = notice.get_by_role("button", name="开始提问")
            assert notice.evaluate("""e=>[e,...e.querySelectorAll('button')].every(b=>
                    b.scrollWidth<=b.clientWidth+1 && b.getBoundingClientRect().right<=innerWidth+1)""")
            ask.click()
            expect(page.locator("#input")).to_be_focused()
            expect(page.locator("#input")).to_have_value("")
            assert not sent
            expect(page.locator("#selected-number")).to_contain_text("72")
            expect(page.locator("#transcript-messages")).to_be_empty()
            terminal = notice.get_by_role("button", name="打开终端")
            assert terminal.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            terminal.focus()
            for phase in ("empty", "failed", "blank", "conflict", "empty"):
                with page.expect_response(lambda r: "/transcript?" in r.url):
                    page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(terminal).to_be_focused()
                error = {"failed":"fixture storage unavailable","conflict":"会话身份冲突"}.get(phase)
                expect(notice).to_contain_text(error or "这是一个新会话")
                if error:
                    expect(ask).to_be_hidden()
                else:
                    expect(page.locator("#chat-read-retry")).to_be_hidden()
                    expect(ask).to_be_visible()
            page.locator("#input").fill("first turn")
            page.locator("#send").click()
            messages = page.locator("#transcript-messages")
            expect(messages.locator("article")).to_have_count(1)
            expect(messages).to_contain_text("first turn")
            expect(notice).to_be_hidden()
            assert sent == ["first turn"]
            with page.expect_response(lambda r: "/transcript?" in r.url):
                page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(messages.locator("article")).to_have_count(1)
            phase = "ready"
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(messages).to_contain_text("first reply", timeout=10000)
            expect(messages.locator("article")).to_have_count(2)
            expect(notice).to_be_hidden()
            assert not errors, errors
            page.close()
            print(f"{width}px pass", flush=True)
        browser.close()
    client.close()


if __name__ == "__main__":
    main()
