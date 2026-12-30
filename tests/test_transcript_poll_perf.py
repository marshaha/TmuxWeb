"""Unchanged transcript poll validation: single-pane lookup short-circuit.

The poll used to validate through list-panes -a (every pane parsed, every
provider resolved) before the signature cache was even consulted, so an
unchanged reply paid for the whole host. Local chat_pane is the twin of
the remote SSHRunner.chat_pane: one display-message, same pane dict.
"""
import unittest
from unittest import mock

import tmux_web
from tmux_web import FIELD_SEPARATOR as SEP, TmuxBackend, TmuxError


def pane_line(pane_id="%7", command="zsh", pid="4242", name="my chat",
              bot_chat="", sleep="", gateway=""):
    return SEP.join([pane_id, "s:0.0", "s", "0", "win", "0", command,
                     "title", "/work/repo", "1", "120", "40", "1700000000",
                     pid, "", name, bot_chat, sleep, gateway])


class LocalChatPaneTests(unittest.TestCase):
    def backend(self, lines, table=None):
        backend = TmuxBackend()
        calls = []

        def fake_run(*args, input_bytes=None, timeout=None):
            calls.append(args)
            if args[0] == "list-panes":
                return "\n".join(lines) + "\n"
            if args[0] == "display-message":
                target = args[args.index("-t") + 1]
                for line in lines:
                    if line.split(SEP)[0] == target:
                        return line + "\n"
                raise TmuxError("can't find pane: %s" % target)
            raise AssertionError(args)

        backend._run = fake_run
        table = table if table is not None else {
            "4242": ("1", "-zsh"), "4243": ("4242", "claude --resume abc")}
        patcher = mock.patch.object(tmux_web, "local_process_table",
                                    return_value=dict(table))
        self.addCleanup(patcher.stop)
        self.table_calls = patcher.start()
        return backend, calls

    def test_chat_pane_matches_validate_pane_without_listing(self):
        lines = [pane_line("%1", "codex", "1111", "other"),
                 pane_line("%7", "zsh", "4242", "my chat", bot_chat="bot-1")]
        backend, calls = self.backend(lines)
        expected = backend.validate_pane("%7")
        calls.clear()
        pane = backend.chat_pane("%7")
        self.assertEqual(pane, expected)
        self.assertEqual([c[0] for c in calls], ["display-message"])
        # Shell-wrapped agent: provider and custom name survive the shortcut.
        self.assertEqual(pane["provider"], "claude")
        self.assertEqual(pane["custom_name"], "my chat")
        self.assertEqual(pane["bot_chat"], "bot-1")
        self.assertEqual(pane["pane_pid"], "4242")

    def test_chat_pane_known_command_skips_process_table(self):
        backend, _calls = self.backend([pane_line(command="claude")])
        pane = backend.chat_pane("%7")
        self.assertEqual(pane["provider"], "claude")
        self.table_calls.assert_not_called()

    def test_chat_pane_sleep_owner_skips_process_table(self):
        backend, _calls = self.backend(
            [pane_line(command="zsh", sleep="kimi/session-abc123")])
        pane = backend.chat_pane("%7")
        self.assertEqual(pane["provider"], "kimi")
        self.assertEqual(pane["sleep_session"], "session-abc123")
        self.table_calls.assert_not_called()

    def test_chat_pane_pane_reuse_reports_new_pid(self):
        # Same pane id, new generation: the fresh pid is what invalidates
        # the signature cache entry keyed on the old pid.
        backend, _calls = self.backend([pane_line(pid="9999")],
                                       table={"9999": ("1", "codex")})
        pane = backend.chat_pane("%7")
        self.assertEqual(pane["pane_pid"], "9999")
        self.assertEqual(pane["provider"], "codex")

    def test_chat_pane_missing_or_invalid(self):
        backend, calls = self.backend([pane_line("%1")])
        with self.assertRaises(TmuxError):
            backend.chat_pane("%7")
        with self.assertRaises(TmuxError):
            backend.chat_pane("not-a-pane")
        self.assertEqual([c[0] for c in calls], ["display-message"])

    def test_list_panes_lazy_table_only_when_needed(self):
        backend, _calls = self.backend(
            [pane_line("%1", "claude", "1111"), pane_line("%2", "codex", "2222")])
        panes = backend.list_panes()
        self.assertEqual([p["provider"] for p in panes], ["claude", "codex"])
        self.table_calls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
