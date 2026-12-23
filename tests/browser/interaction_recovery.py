"""Exercise native and hook approvals using the shipped cards and simulated requests."""
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


WEB = Path(__file__).resolve().parents[2] / "web"


def main():
    html = (WEB / "index.html").read_text()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            page = browser.new_page(viewport={"width": width, "height": 840}, has_touch=width == 390)
            page.set_default_timeout(3000)
            failures = []
            page.on("pageerror", lambda exc: failures.append(str(exc)))
            page.route("**/*", lambda req: req.fulfill(body="<html></html>", content_type="text/html"))
            page.goto("http://tmuxweb.test/")
            page.evaluate("""html => {
              const doc = new DOMParser().parseFromString(html,'text/html');
              document.head.append(...doc.querySelectorAll('style'));
              const host = document.createElement('section');
              host.id = 'interaction-inline';
              document.body.append(host);
              host.append(doc.getElementById('native-form'),doc.getElementById('prompt-card'));
              window.posts = [];
              window.fetch = async (url, init) => {
                if (init.method === 'POST') {
                  posts.push(JSON.parse(init.body));
                  throw Error('lost acknowledgement');
                }
                if (!window.reply) throw Error('connection interrupted');
                return {ok:true,json:async () => structuredClone(window.reply)};
              };
              window.live = {status:'open',form:{revision:'first',provider:'Codex',kind:'approval',
                approval_type:'command',questions:[{id:'decision',title:'是否允许运行此命令？',
                choices:['仅批准这一次','拒绝此次命令']}]}};
              window.reply = live;
              window.check = () => TmuxNativeForm.focusRequest('%4','first');
            }""", html)
            page.add_style_tag(content="body{display:block!important;margin:0;padding:8px} #interaction-inline{display:block!important} #prompt-card{position:static!important}")
            for script in ("native-form", "prompt-card"):
                page.add_script_tag(path=WEB / "assets" / (script + ".js"))
            page.evaluate("TmuxNativeForm.sync('%4',null,true,true,'Codex')")
            def check_size():
                assert page.evaluate("""Array.from(document.querySelectorAll('button,label')).every(
                    el=>!el.offsetWidth || el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1)""")

            choice = page.locator('#native-form input').last
            send = page.locator('#native-form button[type=submit]')
            recheck = page.locator('#native-recheck')
            choice.tap() if width == 390 else choice.click()
            for response in (None, {"status": "unavailable"}, {"status": "closed"}):
                page.evaluate("value => { window.reply = value; check(); }", response)
                expect(send).to_be_disabled()
                expect(choice).to_be_checked()
                expect(recheck).to_be_visible()
                check_size()
                page.evaluate("window.reply = live")
                recheck.click()
                expect(send).to_be_enabled()
                expect(choice).to_be_checked()
            send.click()
            expect(recheck).to_be_visible()
            recheck.click()
            expect(send).to_be_disabled()
            assert page.evaluate("posts.length === 1 && posts[0].answers.decision.indices[0] === 1")
            page.evaluate("live.form.revision = 'second'")
            recheck.click()
            expect(send).to_be_enabled()
            expect(choice).not_to_be_checked()
            page.evaluate("""async () => {
              await TmuxNativeForm.sync('',null);
              window.card = {revision:'r1',screen_revision:'s',source:'codex_command_approval',
                read_only:false,verified:true,options:[{label:'仅批准这一次'},{label:'拒绝此次命令'}]};
              TmuxPrompt.start(()=>'%4',()=>card);
              TmuxPrompt.observeCodexScreen('%4','s',card,true);
            }""")
            decline = page.locator('#prompt-card input').last
            decline.tap() if width == 390 else decline.click()
            page.evaluate("TmuxPrompt.observeCodexScreen('%4','',null,false,true)")
            expect(page.locator('#prompt-card-confirm')).to_be_disabled()
            expect(page.locator('#prompt-card-recheck')).to_be_visible()
            check_size()
            page.evaluate("TmuxPrompt.observeCodexScreen('%4','s',card,true)")
            expect(decline).to_be_checked()
            expect(page.locator('#prompt-card-confirm')).to_be_enabled()
            assert not failures, failures
            page.close()
            print(f"{width}px pass", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
