"""Chat-room sidebar + overlay chat on Chat/Home/Grid with a mocked rooms API.

The rooms service is developed in parallel; this exercises the Web client
against the agreed contract (list/create/detail/members/messages/harness/
settings/delete, explicit-mention wake, pause/resume, delivery status +
resolve, owner grants) at the seven supported widths. Phase 1 members are
live harness panes only: external bots and muse/dsh chats must not appear
as candidates even when the hosts payload carries them.
"""
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width": width, "height": 844},
                                        has_touch=width == 390,
                                        reduced_motion="reduce", service_workers="block")
                page.set_default_timeout(6000)
                errors, writes, polls = [], [], []
                page.on("pageerror", lambda e: errors.append(str(e)))
                pane = dict(fixture.tmux.panes[0], number=4, title="编译日志",
                            provider="codex", bot_chat="bot4/chat", session="build")
                state = {
                    "rooms": [{"id": "r1", "name": "方案讨论", "topic": "brainstorm",
                               "owner_ref": "user", "project_name": "", "roster_version": 1,
                               "created_at": 1700000000, "member_count": 2, "last_seq": 2,
                               "last_message_at": 1700001234,
                               "settings": {"mention_only": True}, "agent_paused": True}],
                    "members": {
                        "r1": [{"member_ref": "user", "kind": "user", "display_name": "我",
                                "role": "owner", "state": "online", "joined_at": 1700000000},
                               {"member_ref": pane["id"], "kind": "pane", "display_name": "编译日志",
                                "role": "member", "state": "idle", "joined_at": 1700000000}],
                    },
                    "messages": {
                        "r1": [{"seq": 1, "room_id": "r1", "sender_ref": "system",
                                "sender_name": "system", "kind": "system",
                                "body": "编译日志 加入了聊天室", "mentions": [],
                                "reply_to": None, "hop": 0, "created_at": 1700001000},
                               {"seq": 2, "room_id": "r1", "sender_ref": pane["id"],
                                "sender_name": "编译日志", "kind": "agent",
                                "body": "先看 @我 这版方案", "mentions": ["user"],
                                "reply_to": None, "hop": 0, "created_at": 1700001234,
                                "deliveries": [
                                    {"member_ref": pane["id"], "state": "delivered"},
                                    {"member_ref": "%9", "state": "uncertain"},
                                    {"member_ref": "%42", "state": "failed"}]}],
                    },
                    "grants": {"r1": [], "r2": []},
                }

                def room_of(room_id):
                    return next((r for r in state["rooms"] if r["id"] == room_id), None)

                def route(r):
                    url = urlsplit(r.request.url)
                    path, method = url.path, r.request.method
                    if path in ("/", "/home", "/grid") or path.startswith("/assets/"):
                        resp = client.get(path, params=url.query)
                        return r.fulfill(body=resp.content, status=resp.status_code,
                                         content_type=resp.headers["content-type"])
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts": [{"id": "localhost", "name": "Studio",
                            "panes": [pane, dict(pane, id="%9", number=9, title="评审会话",
                                                 bot_chat="", session="review")],
                            "chat_sessions": [
                                {"id": "muse:chat1", "title": "Muse 对话候选"},
                                {"id": "dsh:chat1", "title": "DSH 对话候选"}]}]})
                    if path == "/api/ext-bots":
                        return r.fulfill(json={"bots": [{"name": "muse",
                                                         "display_name": "外部 Muse"}]})
                    if path == "/api/hosts/localhost/agents":
                        return r.fulfill(json={
                            "agents": [{"name": "codex", "label": "Codex"},
                                       {"name": "claude", "label": "Claude"}],
                            "bots": [{"name": "助理", "agent": "hermes"}],
                            "bot_agents": ["hermes"]})
                    if path == "/api/rooms" and method == "GET":
                        return r.fulfill(json={"rooms": state["rooms"]})
                    if path == "/api/rooms" and method == "POST":
                        body = r.request.post_data_json
                        writes.append((path, body))
                        room = {"id": "r2", "name": body["name"], "topic": body.get("topic", ""),
                                "member_count": 1, "last_seq": 0, "last_message_at": None,
                                "settings": {}}
                        state["rooms"].append(room)
                        state["members"]["r2"] = [dict(state["members"]["r1"][0])]
                        state["messages"]["r2"] = []
                        return r.fulfill(json={"room": room, "members": state["members"]["r2"]})
                    if path.startswith("/api/rooms/"):
                        parts = path.split("/")
                        room_id, room = parts[3], room_of(parts[3])
                        if room is None:
                            return r.fulfill(status=404, json={"detail": "没有这个聊天室"})
                        rest = parts[4:]
                        if not rest and method == "GET":
                            return r.fulfill(json={"room": room,
                                                   "members": state["members"][room_id]})
                        if not rest and method == "PATCH":
                            body = r.request.post_data_json
                            writes.append((path, body))
                            room.update({k: body[k] for k in ("name", "topic", "settings")
                                         if k in body})
                            return r.fulfill(json={"room": room})
                        if not rest and method == "DELETE":
                            writes.append((path, {}))
                            state["rooms"].remove(room)
                            return r.fulfill(json={"removed": True})
                        if rest == ["pause"] and method == "POST":
                            body = r.request.post_data_json
                            writes.append((path, body))
                            room["agent_paused"] = bool(body["paused"])
                            return r.fulfill(json={"room": room})
                        if (len(rest) == 4 and rest[0] == "deliveries"
                                and rest[3] == "resolve" and method == "POST"):
                            from urllib.parse import unquote
                            body = r.request.post_data_json
                            writes.append((path, body))
                            seq, ref = int(rest[1]), unquote(rest[2])
                            for m in state["messages"][room_id]:
                                if m["seq"] == seq:
                                    for d in m.get("deliveries", []):
                                        if d["member_ref"] == ref:
                                            d["state"] = ("delivered"
                                                          if body["action"] == "retry"
                                                          else "skipped")
                            return r.fulfill(json={"resolved": True})
                        if rest == ["grants"] and method == "GET":
                            return r.fulfill(json={"grants": state["grants"][room_id]})
                        if rest == ["grants"] and method == "POST":
                            body = r.request.post_data_json
                            writes.append((path, body))
                            grant = {"id": "g1", "member_ref": body["member_ref"],
                                     "state": "active", "created_at": 1700002000}
                            state["grants"][room_id].append(grant)
                            return r.fulfill(json={"grant": dict(
                                grant, token="tok-secret-once")})
                        if len(rest) == 2 and rest[0] == "grants" and method == "DELETE":
                            writes.append((path, {}))
                            state["grants"][room_id] = [
                                g for g in state["grants"][room_id]
                                if g["id"] != rest[1]]
                            return r.fulfill(json={"revoked": True})
                        if rest == ["messages"] and method == "GET":
                            query = parse_qs(url.query)
                            after = int(query.get("after_seq", ["0"])[0])
                            polls.append(after)
                            rows = [m for m in state["messages"][room_id] if m["seq"] > after]
                            return r.fulfill(json={"messages": rows,
                                                   "last_seq": room["last_seq"]})
                        if rest == ["messages"] and method == "POST":
                            body = r.request.post_data_json
                            writes.append((path, body))
                            existing = next((m for m in state["messages"][room_id]
                                             if m.get("client_msg_id") == body.get("client_msg_id")
                                             and body.get("client_msg_id")), None)
                            if existing:
                                return r.fulfill(json={"message": existing})
                            room["last_seq"] += 1
                            message = {"seq": room["last_seq"], "room_id": room_id,
                                       "sender_ref": "user", "sender_name": "我", "kind": "user",
                                       "body": body["text"], "mentions": body.get("mentions", []),
                                       "reply_to": body.get("reply_to"), "hop": 0,
                                       "created_at": 1700002000,
                                       "client_msg_id": body.get("client_msg_id")}
                            state["messages"][room_id].append(message)
                            room["last_message_at"] = 1700002000
                            return r.fulfill(json={"message": message})
                        if rest == ["members"] and method == "POST":
                            body = r.request.post_data_json
                            writes.append((path, body))
                            names = {"%9": "评审会话"}
                            member = {"member_ref": body["target"], "kind": "pane",
                                      "display_name": names.get(body["target"], body["target"]),
                                      "role": "member", "state": "idle",
                                      "joined_at": 1700002000}
                            state["members"][room_id].append(member)
                            room["member_count"] = len(state["members"][room_id])
                            return r.fulfill(json={"member": member})
                        if rest == ["members", "remove"] and method == "POST":
                            body = r.request.post_data_json
                            writes.append((path, body))
                            state["members"][room_id] = [
                                m for m in state["members"][room_id]
                                if m["member_ref"] != body["target"]]
                            room["member_count"] = len(state["members"][room_id])
                            return r.fulfill(json={"removed": True})
                        if rest == ["create-harness"] and method == "POST":
                            body = r.request.post_data_json
                            writes.append((path, body))
                            member = {"member_ref": "%42", "kind": "pane",
                                      "display_name": body.get("name") or body["agent"] + " 新成员",
                                      "role": "member", "state": "idle",
                                      "joined_at": 1700002000}
                            state["members"][room_id].append(member)
                            room["member_count"] = len(state["members"][room_id])
                            return r.fulfill(json={"member": member, "pane": {"id": "%42"}})
                    if path in ("/api/needs-you/inbox/count", "/api/needs-you/inbox/open"):
                        return r.fulfill(json={"count": 0})
                    return r.fulfill(json={"hosts": [], "items": [], "panes": [], "messages": [],
                                           "prefs": {}, "favorites": [], "cards": []})

                page.route("**/*", route)
                page.route_web_socket("**/*", lambda _: None)

                for path in ("/", "/home", "/grid") if width in (390, 1440) else ("/",):
                    page.goto("http://tmuxweb.test" + path)
                    sidebar = page.locator("#sidebar")
                    if width <= (760 if path == "/" else 860):
                        opener = page.locator("#menu" if path == "/" else "#side-open")
                        if opener.is_visible():
                            opener.click()
                    labels = sidebar.locator(".project-tools > *").evaluate_all(
                        "els => els.map(e => e.querySelector('span').textContent.trim())")
                    assert labels == ["主机", "项目", "Bot", "聊天室", "最近", "待办"], labels
                    assert sidebar.locator(".project-tools > *").evaluate_all(
                        """els => els.every(e => e.scrollWidth <= e.clientWidth + 1 &&
                           Math.abs(e.getBoundingClientRect().top -
                                    els[0].getBoundingClientRect().top) < 1)""")
                    if sidebar.locator("#room-panel").is_hidden():
                        sidebar.locator("#room-view").click()
                    # (on Home/Grid after Chat, the view restores from sessionStorage)
                    expect(sidebar.locator("#room-panel")).to_be_visible()
                    expect(sidebar.locator('.project-tools [aria-pressed="true"]')).to_have_count(1)
                    expect(sidebar.locator("#room-view")).to_have_attribute("aria-pressed", "true")
                    row = sidebar.locator('.room-row[data-room="r1"]')
                    if path == "/":
                        expect(row).to_contain_text("方案讨论")
                        expect(row).to_contain_text("2 位成员")

                    if path != "/":
                        # Home/Grid open the same overlay surface in place.
                        sidebar.locator('.room-row[data-room="r2"]').click()
                        expect(page.locator("#room-overlay")).to_be_visible()
                        expect(page.locator("#room-chat-title")).to_have_text("新房间")
                        page.locator("#room-chat-close").click()
                        expect(page.locator("#room-overlay")).to_be_hidden()
                        continue

                    # Mutual exclusion with Bot / Recent.
                    sidebar.locator("#bot-view").click()
                    expect(sidebar.locator("#room-panel")).to_be_hidden()
                    expect(sidebar.locator("#bot-panel")).to_be_visible()
                    sidebar.locator("#room-view").click()
                    expect(sidebar.locator("#bot-panel")).to_be_hidden()
                    sidebar.locator("#recent-view").click()
                    expect(sidebar.locator("#room-panel")).to_be_hidden()
                    sidebar.locator("#room-view").click()
                    expect(sidebar.locator("#recent-block")).to_be_hidden()

                    # Create a room; it opens immediately.
                    sidebar.locator("#room-new").click()
                    sidebar.locator("#room-create-name").fill("新房间")
                    sidebar.locator("#room-create-topic").fill("临时讨论")
                    sidebar.locator("#room-create-submit").click()
                    expect(page.locator("#room-overlay")).to_be_visible()
                    expect(page.locator("#room-chat-title")).to_have_text("新房间")
                    page.locator("#room-chat-close").click()
                    expect(page.locator("#room-overlay")).to_be_hidden()

                    # Open the seeded room: system row, sender, mention highlight.
                    sidebar.locator('.room-row[data-room="r1"]').click()
                    expect(page.locator("#room-overlay")).to_be_visible()
                    expect(page.locator(".room-message.system")).to_contain_text("加入了聊天室")
                    expect(page.locator(".room-message").nth(1)).to_contain_text("编译日志")
                    expect(page.locator(".room-mention")).to_have_text("@我")
                    # Paused room: banner + owner resume.
                    expect(page.locator("#room-paused-banner")).to_be_visible()
                    page.locator("#room-resume").click()
                    expect(page.locator("#room-paused-banner")).to_be_hidden()
                    pauses = [b for pth, b in writes if pth == "/api/rooms/r1/pause"]
                    assert pauses == [{"paused": False}], pauses
                    # Delivery status aggregates on the message row.
                    expect(page.locator(".room-delivery-status")).to_contain_text(
                        "已投递 1/3")
                    expect(page.locator(".room-delivery-status")).to_contain_text(
                        "不确定 1")
                    expect(page.locator(".room-delivery-status")).to_contain_text(
                        "失败 1")
                    # Explicit-mention default is stated in the composer.
                    expect(page.locator("#room-input")).to_have_attribute(
                        "placeholder", "@成员唤醒，无 @ 为静默记录（Enter 发送，Shift+Enter 换行）")
                    expect(page.locator("#room-composer-hint")).to_contain_text(
                        "无 @ 为静默记录")
                    assert page.evaluate(
                        "document.documentElement.scrollWidth <= innerWidth + 1")
                    box = page.locator("#room-composer").bounding_box()
                    assert box and box["x"] >= 0 and box["x"] + box["width"] <= width + 1, box

                    # No @ = silent note: no mentions ride along.
                    page.locator("#room-input").fill("先记一笔")
                    page.locator("#room-input").press("Enter")
                    expect(page.locator(".room-message").last).to_contain_text("先记一笔")
                    sent = [b for p, b in writes if p == "/api/rooms/r1/messages"]
                    assert sent and sent[-1]["client_msg_id"], writes
                    assert "mentions" not in sent[-1], sent
                    # @ candidate chips include @all for the owner.
                    page.locator("#room-input").fill("@")
                    expect(page.locator(".room-mention-candidate").first).to_contain_text("@all")
                    page.locator(".room-mention-candidate").first.click()
                    expect(page.locator("#room-input")).to_have_value("@all ")
                    expect(page.locator("#room-composer-hint")).to_contain_text("唤醒")
                    page.locator("#room-input").fill("@all 全体看一下")
                    page.locator("#room-input").press("Enter")
                    expect(page.locator(".room-message").last).to_contain_text("全体看一下")
                    sent = [b for p, b in writes if p == "/api/rooms/r1/messages"]
                    assert sent[-1]["mentions"] == ["all"], sent
                    # Send with Enter; the write carries a client_msg_id.
                    page.locator("#room-input").fill("收到，@编译日志 继续")
                    page.locator("#room-input").press("Enter")
                    expect(page.locator(".room-message").last).to_contain_text("收到")
                    sent = [b for p, b in writes if p == "/api/rooms/r1/messages"]
                    assert sent and sent[-1]["client_msg_id"], writes
                    assert sent[-1]["mentions"] == [pane["id"]], sent

                    if width == 390:
                        # Incremental polling only while the room is open.
                        polls.clear()
                        page.wait_for_timeout(3400)
                        assert polls and all(after >= 1 for after in polls), polls

                    # Owner resolves uncertain/failed deliveries inline.
                    page.locator(".room-message").nth(1).get_by_role(
                        "button", name="重试投递给 %9").click()
                    expect(page.locator(".room-delivery-status")).to_contain_text(
                        "已投递 2/3")
                    page.locator(".room-message").nth(1).get_by_role(
                        "button", name="跳过投递给 %42").click()
                    expect(page.locator(".room-delivery-status")).to_contain_text(
                        "已跳过 1")
                    resolves = [(pth, b) for pth, b in writes if "/deliveries/" in pth]
                    assert resolves == [
                        ("/api/rooms/r1/deliveries/2/%259/resolve",
                         {"action": "retry"}),
                        ("/api/rooms/r1/deliveries/2/%2542/resolve",
                         {"action": "skip"})], resolves

                    # Members: candidates are live panes only (no ext bot,
                    # no muse/dsh chat), add + remove.
                    page.locator("#room-members-toggle").click()
                    expect(page.locator("#room-members")).to_contain_text("编译日志")
                    page.locator("#room-candidate-search").fill("评审")
                    candidate = page.locator(".room-candidate", has_text="评审会话")
                    expect(candidate).to_have_count(1)
                    candidate.click()
                    expect(page.locator("#room-members")).to_contain_text("评审会话")
                    for query in ("外部 Muse", "Muse 对话候选", "DSH 对话候选"):
                        page.locator("#room-candidate-search").fill(query)
                        expect(page.locator(".room-candidate")).to_have_count(0)
                    added = [b["target"] for p, b in writes if p == "/api/rooms/r1/members"]
                    assert added == ["%9"], added

                    # New harness: agent picked from the catalog, never typed.
                    expect(page.locator("#room-harness-agent option")).to_have_count(2)
                    page.locator("#room-harness-agent").select_option("claude")
                    page.locator("#room-harness-submit").click()
                    expect(page.locator("#room-members")).to_contain_text("claude 新成员")
                    harness = [b for p, b in writes if p == "/api/rooms/r1/create-harness"]
                    assert harness and harness[-1]["agent"] == "claude", harness

                    # Grants: issue shows the token once, close clears it,
                    # list + revoke round-trip.
                    page.locator(
                        '.room-member[data-ref="%9"] .room-member-grant').click()
                    expect(page.locator("#room-grant-token")).to_be_visible()
                    expect(page.locator("#room-grant-token-value")).to_have_text(
                        "tok-secret-once")
                    expect(page.locator("#room-members-status")).to_contain_text(
                        "TMUXWEB_ROOM_GRANT")
                    expect(page.locator(".room-grant")).to_contain_text("评审会话")
                    page.locator("#room-grant-close").click()
                    expect(page.locator("#room-grant-token")).to_be_hidden()
                    expect(page.locator("#room-grant-token-value")).to_have_text("")
                    revoke = page.locator(".room-grant .room-member-remove")
                    revoke.scroll_into_view_if_needed()
                    revoke.click()
                    expect(page.locator(".room-grant")).to_have_count(0)
                    grant_writes = [(pth, b) for pth, b in writes if "/grants" in pth]
                    assert grant_writes == [
                        ("/api/rooms/r1/grants", {"member_ref": "%9"}),
                        ("/api/rooms/r1/grants/g1", {})], grant_writes

                    # Settings: mention_only round-trips through PATCH.
                    page.locator("#room-settings-toggle").click()
                    page.locator("#room-settings-mention-only").check()
                    page.locator("#room-settings-submit").click()
                    expect(page.locator("#room-settings-status")).to_contain_text("已保存")
                    patches = [b for p, b in writes if p == "/api/rooms/r1"]
                    assert patches and patches[-1]["settings"]["mention_only"] is True, patches

                    # Settings can pause/resume wake-ups too.
                    page.locator("#room-pause-toggle").click()
                    expect(page.locator("#room-paused-banner")).to_be_visible()
                    page.locator("#room-pause-toggle").click()
                    expect(page.locator("#room-paused-banner")).to_be_hidden()

                    # Delete needs the confirm step.
                    page.locator("#room-delete").click()
                    expect(page.locator("#room-delete-confirm")).to_be_visible()
                    page.locator("#room-delete-no").click()
                    expect(page.locator("#room-overlay")).to_be_visible()
                    page.locator("#room-delete").click()
                    page.locator("#room-delete-yes").click()
                    expect(page.locator("#room-overlay")).to_be_hidden()
                    expect(sidebar.locator('.room-row[data-room="r1"]')).to_have_count(0)
                    expect(sidebar.locator('.room-row[data-room="r2"]')).to_have_count(1)
                    assert not errors, errors
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
