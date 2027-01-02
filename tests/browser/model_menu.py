"""The model menu says what the agent answered: switched, refused, or only sent."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_chat_handoff import Fixture
from tests.test_federation import federation_app, memory_stores

LEVELS = ["low", "medium", "high"]


def main():
    client = TestClient(federation_app(Fixture(), *memory_stores()))
    client.post("/login", data={"password": "unit-test-admin-password"})
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            page = browser.new_page(viewport={"width": width, "height": 840}, has_touch=width == 390)
            now, asked, errors = {"model": "gpt-a", "effort": "medium"}, [], []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def route(req):
                url, method = urlsplit(req.request.url), req.request.method
                if url.path.endswith("/models"):
                    return req.fulfill(json={
                        "provider": "codex", "provider_label": "OpenAI", "current": now["model"], "current_provider": "",
                        "current_effort": now["effort"], "current_preset": "", "presets": ["gpt-a", "gpt-b"], "groups": [],
                        "efforts": {"gpt-a": LEVELS, "gpt-b": LEVELS}, "catalog_source": "host_cache",
                        "native_picker": True, "picker_only": False, "template": "/model {model}"})
                if url.path.endswith("/model") and method == "POST":
                    body = req.request.post_data_json
                    asked.append(body)
                    if body["model"] == "gpt-b" and len(asked) == 1:
                        return req.fulfill(status=409, json={"detail": "codex 没有切换：Model 'gpt-b' is unavailable."})
                    if body.get("effort") == "low":
                        return req.fulfill(json={"status": "sent", "command": "/model gpt-b --reasoning=low", "model": body["model"]})
                    now.update(model=body["model"], effort=body.get("effort") or now["effort"])
                    return req.fulfill(json={"status": "applied", "command": "/model x", "model": body["model"], "effort": now["effort"]})
                if url.path in ("/", "/api/hosts") or url.path.startswith("/assets/") or url.path.endswith("/transcript"):
                    response = client.request(method, url.path, params=url.query)
                    return req.fulfill(status=response.status_code, body=response.content,
                                       content_type=response.headers["content-type"])
                return req.fulfill(json={"panes": [], "items": [], "messages": [], "prefs": {}})
            page.route("**/*", route)
            page.route_web_socket("**/*", lambda _: None)
            page.goto("http://tmuxweb.test/?pane=%254", wait_until="domcontentloaded")
            toggle, menu, current = page.locator("#model-toggle"), page.locator("#model-menu"), page.locator("#model-current")
            toast = page.locator("#toast")

            def pick(model=None, effort=None):
                if width == 390: page.locator("#composer-plus").click()
                toggle.click()
                expect(menu).to_be_visible()
                target = menu.locator(f'.model-effort[data-effort="{effort}"]') if effort else menu.locator(f'.model-item[data-model="{model}"]')
                if not target.is_visible():
                    menu.locator(".model-group-head").first.click()
                expect(target).to_be_visible()
                assert menu.evaluate("e=>e.getBoundingClientRect().right<=innerWidth+1&&e.getBoundingClientRect().left>=-1")
                target.click()

            if width == 390: page.locator("#composer-plus").click()
            toggle.click()
            menu.locator(".model-group-head").first.click()
            expect(menu.locator(".model-item.is-current")).to_have_text("gpt-a")
            expect(menu.locator(".model-effort.is-current")).to_have_text("medium")
            page.keyboard.press("Escape")
            # Refused: the agent's own words, and the current model does not move.
            pick("gpt-b")
            expect(toast).to_contain_text("Model 'gpt-b' is unavailable.")
            expect(current).to_contain_text("gpt-a")
            # Confirmed: named at once, with its reasoning level.
            pick("gpt-b")
            expect(toast).to_contain_text("已切换到 gpt-b")
            expect(current).to_contain_text("gpt-b · medium")
            pick(effort="high")
            expect(toast).to_contain_text("已切换到 gpt-b · high")
            expect(current).to_contain_text("gpt-b · high")
            assert asked[-1] == {"model": "gpt-b", "provider": "", "effort": "high"}, asked
            # Typed but not answered yet: say so instead of claiming a switch.
            pick(effort="low")
            expect(toast).to_contain_text("终端还没有确认")
            expect(current).to_contain_text("gpt-b · high")
            assert not errors, errors
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
            page.close()
            print(f"{width}px pass", flush=True)
        browser.close()
    client.close()


if __name__ == "__main__":
    main()
