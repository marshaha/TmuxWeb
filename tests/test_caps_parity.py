"""Structured/terminal capability declaration parity.

Unified Chat caps (0.130.0) are one isomorphic dict per surface -- pane
(terminal), muse, dsh -- and clients (Web CAP_KEYS, iOS ChatCapabilities)
gate UI on those fields only. The declaration is copied in six places
(server pane row, muse plugin, muse-link daemon, dsh plugin, Web
templates, iOS models); a key added in one copy and missed in another
renders a dead button on one variant and hides a live one on another.
Multiface caps are likewise declared by the ACP owners (kimi/claude,
agy inherits kimi) and again in the pane row, and decoded by iOS.

AST/text only: no imports, no I/O, so this runs in any shard.
"""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CANONICAL = ("terminal", "transcript", "translate", "share",
             "handoff_source", "handoff_target", "model_label",
             "model_switch", "attachments", "files", "queue",
             "interrupt", "prompt_card", "rename", "archive")


def tree_of(path):
    return ast.parse((ROOT / path).read_text())


def literal(node):
    return ast.literal_eval(node)


def module_assign(path, name):
    for node in tree_of(path).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name
                for t in node.targets):
            return node.value
    raise AssertionError(f"{name} not found in {path}")


def dict_literal(node):
    """Dict node with constant keys -> {key: literal-or-None}."""
    out = {}
    for key, value in zip(node.keys, node.values):
        if key is None:
            continue  # **spread
        out[literal(key)] = (literal(value)
                             if isinstance(value, (ast.Constant, ast.List))
                             else None)
    return out


def find_capabilities_dict(path):
    """First ``capabilities={...}`` keyword dict with a terminal key."""
    for node in ast.walk(tree_of(path)):
        if isinstance(node, ast.keyword) and node.arg == "capabilities" \
                and isinstance(node.value, ast.Dict):
            caps = dict_literal(node.value)
            if "terminal" in caps:
                return caps
    raise AssertionError(f"capabilities dict not found in {path}")


def pane_capabilities():
    """(keys, multiface branch dicts) from pane_metadata's assignment."""
    for node in ast.walk(tree_of("tmux_web.py")):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict) \
                and any(isinstance(t, ast.Subscript)
                        and isinstance(t.slice, ast.Constant)
                        and t.slice.value == "capabilities"
                        for t in node.targets):
            caps = dict_literal(node.value)
            multiface = None
            for key, value in zip(node.value.keys, node.value.values):
                if key is not None and literal(key) == "multiface":
                    multiface = value
            branches = [dict_literal(n) for n in ast.walk(multiface)
                        if isinstance(n, ast.Dict)
                        and "faces" in dict_literal(n)]
            return caps, branches
    raise AssertionError("pane capabilities assignment not found")


def owner_caps(path):
    for node in tree_of(path).body:
        if isinstance(node, ast.ClassDef) and node.name == "Owner":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "caps":
                    for stmt in item.body:
                        if isinstance(stmt, ast.Return):
                            return dict_literal(stmt.value)
    raise AssertionError(f"Owner.caps not found in {path}")


def js_caps():
    src = (ROOT / "web/assets/console-app.js").read_text()
    keys = re.search(r"const CAP_KEYS=\[([^\]]+)\]", src).group(1)
    keys = tuple(re.findall(r"'([a-z_]+)'", keys))
    templates = {}
    for name in ("muse", "dsh", "workbuddy"):
        body = re.search(name + r":\{([^}]+)\}", src).group(1)
        templates[name] = {k: v == "true" for k, v in
                           re.findall(r"([a-z_]+):(true|false)", body)}
    return keys, templates


def swift_coding_keys(path, struct_name):
    src = (ROOT / path).read_text()
    start = src.index(f"struct {struct_name}")
    block = src[start:start + 6000]
    # Nested structs (Multifaced inside Capabilities) declare their own
    # CodingKeys first; pick the enum that mentions a distinguishing key.
    enums = re.findall(r"enum CodingKeys[^{]*\{([^}]+)\}", block, re.S)
    marker = "faces" if struct_name == "Multifaced" else "transcript"
    enum_body = next((e for e in enums if marker in e), enums[0])
    keys = []
    for case in re.findall(r"case ([^\n]+)", enum_body):
        for part in case.split(","):
            part = part.strip()
            if not part:
                continue
            if "=" in part:
                keys.append(part.split("=", 1)[1].strip().strip('"'))
            else:
                # camelCase case name -> snake_case wire name
                keys.append(re.sub(r"(?<!^)(?=[A-Z])", "_", part).lower())
    return keys


