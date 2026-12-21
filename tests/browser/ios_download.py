"""Exercise standalone file saves with a fake system share sheet and no real pane."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ASSETS = Path(__file__).resolve().parents[2] / "web" / "assets"
URL = "https://fixture.test/?pane=demo#chat"
FILE = "/api/panes/demo/files/download?path=html-publish-README.md"
NAME = "html-publish-README.md"


def layout(page):
    assert page.locator(".dl-sheet button:visible").evaluate_all("""buttons => buttons.length &&
        buttons.every(button => {
            const r=button.getBoundingClientRect();
            return r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight &&
              button.scrollWidth<=button.clientWidth+1 && button.scrollHeight<=button.clientHeight+1 &&
              button.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
        })""")
    assert page.locator(".dl-details").evaluate("el=>el.scrollWidth<=el.clientWidth+1")


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":844},has_touch=True)
            unexpected = []
            for event in ("download","popup","pageerror"):
                page.on(event, lambda item: unexpected.append(item))
            page.route("**/*", lambda r: r.fulfill(body="""
                <meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
                <style>:root{--card:white;--ink:black;--muted:#555;--accent:navy;--line:#bbb}</style>
                <textarea>草稿</textarea><button id="save">下载</button>""",content_type="text/html"))
            page.goto(URL)
            page.route("**/files/download?*",lambda r:r.fulfill(body="# 文件",content_type="text/markdown"))
            page.add_style_tag(path=ASSETS / "downloads.css")
            page.evaluate("""([href,name])=>{
                Object.defineProperty(navigator,'standalone',{value:true});
                window.TmuxTransfer={downloadHref(){throw Error('unexpected transfer ticket')}};
                window.shares=[];
                navigator.canShare=({files})=>!window.textOnly || files[0].type==='text/plain';
                navigator.share=async ({files:[file]})=>{
                    window.shares.push([file.name,navigator.userActivation.isActive,await file.text()]);
                    if (!window.accept) throw new DOMException('cancel','AbortError');
                };
                document.querySelector('#save').onclick=()=>{
                    window.result=TmuxDownload.maybe(href,{name,meta:'超长目录/'.repeat(400)});
                };
            }""",[FILE,NAME])
            page.add_script_tag(path=ASSETS / "downloads.js")
            close = page.locator('[data-dl="cancel"]')
            share = page.locator('[data-dl="ok"]')
            panel = page.locator("dialog.dl-sheet")
            page.locator("#save").tap()
            expect(share).to_have_text("分享并保存")
            layout(page)
            share.tap()
            page.wait_for_function("shares.length===1")
            expect(share).to_be_enabled()
            expect(close).to_be_visible()
            if width == 390:
                page.set_viewport_size({"width":844,"height":390})
                layout(page)
                page.set_viewport_size({"width":390,"height":844})
            close.tap()
            assert not page.evaluate("window.result")
            expect(panel).to_have_count(0)
            assert page.evaluate("shares") == [[NAME,True,"# 文件"]]
            page.evaluate("window.textOnly=true;window.accept=true")
            page.locator("#save").tap()
            expect(page.locator(".dl-sheet-note")).to_contain_text(".txt")
            share.tap()
            assert page.evaluate("window.result")
            assert page.evaluate("shares[1]") == [NAME+".txt",True,"# 文件"]
            if width == 390:
                extra_cases(page, share, close)
            expect(page.locator("textarea")).to_have_value("草稿")
            assert page.url == URL and not unexpected, (page.url,unexpected)
            page.close()
            print(f"{width} px pass",flush=True)
        # A desktop browser should still hand off the download immediately.
        page = browser.new_page()
        page.route("**/*",lambda r:r.fulfill(body="<button>download</button>",content_type="text/html"))
        page.goto(URL)
        page.add_script_tag(path=ASSETS / "downloads.js")
        page.evaluate("href=>document.querySelector('button').onclick=()=>TmuxDownload.maybe(href)",FILE)
        with page.expect_download():
            page.locator("button").click()
        expect(page.locator(".dl-sheet")).to_have_count(0)
        browser.close()


def extra_cases(page, share, close):
    page.evaluate("""()=>{
        window.textOnly=false;
        window.fetch=async (href,init)=>{
            if (init.method==='POST') {
                window.zip=JSON.parse(init.body);
                return new Response('zip',{headers:{'Content-Type':'application/zip'}});
            }
            if(window.slow) return new Promise((resolve,reject)=>{
                init.signal.addEventListener('abort',()=>{window.aborted=true;reject(init.signal.reason)});
            });
            return window.oversize ?
                new Response('file',{headers:{'Content-Length':'40000000'}}) :
                new Response('error',{status:503});
        };
        window.result=TmuxDownload.maybe('/api/panes/demo/files/zip',{name:'demo.zip',zip:{paths:['demo']}});
    }""")
    share.tap()
    assert page.evaluate("result") and page.evaluate("zip.paths") == ["demo"]
    assert page.evaluate("shares.at(-1)") == ["demo.zip",True,"zip"]
    page.evaluate('''() => {
        window.result=TmuxDownload.ask({name:"settings.json",blob:new Blob(["encrypted"])});
    }''')
    share.tap()
    assert page.evaluate("result") and page.evaluate("shares.at(-1)") == ["settings.json",True,"encrypted"]
    for flag in ("error","oversize","slow","unsupported"):
        page.evaluate("""flag=>{
            window[flag]=true;
            if (flag==='unsupported') navigator.share=undefined;
        }""", flag)
        page.locator("#save").tap()
        if flag == "slow":
            expect(share).to_be_disabled()
        else:
            expect(share).to_be_hidden()
            expect(page.locator(".dl-address")).to_have_value("https://fixture.test"+FILE)
            if flag == "oversize":
                expect(page.locator(".dl-sheet-note")).to_contain_text("32 MB")
        layout(page)
        close.tap()
        assert not page.evaluate("result")
    assert page.evaluate("aborted")
    page.evaluate("""()=>{window.result=TmuxDownload.maybe('/t/download?t=secret')}""")
    expect(page.locator(".dl-address")).to_be_hidden()
    page.keyboard.press("Escape")
    assert not page.evaluate("result")


if __name__ == "__main__":
    main()
