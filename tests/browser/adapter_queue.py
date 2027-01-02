"""Click through inbox to a particular Claude callback, then answer the remaining question."""
from pathlib import Path
import sys
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from claude_chat import Owner
from agy_acp import Antigravity
from tests.test_adapter_queue import permission
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            for i, width in enumerate((1440,1180,1024,900,834,768,390), 1):
                pane = dict(fixture.tmux.panes[0], id="%"+str(i), provider="claude", command="claude", pane_pid="222",
                            capabilities={"native_form":"owner", "model_label":True, "model_switch":True,
                                          "terminal":True, "transcript":True}, sleep_owner="claude")
                switches = []
                fixture.tmux.panes = [pane]
                owner, writes = Owner(), []
                owner.receive(permission("q", "AskUserQuestion", {"questions": [{"question": "模型", "multiSelect": True,
                                  "options": [{"label": "蓝"}, {"label": "绿"}]}]}), writes.append)
                owner.receive(permission("p", "ExitPlanMode", {"plan": "调整界面 " * 40}), writes.append)
                def route(r):
                    path = urlsplit(r.request.url).path
                    if pane["provider"] == "agy" and path.endswith("/native-form"):
                        action = r.request.post_data_json if r.request.method == "POST" else None
                        return r.fulfill(json=agy.handle(action, answers.append))
                    if pane["provider"] != "claude" and path.endswith("/native-form"):
                        return r.fulfill(json={"status":"closed"})
                    if path == "/" or path.startswith("/assets/") or path.endswith(("/native-form", "/needs-you/inbox")):
                        res = client.post(path, json=r.request.post_data_json) if r.request.method == "POST" else client.get(path)
                        return r.fulfill(status=res.status_code, body=res.content, content_type=res.headers["content-type"])
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost", "panes":[pane]}]})
                    if path.endswith("/"+pane["provider"]+"-mode"):
                        if r.request.method == "POST":
                            switches.append(r.request.post_data_json)
                        return r.fulfill(json={"mode":"native" if not switches else "structured",
                                               "session":"fixture-id", "child":234})
                    if path.endswith("/models") and pane["provider"] == "agy":
                        return r.fulfill(json={"presets":["gemini-4-neon-xhigh"], "provider_label":"Antigravity"})
                    if path.endswith("/models"):
                        return r.fulfill(json={"presets":["sonnet","opus"], "provider_label":"Claude Code"})
                    if path.endswith("/agents"):
                        return r.fulfill(json={"structured_chat":["claude","agy"], "agents":[{"name":"claude","label":"Claude Code"},{"name":"agy","label":"Antigravity CLI (agy)"}]})
                    if path.endswith("/transcript"):
                        return r.fulfill(json={"provider":pane["provider"], "messages":[{"id":"1","role":"user","text":"fixture"}]})
                    return r.fulfill(json={"panes":[], "items":[], "prefs":{}})
                def query(pid, actual, action, provider):
                    assert (pid, actual, provider) == ("222", pane["id"], "claude")
                    return owner.handle(action, writes.append)
                with patch("chat_ipc.query", side_effect=query):
                    page = browser.new_page(viewport={"width":width,"height":844}, has_touch=width==390, service_workers="block")
                    page.route("**/*", route)
                    page.route_web_socket("**/*", lambda ws: None)
                    page.goto("http://tmuxweb.test/?pane=%25"+str(i), wait_until="domcontentloaded")
                    card = page.locator("#native-form")
                    expect(card.get_by_label("选择待处理请求")).to_be_visible()
                    page.locator('[data-new-session="localhost"]').first.evaluate("e=>e.click()")
                    dialog = page.locator("#session-dialog")
                    dialog.locator("#session-agent").select_option("claude")
                    mode = dialog.locator("#session-kimi-chat")
                    has_defaults = bool(page.locator("#interface-mode-dialog").count())
                    expect(mode).to_have_value("" if has_defaults else "terminal")
                    mode.select_option("structured" if has_defaults else "acp")
                    expect(dialog.locator("#session-args-field")).to_be_hidden()
                    dialog.locator("#session-agent").select_option("agy")
                    mode.select_option("structured" if has_defaults else "acp")
                    expect(dialog.locator("#session-args")).to_be_visible()
                    assert dialog.locator("#session-agent-hint").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                    dialog.locator("#session-cancel").click()
                    page.evaluate("TmuxNeedsYouInbox.open()")
                    row = page.locator("#inbox-list button").filter(has_text="ExitPlanMode").last
                    expect(row).to_be_visible()
                    assert row.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1")
                    row.tap() if width == 390 else row.click()
                    expect(card.locator("legend")).to_have_text("ExitPlanMode")
                    card.get_by_label("拒绝", exact=True).check()
                    assert not writes
                    card.get_by_role("button",name="提交审批决定").click()
                    expect(card.locator("legend")).to_have_text("模型")
                    for label in ("蓝", "绿"):
                        control = card.get_by_label(label, exact=True)
                        control.focus()
                        control.press("Space")
                    assert len(writes) == 1
                    assert card.evaluate("e=>[e,...e.querySelectorAll('button,label,select,legend')].every(x=>x.scrollWidth<=x.clientWidth+1)")
                    card.get_by_role("button",name="提交全部答案").click()
                    expect(card.get_by_role("status")).to_have_text("已回答")
                    assert writes[-1]["response"]["response"]["updatedInput"]["answers"] == {"模型":"蓝, 绿"}
                    page.on("dialog", lambda d: d.accept())
                    def switch_mode(button):
                        switch_payload = {"session":"fixture-id","child":234,"mode":"structured"}
                        button.tap() if width == 390 else button.click()
                        if has_defaults:
                            expect(page.locator("#interface-mode-dialog")).to_be_visible()
                            assert not switches
                            page.locator("#interface-mode-confirm").click()
                            expect(page.locator("#interface-mode-dialog")).to_be_hidden()
                            switch_payload.update(revision=None, on_busy="reject")
                        expect(button).not_to_be_visible()
                        assert switches == [switch_payload]
                    toggle = page.locator("#model-toggle")
                    if width == 390: page.locator("#composer-plus").click()
                    toggle.click()
                    switch = page.locator("#claude-interface")
                    expect(switch).to_have_text("当前原生 TUI · 切换到结构化" if has_defaults else "切换到结构化 Chat")
                    assert switch.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1")
                    switch_mode(switch)
                    if width == 390: page.locator("#composer-plus").click()
                    toggle.click()
                    expect(switch).to_have_text("当前结构化 · 切换到原生 TUI" if has_defaults else "切换到原生终端")
                    assert switch.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().left>=-1")
                    for name in ("kimi", "hermes"):
                        switches.clear()
                        pane.update(provider=name,command=name,sleep_owner=name)
                        page.reload(wait_until="domcontentloaded")
                        if width == 390: page.locator("#composer-plus").click()
                        toggle.click()
                        switch = page.locator("#"+name+"-interface")
                        expect(switch).to_have_text(("当前终端发送 · 切换到网关发送" if name=="hermes" else "当前原生 TUI · 切换到结构化") if has_defaults else ("切换到网关发送" if name=="hermes" else "切换到结构化 Chat"))
                        assert switch.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1")
                        switch_mode(switch)
                        if width == 390: page.locator("#composer-plus").click()
                        toggle.click()
                        expect(switch).to_have_text(("当前网关发送 · 切换到终端发送" if name=="hermes" else "当前结构化 · 切换到原生 TUI") if has_defaults else ("切换到终端发送" if name=="hermes" else "切换到原生终端"))
                        assert switch.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().left>=-1")
                    pane.update(provider="agy",command="python",sleep_owner="")
                    agy, answers = Antigravity(), []
                    agy.session = "fixture"
                    agy.register(7,"session/request_permission",dict(sessionId="fixture",
                        toolCall={"title":"Read project","toolCallId":"t1"},
                        options=[{"kind":"allow_once","name":"Approve","optionId":"yes"},
                                 {"kind":"reject_once","name":"Reject","optionId":"no"}]))
                    page.reload(wait_until="domcontentloaded")
                    expect(card.locator("legend")).to_have_text("Read project")
                    choice = card.get_by_label("Reject · 拒绝一次", exact=True)
                    choice.tap() if width==390 else choice.click()
                    assert not answers
                    assert card.evaluate("e=>[e,...e.querySelectorAll('button,label,legend')].every(x=>x.scrollWidth<=x.clientWidth+1)")
                    card.get_by_role("button",name="提交审批决定").click()
                    expect(card.get_by_role("status")).to_have_text("审批已结束")
                    assert answers[0]["result"]["outcome"]["optionId"]=="no"
                    if width == 390: page.locator("#composer-plus").click()
                    toggle.click()
                    model = page.locator('[data-model="gemini-4-neon-xhigh"]')
                    expect(model).to_be_visible()
                    assert model.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1")
                    page.close()
                print(f"{width}px pass", flush=True)
            assert not fixture.tmux.keys and not fixture.tmux.sent
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
