"""Real registry and Web UI, in-memory account and simulated transcript only."""

from pathlib import Path
import sys
from unittest.mock import Mock
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from federation import FedTransport
from tests.test_tmux_web import TmuxWebTests


def main():
    expect.set_options(timeout=15000)
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            host = "a1b2c3d4e5f60718"
            # Same sparse capabilities as a child exposing old#32 through /api/fed/panes.
            child = FedTransport(dict(id=host, prefix="old", base_url="http://node", token="t"))
            child.client = Mock()
            child.client.panes.return_value = [dict(
                fixture.tmux.panes[0], id="%4", number=32, provider="codex",
                capabilities={"files": True, "attachments": True, "native_form": "view"},
            )]
            pane, = child.list_panes()
            assets = {}

            def route(r):
                req = r.request
                path = urlsplit(req.url).path
                if path == "/" or path.startswith("/assets/"):
                    if path not in assets:
                        assets[path] = client.get(path)
                    res = assets[path]
                    return r.fulfill(
                        status=res.status_code, body=res.content, content_type=res.headers["content-type"]
                    )
                if path.startswith("/api/extensions/") or path == "/api/prefs":
                    headers = {
                        k: v
                        for k, v in req.headers.items()
                        if k in ("content-type", "idempotency-key", "if-match")
                    }
                    res = client.request(req.method, path, content=req.post_data_buffer, headers=headers)
                    if res.status_code >= 400:
                        errors.append((path, res.text[:200]))
                    return r.fulfill(
                        status=res.status_code, body=res.content, content_type="application/json"
                    )
                if path == "/api/plugins":
                    return r.fulfill(json={"plugins":[dict(name="translate", enabled=True, display_name="智能翻译")]})
                if path == "/api/translate/preferences":
                    return r.fulfill(json=dict(configured=True, revision="fixture", chats={},
                                               preferences=dict(original=True, incoming=False, incomingOff=False)))
                if path == "/api/translate":
                    assert req.post_data_json["text"] == "one\ntwo"
                    return r.fulfill(json={"text":"第一行和第二行"})
                if path == "/api/hosts":
                    return r.fulfill(json={"hosts": [dict(id=host, kind="fed", prefix="old", panes=[pane])]})
                if path.endswith("/transcript"):
                    history = (
                        [
                            dict(id=str(i), role=("assistant" if i % 2 else "user"), text="hello " + str(i))
                            for i in range(499)
                        ]
                        if width in (1440, 390)
                        else []
                    )
                    return r.fulfill(
                        json=dict(
                            messages=history + [dict(id="m1", role="assistant", text="one\ntwo")],
                            session_id="fake",
                            provider="codex",
                            signature="test",
                        )
                    )
                if req.method == "POST" and ("send" in path or "key" in path):
                    errors.append(path)
                r.fulfill(json=dict(items=[], panes=[], prefs={}, plugins=[], messages=[], cards=[]))

            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(
                    viewport={"width": width, "height": 844}, has_touch=width == 390, service_workers="block"
                )
                errors = []
                page.set_default_timeout(15000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.route("**/*", route)
                page.route_web_socket("**/*", lambda ws: None)
                page.goto("https://fixture.test/?pane=" + host + "~%254", wait_until="domcontentloaded")
                page.wait_for_function("window.TmuxSettings && window.TmuxExtensions")
                copy = page.locator("[data-msg-copy=m1]")
                expect(copy).to_be_attached(timeout=10000)
                cite = page.locator("[data-msg-quote=m1]")
                expect(cite).to_have_count(0)
                translate = page.locator("[data-translate=m1]")
                expect(translate).to_be_visible()

                def click(root, label):
                    button = root.get_by_role("button", name=label, exact=True)
                    if width == 390:
                        button.tap()
                    else:
                        button.click()
                    expect(page.locator(".ts-ext")).not_to_have_attribute("aria-busy", "true")
                    assert not errors, (width, errors)

                def panel():
                    page.evaluate("window.TmuxSettings.open()")
                    page.locator("#ts-plugin-toggle").click()
                    # Plugin count is separate from the extension entry.
                    expect(page.locator("#ts-extensions .ts-ext-palette span")).to_have_count(4)
                    expect(page.locator("#ts-plugins-count")).to_contain_text("已启用")
                    expect(page.locator("#ts-plugins")).not_to_contain_text("undefined")
                    entry = page.locator("#ts-extensions")
                    assert entry.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.scrollHeight<=e.clientHeight+1")
                    entry.press("Enter") if width != 390 else entry.tap()
                    expect(page.locator(".ts-ext-search")).to_be_visible(timeout=10000)

                def fits():
                    bad = page.evaluate("""()=>[...document.querySelectorAll(
                      '#ts-plugin-view button,#ts-plugin-view label,.message-menu button,.msg-actions button,.ts-ext-head,.ts-ext-tools,.ts-ext,.ts-ext-preview,#ts-extensions,.ts-ext-cats,.ts-ext-group,.ts-ext-palette'
                    )].filter(b=>b.clientWidth && (b.scrollWidth>b.clientWidth+1 || b.scrollHeight>b.clientHeight+1 ||
                      b.getBoundingClientRect().right>innerWidth+1)).map(b=>[b.className,b.textContent.slice(0,32)])""")
                    assert not bad, (width, bad)

                panel()
                area = page.locator(".ts-ext")
                pine = area.locator('[data-package="tmuxweb.pine"]')
                harbor = area.locator('[data-package="tmuxweb.harbor"]')
                quote = area.locator('[data-package="tmuxweb.quote"]')
                fits()
                # Discover + 全部 groups by derived category, with counts.
                for heading in ("深色主题（5）", "浅色主题（5）", "动作（1）"):
                    expect(
                        area.get_by_role("heading", name=heading, exact=True)
                    ).to_be_visible()
                # Theme cards carry a palette strip; action cards do not.
                expect(pine.locator(".ts-ext-palette span")).to_have_count(4)
                expect(quote.locator(".ts-ext-palette")).to_have_count(0)
                # Category chips stack with the tab and search.
                click(area, "深色主题")
                expect(area.get_by_role("button", name="深色主题", exact=True)).to_have_attribute(
                    "aria-pressed", "true"
                )
                expect(pine).to_be_visible()
                expect(harbor).to_have_count(0)
                expect(quote).to_have_count(0)
                click(area, "全部")
                expect(quote).to_be_visible()
                search = area.locator(".ts-ext-search")
                light = area.get_by_role("button", name="浅色主题", exact=True)
                light.press("Space")
                expect(light).to_be_focused()
                expect(area.locator("[data-package]")).to_have_count(5)
                search.fill("light 樱粉")
                expect(area.locator("[data-package]")).to_have_count(1)
                expect(area.locator('[data-package="tmuxweb.sakura"]')).to_be_visible()
                search.fill("dark")
                expect(area.get_by_text("没有匹配的扩展")).to_be_visible()
                click(area, "全部")
                expect(area.locator("[data-package]")).to_have_count(5)
                search.fill("深色")
                expect(pine).to_be_visible()
                expect(quote).to_have_count(0)
                search.fill("动作")
                expect(quote).to_be_visible()
                expect(pine).to_have_count(0)
                search.fill("")
                expect(pine).to_be_visible()
                fits()
                click(pine, "预览安装")
                expect(area.locator(".ts-ext-preview")).to_be_visible()
                fits()
                click(pine, "返回")
                click(pine, "预览安装")
                click(pine, "确认安装")
                click(pine, "启用")
                click(pine, "应用主题")
                page.wait_for_function("window.TmuxTheme.get()==='tmuxweb.pine'")
                click(area, "发现")
                click(quote, "预览安装")
                click(quote, "确认安装")
                click(quote, "启用")
                expect(quote.get_by_text("停用", exact=True)).to_be_visible()
                # Category filtering also applies on 已安装 (both are installed here).
                click(area, "动作")
                expect(quote).to_be_visible()
                expect(pine).to_have_count(0)
                click(area, "全部")
                expect(pine).to_be_visible()
                fits()
                page.locator("#ts-close").click()
                page.wait_for_function("!document.querySelector('#ts-dialog').open")
                page.locator("#input").fill("draft")
                expect(cite).to_be_visible()
                expect(cite).to_have_accessible_name("引用")
                assert cite.evaluate("""b=>{
                    const icon=getComputedStyle(b,'::before');
                    return icon.maskImage!=='none' && icon.backgroundColor===getComputedStyle(b).color
                        && b.childElementCount===0 && b.scrollWidth<=b.clientWidth+1
                        && b.scrollHeight<=b.clientHeight+1;
                }"""), width
                assert cite.evaluate("b=>b.nextElementSibling.matches('[data-msg-copy]')")
                page.evaluate("""()=>{
                    window.copied=[];
                    document.execCommand=()=>false;
                    Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>copied.push(text)}});
                }""")
                assert page.evaluate("isSecureContext")
                copy.tap() if width == 390 else copy.click()
                expect(page.locator("#copy-status")).to_have_text("复制成功")
                expect(page.locator("dialog.message-menu")).to_have_count(0)
                assert page.evaluate("copied") == ["one\ntwo"]
                expect(page.locator("#input")).to_have_value("draft")
                fits()
                if width in (1440, 390):
                    expect(page.locator("[data-msg-copy]")).to_have_count(500)
                    count = page.locator("*").count()
                    print(width, "nodes", count, flush=True)
                    assert count <= 12000, count
                expect(translate).to_be_visible()
                assert translate.evaluate("b=>b.previousElementSibling.matches('[data-msg-copy]')")
                translate.tap() if width == 390 else translate.click()
                expect(page.locator(".chat-translation")).to_contain_text("第一行和第二行")
                fits()
                cite.tap() if width == 390 else cite.click()
                expect(page.locator("#input")).to_have_value("draft\n\n> one\n> two\n")
                expect(page.locator("#input")).to_be_focused()
                assert page.evaluate("copied.length") == 1
                expect(page.locator("dialog.message-menu")).to_have_count(0)
                panel()
                for row in (pine, quote):
                    click(row, "卸载")
                    click(row, "确认卸载")
                    expect(row.get_by_text("预览安装", exact=True)).to_be_visible()
                expect(cite).to_have_count(0)
                page.wait_for_function("window.TmuxTheme.get()==='orca'")
                click(area, "开发者")
                click(area, "操作记录")
                expect(area.locator(".ts-card").first).to_be_visible()
                fits()
                assert not errors, (width, errors)
                assert not fixture.tmux.sent and not fixture.tmux.keys
                page.close()
                print(width, "px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
