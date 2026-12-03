"""Create a bot and later select it for a second Chat at every supported width."""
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
        browser=pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page=browser.new_page(viewport={"width":width,"height":844},service_workers="block")
            requests=[]
            errors=[]
            page.on("pageerror",lambda e:errors.append(str(e)))
            ident="f"*24
            def route(r):
                path=urlsplit(r.request.url).path
                if path=="/" or path.startswith("/assets/"):
                    res=client.get(path)
                    return r.fulfill(status=res.status_code,body=res.content,content_type=res.headers.get("content-type","text/plain"))
                if path=="/api/hosts":
                    return r.fulfill(json={"hosts":[{"id":"localhost","kind":"local","name":"Local","panes":[]}]})
                if path.endswith("/agents"):
                    return r.fulfill(json={"bot_agents":["codex"],"agents":[{"name":"codex","label":"Codex"}],
                        "bots":[{"name":"评审","agent":"codex","id":ident,"home":"/sample/bots/"+ident}] if requests else []})
                if path=="/api/sessions":
                    requests.append(r.request.post_data_json)
                    return r.fulfill(json={"session":{"session":"bot-review"},"panes":[]})
                return r.fulfill(json={"items":[],"hosts":[],"panes":[],"prefs":{},"cards":[]})
            page.route("**/*",route)
            page.route_web_socket("**/*",lambda _:None)
            page.goto("http://tmuxweb.test/")
            for choice in ("new",ident):
                button=page.locator('[data-new-session="localhost"]').first
                button.wait_for(state="attached")
                if page.locator('#menu').is_visible() and not button.is_visible():
                    page.locator('#menu').click()
                elif page.locator('#menu').is_visible() and choice=="new":
                    page.locator('#menu').click()
                button.click()
                page.locator("#session-bot").select_option(choice)
                if choice=="new":
                    page.locator("#session-bot-name").fill("评审")
                else:
                    expect(page.locator("#session-agent")).to_be_disabled()
                expect(page.locator("#session-path")).to_be_hidden()
                for el in page.locator("#session-dialog button:visible,#session-dialog label:visible").all():
                    assert el.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                page.locator("#session-create").click()
                expect(page.locator("#session-dialog")).to_be_hidden()
            assert requests[0]["bot_name"]=="评审" and requests[1]["bot_id"]==ident
            assert requests[0]["chat_id"]!=requests[1]["chat_id"]
            assert all(r["agent"]=="codex" and not r["path"] for r in requests)
            assert not errors,errors
            page.close()
            print(f"{width}px pass",flush=True)
        browser.close()

if __name__=="__main__":
    main()
