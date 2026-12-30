"""Recent membership, search, navigation and actionable inbox with simulated hosts."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width": width, "height": 844}, has_touch=width == 390,
                                        reduced_motion="reduce", service_workers="block")
                page.set_default_timeout(6000)
                errors, reads = [], []
                page.on("pageerror", lambda e: errors.append(str(e)))
                pane = dict(fixture.tmux.panes[0], number=54, title="编译日志", provider="codex",
                            bot_chat="bot54/chat", session="build")
                def route(r):
                    url = urlsplit(r.request.url)
                    path = url.path
                    if path in ("/", "/home", "/grid") or path.startswith("/assets/"):
                        resp = client.get(path, params=url.query)
                        return r.fulfill(body=resp.content, status=resp.status_code, content_type=resp.headers["content-type"])
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"Studio","panes":[pane,dict(pane,id="%88",number=88,
                            title="未访问同组成员",bot_chat="",session="review")]}]})
                    if path == "/api/home/recent":
                        return r.fulfill(json={"recent":[{"pane":pane["id"],"pinned":True,"label":"发布检查","visited_at":1700001234},
                                                        {"pane":"%999","pinned":True,"title":"备用会话"}]})
                    if path == "/api/pane-projects":
                        return r.fulfill(json={"memberships":{pane["id"]:["开发","回归 <b>"],"%88":["开发","无关项目"]}})
                    if path == "/api/hosts/localhost/agents":
                        reads.append(path)
                        return r.fulfill(json={"bots":[{"id":"bot54","name":"助理","chats":[]}]})
                    if path in ("/api/needs-you/inbox/count", "/api/needs-you/inbox/open"):
                        return r.fulfill(json={"count":1})
                    if path == "/api/needs-you/inbox":
                        return r.fulfill(json={"items":[{"id":7,"pane_id":pane["id"],"pane_alive":True,"title":"确认执行？"}]})
                    return r.fulfill(json={"hosts":[],"items":[],"panes":[],"messages":[],"prefs":{},"favorites":[],"cards":[]})

                page.route("**/*", route)
                page.route_web_socket("**/*", lambda _:None)
                for path in ("/", "/home", "/grid"):
                    reads.clear()
                    page.goto("http://tmuxweb.test"+path)
                    sidebar = page.locator("#sidebar")
                    if width <= (760 if path == "/" else 860):
                        opener = page.locator("#menu" if path == "/" else "#side-open")
                        if opener.is_visible():
                            opener.click()
                    expect(sidebar.locator("#recent-block")).to_be_hidden()
                    assert not reads
                    trigger = sidebar.locator("#recent-view")
                    (trigger.tap if width == 390 else trigger.click)()
                    group = sidebar.locator('[data-section="project/开发"]')
                    row = group.locator('[data-row="'+pane["id"]+'"]')
                    expect(row).to_contain_text("Bot · 助理")
                    for text in ("发布检查", "#54", "Studio", "最近访问"):
                        expect(row).to_contain_text(text)
                    expect(sidebar.locator(".recent-section summary")).to_contain_text(["项目 · 开发","项目 · 回归 <b>"])
                    expect(group.locator(".recent-row")).to_have_count(2)
                    expect(group.locator(".latest")).to_contain_text("发布检查")
                    expect(group.locator('[data-row="%88"]')).to_contain_text("未访问同组成员")
                    expect(group.locator('[data-row="%88"] .when')).to_have_count(0)
                    expect(sidebar.locator('[data-section="project/无关项目"]')).to_have_count(0)
                    expect(sidebar.locator("#pane-search")).to_be_hidden()
                    expect(sidebar.locator('.project-tools [aria-pressed=true]')).to_have_count(1)
                    assert sidebar.locator(".project-tools > *").evaluate_all("""els=>els.length===6 &&
                        els.every(e=>e.scrollWidth<=e.clientWidth+1 && e.scrollHeight<=e.clientHeight+1 &&
                        Math.abs(e.getBoundingClientRect().top-els[0].getBoundingClientRect().top)<1)""")
                    assert sidebar.locator(".recent-row button").evaluate_all("els=>els.every(e=>e.scrollWidth<=e.clientWidth+1)")
                    search = sidebar.locator("#recent-search")
                    assert search.bounding_box()["height"] >= (36 if width == 390 else 30)
                    assert row.locator(".recent-act").first.bounding_box()["height"] == (40 if width == 390 else 28)
                    search.fill("助理 開發 #54")
                    expect(sidebar.locator(".recent-row")).to_have_count(1)
                    search.fill("unmatched")
                    expect(sidebar.locator("#recent-state")).to_contain_text("没有匹配")
                    search.fill("")
                    page.evaluate("TmuxRecents.touch('%88')")
                    expect(group.locator(".latest")).to_contain_text("未访问同组成员")
                    expect(group.locator(".recent-row").first).to_contain_text("#88")
                    page.evaluate("TmuxRecents.setStates({})")
                    expect(trigger).to_have_attribute("aria-pressed","true")
                    if path == "/":
                        sidebar.locator("#inbox-button").click()
                        expect(page.locator("#inbox-list .inbox-go")).to_be_visible()
                        page.locator('[data-inbox-tab="tasks"]').click()
                        expect(page.locator("#inbox-task-empty")).to_be_visible()
                        page.locator("#inbox-close").click()
                        sidebar.locator("#inbox-button").click()
                        expect(page.locator('[data-inbox-tab="pending"]')).to_have_attribute("aria-pressed","true")
                        expect(sidebar.locator("#inbox-badge")).to_have_text("1")
                        page.locator("#inbox-close").click()
                    else:
                        expect(sidebar.locator(".project-tools .inbox-btn")).to_have_attribute("href","/?inbox=1")
                    assert len(reads)==1, reads
                    sidebar.locator("#bot-view").click()
                    expect(sidebar.locator("#recent-block")).to_be_hidden()
                    trigger.click()
                    expect(sidebar.locator("#bot-panel")).to_be_hidden()
                    sidebar.locator("#host-view").click()
                    expect(sidebar.locator("#pane-search")).to_be_visible()
                    expect(sidebar.locator("#host-view")).to_have_attribute("aria-pressed","true")
                    assert not errors, errors
                assert not fixture.tmux.keys
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
