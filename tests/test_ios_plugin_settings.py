"""Static contract for embedded native plugin settings.

A plugin declares `[settings] native = "<id>"` in plugin.toml;
the iOS plugins list shows a gear per declaring plugin and
pushes PluginSettingsView, which routes the id to its native
page (WorkBuddy login, Muse accounts, translate). Plugin-owned
settings must not reappear as top-level Settings rows, and the
gear must stay declaration-driven — no per-plugin special
cases in the list. SwiftUI cannot run on the Linux regression
host, so this pins the wiring textually.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IOS = ROOT / "clients/ios/TmuxWeb"


class PluginNativeSettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = (IOS / "Views/SettingsView.swift").read_text()
        cls.admin = (IOS / "Views/AdminView.swift").read_text()
        cls.page = (IOS / "Views/PluginSettingsView.swift").read_text()
        cls.wb_page = (IOS / "Views/WorkBuddyAccountsView.swift"
                       ).read_text()
        cls.api_admin = (IOS / "APIClient+Admin.swift").read_text()
        cls.api_wb = (IOS / "APIClient+WorkBuddy.swift").read_text()

    def test_manifests_declare_native_settings(self):
        for plugin, native in (("workbuddy", "workbuddy"),
                               ("muse", "muse-accounts"),
                               ("translate", "translate")):
            toml = (ROOT / "plugins" / plugin
                    / "plugin.toml").read_text()
            self.assertIn("[settings]", toml, plugin)
            self.assertIn(f'native = "{native}"', toml, plugin)

    def test_gear_is_declaration_driven(self):
        self.assertIn("plugin.settings?.native != nil", self.admin)
        self.assertIn("PluginSettingsView(api: api", self.admin)
        # The old translate-only special case is gone.
        self.assertNotIn('plugin.name == "translate"', self.admin)

    def test_router_covers_declared_ids(self):
        for native, view in (("workbuddy", "WorkBuddySettingsView"),
                             ("muse-accounts", "MuseAccountsView"),
                             ("translate", "TranslateSettingsView")):
            self.assertIn(f'case "{native}":', self.page)
            self.assertIn(view, self.page)
        # Unknown ids get an explicit placeholder, not a dead end.
        self.assertIn("当前 App 版本还不支持", self.page)

    def test_no_top_level_plugin_settings_rows(self):
        # Muse accounts moved into the plugin gear; Settings
        # top level must not grow plugin-owned rows back.
        self.assertNotIn("MuseAccountsView", self.settings)
        self.assertNotIn("WorkBuddySettingsView", self.settings)

    def test_workbuddy_login_wiring(self):
        # Multi-account: every login surface is per-account
        # under /accounts/{id}/..., accounts CRUD included.
        for endpoint in ("/api/workbuddy/accounts",
                         "/login/headless/start",
                         "/login/headless/status",
                         "/login/headless/cancel",
                         "/login/cookies",
                         "workBuddyAddAccount",
                         "workBuddyRenameAccount",
                         "workBuddyDeleteAccount"):
            self.assertIn(endpoint, self.api_wb)
        self.assertIn("Headless 登录", self.wb_page)
        self.assertIn("打开授权链接", self.wb_page)
        self.assertIn("workBuddyLoginStatus", self.wb_page)

    def test_workbuddy_accounts_match_muse_shape(self):
        # Same form as MuseAccountsView / muse-accounts.js:
        # compact「账号」rows, per-account operations in an
        # edit sheet/dialog, adding *is* logging in, cookie
        # import folded as the alternative, 账号 wording.
        for text in ('Section("账号")',
                     'Section {',
                     "WorkBuddyAccountEditView",
                     "添加账号",
                     "Headless 登录（推荐）",
                     "只添加账号（稍后登录）",
                     "Cookie 导入（兜底）",
                     "编辑账号"):
            self.assertIn(text, self.wb_page)
        # No per-account full section in the list any more.
        self.assertNotIn("WorkBuddyAccountSection", self.wb_page)
        # View names must not collide with API model structs
        # (WorkBuddyCookieImport is the Decodable result;
        # redeclaring it as a View broke the 0.214.0 build).
        self.assertIn("struct WorkBuddyCookieImportRows", self.wb_page)
        self.assertNotIn("struct WorkBuddyCookieImport:", self.wb_page)
        self.assertNotIn("账户", self.wb_page)
        web = (ROOT / "web/assets/workbuddy-settings.js").read_text()
        for text in ("添加 / 重新登录账号",
                     "<h3>账号</h3>",
                     "data-wb-edit",
                     "编辑 WorkBuddy 账号",
                     "备选登录方式（Cookie 导入）",
                     "只添加账号（稍后登录）"):
            self.assertIn(text, web)
        self.assertNotIn("账户", web)
        self.assertNotIn("fieldset", web)

    def test_workbuddy_writes_carry_page_marker(self):
        # Server write_guard 403s writes without the
        # X-Tmuxweb-Workbuddy marker; both settings surfaces
        # (iOS gear + Web gear) must send it on every write.
        self.assertIn('"X-Tmuxweb-Workbuddy"', self.api_wb)
        self.assertIn("wbWriteRequest", self.api_wb)
        for fn in ("workBuddyLoginStart", "workBuddyLoginCancel",
                   "workBuddyImportCookies"):
            body = self.api_wb.split(f"func {fn}", 1)[1]
            self.assertIn("wbWriteRequest", body.split("func ", 1)[0], fn)
        web = (ROOT / "web/assets/workbuddy-settings.js").read_text()
        self.assertIn("'X-Tmuxweb-Workbuddy': 'page'", web)

    def test_plugin_name_never_wraps_mid_word(self):
        # "WorkBuddy" broke its trailing "y" onto a second
        # line beside version + 官方 + gear + toggle.
        row = self.admin.split("Text(plugin.displayName", 1)[1]
        row = row.split("Spacer", 1)[0]
        self.assertIn(".lineLimit(1)", row)
        self.assertIn(".layoutPriority(1)", row)
        self.assertIn("navigationLinkIndicatorVisibility(.hidden)",
                      self.admin)

    def test_plugin_toggle_refreshes_host_list_immediately(self):
        # Closing a chat plugin left its account rows in the
        # sidebar until the 20s poll / an app restart.
        self.assertIn("name: .hostsChanged", self.admin)
        root = (IOS / "Views/RootView.swift").read_text()
        self.assertIn("static let hostsChanged", root)
        self.assertIn("for: .hostsChanged", root)
        # Account add/rename/delete/login follow at once too.
        self.assertIn("name: .hostsChanged", self.wb_page)
        # Web surfaces reload hosts on the same event.
        shell = (ROOT / "web/assets/shell.js").read_text()
        self.assertIn(
            "addEventListener('tmuxweb:plugins-changed', () => loadHosts())",
            shell)
        console = (ROOT / "web/assets/console-app.js").read_text()
        self.assertIn(
            "addEventListener('tmuxweb:plugins-changed',()=>loadPanes())",
            console)

    def test_plugin_row_decodes_settings(self):
        self.assertIn("PluginNativeSettings", self.api_admin)
        self.assertIn("var settings: PluginNativeSettings?",
                      self.api_admin)


if __name__ == "__main__":
    unittest.main()
