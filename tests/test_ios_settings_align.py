"""Static contract for the iOS settings Web alignment (0.203.0)
and the multi-account add-account presentation bug.

Settings lives in a fullScreenCover (RootView page cover);
hanging a sheet off a Form Section inside it dismissed the
whole settings page when tapping 添加账号. Add-account (and
change-password) must stay NavigationLink pushes, the delete
confirmation must stay anchored on a concrete row, and the
Web-style tile rows / 通用 group / split entries must not
silently regress. SwiftUI cannot run on the Linux regression
host, so this pins the wiring textually, like
test_ios_focus_logic.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / "clients/ios/TmuxWeb/Views/SettingsView.swift"
ACCOUNTS = ROOT / "clients/ios/TmuxWeb/Views/AccountsView.swift"
WEB = ROOT / "web/assets/settings.js"


class SettingsAlignTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = SETTINGS.read_text()
        cls.accounts = ACCOUNTS.read_text()
        cls.web = WEB.read_text()

    def test_add_account_pushes_not_sheet(self):
        self.assertNotIn(".sheet(", self.accounts)
        self.assertNotIn("showingAdd", self.accounts)
        self.assertIn("NavigationLink", self.accounts)
        self.assertIn("AccountFormView()", self.accounts)
        self.assertIn('title: "添加账号"', self.accounts)
        # Success pops back to Settings / login list.
        self.assertIn("@Environment(\\.dismiss)", self.accounts)
        self.assertIn("if let onDone { onDone() } else { dismiss() }",
                      self.accounts)

    def test_delete_confirmation_anchored_on_row(self):
        # The dialog modifier must hang off the add-account
        # row, not the Section: it appears before the section
        # header closure in source order.
        dialog = self.accounts.index(".confirmationDialog(")
        header = self.accounts.index('Text("账号与服务器")')
        link = self.accounts.index("NavigationLink")
        self.assertLess(link, dialog)
        self.assertLess(dialog, header)
        self.assertIn("删除账号", self.accounts)

    def test_change_password_pushes_not_sheet(self):
        self.assertNotIn("showingChangePassword", self.settings)
        self.assertNotIn(".sheet(isPresented:", self.settings)
        self.assertIn("ChangePasswordView(api: api)", self.settings)

    def test_tile_palette_matches_web(self):
        for hexv in ("8258da", "259e67", "317be0", "475266",
                     "128d9c", "248cca", "d47c1c", "605ad8",
                     "2785df", "65768d", "29956f"):
            self.assertIn(f"#{hexv}", self.web.lower())
            self.assertIn(f"0x{hexv.upper()}", self.settings)
        self.assertIn("struct SettingsTileLabel", self.settings)
        self.assertIn("struct SettingsView: View", self.settings)
        self.assertIn("HStack(spacing: 12)", self.settings)
        self.assertIn(".frame(width: 25, height: 25)", self.settings)
        self.assertIn("RoundedRectangle(cornerRadius: 6)",
                      self.settings)
        # Every settings navigation row uses the tile label:
        # at least the split entries + general subheads.
        self.assertGreaterEqual(
            self.settings.count("SettingsTileLabel("), 18)

    def test_top_level_is_folded_web_menu(self):
        # Web menu: groups of rows only, panels hidden by
        # default, tap pushes the next level. The iOS top
        # level must not render prefs/accounts/diagnostics
        # expanded inline; they live in pushed sub-pages.
        general = self.settings.index('Section("通用")')
        accounts = self.settings.index('Section("账号")')
        self.assertLess(general, accounts)
        top = self.settings[
            self.settings.index("var body: some View",
                                self.settings.index("struct SettingsView")):
            self.settings.index("// MARK: - folded sub-pages")]
        for page in ("appearancePage", "sessionPage",
                     "exportPage", "serverInfoPage",
                     "diagnosticsPage"):
            self.assertIn(page, top)
        for title in ("外观与侧栏", "会话与分享", "账号与服务器",
                      "导入 / 导出", "服务器信息 / 版本",
                      "系统诊断 / MCP 调试"):
            self.assertIn(f'title: "{title}"', top)
        for inline in ("themePicker", "列表密度", "横屏侧边栏宽度",
                       "interfaceDefaults.catalog",
                       "needs-you 推送", "PerfProbe",
                       "远程调试服务", "DisclosureGroup"):
            self.assertNotIn(inline, top)
        pages = self.settings[
            self.settings.index("// MARK: - folded sub-pages"):]
        for marker in ("themePicker", "列表密度", "横屏侧边栏宽度",
                       "默认会话界面", "interfaceDefaults.catalog",
                       "needs-you 推送", "PushManager.shared",
                       "远程调试服务"):
            self.assertIn(marker, pages)
        # Rotate confirmation hangs off the diagnostics page
        # that owns the button, not the folded top level.
        self.assertLess(pages.index("diagnosticsPage"),
                        pages.index("轮换 token？"))

    def test_entries_split_like_web(self):
        for section in (".hosts", ".federation", ".tunnel",
                        ".plugins", ".extBots", ".relay"):
            self.assertIn(f"initialSection: {section}",
                          self.settings)
        for title in ("主机与直连", "Harness 管理", "子节点接入",
                      "公网地址", "插件", "外部机器人", "委派",
                      "邮件通知", "修改密码"):
            self.assertIn(f'title: "{title}"', self.settings)
        self.assertIn('"导出设置 JSON"', self.settings)
        # 邮件通知 belongs to 插件与 Bot (Web), before 会话.
        plugins = self.settings.index('Section("插件与 Bot")')
        mail = self.settings.index('title: "邮件通知"')
        sessions = self.settings.index('Section("会话")')
        self.assertLess(plugins, mail)
        self.assertLess(mail, sessions)

    def test_sign_out_centered_red_at_bottom(self):
        sign_out = self.settings.index('Text(busy ? "退出中…" : "退出登录")')
        tail = self.settings[sign_out:sign_out + 300]
        self.assertIn(".frame(maxWidth: .infinity)", tail)
        self.assertIn("role: .destructive",
                      self.settings[sign_out - 200:sign_out])

    def test_version_aligned(self):
        version = (ROOT / "VERSION").read_text().strip()
        yml = (ROOT / "clients/ios/project.yml").read_text()
        marketing = re.findall(r'MARKETING_VERSION: "([^"]+)"', yml)
        self.assertEqual(marketing, [version, version])
        changelog = (ROOT / "CHANGELOG.md").read_text()
        first = re.search(r"^## (\S+)", changelog, re.M)
        self.assertEqual(first.group(1), version)


if __name__ == "__main__":
    unittest.main()
