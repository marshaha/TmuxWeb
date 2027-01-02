"""Exercise the host tree and normal Chat using a synthetic native dsh stream."""
from pathlib import Path
import sys
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_plugins import make_app, PASSWORD


def check_preview_contrast(page):
    # Compare computed foreground with the nearest painted ancestor. Fixture surfaces
    # are opaque, and transitions are disabled before sampling the settled theme.
    colors = r"""nodes => {
        const canvas=document.createElement('canvas');
        const ctx=canvas.getContext('2d',{willReadFrequently:true});
        function luminance(color) {
            ctx.fillStyle=color;ctx.fillRect(0,0,1,1);
            const channels = [...ctx.getImageData(0,0,1,1).data].slice(0,3).map(n => {
                const c = Number(n)/255;
                return c<=0.04045 ? c/12.92 : ((c+0.055)/1.055)**2.4;
            });
            return .2126*channels[0]+.7152*channels[1]+.0722*channels[2];
        }
        return nodes.filter(n=>n.getClientRects().length).map(n=>{
            let bg='rgb(255,255,255)';
            for(let p=n;p;p=p.parentElement){
                const c=getComputedStyle(p).backgroundColor;
                if(c!=='rgba(0, 0, 0, 0)' && c!=='transparent'){bg=c;break;}
            }
            const a=luminance(getComputedStyle(n).color),b=luminance(bg);
            return [n.id||n.tagName,(Math.max(a,b)+.05)/(Math.min(a,b)+.05)];
        });
    }"""
    targets=page.locator("#md-title,#md-path,.md-tools :is(a,button),#md-picker,#md-body :is(h2,strong,blockquote,th,td,code,.block-kind,.block-btn)")
    page.emulate_media(reduced_motion="reduce")
    for theme in ("orca","warm","chatgpt","claude","github","night","claude-code"):
        page.evaluate("theme=>TmuxTheme.set(theme)",theme)
        ratios=targets.evaluate_all(colors)
        assert ratios and min(value for _,value in ratios)>=4.5, (theme, ratios)
    page.evaluate("TmuxTheme.set('orca')")


def check_dsh_marker(group):
    summary = group.locator(':scope > summary')
    expect(summary).to_have_attribute('title','dsh')
    label = summary.locator('.tree-label')
    expect(label).to_have_text('dsh')
    expect(label).to_be_visible()
    assert summary.evaluate("""s=>{
      const peer=s.parentElement.parentElement.querySelector(':scope > details[data-tree="localhost/real"] > summary');
      const marker=row=>row.querySelector('.caret') ? getComputedStyle(row.querySelector('.caret')) : getComputedStyle(row,'::before');
      const a=marker(s), b=marker(peer), text=s.querySelector('.tree-label');
      const range=document.createRange();
      range.selectNodeContents(text);
      return ['content','fontFamily','fontSize','fontWeight','width','height','lineHeight'].every(k=>a[k]===b[k]) &&
        s.querySelector('.caret')?.textContent===peer.querySelector('.caret')?.textContent &&
        a.color!==b.color && getComputedStyle(text).color===getComputedStyle(s).color &&
        text.clientWidth>=range.getBoundingClientRect().width-1 && getComputedStyle(text).clipPath==='none' &&
        s.scrollWidth<=s.clientWidth+1;
    }""")


# Put the interactive part after the old text-preview cutoff.
HTML_REPORT = ("<!doctype html><html lang='zh'><meta charset='utf-8'><title>Lab</title>"
               "<style>button{color:rgb(12, 34, 56)}</style><h1>互动实验</h1>"
               "<!--" + "x" * (150 * 1024) + "--><button id='run'>运行</button><output>0</output>"
               "<img alt='' src='https://assets.invalid/optional.png'>"
               "<script>run.onclick=()=>document.querySelector('output').textContent='42'</script></html>")


