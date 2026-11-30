"""The host card reports the installed revision on desktop and phone."""
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

HTML = (Path(__file__).resolve().parents[2] / "web/hosts.html").read_text()
HOST = {"id":"m", "name":"macmini", "hostname":"macmini-build-server.internal.example", "username":"tester", "port":22,
        "fingerprint":"SHA256:"+"x"*44,"tmux_path":"/work/tmux/bin/tmux","transport":"agent","agent_online":True, "skill_sync":{"count":12,"version":"abcdef01"*8,"ok":False}}

def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width, "height":850})
            def route(r):
                path = urlsplit(r.request.url).path
                if path == "/hosts":
                    return r.fulfill(content_type="text/html",body=HTML)
                if path == "/api/remote-hosts":
                    return r.fulfill(json={"hosts":[HOST]})
                if path == "/api/fed/nodes":
                    return r.fulfill(json={"nodes":[{"id":"child","label":"测试子节点","prefix":"remote",
                        "base_url":"https://peer.internal.example","fallback_url":"http://100.64.0.24:8787"}]})
                return r.fulfill(json={})
            page.route("**/*", route)
            page.goto("http://fixture/hosts")
            expect(page).to_have_title("服务器管理 · Tmux Chat")
            expect(page.locator("main details[open]")).to_have_count(0)
            sections = page.locator("main > details > summary")
            expect(sections).to_have_count(3)
            for summary in sections.all():
                expect(summary).to_be_visible()
                assert summary.evaluate("""e=>e.clientHeight>=44 && e.scrollWidth<=e.clientWidth+1
                    && e.getBoundingClientRect().right<=innerWidth""")
            server = page.locator("#server-panel > summary")
            server.focus()
            page.keyboard.press("Enter")
            expect(page.locator("#list article")).to_be_visible()
            node = page.locator("#node-panel > summary")
            node.click()
            page.locator("#child-name").fill("test-node")
            node.focus()
            page.keyboard.press("Space")
            expect(page.locator("#child-name")).to_be_hidden()
            expect(page.locator("#list article")).to_be_visible()
            node.click()
            expect(page.locator("#child-name")).to_have_value("test-node")
            expect(page.locator("#host-count")).to_have_text("1")
            card = page.locator("#list article")
            expect(card).to_contain_text("12 个 Skill · abcdef01 · 同步失败")
            assert card.evaluate("""el => {
                const r=el.getBoundingClientRect();
                return r.left >= 0 && r.right <= innerWidth &&
                  [...el.querySelectorAll('.agent-line,button')].filter(e=>e.offsetWidth)
                  .every(e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=r.right);
            }""")
            details=card.locator(".connection-details")
            expect(details.locator(".meta")).to_be_hidden()
            details.locator("summary").click()
            expect(details.locator(".meta")).to_contain_text(HOST["fingerprint"])
            for record in (card, page.locator("#child-list article")):
                assert record.evaluate("""el=>{
                    const box=el.getBoundingClientRect();
                    const info=el.querySelector('.host-main').getBoundingClientRect();
                    const tools=el.querySelector('.row-actions').getBoundingClientRect();
                    return el.scrollWidth<=el.clientWidth+1 && info.width>=Math.min(270,box.width*.80)
                       && (innerWidth>760 || tools.top>=info.bottom)
                       && [...el.querySelectorAll('button')].every(b=>b.scrollWidth<=b.clientWidth+1
                              && b.getBoundingClientRect().right<=box.right);
                }""")
            page.close()
            print(f"{width} px pass",flush=True)
        browser.close()

if __name__ == "__main__":
    main()
