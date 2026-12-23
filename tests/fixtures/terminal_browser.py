"""Drive the shipped Chat form while serving its assets, live tail and writes via TestClient."""
from urllib.parse import quote, urlsplit

from playwright.sync_api import expect, sync_playwright


def open_chat(browser, client, pane, width, *, writes=None, frozen_tail=None, passive=False):
    page = browser.new_page(viewport={"width":width, "height":844}, has_touch=width==390, service_workers="block")

    def route(request):
        url = urlsplit(request.request.url)
        if url.path in ("/", "/api/hosts") or url.path.startswith("/assets/") or url.path.endswith(("/tail", "/position")):
            if frozen_tail is not None and url.path.endswith("/tail"):
                return request.fulfill(json=frozen_tail)
            method = request.request.method
            body = request.request.post_data_json if method == "POST" else None
            if writes is not None and url.path.endswith("/position"):
                writes.append(body)
            response = client.request(method, url.path, params=url.query, json=body)
            return request.fulfill(status=response.status_code, body=response.content,
                                   content_type=response.headers.get("content-type", "application/octet-stream"))
        return request.fulfill(json={"panes":[], "items":[], "messages":[], "prefs":{}})

    page.route("**/*", route)
    page.route_web_socket("**/*", lambda ws: None)
    page.goto("http://tmuxweb.test/?pane="+quote(pane, safe=""), wait_until="domcontentloaded")
    expect(page.locator("#cursor-chat-passive" if passive else "#terminal-position")).to_be_visible(timeout=15000)
    return page


class BrowserPosition:
    def __init__(self, client, pane, width):
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch()
        self.page = open_chat(self.browser, client, pane, width)
        self.width = width

    def apply(self, menu, intent):
        card = self.page.locator("#cursor-chat")
        expect(card.get_by_role("heading")).to_have_text(menu["hint"], timeout=15000)
        form = card.locator("form")
        options = form.locator("input")
        expect(options).to_have_count(len(menu["choices"]))
        expect(form.locator("label[aria-current]")).to_contain_text(menu["choices"][menu["selected"]], timeout=15000)
        if intent.get("checked") is not None:
            goal = intent["checked"]
            for i, value in enumerate(goal):
                option = options.nth(i)
                if option.is_checked() != value:
                    option.tap() if self.width == 390 else option.click()
        else:
            option = options.nth(intent["target"])
            option.tap() if self.width == 390 else option.click()
        button = form.locator("[type=submit]")
        expect(button).to_be_enabled()
        with self.page.expect_response(lambda response: response.url.endswith("/position")) as pending:
            button.tap() if self.width == 390 else button.click()
        assert pending.value.ok, (pending.value.status, pending.value.text())
        if intent.get("confirm_cache"):
            assert pending.value.json()["confirmed"] is True
            return pending.value.json()
        expect(form.get_by_role("status")).to_contain_text("请在终端确认")
        return pending.value.json()["notice"]

    def close(self):
        self.browser.close()
        self.pw.stop()
