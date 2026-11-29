"""Adversarially similar stale frames must not enable positioning in a foreground TUI."""
from pathlib import Path
import tempfile
import unittest

from providers import runtime_identity
import terminal_selection as selection
from tests.test_terminal_selection import viewport


def detect(rows, program, **meta):
    return selection.inspect(viewport(rows, cursor=0, foreground=program, **meta), "%4", "123", program)


class AdapterTests(unittest.TestCase):
    def test_codex_approval_includes_command_and_needs_active_footer(self):
        rows = [" \x1b[1mWould you like to run the following command?\x1b[0m", "  Reason: fixture",
                "  $ printf fixture", "› 1. Yes, proceed (y)",
                "  2. No, and tell Codex what to do differently (esc)",
                "  \x1b[2mPress enter to confirm or esc to cancel"]
        menu = detect(rows, "codex", x=95)
        self.assertIn("$ printf fixture", menu.summary)
        self.assertEqual(menu.selected, 0)
        self.assertNotEqual(menu.identity, detect([*rows[:2], "  $ printf changed", *rows[3:]], "codex").identity)
        self.assertIsNone(detect([*rows, "› Type a message"], "codex"))
        self.assertIsNone(detect([rows[0].strip("\x1b"), *rows[1:]], "claude"))
        self.assertIsNone(detect([*rows[:3], "  1. Yes, proceed (y)", *rows[4:]], "codex"))
        self.assertIsNone(detect([*rows[:2], "  $ printf \u202efixture", *rows[3:]], "codex"))

    def test_codex_question_footer_wrap_and_notes_editor(self):
        rows = ["  \x1b[2mQuestion 2/2 (1 unanswered)", "  \x1b[36mEngine?", "  \x1b[1m› 1. local    Local.",
                "    2. remote    Remote.", "    3. None of the above  Optionally, add details in notes", "           (tab).",
                "  \x1b[1mtab to add notes | enter to submit all", "  ←/→ to navigate questions | esc to interrupt"]
        menu = detect(rows, "codex")
        self.assertEqual(menu.labels, ["local", "remote", "None of the above"])
        self.assertEqual(menu.descriptions[-1], "Optionally, add details in notes (tab).")
        self.assertIsNone(detect(rows[:-1], "codex"))
        self.assertIsNone(detect([*rows[:-2], "  › Add notes", "  tab or esc to clear notes | enter to submit all"], "codex"))
        self.assertIsNone(detect([rows[0].replace("2/2", "3/2"), *rows[1:]], "codex"))

    def test_changing_claude_tabs_or_question_changes_identity(self):
        rows = ["─────────", "\x1b[107m ☐ Engine \x1b[49m", " \x1b[1mChoose an engine?\x1b[0m",
                "❯ 1. First", "     Local", "  2. Second", "     Remote", "  3. Type something.",
                "─────────", "  4. Chat about this", "\x1b[2mEnter to select · ↑/↓ to navigate · Esc to cancel"]
        menu = detect(rows, "claude")
        self.assertEqual(menu.labels, ["First", "Second", "Type something."])
        self.assertEqual(menu.descriptions, ["Local", "Remote", ""])
        next_tab = [rows[0], rows[1].replace("Engine", "Target"), *rows[2:]]
        self.assertNotEqual(menu.identity, detect(next_tab, "claude").identity)
        for bad in (rows[:-1], rows + ["❯ "], [*rows[:5], "❯ 2. Second", *rows[6:]],
                    [*rows[:7], "  3. Retry", *rows[8:]], [*rows[:8], "─────────", "  3. Chat about this", rows[-1]]):
            with self.subTest(frame=bad):
                self.assertIsNone(detect(bad, "claude"))

    def test_hermes_uses_expanded_question_and_documented_keyboard_mode(self):
        rows = ["  \x1b[1mask 2 questions", " \x1b[1m▸ Colors?", "   \x1b[32m▸ [ ] 1. Blue",
                "     [x] 2. Green", "     3. Other (type your answer)", " · Engine?",
                "  0/2 answered · Space toggle · ↑/↓ select · Enter lock answer · "
                "Tab/Shift+Tab switch question · Esc/Ctrl+C cancel", " ─ waiting for input…"]
        menu = detect(rows, "hermes")
        self.assertEqual((menu.question, menu.checked, menu.locked), ("Colors?", [False, True, False], [2]))
        self.assertIsNone(detect([*rows[:6], rows[6].replace("Space toggle · ", ""), rows[7]], "hermes"))
        self.assertIsNone(detect([*rows, "? ❯"], "hermes"))
        self.assertIsNone(detect([*rows[:2], rows[2].replace("▸", " "), *rows[3:]], "hermes"))

    def test_kimi_approval_retains_command_and_disables_feedback_text(self):
        rows = [" ──────────", " \x1b[1m▶ Run this command?", " Fixture directory", " $ printf hello",
                "  ▶ 1. Approve once", "    2. Approve for this session", "    3. Reject",
                "    4. Reject with feedback", "  \x1b[2m↑/↓ select · 1/2/3/4 choose · ↵ confirm",
                " ──────────", " cwd", " context: 1%"]
        menu = detect(rows, "kimi")
        self.assertEqual(menu.locked, [3])
        self.assertIn("printf hello", menu.summary)
        self.assertIsNone(detect([*rows[:3], " no command", *rows[4:]], "kimi"))
        self.assertIsNone(detect([*rows[:5], "    2. Something else", *rows[6:]], "kimi"))
        self.assertIsNone(detect([*rows, "$ "], "kimi"))


