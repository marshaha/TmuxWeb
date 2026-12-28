"""Exercise the in-place Settings stack without a real host, pane or share."""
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
    host = dict(id="test1", name="Server "*14, hostname="example.test", port=22, username="fixture",
                auth_type="agent", transport="ssh", fingerprint="SHA256:fixture", status="online")
    share = dict(id="share1", slug="sample", title="HTML "*32, status="active", pane_id="%1",
                 url="/share/sample", expires_at=2300000000, session_id="test")

    has_muse = (Path(__file__).resolve().parents[2] / 'web/assets/muse-accounts.js').exists()
    plugins = [dict(name="muse", display_name="Muse", version="1", enabled=True)] if has_muse else []
    account = dict(id="fixture", name="Example Studio "*5, enabled=True, headless_enabled=False,
                   cookie_count=1, source="test", fingerprint="sample")

    def route(r):
        url = urlsplit(r.request.url)
        if url.path in ("/home", "/hosts", "/shares") or url.path.startswith("/assets/"):
            res = client.get(url.path, params=url.query)
            return r.fulfill(status=res.status_code, body=res.content, content_type=res.headers["content-type"])
        if r.request.method=="PATCH" and url.path=="/api/muse/headless/settings":
            updates.append(r.request.post_data_json)
            settings.update(updates[-1])
        data = {"/api/muse/accounts": {"items":[account]}, "/api/muse/accounts/fixture":account,
                "/api/muse/headless/settings": {"settings":settings},
                "/api/ext-bots": {"bots": bots}, "/api/shares": {"shares": [share]},
                "/api/remote-hosts": {"hosts": [host]}, "/api/fed/nodes": {"nodes": []},
                "/api/imported-chats": {"chats": []}, "/api/plugins": {"plugins": plugins}}
        r.fulfill(json=data.get(url.path, dict(hosts=[], items=[], panes=[], prefs={}, cards=[], recent=[])))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,service_workers="block")
            page.set_default_timeout(4500)
            errors, updates = [], []
            settings = {"headless_enabled":True}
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
                if name=="server":
                    frame.locator("[data-edit]").click()
                    expect(frame.locator("#edit-dialog")).to_be_visible()
                    back.click()
                    expect(frame.locator("#edit-dialog")).to_be_hidden()
                contained()
                assert frame.locator("html").evaluate("el=>el.scrollWidth<=el.clientWidth+1"), (name,width)
                back.click()
                expect(button).to_be_focused()
                expect(page.locator(".ts-manager iframe")).to_have_count(0)

            if has_muse:
                section("plugin")
                page.locator('[data-configure="muse"]').click()
                view=page.locator("#ts-plugin-view")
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
                view.locator("[data-edit]").click()
                edit=page.locator("dialog.tma-dialog")
                switches(edit,2)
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
