"""iOS Chat relay timeline parity with Web 0.230.1.

Status-only outbound calls merge into the timeline deduped by
id (history owns the full question), out-of-range awaiting
calls land in the expandable unplaced receipts, insert is
strict <, and the delivery label follows Web outboundLabel.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = (ROOT / "clients/ios/TmuxWeb/APIClient+RelayLedger.swift").read_text()
CHAT = (ROOT / "clients/ios/TmuxWeb/Views/ChatView.swift").read_text()
API = (ROOT / "clients/ios/TmuxWeb/APIClient.swift").read_text()
MODELS = (ROOT / "clients/ios/TmuxWeb/Models.swift").read_text()


class RelayTimelineContractTest(unittest.TestCase):
    def test_outbound_snapshot_decoded_and_fetched_with_sender(self):
        assert "var outbound: [RelayCall]?" in MODELS
        assert "paneStatusSweep(sender:" in API
        assert '"sender"' in API
        assert "paneStatusSweep(sender: pane.id)" in CHAT


    def test_merge_dedupes_and_places_by_first_visible(self):
        assert "static func merge(" in LEDGER
        assert "seen.contains(call.id)" in LEDGER
        assert "at >= first" in LEDGER
        assert "awaiting(call)" in LEDGER
        # strict insert, matching Web calls[i].created < at
        assert "(sorted[index].created ?? .infinity) < at" in LEDGER


    def test_unplaced_receipts_expandable(self):
        assert "其他协作记录" in CHAT
        assert "待处理" in CHAT
        assert "DisclosureGroup" in CHAT
        assert "relayMerged.unplaced" in CHAT


    def test_delivery_label_matches_web(self):
        for word in ("已回复 · 等待发送方空闲", "正在回传 · 待确认",
                     "发送方已接收回复", "目标会话已接收",
                     "已提交 · 尚未确认接收", "等待超时", "发送失败"):
            assert word in LEDGER


if __name__ == "__main__":
    unittest.main()
