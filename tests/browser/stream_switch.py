"""Exercise the shell fallback → terminal → agent switch without attaching to tmux."""
import json
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    with fixture.client as client, sync_playwright() as pw:
        fixture.login()
        browser = pw.chromium.launch()
        shell, chat = "abc123~%2", "abc123~%1"
        panes = [dict(fixture.tmux.panes[0], id=ref, host_id="abc123", number=number,
                      command=command, provider=provider, title=command, width=65, height=30)
                 for ref, number, command, provider in
                 [(shell, 638, "sudo", None), (chat, 616, "python3", "hermes")]]
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            page = browser.new_page(viewport={"width": width, "height": 844}, has_touch=width==390,
                                    service_workers="block")
            reads, errors, opened, answers = [], [], [], []
            huge = "x" * 70000 + "**tail**"
            page.on("pageerror", lambda error: errors.append(str(error)))

            def route(r):
                path = unquote(urlsplit(r.request.url).path)
                if path == "/" or path.startswith("/assets/"):
                    response = client.get(path)
                    return r.fulfill(status=response.status_code, body=response.content,
                                     content_type=response.headers["content-type"])
                if path == "/api/hosts":
                    return r.fulfill(json={"hosts":[dict(id="abc123", name="Example", kind="ssh", panes=panes)]})
                if shell in path:
                    reads.append(path)
                if path.endswith("/shell-answer"):
                    answers.append(r.request.post_data_json)
                    if len(answers)==3:
                        return r.fulfill(status=409,json={"detail":"stale"})
                    return r.fulfill(json={"status":"sent"})
                if path.endswith("/transcript"):
                    if shell in path:
                        return r.fulfill(status=409, json={"detail":"no transcript"})
                    return r.fulfill(json={"provider":"hermes", "signature":"agent",
                                           "messages":[{"role":"assistant","id":"0","text":huge},
                                                       {"role":"assistant","id":"1","text":"agent answer"}]})
                if path.endswith("/tail"):
                    return r.fulfill(json={"digest":"ok", "text":"ready"})
                return r.fulfill(json={"items":[], "panes":[], "prefs":{}, "recent":[], "favorites":[]})

            def socket(ws):
                path = unquote(urlsplit(ws.url).path)
                if path.endswith(shell):
                    opened.append(ws)
                    if "/ws/panes/" in path:
                        ws.send(json.dumps({"type":"capture", "content":"shell screen"}))
                    else:
                        ws.send("terminal ready")

            def activate(selector):
                button = page.locator(selector)
                if width == 390:
                    button.tap()
                else:
                    button.press("Enter")

            page.route("**/*", route)
            page.route_web_socket("**/*", socket)
            page.add_init_script("""sessionStorage.setItem('tmux-workspace-tabs',JSON.stringify(['abc123~%2','abc123~%1']));
              window.closedSockets=0;
              const close=WebSocket.prototype.close;
              WebSocket.prototype.close=function(...args){
                if (decodeURIComponent(this.url).includes('abc123~%2')) window.closedSockets++;
                return close.apply(this,args);
              };
              const later=window.setTimeout;
              window.setTimeout=(fn,ms,...args)=>{
                if(window.holdFrame && fn?.name==='paintCapture'){
                  window.paintPending=true;
                  ms=800;
                }
                return later(fn,ms,...args);
              };
              window.setHidden=hidden=>{
                Object.defineProperty(document,'hidden',{configurable:true,value:hidden});
                document.dispatchEvent(new Event('visibilitychange'));
              };""")
            page.goto("http://tmuxweb.test/?pane=abc123~%252&mode=chat")
            expect(page.locator("#terminal")).to_contain_text("shell screen")
            expect(page.locator("#agent-progress-elapsed")).to_be_empty()
            def screen(text, cursor=None):
                opened[-1].send(json.dumps({"type":"capture", "content":text, "cursor":cursor}))

            history="\x1b[32m$\x1b[0m echo 'hello' | cat -n\n  hello\n# note\n$ pwd\n"
            screen(history+"/tmp\n$ ")
            chat_view=page.locator(".shell-chat")
            expect(chat_view.locator(".chat-message.user")).to_have_count(2)
            expect(chat_view.locator(".sh-bin").first).to_have_text("echo")
            expect(chat_view.locator(".sh-flag")).to_have_text("-n")
            expect(chat_view.locator(".assistant-body").first).to_contain_text("# note")
            expect(page.locator("#agent-progress-label")).to_have_text("画面有更新")
            page.evaluate("window.firstCommand=document.querySelector('.shell-chat article')")
            screen(history+"<img id=bad> "+'x'*600+"\n$ ")
            expect(chat_view).to_contain_text("<img id=bad>")
            if width==390:
                expect(page.locator("#agent-progress-label")).to_have_text("画面暂无变化",timeout=6500)
            assert page.evaluate("window.firstCommand===document.querySelector('.shell-chat article')")
            assert not page.locator("#bad").count()
            assert chat_view.evaluate("""el=>[el,...el.querySelectorAll('article,pre,code'),document.querySelector('.shell-toggle')]
                .every(row=>row.scrollWidth<=row.clientWidth+1 && row.getBoundingClientRect().right<=innerWidth+1)""")
            activate(".shell-toggle")
            expect(page.locator("#terminal")).to_contain_text("$ pwd")
            expect(chat_view).to_be_hidden()
            activate(".shell-toggle")
            expect(chat_view.locator(".chat-message.user")).to_have_count(2)
            location = "# demo @ local in ~/workspace/" + "a"*130 + " [15:59:22]    "
            history = location+"\n$ cat README\n$ example\n# note\n# demo @ local in /tmp [16:00:01]\n"
            label=page.locator("#agent-progress-label")
            screen(history+"$   \n   \n", {"x":2, "below":1, "command":"zsh"})
            expect(label).to_have_text("Shell 等待输入")
            expect(chat_view.locator(".shell-context").first).to_contain_text("15:59:22")
            expect(chat_view.locator(".assistant-body")).to_have_text("$ example\n# note")
            assert chat_view.evaluate("""el=>[...el.querySelectorAll('.shell-context,.chat-bubble,.shell-prompt')]
                .every(row=>row.scrollWidth<=row.clientWidth+1 && row.getBoundingClientRect().right<=innerWidth+1)""")
            screen(history+"$ ls\n   \n", {"x":4, "below":1, "command":"zsh"})
            expect(label).to_have_text("命令编辑中")
            expect(chat_view.locator(".chat-message.user")).to_have_count(1)
            screen(history+"$ ls\n   \n", {"x":0, "below":0, "command":"zsh"})
            expect(chat_view.locator(".chat-message.user")).to_have_count(2)
            expect(label).to_have_text("画面有更新")
            screen("# demo @ local in ~ [12:34:56]\n\x1b[32m$\x1b[0m sudo id\n[sudo] password for demo:  \n")
            label=page.locator("#agent-progress-label")
            expect(label).to_have_text("等待密码 · 请在终端输入")
            expect(chat_view.locator(".sh-bin")).to_have_text("sudo")
            expect(chat_view.locator(".assistant-body").last).to_contain_text("password for demo")
            assert page.locator("#input").evaluate("el=>el.readOnly")
            assert label.evaluate("el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth+1")
            activate(".shell-toggle")
            expect(page.locator("#terminal")).to_contain_text("sudo id")
            assert page.locator("#input").evaluate("el=>el.readOnly")
            activate(".shell-toggle")
            screen("$ sudo tool\nContinue? [Y/n]")
            expect(label).to_have_text("可能在等待确认 · Y/N")
            expect(page.locator("#input")).to_be_editable()
            screen("$ sudo tool\nContinue? [Y/n] y\ndone\n$ ")
            expect(label).to_have_text("画面有更新")
            assert not any(path.endswith(("/input","/key")) for path in reads)
            def ask(question,kind,tag,job="bash"):
                screen("bash-5.1$ ./ask\n"+question+"  \n",
                       {"x":len(question)+1, "below":0, "command":job,
                        "question":{"kind":kind,"label":question,"id":tag*64}})
            ask("Continue? [Y/n]","confirm","a")
            card=page.locator(".shell-answer")
            expect(card).to_be_visible()
            expect(card.locator("button")).to_be_disabled()
            card.locator("label").first.click()
            card.locator("label").last.click()
            assert not answers
            assert card.evaluate("""el=>[el,...el.querySelectorAll('button,label,legend')]
                .every(r=>r.scrollWidth<=r.clientWidth+1 && r.getBoundingClientRect().right<=innerWidth+1)""")
            activate(".shell-confirm")
            expect(card).to_contain_text("已发送")
            assert answers==[{"observed":"a"*64,"answer":"n"}]
            ask("Name:","text","b","bsd-csh")
            entry=card.locator("input[type=text]")
            entry.fill("demo")
            assert entry.evaluate("el=>el.getBoundingClientRect().right<=innerWidth+1")
            assert len(answers)==1
            activate(".shell-confirm")
            expect(card).to_contain_text("已发送")
            assert answers[-1]=={"observed":"b"*64,"answer":"demo"}
            ask("Press Enter to continue","continue","c","tcsh")
            expect(card).to_contain_text("按回车继续")
            activate(".shell-confirm")
            expect(card).to_contain_text("画面已变化")
            assert answers[-1]=={"observed":"c"*64,"answer":""}
            ask("Password:","text","d")
            expect(label).to_contain_text("等待密码")
            expect(card).to_have_count(0)
            assert page.locator("#input").evaluate("el=>el.readOnly")
            assert not any(path.endswith(("/input","/key")) for path in reads)
            screen("$ run --verbose | cat -n | echo 'done'\noutput\n"*249)
            expect(chat_view.locator("article")).to_have_count(498)
            assert chat_view.evaluate("el=>el.querySelectorAll('*').length<12000")
            screen("unknown prompt")
            expect(page.locator("#terminal")).to_have_text("unknown prompt")
            expect(chat_view).to_be_hidden()
            page.evaluate("setHidden(true)")
            page.wait_for_function("window.closedSockets===1",timeout=2000)
            page.evaluate("setHidden(false)")
            page.wait_for_function("document.querySelector('#agent-progress-elapsed').textContent===''")
            assert len(opened)==2
            screen("$ sudo id\n[sudo] password for demo: ")
            expect(label).to_have_text("等待密码 · 请在终端输入")
            page.evaluate("window.holdFrame=true")
            opened[-1].send(json.dumps({"type":"capture", "content":"stale frame"}))
            page.wait_for_function("window.paintPending")
            activate('#workspace-tabs [data-open="abc123~%1"]')
            expect(page.locator("#transcript-messages")).to_contain_text("agent answer")
            page.wait_for_timeout(950)
            expect(page.locator("#terminal")).to_be_empty()
            expect(page.locator("#agent-progress-label")).to_have_text("idle")
            expect(page.locator("#input")).to_be_editable()
            assert page.evaluate("window.closedSockets")==2
            activate('#workspace-tabs [data-open="abc123~%2"]')
            page.wait_for_function("document.querySelector('#terminal').textContent.includes('shell screen')")
            activate("#terminal-mode-button")
            expect(page.locator("#terminal-host .xterm")).to_be_visible()
            page.wait_for_timeout(150)
            activate('#workspace-tabs [data-open="abc123~%1"]')
            expect(page.locator("#transcript-messages")).to_contain_text("agent answer")
            before=len(reads)
            page.wait_for_timeout(1700)
            assert len(reads)==before, reads[before:]
            assert len(opened)==page.evaluate("window.closedSockets")==4, (width,len(opened))
            assert page.locator("#transcript-messages .plain-message").first.text_content()==huge
            before=len(reads)
            page.goto("http://tmuxweb.test/?pane=abc123~%252")
            expect(page.locator("#terminal-host .xterm")).to_be_visible()
            assert not any(path.endswith("/transcript") for path in reads[before:])
            button='#workspace-tabs [data-open="abc123~%1"]'
            page.locator(button).focus()
            expect(page.locator("#terminal-host .xterm")).to_be_visible()
            activate("#chat-mode")
            expect(page.locator("#terminal")).to_contain_text("shell screen")
            activate(button)
            expect(page.locator("#transcript-messages")).to_contain_text("agent answer")
            activate('#workspace-tabs [data-open="abc123~%2"]')
            expect(page.locator("#terminal")).to_contain_text("shell screen")
            assert not errors, errors
            page.close()
            print(f"{width}px pass", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
