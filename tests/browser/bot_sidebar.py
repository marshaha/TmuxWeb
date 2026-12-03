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
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":844},service_workers="block")
            writes = []
            def route(r):
                path = urlsplit(r.request.url).path
                if path in ("/","/grid","/home") or path.startswith("/assets/"):
                    response = client.get(path)
                    return r.fulfill(status=response.status_code, body=response.content,
                                     content_type=response.headers.get("content-type","text/plain"))
                if path == "/api/fed/nodes":
                    return r.fulfill(json={"nodes":[{"id":"test","label":"测试节点","enabled":True}]})
                if path.endswith("/agents"):
                    return r.fulfill(json={"bots":[{"id":"a"*24,"name":"评审","agent":"codex"}],
                        "agents":[{"name":"codex"}],"bot_agents":["codex"]})
                if path == "/api/sessions" or path.endswith(("/soul","/memory")):
                    if r.request.method == "POST":
                        writes.append((path,r.request.post_data_json))
                    return r.fulfill(json={"content":"原配置","revision":"f"*64,"panes":[]})
                return r.fulfill(json={"hosts":[],"items":[],"prefs":{},"panes":[],"cards":[]})
            page.route("**/*",route)
            page.route_web_socket("**/*",lambda _:None)
            for path in ("/","/home","/grid"):
                page.goto("http://tmuxweb.test"+path)
                if width <= (760 if path == "/" else 860):
                    opener = page.locator("#menu" if path == "/" else "#side-open")
                    if opener.is_visible(): opener.click()
                page.locator("#bot-view").click()
                page.locator("#bot-host").select_option("test")
                page.locator("#bot-new").click()
                page.locator("#bot-name").fill("示例")
                page.locator("#bot-submit").click()
                expect(page.locator("#bot-dialog")).to_be_hidden()
                assert writes[-1][1]["host"] == "test" and writes[-1][1]["bot_name"] == "示例"
                page.locator("#bot-list summary").click()
                for name in ("Soul","Memory"):
                    page.locator("#bot-list").get_by_text(name,exact=True).click()
                    expect(page.locator("#bot-text")).to_have_value("原配置")
                    page.locator("#bot-text").fill(name)
                    for b in page.locator("#bot-dialog button:visible,#bot-list button:visible,#bot-view").all():
                        assert b.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                    page.locator("#bot-submit").click()
                    expect(page.locator("#bot-dialog")).to_be_hidden()
                    assert writes[-1][1]["content"] == name and writes[-1][0].endswith('/'+name.lower())
                page.locator("#host-view").click()
                expect(page.locator("#bot-panel")).to_be_hidden()
                expect(page.locator("#host-view")).to_have_attribute("aria-pressed","true")
            print(f"{width}px pass",flush=True)
            page.close()
        browser.close()


if __name__ == "__main__":
    main()