class CapsParityTests(unittest.TestCase):
    def test_canonical_keys_match_muse_plugin(self):
        keys = literal(module_assign("plugins/muse/plugin.py",
                                     "CHAT_CAP_KEYS"))
        self.assertEqual(tuple(keys), CANONICAL)
        server = dict_literal(module_assign("plugins/muse/plugin.py",
                                            "_SERVER_CAPS"))
        self.assertLessEqual(set(server), set(CANONICAL))
        self.assertTrue(all(server.values()),
                        "server caps are always-on surfaces")

    def test_daemon_and_dsh_declare_exactly_canonical(self):
        daemon = dict_literal(module_assign(
            "clients/muse-link/daemon.py", "CHAT_CAPABILITIES"))
        self.assertEqual(set(daemon), set(CANONICAL))
        self.assertTrue(all(isinstance(v, bool) for v in daemon.values()))
        self.assertFalse(daemon["terminal"],
                         "structured chat has no terminal")
        dsh = find_capabilities_dict("plugins/dsh/plugin.py")
        self.assertEqual(set(dsh), set(CANONICAL))
        self.assertTrue(all(isinstance(v, bool) for v in dsh.values()))
        self.assertFalse(dsh["terminal"])

    def test_pane_caps_cover_canonical_plus_terminal_extras(self):
        caps, _branches = pane_capabilities()
        self.assertLessEqual(set(CANONICAL), set(caps),
                             "pane row must declare every canonical cap")
        self.assertEqual(set(caps) - set(CANONICAL),
                         {"relay", "native_form", "multiface"},
                         "pane-only caps stay this explicit set")
        self.assertIs(caps["terminal"], True,
                      "a pane always has a terminal face")

    def test_muse_chat_capabilities_forces_terminal_off(self):
        # A daemon declaring terminal=true must not resurrect a terminal
        # button for a chat that has none.
        src = (ROOT / "plugins/muse/plugin.py").read_text()
        self.assertIn('caps["terminal"] = False', src)

    def test_web_keys_and_templates_match_server(self):
        keys, templates = js_caps()
        self.assertEqual(keys, CANONICAL)
        daemon = dict_literal(module_assign(
            "clients/muse-link/daemon.py", "CHAT_CAPABILITIES"))
        self.assertEqual(templates["muse"], daemon,
                         "Web muse template must mirror daemon caps")
        self.assertEqual(templates["dsh"],
                         find_capabilities_dict("plugins/dsh/plugin.py"),
                         "Web dsh template must mirror dsh caps")
        workbuddy = dict_literal(module_assign(
            "plugins/workbuddy/plugin.py", "CAPABILITIES"))
        self.assertEqual(set(workbuddy), set(CANONICAL))
        self.assertFalse(workbuddy["terminal"])
        self.assertEqual(templates["workbuddy"], workbuddy,
                         "Web workbuddy template must mirror plugin caps")

    def test_ios_decodes_every_canonical_cap(self):
        keys = swift_coding_keys("clients/ios/TmuxWeb/APIClient+DSH.swift",
                                 "ChatCapabilities")
        self.assertEqual(set(keys), set(CANONICAL))
        pane_keys = swift_coding_keys("clients/ios/TmuxWeb/Models.swift",
                                      "Capabilities")
        self.assertLessEqual(set(CANONICAL) | {"multiface"},
                             set(pane_keys),
                             "iOS pane caps must decode canonical+multiface")

    def test_multiface_declaration_consistent(self):
        kimi = owner_caps("kimi_acp.py")
        claude = owner_caps("claude_chat.py")
        self.assertEqual(kimi, claude,
                         "structured owners declare identical multiface caps")
        # agy inherits kimi's Owner, so it declares the same caps.
        agy = tree_of("agy_acp.py")
        imported = any(isinstance(n, ast.ImportFrom)
                       and n.module == "kimi_acp"
                       and any(a.name == "Owner" for a in n.names)
                       for n in agy.body)
        self.assertTrue(imported, "agy must inherit kimi Owner caps")
        _caps, branches = pane_capabilities()
        self.assertEqual(len(branches), 3,
                         "structured / codex-shared / terminal branches")
        for branch in branches:
            self.assertEqual(set(branch),
                             (set(kimi) - {"multiface"}) | {"attach"},
                             "pane multiface = owner caps + attach")
            self.assertEqual(branch["faces"], ["web", "ios", "terminal"])
            self.assertEqual(branch["terminal"], "control")
        ios_keys = swift_coding_keys("clients/ios/TmuxWeb/Models.swift",
                                     "Multifaced")
        self.assertEqual(set(ios_keys),
                         (set(kimi) - {"multiface"}) | {"attach"},
                         "iOS Multifaced must decode every declared field")


if __name__ == "__main__":
    unittest.main()
