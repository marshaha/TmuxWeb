"""Regression gate for the iOS focus/cover/scene state
machine (keyboard white-screen bugs 0.142/0.143).

The logic lives in clients/ios/TmuxWeb/FocusLogic.swift
(pure, no UIKit/SwiftUI) with standalone cases in
clients/ios/Tests/main.swift. Where a Swift toolchain
exists (macOS CI, #614) the cases execute; elsewhere this
test still fails if the logic file, its cases, or the
view wiring disappear, so the coverage cannot silently
rot away on Linux-only regression runs.
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGIC = ROOT / "clients/ios/TmuxWeb/FocusLogic.swift"
CASES = ROOT / "clients/ios/Tests/main.swift"


class FocusLogicTest(unittest.TestCase):
    def test_logic_is_pure_and_wired(self):
        self.assertTrue(LOGIC.exists(), "FocusLogic.swift missing")
        src = LOGIC.read_text()
        self.assertNotIn("import UIKit", src)
        self.assertNotIn("import SwiftUI", src)
        for name in ("FocusCoverState", "LogLogic", "CanvasLogic"):
            self.assertIn(name, src)
        chat = (ROOT / "clients/ios/TmuxWeb/Views/ChatView.swift").read_text()
        dsh = (ROOT / "clients/ios/TmuxWeb/Views/DSHChatView.swift").read_text()
        root = (ROOT / "clients/ios/TmuxWeb/Views/RootView.swift").read_text()
        applog = (ROOT / "clients/ios/TmuxWeb/AppLog.swift").read_text()
        self.assertIn("FocusCoverState", chat)
        self.assertIn("FocusCoverState", dsh)
        self.assertIn("CanvasLogic", root)
        self.assertIn("LogLogic", applog)

    def test_muse_widgets_render_on_both_surfaces(self):
        # 0.177: option widgets/approvals existed only in pane
        # Chat; Muse account sessions render in DSHChatView and
        # showed no buttons at all on device.
        dsh = (ROOT / "clients/ios/TmuxWeb/Views/DSHChatView.swift").read_text()
        chat = (ROOT / "clients/ios/TmuxWeb/Views/ChatView.swift").read_text()
        shared = (ROOT / "clients/ios/TmuxWeb/Views/ChatSharedUI.swift").read_text()
        model = (ROOT / "clients/ios/TmuxWeb/APIClient+DSH.swift").read_text()
        self.assertIn("struct MuseWidgetsView", shared)
        self.assertIn("struct MuseApprovalsBar", shared)
        self.assertIn("MuseWidgetsView(", dsh)
        self.assertIn("MuseApprovalsBar(", dsh)
        self.assertIn("MuseWidgetsView(", chat)
        self.assertIn("var widgets: [MuseWidget]?", model)

    def test_muse_widget_tap_optimistic_both_surfaces(self):
        # 0.178: tap flips chosen synchronously and both
        # surfaces add the user bubble + 生成中 override in
        # the same frame; failure rolls all three back.
        dsh = (ROOT / "clients/ios/TmuxWeb/Views/DSHChatView.swift").read_text()
        chat = (ROOT / "clients/ios/TmuxWeb/Views/ChatView.swift").read_text()
        shared = (ROOT / "clients/ios/TmuxWeb/Views/ChatSharedUI.swift").read_text()
        # Shared: chosen set before the network leg, rolled
        # back on failure, parent notified with the token.
        self.assertIn("chosen[widget.widgetId] = index", shared)
        self.assertIn("chosen[widget.widgetId] = nil", shared)
        self.assertIn("onOptimisticTap?", shared)
        self.assertIn("onOptimisticFailure?", shared)
        # Both surfaces wire tap + failure (bubble/status
        # rollback) into the shared view.
        for src in (dsh, chat):
            self.assertIn("onWidgetTap:", src)
            self.assertIn("onWidgetFailure:", src)
            self.assertIn("widgetGenerating", src)
            self.assertIn("生成中…", src)

    def test_canvas_geometry_keyboard_independent(self):
        # 0.180 root fix (log 20261227-175337-6091fa): the
        # spliced canvas is a full-screen shell; its height
        # must be window geometry, never keyboard-reduced.
        # A stuck keyboard inset after backgrounding left
        # sidebar/chat in the top ~60% with blank below.
        # Keyboard is an overlay on the chat surface only:
        # canvas ignores its safe area, chat lifts by the
        # measured overlap, stale lift clears on scene-active.
        root = (ROOT / "clients/ios/TmuxWeb/Views/RootView.swift").read_text()
        self.assertIn(".ignoresSafeArea(.keyboard, edges: .bottom)", root)
        self.assertIn("CanvasLogic.keyboardOverlap", root)
        self.assertIn("keyboardWillChangeFrameNotification", root)
        self.assertIn("scene-active clear keyboard-overlap", root)
        cases = CASES.read_text()
        self.assertIn("kb hidden no overlap", cases)
        self.assertIn("kb up overlap", cases)

    def test_cases_cover_shipped_bugs(self):
        self.assertTrue(CASES.exists(), "Tests/main.swift missing")
        cases = CASES.read_text()
        for marker in ("flap:", "cover:", "entry:", "refocus:",
                       "restore:", "log:", "canvas:"):
            self.assertIn(marker, cases)

    def test_swift_cases_pass(self):
        swiftc = shutil.which("swiftc")
        if not swiftc:
            self.skipTest("no swift toolchain on this host; "
                          "macOS CI / #614 executes the cases")
        # swiftc, not the swift interpreter: the cases
        # span FocusLogic + DebugLogic + main.swift.
        proc = subprocess.run(
            [swiftc, str(LOGIC),
             str(ROOT / "clients/ios/TmuxWeb/DebugLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/InterfaceDefaults.swift"),
             str(ROOT / "clients/ios/TmuxWeb/WidgetLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/Keychain.swift"),
             str(ROOT / "clients/ios/TmuxWeb/AccountProfiles.swift"),
             str(ROOT / "clients/ios/TmuxWeb/SplashQuoteLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/WorkspaceTabsLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/RoomLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/SlackLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/RelayTimelineLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/TailSwitchLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/AgentsLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/ShareGuestLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/TranscriptCacheLogic.swift"),
             str(ROOT / "clients/ios/TmuxWeb/HarnessRestartLogic.swift"),
             str(CASES), "-o", "/tmp/focus_test"],
            capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0,
                         proc.stdout + proc.stderr)
        proc = subprocess.run(
            ["/tmp/focus_test"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ALL PASS", proc.stdout)


class MultiAccountTest(unittest.TestCase):
    def test_accounts_wired_both_surfaces(self):
        # Multi-account login/switch: shared AccountsSection on
        # setup + settings, credentials Keychain-by-profile-id.
        root = (ROOT / "clients/ios/TmuxWeb/Views/RootView.swift").read_text()
        settings = (ROOT / "clients/ios/TmuxWeb/Views/SettingsView.swift").read_text()
        accounts = (ROOT / "clients/ios/TmuxWeb/Views/AccountsView.swift").read_text()
        profiles = (ROOT / "clients/ios/TmuxWeb/AccountProfiles.swift").read_text()
        app = (ROOT / "clients/ios/TmuxWeb/App.swift").read_text()
        cases = CASES.read_text()
        self.assertIn("AccountsSection()", root)
        self.assertIn("AccountsSection()", settings)
        self.assertIn("AccountFormView()", root)
        self.assertIn("func switchTo", app)
        self.assertIn("func removeProfile", app)
        self.assertIn("loadLegacy", profiles)  # migration kept
        self.assertIn('"profile:\\(profileId)"', profiles)
        self.assertNotIn("credential", profiles.split("struct AccountProfile")[1].split("}")[0])
        self.assertIn("accounts: switch bumps to front", cases)
        self.assertIn("添加账号", accounts)


    def test_switch_rebuilds_shell_and_daily_quote(self):
        # Account switch must rebuild MainTabView identity or
        # SwiftUI reuses @State + the old client's poll task and
        # the server list never switches. Empty canvas shows the
        # daily quote, not a pick-a-chat prompt.
        root = (ROOT / "clients/ios/TmuxWeb/Views/RootView.swift").read_text()
        perf = (ROOT / "clients/ios/TmuxWeb/Views/PerfHelpers.swift").read_text()
        self.assertIn(".id(client.config.profileId.isEmpty", root)
        self.assertIn("QuoteView(showSpinner: false)", root)
        self.assertNotIn("从侧边栏选择一个会话", root)
        self.assertIn("ordinality(", perf)  # one quote per day
        self.assertNotIn("/ 20", perf)


if __name__ == "__main__":
    unittest.main()
