"""Chat-room Web UI against the real FastAPI rooms REST API.

Companion to chatroom_web.py (mocked contract): here every browser
request is fulfilled by the real app (owner-cookie login, real
RoomStore, real dispatcher into FakeTmux panes), so the #413 flows
are proven end to end — bounded latest page over a >500 history,
submitted as 已提交， per-room drafts, exact mention tokens
(@%40 cannot wake %4), coordinator role appointment, explicit
grant ops issue/revoke, pause/resume. Seven widths for the core
flow; the deep owner-controls pass runs at 1440.
"""
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tmux_web import create_app
from tmuxweb import rooms as room_mod
from tests.test_tmux_web import FakeRemoteStore, FakeSSHRunner, FakeTmux


def main():
    tmux = FakeTmux()
    tmux.transcript = lambda pid, *a, **kw: {"session_id": "native-" + pid, "messages": []}
    tmux.panes[0].update(pane_pid="111")
    tmux.panes.append({
        "id": "%5", "target": "claude:0.0", "session": "claude",
        "window": "0", "window_name": "editor", "index": "0",
        "command": "claude", "title": "Claude", "path": "/work/repo",
        "active": True, "pane_pid": "222"})
    tmux.panes.append({
        "id": "%40", "target": "kimi:0.0", "session": "kimi",
        "window": "0", "window_name": "editor", "index": "0",
        "command": "kimi", "title": "Kimi", "path": "/work/repo",
        "active": True, "pane_pid": "444"})
    app = create_app(
        tmux, password="unit-test-admin-password",
        session_secret="unit-test-session-secret",
        share_db=":memory:", queue_db=":memory:",
        needs_you_inbox_db=":memory:", calls_db=":memory:",
        rooms_db=":memory:", home_db=":memory:",
        remote_store=FakeRemoteStore(),
        remote_runner_factory=FakeSSHRunner)
    import tempfile
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as home, patch.dict("os.environ", {"HOME":home}), TestClient(app) as client:
        login = client.post(
            "/login", data={"password": "unit-test-admin-password"},
            follow_redirects=False)
        assert login.status_code == 303, login.status_code
        made = client.post("/api/rooms", json={
            "name": "REST 房间", "members": ["%4", "%5", "%40"]})
        assert made.status_code == 200, made.text
        room_id = made.json()["room"]["id"]
        other = client.post("/api/rooms", json={
            "name": "另一间", "members": ["%5"]})
        assert other.status_code == 200, other.text
        other_id = other.json()["room"]["id"]
        # >500 history: silent notes, then a mention that the real
        # dispatcher submits to the fake pane.
        store = app.state.rooms
        for index in range(620):
            store.send(room_id, room_mod.HUMAN, f"note {index}",
                       client_msg_id=f"seed-{index}")
        sent = client.post(f"/api/rooms/{room_id}/messages", json={
            "text": "请看一下", "mentions": ["%5"],
            "client_msg_id": "seed-mention"})
        assert sent.status_code == 200, sent.text
        mention_seq = sent.json()["message"]["seq"]
        deadline = time.time() + 20
        rows = []
        while time.time() < deadline:
            rows = client.get(
                f"/api/rooms/{room_id}/deliveries").json()["deliveries"]
            if any(d["seq"] == mention_seq
                   and d["state"] == "submitted" for d in rows):
                break
            time.sleep(0.1)
        assert any(d["seq"] == mention_seq
                   and d["state"] == "submitted" for d in rows), rows
        assert all("请看一下" not in text for _pane, text, _s in tmux.sent)
        assert any(f"seq={mention_seq} " in text for _pane, text, _s in tmux.sent)

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(
                    viewport={"width": width, "height": 844},
                    has_touch=width == 390, reduced_motion="reduce",
                    service_workers="block")
                page.set_default_timeout(9000)
                errors, queries = [], []
                page.on("pageerror", lambda e: errors.append(str(e)))

                def route(r):
                    url = urlsplit(r.request.url)
                    if url.path == "/api/translate/preferences":
                        return r.fulfill(json={"revision":"r1", "preferences":{"tone":"natural"}})
                    if url.path == "/api/translate":
                        data = r.request.post_data_json
                        assert data["source"] == "room:" + room_id
                        return r.fulfill(json={"text":"Note" if data["target"] == "en" else "笔记"})

                    if "/messages" in url.path and r.request.method == "GET":
                        queries.append(url.query)
                    resp = client.request(
                        r.request.method,
                        url.path + ("?" + url.query if url.query else ""),
                        content=r.request.post_data_buffer,
                        headers={k: v for k, v in
                                 r.request.headers.items()
                                 if k.lower() in ("content-type",)})
                    return r.fulfill(
                        body=resp.content, status=resp.status_code,
                        content_type=resp.headers.get(
                            "content-type", "application/json"))

                page.route("**/*", route)
                page.route_web_socket("**/*", lambda _: None)
                page.goto("http://tmuxweb.test/")
                sidebar = page.locator("#sidebar")
                if width <= 760:
                    opener = page.locator("#menu")
                    if opener.is_visible():
                        opener.click()
                if sidebar.locator("#room-panel").is_hidden():
                    sidebar.locator("#room-view").click()
                expect(sidebar.locator("#room-panel")).to_be_visible()
                sidebar.locator(
                    f'.room-row[data-room="{room_id}"]').click()
                expect(page.locator("#room-overlay")).to_be_visible()
                # Bounded latest page reaches the tail of 620+ rows.
                # The shared fixture appends mentions and system messages
                # at each width. Check the seeded delivery by sequence.
                expect(page.locator(
                    f'.room-message[data-key="seq:{mention_seq}"]'
                )).to_contain_text("已提交")
                expect(page.locator("#room-messages")).to_contain_text(
                    "请看一下")
                assert queries and "latest=1" in queries[0], queries
                assert not any("after_seq=0" in q for q in queries), queries
                rendered = page.locator(".room-message").count()
                assert rendered <= 500, rendered
                nodes = page.evaluate(
                    "document.querySelectorAll('#room-messages *').length")
                assert nodes <= 12000, nodes
                # Per-room draft isolation against real rooms.
                page.locator("#room-input").fill("REST 草稿")
                page.locator("#room-chat-close").click()
                sidebar.locator(
                    f'.room-row[data-room="{other_id}"]').click()
                expect(page.locator("#room-input")).to_have_value("")
                page.locator("#room-chat-close").click()
                sidebar.locator(
                    f'.room-row[data-room="{room_id}"]').click()
                expect(page.locator("#room-input")).to_have_value("REST 草稿")
                page.locator("#room-input").fill("")
                # Exact mention: @%40 wakes %40 only.
                expect(page.locator("#room-send")).to_be_enabled()
                mention = f"精确提及 {width}px"
                page.locator("#room-input").fill("@%40 " + mention)
                expect(page.locator("#room-composer-hint")
                       ).not_to_contain_text("codex")
                page.locator("#room-input").press("Enter")
                # Let Playwright process the intercepted POST before
                # waiting on the fake transport, not just the optimistic row.
                expect(page.locator('.room-message[data-key^="seq:"]').last
                       ).to_contain_text(mention)
                last = store.read(room_id, room_mod.HUMAN, latest=True, limit=1)["messages"][0]
                assert mention in last["body"], last
                pointer = f"seq={last['seq']} "
                deadline = time.time() + 15
                while time.time() < deadline:
                    if any(pane == "%40" and pointer in text for pane, text, _s in tmux.sent):
                        break
                    time.sleep(0.1)
                assert any(pane == "%40" and pointer in text for pane, text, _s in tmux.sent)
                assert not any(pane == "%4" and pointer in text for pane, text, _s in tmux.sent)
                assert all(mention not in text for pane, text, _s in tmux.sent)
                page.locator("#room-input").fill("@%40 笔记")
                page.locator("#room-translate").click()
                expect(page.locator("#room-chat-status")).to_contain_text("保留原文")
                expect(page.locator("#room-input")).to_have_value("@%40 笔记")
                page.locator("#room-input").fill("笔记")
                page.locator("#room-translate").click()
                expect(page.locator("#room-input")).to_have_value("Note")
                page.locator("#room-input").fill("**Note**")
                page.locator("#room-picker").set_input_files({
                    "name": "sample.md", "mimeType": "text/markdown", "buffer": b"# Sample preview"})
                expect(page.locator("#room-uploads .cf-item").first).to_be_visible()
                page.wait_for_function("document.querySelector('#room-uploads .cf-item:not(.pending):not(.busy)') && !document.querySelector('#room-uploads .cf-progress')")
                page.locator("#room-send").click()
                card = page.locator('.room-message[data-key^="seq:"]').last
                expect(card.locator(".room-markdown strong")).to_have_text("Note")
                expect(card.locator(".upload-file")).to_contain_text("sample.md")
                expect(card.locator(".room-download")).to_be_visible()
                card.locator(".room-retry",has_text="翻译").click()
                expect(card.locator(".room-translation")).to_contain_text("笔记")
                card.locator(".upload-file").click()
                expect(page.locator("#md-body")).to_contain_text("Sample preview")
                page.locator("#md-close").click()
                expect(page.locator("#room-overlay")).to_be_visible()
                if width == 390:
                    legacy = client.post(f"/api/rooms/{room_id}/grants",json={"member_ref":"%5"})
                    assert legacy.status_code == 200
                page.locator("#room-members-toggle").click()
                face = page.locator('.room-member[data-ref="%5"] .room-face')
                control = page.locator('.room-member[data-ref="%5"] .room-member-grant')
                if width == 390:
                    expect(control).to_have_text("替换授权")
                    control.click()
                    expect(page.locator("#room-grant-issue")).to_have_text("应用并替换")
                with page.expect_response("**/access") as installing:
                    (page.locator("#room-grant-issue") if width == 390 else control).click()
                response = installing.value
                assert response.ok and "twroom_" not in response.text(), response.status
                expect(control).to_have_text("已授权")
                control.click()
                expect(page.locator(".room-grant")).to_contain_text("自动管理")
                for btn in page.locator("#room-members button:visible").all():
                    assert btn.evaluate("b => b.scrollWidth <= b.clientWidth + 1"), btn.inner_text()
                page.locator(".room-grant .room-member-remove").click()
                expect(control).to_have_text("授权")
                face.click()
                page.locator(".avatar-picker button",has_text="🦉").click()
                expect(face).to_have_text("🦉")
                row = page.locator('.room-member[data-ref="%5"]')
                row.locator(".room-member-remove").click()
                expect(row).to_have_count(0)
                expect(page.locator("#room-member-count")).to_have_text("（3）")
                page.locator("#room-candidate-search").fill("claude")
                candidate = page.locator(".room-candidate",has_text="Claude")
                expect(candidate).to_have_count(1)
                if width == 1440:
                    # Opt out to exercise manual grants below.
                    page.locator("#room-auto-brief").uncheck()
                with page.expect_response("**/members") as join:
                    candidate.click()
                joined = join.value.json()
                if width != 1440:
                    assert "setup" in joined, joined
                    expect(control).to_have_text("已授权")
                    # All widths share this fixture. Verify the role arrived, then
                    # retire its managed grant before testing the next width.
                    seq = joined["setup"]["message"]["seq"]
                    deadline = time.monotonic()+8
                    while time.monotonic() < deadline:
                        if any(p == "%5" and f"seq={seq} setup]" in t for p,t,_ in tmux.sent):
                            break
                        time.sleep(.05)
                    assert any(p == "%5" and f"seq={seq} setup]" in t for p,t,_ in tmux.sent)
                    control.click()
                    page.locator(".room-grant .room-member-remove").click()
                    expect(control).to_have_text("授权")
                else:
                    assert "setup" not in joined
                expect(row).to_be_visible()
                expect(candidate).to_have_count(0)
                expect(page.locator("#room-member-count")).to_have_text("（4）")
                page.locator("#room-thread").click()
                assert page.evaluate("document.querySelector('.room-main').scrollWidth <= document.querySelector('.room-main').clientWidth + 1")


                if width == 1440:
                    # Owner controls on the real API: role, explicit
                    # grant ops, revoke, pause/resume.
                    page.locator("#room-members-toggle").click()
                    page.locator(
                        '.room-member[data-ref="%5"] .room-member-role'
                    ).select_option("coordinator")
                    expect(page.locator(
                        '.room-member[data-ref="%5"]')).to_contain_text(
                        "coordinator")
                    page.locator(
                        '.room-member[data-ref="%5"] .room-member-access'
                    ).click()
                    expect(page.locator("#room-grant-ops")).to_be_visible()
                    page.locator(
                        '#room-grant-ops-list input[data-op="create_room"]'
                    ).check()
                    page.locator(
                        '#room-grant-ops-list '
                        'input[data-op="create_harness"]').check()
                    page.locator("#room-grant-issue").click()
                    expect(control).to_have_text("已授权")
                    control.click()
                    grants = client.get(
                        f"/api/rooms/{room_id}/grants").json()["grants"]
                    assert grants and {"create_room", "create_harness"} \
                        <= set(grants[-1]["ops"]), grants
                    page.locator(
                        ".room-grant .room-member-remove").click()
                    expect(control).to_have_text("授权")
                    page.locator("#room-settings-toggle").click()
                    expect(page.locator(
                        "#room-settings-mention-only")).to_have_count(0)
                    page.locator("#room-pause-toggle").click()
                    expect(page.locator("#room-paused-banner")
                           ).to_be_visible()
                    page.locator("#room-pause-toggle").click()
                    expect(page.locator("#room-paused-banner")
                           ).to_be_hidden()
                assert not errors, errors
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()


if __name__ == "__main__":
    main()
