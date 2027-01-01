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
            sidebar_errors = []
            page.on("pageerror", lambda error: sidebar_errors.append(str(error)) if "projectPaneRef" in str(error) else None)
            writes = []
            access_modes = []
            grants = {}
            attempts = []
            version_reads = []
            job = {}
            batch = {}
            inventory = [{"name":"codex","installed":True,"version":"1.2.3","upgrade":True},
                         {"name":"hermes","installed":True,"version":"2.0.0","upgrade":False}]
            inventory.append({"name":"kimi","installed":True,"version":"","upgrade":False,"probe_error":"版本检测超时"})
            def route(req):
                url = urlsplit(req.request.url)
                # Simulate a returning browser with the pre-projectPaneRef toolbar
                # cached at the old immutable URL.
                if url.path == "/assets/sidebar-toolbar.js" and url.query == "v=3":
                    toolbar = client.get(url.path).text
                    return req.fulfill(content_type="text/javascript",
                                       body=toolbar + "\ndelete window.TmuxSidebar.projectPaneRef;")
                if url.path == "/api/home/search":
                    assert "syntax=shared" in url.query
                    return req.fulfill(json={"mode":"all","messages":[{"snippet":"先唤醒 <img> 后休眠","pane":"%1"}]})
                if url.path == "/api/harness-releases":
                    version_reads.append(url.query)
                    return req.fulfill(json={"codex":{"version":"1.2.4"}, "hermes":{"version":"2.0.0"},
                                             "kimi":{"unavailable":True}})
                if url.path == "/api/pane-projects":
                    return req.fulfill(json={"names":["回归"],"memberships":{"test-node~%100":["回归"]}})
                if url.path == "/api/hosts":
                    return req.fulfill(json={"hosts":[{"id":"test-node","name":"Test node",
                        "panes":[{"id":"test-node~%99","provider":"codex","number":61,"session":"test","title":"A"*100},
                                 {"id":"test-node~%100","provider":"codex","number":125,"session":"other","custom_name":"編譯服務"},
                                 {"id":"test-node~%101","provider":"hermes","number":618,"search_aliases":["old#32"],"session":"hermes"}]}]})
                if url.path == "/api/hosts/test-node/harnesses":
                    if req.request.method == "POST":
                        writes.append(req.request.post_data_json)
                        job.update(ticket='job-a',running=True,name="codex",phase="install",output="Downloading 27%")
                        return req.fulfill(json=job)
                    if url.query == "refresh=1":
                        inventory[-1] = {"name":"kimi","installed":True,"version":"2.8.1","upgrade":True}
                    return req.fulfill(json={"items":inventory,"job":job,"batch":batch})
                if url.path.endswith("/restart-batch"):
                    access_modes.append(req.request.post_data_json.get("full_access"))
                    targets = req.request.post_data_json["panes"]
                    writes.append([t["pane"] for t in targets])
                    assert len({t["provider"] for t in targets}) == 1
                    batch.update(provider=targets[0]["provider"],total=len(targets),done=len(targets),results=[
                        ({"pane":t["pane"],"status":"resumed","detail":"核对聊天室授权"}
                         if t["pane"] == "%100" else
                         {"pane":t["pane"],"status":"skipped","detail":"忙碌"}) for t in targets])
                    return req.fulfill(json=batch)
                if url.path.endswith("/restart-resume"):
                    access_modes.append(req.request.post_data_json.get("full_access"))
                    writes.append(url.path)
                    return req.fulfill(json={"session_id":"original-session"})
                if url.path == "/api/ext-bots/dot/relay":
                    if req.request.method=="PUT":
                        data=req.request.post_data_json
                        target=data["target"]
                        attempts.append(target)
                        assert target in ("#618","#125","#61") and data["tools"] in (["send_agent","send_file"],[])
                        if target=="#125" and attempts.count(target)==1:
                            return req.fulfill(status=409,json={"detail":"目标已变化"})
                        if data["tools"]:
                            grants[target]=dict(data,provider="hermes" if target=="#618" else "codex")
                        else:
                            grants.pop(target,None)
                    return req.fulfill(json={"agents":list(grants.values())})
                if url.path.startswith("/api/ext-bots"):
                    response = client.request(req.request.method, url.path, content=req.request.post_data_buffer,
                                              headers={"Content-Type":"application/json"})
                    return req.fulfill(status=response.status_code,body=response.content,
                                       content_type=response.headers.get("content-type","text/plain"))
                if url.path in ("/","/grid","/home","/api/settings","/api/plugins") or url.path.startswith("/assets/"):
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
            for path in ("/", "/grid", "/home"):
                page.goto(base+path)
                sidebar = page.locator("#sidebar")
                if width <= (860 if path != "/" else 760):
                    opener = page.locator("#menu" if path=="/" else "#side-open")
                    if opener.is_visible(): opener.click()
                settings = sidebar.get_by_role("button",name="设置",exact=True)
                expect(sidebar.locator("#pane-count")).to_have_text("1 host · 3 panes")
                expect(sidebar.locator('[aria-current="page"]')).to_have_attribute("href",path)
                sidebar.locator("#project-view").click()
                assert not sidebar_errors, (path, width, sidebar_errors)
                group = sidebar.locator("details").filter(has=page.locator("summary").filter(has_text="回归")).first
                expect(group).to_be_visible()
                page.reload()
                if width <= (860 if path != "/" else 760) and opener.is_visible():
                    opener.click()
                expect(sidebar.locator("#project-view")).to_have_attribute("aria-pressed","true")
                expect(group).to_be_visible()
                if group.get_attribute("open") is None:
                    group.locator(":scope > summary").click()
                expect(group.locator('button[data-pane="test-node~%100"]')).to_be_visible()
                expect(sidebar.locator('details[data-tree="test-node"]')).to_have_count(0)
                if path != "/":
                    sidebar.locator("#pane-search").fill('codex ot*er')
                    expect(group.locator("button[data-pane]")).to_have_count(1)
                    clear = sidebar.get_by_role("button", name="清空搜索", exact=True)
                    clear.tap() if width == 390 else clear.click()
                    expect(sidebar.locator("#pane-search")).to_have_value("")
                    expect(sidebar.locator("#pane-search")).to_be_focused()
                    expect(clear).to_be_hidden()
                assert not sidebar_errors, (path, width, sidebar_errors)
                sidebar.locator("#host-view").click()
                expect(settings).to_be_visible()
                assert settings.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                settings.click()
                expect(page.get_by_role("dialog",name="设置",exact=True)).to_be_visible()
                expect(page.locator("#harness-panel")).not_to_have_attribute("open","")
                if path != "/home": page.locator("#ts-close").click()
            panel = page.locator("#harness-panel")
            menu=page.locator("#ts-menu")
            back=page.locator("#ts-back")
            def navigate(name):
                if width==390 and back.is_visible():
                    back.click()
                trigger=page.locator(f"#ts-{name}-toggle")
                trigger.click()
                expect(page.locator(f"#ts-{name}-panel")).to_be_visible()
                expect(page.locator(".ts-panel:visible")).to_have_count(1)
                expect(trigger).to_have_attribute("aria-current","page")
                if width==390:
                    expect(menu).to_be_hidden()
                    expect(back).to_be_visible()
                else:
                    expect(menu).to_be_visible()
                    assert menu.bounding_box()["x"]+menu.bounding_box()["width"]<=page.locator("#ts-form").bounding_box()["x"]+1
            expect(menu).to_be_visible()
            expect(menu.locator("[aria-controls]")).to_have_count(11)
            assert menu.evaluate("e=>[...e.querySelectorAll('button')].every(b=>b.scrollWidth<=b.clientWidth+1 && b.scrollHeight<=b.clientHeight+1)")
            if width==390:
                expect(page.locator("#ts-form")).to_be_hidden()
                navigate("io")
                page.locator('[data-ts-tab="import"]').click()
                page.set_viewport_size({"width":844,"height":390})
                expect(menu).to_be_visible()
                expect(back).to_be_hidden()
                expect(page.locator("#ts-import")).to_be_visible()
                page.set_viewport_size({"width":390,"height":844})
                expect(menu).to_be_hidden()
                expect(page.locator("#ts-import")).to_be_visible()
                back.click()
                expect(page.locator("#ts-io-toggle")).to_be_focused()
            else:
                expect(page.locator("#ts-theme-panel")).to_be_visible()
            for name in ("theme","direct","session","pw","io","child","tunnel"):
                navigate(name)
                assert page.locator(".ts-panel:visible").evaluate("""p=>[p,...p.querySelectorAll('a,button,label')].every(
                    n=>!n.clientWidth || n.scrollWidth<=n.clientWidth+1 && n.scrollHeight<=n.clientHeight+1)"""), (name,width)
            assert not version_reads
            navigate("harness")
            page.locator("#harness-host").select_option("test-node")
            kimi = panel.get_by_role("group", name="kimi 会话管理")
            expect(kimi).to_contain_text("版本检测超时")
            kimi.get_by_role("button",name="重新检测").click()
            expect(kimi.get_by_role("button",name="升级")).to_be_enabled()
            expect(kimi).to_contain_text("2.8.1")
            expect(kimi.get_by_role("button",name="全部重启续聊")).to_have_count(0)
            codex = panel.get_by_role("group",name="codex 会话管理")
            button = codex.get_by_role("button",name="升级",exact=True)
            expect(codex).to_contain_text("当前 1.2.3 · 最新 1.2.4")
            expect(kimi).to_contain_text("当前 2.8.1 · 最新 暂不可用")
            expect(panel.get_by_role("group",name="hermes 会话管理").get_by_role("button",name="已是最新")).to_be_disabled()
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
            preview = panel.locator("#harness-preview")
            expect(preview).to_have_attribute("data-state","running")
            refresh = panel.get_by_role("button",name="刷新版本")
            refresh.focus()
            job["output"] = "Downloading 73%"
            expect(panel.locator("#harness-log")).to_have_text("Downloading 73%",timeout=3000)
            expect(refresh).to_be_focused()
            assert picker.evaluate("e=>e===window.originalPicker && e.value==='test-node~%100'")
            navigate("theme")
            expect(panel).not_to_have_attribute("open","")
            navigate("harness")
            expect(panel.locator('#harness-log')).to_have_text('Downloading 73%')
            job.update(running=False,phase="verify",previous="1.2.3",current="1.2.4")
            expect(preview).to_have_attribute("data-state","done",timeout=3000)
            navigate("theme")
            expect(panel).not_to_have_attribute("open","")
            navigate("harness")
            expect(picker).to_be_visible()
            expect(preview).to_be_hidden()
            job.clear()
            job.update(ticket='job-b',running=True,name='kimi',phase='install',output='')
            refresh.click()
            expect(preview).to_have_attribute("data-state","running")
            expect(preview).to_contain_text("等待命令输出")
            job["output"] = "Downloading Kimi 54%"
            expect(panel.locator("#harness-log")).to_have_text("Downloading Kimi 54%",timeout=3000)
            job.update(running=False,error='下载中断',output='fixture error')
            expect(preview).to_have_attribute("data-state","failed")
            expect(preview).to_contain_text("下载中断")
            expect(picker).to_be_enabled()
            picker.select_option("test-node~%99")
            restart = panel.locator('.harness-row:has(select[aria-label="codex 对话"])').get_by_role("button",name="重启续聊",exact=True)
            expect(restart).to_be_enabled()
            permissions = panel.get_by_label("codex 重启权限")
            expect(permissions).to_have_value("")
            permissions.select_option("yolo")
            page.once("dialog",lambda dialog:dialog.accept())
            restart.click()
            expect(page.locator("#harness-status")).to_contain_text("original-session")
            expect(panel.get_by_role("link",name="打开原对话")).to_have_attribute("href","/?pane=test-node~%2599")
            assert writes == [{"name":"codex","version":"1.2.3"}, "/api/panes/test-node~%2599/restart-resume"]
            assert access_modes == [True]
            permissions.select_option("normal")
            dialogs = []
            def accept(dialog):
                dialogs.append(dialog.message)
                dialog.accept()
            page.once("dialog",accept)
            codex.get_by_role("button", name="全部重启续聊（2）").click()
            assert "Test node" in dialogs[-1] and "2 个 codex" in dialogs[-1]
            expect(panel.locator("#harness-batch")).to_contain_text("已处理 2/2")
            expect(panel.locator("#harness-progress")).to_have_attribute("value","2")
            expect(panel.locator("#harness-results")).to_contain_text("核对聊天室授权")
            everyone = panel.get_by_role("group",name="hermes 会话管理").get_by_role("button",name="全部重启续聊（1）")
            page.once("dialog",lambda dialog:dialog.dismiss())
            everyone.click()
            assert len(writes)==3
            page.once("dialog",lambda dialog:dialog.accept())
            everyone.click()
            expect(panel.locator("#harness-batch")).to_contain_text("hermes · 已处理 1/1")
            expect(panel.locator("#harness-results")).to_contain_text("忙碌")
            assert writes[-2:]==[["%99","%100"],["%101"]]
            assert access_modes == [True, False, None], access_modes
            for control in panel.locator("summary,select,button").all():
                assert control.evaluate("e=>e.getBoundingClientRect().right<=innerWidth && (e.tagName==='SELECT'||e.scrollWidth<=e.clientWidth+1)")
            navigate("theme")
            if width==390: back.click()
            version=page.locator("#ts-version")
            expect(version).to_have_text("TmuxWeb v"+client.get("/api/version").json()["release"])
            expect(page.get_by_role("dialog",name="设置",exact=True)).to_be_visible()
            assert version.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth")
            navigate("plugin")
            plugin=page.locator('#ts-plugins [data-plugin="agent"]')
            expect(plugin.locator(".ts-plugin-name")).to_have_text("WebSocket Transport")
            expect(plugin.get_by_role("switch")).to_have_accessible_name("停用 WebSocket Transport")
            expect(page.locator('#ts-plugins [data-plugin="example"]')).to_have_count(0)
            assert plugin.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth")
            # Only credentials are one-time. The guide can be safely copied and reopened.
            navigate("bots")
            expect(page.locator("#ts-bots")).to_contain_text("还没有登记外部机器人")
            page.locator("#ts-bot-new").click()
            mail_option=page.locator("#ts-new-mail-toggle")
            expect(mail_option).to_have_attribute("aria-checked","false")
            expect(page.locator("#ts-bot-email")).to_be_hidden()
            mail_option.click()
            page.locator("#ts-bot-add").click()
            expect(page.locator("#ts-bot-email")).to_have_attribute("aria-invalid","true")
            page.locator("#ts-bot-email").fill("ignore@example.com")
            mail_option.click()
            expect(page.locator("#ts-bot-email")).to_be_disabled()
            page.locator("#ts-bot-name").fill("Bad Name")
            page.locator("#ts-bot-add").click()
            expect(page.locator("#ts-bot-state")).to_contain_text("添加失败")
            page.locator("#ts-bot-name").fill("dot")
            page.locator("#ts-bot-webhook").fill("https://example.test/hook?key=private-url")
            page.locator("#ts-bot-add").click()
            access=page.locator("#ts-bot-access")
            expect(access).to_be_visible()
            guide = access.input_value()
            assert "Bearer <" in guide and "twbot_" not in guide and "private-url" not in guide
            assert "/bot/dot/api/requests?wait=45&chat_id=" in guide
            secret = page.locator("#ts-bot-secret")
            expect(secret).to_be_visible()
            signing_key = secret.input_value()
            assert signing_key and signing_key not in guide
            row=page.locator('#ts-bots [data-bot="dot"]')
            expect(row).to_contain_text("信箱是空的")
            key = page.locator("#ts-bot-key")
            expect(key).to_be_in_viewport()
            first_key = key.input_value()
            assert first_key.startswith("twbot_") and first_key not in guide
            assert page.locator("#ts-bot-access-box button,.ts-bot-credentials button").evaluate_all(
                """buttons=>buttons.length===4 && buttons.every(b=>b.scrollWidth<=b.clientWidth+1 &&
                    b.scrollHeight<=b.clientHeight+1 && b.getBoundingClientRect().right<=innerWidth)""")
            page.evaluate("""() => Object.defineProperty(navigator,'clipboard',{configurable:true,
                value:{writeText: async t=>{window.testCopy=t}}})""")
            page.locator("#ts-bot-key-copy").click()
            expect(page.locator("#ts-bot-copy-state")).to_contain_text("已复制密钥")
            assert page.evaluate("window.testCopy") == first_key
            page.get_by_role("button", name="复制签名密钥").click()
            expect(page.locator("#ts-bot-copy-state")).to_contain_text("已复制签名密钥")
            assert page.evaluate("window.testCopy") == signing_key
            page.locator("#ts-bot-copy").click()
            expect(page.locator("#ts-guide-state")).to_contain_text("已复制使用说明")
            assert page.evaluate("window.testCopy") == access.input_value()
            page.once("dialog",lambda dialog:dialog.dismiss())
            row.get_by_role("button",name="重置密钥").click()
            assert key.input_value() == first_key
            page.once("dialog",lambda dialog:dialog.accept())
            row.get_by_role("button",name="重置密钥").click()
            expect(page.locator("#ts-bot-state")).to_contain_text("旧密钥已失效")
            expect(key).to_be_in_viewport()
            assert key.input_value() != first_key and key.input_value() not in access.input_value()
            assert not secret.input_value() and access.input_value() == guide
            page.evaluate("() => { navigator.clipboard.writeText=async()=>{throw Error('denied')} }")
            page.locator("#ts-bot-key-copy").click()
            expect(page.locator("#ts-bot-copy-state")).to_contain_text("手动复制")
            assert key.evaluate("e=>e.selectionStart===0 && e.selectionEnd===e.value.length")
            assert row.evaluate("e=>e.getBoundingClientRect().right<=innerWidth") and access.evaluate("e=>e.getBoundingClientRect().right<=innerWidth")
            page.locator("#ts-bot-key-done").click()
            expect(key).to_have_value("")
            page.locator("#ts-open-bot-guide").click()
            expect(access).to_have_value(guide)
            page.locator("#ts-bot-copy").click()
            expect(page.locator("#ts-guide-state")).to_contain_text("手动复制")
            assert access.evaluate("e=>e.selectionStart===0 && e.selectionEnd===e.value.length")
            back.click()
            # A pre-upgrade cached directory lacks aliases. Opening must fetch a fresh one.
            page.evaluate("""() => {
                const hosts = window.TmuxSidebar.hosts;
                window.originalRoutes = structuredClone(hosts);
                delete hosts[0].panes.find(p=>p.number===618).search_aliases;
                hosts.push({kind:'fed',panes:[{number:618,provider:'codex',title:'duplicate'}]},
                    {kind:'local',panes:[{number:619,command:'bash'}]});
            }""")
            row.get_by_text("Relay 权限",exact=True).click()
            expect(row).to_contain_text("尚未授权任何会话")
            search=row.get_by_label("搜索会话")
            search.fill("61")
            expect(row.locator("[data-target]:visible")).to_have_count(2)
            search.press("Enter")
            expect(row.get_by_label("移除待选 #61",exact=True)).to_be_visible()
            row.get_by_label("移除待选 #61",exact=True).click()
            search.fill("OLD#32")
            expect(row.locator("[data-target]:visible")).to_have_count(1)
            expect(row.locator("[data-target]:visible")).to_have_value("#618")
            search.fill("#618")
            found=row.locator("[data-target]:visible")
            expect(found).to_have_count(1)
            if width==390:
                found.tap()
            else:
                found.click()
            expect(search).to_have_value("")
            expect(found).to_have_count(3)
            expect(row.locator("[data-picked-count]")).to_have_text("待授权 1 个")
            more=row.locator("[data-route-more]")
            # A late pairing must update the open filter without confusing #32 or old#320.
            search.fill("old#32")
            page.evaluate("""() => {
                const hosts = structuredClone(window.originalRoutes);
                delete hosts[0].panes.find(p=>p.number===618).search_aliases;
                hosts[0].panes.push({id:'other',number:32,provider:'codex',search_aliases:['old#320']});
                hosts.push({kind:'fed',prefix:'old',panes:[{number:32,provider:'codex'}]});
                window.TmuxSidebar.setHosts(hosts);
            }""")
            expect(found).to_have_count(0)
            expect(row.locator(".ts-targets p")).to_contain_text("尚未匹配")
            page.evaluate("""() => {
                const hosts = window.TmuxSidebar.hosts;
                hosts[0].panes.push({id:'paired',number:413,provider:'codex',search_aliases:['old#32']});
                window.TmuxSidebar.setHosts(hosts);
            }""")
            expect(search).to_be_focused()
            expect(found).to_have_count(1)
            expect(found).to_have_value("#413")
            search.press("Enter")
            row.get_by_label("移除待选 #413",exact=True).click()
            page.evaluate("() => window.TmuxSidebar.setHosts(window.originalRoutes)")
            expect(row.get_by_label("移除待选 #618")).to_be_visible()
            search.fill("does not exist")
            more.tap() if width==390 else more.click()
            expect(search).to_be_focused()
            expect(search).to_have_value("")
            expect(row.get_by_label("移除待选 #618")).to_be_visible()
            search.fill("test 编译")
            expect(found).to_have_count(1)
            search.press("Enter")
            expect(row.locator(".ts-picked button")).to_have_count(2)
            expect(row.locator("[data-picked-count]")).to_have_text("待授权 2 个")
            assert row.evaluate("""r=>[...r.querySelectorAll('.ts-picked button,[data-route-more]')].every(el=>
                el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth+1)""")
            remove=row.get_by_label("移除待选 #618")
            remove.tap() if width==390 else remove.click()
            expect(row.locator('[data-target][value="#618"]')).not_to_be_checked()
            expect(row.locator('[data-target][value="#125"]')).to_be_checked()
            expect(row.locator(".ts-picked button")).to_have_count(1)
            more.click()
            search.fill("618")
            search.press("Enter")
            expect(row.locator(".ts-picked button")).to_have_count(2)
            search.fill("no-such-window")
            expect(row).to_contain_text("没有匹配的会话")
            search.fill("618")
            expect(found).to_be_checked()
            assert not attempts
            row.get_by_label("发送与委派").focus()
            page.keyboard.press("Space")
            row.get_by_text("上传文件",exact=True).click()
            def confirm_grants():
                page.once("dialog",lambda dialog:dialog.accept())
                row.get_by_role("button",name="授权所选").click()
            confirm_grants()
            expect(row).to_contain_text("#618 · hermes · 发送与委派、上传文件")
            expect(row).to_contain_text("#125 目标已变化")
            expect(row.locator(".ts-picked button")).to_have_count(1)
            confirm_grants()
            expect(row).to_contain_text("已授权 1 个会话")
            assert attempts.count("#618")==1 and attempts.count("#125")==2
            expect(row.locator("[data-routes]")).to_contain_text("已授权 2 个")
            more.click()
            expect(search).to_be_focused()
            search.fill("61")
            search.press("Enter")
            confirm_grants()
            expect(row.locator(".ts-route")).to_have_count(3)
            expect(row.locator(".ts-targets em:visible")).to_have_count(3)
            assert set(grants)=={"#618","#125","#61"}
            assert row.evaluate("""r=>[r,...r.querySelectorAll('button,label,fieldset,summary,.ts-route,.ts-targets')].every(el=>
                el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth+1)""")
            page.once("dialog",lambda dialog:dialog.accept())
            row.locator(".ts-route").filter(has_text="#618").get_by_role("button",name="撤销").click()
            expect(row).to_contain_text("已撤销")
            assert set(grants)=={"#125","#61"}
            # A bot that is not always running is woken by mail: the sending account, then the bot's address.
            back.click()
            expect(row.locator("#ts-notice-toggle")).to_have_attribute("aria-checked","false")
            expect(row.locator("[data-bot-email]")).to_be_hidden()
            back.click()
            expect(page.locator("#ts-bot-item-dot")).to_be_visible()
            navigate("mail")
            page.locator("#ts-mail-host").fill("smtp.163.com")
            page.locator("#ts-mail-user").fill("server@163.com")
            page.locator("#ts-mail-password").fill("auth-code-1")
            page.locator("#ts-mail-save").click()
            expect(page.locator("#ts-mail-state")).to_contain_text("已保存")
            expect(page.locator("#ts-mail-status")).to_contain_text("已设置")
            expect(page.locator("#ts-mail-password")).to_have_value("")
            expect(page.locator("#ts-mail-password")).to_have_attribute("placeholder","已保存，留空则不改")
            assert all(page.locator(f"#ts-mail-{k}").evaluate("e=>e.getBoundingClientRect().right<=innerWidth") for k in ("host","port","user","password","save"))
            navigate("bots")
            page.locator("#ts-bot-item-dot").click()
            alias = page.locator("#ts-bot-alias")
            pencil = page.get_by_role("button",name="编辑显示名称",exact=True)
            expect(alias).to_be_hidden()
            expect(pencil).to_be_visible()
            assert pencil.evaluate("e=>e.previousElementSibling.textContent==='dot' && e.querySelector('svg').getBoundingClientRect().width<=18")
            pencil.click()
            expect(alias).to_be_focused()
            expect(alias).to_have_value("dot")
            expect(page.locator("#ts-bot-rename")).to_be_disabled()
            alias.fill("discard")
            alias.press("Escape")
            expect(pencil).to_be_focused()
            pencil.click()
            expect(alias).to_have_value("dot")
            alias.fill("discard")
            page.get_by_role("button",name="取消编辑",exact=True).click()
            expect(alias).to_be_hidden()
            pencil.click()
            assert page.locator("#ts-bot-editor").evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth")
            alias.fill("研发助手 <A>")
            alias.dispatch_event("keydown", {"key":"Enter","isComposing":True})
            expect(page.locator("#ts-bot-rename")).to_be_enabled()
            page.locator("#ts-bot-rename").click()
            expect(page.locator("#ts-page-title")).to_contain_text("研发助手 <A>")
            back.click()
            page.locator("#ts-bot-filter").fill("研发")
            page.locator("#ts-bot-item-dot").click()
            expect(alias).to_be_hidden()
            pencil.click()
            expect(alias).to_have_value("研发助手 <A>")
            alias.fill("研发助手" * 12)
            alias.press("Enter")
            expect(pencil).to_be_visible()
            assert page.locator("#ts-bot-title").evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth")
            pencil.click()
            alias.fill("")
            alias.press("Enter")
            expect(page.locator("#ts-bot-title .ts-plugin-name")).to_have_text("dot")
            expect(alias).to_be_hidden()
            switch = row.get_by_role("switch", name="邮件通知")
            expect(switch).to_have_attribute("aria-checked","false")
            switch.click()
            field=row.get_by_label("dot 的通知邮箱"); save=row.get_by_role("button",name="保存")
            expect(field).to_have_value(""); expect(save).to_be_disabled()
            field.fill("not-an-address")
            expect(save).to_be_disabled(); expect(field).to_have_attribute("aria-invalid","true")
            field.fill("owner@gmail.com")
            expect(field).to_have_attribute("aria-invalid","false"); expect(save).to_be_enabled()
            save.click()
            expect(page.locator("#ts-bot-state")).to_contain_text("已开启邮件通知")
            field=row.get_by_label("dot 的通知邮箱")
            expect(field).to_have_value("owner@gmail.com"); expect(row.get_by_role("button",name="保存")).to_be_disabled()
            assert field.evaluate("e=>e.getBoundingClientRect().right<=innerWidth && e.getBoundingClientRect().width>=120")
            expect(row.get_by_role("button",name="测试通知")).to_be_visible()
            assert row.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth")
            page.once("dialog",lambda dialog:dialog.accept())
            switch.click()
            expect(switch).to_have_attribute("aria-checked","false")
            expect(field).to_be_hidden()
            expect(row.locator("[data-bot-test]")).to_have_count(0)
            switch.click()
            expect(field).to_have_value("owner@gmail.com")
            expect(save).to_be_enabled()
            save.click()
            expect(row.locator("[data-bot-test]")).to_be_visible()
            row.get_by_role("button",name="移除机器人",exact=True).click()
            expect(page.locator("#ts-bots")).to_contain_text("还没有登记外部机器人")
            expect(access).to_be_hidden()
            assert not key.input_value() and not access.input_value()
            expect(page).to_have_url(base+"/home")
            page.locator("#ts-close").click()
            expect(page.locator("#ts-dialog")).not_to_be_visible()
            assert settings.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            page.locator("#q").fill("休眠 喚醒")
            expect(page.locator("#results .hit-snippet mark")).to_have_count(2)
            expect(page.locator("#results .hit-snippet mark").first).to_have_text("唤醒")
            assert page.locator("#results img").count()==0
            assert page.locator("#results").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
            page.locator("#q").press("Escape")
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
