"""改名契约（0.215.0）：用户可见文案「主机与直连」→「主机管理」、
「联邦」→「子节点」。内部标识符/文件名/协议字段（federation.py、
fed_*、kind=fed、federation 路由键）不改；CHANGELOG 历史条目不改。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read(rel):
    return (ROOT / rel).read_text()


class RenameContractTests(unittest.TestCase):
    def test_ios_visible_copy(self):
        swift = "\n".join(
            p.read_text()
            for p in sorted((ROOT / "clients/ios/TmuxWeb").rglob("*.swift")))
        self.assertNotIn("主机与直连", swift)
        self.assertNotIn("联邦", swift)
        self.assertIn('title: "主机管理"', swift)
        self.assertIn('case federation = "子节点"', swift)
        self.assertIn("子节点令牌", swift)
        self.assertIn('"federation": "子节点"', swift)

    def test_web_visible_copy(self):
        web = read("web/hosts.html") + "\n".join(
            p.read_text()
            for p in sorted((ROOT / "web/assets").glob("*.js")))
        self.assertNotIn("主机与直连", web)
        self.assertNotIn("联邦", web)
        self.assertNotIn("子节点子节点", web)
        self.assertIn("主机管理", web)
        self.assertIn("<span>子节点</span>", web)
        self.assertIn("federation:'子节点'", web)
        self.assertIn("此子节点连接只读", web)

    def test_docs_visible_copy(self):
        docs = [ROOT / "README.md", ROOT / "TESTING.md",
                ROOT / "clients/ios/PARITY.md",
                *sorted((ROOT / "docs").rglob("*.md"))]
        for path in docs:
            text = path.read_text()
            self.assertNotIn("联邦", text, str(path))
            self.assertNotIn("主机与直连", text, str(path))
            self.assertNotIn("子节点子节点", text, str(path))
        self.assertIn("多主机与子节点授权", read("README.md"))

    def test_server_detail_copy(self):
        for rel in ("tmux_web.py", "tmuxweb/shared_chats.py"):
            for line in read(rel).splitlines():
                if "HTTPException" in line or "PermissionError" in line \
                        or "detail=" in line:
                    self.assertNotIn("联邦", line, f"{rel}: {line}")
        server = read("tmux_web.py")
        for text in ("的子节点", "该子节点已停用",
                     "无权读取子节点窗格技能",
                     "子节点暂时无法提供技能目录",
                     "子节点窗格只有 HTTP 接口"):
            self.assertIn(text, server)

    def test_internal_identifiers_unchanged(self):
        self.assertTrue((ROOT / "federation.py").exists())
        self.assertTrue((ROOT / "docs/federation.md").exists())
        console = read("web/assets/console-app.js")
        self.assertIn("host.kind==='fed'", console)
        self.assertIn("federation:'子节点'", console)
        self.assertIn("fed_nodes", read("tmux_web.py"))


if __name__ == "__main__":
    unittest.main()
