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
GUEST = (ROOT / "clients/ios/TmuxWeb/Views/ShareGuestView.swift").read_text()
GUEST_LOGIC = (ROOT / "clients/ios/TmuxWeb/ShareGuestLogic.swift").read_text()
CACHE_LOGIC = (ROOT / "clients/ios/TmuxWeb/TranscriptCacheLogic.swift").read_text()
CASES = (ROOT / "clients/ios/Tests/main.swift").read_text()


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
        # The fetch persists nothing; the single writer
        # runs in ChatView after validation/merge, so a
        # history page can never overwrite the cached tail.
        self.assertNotIn("saveTranscript", TRANSFER)
        self.assertIn("func transcriptWindowed", TRANSFER)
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
        self.assertIn("seedHasMore", CACHE)
        self.assertIn("transcriptByteLimit = 128 * 1024", CACHE)
        self.assertIn("boundedTranscriptPayload", CACHE)
        # Cursor survives only when its anchor row is kept.
        self.assertIn("kept == rows.count", CACHE)

    def test_late_response_scope_and_cancellation(self):
        # Cache writes carry explicit identity (profile,
        # server, host, pane, native session), never the
        # ambient global scope at landing time.
        self.assertIn("TranscriptIdentity", CACHE)
        self.assertIn("profileId: client.config.profileId", CHAT)
        self.assertIn("if Task.isCancelled { return }", CHAT)
        self.assertIn("limit: Int = TailSwitchLogic.initialLimit",
                      TRANSFER)
        self.assertNotIn("limit: Int = 200", TRANSFER)

    def test_guest_share_capped_sig_unchanged(self):
        # #227-1: guest entry/poll/refresh/post-send all
        # cap at 40 and echo sig; no 300-row download.
        self.assertIn("static let pageLimit = 40", GUEST_LOGIC)
        self.assertNotIn("limit: 300", GUEST)
        self.assertNotIn("limit: Int = 300", GUEST)
        self.assertIn("signature: signature", GUEST)
        self.assertIn("preserveRows", GUEST)
        self.assertIn("isRevocation", GUEST)
        self.assertIn("clearShareState", GUEST)
        # Per-request refresh tickets: same-slug overlap
        # cannot land out of order; send-side revocation
        # clears like refresh-side.
        self.assertIn("refreshGate.begin()", GUEST)
        self.assertIn("refreshGate.isCurrent(ticket)", GUEST)
        self.assertGreaterEqual(GUEST.count("isRevocation"), 2)
        # Source mismatch checked before unchanged stub.
        decision = GUEST_LOGIC.split("func applyDecision")[1]
        self.assertLess(decision.index("clearSourceChanged"),
                        decision.index("if unchanged"))
        # Legacy guest route stays distinct from owner API.
        self.assertNotIn("before_cursor", GUEST_LOGIC)

    def test_cache_bounds_and_single_writer(self):
        # #227-2/3: isolated transcript dir, preflight,
        # envelope/aggregate caps, serialized generation
        # writer capturing only the last 40.
        self.assertIn('"transcripts"', CACHE)
        self.assertIn("maxEnvelopeBytes = 256 * 1024",
                      CACHE_LOGIC)
        self.assertIn("maxTotalBytes = 8 * 1024 * 1024",
                      CACHE_LOGIC)
        self.assertIn("maxFiles = 64", CACHE_LOGIC)
        self.assertIn("attributesOfItem", CACHE)
        self.assertIn("evictionPlan", CACHE)
        self.assertIn("pruneLegacyTranscripts", CACHE)
        self.assertIn("containsInlineBinary", CACHE)
        self.assertIn("transcriptQueue", CACHE)
        self.assertIn("nextTranscriptGeneration", CHAT)
        self.assertIn("messages.suffix(", CHAT)
        self.assertNotIn("Task.detached", CHAT.split(
            "adoptedChange")[1].split("reconcileOptimistic")[0])
        self.assertIn("memoMaxEntries = 32", CACHE)
        self.assertIn("memoMaxBytes = 4 * 1024 * 1024", CACHE)
        # clearAll: logout epoch invalidates queued saves
        # and the purge is ordered on the writer queue
        # (async — main never blocks on an encode).
        clear_all = CACHE.split("static func clearAll()")[1] \
            .split("// MARK: - hosts")[0]
        self.assertIn("transcriptGate.invalidateAll()",
                      clear_all)
        self.assertIn("transcriptQueue.async", clear_all)
        self.assertNotIn("transcriptQueue.sync", clear_all)
        self.assertIn("struct WriteGate", CACHE_LOGIC)

    def test_load_earlier_generation_gated_both_paths(self):
        # #227-4: success AND failure gated before writes;
        # legacy host gets the actionable upgrade hint.
        self.assertGreaterEqual(
            CHAT.count("transcriptGeneration == generation"), 3)
        self.assertIn("transcriptGeneration != pollGeneration",
                      CHAT)
        self.assertIn("0.231.2", CHAT)
        self.assertIn("liveTailLanded", CHAT)

    def test_executable_swift_cases_cover_review(self):
        # #227-5: executable cases, captured URL sequence.
        for name in ("guest: captured URLs cap 40",
                     "guest: unchanged preserves rows",
                     "gate: late A completion is stale",
                     "cache: out-of-order older save",
                     "cache: reused pane pid rejects seed",
                     "cache: oversized envelope deleted unread",
                     "cache: aggregate LRU evicts across profiles",
                     "cache: suspended save dropped after clearAll",
                     "guest: stale same-slug poll ticket dropped",
                     "guest: unchanged + new session clears",
                     "cache: equal timestamps evict to file cap",
                     "cache: oldest keeping does not block eviction",
                     "cache: clock rollback still reaches hard caps"):
            self.assertIn(name, CASES)
        for path in ("tests/test_ios_focus_logic.py",
                     "tests/test_ios_debug_server.py",
                     ".github/workflows/ios.yml"):
            text = (ROOT / path).read_text()
            self.assertIn("ShareGuestLogic.swift", text, path)
            self.assertIn("TranscriptCacheLogic.swift", text, path)


if __name__ == "__main__":
    unittest.main()
