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
              host.append(doc.getElementById('native-form'),doc.getElementById('prompt-card'),doc.getElementById('terminal-position'));
              window.posts = [];
              window.keys = [];
              window.reads = 0;
              window.fetch = async (url, init) => {
                if (url.endsWith('/key')) {
                  const {key}=JSON.parse(init.body);
                  keys.push([url,key]);
                  if(window.dropKey) throw Error("lost key acknowledgement");
                  return {ok:true,json:async()=>({status:'sent',pane:'%4',key})};
                }
                if (init.method === 'POST') {
                  posts.push(JSON.parse(init.body));
                  throw Error('lost acknowledgement');
                }
                reads++;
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
            for script in ("terminal-selection", "native-form", "prompt-card"):
                page.add_script_tag(path=WEB / "assets" / (script + ".js"))
            page.evaluate("TmuxNativeForm.sync('%4',null,true,true,'Codex')")
            def check_size():
                assert page.evaluate("""Array.from(document.querySelectorAll('button,label')).every(
                    el=>!el.offsetWidth || el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1)""")

            choice = page.locator('#native-form input').last
            send = page.locator('#native-form button[type=submit]')
            recheck = page.locator('#native-recheck')
            choice.tap() if width == 390 else choice.click()
            expect(page.locator('#native-form form button')).to_have_count(1)
            expect(send).to_have_text("直接按 Esc · 拒绝")
            check_size()
            for response in (None, {"status": "unavailable"}, {"status": "closed"}):
                page.evaluate("value => { window.reply = value; check(); }", response)
                expect(choice).to_be_checked()
                if response and response["status"]=="closed":
                    expect(send).to_be_disabled()
                else:
                    expect(send).to_be_enabled()
                    expect(choice).to_be_enabled()
                    expect(send).to_have_text("直接按 Esc · 拒绝")
                expect(recheck).to_be_visible()
                check_size()
                page.evaluate("window.reply = live")
                recheck.click()
                expect(send).to_be_enabled()
                expect(choice).to_be_checked()
            # Two open requests must use the revision-specific API, never a blind keystroke.
            page.evaluate("live.forms=[live.form,{...live.form,revision:'queued'}];check()")
            expect(send).to_have_text("提交审批决定")
            send.click()
            expect(recheck).to_be_visible()
            recheck.click()
            expect(send).to_be_disabled()
            assert page.evaluate("keys.length === 0")
            assert page.evaluate("posts.length === 1 && posts[0].answers.decision.indices[0] === 1")
            page.evaluate("delete live.forms; live.form.revision = 'second'")
            recheck.click()
            expect(send).to_be_disabled()
            expect(choice).not_to_be_checked()
            page.evaluate("window.reply=null; TmuxNativeForm.focusRequest('%4','second')")
            expect(send).to_be_visible()
            expect(send).to_be_disabled()
            choice.click()
            once=page.locator('#native-form input').first
            once.tap() if width==390 else once.click()
            expect(once).to_be_checked()
            expect(send).to_have_text("直接按 Y · 仅批准一次")
            check_size()
            count=page.evaluate("reads")
            assert page.evaluate("keys.length===0")
            send.tap() if width==390 else send.click()
            expect(send).to_be_hidden()
            assert page.evaluate("keys") == [["/api/panes/%254/key","y"]]
            assert page.evaluate("reads")==count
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
            page.evaluate("""() => {
              TmuxPrompt.refresh();
              TmuxPrompt.start(()=>'%4',()=>null,()=>{},null,()=>{},()=>true);
              window.screenOnly = {revision:'screen-raw',source:'codex_screen_notice',kind:'notice',
                read_only:true,choices:['仅批准这一次','拒绝，返回 Codex'],selected:0,hint:'$ printf hello',options:[]};
              TmuxPrompt.observeCodexScreen('%4','raw',screenOnly,false,true);
            }""")
            expect(decline).to_be_enabled()
            decline.tap() if width==390 else decline.click()
            confirm=page.locator('#prompt-card-confirm')
            expect(confirm).to_have_text('直接按 Esc · 拒绝')
            before=page.evaluate("reads")
            confirm.tap() if width==390 else confirm.click()
            expect(page.locator('#prompt-card')).to_be_hidden()
            assert page.evaluate("keys") == [["/api/panes/%254/key","y"],["/api/panes/%254/key","Escape"]]
            assert page.evaluate("reads")==before
            page.evaluate("""() => {
              TmuxPrompt.refresh();
              TmuxPrompt.start(()=>'%4',()=>null,()=>{},null,()=>{},()=>false);
              TmuxPrompt.observeCodexScreen('%4','raw',screenOnly);
            }""")
            expect(page.locator('#prompt-card input')).to_have_count(0)
            expect(confirm).to_be_hidden()
            page.evaluate("""() => {
              TmuxPrompt.refresh();
              TmuxPrompt.start(()=>'%4',()=>card,()=>{},null,()=>{},()=>true);
              TmuxPrompt.observeCodexScreen('%4','s',card,true);
            }""")
            decline.click()
            expect(page.locator('#prompt-card-key')).to_have_count(0)
            expect(confirm).to_have_text('直接按 Esc · 拒绝')
            check_size()
            confirm.click()
            expect(page.locator('#prompt-card')).to_be_hidden()
            assert page.evaluate("keys.length === 3 && keys[2][1] === 'Escape'")
            page.evaluate("""async () => {
              window.dropKey = true;
              window.reply = live;
              live.form.revision = 'lost';
              await TmuxNativeForm.sync('%4',null,true,true,'Codex');
            }""")
            choice.click()
            send.click()
            expect(recheck).to_be_visible()
            recheck.click()
            expect(send).to_be_disabled()
            assert page.evaluate("keys.length === 4 && posts.length === 1")
            assert not failures, failures
            page.close()
            print(f"{width}px pass", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
