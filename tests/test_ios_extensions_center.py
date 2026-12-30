"""Contract: iOS extension center matches the Web panel
(设置 → 插件 → 扩展中心, /api/extensions/v1 since 0.198.0;
iOS previously had no surface at all).

- APIClient+Extensions hits installed/plan/apply/{id}/{op}/
  index/sync/audit with If-Match revision + Idempotency-Key.
- ExtensionsCenterView: 发现/已安装/更新/开发者 tabs, search,
  plan preview sheet (permissions/SHA-256/确认安装), enable
  toggle, 应用主题, rollback/uninstall confirm, manifest and
  signed-index import, audit list; entry at the top of the
  plugins list with the enabled count (Web position).
- Category filter （全部/深色主题/浅色主题/动作， derived from
  kind + theme.base, manifest v1 unchanged) stacks with tab
  + search on 发现/已安装/更新； category labels are
  searchable; Discover + 全部 groups into counted Sections;
  theme rows show a palette strip from the color tokens.
- Applying a theme stores accent+base locally and writes the
  shared prefs theme; the message footer shows 引用 only
  while a composer.quote action is enabled (catalog).
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IOS = ROOT / "clients/ios/TmuxWeb"


class ExtensionsCenterContractTest(unittest.TestCase):
    def test_api_surface(self):
        api = (IOS / "APIClient+Extensions.swift").read_text()
        for marker in ('"/api/extensions/v1/\\(op)"',
                       '"Idempotency-Key"',
                       '"If-Match"',
                       'extCenterRequest("installed")',
                       'extCenterRequest(\n            "plan"',
                       '"apply"',
                       '"\\(segment)/\\(op)"',
                       '"index"',
                       '"sync"',
                       'extCenterRequest("audit")',
                       "composer.quote"):
            self.assertIn(marker, api)

    def test_no_extrequest_overload_hijack(self):
        # Regression (0.222.1): extCenterRequest was named
        # extRequest, same as the generic path builder in
        # APIClient+Files.swift. Single-argument calls such as
        # extRequest("/api/muse/accounts") resolved to the
        # extension-center overload and were prefixed with
        # /api/extensions/v1/ -> 404 (Muse headless toggle
        # reload, hosts agents, models, skills, ...).
        defs = []
        for swift in IOS.rglob("*.swift"):
            if "func extRequest(" in swift.read_text():
                defs.append(swift.name)
        self.assertEqual(defs, ["APIClient+Files.swift"])
        api = (IOS / "APIClient+Extensions.swift").read_text()
        self.assertIn("func extCenterRequest(", api)
        self.assertNotIn("func extRequest(", api)

    def test_view_and_entry(self):
        admin = (IOS / "Views/AdminView.swift").read_text()
        self.assertIn("ExtensionsCenterView(api: api)", admin)
        self.assertIn("已启用", admin)
        self.assertLess(admin.index("ExtensionsCenterView(api: api)"),
                        admin.index("ForEach(plugins)"))
        view = (IOS / "Views/ExtensionsCenterView.swift").read_text()
        for marker in ("发现", "已安装", "更新", "开发者",
                       "搜索名称、说明或 ID", "预览安装", "确认安装",
                       "安装或更新后默认停用", "SHA-256", "新增权限",
                       "应用主题", "确认回滚", "确认卸载",
                       "导入清单", "导入签名目录", "操作记录",
                       "同步签名目录", "文件超过限制",
                       "api.extensionsInstalled()",
                       "api.extensionPlan(", "api.extensionApply(",
                       "api.extensionChange(",
                       'updatePrefs(["theme": pkg.manifest.id])'):
            self.assertIn(marker, view)

    def test_category_filters(self):
        view = (IOS / "Views/ExtensionsCenterView.swift").read_text()
        for marker in (
                # labels + chips stacked with tab/search
                'case all = "全部"',
                'case dark = "深色主题"',
                'case light = "浅色主题"',
                'case actions = "动作"',
                "@State private var selectedCategory",
                "ForEach(Category.allCases, id: \\.self)",
                "selectedCategory = cat",
                "categoryChips",
                # derivation from kind + theme.base
                'if m.kind == "actions" { return .actions }',
                'case "dark": return .dark',
                'case "light": return .light',
                # filter wiring (all package tabs share visible)
                "selectedCategory == .all",
                "category(of: m) == selectedCategory",
                # searchable category labels
                '"深色主题 深色 主题 dark"',
                '"浅色主题 浅色 主题 light"',
                "category(of: m)?.searchTags",
                # Discover + 全部 grouped with counts
                "tab == .discover && selectedCategory == .all",
                "discoverGroups",
                '"\\(cat.rawValue) \\(pkgs.count)"',
                "Section(group.title)",
                # palette strip on theme rows
                'ForEach(["page", "surface", "bubble",',
                "Color(extHex: colors[token])"):
            self.assertIn(marker, view)

    def test_theme_and_quote_wiring(self):
        theme = (IOS / "Theme.swift").read_text()
        self.assertIn("ExtensionThemeStore", theme)
        footer = (IOS / "Views/ChatSharedUI.swift").read_text()
        self.assertIn("extActions.quoteEnabled", footer)
        root = (IOS / "Views/RootView.swift").read_text()
        self.assertIn("ExtensionActionsStore.shared.refresh", root)


if __name__ == "__main__":
    unittest.main()
