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
            page = browser.new_page(viewport={"width":width,"height":844},service_workers="block")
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
                    bots = [] if host in removed else [{"id":bot_id,"name":"评审" * 30,"agent":"codex"}]
                    return r.fulfill(json={"bots":bots,
                        "agents":[{"name":"codex"}],"bot_agents":["codex"]})
                if r.request.method == "DELETE":
                    writes.append((path,{}))
                    removed.add(path.split("/")[3])
                    return r.fulfill(json={"removed":True})
                if path == "/api/sessions" or path.endswith(("/soul","/memory")):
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
                remote.locator(".bot-heading").click()
                expect(remote.locator("a")).to_be_hidden()
                remote.locator(".bot-heading").press("Enter")
                expect(remote.locator("a")).to_be_visible()
                page.locator("#bot-manage").click()
                page.locator("#bot-host").select_option("test")
                page.locator("#bot-new").click()
                page.locator("#bot-name").fill("示例")
                page.locator("#bot-submit").click()
                expect(page.locator("#bot-dialog")).to_be_hidden()
                assert writes[-1][1]["host"] == "test" and writes[-1][1]["bot_name"] == "示例"
                for name in ("Soul","Memory"):
                    page.locator("#bot-manager-list").get_by_text(name,exact=True).click()
                    expect(page.locator("#bot-text")).to_have_value("原配置")
                    page.locator("#bot-text").fill(name)
                    for b in page.locator("#bot-dialog button:visible,#bot-manager button:visible,#bot-list button:visible,#bot-view").all():
                        assert b.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                    page.locator("#bot-submit").click()
                    expect(page.locator("#bot-dialog")).to_be_hidden()
                    assert writes[-1][1]["content"] == name and writes[-1][0].endswith('/'+name.lower())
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
            print(f"{width}px pass",flush=True)
            page.close()
        browser.close()


if __name__ == "__main__":
    main()
