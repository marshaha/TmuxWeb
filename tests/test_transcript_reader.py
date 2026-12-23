import json
import sqlite3
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

import transcript_reader


class ClassifyCommandTests(unittest.TestCase):
    def test_macos_restart_finds_only_the_panes_cli(self):
        table = transcript_reader.parse_process_table("120 1 sh\n121 120 /opt/bin/kimi --session original-id\n122 1 codex resume other-id")
        provider, argv = transcript_reader.agent_argv_from_table("120", table)
        self.assertEqual((provider, transcript_reader.explicit_resume_id(provider, argv)), ("kimi", "original-id"))

    def test_known_agent_commands_map_to_providers(self):
        for command, provider in [
            ("claude", "claude"), ("codex", "codex"), ("kimi", "kimi"),
            ("python", "hermes"), ("python3", "hermes"), ("hermes", "hermes"),
        ]:
            self.assertEqual(transcript_reader.provider_for_command(command), provider, command)

    def test_non_agent_commands_have_no_provider(self):
        for command in ("zsh", "bash", "vim", "./myrem", "sudo", "", None):
            self.assertIsNone(transcript_reader.provider_for_command(command), command)


class ProcessTreeDetectionTests(unittest.TestCase):
    """前台命令是 shell 时说“这不是 agent”会漏掉被 shell 包着跑的 codex(#92)。"""

    TABLE = (
        "  100   1 zsh\n"
        "  101 100 node /opt/homebrew/lib/node_modules/@openai/codex/bin/codex.js resume\n"
        "  102 101 /usr/bin/sandbox-exec -p profile -- bash -lc ls\n"
        "  200   1 -zsh\n"
        "  201 200 vim notes.md\n"
    )

    def setUp(self):
        self.table = transcript_reader.parse_process_table(self.TABLE)

    def test_parse_process_table_keeps_argv(self):
        self.assertEqual(self.table["101"][0], "100")
        self.assertIn("codex.js", self.table["101"][1])

    def test_a_shell_pane_with_a_codex_child_is_codex(self):
        pane = {"command": "zsh", "pane_pid": "100", "session": "codexrt195"}
        self.assertEqual(transcript_reader.provider_for_pane(pane, self.table), "codex")

    def test_grandchildren_count_too(self):
        pane = {"command": "zsh", "pane_pid": "100"}
        self.assertEqual(transcript_reader.provider_for_pane(pane, self.table), "codex")

    def test_a_plain_shell_stays_unknown(self):
        pane = {"command": "zsh", "pane_pid": "200", "session": "codex-old"}
        # 名字里带 codex 也不算数：只认真正在跑的进程
        self.assertIsNone(transcript_reader.provider_for_pane(pane, self.table))

    def test_the_root_process_itself_can_be_the_agent(self):
        # tmux new-session 'claude …' runs the agent as the pane root, with
        # no wrapping shell above it; the tree walk must not skip the root
        table = transcript_reader.parse_process_table(
            "  300   1 bash /tmp/bin/claude --resume 11111111-2222-3333-4444-555555555555\n"
            "  301 300 sleep 60\n")
        pane = {"command": "bash", "pane_pid": "300"}
        self.assertEqual(transcript_reader.provider_for_pane(pane, table), "claude")

    def test_a_real_agent_command_wins_without_any_table(self):
        self.assertEqual(transcript_reader.provider_for_pane({"command": "claude"}), "claude")


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.home = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def write_claude(self, cwd="/work/repo", session="11111111-2222-3333-4444-555555555555"):
        project = self.home / ".claude" / "projects" / cwd.replace("/", "-")
        project.mkdir(parents=True, exist_ok=True)
        events = [
            {"type": "user", "uuid": "u1", "message": {"content": [{"type": "text", "text": "问题"}]}},
            {"type": "assistant", "uuid": "a1", "message": {"content": [{"type": "text", "text": "回答"}]}},
            {"type": "user", "uuid": "u2", "isCompactSummary": True,
             "message": {"content": [{"type": "text", "text": "compacted"}]}},
            {"type": "user", "uuid": "u3", "message": {"content": [{"type": "text", "text": "<local-command-x>"}]}},
        ]
        path = project / f"{session}.jsonl"
        path.write_text("".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events))
        return path

    def test_claude_transcript_uses_title_match_and_skips_compact_and_notices(self):
        self.write_claude()
        result = transcript_reader.read_transcript("claude", "/work/repo", "问题", 20, home=self.home)
        self.assertEqual(result["provider"], "claude")
        self.assertEqual([(item["role"], item["text"]) for item in result["messages"]],
                         [("user", "问题"), ("assistant", "回答")])
        self.assertGreater(result["mtime"], 0)

    def test_claude_transcript_prefers_resume_hint_over_title(self):
        self.write_claude()
        hint = "99999999-8888-7777-6666-555555555555"
        self.write_claude(session=hint)
        result = transcript_reader.read_transcript("claude", "/work/repo", "unrelated", 5,
                                                  home=self.home, hint=hint)
        self.assertEqual(result["session_id"], hint)

    def test_claude_transcript_uses_screen_probe_when_title_is_ambiguous(self):
        path = self.write_claude()
        self.write_claude(session="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        probe = "this line only appears in the first session buffer"
        with path.open("a") as handle:
            handle.write(json.dumps({"type": "user", "uuid": "u9",
                                     "message": {"content": [{"type": "text", "text": probe}]}}) + "\n")
        result = transcript_reader.read_transcript(
            "claude", "/work/repo", "", 5, home=self.home, screen=lambda: "header\n" + probe + "\n",
        )
        self.assertEqual(result["session_id"], path.stem)

    def test_codex_transcript_from_session_index(self):
        sessions = self.home / ".codex" / "sessions" / "2026" / "01"
        sessions.mkdir(parents=True)
        session_id = "0199aaaa-bbbb-cccc-dddd-eeeeffff0000"
        path = sessions / f"rollout-{session_id}.jsonl"
        records = [
            {"type": "session_meta", "payload": {"id": session_id, "cwd": "/work/repo"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "id": "m1",
                                                  "content": [{"type": "input_text", "text": "问题"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "id": "m2",
                                                  "content": [{"type": "output_text", "text": "回答"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "id": "m2",
                                                  "content": [{"type": "output_text", "text": "重复"}]}},
        ]
        path.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records))
        (self.home / ".codex" / "session_index.jsonl").write_text(
            json.dumps({"id": session_id, "thread_name": "Review"}) + "\n"
        )
        result = transcript_reader.read_transcript("codex", "/other", "Review | repo", 10, home=self.home)
        self.assertEqual(result["session_id"], session_id)
        self.assertEqual([item["id"] for item in result["messages"]], ["m1", "m2"])

    def test_codex_transcript_prefers_the_resume_hint(self):
        """`codex resume <id>` is the pane's own answer; title/cwd are guesses."""
        sessions = self.home / ".codex" / "sessions"
        sessions.mkdir(parents=True)
        wanted = "0199bbbb-1111-2222-3333-444455556666"
        decoy = "0199aaaa-9999-8888-7777-666655554444"
        for session_id, text in ((decoy, "隔壁会话"), (wanted, "本 pane 的问题")):
            path = sessions / f"rollout-2026-01-01T00-00-00-{session_id}.jsonl"
            path.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in [
                {"type": "session_meta", "payload": {"id": session_id, "cwd": "/work/repo"}},
                {"type": "response_item", "payload": {"type": "message", "role": "user", "id": "m1",
                                                      "content": [{"type": "input_text", "text": text}]}},
            ]))
        # decoy 更新，标题索引也指向 decoy：只有 hint 能把它们掰回来
        (self.home / ".codex" / "session_index.jsonl").write_text(
            json.dumps({"id": decoy, "thread_name": "Review"}) + "\n")
        result = transcript_reader.read_transcript("codex", "/work/repo", "Review | repo", 10,
                                                  home=self.home, hint=wanted)
        self.assertEqual(result["session_id"], wanted)
        self.assertEqual(result["messages"][0]["text"], "本 pane 的问题")

    def test_hermes_transcript_reads_read_only_database(self):
        hermes = self.home / ".hermes"
        hermes.mkdir()
        connection = sqlite3.connect(hermes / "state.db")
        with connection:
            connection.execute("CREATE TABLE sessions (id TEXT, source TEXT, cwd TEXT, "
                               "started_at REAL, last_activity_at REAL)")
            connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, "
                               "role TEXT, content TEXT, timestamp TEXT, active INTEGER)")
            connection.execute("INSERT INTO sessions VALUES ('s1','cli','/work/repo',1,2)")
            connection.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?)", [
                (1, "s1", "user", "问题", "t1", 1),
                (2, "s1", "assistant", "", "t2", 1),
                (3, "s1", "assistant", "旧回答", "t3", 0),
                (4, "s1", "assistant", "回答", "t4", 1),
            ])
        connection.close()
        result = transcript_reader.read_transcript("hermes", "/work/repo", "", 10, home=self.home)
        self.assertEqual([item["text"] for item in result["messages"]], ["问题", "回答"])

    def test_hermes_prefers_the_session_that_has_messages(self):
        """A fresh empty session row must not shadow the live conversation."""
        hermes = self.home / ".hermes"
        hermes.mkdir()
        connection = sqlite3.connect(hermes / "state.db")
        with connection:
            connection.execute("CREATE TABLE sessions (id TEXT, source TEXT, cwd TEXT, "
                               "started_at REAL, last_activity_at REAL)")
            connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, "
                               "role TEXT, content TEXT, timestamp TEXT, active INTEGER)")
            connection.executemany("INSERT INTO sessions VALUES (?,?,?,?,?)", [
                ("local-abc", "local", "/work/repo", 100, 200),
                ("local-empty", "cli", "/work/repo", 300, None),
            ])
            connection.execute("INSERT INTO messages VALUES (1,'local-abc','user','真实对话','t1',1)")
            connection.execute("INSERT INTO messages VALUES (2,'local-abc','assistant','真实回答','t2',1)")
        connection.close()
        result = transcript_reader.read_transcript("hermes", "/work/repo", "", 10, home=self.home)
        self.assertEqual(result["session_id"], "local-abc")
        self.assertEqual([item["text"] for item in result["messages"]], ["真实对话", "真实回答"])

    def test_hermes_uses_the_resumed_session_hint(self):
        hermes = self.home / ".hermes"
        hermes.mkdir()
        connection = sqlite3.connect(hermes / "state.db")
        with connection:
            connection.execute("CREATE TABLE sessions (id TEXT, source TEXT, cwd TEXT, "
                               "started_at REAL, last_activity_at REAL)")
            connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, "
                               "role TEXT, content TEXT, timestamp TEXT, active INTEGER)")
            connection.executemany("INSERT INTO sessions VALUES (?,?,?,?,?)", [
                ("20261012_234331_aaaaaa", "cli", "/work/repo", 100, 100),
                ("20261013_000000_bbbbbb", "cli", "/work/repo", 200, 200),
            ])
            for index, session_id in enumerate(["20261012_234331_aaaaaa", "20261013_000000_bbbbbb"], 1):
                connection.execute("INSERT INTO messages VALUES (?,?,?,?,?,1)",
                                   (index, session_id, "user", session_id, "t"))
        connection.close()
        result = transcript_reader.read_transcript("hermes", "/work/repo", "", 10, home=self.home,
                                                  hint="20261012_234331_aaaaaa")
        self.assertEqual(result["session_id"], "20261012_234331_aaaaaa")
        newest = transcript_reader.read_transcript("hermes", "/work/repo", "", 10, home=self.home)
        self.assertEqual(newest["session_id"], "20261013_000000_bbbbbb")

    def test_empty_session_is_reported_instead_of_returning_blank(self):
        hermes = self.home / ".hermes"
        hermes.mkdir()
        connection = sqlite3.connect(hermes / "state.db")
        with connection:
            connection.execute("CREATE TABLE sessions (id TEXT, source TEXT, cwd TEXT, "
                               "started_at REAL, last_activity_at REAL)")
            connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, "
                               "role TEXT, content TEXT, timestamp TEXT, active INTEGER)")
            connection.execute("INSERT INTO sessions VALUES ('empty','cli','/work/repo',1,1)")
        connection.close()
        with self.assertRaises(transcript_reader.TranscriptError):
            transcript_reader.read_transcript("hermes", "/work/repo", "", 10, home=self.home)

    def test_resume_hint_accepts_hermes_style_session_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "4242").mkdir()
            (proc / "4242" / "cmdline").write_bytes(
                b"/venv/bin/python\x00/hermes/agent\x00hermes\x00--resume\x0020261012_234331_657c95\x00")
            hint = transcript_reader.resume_session_hint(4242, proc_root=proc)
        self.assertEqual(hint, "20261012_234331_657c95")

    def test_resume_hint_ignores_short_flags_and_walks_children(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            for pid in ("10", "11", "12"):
                (proc / pid).mkdir()
            (proc / "10" / "cmdline").write_bytes(b"claude\x00-r\x0099999999-8888-7777-6666-555555555555\x00")
            (proc / "11" / "cmdline").write_bytes(b"node\x00server.js\x00")
            hint = transcript_reader.resume_session_hint(10, proc_root=proc)
        self.assertEqual(hint, "99999999-8888-7777-6666-555555555555")

    def test_resume_hint_understands_the_codex_resume_subcommand(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "4242").mkdir()
            (proc / "4242" / "cmdline").write_bytes(
                b"node\x00/usr/local/bin/codex\x00resume\x000199aaaa-bbbb-cccc-dddd-eeeeffff0000\x00")
            hint = transcript_reader.resume_session_hint(4242, proc_root=proc)
        self.assertEqual(hint, "0199aaaa-bbbb-cccc-dddd-eeeeffff0000")

    def test_resume_hint_ignores_codex_resume_last(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "4242").mkdir()
            (proc / "4242" / "cmdline").write_bytes(b"codex\x00resume\x00--last\x00")
            self.assertIsNone(transcript_reader.resume_session_hint(4242, proc_root=proc))

    def test_agent_argv_finds_the_agent_directly(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "4242").mkdir()
            (proc / "4242" / "cmdline").write_bytes(
                b"/opt/homebrew/bin/claude\x00--resume\x0011111111-2222-3333-4444-555555555555\x00")
            self.assertEqual(
                transcript_reader.agent_argv(4242, proc_root=proc),
                ("claude", ["/opt/homebrew/bin/claude", "--resume",
                            "11111111-2222-3333-4444-555555555555"]))

    def test_agent_argv_keeps_arguments_with_spaces(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "4242").mkdir()
            (proc / "4242" / "cmdline").write_bytes(
                b"codex\x00--model\x00gpt 5 thinking\x00")
            self.assertEqual(
                transcript_reader.agent_argv(4242, proc_root=proc),
                ("codex", ["codex", "--model", "gpt 5 thinking"]))

    def test_agent_argv_ignores_a_plain_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "4242").mkdir()
            (proc / "4242" / "cmdline").write_bytes(b"zsh\x00")
            self.assertIsNone(transcript_reader.agent_argv(4242, proc_root=proc))

    def test_agent_argv_ignores_a_shell_whose_command_mentions_an_agent(self):
        # `zsh -c 'claude …'` is not the agent; the agent is its child, and
        # rebuilding a command from the shell's argv would be nonsense.
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "4242").mkdir()
            (proc / "4242" / "cmdline").write_bytes(
                b"zsh\x00-c\x00claude --resume 11111111-2222-3333-4444-555555555555\x00")
            self.assertIsNone(transcript_reader.agent_argv(4242, proc_root=proc))

    def test_agent_argv_finds_a_node_wrapped_agent(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "4242").mkdir()
            (proc / "4242" / "cmdline").write_bytes(
                b"node\x00/usr/local/bin/codex\x00resume\x000199aaaa-bbbb-cccc-dddd-eeeeffff0000\x00")
            self.assertEqual(
                transcript_reader.agent_argv(4242, proc_root=proc),
                ("codex", ["node", "/usr/local/bin/codex", "resume",
                           "0199aaaa-bbbb-cccc-dddd-eeeeffff0000"]))

    def test_agent_argv_finds_a_shebang_script_agent(self):
        # a shell-script wrapper runs as `bash /path/to/claude …`; the script
        # token names the agent, and respawning that argv re-runs the wrapper
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "4242").mkdir()
            (proc / "4242" / "cmdline").write_bytes(
                b"bash\x00/tmp/bin/claude\x00--resume\x0011111111-2222-3333-4444-555555555555\x00")
            self.assertEqual(
                transcript_reader.agent_argv(4242, proc_root=proc),
                ("claude", ["bash", "/tmp/bin/claude", "--resume",
                            "11111111-2222-3333-4444-555555555555"]))

    def test_agent_argv_ignores_a_command_string_after_dash_c(self):
        # `bash -c claude` runs the agent as a child; the bash argv itself is
        # not a respawnable agent command (its -c string would swallow --resume)
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "4242").mkdir()
            (proc / "4242" / "cmdline").write_bytes(b"bash\x00-c\x00claude\x00")
            self.assertIsNone(transcript_reader.agent_argv(4242, proc_root=proc))
            (proc / "4242" / "cmdline").write_bytes(b"python3\x00-c\x00hermes\x00")
            self.assertIsNone(transcript_reader.agent_argv(4242, proc_root=proc))

    def test_agent_argv_walks_to_a_shell_wrapped_child(self):
        # `exec -a` names the child process after the agent while the shell
        # stays the pane root; the walk must find the child, not the shell.
        import subprocess
        shell = subprocess.Popen(
            ["bash", "-c", "exec -a claude sleep 60 & wait"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            found = None
            for _ in range(50):
                found = transcript_reader.agent_argv(shell.pid)
                if found is not None:
                    break
                time.sleep(0.1)
            self.assertEqual(found, ("claude", ["claude", "60"]))
        finally:
            shell.terminate()
            try:
                shell.wait(timeout=5)
            except subprocess.TimeoutExpired:
                shell.kill()
                shell.wait(timeout=5)

    def test_unknown_provider_is_rejected(self):
        with self.assertRaises(transcript_reader.TranscriptError):
            transcript_reader.read_transcript(None, "/work", "", 10, home=self.home)


class PagingTests(unittest.TestCase):
    def test_large_codex_tail_matches_full_replay_and_reads_only_appends(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"session.jsonl"
            def row(event, **payload):
                return json.dumps(dict(timestamp="2026-01-01T00:00:00Z",type=event,payload=payload),
                                  separators=(",",":"))+"\n"
            def message(i):
                return row("response_item",type="message",role="user" if i%20==0 else "assistant",
                           id=str(i),content=[{"type":"text","text":"消息"+str(i)}])
            pad = row("response_item",type="reasoning",text="z"*65536)
            with path.open("w") as f:
                for i in range(660):
                    if i%3==0:
                        f.write(pad)
                    if i%20==0:
                        f.write(row("event_msg",type="task_started"))
                        f.write(row("turn_context",model="test"))
                    f.write(message(i))
                f.write(pad*64)
                f.write(row("response_item",type="function_call",name="exec_command",call_id="tool"))
                f.write(row("response_item",type="function_call",name="request_user_input",call_id="ask",
                            arguments={"questions":[{"question":"OK?"}]}))
            def page(n=500):
                return transcript_reader._codex_page(path,"test",n)
            with path.open() as f:
                expected=transcript_reader.parse_codex(f,500,"test",path.stat().st_mtime)
            with unittest.mock.patch.object(transcript_reader,"_codex_appends",
                                            wraps=transcript_reader._codex_appends) as read:
                self.assertEqual(page(),expected)
                self.assertGreater(len(read.call_args_list),1)
                self.assertLess(sum(call[0][1] for call in read.call_args_list),path.stat().st_size)
                extra=row("response_item",type="function_call_output",call_id="ask",output="ok")
                with path.open("a") as f:
                    f.write(extra)
                self.assertEqual(page(30)["open_questions"],[])
                self.assertEqual(read.call_args[0][1],len(extra))
                self.assertEqual(page()["messages"],expected["messages"])
                self.assertEqual(read.call_args[0][1],0)

    def test_codex_large_page_stays_warm_and_rewrite_checks_more_than_suffix(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"large.jsonl"
            def row(i, text):
                return json.dumps(dict(type="response_item",payload=dict(
                    type="message",id=str(i),role="user",content=[dict(type="input_text",text=text)])))+"\n"
            tail=row(2,"x"*1000100)
            path.write_text(row(1,"old")+tail)
            def page():
                return transcript_reader._codex_page(path,"large",10)
            self.assertEqual(page()["messages"][0]["text"],"old")
            with unittest.mock.patch.object(transcript_reader.json,"loads",side_effect=AssertionError("cold")):
                self.assertEqual(len(page()["messages"]),2)
            path.write_text(row(1,"new")+tail+row(3,"appended"))
            self.assertEqual(page()["messages"][0]["text"],"new")

    def test_codex_incomplete_huge_row_recovers_at_real_newline(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"test.jsonl"
            msg=json.dumps({"type":"response_item","payload":{"id":"x","type":"message","role":"user",
                             "content":[{"type":"text","text":"visible"}]}})
            path.write_text('{"unknown":"'+"q"*(9*1024*1024))
            def page():
                return transcript_reader._codex_page(path,"test",10)
            self.assertEqual(page()["messages"],[])
            with path.open("a") as f:
                f.write('"}\n'+msg+"\n")
            self.assertEqual([m["role"] for m in page()["messages"]],["status","user"])
            self.assertEqual(page()["messages"][-1]["text"],"visible")

    def test_codex_checkpoint_appends_partial_lines_and_rotation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"session.jsonl"
            def message(text):
                return json.dumps({"type":"response_item","payload":{"id":text,"type":"message",
                    "role":"user","content":[{"type":"input_text","text":text}]}})
            def page(n=10):
                return transcript_reader._codex_page(path, "session", n)
            path.write_text(message("first")+"\n"+message("second")[:30])
            result = page()
            self.assertEqual([m["text"] for m in result["messages"]], ["first"])
            result["messages"][0]["text"] = "mutated"
            with path.open("a") as f:
                f.write(message("second")[30:])
            self.assertEqual([m["text"] for m in page()["messages"]], ["first","second"])
            with path.open("a") as f:
                f.write("\n")
            self.assertTrue(page(1)["has_more"])
            with unittest.mock.patch.object(transcript_reader.json, "loads", side_effect=AssertionError("re-read")):
                self.assertEqual(len(page()["messages"]), 2)
            with path.open("a") as f:
                f.write(message("third")+"\n")
            with unittest.mock.patch.object(transcript_reader.json, "loads", wraps=json.loads) as loads:
                self.assertEqual(page(1)["messages"][0]["text"],"third")
                self.assertEqual(loads.call_count, 1)
            path.write_text(message("replacement")+"\n")
            self.assertEqual([m["text"] for m in page()["messages"]], ["replacement"])
            new = path.with_suffix(".new")
            new.write_text(message("rotated")+"\n"+message("again")+"\n")
            new.replace(path)
            self.assertEqual([m["text"] for m in page()["messages"]], ["rotated","again"])

    def test_codex_incremental_tool_result_matches_full_reader(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"session.jsonl"
            events = [("response_item", {"type":"message","role":"user","content":[{"type":"input_text","text":"go"}]}),
                      ("response_item", {"type":"function_call","name":"exec_command","call_id":"one"}),
                      ("response_item", {"type":"function_call_output","call_id":"one","output":"ok"}),
                      ("event_msg", {"type":"task_complete"})]
            for event, payload in events:
                with path.open("a") as f:
                    f.write(json.dumps({"timestamp":"2026-01-01T12:00:00Z","type":event,"payload":payload},
                                       separators=(",",":"))+"\n")
                self.assertEqual(transcript_reader._codex_page(path,"demo",10),
                                 transcript_reader.parse_codex(path.read_text().splitlines(),10,"demo",path.stat().st_mtime))


    def test_limit_cap_uses_the_configured_ceiling(self):
        self.assertEqual(transcript_reader.limit_cap(50), 50)
        self.assertEqual(transcript_reader.limit_cap(99999), 3000)
        self.assertEqual(transcript_reader.limit_cap(99999, 500), 500)
        self.assertEqual(transcript_reader.limit_cap(0), 1)
        with unittest.mock.patch.dict("os.environ", {"TMUX_WEB_TRANSCRIPT_LIMIT_MAX": "800"}):
            self.assertEqual(transcript_reader.limit_cap(5000), 800)

    def test_claude_reports_when_older_messages_exist(self):
        lines = [json.dumps({"type": "user", "uuid": "u%d" % i,
                             "message": {"content": [{"type": "text", "text": "m%d" % i}]}})
                 for i in range(10, 0, -1)]  # newest first, as the reader expects
        page = transcript_reader.parse_claude(lines, 4)
        self.assertEqual([message["text"] for message in page["messages"]], ["m7", "m8", "m9", "m10"])
        self.assertTrue(page["has_more"])
        everything = transcript_reader.parse_claude(lines, 40)
        self.assertEqual(len(everything["messages"]), 10)
        self.assertFalse(everything["has_more"])

    def test_codex_reports_when_older_messages_exist(self):
        lines = [json.dumps({"type": "response_item", "timestamp": "t%d" % i,
                             "payload": {"type": "message", "id": "m%d" % i, "role": "user",
                                         "content": [{"type": "input_text", "text": "m%d" % i}]}})
                 for i in range(1, 11)]
        page = transcript_reader.parse_codex(lines, 3)
        self.assertEqual([message["text"] for message in page["messages"]], ["m8", "m9", "m10"])
        self.assertTrue(page["has_more"])
        self.assertFalse(transcript_reader.parse_codex(lines, 10)["has_more"])

    def test_hermes_rows_report_when_older_messages_exist(self):
        rows = [{"id": i, "role": "user" if i % 2 else "assistant", "content": "m%d" % i,
                 "timestamp": "t"} for i in range(8, 0, -1)]  # newest row first
        page = transcript_reader.parse_hermes_rows(rows, 3)
        self.assertEqual([message["text"] for message in page["messages"]], ["m6", "m7", "m8"])
        self.assertTrue(page["has_more"])
        self.assertFalse(transcript_reader.parse_hermes_rows(rows, 50)["has_more"])


class ParseRemotePayloadTests(unittest.TestCase):
    """hermes-rows 是一整包 JSON：坏一点就整包失败，解析层保持严格，
    容错放在调用方（重发现 + 新鲜缓存回退），而不是悄悄吞掉坏数据。"""

    ROWS = json.dumps([
        {"id": 2, "role": "assistant", "content": "回答", "timestamp": "t"},
        {"id": 1, "role": "user", "content": "问题", "timestamp": "t"},
    ])

    def test_hermes_rows_parses_a_valid_payload(self):
        page = transcript_reader.parse_remote_payload("hermes", "hermes-rows", self.ROWS, 20, "s1")
        self.assertEqual([message["text"] for message in page["messages"]], ["问题", "回答"])

    def test_hermes_rows_truncated_payload_still_errors(self):
        with self.assertRaisesRegex(transcript_reader.TranscriptError,
                                    "remote message rows are not valid JSON"):
            transcript_reader.parse_remote_payload("hermes", "hermes-rows", self.ROWS[:40], 20, "s1")

    def test_hermes_rows_payload_with_trailing_garbage_still_errors(self):
        # 跟读把 state.db 的二进制页追加进 JSON 缓冲后，就是这个形状
        with self.assertRaisesRegex(transcript_reader.TranscriptError,
                                    "remote message rows are not valid JSON"):
            transcript_reader.parse_remote_payload(
                "hermes", "hermes-rows", self.ROWS + "\n\x00\x01binary\xff", 20, "s1")

    def test_hermes_rows_empty_payload_means_no_rows(self):
        page = transcript_reader.parse_remote_payload("hermes", "hermes-rows", "", 20, "s1")
        self.assertEqual(page["messages"], [])

    def test_hermes_rows_non_list_payload_still_errors(self):
        with self.assertRaisesRegex(transcript_reader.TranscriptError, "unexpected shape"):
            transcript_reader.parse_remote_payload("hermes", "hermes-rows", '{"a": 1}', 20, "s1")


class ReaderCliTests(unittest.TestCase):
    def test_main_prints_json_payload_for_an_unsupported_command(self):
        import io
        import contextlib
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = transcript_reader.main(["--command", "zsh", "--cwd", "/work", "--limit", "5"])
        payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 1)
        self.assertFalse(payload["ok"])
        self.assertIn("not supported", payload["error"])


if __name__ == "__main__":
    unittest.main()
