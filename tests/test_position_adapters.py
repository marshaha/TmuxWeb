"""Adversarially similar stale frames must not enable positioning in a foreground TUI."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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

    def test_foreground_is_verified_with_ps_where_there_is_no_proc(self):
        """macOS: every menu on a Mac host used to be read-only, its process could not be checked."""
        from types import SimpleNamespace
        from unittest.mock import patch
        table = {"9649": "9649  9692 ttys003  Ss   Mon Dec  7 01:02:03 2026\n",       # the pane's shell
                 "9692": "9692  9692 ttys003  S+   Fri Dec 11 05:06:07 2026\n"}       # the agent in front
        calls = []
        def ps(argv, **kwargs):
            calls.append((argv, kwargs["env"]))
            return SimpleNamespace(stdout=table.get(argv[-1], ""))
        missing = Path("/nonexistent-proc")
        with patch.object(runtime_identity.sys, "platform", "darwin"), patch.object(runtime_identity.subprocess, "run", ps):
            self.assertEqual(runtime_identity.foreground_stamp("9649", root=missing), "9692/Fri Dec 11 05:06:07 2026")
            self.assertEqual(calls[0][0][:2] + calls[0][0][-2:], ["/bin/ps", "-o", "-p", "9649"])
            self.assertEqual(calls[0][1]["TZ"], "UTC")
            table["9692"] = "9692  9692 ttys004  S+   Fri Dec 11 05:06:07 2026\n"   # another terminal's group
            self.assertEqual(runtime_identity.foreground_stamp("9649", root=missing), "")
            table["9649"] = "9649  9692 ??       Ss   Mon Dec  7 01:02:03 2026\n"   # no terminal
            self.assertEqual(runtime_identity.foreground_stamp("9649", root=missing), "")
            self.assertEqual(runtime_identity.foreground_stamp("1234", root=missing), "")  # gone
        with patch.object(runtime_identity.subprocess, "run", ps):                           # Linux never asks ps
            self.assertEqual(runtime_identity.foreground_stamp("9649", root=missing), "")

    def test_agent_behind_a_shell_wrapper_is_found_in_the_foreground_group(self):
        natives = {"kimi": {"kimi", "kimi-code"}, "claude": {"claude"}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("zsh", "kimi-code", "vim"):
                (root / name).touch()
            def proc(pid, group, fg, exe, children="", comm=None, tty="8"):
                path = root / pid
                (path / "task" / pid).mkdir(parents=True, exist_ok=True)
                (path / "task" / pid / "children").write_text(children)
                fields = ["S", "1", group, "1", tty, fg] + ["0"] * 13 + ["1000"]
                (path / "stat").write_text(pid + " (x) " + " ".join(fields))
                (path / "cmdline").write_bytes(exe.encode() + b"\0")
                (path / "comm").write_text((comm or exe) + "\n")
                if (path / "exe").is_symlink():
                    (path / "exe").unlink()
                (path / "exe").symlink_to(root / exe)
            proc("8", "8", "8", "zsh", "9")            # zsh -c 'kimi; ...' is the pane itself
            proc("9", "8", "8", "kimi-code", "10")
            proc("10", "8", "8", "kimi-code")          # the agent's own helper does not make it ambiguous
            name, stamp = runtime_identity.foreground("8", "zsh", natives, root=root)
            self.assertEqual(name, "kimi")
            self.assertRegex(stamp, r"^[0-9a-f]{64}$")
            self.assertIsNone(runtime_identity.foreground("8", "zsh", root=root))        # no names given: shells prove nothing
            self.assertIsNone(runtime_identity.foreground("8", "kimi", natives, root=root))
            proc("9", "8", "8", "vim")                  # something else is running under the wrapper
            self.assertIsNone(runtime_identity.foreground("8", "zsh", natives, root=root))
            proc("9", "9", "8", "kimi-code")            # the agent is not in the foreground group
            self.assertIsNone(runtime_identity.foreground("8", "zsh", natives, root=root))
            proc("9", "8", "8", "kimi-code", "10")
            proc("10", "8", "8", "vim", "11")
            proc("8", "8", "8", "zsh", "9 12")
            proc("12", "8", "8", "vim", comm="claude")  # two different agents: refuse
            self.assertIsNone(runtime_identity.foreground("8", "zsh", natives, root=root))
            proc("8", "8", "8", "zsh", "9", comm="kimi")  # the wrapper itself is never the agent
            proc("9", "8", "8", "vim")
            self.assertIsNone(runtime_identity.foreground("8", "zsh", natives, root=root))

    def test_macos_reads_the_same_facts_without_proc(self):
        missing = Path("/nonexistent-proc")
        stats = {"9183": ("9183", "ttys002", "9183", "start"), "9184": ("9183", "ttys002", "9183", "start2")}
        with tempfile.TemporaryDirectory() as directory:
            images = {"9183": ("zsh", 1, ["zsh", "-c", "kimi"], lambda: {"zsh"}), "9184": ("kimi-code", 2, ["kimi-code"], lambda: {"kimi-code"})}
            with patch.object(runtime_identity.sys, "platform", "darwin"), \
                    patch.object(runtime_identity._Ps, "stat", lambda self, pid: stats.get(pid)), \
                    patch.object(runtime_identity._Ps, "children", lambda self, pid: {"9183": ["9184"]}.get(pid, [])), \
                    patch.object(runtime_identity._Ps, "image", lambda self, pid: images[pid]):
                found = runtime_identity.foreground("9183", "zsh", {"kimi": {"kimi", "kimi-code"}}, root=missing)
                self.assertEqual(found[0], "kimi")
                self.assertIsNone(runtime_identity.foreground("9183", "zsh", {"claude": {"claude"}}, root=missing))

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


class ChatFallbackTests(unittest.TestCase):
    def test_hermes_second_question_is_not_an_approval(self):
        rows = [" \x1b[1mask 2 questions", " ✓ Which provider?", "   Remote", " \x1b[1m▸ Which model?",
                "   \x1b[32m▸ 1. Blue", "     2. Green", "     3. Other (type your answer)",
                " 1/2 answered · ↑/↓ select · Enter confirm and continue · Tab/Shift+Tab switch question ·",
                " Esc/Ctrl+C cancel", "", "", "", " ─ waiting for input… │  │ 17s │ voice off"]
        menu = detect(rows, "hermes")
        self.assertTrue(menu.confirmable)
        self.assertEqual(menu.question, "Which model?")
        self.assertEqual(menu.locked, [2])
        with self.assertRaises(ValueError):
            selection.reconcile(lambda:menu, self.fail, menu.snapshot, 2, None, confirm_cache=True)

    def test_classic_hermes_multistep_with_countdown(self):
        rows = ["╭─ Hermes Agent needs your input ─────╮", "│ 2 questions │", "│ ▸ Provider? │",
                "│ ❯ 1. Local │", "│   2. Remote │", "│   3. Other (type your answer) │",
                "│ · Model? │", "╰─────╯", "↑/↓ to select, Enter to lock, Tab next question  (90s)",
                "── ❓ Provider? ──", "? ❯", "─────", "Hermes"]
        def read():
            return detect(rows, "hermes")
        keys = []
        def send(menu, key):
            selection.guarded_key_args(menu, key)
            keys.append(key)
            if key == "Down":
                rows[3], rows[4] = "│   1. Local │", "│ ❯ 2. Remote │"
                rows[8] = rows[8].replace("90s", "89s")
            return True
        selection.reconcile(read, send, read().snapshot, 1, None, confirm_cache=True)
        self.assertEqual(keys, ["Down", "Enter"])

    def test_hermes_approval_is_closed_to_partial_commands_and_free_text(self):
        lines = ["\x1b[1m⚠ approval required · Print fixture", " printf fixture", "▸ 1. Allow once",
                 "  2. Allow this session", "  3. Always allow", "  4. Deny",
                 "  5. No, and tell Hermes what to do instead",
                 "\x1b[2m↑/↓ select · Enter confirm · 1-5 quick pick · Esc/Ctrl+C deny"]
        def read(body):
            return detect([" ╔══════════╗", *[" ║ " + s + " ║" for s in body], " ╚══════════╝",
                           " ─ approval needed │  │ 15s │ voice off"], "hermes")
        menu = read(lines)
        self.assertTrue(menu.guardable and menu.confirmable)
        self.assertEqual(menu.locked, [4])
        self.assertEqual(menu.summary, "printf fixture")
        self.assertIsNone(read(lines[:1]+[" printf…"]+lines[2:]))
        self.assertIsNone(read(lines[:2]+[" lines 1–3 of 6 · press v to see the rest before choosing"]+lines[2:]))
        self.assertIsNone(read(lines[:-2]+lines[-1:]))
        self.assertIsNone(read(lines[:-1]+["type what Hermes should do instead"]))

    def test_claude_command_requires_visible_context(self):
        rows = [" \x1b[1mBash command", "   printf fixture", " Do you want to proceed?",
                " \x1b[32m❯ 1. Yes", "   2. Yes, and don't ask again this session",
                "   3. No, and tell Claude what to do differently", " \x1b[2mEsc to cancel"]
        menu = detect(rows, "claude")
        self.assertTrue(menu.guardable and menu.confirmable)
        self.assertEqual(menu.summary, "printf fixture")
        for partial in (rows[1:], rows[:1]+rows[2:], rows+["❯ input"], rows[:1]+["   partial…"]+rows[2:]):
            self.assertIsNone(detect(partial, "claude"))

    def test_kimi_review_includes_answers_and_separate_confirmation(self):
        rows = [" ──────────", " \x1b[1mquestion", "  Colors  Submit", " \x1b[1mReview your answer before submit",
                "  Q  Which color?", "  →  Green", " Ready to submit your answers?",
                "  \x1b[36m→ [1] Submit", "    \x1b[2m[2] Cancel",
                "  \x1b[2m↑↓ select  1/2 choose  ↵ confirm  ←/→/tab switch  esc cancel", " ──────────", " context: 1%"]
        menu = detect(rows, "kimi")
        self.assertTrue(menu.guardable and menu.confirmable)
        self.assertIn("Green", menu.summary)
        self.assertEqual(selection.completion_key(menu), "Enter")
        rows[5] = "  →  Not answered"
        self.assertIsNone(detect(rows,"kimi"))

    def test_generic_confirm_requires_a_known_foreground_and_unambiguous_enter(self):
        from tests.test_cursor_notice import ROWS
        for tool in ("gemini","opencode","hermes","codex","claude"):
            def sample(rows):
                return selection.inspect(viewport(rows, foreground=tool), "%4", "123", tool)
            menu = sample(ROWS)
            self.assertTrue(menu.confirmable)
            self.assertNotIn("navigation",selection.from_evidence(menu.evidence(), False))
            self.assertFalse(sample(ROWS[:3]+[ROWS[3]+" or type feedback"]+ROWS[4:]).confirmable)
            self.assertIsNone(selection.inspect(viewport(ROWS,foreground="bash"), "%4","123",tool))
