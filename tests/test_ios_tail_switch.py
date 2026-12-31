import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHAT = (ROOT / "clients/ios/TmuxWeb/Views/ChatView.swift").read_text()
LOGIC = (ROOT / "clients/ios/TmuxWeb/TailSwitchLogic.swift").read_text()
CACHE = (ROOT / "clients/ios/TmuxWeb/OfflineCache.swift").read_text()
TRANSFER = (ROOT / "clients/ios/TmuxWeb/APIClient+Transfer.swift").read_text()
CLIENT = (ROOT / "clients/ios/TmuxWeb/APIClient.swift").read_text()
MODELS = (ROOT / "clients/ios/TmuxWeb/Models.swift").read_text()
CONTRACT = (ROOT / "clients/CONTRACT.md").read_text()


class TailSwitchTest(unittest.TestCase):
    def test_entry_is_windowed_tail_only_no_auto_widen(self):
        self.assertIn("limit: TailSwitchLogic.initialLimit", CHAT)
        self.assertIn("static let initialLimit = 40", LOGIC)
        self.assertIn("static let pageLimit = 40", LOGIC)
        self.assertIn("static let maxLimit = 500", LOGIC)
        self.assertIn(
            "transcriptMessageLimit = TailSwitchLogic.initialLimit",
            CACHE)
        self.assertNotIn("limit = 200", CHAT)
        self.assertNotIn("nextLimit", CHAT)
        self.assertNotIn("steps = [40, 80, 160, 320, 500]", LOGIC)

    def test_windowed_cursor_contract_on_the_wire(self):
        for src in (CLIENT, TRANSFER):
            self.assertIn('URLQueryItem(name: "windowed", value: "1")', src)
            self.assertIn('URLQueryItem(name: "before", value: before)', src)
            self.assertIn('name: "cached_session"', src)
        self.assertIn('case beforeCursor = "before_cursor"', MODELS)
        # A history page never overwrites the cached tail.
        self.assertIn("if before == nil, !Task.isCancelled,", TRANSFER)
        self.assertIn("windowed=1", CONTRACT)
        self.assertIn("before_cursor", CONTRACT)

    def test_earlier_paging_commits_only_validated_page(self):
        self.assertIn("earlierPageLimit(", CHAT)
        self.assertIn("mergedEarlierIds(", CHAT)
        self.assertIn("before: cursor", CHAT)
        self.assertIn("cachedSession: session", CHAT)
        # Cursor/session scope re-checked after the await,
        # before any state commit.
        self.assertLess(CHAT.index("beforeCursor == cursor"),
                        CHAT.index("messages = merged"))
        self.assertIn("resp.sessionId == session", CHAT)
        # 409/422 drops cursor+signature for a new baseline.
        self.assertIn("code == 409 || code == 422", CHAT)

    def test_accept_tail_and_incremental_state_gating(self):
        self.assertIn("retainedPrefixCount(", CHAT)
        self.assertIn("priorCursor", CHAT)
        # Incremental slices cap at 500 and never commit
        # tail-page cursor/has_more over expanded history.
        self.assertIn("merged.suffix(TailSwitchLogic.maxLimit)", CHAT)

    def test_truncated_seed_has_earlier_and_cache_bounded(self):
        self.assertIn('object["has_more"] = true', CACHE)
        self.assertIn("seedHasMore", CACHE)
        self.assertIn("transcriptByteLimit = 128 * 1024", CACHE)
        self.assertIn("boundedTranscriptData", CACHE)
        # Cursor stripped whenever its anchor row is dropped.
        self.assertIn('removeValue(forKey: "before_cursor")', CACHE)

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