def check_html_preview(page):
    frame = page.locator("#md-body > iframe")
    expect(frame).to_have_attribute("sandbox", "allow-scripts")
    doc = page.frame_locator("#md-body > iframe").frame_locator("iframe")
    button = doc.get_by_role("button", name="运行")
    expect(button).to_have_css("color", "rgb(12, 34, 56)")
    button.click()
    expect(doc.locator("output")).to_have_text("42")
    assert doc.locator("body").evaluate("()=>self.origin==='null'")
    assert frame.evaluate("f=>f.clientHeight>100 && f.clientWidth<=f.parentElement.clientWidth")
    page.locator("#md-toggle").click()
    expect(page.locator("#md-body > pre")).to_contain_text("<!doctype html>")
    page.locator("#md-toggle").click()
    expect(doc.locator("output")).to_have_text("42")
    grip = page.get_by_role("separator", name="预览宽度")
    panel = page.locator("#md-panel")
    app = page.locator(".app").first
    if page.viewport_size["width"] >= 1180:
        stored = page.evaluate("localStorage.getItem('tmux-file-preview-width')")
        if stored:
            assert abs(panel.bounding_box()["width"] - int(stored)) <= 1
        grip.press("Home")
        expect(grip).to_have_attribute("aria-valuenow", "350")
        pos = grip.bounding_box()
        x, y = pos["x"] + pos["width"]/2, pos["y"] + pos["height"]/2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x-128, y, steps=4)
        page.mouse.move(x-96, y, steps=4)
        page.mouse.up()
        expect(grip).to_have_attribute("aria-valuenow", "446")
        grip.press("ArrowRight")
        expect(grip).to_have_attribute("aria-valuenow", "414")
        assert page.evaluate("localStorage.getItem('tmux-file-preview-width')") == "414"
    else:
        expect(grip).to_have_count(0)
    width = panel.bounding_box()["width"]
    page.get_by_role("button", name="折叠预览").click()
    expect(panel).to_be_hidden()
    assert not app.evaluate("el=>el.inert")
    assert abs(app.bounding_box()["width"] - page.viewport_size["width"]) <= 1
    page.keyboard.press("Escape")
    restore = page.get_by_role("button", name="展开预览")
    expect(restore).to_be_focused()
    restore.press("Enter")
    expect(page.locator("#md-fold")).to_be_focused()
    expect(doc.locator("output")).to_have_text("42")
    assert abs(panel.bounding_box()["width"] - width) <= 1
    assert app.evaluate("el=>el.inert") == (page.viewport_size["width"] < 1180)
    assert page.locator("#md-viewer button:visible").evaluate_all("els=>els.every(b=>b.scrollWidth<=b.clientWidth+1)")


