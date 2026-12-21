"""Test compact tool execution rows on the real Chat page with synthetic traffic."""
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs,urlsplit,unquote

from playwright.sync_api import expect,sync_playwright

sys.path.insert(0,str(Path.cwd()))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture=TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client,sync_playwright() as pw:
            fixture.login()
            browser=pw.chromium.launch()
            assets={}
            for width in (1440,1180,1024,900,834,768,390):
                page=browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,service_workers="block")
                page.set_default_timeout(7000)
                errors,writes=[],[]
                revision = 1
                page.on("pageerror",lambda e:errors.append(str(e)))
                def route(r):
                    path=urlsplit(r.request.url).path
                    if path=="/" or path.startswith("/assets/"):
                        if path not in assets:
                            a=client.get(path)
                            assets[path]=a.status_code,a.headers["content-type"],a.content
                        status,mime,data=assets[path]
                        return r.fulfill(status=status,content_type=mime,body=data)
                    if path=="/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"模拟主机","panes":[
                            dict(fixture.tmux.panes[0],id="%"+str(i),number=i,title=f"会话 {i}",provider="codex") for i in (4,5,6)]}]})
                    if path.endswith('/transcript'):
                        items = [dict(name="functions.exec_command",status="failed",timestamp=1750000000),
                                 dict(name="ReadFile",status="returned"),
                                 dict(name="mcp__server__" + "very_long_name_"*7,status="called")]
                        data = dict(provider="codex",session_id="fake",signature="rev"+str(revision),waiting=revision in (1,2,5))
                        now=time.time()
                        items[0].update(program="git", preview="git diff --stat")
                        items[1].update(name="delegate_task", agents=2, timestamp=now-18,preview="检查编译日志 <img src=x>")
                        items[-1].update(timestamp=now-5)
                        if revision == 1:
                            data.update(messages=[dict(id="u",role="user",text="检查部署日志")])
                        elif revision == 2:
                            items[-1].update(status="returned",returned_at=now-3)
                            items[1].update(returned_at=now)
                            data.update(incremental=True,messages=[])
                        elif revision == 3:
                            data.update(incremental=True,messages=[dict(id="u2",role="user",text="下一轮")])
                        elif revision in (5,6):
                            items=[dict(name="process_manage",action="wait",status="called",timestamp=now-120)]
                            data.update(messages=[dict(id="u",role="user",text="检查"),dict(id="a",role="assistant",text="查进度",turn_final=revision==6)])
                        else:
                            items = [dict(name="read_file",status="returned")] * 32
                            data.update(messages=[dict(id=str(i),role="assistant",text="ok") for i in range(499)]
                                        +[dict(id="u",role="user",text="长记录")])
                        if revision != 3 or width==390:  # Simulate a stale anchor after sending a new message.
                            data.update(tool_steps=dict(anchor="u",items=items,truncated=revision==4))
                        return r.fulfill(json=data)
                    if r.request.method!="GET" and path.endswith(("/keys","/send","/input","/sessions")):
                        writes.append(path)
                    return r.fulfill(json={"hosts":[],"items":[],"panes":[],"prefs":{},"nodes":[]})
                page.route("**/*",route)
                page.route_web_socket("**/*",lambda _:None)
                page.goto("http://tmuxweb.test/?pane=%254",wait_until="domcontentloaded")
                box = page.locator('#transcript-messages .tool-steps')
                summary = box.locator("summary")
                expect(summary).to_contain_text("3 步")
                expect(summary).to_contain_text("工作中")
                expect(summary).to_contain_text("1 项失败")
                expect(box.locator("ol")).not_to_be_visible()
                assert summary.evaluate("el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth")
                if width == 390:
                    summary.tap()
                else:
                    summary.focus()
                    page.keyboard.press("Space")
                rows = box.locator("li")
                expect(rows.first).to_contain_text("运行命令")
                expect(rows.first).to_contain_text("失败")
                expect(rows.first).to_contain_text("git diff --stat")
                expect(rows.nth(1)).to_contain_text("检查编译日志 <img src=x>")
                expect(box.locator("img")).to_have_count(0)
                expect(rows.nth(1)).to_contain_text("派出子 Agent × 2")
                expect(rows.last).to_contain_text("已调用")
                assert box.evaluate("""el=>[el,...el.querySelectorAll('li,li span')].every(
                  x=>x.scrollWidth<=x.clientWidth+1 && x.getBoundingClientRect().right<=innerWidth)""")
                page.evaluate("""() => {
                    window.firstBubble=document.querySelector('#transcript-messages .chat-message');
                    window.firstControl=document.querySelector('.tool-steps summary');
                }""")
                revision=2
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(rows.last).to_contain_text("已返回",timeout=14000)
                expect(rows.last).to_be_visible()
                expect(summary).to_contain_text("派出子 Agent × 2")
                expect(summary).to_contain_text("检查编译日志")
                expect(rows.nth(1)).to_contain_text("18s")
                assert page.evaluate("""() => firstBubble===document.querySelector('#transcript-messages .chat-message')
                                      && firstControl===document.querySelector('.tool-steps summary')""")
                expect(page.locator('#transcript-messages .chat-message')).to_have_count(1)
                summary.click()
                expect(box.locator("ol")).not_to_be_visible()
                revision=3
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(box).to_have_count(0,timeout=14000)
                revision=4
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(summary).to_contain_text("最近 32 步",timeout=14000)
                expect(page.locator('#transcript-messages .chat-message')).to_have_count(500)
                assert page.locator("#transcript-messages *").count()<12000
                revision=5
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(summary).to_contain_text("等待进程",timeout=14000)
                expect(summary).to_contain_text("等待更新")
                expect(summary).to_contain_text("2 分钟前")
                expect(box).to_have_count(1)
                assert box.evaluate("e=>e===e.parentElement.lastElementChild")
                revision=6
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(summary).to_contain_text("最近活动",timeout=14000)
                assert not errors and not writes,(errors,writes)
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()
        fixture.doCleanups()


if __name__=="__main__":
    main()
