"""Settings: rotating the console password and exporting configuration."""
from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from fastapi.testclient import TestClient

from tmuxweb.auth_store import PasswordStore, hash_password, verify_password
from test_tmux_web import FakeRemoteStore, FakeSSHRunner, FakeTerminalFactory, FakeTmux
from tmux_web import create_app


class PasswordStoreTests(unittest.TestCase):
    def test_a_missing_file_falls_back_to_the_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PasswordStore(Path(folder) / "passwords.json")
            self.assertEqual(store.encoded(), "")
            self.assertEqual(store.material(), "")
            self.assertFalse(store.verify("anything"))

    def test_a_stored_password_is_hashed_and_survives_a_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "passwords.json"
            store = PasswordStore(path)
            store.set("second-password")
            self.assertNotIn("second-password", path.read_text())
            self.assertTrue(PasswordStore(path).verify("second-password"))
            self.assertFalse(PasswordStore(path).verify("first-password"))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_verify_rejects_junk(self):
        self.assertFalse(verify_password("x", "not-a-hash"))
        self.assertTrue(verify_password("x", hash_password("x")))


class SettingsApiTests(unittest.TestCase):
    PASSWORD = "unit-test-admin-password"

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.password_db = str(Path(self.folder.name) / "passwords.json")
        self.env = patch.dict("os.environ", {"TMUX_WEB_PASSWORD_DB": self.password_db})
        self.env.start()
        self.tmux = FakeTmux()
        self.client = self.make_app()
        self.login(self.client, self.PASSWORD)

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def make_app(self):
        return TestClient(create_app(
            self.tmux,
            password=self.PASSWORD,
            session_secret="test-secret",
            terminal_factory=FakeTerminalFactory(),
            share_db=":memory:",
            remote_store=FakeRemoteStore(),
            remote_runner_factory=FakeSSHRunner,
        ))

    def login(self, client, password):
        return client.post("/login", data={"password": password}, follow_redirects=False)

    def test_settings_report_where_the_password_lives(self):
        info = self.client.get("/api/settings").json()
        self.assertEqual(info["password_source"], "env")
        self.assertIsInstance(info["hosts"], int)
        self.assertNotIn(self.PASSWORD, str(info))

    def test_the_settings_page_needs_a_login(self):
        anon = self.make_app()
        self.assertEqual(anon.get("/api/settings").status_code, 401)
        self.assertEqual(anon.post("/api/settings/password",
                                   json={"current": self.PASSWORD, "next": "new-password"}).status_code, 401)

    def test_a_wrong_or_too_short_password_is_refused(self):
        wrong = self.client.post("/api/settings/password",
                                 json={"current": "nope", "next": "new-password"})
        self.assertEqual(wrong.status_code, 403)
        short = self.client.post("/api/settings/password",
                                 json={"current": self.PASSWORD, "next": "123"})
        self.assertEqual(short.status_code, 400)
        same = self.client.post("/api/settings/password",
                                json={"current": self.PASSWORD, "next": self.PASSWORD})
        self.assertEqual(same.status_code, 400)

    def test_changing_the_password_rotates_the_login(self):
        response = self.client.post("/api/settings/password",
                                    json={"current": self.PASSWORD, "next": "second-password"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["password_source"], "file")
        # the client that asked keeps working (the response re-issues its cookie)
        self.assertEqual(self.client.get("/api/panes").status_code, 200)
        # a fresh browser needs the new password; the old one stops working
        other = self.make_app()
        self.assertEqual(self.login(other, self.PASSWORD).status_code, 401)
        self.assertEqual(self.login(other, "second-password").status_code, 303)
        self.assertEqual(other.get("/api/panes").status_code, 200)
        self.assertEqual(other.get("/api/settings").json()["password_source"], "file")

    def test_a_failed_edit_restores_the_jump_hop_too(self):
        """A broken credential must not leave a host half-edited (the hop used to survive the rollback)."""
        first = self.client.post("/api/remote-hosts", json={
            "name": "hop", "hostname": "10.7.7.1", "username": "root", "auth_type": "agent",
            "verify": False}).json()
        second = self.client.post("/api/remote-hosts", json={
            "name": "target", "hostname": "10.7.7.2", "username": "root", "auth_type": "agent",
            "verify": False}).json()
        with patch.object(FakeSSHRunner, "check", side_effect=RuntimeError("unreachable")):
            failed = self.client.put(f"/api/remote-hosts/{second['id']}",
                                     json={"jump_host_id": first["id"]})
        self.assertEqual(failed.status_code, 424)
        stored = [host for host in self.client.get("/api/remote-hosts").json()["hosts"]
                  if host["id"] == second["id"]][0]
        self.assertEqual(stored.get("jump_host_id", ""), "")
        self.assertEqual(stored.get("jump_path", ""), "")

    def test_the_encrypted_export_carries_the_credentials(self):
        created = self.client.post("/api/remote-hosts", json={
            "name": "export-target", "hostname": "10.9.9.9", "username": "root",
            "port": 22, "auth_type": "password", "credential": "host-secret-value",
            "verify": False,
        })
        self.assertEqual(created.status_code, 201, created.text)
        response = self.client.get("/api/settings/export")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        hosts = response.json()["hosts"]
        self.assertEqual(len(hosts), 1)
        self.assertEqual(hosts[0]["credential"], "host-secret-value")
        self.assertIn("jump_name", hosts[0])
        anon = self.make_app()
        self.assertEqual(anon.get("/api/settings/export").status_code, 401)

    def test_the_export_material_carries_no_credentials(self):
        created = self.client.post("/api/remote-hosts", json={
            "name": "export-target", "hostname": "10.9.9.9", "username": "root",
            "port": 22, "auth_type": "password", "credential": "host-secret-value",
            "verify": False,
        })
        self.assertEqual(created.status_code, 201, created.text)
        payload = self.client.get("/api/remote-hosts").json()
        text = str(payload).lower()
        for forbidden in ("host-secret-value", "private_key", "passphrase"):
            self.assertNotIn(forbidden, text)
        self.assertTrue(payload["hosts"])



class SettingsPageWiringTests(unittest.TestCase):
    """The console page must carry the three things the settings work added."""

    def console_surface(self, path="/"):
        """The console page plus the two versioned assets it loads."""
        page = self.client.get(path).text
        app = self.client.get("/assets/console-app.js").text
        css = self.client.get("/assets/console.css").text
        return page + "\n" + app + "\n" + css

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.env = patch.dict("os.environ", {
            "TMUX_WEB_PASSWORD_DB": str(Path(self.folder.name) / "passwords.json")})
        self.env.start()
        self.client = TestClient(create_app(
            FakeTmux(), password="unit-test-admin-password", session_secret="test-secret",
            terminal_factory=FakeTerminalFactory(), share_db=":memory:",
            remote_store=FakeRemoteStore(), remote_runner_factory=FakeSSHRunner))
        self.client.post("/login", data={"password": "unit-test-admin-password"}, follow_redirects=False)
        self.page = self.console_surface("/?pane=%2561")

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def test_the_add_to_grid_icon_lives_in_the_chat_header(self):
        header = self.page[self.page.index('<div class="top-actions">'):]
        header = header[:header.index("</header>")]
        self.assertIn('id="grid-add"', header)
        self.assertIn('href="#i-grid"', header)
        # it sits with the other chat actions, not in the sidebar footer
        footer = self.page[self.page.index('<footer class="side-foot">'):]
        footer = footer[:footer.index("</footer>")]
        self.assertNotIn("grid-add", footer)

    def test_a_failed_message_offers_to_resend(self):
        self.assertIn('data-resend=', self.page)
        self.assertIn("重发", self.page)
        self.assertIn("resendPending", self.page)
        self.assertIn(".retry-send{", self.page)

    def test_the_copy_glyph_is_the_one_from_the_icon_sheet(self):
        """#i-copy comes from icon.png (two sheets, back one clipped)."""
        page = self.console_surface("/?pane=%251")
        self.assertIn('<symbol id="i-copy" viewBox="0 0 24 24"><g fill="none" stroke="currentColor" stroke-width="1.7"', page)
        self.assertIn('rect x="1.9" y="5.7"', page)
        # Long transcripts paint the same glyph from CSS, once for every button.
        self.assertRegex(page, r'<button class="msg-copy"[^>]+data-msg-copy=[^>]*>复制全部</button>')
        glyph = re.search(r'\[data-msg-copy\] \{--message-glyph:url\("data:image/svg\+xml,([^"]+)', page)
        self.assertIsNotNone(glyph)
        symbol = page.split('<symbol id="i-copy" viewBox="0 0 24 24">', 1)[1].split('</symbol>', 1)[0]
        self.assertIn(symbol.replace('"', "'").replace('currentColor', 'black'), unquote(glyph[1]))
        self.assertNotIn("ico-mask", page)
        self.assertEqual(self.client.get("/assets/ic-copy.png").status_code, 404)
        preview = self.client.get("/preview?pane=%254").text
        self.assertIn('<symbol id="i-copy"', preview)
        self.assertIn('use href="#i-copy"', preview)

    def test_the_panel_offers_server_and_share_management(self):
        script = self.client.get("/assets/settings.js").text
        # 0.169 hierarchy: 主机与连接 (hosts + imported shares),
        # 会话 (share links), grouped headings.
        self.assertIn('主机与连接', script)
        self.assertIn('href="/hosts?from=settings"><span>主机列表', script)
        self.assertIn('href="/hosts?from=settings#imported-panel"><span>导入的分享</span>', script)
        self.assertIn('<a class="ts-row ts-link" href="/shares"><span>分享链接</span>', script)
        for group in ('插件与 Bot', '会话', '系统'):
            self.assertIn(group, script)
        self.assertIn(".ts-row.ts-link{text-decoration:none}", script)
        # both target pages exist
        for path in ("/hosts", "/shares"):
            self.assertEqual(self.client.get(path, follow_redirects=False).status_code, 200, path)

    def test_opening_the_panel_never_leaves_a_focus_ring_on_a_row(self):
        script = self.client.get("/assets/settings.js").text
        # the panel takes the focus itself, so no row is highlighted when it opens
        self.assertIn("dialog.tabIndex = -1;", script)
        self.assertIn("dialog.focus({ preventScroll: true });", script)
        self.assertIn("element.blur();", script)
        self.assertIn(".ts-dialog{outline:none}", script)
        # keyboard users get the accent ring, not the browser's blue one
        self.assertIn(".ts-dialog button:focus-visible,.ts-dialog a:focus-visible{outline:2px solid var(--accent", script)
        self.assertNotIn("autofocus", script)

    def test_the_panel_script_is_shared_and_carries_the_markup(self):
        """The panel lives in /assets/settings.js so the console and /grid share one copy."""
        script = self.client.get("/assets/settings.js").text
        for marker in ("修改密码", "导入 / 导出", "退出登录", "/api/settings/password",
                       "/api/settings/export", "encryptBundle", "decryptBundle", "PBKDF2", "AES-GCM",
                       "导出密码至少 6 位", "密码不对，或者文件被改过"):
            self.assertIn(marker, script)
        # Each menu destination has a single corresponding detail page.
        for name in ("theme", "session", "direct", "harness", "child", "tunnel",
                     "plugin", "bots", "mail", "pw", "io"):
            self.assertEqual(script.count(f'aria-controls="ts-{name}-panel"'), 1)
            self.assertEqual(script.count(f'id="ts-{name}-panel"'), 1)
        self.assertIn("/api/system/addresses", script)
        self.assertIn('id="ts-direct-panel"', script)
        # Chat 的交互显示方式在控制台内选择
        self.assertNotIn('ts-lab', script)
        self.assertNotIn('实验性', script)
        self.assertNotIn('id="ts-prompt-toggle"', script)
        self.assertNotIn('ts-pause', script)
        # 从设置进服务器管理，回来要回设置
        self.assertIn('/hosts?from=settings', script)
        # 下载线路可以自己选：默认走当前页面（CF），想走直连再打开
        self.assertIn('id="ts-transfer-direct"', script)
        self.assertIn("tmuxweb.transfer.direct", script)
        self.assertIn("data-ts-tab=\"export\"", script)
        self.assertIn("data-ts-tab=\"import\"", script)
        self.assertIn('id="ts-import-file" type="file"', script)
        self.assertIn("未选择文件", script)
        # 子节点：生成 auth key（权限 / 有效期含永久 / 范围）与添加子节点（名字 + auth key）
        for marker in ('id="ts-child-toggle"', 'id="ts-child-panel"',
                       'id="ts-child-ttl"', '<option value="0">永久</option>',
                       'id="ts-child-range"', 'id="ts-child-create"',
                       'data-policy="input"', 'data-policy="files"', 'data-policy="admin"',
                       'id="ts-child-policy-state"'):
            self.assertIn(marker, script, marker)
        # 添加子节点搬到 /hosts（和服务器管理合并），设置里不该再有它
        self.assertNotIn('id="ts-node-toggle"', script)
        self.assertIn("主机列表", script)
        # 政策：勾选既是"本机允许"也是"签给这把 key 的权限"，不再有第二个权限下拉
        self.assertIn("/api/fed/policy", script)
        self.assertNotIn('id="ts-child-scopes"', script, "权限下拉是重复的，已经去掉")
        self.assertIn("function policyScopes()", script)
        self.assertIn("/api/fed/tokens", script)
        self.assertIn("/api/fed/policy", script)
        # key 后面带上"本机被访问到的地址"，父节点只填名字 + 一串就够
        self.assertIn("made.token}@${location.origin}", script)

    def test_the_hosts_page_owns_child_node_management(self):
        page = self.client.get("/hosts").text
        # 从设置进来的，返回链接要回设置（回到控制台再自动把设置打开）
        self.assertIn("from==='settings'", page)
        self.assertIn('/?settings=1', page)
        self.assertIn("服务器管理", page)
        for marker in ('id="child-name"', 'id="child-key"', 'id="child-prefer"',
                       'id="child-add"', 'id="child-list"', "/api/fed/nodes"):
            self.assertIn(marker, page, marker)
        # 子节点卡片上的 测试 / 删除 / 改线路 必须绑在 #child-list 上，
        # 之前挂在 SSH 列表的 #list 上，点了一点反应都没有
        self.assertIn('$("child-list").onclick', page)

    def test_every_page_with_a_settings_button_loads_it(self):
        for path in ("/", "/grid"):
            page = self.client.get(path).text
            self.assertIn('id="settings-open"', page, path)
            self.assertNotIn('action="/logout"', page, path)   # logging out moved into the panel
        self.assertIn('/assets/settings.js', self.client.get("/grid").text)
        # the console loads it through the bundle now
        self.assertIn('/assets/console.bundle.js?v=', self.client.get("/").text)
        self.assertIn("TmuxSettings", self.client.get("/assets/console.bundle.js").text)

    def test_the_settings_panel_can_change_the_password_and_log_out(self):
        script = self.client.get("/assets/settings.js").text
        for marker in ("'ts-dialog'", 'id="ts-pw-current"', 'id="ts-pw-new"',
                       'id="ts-pw-confirm"', 'data-ts-export', 'id="ts-logout"',
                       "fetch('/logout'", "location.href = '/login'"):
            self.assertIn(marker, script)
        page = self.client.get("/").text
        footer = page[page.index('<footer class="side-foot">'):]
        self.assertIn("settings-open", footer[:footer.index("</footer>")])

if __name__ == "__main__":
    unittest.main()
