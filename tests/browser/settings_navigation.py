"""Exercise the in-place Settings stack without a real host, pane or share."""
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_federation import make_client


def main():
    client, _, _ = make_client()
    client.post("/login", data={"password": "unit-test-admin-password"})
    base = "http://tmuxweb.test/home"
    bots = [dict(name=f"test-external-bot-{i:03}", number=500+i, waiting=i%4) for i in range(120)]
    bots[-1].update(notify_email="private@example.test", webhook_url="https://example.test/private",
                    token="twbot_never_copy", webhook_secret="private-signature")
    host = dict(id="test1", name="Server "*14, hostname="example.test", port=22, username="fixture",
                auth_type="agent", transport="ssh", fingerprint="SHA256:fixture", status="online")
    share = dict(id="share1", slug="sample", title="HTML "*32, status="active", pane_id="%1",
                 url="/share/sample", expires_at=2300000000, session_id="test")

    has_muse = (Path(__file__).resolve().parents[2] / 'web/assets/muse-accounts.js').exists()
    plugins = [dict(name="muse", display_name="Muse", version="1", enabled=True)] if has_muse else []
    account = dict(id="fixture", name="Example Studio "*5, enabled=True, headless_enabled=False,
                   cookie_count=1, source="test", fingerprint="sample")

    addresses = [dict(kind="tailnet",url="http://100.90.0.3:8787"),
                 dict(kind="lan",url="http://192.168.1.12:8787"),
                 dict(kind="public",url="https://example.test")]

    links={}
    slack={}
    def route(r):
        url = urlsplit(r.request.url)
        if url.path in ("/home", "/hosts", "/shares") or url.path.startswith("/assets/"):
            res = client.get(url.path, params=url.query)
            return r.fulfill(status=res.status_code, body=res.content, content_type=res.headers["content-type"])
        if url.path.endswith("/snapshots"):
            return r.fulfill(json=dict(items=[],policy=dict(interval=15,recover=False),retention=dict(layout=10,history=5)))
        if url.path.endswith("/activity"):
            q = r.request.post_data_json
            job = dict(key="job:build", kind="job", target="#614", request_id="build"+"0"*75,
                       chat_id="side:A", text="<img onerror=alert(1)>"+"命令"*50, status="succeeded",
                       created=1750000000, updated=1750000001, notice=dict(status="pending",created=1750000002))
            if "item" in q:
                return r.fulfill(json={"item":dict(job,reply="收件箱测试",artifact="a"*512,exit_code=0)})
            if q["state"]=="failed":
                return r.fulfill(json={"items":[]})
            if "before" in q:
                return r.fulfill(json={"items":[dict(job,key="job:old",status="running",stale=True)]})
            return r.fulfill(json={"items":[job],"more":True})
        if url.path.endswith("/slack"):
            if r.request.method=="PUT":
                data=r.request.post_data_json
                assert data["token"]=="xoxb-test-token" and data["secret"]=="dummy-secret"
                slack.update(enabled=True,revision="rev",channel=data["channel"],peer=data["peer"],team="T123")
            elif r.request.method=="DELETE":
                slack.clear()
            return r.fulfill(json=slack)
        if url.path.endswith("/slack/test"):
            assert url.query=="revision=rev"
            return r.fulfill(json={"id":"1234"})
        if url.path=="/api/muse/links":
            assert r.request.headers["x-tmuxweb-muse"]=="chat"
            return r.fulfill(json=dict(items=list(links.values()),bots=[dict(name="muse-mars")]))
        if url.path.startswith("/api/muse/links/"):
            data=r.request.post_data_json
            action=url.path.split("/")[-1]
            assert data["muse_id"]=="mars"
            if action=="issue":
                assert data["bot"]=="muse-mars"
            else:
                assert data["revision"]==links["mars"]["revision"]
            links["mars"]=dict(id="mars",revision=action,bot="muse-mars",active=action!="revoke")
            return r.fulfill(json={"token":"fixture-secret-"+action} if action!="revoke" else {})
        if r.request.method=="PATCH" and url.path=="/api/muse/headless/settings":
            updates.append(r.request.post_data_json)
            settings.update(updates[-1])
        if r.request.method=="POST" and url.path=="/api/muse/accounts":
            imports.append(r.request.post_data_json)
            return r.fulfill(json={})
        if url.path=="/api/fed/nodes/node1/route":
            assert r.request.method=="POST"
            kind=r.request.post_data_json["kind"]
            changes.append(kind)
            if len(changes)==1:
                return r.fulfill(status=422,json={"detail":"route unavailable"})
            nodes[0]["addresses"].sort(key=lambda a:a["kind"]!=kind)
            return r.fulfill(json=nodes[0])
        data = {"/api/muse/accounts": {"items":[account]}, "/api/muse/accounts/fixture":account,
                "/api/muse/headless/settings": {"settings":settings},
                "/api/ext-bots": {"bots": bots}, "/api/shares": {"shares": [share]},
                "/api/remote-hosts": {"hosts": [host]}, "/api/fed/nodes": {"nodes": nodes},
                "/api/imported-chats": {"chats": []}, "/api/plugins": {"plugins": plugins}}
        r.fulfill(json=data.get(url.path, dict(hosts=[], items=[], panes=[], prefs={}, cards=[], recent=[])))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,service_workers="block")
            page.set_default_timeout(4500)
            errors, updates = [], []
            settings = {"headless_enabled":True}
            changes, imports = [], []
            nodes = [dict(id="node1", prefix="desk", addresses=addresses.copy()),
                     dict(id="node2", prefix="remote", addresses=addresses[::2], allow_bot_create=True)]
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*",route)
            page.route_web_socket("**/*",lambda _:None)
            page.goto(base)
            page.evaluate("window.TmuxSettings.open()")
            dialog = page.locator("#ts-dialog")
            back = page.locator("#ts-back")
            dialog.evaluate("d=>Promise.allSettled(d.getAnimations().map(a=>a.finished))")
            start = dialog.bounding_box()
            def contained():
                dialog.evaluate("d=>Promise.allSettled(d.getAnimations({subtree:true}).filter(a=>a.animationName==='ts-enter').map(a=>a.finished))")
                assert page.url == base and len(page.context.pages)==1
                assert dialog.bounding_box()==start, (start,dialog.bounding_box())
                assert dialog.evaluate("""d=>d.scrollWidth<=d.clientWidth+1 && d.scrollHeight<=d.clientHeight+1 &&
                    [...d.querySelectorAll('button,label,.ts-card,.ts-form')].every(n=>
                      !n.clientWidth || n.scrollWidth<=n.clientWidth+1 &&
                      (!n.matches('button,label') || n.scrollHeight<=n.clientHeight+1))"""),width
            def section(name):
                if width==390 and back.is_visible():
                    back.tap()
                page.locator(f'#ts-{name}-toggle').click()

            def fit_buttons(root):
                bad=root.locator("button:visible").evaluate_all("""buttons=>buttons.filter(b=>
                  b.scrollWidth>b.clientWidth+1 || b.scrollHeight>b.clientHeight+1 ||
                  b.getBoundingClientRect().right>innerWidth+1).map(b=>b.id||b.textContent.trim())""")
                assert not bad,(width,bad)
            for tab in ("theme","harness","child","tunnel","mail","pw","io"):
                section(tab)
                fit_buttons(dialog)
            page.locator('[data-ts-tab="import"]').click()
            fit_buttons(dialog)
            section("session")
            if page.locator("#ts-interface-rows").count():
                fields=page.locator("[data-interface-default]")
                expect(fields.first).to_be_visible()
                sizes=fields.evaluate_all("els=>els.map(e=>[e.offsetWidth,e.offsetLeft])")
                assert len(sizes)>=5 and all(v==sizes[0] for v in sizes),sizes
            contained()
            for name in ("shares","server","node","imported","snapshot","sleep"):
                if name=="server":
                    section("direct")
                button = page.locator(f'[data-manager="{name}"]')
                button.click()
                frame = page.frame_locator(".ts-manager iframe")
                expect(frame.locator('html')).to_have_attribute("data-settings-view",name)
                expect(frame.locator(".top")).to_be_hidden()
                expect(frame.locator("#list" if name=="shares" else f"#{name}-panel[open]")).to_be_visible()
                if name=="snapshot":
                    frame.locator("#snap-auto summary").click()
                    frame.locator("#snap-apply").click()
                    confirm=frame.locator("#snap-confirm")
                    expect(confirm).to_be_visible()
                    assert confirm.evaluate("""e=>e.offsetWidth<=320 && e.offsetHeight<230 &&
                        e.offsetWidth<=innerWidth-20 && e.scrollWidth<=e.clientWidth+1""")
                    expect(confirm.locator("button[value=cancel]")).to_be_focused()
                    confirm.locator("button[value=cancel]").click()
                if name=="imported":
                    expect(frame.locator(".import-empty")).to_be_visible()
                    link=frame.locator("#import-chat-url")
                    expect(link).to_have_attribute("type","password")
                    # Compare both fields in the same animation frame, relative to the iframe.
                    assert link.evaluate("""el=>{
                        const other=document.getElementById('import-chat-name');
                        return el.offsetLeft===other.offsetLeft && el.offsetWidth===other.offsetWidth
                    }""")
                    assert frame.locator("#import-chat-form button").evaluate("""b=>
                        b.offsetHeight>=40 && b.scrollWidth<=b.clientWidth+1 &&
                        b.scrollHeight<=b.clientHeight+1 && parseFloat(getComputedStyle(b).borderRadius)>=8""")
                if name=="shares":
                    frame.locator("[data-permissions]").click()
                    expect(frame.locator("#permissions-dialog")).to_be_visible()
                    back.click()
                    expect(frame.locator("#permissions-dialog")).to_be_hidden()
                if name in ("server","node"):
                    frame.locator(".manager-add").click()
                    expect(frame.locator("#name" if name=="server" else "#child-name")).to_be_visible()
                    back.click()
                    expect(frame.locator(".manager-add")).to_be_visible()
                if name=="node":
                    groups=frame.locator(".route-chips")
                    expect(groups).to_have_count(2)
                    assert groups.evaluate_all("""rows=>rows.every(row=>{
                      const parts=[...row.children];
                      return parts.length===3 && parts.every(b=>b.offsetTop===parts[0].offsetTop &&
                        b.offsetHeight===parts[0].offsetHeight && Math.abs(b.offsetWidth-parts[0].offsetWidth)<=1)
                    })""")
                    expect(groups.last.locator('[data-kind="lan"]')).to_be_disabled()
                    group=groups.first
                    lan=group.locator('[data-kind="lan"]')
                    ts=group.locator('[data-kind="tailnet"]')
                    expect(ts).to_have_attribute("aria-pressed","true")
                    ts.click()
                    lan.click()
                    expect(frame.locator(".child-feedback").first).to_contain_text("route unavailable")
                    expect(ts).to_have_attribute("aria-pressed","true")
                    for kind in ("lan","public","tailnet"):
                        control=group.locator(f'[data-kind="{kind}"]')
                        if width==390:
                            control.tap()
                        else:
                            control.press("Enter")
                        expect(control).to_have_attribute("aria-pressed","true")
                        expect(group.locator('[aria-pressed=true]')).to_have_count(1)
                    assert changes==["lan","lan","public","tailnet"]
                    expect(frame.locator(".child-meta").first).not_to_contain_text("SSH")
                    frame.locator('[data-child="edit"]').first.click()
                    expect(frame.locator("#child-edit-base")).to_be_visible()
                    frame.locator("#child-edit-cancel").click()
                if name=="server":
                    frame.locator("[data-edit]").click()
                    expect(frame.locator("#edit-dialog")).to_be_visible()
                    back.click()
                    expect(frame.locator("#edit-dialog")).to_be_hidden()
                contained()
                fit_buttons(frame)
                assert frame.locator("html").evaluate("el=>el.scrollWidth<=el.clientWidth+1"), (name,width)
                back.click()
                expect(button).to_be_focused()
                expect(page.locator(".ts-manager iframe")).to_have_count(0)

            if has_muse:
                section("plugin")
                page.locator('[data-configure="muse"]').click()
                view=page.locator("#ts-plugin-view")
                links.clear()
                link=view.locator("[data-links]")
                link.locator("summary").click()
                link.locator("[data-link-id]").fill("mars")
                link.locator("select").select_option("muse-mars")
                link.locator("[data-action=issue]").click()
                secret=link.locator("textarea")
                expect(secret).to_have_value("fixture-secret-issue")
                fit_buttons(dialog)
                contained()
                link.locator("[data-action=hide]").click()
                expect(secret).to_have_value("")
                page.once("dialog",lambda d:d.accept())
                link.locator("[data-action=rotate]").click()
                expect(secret).to_have_value("fixture-secret-rotate")
                link.locator("[data-action=hide]").click()
                page.once("dialog",lambda d:d.accept())
                link.locator("[data-action=revoke]").click()
                expect(link.locator("[data-link-row]")).to_contain_text("已撤销")
                link.locator("summary").click()
                switch=view.locator('[data-setting="headless_enabled"]')
                expect(switch).to_be_checked()
                def switches(root, count):
                    root.evaluate("el=>Promise.allSettled(el.getAnimations().map(a=>a.finished))")
                    controls=root.locator('.tma-toggle input[role="switch"]:visible')
                    expect(controls).to_have_count(count)
                    assert controls.evaluate_all("""els => els.every(el=>{
                      const r=el.getBoundingClientRect(), row=el.closest("label").getBoundingClientRect();
                      return el.offsetWidth===42 && el.offsetHeight===24 && el.closest("label").offsetHeight>=44 &&
                        Math.abs(r.right-row.right)<1 && Math.abs(r.top+r.height/2-row.top-row.height/2)<1
                    })"""),width
                switches(view,2)
                contained()
                with page.expect_response(lambda r:r.url.endswith("/headless/settings") and
                                          r.request.method=="PATCH"):
                    switch.tap() if width==390 else switch.press("Space")
                expect(view.locator(".ts-state").last).to_have_text("设置已保存")
                expect(switch).not_to_be_checked()
                assert updates==[{"headless_enabled":False}]
                view.locator("[data-alt] summary").click()
                switches(view,3)
                pick=view.locator("[data-pick]")
                submit=view.locator("[data-import]")
                expect(submit).to_be_disabled()
                def choose_file():
                    with page.expect_file_chooser() as selected:
                        pick.tap() if width==390 else pick.click()
                    selected.value.set_files(dict(name="export-"+"x"*128+".json",
                                                  mimeType="application/json",buffer=b'{"demo":"fixture"}'))
                choose_file()
                expect(view.locator("[data-filename]")).to_contain_text("export-")
                expect(view.locator("[data-credential]")).to_have_value("")
                expect(submit).to_be_enabled()
                fit_buttons(view)
                contained()
                view.locator("[data-clear]").click()
                expect(submit).to_be_disabled()
                choose_file()
                submit.click()
                expect(view.locator(".ts-state").last).to_contain_text("账号已导入")
                assert len(imports)==1 and imports[0]["credential"]=={"demo":"fixture"}
                view.locator("[data-edit]").click()
                edit=page.locator("dialog.tma-dialog")
                switches(edit,2)
                fit_buttons(edit)
                edit.locator("[data-close]").click()
                back.click()

            section("bots")
            rows=page.locator("[data-open-bot]")
            expect(rows).to_have_count(120)
            expect(page.locator("#ts-bot-detail [data-bot]")).to_have_count(0)
            search=page.locator("#ts-bot-filter")
            search.fill("#617")
            expect(page.locator("[data-open-bot]:visible")).to_have_count(1)
            search.fill("test-external")
            rows.last.scroll_into_view_if_needed()
            scroll=page.locator("#ts-form").evaluate("e=>e.scrollTop")
            assert scroll>0
            rows.last.click()
            expect(page.locator("#ts-bot-detail [data-bot]")).to_have_count(1)
            expect(page.locator("#ts-bot-directory")).to_be_hidden()
            page.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {configurable:true,
                value:{writeText: async text=>{ window.copied=text }}})""")
            page.locator("[data-open-slack]").click()
            slack_panel = page.locator(".ts-slack")
            expect(slack_panel).to_contain_text("尚未连接")
            for field, val in dict(channel="C1234567", peer="UDOT123", token="xoxb-test-token", secret="dummy-secret").items():
                page.locator("#ts-slack-"+field).fill(val)
            slack_panel.locator("[data-action=save]").click()
            expect(slack_panel).to_contain_text("已配置")
            expect(page.locator("#ts-slack-token")).to_have_value("")
            expect(page.locator("#ts-slack-secret")).to_have_value("")
            assert page.locator("#ts-slack-url").input_value().endswith("/slack/events")
            page.once("dialog",lambda d:d.accept())
            slack_panel.locator("[data-action=test]").click()
            expect(slack_panel).to_contain_text("测试已入队")
            fit_buttons(dialog)
            contained()
            page.once("dialog",lambda d:d.accept())
            slack_panel.locator("[data-action=remove]").click()
            expect(slack_panel).to_contain_text("尚未连接")
            back.click()
            expect(slack_panel).to_have_count(0)
            activity_open = page.locator("#ts-open-bot-activity")
            activity_open.click()
            panel = page.locator(".ts-activity")
            expect(panel.locator("summary")).to_have_count(1)
            expect(panel).to_contain_text("回执待领取")
            panel.locator("summary").click()
            expect(panel).to_contain_text("收件箱测试")
            assert panel.locator("img").count()==0
            assert panel.evaluate("""el=>[el,...el.querySelectorAll('summary,dd,input,select,small,strong')].every(
                n=>!n.clientWidth || n.scrollWidth<=n.clientWidth+1)"""),width
            fit_buttons(dialog)
            contained()
            panel.locator("[data-more]").click()
            expect(panel.locator("summary")).to_have_count(2)
            panel.locator("select").select_option("failed")
            expect(panel).to_contain_text("没有匹配记录")
            panel.locator("select").select_option("")
            panel.locator("input").fill("side:A")
            expect(panel.locator("summary")).to_have_count(1)
            panel.locator("[data-refresh]").click()
            back.click()
            expect(activity_open).to_be_focused()
            expect(panel).to_have_count(0)
            opener = page.locator("#ts-open-bot-guide")
            expect(opener).to_be_visible()
            fit_buttons(dialog)
            opener.click()
            guide = page.locator("#ts-bot-access")
            expect(guide).to_be_visible()
            expect(page.locator("#ts-bot-access-box")).to_be_hidden()
            page.locator("#ts-bot-copy").click()
            expect(page.locator("#ts-guide-state")).to_contain_text("已复制使用说明")
            copied = page.evaluate("window.copied")
            assert copied == guide.input_value()
            assert all(t in copied for t in ("test-external-bot-119", "#619", "chat_id", "request_id",
                                              "in_reply_to", "task_create", "http://tmuxweb.test/mcp",
                                              "只发给 #619", "MCP 安装窗口", "未配置主聊", "不领取、不转发",
                                              'receive  {"wait":45}', 'receive  {"chat_id":"side:A","wait":45}',
                                              "分聊只读自己的信箱"))
            bot_guide, executor = copied.split("仅供执行方参考")
            def example(section):
                line, = (line for line in section.splitlines() if line.startswith("send_agent  "))
                return json.loads(line.split("  ", 1)[1])
            outgoing, report = example(bot_guide), example(executor)
            assert "禁止传 in_reply_to" in bot_guide and "仅在正文写编号无法路由" in executor
            assert outgoing["request_id"] and "in_reply_to" not in outgoing
            assert report["in_reply_to"] == "build-001" and report["target"] == "#619"
            assert report["caller"] == outgoing["target"] and report["chat_id"] == outgoing["chat_id"]
            assert "twbot_" not in copied and "private" not in copied
            assert guide.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            contained()
            fit_buttons(dialog)
            page.keyboard.press("Escape")
            expect(opener).to_be_focused()
            expect(guide).to_have_value("")
            page.locator("[data-open-relay]").click()
            expect(page.locator("[data-route-number]")).to_be_visible()
            contained()
            page.keyboard.press("Escape")
            expect(page.locator("[data-open-relay]")).to_be_focused()
            back.click()
            expect(rows.last).to_be_focused()
            expect(search).to_have_value("test-external")
            assert abs(page.locator("#ts-form").evaluate("e=>e.scrollTop")-scroll)<2
            contained()
            assert not errors, errors[:2]
            page.close()
            print(width, "px pass", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
