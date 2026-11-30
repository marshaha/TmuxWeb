"""Import a scoped share through the browser, open it from the tree, then remove it."""
import sys
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_federation import federation_app, memory_stores
from tests.test_tmux_web import FakeTmux
from fastapi.testclient import TestClient


def main():
    fake = FakeTmux()
    fake.panes[0]["command"] = "claude"
    client = TestClient(federation_app(fake, *memory_stores()))
    client.post("/login", data={"password":"unit-test-admin-password"})
    client.post("/api/shares",json={"pane_id":"%4","slug":"demo-chat","expires_in":3600,
                                   "allow_terminal":True,"allow_model_switch":True}).raise_for_status()
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page=browser.new_page(viewport={"width":width,"height":844}, service_workers="block")
            page.context.grant_permissions(["clipboard-read","clipboard-write"],origin="https://peer.example")
            def route(r):
                path=urlsplit(r.request.url).path
                if path=="/api/hosts":
                    return r.fulfill(json={"hosts":[{"id":"localhost","kind":"local","name":"Here","panes":[]},
                                                    {"id":"peer","kind":"fed","name":"Peer","panes":[]}]})
                if path in ("/","/hosts") or path.startswith(("/share/","/share-assets/","/assets/","/api/imported-chats")):
                    headers={k:v for k,v in r.request.all_headers().items() if k in ("content-type","origin")}
                    res=client.request(r.request.method,path,content=r.request.post_data_buffer,headers=headers)
                    return r.fulfill(status=res.status_code,body=res.content,content_type=res.headers.get("content-type","text/plain"))
                return r.fulfill(json={"hosts":[],"nodes":[],"chats":[],"panes":[],"items":[]})
            page.route("**/*",route)
            page.route_web_socket("**/*",lambda _:None)
            page.goto("https://peer.example/share/demo-chat")
            button=page.locator("#copy-relay")
            expect(button).to_be_visible()
            button.click()
            expect(page.locator("#share-note")).to_contain_text("已复制")
            value=page.evaluate("navigator.clipboard.readText()")
            assert value.startswith("https://peer.example/share/demo-chat#relay=w.")
            assert button.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth")
            page.goto("https://local.example/hosts")
            page.locator("#imported-panel > summary").click()
            page.locator("#import-chat-url").fill(value)
            title="外部对话"*19
            page.locator("#import-chat-name").fill(title)
            page.locator('#import-chat-form button[type="submit"]').click()
            row=page.locator(".import-row")
            expect(row).to_contain_text("Relay 可发言")
            assert row.evaluate("e=>[...e.children].every(c=>c.getBoundingClientRect().right<=innerWidth+1)")
            expect(row.locator("a")).to_have_attribute("href","https://peer.example/share/demo-chat")
            page.goto("https://local.example/")
            if page.locator("#menu").is_visible():
                page.locator("#menu").click()
            for host,icon in (("localhost","server"),("peer","node")):
                expect(page.locator(f'[data-tree="{host}"] .host-icon use')).to_have_attribute("href","#i-"+icon)
            page.locator('[data-tree="imported-chats"] summary').click()
            link=page.locator("a.imported-chat")
            expect(link).to_have_text(title)
            link.click()
            expect(page).to_have_url("https://peer.example/share/demo-chat")
            page.goto("https://local.example/hosts")
            page.locator("#imported-panel > summary").click()
            page.locator("[data-drop-chat]").click()
            expect(page.locator(".import-row")).to_have_count(0)
            page.close()
            print(f"{width}px pass",flush=True)
        browser.close()
    client.close()


if __name__=="__main__":
    main()
