"""Chat-room sidebar + overlay chat on Chat/Home/Grid with a mocked rooms API.

Exercises the Web client against the #413 contract at the seven
supported widths: bounded latest page + contiguous cursor + seqs
delivery refresh, submitted as 已提交, per-room drafts, exact mention
tokens (@%40 cannot wake %4), server capabilities owner controls
(coordinator roles, explicit grant ops incl. create_room/
create_harness, creator grant in an agent-created room), harness
idempotency-key reuse per intent, no mention_only switch, and the
500-message / 12k-node render cap. Phase 1 members are live harness
panes only: external bots and muse/dsh chats must not appear as
candidates even when the hosts payload carries them. The real
REST-backed counterpart is chatroom_rest.py.
"""
from pathlib import Path
import sys
import re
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
                caps = {"human_owner": True, "role": "owner", "can_pause": True,
                        "can_issue_grants": True, "can_revoke_grants": True,
                        "can_set_roles": True, "can_create_harness": True,
                        "can_invite": True, "mention_only_enforced": True,
                        "grant_ops": ["create_harness", "create_room", "invite",
                                      "join", "leave", "read", "remove",
                                      "resolve", "send"],
                        "roles": ["coordinator", "member", "observer"]}
                history = [{"seq": 1, "room_id": "r3", "sender_ref": "system",
                            "sender_name": "system", "kind": "system",
                            "body": "成员加入了聊天室", "mentions": [],
                            "reply_to": None, "hop": 0,
                            "created_at": 1700001000,
                            "deliveries": [{"member_ref": pane["id"],
                                            "state": "submitted"}]}] + [
                    {"seq": seq, "room_id": "r3", "sender_ref": pane["id"],
                     "sender_name": "编译日志", "kind": "agent",
                     "body": f"note {seq}", "mentions": [],
                     "reply_to": None, "hop": 0,
                     "created_at": 1700001000 + seq, "deliveries": []}
                    for seq in range(2, 621)]
                state = {
                    "rooms": [{"id": "r1", "name": "方案讨论", "topic": "brainstorm",
                               "owner_ref": "user", "project_name": "", "roster_version": 1,
                               "created_at": 1700000000, "member_count": 3, "last_seq": 2,
                               "last_message_at": 1700001234,
                               "settings": {"mention_only": True}, "agent_paused": True,
                               "capabilities": caps},
                              {"id": "r3", "name": "长历史", "topic": "",
                               "owner_ref": "user", "project_name": "",
                               "roster_version": 1, "created_at": 1700000000,
                               "member_count": 2, "last_seq": 620,
                               "last_message_at": 1700001620,
                               "settings": {}, "agent_paused": False,
                               "capabilities": caps},
                              {"id": "r4", "name": "agent 建的房", "topic": "",
                               "owner_ref": pane["id"], "project_name": "",
                               "roster_version": 1, "created_at": 1700000000,
                               "member_count": 2, "last_seq": 0,
                               "last_message_at": None,
                               "settings": {}, "agent_paused": False,
                               "capabilities": caps}],
                    "members": {
                        "r1": [{"member_ref": "human:owner", "kind": "human",
                                "display_name": "我",
                                "role": "owner", "state": "joined",
                                "joined_at": 1700000000},
                               {"member_ref": pane["id"], "kind": "pane",
                                "display_name": "编译日志", "provider": "codex",
                                "has_read_grant": False,
                                "role": "member", "state": "joined",
                                "joined_at": 1700000000},
                               {"member_ref": "%40", "kind": "pane",
                                "display_name": "评审二",
                                "role": "member", "state": "joined",
                                "joined_at": 1700000000}],
                        "r3": [{"member_ref": "human:owner", "kind": "human",
                                "display_name": "我", "role": "owner",
                                "state": "joined", "joined_at": 1700000000},
                               {"member_ref": pane["id"], "kind": "pane",
                                "display_name": "编译日志", "role": "member",
                                "state": "joined", "joined_at": 1700000000}],
                        "r4": [{"member_ref": pane["id"], "kind": "pane",
                                "display_name": "编译日志", "role": "owner",
                                "state": "joined", "joined_at": 1700000000},
                               {"member_ref": "human:owner", "kind": "human",
                                "display_name": "我", "role": "member",
                                "state": "joined", "joined_at": 1700000000}],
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
                                    {"member_ref": pane["id"], "state": "submitted"},
                                    {"member_ref": "%9", "state": "uncertain"},
                                    {"member_ref": "%42", "state": "failed"}]}],
                    },
                    "messages_r3": history,
                    "grants": {"r1": [], "r2": [], "r3": [], "r4": []},
                    "harness_failures": 1,
                }
                state["messages"]["r3"] = history
                state["messages"]["r4"] = []
                queries = []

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
                                                 bot_chat="", session="review"),
                                      dict(pane, id="%61", number=61, title="分析甲", bot_chat="analyst/a"),
                                      dict(pane, id="%62", number=62, title="分析乙", bot_chat="analyst/b")],
                            "chat_sessions": [
                                {"id": "muse:chat1", "title": "Muse 对话候选"},
                                {"id": "dsh:chat1", "title": "DSH 对话候选"}]},
                            {"id":"child-a", "kind":"fed", "name":"Node A", "panes":[]}]})
                    if path == "/api/ext-bots":
                        return r.fulfill(json={"bots": [{"name": "muse",
                                                         "display_name": "外部 Muse"}]})
                    if path in ("/api/hosts/localhost/agents", "/api/hosts/child-a/agents"):
                        return r.fulfill(json={
                            "agents": [{"name": "codex", "label": "Codex"},
                                       {"name": "claude", "label": "Claude"}],
                            "bots": [] if state.get("deletedBot") else [{"name": "助理", "agent": "hermes"}],
                            "bot_agents": ["hermes"]})
                    if path == "/api/rooms" and method == "GET":
                        return r.fulfill(json={"rooms": state["rooms"]})
                    if path == "/api/rooms" and method == "POST":
                        body = r.request.post_data_json
                        writes.append((path, body))
                        room = {"id": "r2", "name": body["name"], "topic": body.get("topic", ""),
                                "member_count": 1, "last_seq": 0, "last_message_at": None,
                                "settings": {}, "capabilities": caps}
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
                        if rest == ["access"] and method == "POST":
                            body = r.request.post_data_json
                            writes.append((path, body))
                            grant = {"id": f"g{len(state['grants'][room_id]) + 1}",
                                     "member_ref": body["member_ref"],
                                     "ops": body.get("ops", []), "managed":True,
                                     "state": "active", "active": True,
                                     "created_at": 1700002000}
                            state["grants"][room_id].append(grant)
                            return r.fulfill(json={"grant": dict(
                                grant, managed=True)})
                        if len(rest) == 2 and rest[0] == "grants" and method == "DELETE":
                            writes.append((path, {}))
                            for g in state["grants"][room_id]:
                                if g["id"] == rest[1]:
                                    g["state"] = "revoked"
                                    g["active"] = False
                            return r.fulfill(json={"revoked": True})
                        if rest == ["members", "role"] and method == "POST":
                            body = r.request.post_data_json
                            writes.append((path, body))
                            for m in state["members"][room_id]:
                                if m["member_ref"] == body["target"]:
                                    m["role"] = body["role"]
                            return r.fulfill(json={"member": body})
                        if rest == ["messages"] and method == "GET":
                            query = parse_qs(url.query)
                            queries.append((room_id, url.query))
                            limit = min(int(query.get("limit", ["100"])[0]), 500)
                            rows_all = state["messages"][room_id]
                            if "seqs" in query:
                                wanted = [int(x) for x in
                                          query["seqs"][0].split(",") if x]
                                rows = [m for m in rows_all
                                        if m["seq"] in wanted]
                                return r.fulfill(json={
                                    "messages": rows,
                                    "last_seq": room["last_seq"],
                                    "has_more": False,
                                    "next_before": None})
                            if query.get("latest") == ["1"]:
                                rows = rows_all[-limit:]
                                return r.fulfill(json={
                                    "messages": rows,
                                    "last_seq": room["last_seq"],
                                    "has_more": len(rows_all) > len(rows),
                                    "next_before": rows[0]["seq"] if rows else None})
                            if "before_seq" in query:
                                before = int(query["before_seq"][0])
                                older = [m for m in rows_all
                                         if m["seq"] < before]
                                rows = older[-limit:]
                                return r.fulfill(json={
                                    "messages": rows,
                                    "last_seq": room["last_seq"],
                                    "has_more": len(older) > len(rows),
                                    "next_before": rows[0]["seq"] if rows else None})
                            after = int(query.get("after_seq", ["0"])[0])
                            polls.append(after)
                            newer = [m for m in rows_all if m["seq"] > after]
                            rows = newer[:limit]
                            return r.fulfill(json={
                                "messages": rows,
                                "last_seq": room["last_seq"],
                                "has_more": len(newer) > len(rows),
                                "next_before": None})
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
                                       "sender_ref": "human:owner", "sender_name": "我", "kind": "human",
                                       "body": body["text"], "mentions": body.get("mentions", []),
                                       "reply_to": body.get("reply_to"), "hop": 0,
                                       "created_at": 1700002000,
                                       "client_msg_id": body.get("client_msg_id")}
                            if body.get("mentions") == ["all"]:
                                message["deliveries"] = [{"member_ref": pane["id"], "state": "pending",
                                                       "error": "waiting for native conversation id"},
                                                         {"member_ref": "%9", "state": "pending",
                                                          "blocked_by_seq": 2}]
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
                            if state["harness_failures"]:
                                state["harness_failures"] -= 1
                                return r.fulfill(
                                    status=503,
                                    json={"detail": "harness 创建不确定"})
                            member = {"member_ref": "%42", "kind": "pane",
                                      "display_name": body.get("name") or body["agent"] + " 新成员",
                                      "role": body.get("role", "member"),
                                      "state": "joined",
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
                        expect(row).to_contain_text("3 位成员")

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
                    page.locator("#room-input").fill("r2 的草稿")
                    page.locator("#room-chat-close").click()
                    expect(page.locator("#room-overlay")).to_be_hidden()

                    # Open the seeded room: system row, sender, mention highlight.
                    # Room A's draft must not surface in room B.
                    sidebar.locator('.room-row[data-room="r1"]').click()
                    expect(page.locator("#room-overlay")).to_be_visible()
                    expect(page.locator("#room-input")).to_have_value("")
                    expect(page.locator(".room-message.system")).to_contain_text("加入了聊天室")
                    expect(page.locator(".room-message").nth(1)).to_contain_text("编译日志")
                    expect(page.locator(".room-mention")).to_have_text("@我")
                    # Paused room: banner + owner resume.
                    expect(page.locator("#room-paused-banner")).to_be_visible()
                    page.locator("#room-resume").click()
                    expect(page.locator("#room-paused-banner")).to_be_hidden()
                    pauses = [b for pth, b in writes if pth == "/api/rooms/r1/pause"]
                    assert pauses == [{"paused": False}], pauses
                    # submitted renders as 已提交, distinct from ack.
                    expect(page.locator('.room-message[data-key="seq:2"] .room-delivery-status')).to_contain_text(
                        "已提交 1/3")
                    expect(page.locator('.room-message[data-key="seq:2"] .room-delivery-status')).to_contain_text(
                        "不确定 1")
                    expect(page.locator('.room-message[data-key="seq:2"] .room-delivery-status')).to_contain_text(
                        "失败 1")
                    # Explicit-mention default is stated in the composer.
                    expect(page.locator("#room-input")).to_have_attribute(
                        "placeholder", "输入消息，@ 提及成员")
                    if width >= 1024:
                        expect(page.locator(".room-chat")).to_have_attribute("role", "region")
                        assert page.evaluate("""() => {
                          const a = document.querySelector('.app').getBoundingClientRect();
                          const b = document.querySelector('#room-overlay').getBoundingClientRect();
                          return a.right <= b.left + 1 && b.right <= innerWidth + 1;
                        }""")
                    expect(page.locator('.room-recipient[data-ref="%4"]')).to_contain_text("Codex")
                    page.locator('.room-recipient[data-ref="all"]').click()
                    expect(page.locator("#room-input")).to_have_value("@all ")
                    page.locator("#room-input").fill("")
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
                    blocker = page.locator(".room-message.mine .room-message-note > .room-blocker")
                    expect(blocker).to_contain_text("正在连接成员会话，自动重试中")
                    expect(blocker).to_contain_text("需授权读取")
                    expect(blocker.get_by_text("重新检查")).to_be_visible()
                    head = page.locator(".room-message.mine .room-queue-head")
                    expect(head).to_contain_text("等待核对第 2 条投递")
                    head.locator("summary").click()
                    expect(head).to_contain_text("先看 @我 这版方案")
                    expect(head.get_by_text("跳过此条")).to_be_visible()
                    assert head.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                    head.locator("summary").click()
                    # Exact tokens: @%40 wakes %40 only, never %4.
                    page.locator("#room-input").fill("@%40 看一下")
                    expect(page.locator("#room-composer-hint")).to_contain_text(
                        "评审二")
                    expect(page.locator("#room-composer-hint")).not_to_contain_text(
                        "编译日志")
                    page.locator("#room-input").press("Enter")
                    expect(page.locator(".room-message").last).to_contain_text("看一下")
                    sent = [b for p, b in writes if p == "/api/rooms/r1/messages"]
                    assert sent[-1]["mentions"] == ["%40"], sent
                    # Send with Enter; the write carries a client_msg_id.
                    page.locator("#room-input").fill("收到，@编译日志 继续")
                    page.locator("#room-input").press("Enter")
                    expect(page.locator(".room-message").last).to_contain_text("收到")
                    sent = [b for p, b in writes if p == "/api/rooms/r1/messages"]
                    assert sent and sent[-1]["client_msg_id"], writes
                    assert sent[-1]["mentions"] == [pane["id"]], sent

                    if width == 390:
                        # Cursor polling only while the room is open:
                        # latest first, never repeated after_seq=0.
                        r1_queries = [q for rid, q in queries if rid == "r1"]
                        assert r1_queries and "latest=1" in r1_queries[0], r1_queries
                        assert not any("after_seq=0" in q for q in r1_queries), r1_queries
                        polls.clear()
                        page.wait_for_timeout(3400)
                        assert polls and all(after >= 1 for after in polls), polls

                    # Owner resolves uncertain/failed deliveries inline.
                    head.locator("summary").click()
                    head.get_by_text("重试此条").click()
                    expect(page.locator('.room-message[data-key="seq:2"] .room-delivery-status')).to_contain_text(
                        "已提交 1/3")
                    expect(page.locator('.room-message[data-key="seq:2"] .room-delivery-status')).to_contain_text(
                        "已投递 1/3")
                    page.locator(".room-message").nth(1).get_by_role(
                        "button", name="跳过投递给 %42").click()
                    expect(page.locator('.room-message[data-key="seq:2"] .room-delivery-status')).to_contain_text(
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
                    expect(candidate.locator(".room-harness-badge")).to_have_text("Codex")
                    assert page.evaluate("""() => [...document.querySelectorAll(
                      '#room-overlay button, #room-side, #room-overlay select, .room-harness-badge'
                    )].every(e => !e.offsetWidth || e.scrollWidth <= e.clientWidth+1)""")
                    if width == 390:
                        # iOS scrolls its visual viewport as the IME appears.
                        # Check actual hit targets, not merely CSS visibility.
                        for top, height in ((410,378), (456,320)):
                            page.evaluate("""([top,height]) => {
                              const v = visualViewport;
                              for (const [k,value] of Object.entries({offsetTop:top,height}))
                                Object.defineProperty(v,k,{configurable:true,value});
                              v.dispatchEvent(new Event('resize'));
                              v.dispatchEvent(new Event('scroll'));
                            }""",[top,height])
                            page.wait_for_function("""() => {
                              const v = visualViewport;
                              return ['#room-candidate-search','.room-candidate'].every(s => {
                                const e=document.querySelector(s), b=e.getBoundingClientRect();
                                return b.top>=v.offsetTop && b.bottom<=v.offsetTop+v.height &&
                                  e.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2));
                              });
                            }""")
                        candidate.tap()
                        page.evaluate("""() => {
                            delete visualViewport.offsetTop; delete visualViewport.height;
                            visualViewport.dispatchEvent(new Event('resize'));
                        }""")
                    else:
                        candidate.click()
                    expect(page.locator("#room-members")).to_contain_text("评审会话")
                    for query in ("外部 Muse", "Muse 对话候选", "DSH 对话候选"):
                        page.locator("#room-candidate-search").fill(query)
                        expect(page.locator(".room-candidate")).to_have_count(0)
                    added = [b["target"] for p, b in writes if p == "/api/rooms/r1/members"]
                    assert added == ["%9"], added

                    # New harness: agent picked from the catalog, never
                    # typed. First attempt fails uncertain; the retry
                    # reuses the same idempotency key per intent.
                    expect(page.locator("#room-harness-agent option")).to_have_count(2)
                    full = page.locator("#room-full-access")
                    expect(full).to_be_checked()
                    full.uncheck()
                    expect(full).not_to_be_checked()
                    full.check()
                    assert full.evaluate("e=>e.parentElement.scrollWidth<=e.parentElement.clientWidth+1")
                    expect(page.locator("#room-harness-bot option")).to_have_count(2)
                    for query in ("分析", "分析乙", "#62"):
                        page.locator("#room-candidate-search").fill(query)
                        expect(page.locator(".room-candidate")).to_have_count(1)
                        expect(page.locator(".room-candidate")).to_contain_text("房间专属")
                    page.locator("#room-harness-bot").select_option(index=1)
                    expect(page.locator("#room-harness-agent")).to_have_value("hermes")
                    expect(page.locator("#room-harness-agent")).to_be_disabled()
                    expect(page.locator("#room-harness-path")).to_be_disabled()
                    state["deletedBot"] = True
                    page.evaluate("""() => dispatchEvent(new CustomEvent('tmuxweb:bot-deleted',
                        {detail:{host:'localhost'}}))""")
                    expect(page.locator("#room-harness-bot option")).to_have_count(1)
                    expect(page.locator("#room-harness-agent")).to_be_enabled()
                    page.locator("#room-harness-host").select_option("child-a")
                    page.locator("#room-harness-agent").select_option("claude")
                    page.locator("#room-harness-role").select_option("coordinator")
                    page.locator("#room-join-preset").select_option("开发工程师")
                    page.locator("#room-join-prompt").fill("实现和检查")
                    prompts = []
                    def approve(dialog):
                        prompts.append(dialog.message)
                        dialog.accept()
                    page.once("dialog", lambda dialog: dialog.dismiss())
                    page.locator("#room-harness-submit").click()
                    assert not [p for p, _ in writes if p.endswith("/create-harness")]
                    page.once("dialog", approve)
                    page.locator("#room-harness-submit").click()
                    expect(page.locator("#room-members-status")).to_contain_text(
                        "新建失败")
                    page.once("dialog", approve)
                    page.locator("#room-harness-submit").click()
                    assert len(prompts) == 2 and all("Node A" in q and "YOLO" in q for q in prompts)
                    expect(page.locator("#room-members")).to_contain_text("claude 新成员")
                    harness = [b for p, b in writes if p == "/api/rooms/r1/create-harness"]
                    assert len(harness) == 2, harness
                    assert all(h["full_access"] is True and h["child_once"] and h["host"]=="child-a" for h in harness)
                    assert harness[0]["role_prompt"] == "实现和检查"
                    row42 = page.locator('.room-member[data-ref="%42"]')
                    row42.locator(".room-member-brief").click()
                    page.locator("#room-member-preset").select_option("评审员")
                    expect(page.locator("#room-member-prompt")).to_have_value(re.compile("检查方案"))
                    for item in page.locator("#room-role-editor button, #room-role-editor textarea").all():
                        assert item.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                    page.locator("#room-role-editor").get_by_text("取消").click()
                    assert harness[0]["agent"] == "claude", harness
                    assert harness[0]["role"] == "coordinator", harness
                    assert harness[0]["idempotency_key"], harness
                    assert harness[0]["idempotency_key"] == \
                        harness[1]["idempotency_key"], harness

                    # Owner controls: appoint %9 coordinator, then issue
                    # a grant with explicit ops incl. create_room and
                    # create_harness. Token shows once, close clears it.
                    page.locator(
                        '.room-member[data-ref="%9"] .room-member-role'
                    ).select_option("coordinator")
                    expect(page.locator(
                        '.room-member[data-ref="%9"]')).to_contain_text(
                        "coordinator")
                    role_writes = [b for p, b in writes
                                   if p == "/api/rooms/r1/members/role"]
                    assert role_writes == [{"target": "%9",
                                            "role": "coordinator"}], role_writes
                    page.locator(
                        '.room-member[data-ref="%9"] .room-member-access').click()
                    expect(page.locator("#room-grant-ops")).to_be_visible()
                    page.locator(
                        '#room-grant-ops-list input[data-op="create_room"]'
                    ).check()
                    page.locator(
                        '#room-grant-ops-list input[data-op="create_harness"]'
                    ).check()
                    page.locator("#room-grant-issue").click()
                    control = page.locator('.room-member[data-ref="%9"] .room-member-grant')
                    expect(control).to_have_text("已授权")
                    expect(page.locator("#room-grant-token")).to_have_count(0)
                    assert "TMUXWEB_ROOM_GRANT" not in page.locator("#room-overlay").inner_text()
                    control.click()
                    expect(page.locator('#room-grant-ops-list input[data-op="create_harness"]')).to_be_checked()
                    revoke = page.locator(".room-grant .room-member-remove")
                    revoke.scroll_into_view_if_needed()
                    revoke.click()
                    expect(control).to_have_text("授权")
                    expect(page.locator(
                        ".room-grant .room-member-remove")).to_have_count(0)
                    grant_writes = [(pth, b) for pth, b in writes if "/grants" in pth or "/access" in pth]
                    assert grant_writes[0][0] == "/api/rooms/r1/access", grant_writes
                    assert grant_writes[0][1]["member_ref"] == "%9", grant_writes
                    assert {"create_room", "create_harness"} <= \
                        set(grant_writes[0][1]["ops"]), grant_writes
                    assert grant_writes[1] == ("/api/rooms/r1/grants/g1", {}), grant_writes

                    # Settings: no mention_only switch (server-enforced);
                    # PATCH carries name/topic only.
                    page.locator("#room-settings-toggle").click()
                    expect(page.locator(
                        "#room-settings-mention-only")).to_have_count(0)
                    page.locator("#room-settings-submit").click()
                    expect(page.locator("#room-settings-status")).to_contain_text("已保存")
                    patches = [b for p, b in writes if p == "/api/rooms/r1"]
                    assert patches and "settings" not in patches[-1], patches

                    # Settings can pause/resume wake-ups too.
                    page.locator("#room-pause-toggle").click()
                    expect(page.locator("#room-paused-banner")).to_be_visible()
                    page.locator("#room-pause-toggle").click()
                    expect(page.locator("#room-paused-banner")).to_be_hidden()

                    # Draft restore: r2 kept its own draft, r1 stayed clean.
                    page.locator("#room-thread").click()
                    page.locator("#room-input").fill("r1 的草稿")
                    page.locator("#room-chat-close").click()
                    sidebar.locator('.room-row[data-room="r2"]').click()
                    expect(page.locator("#room-input")).to_have_value("r2 的草稿")
                    page.locator("#room-chat-close").click()
                    sidebar.locator('.room-row[data-room="r1"]').click()
                    expect(page.locator("#room-input")).to_have_value("r1 的草稿")
                    page.locator("#room-input").fill("")
                    page.locator("#room-settings-toggle").click()

                    if width in (1440, 390):
                        # Long history: bounded latest page reaches the
                        # tail (submitted system row + 619 notes), no
                        # after_seq=0 walk, render caps hold.
                        page.locator("#room-chat-close").click()
                        sidebar.locator('.room-row[data-room="r3"]').click()
                        expect(page.locator(".room-message").last).to_contain_text(
                            "note 620")
                        r3_queries = [q for rid, q in queries if rid == "r3"]
                        assert r3_queries and "latest=1" in r3_queries[0], r3_queries
                        assert not any("after_seq=0" in q for q in r3_queries), r3_queries
                        rendered = page.locator(".room-message").count()
                        assert rendered <= 500, rendered
                        nodes = page.evaluate(
                            "document.querySelectorAll('#room-messages *').length")
                        assert nodes <= 12000, nodes
                        if width == 1440:
                            # Concurrent senders: 450 more land between
                            # polls; tail loop + cap keep 500/12k.
                            room3 = room_of("r3")
                            for seq in range(621, 1071):
                                state["messages"]["r3"].append({
                                    "seq": seq, "room_id": "r3",
                                    "sender_ref": pane["id"],
                                    "sender_name": "编译日志", "kind": "agent",
                                    "body": ("@all " * 40) + f"burst {seq}",
                                    "mentions": [], "reply_to": None,
                                    "hop": 0, "created_at": 1700002000 + seq,
                                    "deliveries": []})
                            room3["last_seq"] = 1070
                            expect(page.locator(".room-message").last).to_contain_text(
                                "burst 1070", timeout=9000)
                            rendered = page.locator(".room-message").count()
                            assert rendered <= 500, rendered
                            nodes = page.evaluate(
                                "document.querySelectorAll('#room-messages *').length")
                            assert nodes <= 12000, nodes
                        page.locator("#room-chat-close").click()
                        # Agent-created room: human issues creator grant.
                        sidebar.locator('.room-row[data-room="r4"]').click()
                        page.locator("#room-members-toggle").click()
                        creator_grant = page.locator(
                            f'.room-member[data-ref="{pane["id"]}"] '
                            '.room-member-access')
                        expect(creator_grant).to_be_visible()
                        creator_grant.click()
                        expect(page.locator("#room-grant-ops")).to_be_visible()
                        page.locator(
                            '#room-grant-ops-list input[data-op="create_harness"]'
                        ).check()
                        page.locator("#room-grant-issue").click()
                        expect(page.locator("#room-access-status")).to_contain_text("已授权")
                        page.locator("#room-chat-close").click()
                        sidebar.locator('.room-row[data-room="r1"]').click()
                        page.locator("#room-settings-toggle").click()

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
