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
        assert ".task(id: segment)" in AGENTS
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
        assert "switchTo(pane)" in ROOTVIEW


    def test_ios_status_and_clock_match_web(self):
        for word in ("已提交", "仅粘贴", "回车未确认", "对方已开始",
                     "等待人工确认", "在等回复", "已回复"):
            assert word in AGENTS
        assert '"MM-dd HH:mm:ss"' in AGENTS
        assert "协作记录" in SETTINGS


    def test_global_has_no_duplicate_partners_tab(self):
        assert "paneId == nil ? [.history, .events]" in AGENTS


    def test_no_overlap_and_foreground_only_polling(self):
        assert "inFlight" in AGENTS
        assert "scenePhase == .active" in AGENTS


    def test_inline_expand_and_event_detail(self):
        assert "expandedCalls" in AGENTS and "agentCall(id:" in AGENTS
        assert "expandedEvents" in AGENTS and "agentEvent(id:" in AGENTS


if __name__ == "__main__":
    unittest.main()
