import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHAT = (ROOT / "clients/ios/TmuxWeb/Views/ChatView.swift").read_text()
LOGIC = (ROOT / "clients/ios/TmuxWeb/TailSwitchLogic.swift").read_text()
CACHE = (ROOT / "clients/ios/TmuxWeb/OfflineCache.swift").read_text()
TRANSFER = (ROOT / "clients/ios/TmuxWeb/APIClient+Transfer.swift").read_text()


class TailSwitchTest(unittest.TestCase):
    def test_entry_is_tail_only_no_auto_widen(self):
        self.assertIn("limit = TailSwitchLogic.initialLimit", CHAT)
        self.assertIn("static let initialLimit = 40", LOGIC)
        self.assertIn(
            "transcriptMessageLimit = TailSwitchLogic.initialLimit",
            CACHE)
        self.assertNotIn("limit = 200", CHAT)

    def test_explicit_steps_commit_on_success(self):
        self.assertIn("steps = [40, 80, 160, 320, 500]", LOGIC)
        self.assertIn("nextLimit(after: limit)", CHAT)
        # limit assigned only inside the success branch
        self.assertLess(CHAT.index("limit: next"),
                        CHAT.index("limit = next"))

    def test_truncated_seed_has_earlier(self):
        self.assertIn('object["has_more"] = true', CACHE)
        self.assertIn("seedHasMore", CACHE)


    def test_late_response_scope_and_cancellation(self):
        # Cache writes carry explicit profile scope, never the
        # global scope at landing time.
        self.assertIn("scope: config.profileId", TRANSFER)
        self.assertIn("scopeHash(scope)", CACHE)
        self.assertIn("if Task.isCancelled { return }", CHAT)
        self.assertIn("limit: Int = TailSwitchLogic.initialLimit",
                      TRANSFER)
        self.assertNotIn("limit: Int = 200", TRANSFER)


if __name__ == "__main__":
    unittest.main()
