"""Static contract for the launch quote splash （启动页格言）.

Cold launch shows the daily quote for a user-set duration
(default 3s, 0 = off, in 设置 → 通用 → 外观与侧栏）;
countdown end auto-skips, tapping anywhere force-skips.
The splash is an overlay on the root so content loads
underneath in parallel. SwiftUI cannot run on the Linux
regression host, so this pins the wiring textually; the
pure duration rules execute in clients/ios/Tests/main.swift.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "clients/ios/TmuxWeb/App.swift"
VIEW = ROOT / "clients/ios/TmuxWeb/Views/SplashQuoteView.swift"
LOGIC = ROOT / "clients/ios/TmuxWeb/SplashQuoteLogic.swift"
SETTINGS = ROOT / "clients/ios/TmuxWeb/Views/SettingsView.swift"
CASES = ROOT / "clients/ios/Tests/main.swift"


class SplashQuoteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = APP.read_text()
        cls.view = VIEW.read_text()
        cls.logic = LOGIC.read_text()
        cls.settings = SETTINGS.read_text()
        cls.cases = CASES.read_text()

    def test_default_three_seconds_zero_off(self):
        self.assertIn("static let defaultSeconds = 3", self.logic)
        self.assertIn('defaultsKey = "splashQuoteSeconds"',
                      self.logic)
        self.assertIn("clamped(seconds) > 0", self.logic)

    def test_overlay_on_root_loads_underneath(self):
        self.assertIn(".overlay { SplashQuoteView() }", self.app)
        self.assertIn("QuoteView(showSpinner: false)", self.view)

    def test_countdown_end_and_tap_both_skip(self):
        self.assertIn(".onTapGesture { skip() }", self.view)
        self.assertIn("countdown finished", self.view)
        self.assertIn("skipped by tap", self.view)
        self.assertIn("跳过", self.view)

    def test_settings_stepper(self):
        self.assertIn("启动页格言", self.settings)
        self.assertIn("Stepper(value: $splashQuoteSeconds",
                      self.settings)
        self.assertIn("0...SplashQuoteLogic.maxSeconds",
                      self.settings)
        self.assertIn("倒计时结束自动跳过，点击任意处强制跳过",
                      self.settings)

    def test_pure_cases_present(self):
        for marker in ("splash: default 3s", "splash: 0 disables",
                       "splash: clamped both ends",
                       "splash: badge rounds up"):
            self.assertIn(marker, self.cases)


if __name__ == "__main__":
    unittest.main()
