"""Exercise the shared Bot sidebar with simulated nodes and isolated documents."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tests.test_federation import make_client


def main():
    client,_,_ = make_client()
    client.post("/login",data={"password":"unit-test-admin-password"})
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (390,768,834,900,1024,1180,1440):
            page = browser.new_page(viewport={"width":width,"height":844},has_touch=width == 390,service_workers="block")
            writes = []
            removed = set()
            bot_id = "a"*24
            def route(r):
                path = urlsplit(r.request.url).path
                if path in ("/","/grid","/home") or path.startswith("/assets/"):
                    response = client.get(path)
                    return r.fulfill(status=response.status_code, body=response.content,
                                     content_type=response.headers.get("content-type","text/plain"))
                if path == "/api/fed/nodes":
                    return r.fulfill(json={"nodes":[{"id":"test","label":"测试节点","enabled":True}]})
                if path.endswith("/agents"):
                    host = path.split("/")[3]
                    bots = [] if host in removed else [{"id":bot_id,"name":"评审" * 30,"agent":"hermes"}]
                    return r.fulfill(json={"bots":bots,
                        "agents":[{"name":"hermes"}],"bot_agents":["hermes"],"launch_permissions":["hermes"]})
                if path.endswith("/avatar"):
                    assert r.request.method == "PUT" and r.request.post_data_json == {"avatar":"fox"}
                    return r.fulfill(json={"avatar":"fox"})
                if path.endswith("/share-link"):
                    writes.append((path,r.request.post_data_json))
                    return r.fulfill(json={"url":"/share/bot-example"})
                if path.endswith("/name") and r.request.method == "POST":
                    writes.append((path,r.request.post_data_json))
                    return r.fulfill(json={"custom_name":r.request.post_data_json["name"]})
                if path.endswith("/bot-topic"):
                    return r.fulfill(json={"title":"检查回归日志"})
                if r.request.method == "DELETE":
                    writes.append((path,{}))
                    removed.add(path.split("/")[3])
                    return r.fulfill(json={"removed":True})
                if path == "/api/sessions" or path.endswith(("/soul","/user","/memory","/tools")):
                    if r.request.method == "POST":
                        writes.append((path,r.request.post_data_json))
                    if path == "/api/sessions" and "bot_id" in r.request.post_data_json:
                        return r.fulfill(json={"panes":[{"id":"test~%7"}]})
                    return r.fulfill(json={"content":"原配置","revision":"f"*64,"panes":[]})
                return r.fulfill(json={"hosts":[],"items":[],"prefs":{},"panes":[],"cards":[]})
            page.route("**/*",route)
            page.route_web_socket("**/*",lambda _:None)
            for path in ("/","/home","/grid"):
                print(f"Checking {width}px {path}",flush=True)
                removed.clear()
                page.goto("http://tmuxweb.test"+path)
                if width <= (760 if path == "/" else 860):
                    opener = page.locator("#menu" if path == "/" else "#side-open")
                    if opener.is_visible(): opener.click()
                page.locator("#bot-view").click()
                expect(page.locator("#bot-host")).to_be_hidden()
                remote = page.locator('.bot-group[data-host="test"]')
                expect(remote).to_have_count(1)
                page.evaluate("""id => window.TmuxSidebar.setHosts([{id:'test',panes:[
                    {id:'test~%7',bot_chat:id+'/chat',custom_name:'很长的对话标题'.repeat(15)}]}])""",bot_id)
                expect(remote.locator("a")).to_have_attribute("href","/?pane=test~%257")
                page.evaluate("""id => window.TmuxSidebar.setHosts([{id:'test',panes:[
                    {id:'test~%7',bot_chat:id+'/chat',window_name:'bot-480',provider:'hermes'}]}])""",bot_id)
                expect(remote.locator("a")).to_have_text("检查回归日志")
                page.evaluate("""() => TmuxBotSidebar.setStates([{id:'test~%7',status:'busy',
                    needs_input:true,prompt:{title:'请选择发布目标'}}])""")
                count = remote.locator(".bot-activity-count")
                expect(count).to_have_text("1 待答")
                if width == 390:
                    for control in (count, remote.locator(".bot-plus"), remote.locator(".bot-heading")):
                        assert control.bounding_box()["height"] >= 44
                count.click()
                group = page.locator("#bot-activity")
                expect(group.locator('[data-phase="needs"] a')).to_contain_text("请选择发布目标")
                expect(group.locator("a")).to_have_attribute("href","/?pane=test~%257")
                group.locator("a").focus()
                page.evaluate("TmuxBotSidebar.setStates([{id:'test~%7',status:'busy'}])")
                moved = group.locator('[data-phase="busy"] a')
                expect(moved).to_be_focused()
                expect(group.locator('[data-phase="needs"]')).to_have_count(0)
                expect(moved).to_have_class("bot-changed-phase")
                if width == 390:
                    page.emulate_media(reduced_motion="reduce")
                    expect(moved).to_have_css("animation-name","none")
                page.locator("#bot-back").click()
                expect(count).to_be_focused()
                expect(count).to_have_text("1 运行")
                remote.get_by_role("button",name="修改分 Chat 名称").click()
                page.locator("#bot-name").fill("我选的标题")
                page.locator("#bot-submit").click()
                expect(remote.locator("a")).to_have_text("我选的标题")
                assert writes[-1][1] == {"name":"我选的标题"}
                remote.locator(".bot-heading").click()
                expect(remote.locator("a")).to_be_hidden()
                remote.locator(".bot-heading").press("Enter")
                expect(remote.locator("a")).to_be_visible()
                page.locator("#bot-manage").click()
                page.locator("#bot-host").select_option("test")
                page.locator("#bot-manager .bot-avatar-change").click()
                page.locator(".avatar-picker button",has_text="🦊").click()
                expect(remote.locator(".bot-avatar")).to_have_text("🦊")
                page.locator("#bot-new").click()
                expect(page.get_by_label("首个 Chat 完整授权")).to_be_checked()
                page.locator("#bot-name").fill("示例")
                expect(page.locator("#bot-skills")).to_be_checked()
                page.locator("#bot-mcp").uncheck()
                for label in page.locator("#bot-tools label,#bot-permissions label").all():
                    assert label.evaluate("e=>e.scrollWidth<=e.clientWidth+1")

                page.locator("#bot-submit").click()
                expect(page.locator("#bot-dialog")).to_be_hidden()
                assert writes[-1][1]["host"] == "test" and writes[-1][1]["bot_name"] == "示例"
                assert writes[-1][1]["full_access"] is True
                assert writes[-1][1]["inherit_skills"] and not writes[-1][1]["inherit_mcp"]
                page.locator("#bot-manager-list").get_by_text("导入工具",exact=True).click()
                page.locator("#bot-skills").uncheck()
                page.locator("#bot-submit").click()
                expect(page.locator("#bot-dialog")).to_be_hidden()
                assert writes[-1][0].endswith("/tools") and writes[-1][1] == {"inherit_skills":False, "inherit_mcp":True}
                for name in ("Soul","User","Memory"):
                    page.locator("#bot-manager-list").get_by_text(name,exact=True).click()
                    expect(page.locator("#bot-text")).to_have_value("原配置")
                    page.locator("#bot-text").fill(name)
                    buttons = page.locator("#bot-dialog button:visible,#bot-manager button:visible,#bot-list button:visible,#bot-view")
                    overflow = buttons.evaluate_all(
                        "els=>els.filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>el.id || el.textContent)")
                    assert not overflow, (width, path, overflow)
                    page.locator("#bot-submit").click()
                    expect(page.locator("#bot-dialog")).to_be_hidden()
                    assert writes[-1][1]["content"] == name and writes[-1][0].endswith('/'+name.lower())
                page.locator("#bot-manager-list").get_by_text("分享",exact=True).click()
                page.locator("#bot-share-password").fill("example")
                page.locator("#bot-submit").click()
                expect(page.locator("#bot-share-link")).to_have_value("http://tmuxweb.test/share/bot-example")
                assert writes[-1][1] == {"writable":True,"expires_in":86400,"password":"example"}
                assert page.locator("#bot-dialog").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                page.locator("#bot-cancel").click()
                delete = page.locator("#bot-manager-list").get_by_text("删除",exact=True)
                delete.click()
                expect(page.locator("#bot-cancel")).to_be_focused()
                page.keyboard.press("Escape")
                expect(delete).to_be_visible()
                assert "test" not in removed
                delete.click()
                page.locator("#bot-submit").click()
                expect(remote).to_have_count(0)
                expect(page.locator('.bot-group[data-host="localhost"]')).to_have_count(1)
                page.locator("#bot-manager-close").click()
                page.locator("#host-view").click()
                expect(page.locator("#bot-panel")).to_be_hidden()
                expect(page.locator("#host-view")).to_have_attribute("aria-pressed","true")
                page.locator("#bot-view").click()
                page.locator(".bot-plus").first.click()
                page.wait_for_url("**/?pane=*")
                expect(page.locator("#bot-view")).to_have_attribute("aria-pressed","true")
                assert writes[-1][1]["host"] == "localhost" and writes[-1][1]["bot_id"] == bot_id
                assert writes[-1][1]["full_access"] is True
            print(f"{width}px pass",flush=True)
            page.close()
        browser.close()


if __name__ == "__main__":
    main()
