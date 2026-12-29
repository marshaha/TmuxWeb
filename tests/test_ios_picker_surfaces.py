"""Contract: picker surfaces instead of manual id entry
(2026-12-29 user: harness 管理列表选择不是手动输入;
分享对象 pane 复用搜索筛选功能).

- HarnessAdminView host is a Picker over the tmux host
  list (chat account rows excluded), changing it reloads;
  no manual host-id TextField.
- NewShareView pane is a search-filter list reusing
  PaneContentSearch (terms/matches/haystack/isNumberTerm,
  the sidebar search syntax); no manual pane-id TextField.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IOS = ROOT / "clients/ios/TmuxWeb"


class PickerContractTest(unittest.TestCase):
    def test_harness_host_is_list_picker(self):
        admin = (IOS / "Views/AdminView.swift").read_text()
        start = admin.index("struct HarnessAdminView")
        end = admin.index("struct HostDetailView")
        body = admin[start:end]
        self.assertIn('Picker("服务器", selection: $host)', body)
        self.assertIn("hostOptions", body)
        self.assertIn("isWorkBuddyAccountHost", body)
        self.assertIn("isMuseChatHost", body)
        self.assertNotIn('TextField("主机 id"', body)

    def test_share_pane_reuses_search_filter(self):
        shares = (IOS / "Views/SharesView.swift").read_text()
        start = shares.index("private struct NewShareView")
        end = shares.index("// MARK: - manage")
        body = shares[start:end]
        for marker in ("PaneContentSearch.terms",
                       "PaneContentSearch.matches",
                       "PaneContentSearch.haystack",
                       "PaneContentSearch.isNumberTerm",
                       "搜索 pane"):
            self.assertIn(marker, body)
        self.assertNotIn('TextField("pane id', body)


if __name__ == "__main__":
    unittest.main()
