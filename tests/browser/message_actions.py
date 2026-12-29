"""Exercise the workspace using fake sessions and file listings at each supported width."""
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
            first = dict(fixture.tmux.panes[0], number=4, title="实现会话索引", provider="codex")
            second = dict(first, id="%5", number=5, title="跨节点同步 · " + "Long title " * 16)
            browser = pw.chromium.launch()
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width":width, "height":844}, has_touch=width==390,
                                        reduced_motion="reduce", service_workers="block")
                writes = []
                def route(r):
                    path = urlsplit(r.request.url).path
                    if path == "/" or path.startswith("/assets/"):
                        res = client.get(path)
                        return r.fulfill(body=res.content, status=res.status_code, content_type=res.headers["content-type"])
                    if r.request.method == "DELETE" or path.endswith(("/input","/keys","/send")):
                        writes.append(path)
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"开发服务器","panes":[first,second]}]})
                    if path.endswith("/transcript"):
                        return r.fulfill(json={"session_id":"fixture", "mtime":1, "provider":"codex",
                            "messages":[{"id":"1","role":"user","text":"检查索引读取的性能。"},
                                        {"id":"2","role":"assistant","text":"已检查索引读取路径。\n\n- 缓存命中时直接返回\n- 新消息按时间追加"}]})
                    if path.endswith("/files"):
                        return r.fulfill(json={"path":"/workspace","entries":[{"name":"README.md","path":"/workspace/README.md","size":300,"type":"file"}]})
                    return r.fulfill(json={"items":[], "panes":[], "prefs":{}, "messages":[]})

                page.route("**/*", route)
                page.route_web_socket("**/*", lambda ws: None)
                page.goto("http://tmuxweb.test/?pane=%254")
                user=page.locator('.chat-message[data-id="1"]')
                assistant=page.locator('.chat-message[data-id="2"]')
                edit=user.get_by_role("button",name="编辑后再次发送")
                duplicate=assistant.get_by_role("button",name="复制全部")
                expect(edit).to_be_visible()
                expect(assistant.locator("[data-msg-resend]")).to_have_count(0)
                expect(duplicate).to_be_visible()
                page.evaluate("""()=>{window.copied=[];document.execCommand=op=>{
                    if(op!=='copy')return false;
                    window.copied.push(document.activeElement.value);
                    return true;
                }}""")
                edit.press("Enter")
                composer=page.locator("#input")
                expect(composer).to_be_focused()
                expect(composer).to_have_value("检查索引读取的性能。")
                duplicate.focus()
                duplicate.press("Enter")
                copied=assistant.get_by_role("button",name="已复制")
                expect(copied).to_be_visible()
                status=page.locator("#copy-status")
                expect(status).to_have_text("复制成功")
                expect(status).to_have_css("opacity", "1")
                copied.press("Enter")
                expect(status).to_have_text("复制成功")
                expect(duplicate).to_be_visible(timeout=4000)
                expect(duplicate).to_be_focused()
                assert page.evaluate("copied.length===2 && copied.every(text=>text.includes('缓存命中时直接返回'))")
                for action in (edit,duplicate):
                    assert action.evaluate("b=>b.scrollWidth<=b.clientWidth+1")
                    assert action.evaluate("b=>getComputedStyle(b,'::before').maskImage!=='none'")
                    if width==390:
                        assert action.bounding_box()["height"]>=44
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                expect(status).to_be_empty()
                page.evaluate("document.execCommand=()=>false")
                duplicate.tap() if width==390 else duplicate.click()
                manual=page.get_by_role("dialog",name="手动复制")
                expect(manual).to_be_visible()
                expect(status).to_have_text("复制失败")
                assert "缓存命中时直接返回" in manual.locator("textarea").input_value()
                manual.get_by_role("button",name="关闭").click()
                expect(manual).to_have_count(0)
                assert not writes
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
