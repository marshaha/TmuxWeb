"""Browser check for the owner's controls and the isolated guest entry point."""
from pathlib import Path
import sys
from contextlib import contextmanager
import socket
import threading
import time

import uvicorn

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.test_tmux_web import TmuxWebTests


def fits(page, selector):
    assert page.locator(selector).evaluate_all("""els=>els.every(el=>!el.offsetWidth ||
        (el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1))"""), selector
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@contextmanager
def fixture_server(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        server=uvicorn.Server(uvicorn.Config(app,log_level="error",lifespan="off"))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:break
                time.sleep(.025)
            assert server.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit=True
            thread.join(10)


def main():
    setup=TmuxWebTests()
    setup.setUp()
    setup.tmux.panes[0].update(command="claude",provider="claude")
    pane=dict(setup.tmux.panes[0],number=4,capabilities={"share":True,"model_switch":True,"terminal":True,"transcript":True})
    messages=[{"id":str(n),"role":"assistant","text": "| A | B |\n|---|---|\n" + "| test | cell |\n"*30}
              for n in range(500)]
    setup.tmux.transcript=lambda pane_id,limit=300,refresh=False,pane=None: {"session_id":"s1","provider":"claude","mtime":1,"messages":messages[-limit:]}
    with fixture_server(setup.client.app) as base, sync_playwright() as pw:
        expect.set_options(timeout=20000)
        browser=pw.chromium.launch()
        for width in [1440,1180,1024,900,834,768,390]:
            slug=f"layout-{width}"
            owner=browser.new_page(viewport={"width":width,"height":844},service_workers="block")
            visitor=browser.new_page(viewport={"width":width,"height":844},service_workers="block")
            owner.request.post(base+"/login",form={"password":"unit-test-admin-password"})
            owner.route("**/api/hosts",lambda r:r.fulfill(json={"hosts":[{"id":"localhost","name":"localhost","panes":[pane]}]}))
            owner.goto(base+"/?pane=%254",wait_until="domcontentloaded")
            owner.locator("#share-button").click()
            expect(owner.locator("#share-allow-model")).not_to_be_checked()
            expect(owner.locator("#share-allow-terminal")).not_to_be_checked()
            owner.locator("#share-slug").fill(slug)
            owner.locator("#share-allow-model").check()
            owner.locator("#share-allow-terminal").check()
            fits(owner,"#share-dialog button,#share-dialog label")
            owner.locator('#share-form button[type="submit"]').click()
            expect(owner.locator("#share-result")).to_contain_text(slug)
            visitor.goto(base+"/share/"+slug,wait_until="domcontentloaded")
            # The visitor is in the ordinary console: same transcript, model menu, terminal and composer.
            expect(visitor.locator("#transcript-messages")).to_contain_text("test")
            assert visitor.evaluate("document.querySelectorAll('*').length")<=20000
            visitor.locator("#terminal-mode-button").click()
            expect(visitor.locator("#terminal-host .xterm-rows")).to_contain_text("hello")
            visitor.locator("#terminal-host .xterm").click()
            if width == 390:
                keys=visitor.locator("#terminal-keys")
                keys.get_by_role("button",name="↓").first.click()
                keys.get_by_role("button",name="Enter").first.click()
            else:
                visitor.keyboard.press("ArrowDown")
                visitor.keyboard.press("Enter")
            for _ in range(80):
                if setup.tmux.keys[-2:]==[("%4","Down"),("%4","Enter")]:break
                time.sleep(.05)
            assert setup.tmux.keys[-2:]==[("%4","Down"),("%4","Enter")], setup.tmux.keys[-4:]
            visitor.locator("#chat-mode").click()
            visitor.locator("#model-toggle").click()
            choice=visitor.locator("#model-groups .model-item").filter(has_not_text="原生").first
            if not choice.is_visible():
                visitor.locator("#model-groups .model-group button").first.click()
            choice.click()
            for _ in range(80):
                if setup.tmux.sent and setup.tmux.sent[-1][1].startswith("/model"):break
                time.sleep(.05)
            assert setup.tmux.sent[-1][1].startswith("/model"), setup.tmux.sent[-1:]
            visitor.locator("#input").fill("sample")
            visitor.locator("#send").click()
            for _ in range(80):
                if setup.tmux.sent[-1]==("%4","sample",True):break
                time.sleep(.05)
            assert setup.tmux.sent[-1]==("%4","sample",True)
            assert visitor.evaluate("document.documentElement.scrollWidth <= innerWidth")
            owner.goto(base+"/shares",wait_until="domcontentloaded")
            row=owner.locator(".card").filter(has_text=slug)
            row.get_by_role("button",name="权限").click()
            expect(owner.locator("#perm-terminal")).to_be_checked()
            owner.locator("#perm-terminal").uncheck()
            owner.locator("#perm-input").uncheck()
            fits(owner,"#permissions-dialog label,#permissions-dialog button")
            owner.locator("#permissions-form").get_by_role("button",name="保存").click()
            expect(owner.locator("#permissions-dialog")).not_to_be_visible()
            # Revoking a grant reaches the open page: terminal and composer go, the model menu stays.
            expect(visitor.locator("#terminal-mode-button")).to_be_hidden(timeout=20000)
            expect(visitor.locator("#input")).to_be_hidden()
            expect(visitor.locator("#transcript-messages")).to_contain_text("test")
            expect(visitor.locator("#model-toggle")).to_be_visible()
            visitor.close()
            owner.close()
            print(width,"px pass",flush=True)
        browser.close()

if __name__=="__main__":
    main()
