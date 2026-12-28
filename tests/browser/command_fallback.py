"""Use real Chat and FastAPI endpoints against an isolated foreground Codex fixture."""
from pathlib import Path
import sys
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_terminal_selection import CommandBackend
from tests.test_federation import federation_app, memory_stores


def main():
    with sync_playwright() as pw, patch('terminal_selection.runtime_identity.foreground_stamp',return_value="fixture/1"):
        browser = pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            backend = CommandBackend()
            server = TestClient(federation_app(backend,*memory_stores()))
            server.post('/login',data={'password':'unit-test-admin-password'})
            page = browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,service_workers="block")
            failures, writes = [], []
            page.on('pageerror',lambda error: failures.append(str(error)))
            page.set_default_timeout(5000)

            def route(r):
                url = urlsplit(r.request.url)
                path = url.path
                if path.endswith("/transcript"):
                    return r.fulfill(json={"provider":"codex","messages":[],"open_questions":[]})
                if path.endswith(("/position","/choose","/key","/native-form")) and r.request.method == "POST":
                    writes.append((path,r.request.post_data_json))
                    result = server.post(path,json=r.request.post_data_json)
                    return r.fulfill(status=result.status_code,json=result.json())
                if path.endswith("/native-form"):
                    return r.fulfill(json={"status":"closed"})
                if path in ("/","/api/hosts") or path.startswith("/assets/") or path.endswith(("/tail","/prompt")):
                    response = server.get(path,params=url.query)
                    return r.fulfill(status=response.status_code,body=response.content,
                                     content_type=response.headers.get("content-type","application/octet-stream"))
                return r.fulfill(json={"panes":[],"messages":[],"prefs":{},"items":[]})

            page.route("**/*",route)
            page.route_web_socket("**/*",lambda socket: socket.close())
            page.goto("http://tmuxweb.test/?pane=%254",wait_until="domcontentloaded")
            card = page.locator("#interaction-inline #prompt-card")
            radios = card.get_by_role("radio")
            expect(radios).to_have_count(3,timeout=9000)
            expect(card).to_contain_text("$ printf fixture")
            radios.last.click()
            choice = radios.nth(1)
            choice.tap() if width==390 else choice.click()
            expect(choice).to_be_checked()
            expect(card.locator(".prompt-foot button:visible:not(#prompt-card-terminal):not(#prompt-card-recheck)")).to_have_count(1)
            button = card.get_by_role("button",name="直接按 P · 记住前缀")
            expect(button).to_be_visible()
            assert card.evaluate("""el => el.scrollWidth <= el.clientWidth+1 &&
                Array.from(el.querySelectorAll('button,label')).every(b=> !b.offsetWidth ||
                   b.scrollWidth<=b.clientWidth+1 && b.scrollHeight<=b.clientHeight+1)""")
            assert not backend.position_keys and not writes
            with page.expect_response(lambda r:r.url.endswith("/key")) as done:
                if width == 390:
                    button.tap()
                elif width == 834:
                    button.press("Enter")
                else:
                    button.click()
            assert done.value.json().get("key")=="p", done.value.text()
            expect(card).to_be_hidden()
            assert len(writes)==1 and writes[0][1]=={"key":"p"}
            assert not backend.position_keys and backend.keys==[("%4","p")]
            assert not failures,failures
            # A single native request uses the same one-key path, even if the position ticket expired.
            backend.pid = str(int(backend.pid)+1)
            backend.panes[0]["pane_pid"] = backend.pid
            backend.live = True
            backend.selected = 0
            backend.keys.clear()
            writes.clear()
            tail = server.get("/api/panes/%254/tail?color=1").json()
            position = tail["codex_position_approval"]["position"]
            position["snapshot"] = "0"*64  # short-lived ticket expired while the card was open
            native = {"revision":"native","provider":"Codex","kind":"approval","approval_type":"command",
                      "prefix_choice":{"prefix":"printf","position":position},
                      "questions":[{"id":"decision","title":"允许执行这条命令？","description":"printf fixture",
                                    "choices":["仅批准这一次","拒绝此次命令"]}]}
            page.route("**/native-form",lambda r:r.fulfill(json={"status":"open","form":native}))
            page.evaluate("TmuxNativeForm.focusRequest('%4','native')")
            article = page.locator('#native-form')
            prefix = article.get_by_role('radio',name="批准并记住命令前缀 · printf")
            prefix.tap() if width == 390 else prefix.click()
            expect(article.locator("form button:visible")).to_have_count(1)
            submit = article.get_by_role("button",name="直接按 P · 记住前缀")
            assert submit.evaluate("b=> b.scrollWidth<=b.clientWidth+1 && b.scrollHeight<=b.clientHeight+1")
            assert not backend.position_keys and not writes
            with page.expect_response(lambda r:r.url.endswith("/key")) as done:
                submit.tap() if width==390 else submit.click()
            assert done.value.json().get("key")=="p"
            assert len(writes)==1 and writes[0][1]=={"key":"p"}
            assert not backend.position_keys and backend.keys==[("%4","p")]
            assert not failures,failures
            page.close()
            server.close()
            print(f"{width}px pass",flush=True)
        browser.close()


if __name__=="__main__":
    main()
