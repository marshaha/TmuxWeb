"""Clicking a project count chooses among matching panes before navigating."""
from pathlib import Path
import sys
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_federation import make_client


def main():
    client, _, _ = make_client()
    client.post("/login", data={"password": "unit-test-admin-password"})
    panes = [dict(id=f"%{n}", number=n, session=f"task-{n}", command="codex", provider="codex",
                  title=f"worker {n}", window="0") for n in range(1, 10)]
    remote = dict(panes[5], id="robo~%6", prefix="robo", title="longremote"*12)
    panes[5] = remote
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            page = browser.new_page(viewport={"width": width, "height": 844}, service_workers="block",
                                    has_touch=width==390)
            busy = {pane["id"] for pane in panes[:6]}

            def route(r):
                url = urlsplit(r.request.url)
                path = unquote(url.path)
                if path == "/" or path.startswith("/assets/"):
                    res = client.get(path)
                    return r.fulfill(status=res.status_code, body=res.content,
                                     content_type=res.headers.get("content-type", "text/plain"))
                if path == "/api/hosts":
                    return r.fulfill(json={"hosts":[{"id":"localhost","name":"Local","panes":[p for p in panes if p!=remote]},
                                                    {"id":"robo","name":"Robo","panes":[remote]}]})
                if path == "/api/pane-projects":
                    return r.fulfill(json={"names":["private"],"memberships":{"%9":["private"]}})
                if path == "/api/panes/status":
                    return r.fulfill(json={"panes":[{"id":p["id"],"status":"busy" if p["id"] in busy else "idle",
                        "needs_input":p["id"] in ("%7","%9"),"prompt":{"kind":"notice","title":"fixture"}}
                        for p in panes]})
                return r.fulfill(json={"panes":[], "messages":[], "items":[], "prefs":{}, "favorites":[]})

            page.route("**/*", route)
            page.route_web_socket("**/*", lambda _: None)
            page.goto("http://tmuxweb.test/?pane=%258")
            expect(page.locator("#selected-number")).to_have_text("#8")
            def sidebar():
                if page.locator("#menu").is_visible():
                    page.locator("#menu").click()
            sidebar()
            page.locator("#project-view").click()
            group = page.locator('details[data-tree="project:"]')
            trigger = group.get_by_role("button", name="6 运行中", exact=True)
            trigger.click()
            dialog = page.get_by_role("dialog", name="未归入项目 · 运行中（6）")
            expect(dialog).to_be_visible()
            expect(dialog.locator("[data-choice]")).to_have_count(6)
            expect(page.locator("#selected-number")).to_have_text("#8")
            assert parse_qs(urlsplit(page.url).query)["pane"] == ["%8"]
            assert group.get_attribute("open") is None
            assert dialog.evaluate("""d=>[d,...d.querySelectorAll('button,h2,strong,small')].every(
                e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1)""")
            page.keyboard.press("Escape")
            expect(page.locator("#project-picker")).to_be_hidden()
            expect(trigger).to_be_focused()
            trigger.click()
            if width==390:
                busy.remove("%2")
                expect(page.locator("#project-picker-title")).to_have_text("未归入项目 · 运行中（5）", timeout=22000)
                expect(page.locator('#project-picker [data-choice="%2"]')).to_have_count(0)
            row=page.locator('#project-picker [data-choice="robo~%6"]')
            expect(row).to_contain_text("Robo · robo#6")
            row.tap() if width==390 else row.click()
            expect(page.locator("#project-picker")).to_be_hidden()
            expect(page.locator("#selected-number")).to_contain_text("robo#6")
            sidebar()
            group.get_by_role("button",name="1 等你", exact=True).click()
            expect(page.locator("#selected-number")).to_have_text("#7")
            expect(page.locator("#project-picker")).to_be_hidden()
            page.close()
            print(f"{width}px pass",flush=True)
        browser.close()
    client.close()


if __name__ == "__main__":
    main()
