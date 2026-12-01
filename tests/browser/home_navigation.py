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
            job = {}
            batch = {}
            inventory = [{"name":"codex","installed":True,"version":"1.2.3","upgrade":True},
                         {"name":"hermes","installed":True,"version":"2.0.0","upgrade":False}]
            inventory.append({"name":"kimi","installed":True,"version":"","upgrade":False,"probe_error":"版本检测超时"})
            def route(req):
                url = urlsplit(req.request.url)
                if url.path == "/api/hosts":
                    return req.fulfill(json={"hosts":[{"id":"test-node","name":"Test node",
                        "panes":[{"id":"test-node~%99","provider":"codex","session":"test","title":"A"*100},
                                 {"id":"test-node~%100","provider":"codex","session":"other"},
                                 {"id":"test-node~%101","provider":"hermes","session":"hermes"}]}]})
                if url.path == "/api/hosts/test-node/harnesses":
                    if req.request.method == "POST":
                        writes.append(req.request.post_data_json)
                        job.update(running=True,name="codex",phase="install",output="Downloading 27%")
                        return req.fulfill(json=job)
                    if url.query == "refresh=1":
                        inventory[-1] = {"name":"kimi","installed":True,"version":"2.8.1","upgrade":True}
                    return req.fulfill(json={"items":inventory,"job":job,"batch":batch})
                if url.path.endswith("/restart-batch"):
                    targets = req.request.post_data_json["panes"]
                    writes.append([t["pane"] for t in targets])
                    assert len({t["provider"] for t in targets}) == 1
                    batch.update(provider=targets[0]["provider"],total=len(targets),done=len(targets),results=[
                        {"pane":t["pane"],"status":"skipped","detail":"忙碌"} for t in targets])
                    return req.fulfill(json=batch)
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
            kimi = panel.get_by_role("group", name="kimi 会话管理")
            expect(kimi).to_contain_text("版本检测超时")
            kimi.get_by_role("button",name="重新检测").click()
            expect(kimi.get_by_role("button",name="升级")).to_be_enabled()
            expect(kimi).to_contain_text("2.8.1")
            expect(kimi.get_by_role("button",name="全部重启续聊")).to_have_count(0)
            codex = panel.get_by_role("group",name="codex 会话管理")
            button = codex.get_by_role("button",name="升级",exact=True)
            expect(button).to_be_enabled()
            page.once("dialog",lambda dialog:dialog.dismiss())
            button.click()
            assert not writes
            picker = panel.get_by_label("codex 对话")
            picker.select_option("test-node~%100")
            picker.evaluate("e=>window.originalPicker=e")
            page.once("dialog",lambda dialog:dialog.accept())
            button.click()
            expect(panel.locator("#harness-log")).to_have_text("Downloading 27%")
            refresh = panel.get_by_role("button",name="刷新版本")
            refresh.focus()
            job["output"] = "Downloading 73%"
            expect(panel.locator("#harness-log")).to_have_text("Downloading 73%",timeout=10000)
            expect(refresh).to_be_focused()
            assert picker.evaluate("e=>e===window.originalPicker && e.value==='test-node~%100'")
            job.update(running=False,phase="verify",previous="1.2.3",current="1.2.4")
            panel.get_by_role("button",name="刷新版本").click()
            expect(picker).to_be_enabled()
            picker.select_option("test-node~%99")
            restart = panel.locator('.harness-row:has(select[aria-label="codex 对话"])').get_by_role("button",name="重启续聊",exact=True)
            expect(restart).to_be_enabled()
            page.once("dialog",lambda dialog:dialog.accept())
            restart.click()
            expect(page.locator("#harness-status")).to_contain_text("original-session")
            expect(panel.get_by_role("link",name="打开原对话")).to_have_attribute("href","/?pane=test-node~%2599")
            assert writes == [{"name":"codex","version":"1.2.3"}, "/api/panes/test-node~%2599/restart-resume"]
            dialogs = []
            def accept(dialog):
                dialogs.append(dialog.message)
                dialog.accept()
            page.once("dialog",accept)
            codex.get_by_role("button", name="全部重启续聊（2）").click()
            assert "Test node" in dialogs[-1] and "2 个 codex" in dialogs[-1]
            expect(panel.locator("#harness-batch")).to_contain_text("已处理 2/2")
            expect(panel.locator("#harness-progress")).to_have_attribute("value","2")
            everyone = panel.get_by_role("group",name="hermes 会话管理").get_by_role("button",name="全部重启续聊（1）")
            page.once("dialog",lambda dialog:dialog.dismiss())
            everyone.click()
            assert len(writes)==3
            page.once("dialog",lambda dialog:dialog.accept())
            everyone.click()
            expect(panel.locator("#harness-batch")).to_contain_text("hermes · 已处理 1/1")
            expect(panel.locator("#harness-results")).to_contain_text("忙碌")
            assert writes[-2:]==[["%99","%100"],["%101"]]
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
