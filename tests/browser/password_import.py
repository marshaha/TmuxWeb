"""Unlock on the owner's origin, import on the recipient, then reopen the protected chat."""
from contextlib import contextmanager
from pathlib import Path
import socket
import sys
import threading
import time

import uvicorn
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_federation import federation_app, memory_stores
from tests.test_tmux_web import FakeTmux


@contextmanager
def serve(app, hostname):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic()+8
            while not server.started:
                if time.monotonic()>deadline:
                    raise RuntimeError("Fixture server did not start")
                time.sleep(.02)
            yield f"http://{hostname}:{port}"
        finally:
            server.should_exit = True
            thread.join(8)


def main():
    owner = FakeTmux()
    owner.panes[0]["command"] = "claude"
    peer = federation_app(owner, *memory_stores())
    local = federation_app(FakeTmux(), *memory_stores())
    password = "fixture-share-password"
    with TestClient(peer) as admin, TestClient(local) as recipient:
        for client in (admin,recipient):
            client.post("/login",data={"password":"unit-test-admin-password"})
        admin.post("/api/shares",json={"pane_id":"%4","slug":"secure-chat","expires_in":3600,
                                      "password":password}).raise_for_status()
        admin.post("/api/shares",json={"pane_id":"%4","slug":"public-chat","expires_in":3600}).raise_for_status()
        with serve(peer,"localhost") as remote, serve(local,"127.0.0.1") as parent, sync_playwright() as pw:
            browser=pw.chromium.launch()
            url=remote+"/share/secure-chat"
            for width in (1440,1180,1024,900,834,768,390):
                ctx=browser.new_context(viewport={"width":width,"height":844},service_workers="block")
                ctx.add_cookies([{"name":name,"value":value,"url":parent} for name,value in recipient.cookies.items()])
                page=ctx.new_page()
                local_posts=[]
                def record(req):
                    if req.url.startswith(parent) and req.method=="POST":
                        local_posts.append(req.post_data or "")
                page.on("request",record)
                page.goto(parent+"/hosts")
                panel=page.locator("#imported-panel")
                def begin(link, label):
                    if not panel.evaluate("el=>el.open"):
                        panel.locator("summary").click()
                    page.locator("#import-chat-url").fill(link)
                    page.locator("#import-chat-name").fill(label)
                    buttons=page.locator("#import-chat-form button")
                    expect(buttons).to_have_count(1)
                    buttons.click()

                begin(url, "作品评审")
                expect(page.locator("#password")).to_be_visible()
                assert page.url == url+"/import"
                assert recipient.get("/api/imported-chats").json()["chats"]==[]
                submit=page.get_by_role("button", name="验证并导入")
                assert submit.evaluate("b=>b.scrollWidth<=b.clientWidth+1 && b.getBoundingClientRect().right<=innerWidth")
                if width==390:
                    page.locator("#password").fill("incorrect")
                    submit.click()
                    expect(page.get_by_role("alert")).to_contain_text("密码错误")
                    assert recipient.get("/api/imported-chats").json()["chats"]==[]
                    page.get_by_role("link", name="取消").click()
                    expect(page.locator("#import-chat-status")).to_have_text("已取消导入")
                    expect(panel.locator(".import-row")).to_have_count(0)
                    begin(url, "作品评审")
                page.locator("#password").fill(password)
                submit.click()
                row=panel.get_by_role("link", name="作品评审")
                expect(row).to_have_attribute("href",url)
                assert page.url==parent+"/hosts"
                assert all(password not in body and "incorrect" not in body for body in local_posts)
                row.click()
                expect(page.locator("#login")).to_be_hidden()
                expect(page.locator("#transcript-messages")).to_contain_text("问题", timeout=20000)     # the console's own Chat
                page.goto(parent+"/hosts?from=settings")
                begin(remote+"/share/public-chat", "公开分享")
                expect(panel.get_by_role("link",name="公开分享")).to_have_attribute("href", remote+"/share/public-chat")
                expect(page.locator("#back-link")).to_have_attribute("href","/?settings=1")
                for chat in recipient.get("/api/imported-chats").json()["chats"]:
                    recipient.delete("/api/imported-chats/"+chat["id"]).raise_for_status()
                # Imported shares use the owning site's top-level challenge. The
                # original Settings view is restored in the same tab afterwards.
                ctx.clear_cookies(domain="localhost")
                page.goto(parent+"/home")
                page.evaluate("window.TmuxSettings.open()")
                page.locator("#ts-direct-toggle").click()
                page.locator('[data-manager="imported"]').click()
                nested=page.frame_locator(".ts-manager iframe")
                nested.locator("#import-chat-url").fill(url)
                nested.locator("#import-chat-name").fill("设置内导入")
                nested.locator("#import-chat-form button").click()
                page.locator("#password").fill(password)
                page.get_by_role("button", name="验证并导入").click()
                assert all(password not in body for body in local_posts)
                expect(nested.get_by_role("link",name="设置内导入")).to_be_visible()
                assert page.url==parent+"/home" and len(ctx.pages)==1
                expect(page.locator("#ts-page-title")).to_have_text("导入的分享")
                page.locator("#ts-back").click()
                expect(page.locator("#ts-direct-panel")).to_be_visible()
                for chat in recipient.get("/api/imported-chats").json()["chats"]:
                    recipient.delete("/api/imported-chats/"+chat["id"]).raise_for_status()
                ctx.close()
                print(f"{width}px pass",flush=True)
            browser.close()


if __name__=="__main__":
    main()
