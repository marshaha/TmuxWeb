"""iOS collaboration panel parity with Web agents-panel.js.

Web (0.231) docks 往来记录 (history, default) / 协作对象
(relations) / 操作 (events), polls every 4s only while open,
shows route + status/progress + absolute clock in history, and
offers 打开对方 Chat. iOS must keep the same surfaces wired:
segment labels, API params, polling, top-bar invoke entry.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENTS = (ROOT / "clients/ios/TmuxWeb/Views/AgentsView.swift").read_text()
LOGIC = (ROOT / "clients/ios/TmuxWeb/AgentsLogic.swift").read_text()
RELAY = (ROOT / "clients/ios/TmuxWeb/APIClient+Relay.swift").read_text()
CASES = (ROOT / "clients/ios/Tests/main.swift").read_text()
ROOTVIEW = (ROOT / "clients/ios/TmuxWeb/Views/RootView.swift").read_text()
SETTINGS = (ROOT / "clients/ios/TmuxWeb/Views/SettingsView.swift").read_text()
WEB = (ROOT / "web/index.html").read_text()


class AgentsPanelContractTest(unittest.TestCase):
    def test_web_tabs_exist_as_reference(self):
        for label in ("往来记录", "协作对象", "操作"):
            assert label in WEB


    def test_ios_segments_match_web_and_history_is_default(self):
        for label in ('case history = "往来记录"',
                      'case calls = "协作对象"',
                      'case events = "操作"'):
            assert label in AGENTS
        assert "@State private var segment: Segment = .history" in AGENTS


    def test_ios_api_params_match_web(self):
        # history: limit=60, no relations; partners: limit=40 relations=true
        assert "pane: paneId, limit: 60, relations: false" in AGENTS
        assert "pane: paneId, limit: 40, relations: true" in AGENTS
        assert "agentEvents(pane: paneId, limit: 60)" in AGENTS


    def test_ios_polls_4s_only_while_open_with_unchanged_guard(self):
        assert "Task.sleep(for: .seconds(4))" in AGENTS
        # polling identity = profile + pane + segment
        assert '.task(id: scopeKey + "|" + segment.rawValue)' in AGENTS
        assert "if items != history" in AGENTS
        assert "if items != calls" in AGENTS
        assert "if items != events" in AGENTS
        # running durations must not defeat the history guard
        assert "items[index].duration = nil" in AGENTS


    def test_ios_open_peer_and_top_bar_invoke(self):
        assert "打开对方 Chat" in AGENTS
        assert "打开父会话" in AGENTS and "打开子会话" in AGENTS
        assert "onOpenPane" in AGENTS
        # top-bar one-tap entry in both immersive and regular chrome
        assert ROOTVIEW.count("agentsButton") >= 3
        assert 'accessibilityLabel("协作记录")' in ROOTVIEW
        assert "panes: detailPanes + [currentPane]" in ROOTVIEW
        assert "switchTo(pane, forceChat: true)" in ROOTVIEW


    def test_ios_status_and_clock_match_web(self):
        for word in ("已提交", "仅粘贴", "回车未确认", "对方已开始",
                     "等待人工确认", "在等回复", "已回复"):
            assert word in AGENTS
        assert '"MM-dd HH:mm:ss"' in AGENTS
        assert "协作记录" in SETTINGS


    def test_global_has_no_duplicate_partners_tab(self):
        assert "paneId == nil ? [.history, .events]" in AGENTS


    def test_no_overlap_and_foreground_only_polling(self):
        assert "AgentsPanelLogic.Gate()" in AGENTS
        assert "sceneActive" in AGENTS


    def test_writes_gated_by_identity_generation_and_scene(self):
        # #413: check cancellation AND identity/generation
        # AND active scene before every success/error write;
        # the old OR guard and write-before-check are gone.
        assert "ticket == generation ||" not in AGENTS
        assert AGENTS.count("guard mayWrite() else { return }") >= 4
        assert "gate.mayWrite(ticket, cancelled: Task.isCancelled" in AGENTS
        assert "sceneActive: sceneActive" in AGENTS
        assert "current: currentIdentity" in AGENTS
        # detail tasks cancelled/invalidated on scope change
        assert "cancelDetailTasks()" in AGENTS
        assert "gate.invalidate()" in AGENTS
        # running detail refetches when the result arrives
        assert "refreshExpandedDetails(from: items)" in AGENTS
        assert "detailNeedsRefetch" in LOGIC
        # empty error must not hide a valid event result
        assert "eventResultText" in AGENTS and "eventResultText" in LOGIC


    def test_safe_numbers_never_trap(self):
        # {"n":1e30} crashed via Int(value); exact Int64/
        # UInt64 first, safe Double fallback, duration too.
        assert "Int(value)" not in RELAY and "Int(value)" not in LOGIC
        assert "Int(duration" not in AGENTS
        assert "decode(Int64.self)" in LOGIC
        assert "decode(UInt64.self)" in LOGIC
        assert "Int64(exactly:" in LOGIC
        assert "durationText(call.duration)" in AGENTS
        assert "agents: 1e30 formats without trapping" in CASES
        assert "agents gate: A->B->A fetches fresh" in CASES


    def test_host_prefix_and_global_route(self):
        # old#32 must not collapse to #32; global history
        # shows actual parent -> child, never 当前会话.
        assert "pane.prefix" in AGENTS
        assert "当前会话" not in AGENTS
        assert "parentLabel" in AGENTS and "childLabel" in AGENTS
        assert "normalizedRef" in LOGIC
        assert "agents: host prefix preserved old#32" in CASES
        assert "agents: global history shows parent -> child" in CASES


    def test_open_peer_chat_forces_chat_mode(self):
        # 打开对方 Chat lands in Chat even if the peer's
        # saved mode is Terminal, without rewriting it.
        assert "switchTo(pane, forceChat: true)" in ROOTVIEW
        assert "func switchTo(_ pane: Pane, forceChat: Bool = false)" in ROOTVIEW
        assert "tab = forceChat ? .chat : Self.defaultTab(for: pane)" in ROOTVIEW


    def test_swift_cases_wired_into_harness(self):
        for path in ("tests/test_ios_focus_logic.py",
                     "tests/test_ios_debug_server.py",
                     ".github/workflows/ios.yml"):
            assert "AgentsLogic.swift" in (ROOT / path).read_text(), path


    def test_inline_expand_and_event_detail(self):
        assert "expandedCalls" in AGENTS and "agentCall(id:" in AGENTS
        assert "expandedEvents" in AGENTS and "agentEvent(id:" in AGENTS


if __name__ == "__main__":
    unittest.main()