class RuntimeIdentityTests(unittest.TestCase):
    def test_script_must_be_the_entry_point(self):
        entry = "/opt/lib/hermes-agent/ui-tui/dist/entry.js"
        self.assertEqual(runtime_identity.program("node", ["node", "--enable-source-maps", entry]), "hermes")
        for args in (["node", "-e", entry], ["node", "/tmp/other.js", entry], ["node", entry + ".old"]):
            self.assertIsNone(runtime_identity.program("node", args))
        self.assertIsNone(runtime_identity.program("python3", ["python3", "-c", "/venv/bin/kimi"]))
        self.assertEqual(runtime_identity.program("python3", ["python3", "-I", "-m", "kimi_cli"]), "kimi")

    def test_linux_foreground_group_and_unambiguous_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exe = root / "node"
            exe.touch()
            entry = "/opt/lib/hermes-agent/ui-tui/dist/entry.js"
            def proc(pid, group, fg, children="", argv=None, tty="8"):
                path = root / pid
                (path / "task" / pid).mkdir(parents=True, exist_ok=True)
                (path / "task" / pid / "children").write_text(children)
                fields = ["S", "1", group, "1", tty, fg] + ["0"] * 13 + ["1000"]
                (path / "stat").write_text(pid + " (a ) process) " + " ".join(fields))
                (path / "cmdline").write_bytes(b"\0".join(a.encode() for a in (argv or ["node", entry])))
                if not (path / "exe").exists():
                    (path / "exe").symlink_to(exe)
            proc("8", "8", "10")
            proc("10", "10", "10", "11")
            proc("11", "11", "10")
            self.assertEqual(runtime_identity.foreground_stamp("8", root=root), "10/1000")
            name, stamp = runtime_identity.foreground("8", "node", root=root)
            self.assertEqual(name, "hermes")
            self.assertRegex(stamp, r"^[0-9a-f]{64}$")
            proc("11", "10", "10")
            self.assertIsNone(runtime_identity.foreground("8", "node", root=root))
            proc("10", "10", "10", argv=["node", "/tmp/custom.js", entry])
            self.assertIsNone(runtime_identity.foreground("8", "node", root=root))
            proc("10", "10", "10", tty="22")
            self.assertIsNone(runtime_identity.foreground("8", "node", root=root))
