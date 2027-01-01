"""Fixtures use an explicit foreground, physical viewport and controllable terminal responses."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import secrets
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import federation
import terminal_selection as nav
from tests.test_cursor_notice import ROWS
from tests.test_federation import federation_app, make_client, memory_stores
from tests.test_tmux_web import FakeTmux

ACCENT = "\x1b[96m"
DIM = "\x1b[37m"
BLUE = "\x1b[34m"
RESET = "\x1b[0m"
GUIDE = "↑↓ navigate · Enter select"


def viewport(rows, *, y=1, x=0, cursor=1, foreground="kimi-code", mode=0, width=95):
    meta = f"%4 123 {width} {len(rows)} {x} {y} {cursor} {mode} {foreground} 61923"
    return "\n".join([meta, *rows, meta, ""])


def question(selected=0, checked=None, title="Which color?", labels=("Blue", "Green", "Orange", "Other")):
    rows = [" ──────────", " \x1b[1m\x1b[96m question" + RESET, "", "  \x1b[106m Colors " + RESET + "   Submit",
            "", " " + ACCENT + " ? " + title + RESET, ""]
    for i,label in enumerate(labels):
        if checked is None:
            marker = "  → " if i == selected else "    "
            value = f"{marker}[{i+1}] {label}"
            style = ACCENT if i == selected else DIM
        else:
            value = "  [" + ("✓" if checked[i] else " ") + "] " + label
            style = (("\x1b[1m" if i == selected else "") + BLUE if checked[i]
                     else ACCENT if i == selected else DIM)
        rows.append(" " + style + value + RESET)
        if label != "Other":
            rows.append("         description " + label)
    action = "toggle" if checked is not None else "choose"
    rows += ["", f"   ↑↓ select  1-{len(labels)} / ↵ {action}  ←/→/tab switch  esc cancel", " ──────────",
             " fixture  ~   status", " context: 1% (1/100)"]
    return viewport(rows, y=len(rows)-1, x=94, cursor=0)


class MenuBackend(FakeTmux):
    def __init__(self, multi=False):
        super().__init__()
        self.pid = str(10000 + secrets.randbelow(2**30))
        self.panes[0].update(command="kimi-code", provider="kimi", pane_pid=self.pid)
        self.selected = 0
        self.checks = [False] * 4 if multi else None
        self.frames = 0
        self.position_keys = []
        self.live = True
        self.capture_ansi = self.capture

    def cursor_frame(self, target):
        assert target == "%4"
        self.frames += 1
        return question(self.selected, self.checks).replace("%4 123 ", "%4 "+self.pid+" ") if self.live else ""

    def capture(self, *args, **kwargs):
        return "\n".join(self.cursor_frame("%4").splitlines()[1:-1])

    def position_key(self, menu, key):
        assert menu.selected == self.selected
        self.position_keys.append(key)
        if key == "Down":
            self.selected += 1
        elif key == "Up":
            self.selected -= 1
        elif key == "Space":
            self.checks[self.selected] = not self.checks[self.selected]
        elif key == ("Tab" if self.checks is not None else "Enter"):
            nav.guarded_key_args(menu, key)
            self.live = False
        else:
            raise AssertionError(key)
        return True

    def read(self):
        return nav.inspect(self.cursor_frame("%4"), "%4", self.pid, "kimi")


class CommandBackend(MenuBackend):
    def __init__(self):
        super().__init__()
        self.panes[0].update(command="codex", provider="codex")
        self.capture_ansi = super().capture
        self.command = "printf fixture"
        self.stuck = False

    def capture(self, *args, **kwargs):
        return nav.SGR.sub("", super().capture(*args, **kwargs))

    def cursor_frame(self, target):
        assert target == "%4"
        rows = [" \x1b[1mWould you like to run the following command?\x1b[0m",
                "  $ " + self.command]
        choices = ["Yes, proceed (y)", "Yes, and don't ask again for commands that start with `printf` (p)",
                   "No, and tell Codex what to do differently (esc)"]
        for index, label in enumerate(choices):
            rows.append(("› " if self.selected == index else "  ") + str(index+1) + ". " + label)
        rows.append("  \x1b[2mPress enter to confirm or esc to cancel")
        if not self.live:
            rows = ["› Ask Codex"] + [""]*(len(rows)-1)
        return viewport(rows, cursor=0, foreground="codex").replace("%4 123 ", "%4 "+self.pid+" ")

    def position_key(self, menu, key):
        nav.guarded_key_args(menu, key)
        if key == "Enter":
            self.position_keys.append(key)
            self.live = self.stuck
            return True
        return super().position_key(menu, key)


class CommandTests(unittest.TestCase):
    def setUp(self):
        stamp = patch.object(nav.runtime_identity, "foreground_stamp", return_value="fixture/1")
        stamp.start()
        self.addCleanup(stamp.stop)
        self.backend = CommandBackend()
        store, self.grants = memory_stores()
        self.client = TestClient(federation_app(self.backend, store, self.grants))
        self.client.post("/login", data={"password":"unit-test-admin-password"})
        self.base = "/api/panes/%254"

    def payload(self, target):
        data = self.client.get(self.base+"/tail?color=1").json()
        card = data["codex_position_approval"]
        self.assertFalse(card.get("verified"))
        self.assertFalse(card["read_only"])
        self.assertEqual(card["position"]["command_revision"], card["screen_revision"])
        self.assertEqual(card["options"][1]["description"], "printf")
        p = card["position"]
        return {"state":p["state"], "snapshot":p["snapshot"], "confirm_cache":True, "target":target}

    def test_no_hook_prefix_moves_only_after_confirm_and_refuses_replay(self):
        body = self.payload(1)
        manual = self.client.get(self.base+"/prompt?inspect=true&fresh=true").json()["prompt"]
        self.assertEqual(manual["position"]["state"], body["state"])
        self.assertEqual(self.backend.position_keys, [])
        response = self.client.post(self.base+"/position", json=body)
        self.assertTrue(response.json().get("confirmed"), response.text)
        self.assertEqual(self.client.post(self.base+"/position", json=body).status_code, 409)
        self.assertEqual(self.backend.position_keys, ["Down","Enter"])

    def test_native_request_only_offers_prefix_for_the_same_command(self):
        data = self.client.get(self.base+"/tail?color=1").json()["codex_position_approval"]
        for screen in ("unrelated", data["screen_revision"]):
            form = {"approval_type":"command", "screen_revision":screen, "revision":"native"}
            with patch("codex_forms.on_host", return_value={"status":"open","form":form}):
                # Native writes invalidate the read cache. The stub never sends a key.
                self.client.post(self.base+"/native-form",json={"revision":"0"*64,"answers":{"decision":{"indices":[0]}}})
                result = self.client.get(self.base+"/native-form").json()["form"]
            if screen == "unrelated":
                self.assertNotIn("prefix_choice", result)
            else:
                self.assertEqual(result["prefix_choice"]["prefix"],"printf")
                self.assertEqual(result["prefix_choice"]["position"]["state"], data["position"]["state"])
        self.assertEqual(self.backend.position_keys, [])

    def test_changed_command_selection_or_foreground_does_not_receive_keys(self):
        body = self.payload(0)
        path = self.base+"/position"
        self.backend.command = "printf other"
        self.assertEqual(self.client.post(path,json=body).status_code,409)
        self.backend.command = "printf fixture"
        self.backend.selected = 1
        self.assertEqual(self.client.post(path,json=body).status_code,409)
        self.backend.selected = 0
        with patch.object(nav.runtime_identity, "foreground_stamp", return_value="fixture/2"):
            self.assertEqual(self.client.post(path,json=body).status_code,409)
        self.assertEqual(self.backend.position_keys, [])

    def test_no_retry_when_approval_stays_open(self):
        body = self.payload(0)
        self.backend.stuck = True
        for _ in range(2):
            self.assertEqual(self.client.post(self.base+"/position", json=body).status_code,409)
        self.assertEqual(self.backend.position_keys, ["Enter"])

    def test_federated_command_keeps_input_scope_and_can_decline(self):
        self.client.post("/api/fed/policy",json={"input":True})
        def headers(scopes):
            token = self.grants.issue("parent", scopes, ["%4"], 600)["token"]
            return {"Authorization":"Bearer "+token}
        view, write = headers(["view"]), headers(["view","input"])
        base = "/api/fed/panes/%254"
        data = self.client.get(base+"/cursor-menu",headers=write).json()["menu"]["navigation"]
        body = {"state":data["state"], "snapshot":data["snapshot"], "target":2, "confirm_cache":True}
        self.assertEqual(self.client.post(base+"/position",json=body,headers=view).status_code,403)
        self.assertEqual(self.backend.position_keys, [])
        parent, nodes, _ = make_client()
        parent.post("/login",data={"password":"unit-test-admin-password"})
        nodes.add("child","child","http://fixture.invalid","",write["Authorization"].split()[1])
        pane = nodes.listing()[0]["id"] + "~%254"
        writes = []
        def get(peer, path, timeout=None):
            return self.client.get(path, headers=write).json()
        def call(peer, method, path, data, head, **kwargs):
            self.assertTrue(kwargs["once"])
            writes.append(path)
            return self.client.request(method,path,headers=write,json=json.loads(data)).json()
        with patch.object(federation.FedClient,"_get",get), patch.object(federation.FedClient,"_call",call):
            tail = parent.get(f"/api/panes/{pane}/tail?color=1").json()
            ticket = tail["codex_position_approval"]["position"]
            body.update(snapshot=ticket["snapshot"], state=ticket["state"])
            reply = parent.post(f"/api/panes/{pane}/position",json=body)
            self.assertTrue(reply.json().get("confirmed"),reply.text)
        self.assertEqual(writes,[base+"/position"])
        self.assertEqual(self.backend.position_keys, ["Down", "Down", "Enter"])


class RecognitionTests(unittest.TestCase):
    def test_foreground_gate_skips_unrelated_parsers_and_preserves_questions(self):
        with patch.object(nav.kimi_screen, "possible", wraps=nav.kimi_screen.possible) as detect:
            self.assertFalse(nav.possible("ordinary output", "codex"))
            self.assertTrue(nav.possible("tab to add notes … esc to interrupt", "codex"))
            self.assertTrue(nav.possible("↑/↓ select · Enter confirm ╚", "hermes"))
            detect.assert_not_called()
            self.assertTrue(nav.possible("Cache expired Compact and continue Continue as-is"))
            detect.assert_called_once()

    def test_kimi_question_and_multi_preserve_identity_and_confirmed_checks(self):
        for checks in (None, [False, True, False, False]):
            for i in range(4):
                menu = nav.inspect(question(i, checks), "%4", "123", "kimi")
                self.assertEqual(menu.selected, i)
                self.assertEqual(menu.checked, checks)
                self.assertEqual(menu.labels, ["Blue", "Green", "Orange", "Other"])
                self.assertEqual(menu.locked, [3])
                if i:
                    self.assertEqual(previous.identity, menu.identity)
                    self.assertNotEqual(previous.snapshot, menu.snapshot)
                previous = menu

    def test_hidden_cursor_requires_active_complete_question(self):
        original = question()
        for wrong in (original.replace("kimi-code", "bash"), original.replace("0 0 kimi-code", "0 1 kimi-code"),
                      original.replace("esc cancel", "esc continue"), original.replace(" 1-4 ", " 1-2 "),
                      original.replace(" question", " stdout"), original.replace("   Submit", "   Draft"),
                      original.replace("[2] Green", "[1] Green"), original.replace("context:", "$ "),
                      original.replace("→ [1]", "  [1]"), original.replace("[3] Orange", "[3] Green"),
                      original.replace("[4] Other", "[4] Other: typing"), original.replace("│", "│") + "old",
                      original.replace("description Green", "\x1b]52;bogus")):
            with self.subTest(frame=wrong):
                self.assertIsNone(nav.inspect(wrong, "%4", "123", "kimi"))
        for foreign in (("%5", "123", "kimi"), ("%4", "124", "kimi"), ("%4", "123", "claude")):
            self.assertIsNone(nav.inspect(original, *foreign))

    def test_broadcast_input_and_duplicate_historical_anchor_are_passive(self):
        sample = question()
        blocked = nav.inspect(sample.replace("0 0 kimi-code", "0 2 kimi-code"), "%4", "123", "kimi")
        self.assertEqual(blocked.labels[1], "Green")
        self.assertNotIn("navigation", blocked.evidence())
        with self.assertRaises(nav.Changed):
            nav.guarded_key_args(blocked, "Down")
        rows = sample.splitlines()[1:-1]
        rows = [rows[5], *rows]  # a previous copy of the active question
        duplicated = nav.inspect(viewport(rows, foreground="kimi-code", y=len(rows)-1, cursor=0), "%4", "123", "kimi")
        self.assertIn("重复菜单", nav.from_evidence(duplicated.evidence(), True)["navigation_note"])
        self.assertFalse(duplicated.guardable)
        self.assertNotIn("navigation", duplicated.evidence())

    def test_generic_caret_and_documented_checklist(self):
        for provider, foreground in (("hermes","hermes"), ("codex","codex"), ("gemini","gemini"),
                                     ("claude","claude"), ("opencode","opencode")):
            menu = nav.inspect(viewport(ROWS, foreground=foreground), "%4", "123", provider)
            self.assertEqual(menu.labels, ["Local", "Remote"])
            self.assertIsNone(menu.checked)
        rows = [ROWS[0], "❯ [ ] One", "  [x] Two", "↑↓ navigate · Space toggle · Enter submit", *ROWS[4:]]
        menu = nav.inspect(viewport(rows), "%4", "123", "kimi")
        self.assertEqual(menu.checked, [False, True])
        self.assertIsNone(nav.inspect(viewport(rows, y=5), "%4", "123", "kimi"))
        rows[3] = GUIDE
        self.assertIsNone(nav.inspect(viewport(rows), "%4", "123", "kimi"))

    def test_permission_and_unknown_editor_are_not_generic_writable_menus(self):
        self.assertIsNone(nav.inspect(viewport(["$ echo fixture", "› 1. Yes", "  2. No",
                                "Press enter to confirm or esc to cancel"]), "%4", "123", "codex"))
        self.assertFalse(nav.possible(None))
        self.assertFalse(nav.possible("Normal shell output\n$"))
        self.assertFalse(nav.possible("2 jobs\n↑↓ choose"))
        self.assertTrue(nav.possible(question()))

    def test_wire_data_allows_verified_navigation_but_not_arbitrary_keys(self):
        card = MenuBackend().read().evidence()
        self.assertNotIn("navigation", nav.from_evidence(card, False))
        card["navigation"].update(key="Enter", verified=True)
        display = nav.from_evidence(card, True)
        self.assertFalse(display["read_only"])
        self.assertTrue(display["navigation"]["confirm_cache"])
        self.assertNotIn("key", display["navigation"])
        self.assertNotIn("verified", display)
        for broken in ({"identity":"1"}, {"snapshot":True}, {"locked":[True]}, {"checked":[1]*4}):
            self.assertNotIn("navigation", nav.from_evidence(dict(card, navigation=card["navigation"] | broken), True))


class MoveTests(unittest.TestCase):
    def test_target_and_idempotent_goal(self):
        sim = MenuBackend()
        before = sim.read()
        after, n = nav.reconcile(sim.read, sim.position_key, before.snapshot, 2, None)
        self.assertEqual((n, after.selected, sim.position_keys), (2, 2, ["Down", "Down"]))
        self.assertEqual(nav.reconcile(sim.read, sim.position_key, after.snapshot, 2, None)[1], 0)
        with self.assertRaises(nav.Changed):
            nav.reconcile(sim.read, sim.position_key, before.snapshot, 2, None)
        self.assertEqual(sim.position_keys, ["Down", "Down"])

    def test_multi_only_changes_explicit_differences(self):
        sim = MenuBackend(True)
        sim.checks[1] = True
        after, n = nav.reconcile(sim.read, sim.position_key, sim.read().snapshot, None, [True, False, True, False])
        self.assertEqual(after.checked, [True, False, True, False])
        self.assertEqual(sim.position_keys, ["Space","Down","Space","Down","Space"])
        self.assertEqual(n, len(sim.position_keys))
        with self.assertRaises(ValueError):
            nav.reconcile(sim.read, sim.position_key, after.snapshot, None, [True]*4)
        self.assertEqual(len(sim.position_keys), n)

    def test_interruption_and_wrong_step_stop_after_one_key(self):
        for behavior in ("close", "jump", "reject", "no redraw", "changed checks"):
            sim = MenuBackend(True)
            def send(menu, key):
                sim.position_keys.append(key)
                if behavior == "close":
                    sim.live = False
                if behavior == "jump":
                    sim.selected = 2
                if behavior == "changed checks":
                    sim.checks[3] = True
                return behavior != "reject"
            with self.subTest(case=behavior), self.assertRaises(nav.Changed):
                nav.reconcile(sim.read, send, sim.read().snapshot, None, [False, False, True, False], budget=.09)
            self.assertEqual(sim.position_keys, ["Down"])

    def test_worker_lock_and_expiring_pane_scoped_ticket(self):
        sim = MenuBackend()
        entered, finish = threading.Event(), threading.Event()
        def read():
            entered.set()
            self.assertTrue(finish.wait(3))
            return sim.read()
        args = ("%4", read, sim.position_key, sim.read().snapshot, 1, None)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(nav.locked_reconcile, *args)
            try:
                self.assertTrue(entered.wait(2))
                with self.assertRaises(nav.Changed):
                    nav.locked_reconcile(*args)
            finally:
                finish.set()
            self.assertEqual(first.result()[1], 1)
        token = nav.ticket(b"secret", "%4", "state", 12)
        with patch.object(nav.time, "time", return_value=135):
            self.assertTrue(nav.accepts(b"secret", "%4", "state", token))
            self.assertFalse(nav.accepts(b"secret", "%5", "state", token))
        with patch.object(nav.time, "time", return_value=140):
            self.assertFalse(nav.accepts(b"secret", "%4", "state", token))


class EndpointTests(unittest.TestCase):
    def setUp(self):
        stamp = patch.object(nav.runtime_identity, "foreground_stamp", return_value="fixture/1")
        stamp.start()
        self.addCleanup(stamp.stop)
        self.backend = MenuBackend()
        store, self.grants = memory_stores()
        self.child = TestClient(federation_app(self.backend, store, self.grants))
        self.child.post("/login", data={"password":"unit-test-admin-password"})

    def test_owner_apply_replay_and_invalid_payloads(self):
        tail = self.child.get("/api/panes/%254/tail?color=1").json()
        menu = tail["cursor_menu_notice"]
        self.assertEqual(self.backend.position_keys, [])
        url = "/api/panes/%254/position"
        payload = {"state":menu["navigation"]["state"], "snapshot":menu["navigation"]["snapshot"], "target":2}
        self.assertEqual(self.child.post(url,json=payload).json()["notice"]["selected"], 2)
        self.assertEqual(self.child.post(url,json=payload).status_code, 409)
        for invalid in ({"request_id":"bad"}, {"target":None}, {"checked":[True,False]}, {"target":False}, {"target":20}, {"key":"Enter"}, {"checked":[0,1]}):
            self.assertEqual(self.child.post(url,json=payload | invalid).status_code, 422)
        self.assertEqual(self.backend.position_keys, ["Down","Down"])

    def test_read_only_grant_preserves_checkmarks_without_write_credentials(self):
        self.backend.checks = [True, False, True, False]
        token = self.grants.issue("reader", ["view"], ["%4"], 600)["token"]
        resp = self.child.get("/api/fed/panes/%254/cursor-menu", headers={"Authorization":"Bearer "+token})
        self.assertEqual(resp.headers["cache-control"], "private, no-store")
        raw = resp.json()["menu"]
        self.assertNotIn("navigation", raw)
        notice = nav.from_evidence(raw, False)
        self.assertEqual(notice["checked"], self.backend.checks)
        self.assertIn("description Blue", notice["descriptions"])
        self.assertTrue(notice["read_only"])

    def test_foreground_identity_becoming_unavailable_revokes_existing_menu(self):
        base = "/api/panes/%254"
        nav_state = self.child.get(base+"/tail?color=1").json()["cursor_menu_notice"]["navigation"]
        with patch.object(nav.runtime_identity, "foreground_stamp", return_value=""):
            result = self.child.post(base+"/position", json={"state":nav_state["state"], "snapshot":nav_state["snapshot"], "target":1})
            self.assertEqual(result.status_code, 409)
            notice = self.child.get(base+"/tail?color=1").json()["cursor_menu_notice"]
            self.assertIn("前台进程", notice["navigation_note"])
            self.assertNotIn("navigation", notice)
        self.assertEqual(self.backend.position_keys, [])

    def test_child_reuses_observed_frame_and_rechecks_input_policy_for_each_viewer(self):
        self.child.post("/api/fed/policy", json={"input":True})
        token = self.grants.issue("parent", ["view", "input"], ["%4"], 600)["token"]
        headers = {"Authorization":"Bearer "+token}
        path = "/api/fed/panes/%254/cursor-menu?observed=" + "a"*32
        before = self.backend.frames
        for _ in range(4):
            self.assertIn("navigation", self.child.get(path, headers=headers).json()["menu"])
        self.assertEqual(self.backend.frames, before+1)
        self.child.post("/api/fed/policy", json={"input":False})
        self.assertNotIn("navigation", self.child.get(path, headers=headers).json()["menu"])
        self.assertEqual(self.backend.position_keys, [])

    def test_federation_owner_input_scope_and_one_write(self):
        self.child.post("/api/fed/policy",json={"input":True})
        token = self.grants.issue("parent", ["view","input"], ["%4"], 600)["token"]
        view = self.grants.issue("reader", ["view"], ["%4"], 600)["token"]
        def headers(value):
            return {"Authorization":"Bearer " + value}
        prefix = "/api/fed/panes/%254"
        read_only = self.child.get(prefix+"/cursor-menu", headers=headers(view)).json()["menu"]
        self.assertNotIn("navigation", read_only)
        owner = self.child.get(prefix+"/cursor-menu", headers=headers(token)).json()["menu"]
        payload = {"state":owner["navigation"]["state"], "snapshot":owner["navigation"]["snapshot"], "target":2}
        self.assertEqual(self.child.post(prefix+"/position",headers=headers(view),json=payload).status_code, 403)
        self.assertEqual(self.child.post(prefix.replace("254","255")+"/position",headers=headers(token),json=payload).status_code, 403)
        parent, nodes, _ = make_client()
        parent.post("/login",data={"password":"unit-test-admin-password"})
        nodes.add("child", "child", "http://fixture.invalid", "", token)
        node = nodes.listing()[0]["id"]
        writes = []
        def get(peer, path, timeout=None):
            return self.child.get(path,headers=headers(peer.token)).json()
        def call(peer, method, path, data, head, **kw):
            self.assertTrue(kw["once"])
            writes.append(path)
            return self.child.request(method,path,headers=headers(peer.token),json=json.loads(data)).json()
        with patch.object(federation.FedClient, "_get", get), patch.object(federation.FedClient, "_call", call):
            tail = parent.get(f"/api/panes/{node}~%254/tail?color=1").json()
            payload["snapshot"] = tail["cursor_menu_notice"]["navigation"]["snapshot"]
            reply = parent.post(f"/api/panes/{node}~%254/position", json=payload)
            self.assertEqual(reply.json()["notice"]["selected"], 2)
        self.assertEqual(writes,[prefix+"/position"])
        self.assertEqual(self.backend.position_keys, ["Down","Down"])
        self.child.post("/api/fed/policy",json={"input":False})
        self.assertEqual(self.child.post(prefix+"/position",headers=headers(token),json=payload).status_code, 403)