def main():
    with make_app() as client, sync_playwright() as pw:
        client.post("/login", data={"password":PASSWORD})
        browser = pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":840}, has_touch=width==390)
            writes, invalid, errors = [], [], []
            page.on("pageerror", lambda e: errors.append(str(e)))
            chats = [dict(id="dsh:"+key, session="dsh", provider="dsh", command="dsh", target="Robo",
                          title=title, path="", workspace="jailbreak",workspace_id="work1",capabilities={"terminal":False,"transcript":True,"attachments":True}) for key,title in
                     (("s1","设计说明"),("s2","第二个会话 "+"Long Title "*24))]
            previews = []
            uploads = []
            receipt = "22222222-2222-4222-8222-222222222222"
            def route(r):
                path = urlsplit(r.request.url).path
                if urlsplit(r.request.url).hostname == "assets.invalid":
                    invalid.append(path)
                    return r.abort()
                if path in ("/","/home","/grid") or path.startswith("/assets/"):
                    res = client.get(path)
                    return r.fulfill(body=res.content, status=res.status_code, content_type=res.headers["content-type"])
                if path == "/api/hosts":
                    return r.fulfill(json={"hosts":[{"id":"localhost","name":"Robo","kind":"local",
                        "panes":[dict(id="%1",session="real",window=1,command="codex",provider="codex",title="Codex",path="/tmp",capabilities={"terminal":True,"transcript":True})],
                        "chat_sessions":chats,"dsh_drafts":["dsh:draft"]}]})
                if "/deliveries/" in path:
                    previews.append(path)
                    if path.endswith("/3"):
                        assert urlsplit(r.request.url).query == "download=true"
                        return r.fulfill(body=HTML_REPORT, content_type="application/octet-stream")
                    return r.fulfill(json={"kind":"text","size":80,"text":'# 交付内容\n\n## 卸载\n\n**卸载** `卸载`\n\n> 引用\n\n| 操作 |\n| --- |\n| 卸载 |\n\n~~~sh\necho uninstall\n~~~' if path.endswith("/0") else ("## 文本文档" if path.endswith("/2") else "<b>原始代码</b>")})
                if path.endswith("/transcript"):
                    return r.fulfill(json={"provider":"codex","session_id":"fixture","messages":[
                        {"id":"one","role":"assistant","text":"[实现](report.py) [日志](report.log) [同一文件](report.py) [互动实验](lab.HTML) [链接](https://example.org)"}]})
                if path.endswith("/files/raw"):
                    if "lab.HTML" in r.request.url:
                        return r.fulfill(body=HTML_REPORT, content_type="text/html")
                    body = "x"*(144*1024) if "report.log" in r.request.url else "print('hello')"
                    return r.fulfill(body=body,content_type="text/plain")
                if "/uploads/" in path:
                    assert r.request.headers.get("x-tmuxweb-dsh")=="chat"
                    uploads.append((path,r.request.post_data_buffer))
                    return r.fulfill(json={"receipt":receipt})
                if path.endswith("/commands"):
                    return r.fulfill(json={"provider":"dsh","commands":["compact","goal"],"skills":["pdf-tools"]})
                if path.endswith("/messages"):
                    writes.append((path,r.request.post_data_json))
                    return r.fulfill(json={"accepted":len(writes)>1})
                if path.startswith("/api/panes/dsh:") or path.startswith("/api/panes/dsh%3A"):
                    invalid.append(path)
                return r.fulfill(json={"items":[],"panes":[],"messages":[],"hosts":[],"prefs":{}})
            page.route("**/*", route)
            page.route_web_socket("**/*", lambda ws: None)
            page.add_init_script("""if (window===window.top) localStorage.setItem('tmux-tree-open','["localhost"]');
                window.EventSource=class {
                  constructor(url){this.url=url;if(url.includes('/api/dsh/'))window.live=this;}
                  addEventListener(){} close(){this.closed=true;}
                  rows(n){this.onmessage({data:JSON.stringify({type:'snapshot',messages:Array.from(
                    {length:n},(_,i)=>({seq:i,text:'**Markdown** '+i,role:i%2?'user':'assistant',time:1}))})});}
                }""")
            if width == 390:
                page.add_init_script("""Object.defineProperty(navigator,'standalone',{value:true});
                    navigator.canShare=()=>true;
                    navigator.share=async ()=>{throw Error("unexpected share")};""")
            page.goto("http://testserver/?pane=dsh%3As1&mode=terminal")
            page.wait_for_function("window.live?.url.endsWith('s1/events')")
            expect(page.locator("#terminal-mode-button")).to_be_hidden()
            expect(page.locator("#live-tail")).to_be_hidden()
            expect(page.locator("#chat-mode")).to_have_attribute("aria-pressed","true")
            assert "mode=chat" in page.url
            page.evaluate("live.rows(500)")
            rows = page.locator("#transcript-messages .chat-message")
            expect(rows).to_have_count(500)
            expect(rows.first.locator("strong").first).to_have_text("Markdown")
            assert page.evaluate("document.querySelectorAll('*').length < 12000")
            page.evaluate("""live.onmessage({data:JSON.stringify({type:'message',message:
                {seq:500,role:'assistant',text:'最后一条'}})})""")
            expect(rows.last).to_contain_text("最后一条")
            expect(rows).to_have_count(500)
            page.evaluate("""live.onmessage({data:JSON.stringify({type:'message',message:
                {seq:501,role:'delivery',text:'交付文件',files:[
                  {index:0,name:'报告.md',description:'总结'},
                  {index:1,name:'long-'.repeat(30)+'<test>.py',description:''},{index:2,name:'说明.txt'},{index:3,name:'lab.htm'}]}})})""")
            file_row=rows.last
            expect(file_row).to_contain_text("交付文件 · 4")
            assert not previews
            first=file_row.get_by_role("button",name="报告.md")
            first.click()
            expect(page.locator("#md-body h1")).to_have_text("交付内容")
            if width in (1440,390):
                check_preview_contrast(page)
            expect(page.locator("#md-body .block-wrap[data-kind=code] code")).to_have_text("echo uninstall",use_inner_text=True)
            table=page.locator("#md-body .block-wrap[data-kind=table]")
            table.locator("[data-block-source]").click()
            expect(table.locator(".block-source")).to_be_visible()
            page.locator("#md-toggle").click()
            expect(page.locator("#md-body pre code")).to_contain_text("## 卸载")
            page.locator("#md-toggle").click()
            expect(page.locator("#md-body h2")).to_have_text("卸载")
            page.locator("#md-picker").select_option("2")
            expect(page.locator("#md-body h2")).to_have_text("文本文档")
            dock=page.locator("#md-viewer .md-panel")
            if width >= 1180:
                assert page.locator("#main").bounding_box()["x"]+page.locator("#main").bounding_box()["width"] <= dock.bounding_box()["x"]+1
                expect(dock).to_have_attribute("role","complementary")
                page.locator("#input").click()
                expect(dock).to_be_visible()
            else:
                expect(dock).to_have_attribute("aria-modal","true")
            page.locator("#md-picker").select_option("3")
            check_html_preview(page)
            page.locator("#md-picker").select_option("1")
            expect(page.locator("#md-body pre")).to_have_text("<b>原始代码</b>")
            expect(page.locator("#md-body .block-kind")).to_have_text("python")
            page.locator("#md-toggle").click()
            expect(page.locator("#md-body b")).to_have_count(0)
            page.locator("#md-toggle").click()
            expect(page.locator("#md-body pre code")).to_have_text("<b>原始代码</b>")
            expect(page.locator("#md-download")).to_have_attribute("href","/api/dsh/sessions/s1/deliveries/501/1?download=true")
            assert dock.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
            if width == 390:
                page.locator("#md-download").tap()
                expect(page.get_by_role("button",name="分享并保存")).to_be_enabled()
                page.keyboard.press("Escape")
                expect(page.locator(".dl-sheet")).to_have_count(0)
                expect(page.locator("#md-viewer")).to_be_visible()
            assert page.locator("#md-close").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
            page.locator("#md-close").click()
            expect(dock).to_be_hidden()
            expect(first).to_be_focused()
            expect(rows).to_have_count(500)
            draft=page.locator("#input")
            # "/" offers the harness's own commands and skills; "@" writes another agent's address.
            options=page.locator("#input-complete .complete-item")
            draft.fill("/co")
            expect(options.filter(has_text="/compact")).to_have_count(1)
            options.filter(has_text="/compact").click()
            expect(draft).to_have_value("/compact ")
            draft.fill("/pdf")
            expect(options.filter(has_text="pdf-tools")).to_have_count(1)
            draft.fill("@Cod")
            expect(options.filter(has_text="Codex")).to_have_count(1)
            options.filter(has_text="Codex").click()
            expect(draft).to_have_value("@%1 ")
            expect(page.locator("#task-recipient")).to_be_hidden()
            draft.fill("隔离测试")
            def select(sid):
                target=page.locator('#pane-list [data-pane="dsh:'+sid+'"]')
                if width==390:
                    draft.blur()
                    page.get_by_role("button",name="展开侧边栏",exact=True).first.tap()
                group=page.locator('#pane-list details[data-tree="dsh-groups:localhost"]')
                check_dsh_marker(group)
                if sid=="s2":
                    expect(group).not_to_have_attribute("open","")
                    expect(group.locator(":scope > summary .tree-count")).to_have_text("2")
                    search=page.locator("#pane-search")
                    search.fill("jailbreak")
                    expect(target).to_be_visible()
                    search.fill("")
                    expect(group).not_to_have_attribute("open","")
                    group.locator(":scope > summary").press("Enter") if width!=390 else group.locator(":scope > summary").tap()
                    work=group.locator('details[data-tree$="/work1"]')
                    expect(work.locator(":scope > summary")).to_contain_text("jailbreak")
                    work.locator(":scope > summary").click()
                expect(page.locator('#pane-list [data-pane="dsh:draft"]')).to_have_count(0)
                assert target.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                target.tap() if width==390 else target.click()
            page.evaluate("window.previous=live")
            select("s2")
            assert page.evaluate("previous.closed")
            page.evaluate("live.rows(0)")
            expect(draft).to_have_value("")
            select("s1")
            page.evaluate("live.rows(1)")
            expect(draft).to_have_value("隔离测试")
            if width==390: page.locator("#send").tap()
            else: draft.press("Enter")
            expect(page.locator("#send-state")).to_contain_text("尚未确认")
            # The draft is now an optimistic bubble. Retry that same attempt.
            page.locator(".message-delivery.failed [data-resend]").click()
            expect(page.locator("#send-state")).to_contain_text("已发送")
            expect(draft).to_have_value("")
            assert len(writes)==2 and writes[0]==writes[1]
            if width == 390: page.locator("#composer-plus").click()
            expect(page.locator("#attach")).to_be_visible()
            with page.expect_file_chooser() as picker:
                page.locator("#attach").click()
            picker.value.set_files({"name":"报告.bin","mimeType":"application/octet-stream","buffer":b"abc"})
            expect(page.locator("#uploads")).to_contain_text("报告.bin")
            expect(page.locator("#send")).to_have_attribute("data-mode","send")
            expect(page.locator("#send")).to_be_enabled()
            page.locator("#send").click()
            expect(page.locator("#uploads")).to_be_hidden()
            assert len(uploads)==1 and uploads[0][0].startswith("/api/dsh/sessions/s1/uploads/") and uploads[0][1]==b"abc"
            assert writes[-1][1]["receipts"]==[receipt] and writes[-1][1]["text"]==""
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert not invalid and not errors,(invalid,errors)
            page.goto("http://testserver/?pane=%251&mode=chat")
            expect(page.locator("#terminal-mode-button")).to_be_visible()
            related=page.locator("#transcript-messages .linked-files")
            page.locator('#transcript-messages .assistant-body').get_by_text("互动实验",exact=True).first.click()
            check_html_preview(page)
            page.locator("#md-close").click()
            assert not invalid
            related.locator("summary").click()
            expect(related.locator("a")).to_have_count(3)
            related.get_by_text("report.py").click()
            expect(page.locator("#md-body pre")).to_have_text("print('hello')")
            if width == 390:
                page.locator("#md-download").tap()
                expect(page.get_by_role("button",name="分享并保存")).to_be_enabled()
                page.keyboard.press("Escape")
                expect(page.locator(".dl-sheet")).to_have_count(0)
                expect(page.locator("#md-viewer")).to_be_visible()
            page.locator("#md-close").click()
            related.get_by_text("report.log").click()
            expect(page.locator("#md-path")).to_contain_text("仅预览前 128 KiB")
            assert len(page.locator("#md-body pre").text_content()) == 128*1024
            page.locator("#md-close").click()
            for path in ("/home", "/grid"):
                page.goto("http://testserver"+path)
                link=page.locator('#tree a[href*="dsh%3As1"]')
                group=page.locator('#tree details[data-tree="dsh-groups:localhost"]')
                opener=page.locator("#side-open")
                if opener.is_visible(): opener.click()
                check_dsh_marker(group)
                expect(link).to_have_count(0)
                expect(group.locator(":scope > summary .tree-count")).to_have_text("2")
                group.locator(":scope > summary").click()
                group.locator('details[data-tree$="/work1"] > summary').click()
                expect(link).to_be_visible()
                assert "mode=chat" in link.get_attribute("href")
            page.goto("http://testserver/?pane=dsh%3Adraft")
            page.wait_for_function("window.live?.url.endsWith('draft/events')")
            expect(page.locator('#pane-list [data-pane="dsh:draft"]')).to_have_count(0)
            page.close()
            print(f"{width}px pass",flush=True)
        browser.close()


if __name__ == "__main__":
    main()
