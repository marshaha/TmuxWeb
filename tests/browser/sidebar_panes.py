"""Exercise compact project rows, direct pane selection, rename and session creation."""
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_federation import make_client


def main():
    client, _, _ = make_client()
    client.post("/login", data={"password": "unit-test-admin-password"})
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            rows = [dict(id=f"%{n}", number=n, session="sample", window="0" if n==4 else "1",
                         window_name="work", index=str(n), command="bash", title="worker-"+str(n),
                         host_id="localhost", path="/work") for n in (4,5,6)]
            rows[0]["custom_name"] = "long-alias-"*7
            page = browser.new_page(viewport={"width": width, "height": 844},
                                    has_touch=width==390, service_workers="block")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            def route(r):
                path = unquote(urlsplit(r.request.url).path)
                if path == "/" or path.startswith("/assets/"):
                    res = client.get(path)
                    return r.fulfill(status=res.status_code, body=res.content,
                                     content_type=res.headers.get("content-type", "text/plain"))
                if path == "/api/hosts":
                    return r.fulfill(json={"hosts":[{"id":"localhost","name":"Local","panes":rows},
                        {"id":"peer","name":"Peer","panes":[]}]})
                if path == "/api/pane-projects":
                    return r.fulfill(json={"names":["sample"],"memberships":{"%4":["sample"],"%5":["sample"]}})
                if path == "/api/panes/%4/name":
                    rows[0]["custom_name"] = r.request.post_data_json["name"]
                    return r.fulfill(json={"custom_name":rows[0]["custom_name"]})
                if path == "/api/panes/%4/windows":
                    assert r.request.post_data_json["name"] == "shell"
                    rows.append(dict(rows[1], id="%40", number=40, window="2"))
                    return r.fulfill(status=201, json={"session":{"session":"sample"},"panes":rows[-1:]})
                return r.fulfill(json={"panes":[], "messages":[], "items":[], "prefs":{}, "favorites":[]})

            page.route("**/*", route)
            page.route_web_socket("**/*", lambda _: None)
            page.goto("http://tmuxweb.test/?pane=%255")
            expect(page.locator("#selected-number")).to_have_text("#5")

            def sidebar():
                if page.locator("#menu").is_visible() and not page.locator("#sidebar").evaluate('e=>e.classList.contains("open")'):
                    page.locator("#menu").click()

            def pitch(selector):
                # Measure rendered borders so nested grids and collapsing margins both count.
                items=page.locator(selector)
                expect(items.nth(1)).to_be_visible()
                return items.evaluate_all("""els=>{
                    const [a,b]=els.slice(0,2).map(e=>e.getBoundingClientRect());
                    return {gap:b.top-a.bottom, height:a.height};
                }""")

            sidebar()
            for tree in page.locator("#pane-list > details[open]").all():
                tree.locator(":scope > summary").click()
            hosts=pitch("#pane-list > .tree-host > summary")
            page.locator("#project-view").click()
            group = page.locator('[data-tree="project:sample"]')
            projects=pitch("#pane-list > .project-group > summary")
            group.locator("summary").click()
            members=pitch('[data-tree="project:sample"] .project-pane > .pane')
            assert group.evaluate("""group=>{
                const header=group.querySelector('summary').getBoundingClientRect();
                return [...group.querySelectorAll('.project-pane')].every(member=>{
                    const row=member.getBoundingClientRect();
                    return Math.abs(row.left-header.left-16)<1 && Math.abs(row.right-header.right)<1;
                });
            }""")
            scroll = group.locator(".member-scroll").first
            expect(scroll).to_be_visible()
            expect(group.locator(".member-ref").first).to_have_text("#4")
            expect(group.locator(".member-ref").first).to_have_css("font-variant-numeric","tabular-nums")
            expect(scroll).to_have_css("scrollbar-width","none")
            assert scroll.evaluate("""e=>{
                e.scrollLeft=100;
                const b=e.closest('button'),row=b.parentElement, action=row.lastElementChild;
                return e.scrollLeft>0 && b.offsetHeight<=46 && e.getBoundingClientRect().right<=action.getBoundingClientRect().left+1
                    && action.getBoundingClientRect().right<=innerWidth;
            }""")
            page.locator("#host-view").click()
            for selector in ('[data-tree="localhost"]', '[data-tree="localhost/sample"]'):
                tree = page.locator(selector)
                if tree.get_attribute("open") is None:
                    tree.locator(":scope > summary").click()
            expect(page.locator("details.tree-window")).to_have_count(1)
            window = page.locator('details.tree-window')
            if window.get_attribute('open') is None:
                window.locator(':scope > summary').click()
            leaves=pitch('details.tree-window > .tree-children > .pane')
            assert all(row["gap"] == 1 for row in (hosts,projects,members,leaves)), (hosts,projects,members,leaves)
            assert hosts["height"] == projects["height"] == (44 if width==390 else 32), (hosts,projects)
            assert members["height"] >= (44 if width==390 else 32)
            page.locator('.single-window [data-pane="%4"]').click()
            expect(page.locator("#selected-number")).to_have_text("#4")
            page.locator("#selected-title").dblclick()
            page.locator("#fd-input").fill("发布验收")
            page.locator("#fd-ok").click()
            expect(page.locator("#selected-title")).to_have_text("发布验收")
            sidebar()
            expect(page.locator('.single-window [data-pane="%4"]')).to_contain_text("发布验收")
            add = page.locator('[data-new-pane="%4"]')
            add.click()
            expect(page.locator("#session-host-label")).to_contain_text("sample")
            page.locator("#session-create").click()
            expect(page.locator("#selected-number")).to_have_text("#40")
            assert not errors, errors
            page.close()
            print(f"{width}px pass",flush=True)
        browser.close()
    client.close()


if __name__ == "__main__":
    main()
