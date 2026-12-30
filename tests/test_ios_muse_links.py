"""Contract: iOS Muse link management matches the Web panel
(0.221.0 managed links were Web-only; 0.221.1 ports them).

- APIClient+MuseLinks hits GET /api/muse/links and
  POST /api/muse/links/{issue,rotate,revoke} with the
  X-Tmuxweb-Muse: chat admin marker; revision + bot binding
  travel in the body; the secret decodes only from the
  change response.
- MuseLinksSection is embedded at the top of
  MuseAccountsView (Web puts it first), offers issue with
  optional bot binding, rotate/re-issue/revoke with confirm,
  rebind picker on revoked rows, and one-time secret display
  that blocks further changes until 完成 (Web parity).
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IOS = ROOT / "clients/ios/TmuxWeb"


class MuseLinksContractTest(unittest.TestCase):
    def test_api_surface(self):
        api = (IOS / "APIClient+MuseLinks.swift").read_text()
        for marker in ('"/api/muse/links"',
                       '"/api/muse/links/\\(action)"',
                       '"X-Tmuxweb-Muse": "chat"',
                       '"muse_id": museId',
                       'body["bot"] = bot',
                       'body["revision"] = revision',
                       "var token: String?"):
            self.assertIn(marker, api)

    def test_view_embedded_and_wired(self):
        accounts = (IOS / "Views/MuseAccountsView.swift").read_text()
        self.assertIn("MuseLinksSection(api: api)", accounts)
        self.assertLess(accounts.index("MuseLinksSection(api: api)"),
                        accounts.index('Text("Noise 直连（默认关闭）")'))
        view = (IOS / "Views/MuseLinksView.swift").read_text()
        for marker in ("添加并签发", "轮换密钥", "重新签发", "撤销",
                       "复制密钥", "密钥仅显示一次",
                       "请先保存密钥并点击完成",
                       "重新绑定外部机器人", "仅虚拟会话",
                       "api.museLinks()", "api.changeMuseLink(",
                       "confirmationDialog"):
            self.assertIn(marker, view)

    def test_noise_only_direct_copy_both_surfaces(self):
        # Only Noise can direct-connect a side chat; headless is
        # just how the worker runs, not another direct channel.
        ios = (IOS / "Views/MuseAccountsView.swift").read_text()
        web = (ROOT / "web/assets/muse-accounts.js").read_text()
        for surface in (ios, web):
            self.assertIn("启用 Noise 直连（headless worker）", surface)
            self.assertIn("只有 Noise 才能直连 side chat", surface)
            self.assertIn("不是另一条直连通道", surface)
            self.assertIn("关闭时账号 side chat 不能直连", surface)
            self.assertNotIn("启用 headless 后端", surface)


if __name__ == "__main__":
    unittest.main()
