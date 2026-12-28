"""Check local jump ranking, bounded results, keyboard and touch with a synthetic fleet."""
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
            second = dict(first, id="%5", number=5, search_aliases=["old#32"], title="跨节点同步 · " + "Long title " * 16)
            hosts = [{"id":"localhost","name":"开发服务器","panes":[first,second]},
                     {"id":"render","name":"渲染节点","panes":[
                         dict(first,id=f"render~%{n}",number=n,prefix="render",title=f"图形验证 {n}",session="graphics")
                         for n in range(1900,0,-1)]}]
            browser = pw.chromium.launch()
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width":width, "height":844}, has_touch=width==390,
                                        reduced_motion="reduce", service_workers="block")
                writes = []
                searches = []
                def route(r):
                    path = urlsplit(r.request.url).path
                    if path == "/" or path.startswith("/assets/"):
                        res = client.get(path)
                        return r.fulfill(body=res.content, status=res.status_code, content_type=res.headers["content-type"])
                    if r.request.method == "DELETE" or path.endswith(("/input","/keys","/send")):
                        writes.append(path)
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts":hosts})
                    if "search" in path or "ssh" in path:
                        searches.append(path)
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
                expect(page.locator("#workspace-tabs [aria-current]")).to_have_attribute("data-open","%4")
                opener = page.locator("#workspace-open-jump")
                if width == 390:
                    opener.tap()
                else:
                    opener.press("Control+k")
                field = page.get_by_role("combobox",name="搜索会话")
                expect(field).to_be_focused()
                rows = page.locator("#workspace-matches [role=option]")
                expect(rows).to_have_count(32)
                expect(page.locator("#workspace-match-count")).to_contain_text("1902")
                page.evaluate("""async()=>{
                    const list=document.getElementById('workspace-matches'), row=list.firstElementChild;
                    list.scrollTop=120;
                    const top=list.scrollTop;
                    window.dispatchEvent(new Event('tmuxweb:sidebar-hosts'));
                    for(let i=0;i<4;i++)await new Promise(requestAnimationFrame);
                    if(list.firstElementChild!==row || list.scrollTop!==top)throw Error('inventory refresh replaced the options or moved the reader');
                }""")
                page.evaluate("""()=>{
                    const field=document.getElementById('workspace-query');
                    document.getElementById('workspace-jump').close();
                    document.getElementById('workspace-open-jump').click();
                    field.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));
                    if(!document.getElementById('workspace-jump').open || field.hasAttribute('aria-activedescendant'))
                      throw Error('rapid reopen picked a result from the previous search');
                }""")
                expect(rows).to_have_count(32)
                before=field.bounding_box()["y"]
                field.fill("old#32")
                expect(rows).to_have_count(1)
                expect(rows.first).to_contain_text("#5")
                field.fill("渲染節點 1899")
                expect(rows).to_have_count(1)
                assert abs(before-field.bounding_box()["y"])<=1, (width,before,field.bounding_box())
                if width==390:
                    # The visible viewport shrinks while typing on a screen keyboard.
                    page.set_viewport_size({"width":390,"height":380})
                    expect(field).to_be_focused()
                    bounds=page.locator("#workspace-jump").bounding_box()
                    assert bounds["y"]>=0 and bounds["y"]+bounds["height"]<=380, bounds
                    page.set_viewport_size({"width":390,"height":844})
                expect(rows.first).to_contain_text("render#1899")
                field.fill("does-not-exist")
                expect(rows).to_have_count(0)
                field.press("Enter")
                expect(field).to_be_visible()
                field.fill("#32")
                expect(rows.first.locator(".workspace-match-ref")).to_have_text("render#32")
                field.fill("render#32")
                expect(rows.first).to_contain_text("图形验证 32")
                field.press("ArrowDown")
                field.press("ArrowUp")
                assert field.get_attribute("aria-activedescendant") == rows.first.get_attribute("id")
                assert page.locator("#workspace-jump").evaluate("d=>d.scrollWidth<=d.clientWidth+1")
                assert rows.evaluate_all("rows=>rows.every(r=>r.scrollWidth<=r.clientWidth+1)")
                if width == 390:
                    rows.first.tap()
                else:
                    field.press("Enter")
                expect(page.locator("#workspace-tabs [aria-current]")).to_have_attribute("data-open","render~%32")
                # Open, type a new exact target and accept before the next animation frame.
                page.evaluate("""() => {
                  document.getElementById('workspace-open-jump').click();
                  const input=document.getElementById('workspace-query');
                  input.value='render#33';
                  input.dispatchEvent(new Event('input',{bubbles:true}));
                  input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));
                }""")
                expect(page.locator("#workspace-tabs [aria-current]")).to_have_attribute("data-open","render~%33")
                opener.click()
                field.fill("渲染节点")
                field.press("Escape")
                expect(field).to_be_hidden()
                expect(opener).to_be_focused()
                page.locator("#input").focus()
                page.keyboard.press("Control+k")
                expect(field).to_be_hidden()
                assert not searches and not writes, (searches,writes)
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
