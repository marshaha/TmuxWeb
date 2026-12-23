"""Mouse, touch and keyboard use the normal Chat entry point and a real in-process API."""
from pathlib import Path
from unittest.mock import patch
import sys

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.fixtures.terminal_browser import open_chat
from tests.test_federation import federation_app, memory_stores
from tests.test_terminal_selection import MenuBackend
import terminal_selection


@patch.object(terminal_selection.runtime_identity, "foreground_stamp", return_value="fixture/1")
def main(_stamp):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            for multi in (False, True):
                backend = MenuBackend(multi)
                client = TestClient(federation_app(backend, *memory_stores()))
                client.post("/login", data={"password": "unit-test-admin-password"})
                writes = []

                page = open_chat(browser, client, "%4", width, writes=writes)
                second = None
                if not multi and width in (1440, 390):
                    snapshot = client.get("/api/panes/%254/tail?lines=12&color=1").json()
                    second = open_chat(browser, client, "%4", width, writes=writes, frozen_tail=snapshot)
                    second.locator("#terminal-position").get_by_label("Orange", exact=True).check()
                card = page.locator("#cursor-chat")
                expect(card.get_by_role("heading")).to_have_text("Which color?", timeout=15000)
                form = card.locator("form")
                expect(form).to_be_visible()
                apply = form.locator("[type=submit]")
                expect(apply).to_have_text("确认并继续")
                if multi:
                    expect(apply).to_be_disabled()
                    expect(form.get_by_label("Other", exact=False)).to_be_disabled()
                # A verified native request owns this surface while it is open.
                page.locator("#native-form").evaluate("el => el.setAttribute('data-open', '')")
                expect(form).not_to_be_visible()
                page.locator("#native-form").evaluate("el => el.removeAttribute('data-open')")
                expect(form).to_be_visible()
                assert form.evaluate("""el => [el,...el.querySelectorAll('button,label,legend,fieldset,span')].every(
                    e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth + 1)""")
                form.get_by_role("button",name="打开实时终端").click()
                expect(page.locator("#live-keys-nav")).to_be_visible()
                fine = page.evaluate("matchMedia('(hover:hover) and (pointer:fine)').matches")
                expect(page.locator("#live-tail-text" if fine else "#live-keyboard-toggle")).to_be_focused()
                first = form.get_by_label("Green", exact=True)
                first.tap() if width == 390 else first.click()
                expect(first).to_be_checked()
                if multi:
                    form.get_by_label("Orange", exact=True).focus()
                    page.keyboard.press("Space")
                elif width != 390:
                    first.focus()
                    page.keyboard.press("ArrowDown")
                    expect(form.get_by_label("Orange", exact=True)).to_be_checked()
                if not multi:
                    page.keyboard.press("Enter")
                    expect(apply).to_be_focused()
                assert writes == [] and not backend.position_keys
                assert form.evaluate("""el => [el,...el.querySelectorAll('button,label,legend,fieldset,span')].every(
                    e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth + 1)""")
                with page.expect_response(lambda r:r.url.endswith("/position")) as submitted:
                    (apply.tap if width == 390 else apply.click)()
                assert submitted.value.json()["confirmed"]
                expect(card).to_be_hidden(timeout=10000)
                assert len(writes) == 1
                expected = ["Down","Space","Down","Space","Tab"] if multi else ["Down","Enter"] if width==390 else ["Down","Down","Enter"]
                assert backend.position_keys == expected, backend.position_keys
                if second:
                    old = second.locator("#terminal-position")
                    with second.expect_response(lambda res: res.url.endswith("/position")) as pending:
                        old.locator("[type=submit]").click()
                    assert pending.value.status == 409
                    expect(old.locator("[type=submit]")).to_be_disabled()
                    assert backend.position_keys == expected and len(writes) == 2
                    assert writes[0]["request_id"] != writes[1]["request_id"]
                    second.close()
                assert not backend.sent and not backend.keys
                page.close()
                if multi and width in (390, 1440):
                    backend.live = True
                    data = client.get("/api/panes/%254/tail?color=1").json()
                    data["cursor_menu_notice"] = terminal_selection.from_evidence(backend.read().evidence(), False)
                    reader = open_chat(browser, client, "%4", width, writes=writes, frozen_tail=data, passive=True)
                    expect(reader.locator("#terminal-position")).to_be_hidden()
                    expect(reader.locator("#cursor-chat ol")).to_be_hidden()
                    reader.get_by_role("button",name="展开实时终端和按键").click()
                    expect(reader.locator("#live-keys-nav")).to_be_visible()
                    assert not backend.sent and not backend.keys
                    reader.close()
                client.close()
            print(f"{width}px pass", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
