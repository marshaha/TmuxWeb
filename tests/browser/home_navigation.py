"""The Home → Chat and Home → Settings controls work even on an empty installation."""
from pathlib import Path
import sys
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_federation import make_client


def main():
    client, _, _ = make_client()
    client.post("/login",data={"password":"unit-test-admin-password"})
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":844}, has_touch=width==390,
                                    service_workers="block")
            base = "http://tmuxweb.test"
            writes = []
            def route(req):
                url = urlsplit(req.request.url)
                if url.path == "/api/hosts":
                    return req.fulfill(json={"hosts":[{"id":"test-node","name":"Test node",
                        "panes":[{"id":"test-node~%99","provider":"codex","session":"test","title":"A"*100}]}]})
                if url.path == "/api/hosts/test-node/harnesses":
                    if req.request.method == "POST":
                        writes.append(req.request.post_data_json)
                        return req.fulfill(json={"running":True})
                    return req.fulfill(json={"items":[{"name":"codex","installed":True,"version":"1.2.3","upgrade":True}]})
                if url.path.endswith("/restart-resume"):
                    writes.append(url.path)
                    return req.fulfill(json={"session_id":"original-session"})
                if url.path in ("/","/home","/api/settings","/api/plugins") or url.path.startswith("/assets/"):
                    response = client.get(url.path,params=url.query)
                    return req.fulfill(status=response.status_code,body=response.content,
                                       content_type=response.headers.get("content-type","text/plain"))
                return req.fulfill(json={"hosts":[],"panes":[],"items":[],"prefs":{},"recent":[],"favorites":[],"cards":[]})
            page.route("**/*",route)
            page.route_web_socket("**/*",lambda _:None)
            def on_console():
                page.wait_for_function("typeof document.getElementById('model-toggle')?.onclick === 'function'")
                expect(page).to_have_url(base+"/")
                expect(page.locator("#empty")).to_be_visible()
            page.goto(base+"/")
            on_console()
            page.reload()
            on_console()
            page.goto(base+"/home")
            panel = page.locator("#harness-panel")
            panel.locator("summary").click()
            page.locator("#harness-host").select_option("test-node")
            button = panel.get_by_role("button",name="升级",exact=True)
            expect(button).to_be_enabled()
            page.once("dialog",lambda dialog:dialog.dismiss())
            button.click()
            assert not writes
            page.once("dialog",lambda dialog:dialog.accept())
            button.click()
            restart = panel.get_by_role("button",name="重启续聊")
            expect(restart).to_be_enabled()
            page.once("dialog",lambda dialog:dialog.accept())
            restart.click()
            expect(page.locator("#harness-status")).to_contain_text("original-session")
            expect(panel.get_by_role("link",name="打开原对话")).to_have_attribute("href","/?pane=test-node~%2599")
            assert writes == [{"name":"codex","version":"1.2.3"}, "/api/panes/test-node~%2599/restart-resume"]
            for control in panel.locator("summary,select,button").all():
                assert control.evaluate("e=>e.getBoundingClientRect().right<=innerWidth && (e.tagName==='SELECT'||e.scrollWidth<=e.clientWidth+1)")
            panel.locator("summary").click()
            if width<=860:
                page.locator("#side-open").click()
            sidebar = page.locator("#sidebar")
            settings = sidebar.get_by_role("button",name="设置",exact=True)
            settings.click()
            expect(page.locator("#ts-dialog")).to_be_visible()
            version=page.locator("#ts-version")
            expect(version).to_have_text("TmuxWeb v"+client.get("/api/version").json()["release"])
            expect(page.get_by_role("dialog",name="设置",exact=True)).to_be_visible()
            assert version.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth")
            page.locator('[aria-controls="ts-plugin-panel"]').click()
            plugin=page.locator('#ts-plugins [data-plugin="agent"]')
            expect(plugin.locator(".ts-plugin-name")).to_have_text("WebSocket Transport")
            expect(plugin.get_by_role("switch")).to_have_accessible_name("停用 WebSocket Transport")
            expect(page.locator('#ts-plugins [data-plugin="example"]')).to_have_count(0)
            assert plugin.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth")
            expect(page).to_have_url(base+"/home")
            page.locator("#ts-close").click()
            expect(page.locator("#ts-dialog")).not_to_be_visible()
            assert settings.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            chat = sidebar.get_by_role("link",name="聊天",exact=True)
            assert chat.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            chat.click()
            on_console()
            page.close()
            print(f"{width}px pass",flush=True)
        browser.close()
    client.close()

if __name__=="__main__":
    main()
