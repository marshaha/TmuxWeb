"""Render real wire envelopes, linked calls, replies, and quoted examples in Chat."""
from pathlib import Path
import sys
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import relay
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            base = dict(fixture.tmux.panes[0], number=4, host_id="localhost", provider="codex")
            caller = dict(base, id="%99", number=99)
            token = "fa"*12
            question = "检查 <RTL> " + "x"*120
            wire = relay.build_prompt(question, token, "mcp")
            call = {"id":"ba"*6, "parent":"%99", "child":base["id"], "source":"mcp", "relay_ask":True}
            turns = [
                {"id":"q","role":"user","text":wire,"relay_receipt":call},
                {"id":"r","role":"assistant","text":relay.marker(token)+' "已完成"'},
                {"id":"old","role":"user","text":relay.build_prompt("早期的问题","ab"*12,"mcp")},
                {"id":"quoted","role":"user","text":"参考这个示例\n"+wire},
            ]
            for width in (1440,1180,1024,900,834,768,390):
                displayed=turns
                page=browser.new_page(viewport={"width":width,"height":844},service_workers="block")
                def route(r):
                    path=urlsplit(r.request.url).path
                    if path=="/" or path.startswith("/assets/"):
                        res=client.get(path)
                        return r.fulfill(status=res.status_code,body=res.content,content_type=res.headers["content-type"])
                    if path=="/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"Ubuntu","panes":[base,caller]}]})
                    if path.endswith("/transcript"):
                        return r.fulfill(json={"provider":"codex","session_id":"demo","mtime":len(displayed),"messages":displayed,"signature":str(len(displayed))})
                    return r.fulfill(json={"panes":[],"messages":[],"items":[],"prefs":{}})
                page.route("**/*",route)
                page.route_web_socket("**/*",lambda ws:None)
                page.goto("http://tmuxweb.test/?pane=%254")
                cards=page.locator("#transcript-messages .relay-receipt")
                expect(cards).to_have_count(3)
                expect(cards.nth(0).locator(".receipt-route")).to_have_text("#99 → #4")
                expect(cards.nth(0)).to_contain_text("目标会话已回复")
                expect(cards.nth(0).locator("a")).to_have_attribute("href","/?pane=%2599&relay="+call["id"]+"&side=sent")
                expect(cards.nth(1).locator(".receipt-route")).to_have_text("#4 → #99")
                expect(cards.nth(1)).to_contain_text("已完成")
                expect(cards.nth(2).locator(".receipt-route")).to_have_text("MCP → #4")
                expect(cards.nth(2).locator("a")).to_have_count(0)
                assert cards.nth(0).evaluate("el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth+1")
                if width==390:
                    displayed=[dict(turns[0], id=str(i), text=relay.build_prompt(
                        "测试节点预算",f"{i:024x}","mcp")) for i in range(500)]
                    page.reload()
                    expect(cards).to_have_count(500, timeout=15000)
                    assert page.locator("*").count()<=12000
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
