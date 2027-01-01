"""Regression gate for the iOS remote-debug server
(0.164.0): default-off, LAN/tailnet+token gate, close stops
everything, restart lands off.

Swift pure logic lives in DebugLogic.swift with cases in
clients/ios/Tests/main.swift (executed on macOS CI /
#614; here we guard purity + wiring so coverage cannot
rot on Linux-only runs). The MCP wrapper's own unit
tests run under node when available.
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IOS = ROOT / "clients/ios/TmuxWeb"
LOGIC = IOS / "DebugLogic.swift"
SERVER = IOS / "DebugServer.swift"
CASES = ROOT / "clients/ios/Tests/main.swift"
MCP = ROOT / "clients/ios-debug-mcp"


class DebugServerTest(unittest.TestCase):
    def test_logic_is_pure(self):
        self.assertTrue(LOGIC.exists())
        src = LOGIC.read_text()
        for banned in ("import UIKit", "import SwiftUI",
                       "import Network"):
            self.assertNotIn(banned, src)
        for name in ("isTailnetAddress", "isLANAddress",
                     "isAllowedSourceAddress",
                     "constantTimeEqual",
                     "authorize", "rotatedToken",
                     "shouldListenOnLaunch"):
            self.assertIn(name, src)
        # Tailnet ranges are the boundary; pin them.
        self.assertIn("100", src)
        self.assertIn("0xfd7a", src)

    def test_cases_cover_gate(self):
        cases = CASES.read_text()
        for marker in ("debug: LAN RFC1918/link-local allowed",
                       "debug: LAN+token GET allowed",
                       "debug: public source 403 before auth",
                       "debug: wrong token 401",
                       "debug: POST 405",
                       "debug: default off",
                       "debug: restart lands off",
                       "debug: rotation replaces token",
                       "debug: connection cap admits below, rejects at max",
                       "debug: over-cap allowed gets 429, others no reply",
                       "debug: rate limit blocks beyond limit",
                       "debug: screenshot limit tighter than general",
                       "debug: log redacted/sensitive fields disclosed",
                       "debug: valid ports accepted",
                       "debug: invalid ports rejected",
                       "debug: existing token never refreshed",
                       "debug: token storage disclosed"):
            self.assertIn(marker, cases)

    def test_close_disconnects_and_restart_off(self):
        server = SERVER.read_text()
        # Toggle off: listener cancelled, live connections
        # disconnected, in-flight invalidated.
        self.assertIn("current?.cancel()", server)
        self.assertIn("for conn in live { conn.cancel() }",
                      server)
        self.assertIn("generation += 1", server)
        self.assertIn("isCurrent(gen)", server)
        # Launch resets to off; nothing auto-listens.
        self.assertIn("resetToOffOnLaunch", server)
        app = (IOS / "App.swift").read_text()
        self.assertIn("resetToOffOnLaunch()", app)
        self.assertNotIn("startIfEnabled", app + server)

    def test_settings_toggle_and_token(self):
        settings = (IOS / "Views/SettingsView.swift").read_text()
        self.assertIn("远程调试服务（局域网 / tailnet）", settings)
        self.assertIn("DebugServer.shared", settings)
        self.assertIn("rotateToken()", settings)
        # Port configurable + token persistent (0.181.0).
        self.assertIn("监听端口", settings)
        self.assertIn("setPort(debugPortText)", settings)
        self.assertIn("token 状态", settings)
        self.assertIn("confirmingDebugRotate", settings)
        server = SERVER.read_text()
        self.assertIn("configuredPort", server)
        self.assertIn("validatedPort", LOGIC.read_text())
        self.assertIn("tokenDecision", server)
        self.assertIn("tokenFallbackURL", server)
        # Peer review 0.182: fallback disclosure is a
        # forced contract on the new Settings surface —
        # protection level, backup exclusion, rotation
        # clears fallback. Removing any breaks here.
        for marker in ("token 存储", "排除 iCloud/iTunes 备份",
                       "CompleteUntilFirstUserAuthentication",
                       "轮换先清除旧兜底"):
            self.assertIn(marker, settings)
        for marker in ("clearTokenFallback()",
                       "isExcludedFromBackup",
                       "tokenStorage"):
            self.assertIn(marker, server)
        self.assertIn("tokenStorage", LOGIC.read_text())
        self.assertIn("UIPasteboard", settings)
        # Token lives in Keychain, never UserDefaults/log.
        self.assertIn("Keychain.set", SERVER.read_text())
        self.assertNotIn("AppLog.log(\"debug\", \"token \\(",
                         SERVER.read_text())

    def test_routes_and_wiring(self):
        server = SERVER.read_text()
        for route in ("/health", "/state", "/logs", "/perf",
                      "/network", "/screenshot"):
            self.assertIn(route, LOGIC.read_text())
        api = (IOS / "APIClient.swift").read_text()
        self.assertIn("DebugNetworkRing.record", api)
        root = (IOS / "Views/RootView.swift").read_text()
        self.assertIn("DebugState.update", root)
        perf = (IOS / "PerfProbe.swift").read_text()
        self.assertIn("debugSnapshot", perf)

    def test_mcp_wrapper(self):
        for name in ("server.mjs", "lib.mjs", "test.mjs",
                     "README.md", "package.json"):
            self.assertTrue((MCP / name).exists(), name)
        lib = (MCP / "lib.mjs").read_text()
        for tool in ("ios_debug_list", "ios_debug_state",
                     "ios_debug_read_logs", "ios_debug_perf",
                     "ios_debug_network",
                     "ios_debug_screenshot"):
            self.assertIn(tool, lib)
        readme = (MCP / "README.md").read_text()
        for marker in ("默认关", "局域网", "截图敏感",
                       "关闭即停", "限流", "连接数上限",
                       "脱敏字段", "轮换断旧连接",
                       "后台挂起", "排除 iCloud/iTunes 备份",
                       "轮换先清除旧兜底"):
            self.assertIn(marker, readme)
        node = shutil.which("node")
        if not node:
            self.skipTest("no node on this host")
        proc = subprocess.run(
            [node, "--test", "test.mjs"], cwd=MCP,
            capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0,
                         proc.stdout + proc.stderr)

    def test_swift_cases_pass(self):
        swiftc = shutil.which("swiftc")
        if not swiftc:
            self.skipTest("no swift toolchain; macOS CI / "
                          "#614 executes the cases")
        proc = subprocess.run(
            [swiftc, str(IOS / "FocusLogic.swift"),
             str(LOGIC),
             str(IOS / "InterfaceDefaults.swift"),
             str(IOS / "WidgetLogic.swift"),
             str(IOS / "Keychain.swift"),
             str(IOS / "AccountProfiles.swift"),
             str(IOS / "SplashQuoteLogic.swift"),
             str(IOS / "WorkspaceTabsLogic.swift"),
             str(IOS / "RoomLogic.swift"),
             str(IOS / "RelayTimelineLogic.swift"),
             str(IOS / "TailSwitchLogic.swift"),
             str(IOS / "AgentsLogic.swift"),
             str(IOS / "ShareGuestLogic.swift"),
             str(IOS / "TranscriptCacheLogic.swift"),
             str(IOS / "SlackLogic.swift"),
             str(IOS / "HarnessRestartLogic.swift"),
             str(CASES), "-o", "/tmp/debug_test"],
            capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0,
                         proc.stdout + proc.stderr)
        proc = subprocess.run(["/tmp/debug_test"],
                              capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(proc.returncode, 0,
                         proc.stdout + proc.stderr)
        self.assertIn("ALL PASS", proc.stdout)


if __name__ == "__main__":
    unittest.main()
