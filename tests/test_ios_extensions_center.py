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
                       'extRequest("installed")',
                       'extRequest(\n            "plan"',
                       '"apply"',
                       '"\\(segment)/\\(op)"',
                       '"index"',
                       '"sync"',
                       'extRequest("audit")',
                       "composer.quote"):
            self.assertIn(marker, api)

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

    def test_theme_and_quote_wiring(self):
        theme = (IOS / "Theme.swift").read_text()
        self.assertIn("ExtensionThemeStore", theme)
        footer = (IOS / "Views/ChatSharedUI.swift").read_text()
        self.assertIn("extActions.quoteEnabled", footer)
        root = (IOS / "Views/RootView.swift").read_text()
        self.assertIn("ExtensionActionsStore.shared.refresh", root)


if __name__ == "__main__":
    unittest.main()
