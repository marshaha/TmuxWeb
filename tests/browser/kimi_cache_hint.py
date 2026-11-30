"""Exercise a cache-expiry menu from the tail endpoint through Chat and the waiting inbox."""
from pathlib import Path
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.fixtures.terminal_browser import open_chat
from tests.test_federation import federation_app, memory_stores
from tests.test_kimi_cache_hint import CacheHintBackend


@patch("terminal_selection.runtime_identity.foreground_stamp", return_value="fixture/1")
def main(_stamp):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            backend = CacheHintBackend()
            with TestClient(federation_app(backend, *memory_stores())) as client:
                client.post("/login", data={"password": "unit-test-admin-password"})
                page = open_chat(browser, client, "%4", width)
                card = page.locator("#cursor-chat")
                expect(card.get_by_role("heading")).to_have_text("Kimi 缓存已过期，如何继续？")
                expect(card.locator("pre")).to_contain_text("295k")
                expect(card.locator("label")).to_have_count(4)
                progress = page.locator("#agent-progress-label")
                expect(progress).to_have_text("等待 Kimi 缓存选择")
                assert any("Kimi 缓存已过期" in row["summary"]
                           for row in client.get("/api/needs-you/inbox").json()["items"])
                composer = page.locator("#input")
                composer.fill("keep this draft")
                page.locator("#send").click()
                expect(composer).to_have_value("keep this draft")
                button = card.get_by_role("button", name="确认提交")
                expect(button).to_be_enabled()
                target = {1440: 0, 1180: 1, 900: 3, 390: 2}.get(width, 0)
                choice = card.locator("input").nth(target)
                choice.tap() if width == 390 else choice.click()
                expect(choice).to_be_checked()
                assert not backend.position_keys
                assert card.evaluate("""el=>[el,...el.querySelectorAll('label,button:not([hidden]),small')].every(
                    x=>x.scrollWidth<=x.clientWidth+1 && x.getBoundingClientRect().right<=innerWidth+1)""")
                with page.expect_response(lambda r: r.url.endswith("/position") and r.ok) as posted:
                    if width==390:
                        button.tap()
                    elif width==1440:
                        button.focus()
                        page.keyboard.press("Enter")
                    else:
                        button.click()
                assert posted.value.json()["confirmed"] is True
                assert backend.position_keys == ["Down"]*target + ["Enter"]
                assert not backend.sent and not backend.keys
                expect(card).to_be_hidden(timeout=12000)
                expect(progress).not_to_have_text("等待 Kimi 缓存选择")
                expect(composer).to_have_value("keep this draft")
                page.close()
            print(f"{width}px pass", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
