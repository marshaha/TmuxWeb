"""Exercise real attachment markup in both hosts without uploading any files."""
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tmuxweb.extension_manifest import bundled
from tmux_web import CONSOLE_CSS_BYTES

ASSETS = ROOT / "web" / "assets"
SETUP = """() => {
    const strip = document.querySelector('.cf-strip');
    window.files = TmuxFiles.mount({strip});
    const name = "超长附件名称".repeat(20) + ".pdf";
    files.restore([
        {name:"one.png", isImage:true, url:"data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg'/>"},
        {name:"two.png", isImage:true}, {name, size:42000}, {name, failed:true},
        {name, size:22440000, pending:true, progress:.1, sent:2244000}
    ]);
}"""

# Resolve CSS colors (including color-mix) as actual sRGB pixels.
CONTRAST = """themes => {
    const root = document.documentElement;
    const ctx = document.createElement('canvas').getContext('2d', {willReadFrequently:true});
    function luminance(color) {
        ctx.fillStyle=color;
        ctx.fillRect(0,0,1,1);
        const [r,g,b] = Array.from(ctx.getImageData(0,0,1,1).data, v => {
            const n=v/255;
            return n<=.04045 ? n/12.92 : ((n+.055)/1.055)**2.4;
        });
        return .05 + .2126*r + .7152*g + .0722*b;
    }
    function ratio(a,b) {
        const x=luminance(a), y=luminance(b);
        return Math.max(x,y)/Math.min(x,y);
    }
    const css = selector => getComputedStyle(document.querySelector(selector));
    const results = {};
    for (const [id,tokens] of Object.entries(themes)) {
        root.removeAttribute('style');
        root.toggleAttribute('data-orca',id==='orca');
        if (id==='default') delete root.dataset.theme;
        else root.dataset.theme=id==='orca'?'night':id;
        for (const [key,value] of Object.entries(tokens)) root.style.setProperty('--'+key,value);
        const item=css('.failed');
        const icons=[...document.querySelectorAll('.cf-x')].map(b =>
            ratio(getComputedStyle(b.querySelector('svg')).stroke, getComputedStyle(b).backgroundColor));
        results[id]=[ratio(css('.failed .cf-size').color,item.backgroundColor),
                     ratio(item.borderTopColor,css('.shot').backgroundColor),
                     Math.min(...icons)];
    }
    return results;
}"""

GEOMETRY = """() => [...document.querySelectorAll('.cf-item')].every(item => {
    const button=item.querySelector('.cf-x'), box=item.getBoundingClientRect();
    const b=button.getBoundingClientRect(), meta=item.querySelector('.cf-meta');
    return b.width>=24 && b.height>=24 && b.top>=box.top && b.right<=box.right &&
        b.left>=box.left && b.bottom<=box.bottom && box.left>=0 && box.right<=innerWidth &&
        (!meta || meta.getBoundingClientRect().right<=b.left) &&
        button.contains(document.elementFromPoint(b.left+b.width/2,b.top+b.height/2));
})"""


def main():
    themes = dict.fromkeys("default warm chatgpt claude github claude-code night orca momo studio".split(), {})
    themes.update({m["id"]: m["theme"]["tokens"] for m in bundled() if m["kind"] == "theme"})
    documents = {host: (ROOT / f"web/{host}.html").read_text() for host in ("index", "preview")}
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            for host in ("index", "preview"):
                page = browser.new_page(viewport={"width": width, "height": 844}, has_touch=width == 390)
                html = documents[host]
                icons = "".join(re.findall(r"<symbol .*?</symbol>", html))
                page.set_content(f'<html data-screen="{host}"><body><svg style="display:none">{icons}</svg>'
                                 '<div class="cf-strip"></div></body></html>')
                if host == "index":
                    page.add_style_tag(content=CONSOLE_CSS_BYTES.decode())
                else:
                    page.add_style_tag(path=ASSETS / "composer-files.css")
                page.add_style_tag(path=ASSETS / "theme.css")
                page.add_style_tag(content=html.split("<style>", 1)[1].split("</style>", 1)[0])
                page.add_script_tag(path=ASSETS / "composer-files.js")
                page.evaluate(SETUP)
                assert page.locator(".cf-x svg").first.evaluate("svg=>svg.getBBox().width>0")
                # Sample settled colors, avoiding the global 140ms button transition.
                page.emulate_media(reduced_motion="reduce")
                ratios = page.evaluate(CONTRAST, themes)
                for theme, (text, border, icon) in ratios.items():
                    assert text >= 4.5 and min(border, icon) >= 3, (host, theme, text, border, icon)
                print(host, width, "minimum retry contrast", round(min(v[0] for v in ratios.values()), 2),
                      "chatgpt", round(ratios["chatgpt"][0], 2))
                assert page.evaluate(GEOMETRY), (host, width)
                assert page.locator(".shot").first.bounding_box()["width"] == (48 if width <= 760 else 52)
                for pref, name in (("no-preference", "cf-shimmer"), ("reduce", "none")):
                    page.emulate_media(reduced_motion=pref)
                    assert page.locator(".cf-shot-wait").evaluate("e=>getComputedStyle(e).animationName") == name
                remove = page.locator(".shot .cf-x").first
                remove.tap() if width == 390 else remove.click()
                assert page.evaluate("files.snapshot()[0].name") == "two.png"
                page.locator(".failed .cf-x").press("Enter")
                assert page.evaluate("files.count()") == 3 and not page.locator(".failed").count()
                if host == "index":
                    # Constrain the strip in the actual Chat card. A long list must
                    # stay in one track and the last remove button must scroll into view.
                    page.add_style_tag(content=html.split('<section class="composer"><style>')[1].split('</style>')[0])
                    page.evaluate("""() => {
                      const card=document.createElement('div'), strip=document.querySelector('.cf-strip');
                      card.className='composer-card';
                      document.body.append(card);
                      card.append(strip);
                      files.clear();
                      files.restore(Array.from({length:18},(_,n)=>({name:'attachment-'+n+'.pdf',size:123})));
                      strip.scrollLeft=strip.scrollWidth;
                    }""")
                    strip=page.locator(".cf-strip")
                    assert strip.evaluate("""s=>s.scrollWidth>s.clientWidth && s.offsetHeight<=65 &&
                        s.lastElementChild.offsetTop===s.firstElementChild.offsetTop &&
                        s.getBoundingClientRect().right<=innerWidth+1"""),width
                    last=strip.locator('.cf-x').last
                    expect_last=last.evaluate("""b=>{const r=b.getBoundingClientRect();
                        return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))}""")
                    assert expect_last,width
                    last.tap() if width==390 else last.click()
                    assert page.evaluate("files.count()") == 17
                    assert page.evaluate("files.snapshot().at(-1).name") == "attachment-16.pdf"
                page.close()
            print(f"{width}px pass", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
