"""iOS Chat relay timeline parity with Web 0.230.1 + #413 review.

Status-only outbound calls merge into the timeline deduped by
id (history owns the full question), out-of-range awaiting
calls land in the expandable unplaced receipts, insert is
strict <, only valid timestamps advance/flush, received_at=0
is not a receipt, combined visible rows cap at 500, and
sender updates are scope-gated (account/pane/native session)
while still applying when the sweep omits this pane.
Behavior cases live in clients/ios/Tests/main.swift against
the pure RelayTimelineLogic.swift.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = (ROOT / "clients/ios/TmuxWeb/APIClient+RelayLedger.swift").read_text()
LOGIC = (ROOT / "clients/ios/TmuxWeb/RelayTimelineLogic.swift").read_text()
CHAT = (ROOT / "clients/ios/TmuxWeb/Views/ChatView.swift").read_text()
API = (ROOT / "clients/ios/TmuxWeb/APIClient.swift").read_text()
MODELS = (ROOT / "clients/ios/TmuxWeb/Models.swift").read_text()
SWIFT_TESTS = (ROOT / "clients/ios/Tests/main.swift").read_text()
WORKFLOW = (ROOT / ".github/workflows/ios.yml").read_text()


class RelayTimelineContractTest(unittest.TestCase):
    def test_outbound_snapshot_decoded_and_fetched_with_sender(self):
        assert "var outbound: [RelayCall]?" in MODELS
        assert "paneStatusSweep(sender:" in API
        assert '"sender"' in API
        assert "paneStatusSweep(sender: pane.id)" in CHAT

    def test_merge_dedupes_and_places_by_first_visible(self):
        assert "static func merge<" in LOGIC
        assert "seen.insert(call.id).inserted" in LOGIC
        assert "at >= first" in LOGIC
        assert "awaiting(call)" in LOGIC
        # strict insert, matching Web calls[i].created < at;
        # only a valid message timestamp advances the cursor
        assert "placed[index].at < at" in LOGIC
        assert "if let at = epoch(message.timestamp)" in LOGIC
        assert ".infinity" not in LOGIC

    def test_receipt_requires_finite_positive_timestamp(self):
        assert "value.isFinite, value > 0" in LOGIC
        assert "validTimestamp(call.receivedAt)" in LOGIC
        assert "receivedAt != nil" not in LEDGER + LOGIC

    def test_combined_visible_rows_capped(self):
        assert "static let visibleLimit = 500" in LOGIC
        assert "pendingCount: pendingRows.count" in CHAT
        assert "RelayTimeline.visibleLimit" in CHAT

    def test_rendered_reverse_reply_not_duplicated(self):
        assert "[TmuxWeb 委派结果 " in LOGIC
        assert "withoutReply()" in LOGIC
        assert "copy.reply = nil" in LEDGER

    def test_unplaced_receipts_expandable(self):
        assert "其他协作记录" in CHAT
        assert "待处理" in CHAT
        assert "DisclosureGroup" in CHAT
        assert "relayMerged.unplaced" in CHAT

    def test_sender_updates_scoped_and_sweep_omission_safe(self):
        # outbound processed before/independent of `mine`
        assert CHAT.index("outbound != outboundCalls") < CHAT.index(
            "if let mine = (sweep.panes ?? [])")
        assert "RelayScopeGate" in LOGIC
        assert "relayGate.accepts(generation: generation" in CHAT
        assert "syncRelayScope()" in CHAT
        assert "unplacedExpanded = false" in CHAT
        assert "transcriptSessionId == session" in CHAT

    def test_delivery_label_matches_web(self):
        for word in ("已回复 · 等待发送方空闲", "正在回传 · 待确认",
                     "发送方已接收回复", "目标会话已接收",
                     "已提交 · 尚未确认接收", "等待超时", "发送失败"):
            assert word in LOGIC

    def test_swift_behavior_tests_wired_into_ci(self):
        assert "RelayTimelineLogic.swift" in WORKFLOW
        for name in ("received_at 0 not received",
                     "untimed row does not flush",
                     "combined rows capped at 500",
                     "delayed old-session result discarded",
                     "large history capped with anchor"):
            assert name in SWIFT_TESTS


if __name__ == "__main__":
    unittest.main()
