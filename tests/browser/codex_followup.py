"""Exercise the Chat follow-up race using a fake Codex owner and a mock tmux pane."""
import json
import os
import sys
from pathlib import Path
import tempfile
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.browser.codex_forms import Owner, TmuxWebTests, native_daemon


TITLE = "测试节点仍离线，之前你要求测试都在该节点跑。这次是否允许用临时副本低优先级验证？不会触碰线上数据或真实 pane。"
OPTIONS = ["允许临时副本限并发验证，恢复后再验双节点", "继续只在原节点测试"]


def exercise(browser, client, fixture, width, owner):
    owner.item["questions"] = [{"title": TITLE, "options": OPTIONS}]
    row = {"type": "event_msg", "payload": {"type": "item_completed", "thread_id": owner.thread,
                                             "turn_id": owner.turn, "item": owner.item}}
    owner.path.write_text(json.dumps(row))
    fixture.tmux.panes[0].update(provider="codex", command="codex", pane_pid="135", title=owner.name, path="/repo")
    fixture.tmux.output = ("• " + TITLE[:33] + "\n  " + TITLE[33:] + "\n  • " + OPTIONS[0][:12] +
                           "\n    " + OPTIONS[0][12:] + "\n  • " + OPTIONS[1] + "\n" +
                           owner.screen.replace(" · Color test", ""))
    fixture.tmux.capture_ansi = lambda *args, **kwargs: fixture.tmux.output
    page = browser.new_page(viewport={"width": width, "height": 844}, has_touch=width == 390, service_workers="block")
    cached = True
    stale_cache = width == 390
    reads = []

    def route(r):
        nonlocal stale_cache
        u = urlsplit(r.request.url)
        if u.path.endswith("/agents"):
            return r.fulfill(json={"structured_chat": ["codex"], "agents": [{"name": "codex", "label": "Codex"}]})
        if u.path.endswith("/transcript"):
            return r.fulfill(json={"provider": "codex", "messages": [], "open_questions": [],
                                   "async_question_record": {"id": "previous", "text": "【选择】旧题"}})
        if u.path.endswith("/native-form") and r.request.method == "GET" and cached:
            return r.fulfill(json={"status": "closed"})
        if u.path.endswith("/native-form") and r.request.method == "GET" and stale_cache:
            stale_cache = False
            return r.fulfill(json={"status": "closed", "reason": "stale_question"})
        if u.path in ("/", "/api/hosts") or u.path.startswith("/assets/") or u.path.endswith(("/tail", "/native-form")):
            resp = client.request(r.request.method, u.path, params=u.query,
                                  json=r.request.post_data_json if r.request.method == "POST" else None)
            if u.path.endswith("/native-form") and r.request.method == "GET":
                reads.append(resp.json())
            return r.fulfill(status=resp.status_code, body=resp.content,
                             content_type=resp.headers.get("content-type", "application/octet-stream"))
        return r.fulfill(json={"panes": [], "items": [], "messages": [], "prefs": {}})

    page.route("**/*", route)
    page.route_web_socket("**/*", lambda ws: None)
    page.goto("http://tmuxweb.test/?pane=%254", wait_until="domcontentloaded")
    card = page.locator("#native-form")
    check = card.locator("#native-recheck")
    expect(check).to_be_visible(timeout=30000)
    expect(card.get_by_role("radio")).to_have_count(0)
    assert check.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    cached = False
    if width == 390:
        check.tap()
        expect(card).to_be_hidden()
    expect(card.get_by_role("heading", name="Codex 等你回答")).to_be_visible(timeout=12000)
    expect(card.get_by_role("radio")).to_have_count(3)
    expect(card.locator("legend")).to_have_text(TITLE)
    assert card.locator("legend,label,button").evaluate_all(
        "nodes => nodes.every(e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1)")
    first, second = [card.get_by_label(option, exact=True) for option in OPTIONS]
    first.tap() if width == 390 else first.click()
    second.tap() if width == 390 else second.press("Space")
    expect(second).to_be_checked()
    expect(first).not_to_be_checked()
    assert not owner.sent and not fixture.tmux.keys
    if width == 390:
        card.locator("button[type=submit]").tap()
        expect(card).to_contain_text("回答已发送到本轮 Codex 对话")
        assert len(owner.sent) == 1 and owner.sent[0]["input"][0]["text"] == TITLE + "\n" + OPTIONS[1]
    # The TUI may still show the same queue count after a manual answer.
    owner.turn = "new"
    with owner.path.open("a") as stream:
        for kind, payload in [("event_msg", {"type": "turn_aborted"}), ("event_msg", {"type": "task_started"}),
                              ("compacted", {"message": "x"*655981}), ("response_item", {"role": "user"})]:
            stream.write("\n" + json.dumps({"type": kind, "payload": payload}))
    expect(card).to_be_hidden(timeout=16500)
    assert reads[-1].get("reason") == "stale_question", reads[-1].get("status")
    assert not fixture.tmux.keys and not fixture.tmux.sent and len(owner.sent) == int(width == 390)
    expect(card.locator("input")).to_have_count(0)
    page.close()


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                with tempfile.TemporaryDirectory(prefix="tw-cq-", dir="/tmp") as work:
                    owner = Owner(Path(work))
                    with native_daemon(owner), patch.dict(os.environ, HOME=work):
                        exercise(browser, client, fixture, width, owner)
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
