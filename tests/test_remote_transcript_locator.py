"""远程 transcript 定位：pane 自己进程里的会话 id 必须优先于 cwd/标题猜测。

真实故障（oracle 的 claude:0）：同一个 cwd 里同时跑着好几个 Claude 会话，脚本按
"最新的文件 + 标题/屏幕探测" 选文件，选中了隔壁 pane 的会话，于是网页里的 chat 一直
停在另一段对话上，看起来像"不刷新"。
"""

import gzip
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import remote_hosts

MATCH = re.search(
    r'REMOTE_TRANSCRIPT_SCRIPT = .*?r"""(.*?)"""',
    Path(remote_hosts.__file__).read_text(),
    re.S,
)
assert MATCH is not None, "REMOTE_TRANSCRIPT_SCRIPT not found"
SCRIPT = MATCH.group(1)


class RemoteScriptShapeTests(unittest.TestCase):
    def test_the_claude_session_comes_from_the_pane_process_first(self):
        claude = SCRIPT.split('if [ "$provider" = claude ]; then', 1)[1].split('if [ "$provider" = codex ]; then', 1)[0]
        self.assertIn('hint=$(session_hint "$pane_pid")', claude)
        # 先按 id 精确定位，找不到才走标题/屏幕探测
        self.assertLess(claude.index('hint=$(session_hint'), claude.index('$title'))
        self.assertIn('exact=$(ls "$HOME"/.claude/projects/*/"$hint".jsonl', claude)
        # 探测只在没有精确命中时发生
        self.assertIn('[ -z "$file" ] && [ -n "$title" ]', claude)

    def test_the_hint_supports_both_flags_and_does_not_need_proc(self):
        helper = SCRIPT.split("session_hint() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("--resume", helper)
        self.assertIn("--session-id", helper)
        # macOS 远端没有 /proc，必须用 ps
        self.assertIn("ps -o args=", helper)
        self.assertNotIn("/proc/", helper)

    def test_the_screen_probe_scores_candidates_instead_of_first_match(self):
        probes = SCRIPT.split("if [ -z \"$file" + "\" ]; then", 1)[1].split("$candidates | head -1", 1)[0]
        self.assertIn("best_score", probes)
        self.assertIn("grep -c -F -f", probes)
        self.assertNotIn("break 2", probes)

    def test_the_codex_session_comes_from_the_pane_process_first(self):
        codex = SCRIPT.split('if [ "$provider" = codex ]; then', 1)[1].split('# kimi', 1)[0]
        self.assertIn('hint=$(session_hint "$pane_pid")', codex)
        self.assertLess(codex.index('hint=$(session_hint'), codex.index('session_index.jsonl'))
        self.assertIn('exact=$(find "$HOME/.codex/sessions" -name "*$hint*.jsonl"', codex)
        # 候选按写入时间排序，别用 find 的目录顺序
        self.assertIn("candidates=$(ls -t $candidates", codex)

    def test_the_codex_title_index_matches_compact_json(self):
        """`{"id":"…","thread_name":"…"}` has no space after the colon; only the spaced
        form used to be grepped, which silently disabled the index and left the cwd guess."""
        codex = SCRIPT.split('if [ "$provider" = codex ]; then', 1)[1].split('# kimi', 1)[0]
        self.assertIn('thread_name\\":\\"$short', codex)     # compact: "thread_name":"…"
        self.assertIn('thread_name\\": \\"$short', codex)    # spaced:  "thread_name": "…"

    def test_hermes_reuses_the_same_helper(self):
        hermes = SCRIPT.split("# hermes: prefer the per-session jsonl", 1)[1]
        self.assertIn('sid=$(session_hint "$pane_pid")', hermes)

    def test_the_hermes_anchor_is_the_agent_process_not_the_pane_shell(self):
        """macmini #39：壳 zsh 活了 30 天，hermes 25 分钟前重启过；按壳的启动时间
        配会落到 10 月 10 日的旧会话，按 agent 的启动时间配才落到新会话。"""
        hermes = SCRIPT.split("# hermes: prefer the per-session jsonl", 1)[1]
        self.assertIn('anchor_pid=$(hermes_agent_pid "$pane_pid")', hermes)
        self.assertIn('ps -o etime= -p "$anchor_pid"', hermes)
        self.assertIn('[ -n "$anchor_pid" ] || anchor_pid=$pane_pid', hermes)
        # 壳的 etime 不能再直接当锚点
        self.assertNotIn('ps -o etime= -p "$pane_pid"', hermes)

    def test_hermes_binds_by_the_terminal_record_before_guessing(self):
        """ctyun #58：新窗口的会话落库前，按目录/时间猜会配到别的目录的旧对话。"""
        hermes = SCRIPT.split("# hermes: prefer the per-session jsonl", 1)[1]
        self.assertIn('sid=$(hermes_terminal_session "$pane" "$started_at")', hermes)
        self.assertLess(hermes.index("hermes_terminal_session"), hermes.index("sqlite_bin="))
        # 启动时间在两条读取路径之前就算好：没有 sqlite3 的主机以前拿到的是空值
        self.assertLess(hermes.index("started_at=$(("), hermes.index("sqlite_bin="))
        # 跨目录的退路只认本 agent 启动后不久建的会话（两条路径都是）
        self.assertEqual(hermes.count("+ 120"), 2)
        self.assertNotIn('"select s.id from sessions s order by abs', hermes)

    def run_terminal_session(self, crumb, started, tty="/dev/pts/7"):
        body = SCRIPT.split("hermes_terminal_session() {", 1)[1].split("\n}\n", 1)[0]
        with tempfile.TemporaryDirectory() as home:
            if crumb is not None:
                folder = Path(home, ".hermes", "terminal-sessions")
                folder.mkdir(parents=True)
                (folder / "tty-dev-pts-7").write_text(crumb)
            script = ("tmux() { printf '%s\\n' " + repr(tty) + "; }\n"
                      "hermes_terminal_session() {" + body + "\n}\n"
                      f"hermes_terminal_session %1 {started}; echo \" rc=$?\"\n")
            result = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False,
                                    env={"HOME": home, "PATH": os.environ["PATH"]})
        self.assertEqual(result.stderr, "")
        return result.stdout.strip()

    def test_the_terminal_record_names_the_session_this_process_opened(self):
        crumb = '{"session_id": "local-4673554e36f6", "cwd": "/w/taiji", "ts": 1797313963.79}'
        self.assertEqual(self.run_terminal_session(crumb, 1797313958), "local-4673554e36f6 rc=0")

    def test_a_record_left_by_an_earlier_process_is_not_this_session(self):
        crumb = '{"session_id": "local-ece4db36fdce", "cwd": "/w/old", "ts": 1794911377.1}'
        self.assertEqual(self.run_terminal_session(crumb, 1797313958), "rc=2")

    def test_no_record_falls_back_to_the_older_matching(self):
        self.assertEqual(self.run_terminal_session(None, 1797313958), "rc=1")
        self.assertEqual(self.run_terminal_session('{"cwd": "/w"}', 1797313958), "rc=1")

    def test_hermes_agent_pid_finds_the_cli_and_skips_the_gateway(self):
        helper = SCRIPT.split("hermes_agent_pid() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("hermes_cli.main", helper)
        self.assertIn("gateway", helper)
        self.assertIn("pgrep -P", helper)
        # macOS 远端没有 /proc，必须用 ps
        self.assertIn("ps -o args=", helper)
        self.assertNotIn("/proc/", helper)


@unittest.skipUnless(shutil.which("bash"), "bash is required to exercise the shell helper")
class SessionHintShellTests(unittest.TestCase):
    """Run the real helper against a stubbed ``ps``/``pgrep``."""

    def run_hint(self, args_line: str) -> str:
        helper = SCRIPT.split("session_hint() {", 1)[0].split("error() {", 1)[1]
        body = SCRIPT.split("session_hint() {", 1)[1].split("\n}\n", 1)[0]
        script = (
            "set -u\n"
            "error() { :; }\n"
            "pgrep() { return 1; }\n"
            f"ps() {{ printf '%s\\n' {args_line!r}; }}\n"
            "session_hint() {" + body + "\n}\n"
            "session_hint 4242 || true\n"
        )
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_a_resumed_session_id_is_read_from_argv(self):
        self.assertEqual(self.run_hint("claude --resume 11111111-2222-3333-4444-555555555555"),
                         "11111111-2222-3333-4444-555555555555")

    def test_the_session_id_flag_is_understood_too(self):
        self.assertEqual(self.run_hint("claude --session-id abc123def456"), "abc123def456")

    def test_the_codex_resume_subcommand_is_understood(self):
        self.assertEqual(self.run_hint("node /usr/local/bin/codex resume 0199aaaa-bbbb-cccc-dddd-eeeeffff0000"),
                         "0199aaaa-bbbb-cccc-dddd-eeeeffff0000")

    def test_codex_resume_last_yields_no_hint(self):
        self.assertEqual(self.run_hint("codex resume --last"), "")

    AGENT_ARGS = ("/Users/demo/.hermes/tools/python-3.14.9/bin/python3 -I -c "
                  "from hermes_cli.main import main --provider alpha -m deepseek-flash")
    GATEWAY_ARGS = ("/Users/demo/.hermes/tools/python-3.14.9/bin/python3 -m "
                    "hermes_cli.main --profile default gateway run --quiet --idle-exit")

    def run_agent_pid(self, children, args_lines, root="5446"):
        """Run the real hermes_agent_pid helper against stubbed ps/pgrep.

        children: {pid: [child pids]}; args_lines: {pid: ps args line}.
        """
        body = SCRIPT.split("hermes_agent_pid() {", 1)[1].split("\n}\n", 1)[0]
        pgrep_arms = "".join(
            "    %s) printf '%%s\\n' '%s'; ;;\n" % (pid, " ".join(str(c) for c in kids)) if kids
            else "    %s) return 1 ;;\n" % pid
            for pid, kids in children.items()
        )
        ps_arms = "".join(
            "    %s) printf '%%s\\n' %s; ;;\n" % (pid, repr(line))
            for pid, line in args_lines.items()
        )
        script = (
            "set -u\n"
            "pgrep() { case \"$2\" in\n" + pgrep_arms + "    *) return 1 ;;\n  esac; }\n"
            "ps() { case \"$4\" in\n" + ps_arms + "    *) printf '%s\\n' '' ;;\n  esac; }\n"
            "hermes_agent_pid() {" + body + "\n}\n"
            "hermes_agent_pid %s || true\n" % root
        )
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_agent_pid_finds_the_agent_child_of_an_old_shell(self):
        self.assertEqual(
            self.run_agent_pid({5446: [38059], 38059: []},
                               {5446: "-zsh", 38059: self.AGENT_ARGS}),
            "38059")

    def test_agent_pid_is_empty_when_no_agent_process_exists(self):
        self.assertEqual(
            self.run_agent_pid({5446: []}, {5446: "-zsh"}), "")

    def test_agent_pid_skips_the_gateway(self):
        self.assertEqual(
            self.run_agent_pid({5446: [43104], 43104: []},
                               {5446: "-zsh", 43104: self.GATEWAY_ARGS}),
            "")

    def test_agent_pid_finds_the_agent_behind_a_launcher_shell(self):
        wrapper = "zsh -c /Users/demo/.local/bin/hermes --provider alpha -m deepseek-flash"
        self.assertEqual(
            self.run_agent_pid({5446: [35791], 35791: [35792], 35792: []},
                               {5446: "-zsh", 35791: wrapper, 35792: self.AGENT_ARGS}),
            "35792")

    def test_the_codex_index_lookup_finds_a_compact_entry(self):
        """Run the same grep+sed against a codex-shaped index file."""
        with tempfile.TemporaryDirectory() as directory:
            index = Path(directory) / "session_index.jsonl"
            index.write_text(
                '{"id":"01a13343-d2fd-7741-bdae-d8316da58002","thread_name":"核对 DQ_RX_DLY 位域"}\n'
                '{"id":"01a1415f-93a2-7c63-8899-dec97e3e465f","thread_name":"读取并执行任务"}\n'
            )
            script = f"""
short='读取并执行任务'
id=$(grep -F -e "\\"thread_name\\":\\"$short\\"" -e "\\"thread_name\\": \\"$short\\"" '{index}' 2>/dev/null \
  | tail -1 | sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\\([^"]*\\)".*/\\1/p')
printf '%s' "$id"
"""
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
        self.assertEqual(result.stdout.strip(), "01a1415f-93a2-7c63-8899-dec97e3e465f")



@unittest.skipUnless(shutil.which("bash"), "bash is required to exercise the shell helper")
@unittest.skipUnless(shutil.which("sqlite3"), "sqlite3 is required for the hermes state.db fixture")
class HermesAnchorEndToEndTests(unittest.TestCase):
    """壳老、agent 新时，发现脚本必须挑新会话（macmini #39 的真故障）。

    壳 zsh 活了 30 天（etime 30-18:33:53），hermes 25 分钟前重启过
    （etime 25:37）：按壳的启动时间配会落到 10 月 10 日的旧会话（4 条），
    按 agent 的启动时间配才落到今天的新会话。agent 退出、树里找不到它时，
    回落到 pane 的启动时间（旧行为）。
    """

    OLD_ID = "20261010_183501_df9c7f"
    NEW_ID = "local-aff8d567test"
    AGENT_ARGS = ("/Users/demo/.hermes/tools/python-3.14.9/bin/python3 -I -c "
                  "from hermes_cli.main import main --provider alpha -m deepseek-flash")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.home = base / "home"
        self.cwd = self.home / "workspace" / "hermes"
        self.cwd.mkdir(parents=True)
        self.bindir = base / "bin"
        self.bindir.mkdir()
        # 脚本在沙箱 PATH 里找工具：sqlite3 不在 /usr/bin 的机器（conda 装的）上，
        # 只有测试进程自己的 PATH 有 → skipUnless 通过、脚本却回落到 python 读库，
        # 挑会话的规则也跟着变。把真身链进来，跑的就和线上同一条逻辑。
        for tool in ("sqlite3", "gzip"):
            found = shutil.which(tool)
            if found:
                (self.bindir / tool).symlink_to(found)
        self._write_stub("tmux", (
            "#!/bin/sh\n"
            "case \"$5\" in\n"
            "  *pane_current_path*) printf '%s<::>%s<::>%s\\n' \"$TMUXWEB_TEST_CWD\" \"hermes\" \"python3.14\" ;;\n"
            "  *pane_pid*) printf '%s\\n' \"5446\" ;;\n"
            "  *pane_title*) printf '%s\\n' \"hermes\" ;;\n"
            "esac\n"
        ))
        self._write_stub("ps", (
            "#!/bin/sh\n"
            "if [ \"$2\" = \"etime=\" ]; then\n"
            "  case \"$4\" in\n"
            "    5446) printf '%s\\n' \"30-18:33:53\" ;;\n"
            "    38059) printf '%s\\n' \"25:37\" ;;\n"
            "    *) printf '%s\\n' \"\" ;;\n"
            "  esac\n"
            "else\n"
            "  case \"$4\" in\n"
            "    5446) printf '%s\\n' \"-zsh\" ;;\n"
            "    38059) printf '%s\\n' \"" + self.AGENT_ARGS + "\" ;;\n"
            "    *) printf '%s\\n' \"\" ;;\n"
            "  esac\n"
            "fi\n"
        ))
        self._write_stub("pgrep", (
            "#!/bin/sh\n"
            "case \"$2\" in\n"
            "  5446) printf '%s\\n' \"38059\" ;;\n"
            "  *) exit 1 ;;\n"
            "esac\n"
        ))
        now = time.time()
        (self.home / ".hermes").mkdir(parents=True)
        con = sqlite3.connect(self.home / ".hermes" / "state.db")
        con.execute("CREATE TABLE sessions (id TEXT, cwd TEXT, started_at REAL,"
                    " last_activity_at REAL, model TEXT)")
        con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT,"
                    " role TEXT, content TEXT, timestamp REAL, active INTEGER)")
        con.execute("INSERT INTO sessions VALUES (?,?,?,?,?)",
                    (self.OLD_ID, str(self.cwd), now - 38 * 86400, now - 38 * 86400, "deepseek-flash"))
        con.execute("INSERT INTO sessions VALUES (?,?,?,?,?)",
                    (self.NEW_ID, str(self.cwd), now - 1500, now - 60, "deepseek-flash"))
        for i in range(4):
            con.execute("INSERT INTO messages (session_id, role, content, timestamp, active)"
                        " VALUES (?,?,?,?,1)",
                        (self.OLD_ID, "user" if i % 2 == 0 else "assistant",
                         "old %d" % i, now - 38 * 86400 + i))
        for i in range(3):
            con.execute("INSERT INTO messages (session_id, role, content, timestamp, active)"
                        " VALUES (?,?,?,?,1)",
                        (self.NEW_ID, "user" if i % 2 == 0 else "assistant",
                         "new %d" % i, now - 1400 + i))
        con.commit()
        con.close()
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "TMUX_BIN": str(self.bindir / "tmux"),
            "TMUXWEB_TEST_CWD": str(self.cwd),
            "PATH": str(self.bindir) + ":/usr/bin:/bin",
        }

    def _write_stub(self, name, text):
        path = self.bindir / name
        path.write_text(text)
        path.chmod(0o755)

    def run_discovery(self):
        result = subprocess.run(["sh", "-c", SCRIPT, "sh", "%143", "20"],
                                capture_output=True, env=self.env, check=False)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        head, _, tail = result.stdout.partition(b"TMUXWEB_PAYLOAD\n")
        header = dict(line.split("<::>", 1) for line in head.decode().splitlines()
                      if "<::>" in line)
        # 远端有没有 gzip 是运行时决定的，脚本自己会报 TMUXWEB_ENCODING（remote_hosts.py 也照它解）
        encoded = header.get("TMUXWEB_ENCODING") == "gzip"
        return header, (gzip.decompress(tail) if encoded else tail)

    def test_picks_the_restarted_agent_session_not_the_old_one(self):
        header, payload = self.run_discovery()
        self.assertEqual(header["TMUXWEB_SESSION"], self.NEW_ID)
        rows = json.loads(payload.decode())
        self.assertEqual([row["content"] for row in rows], ["new 2", "new 1", "new 0"])

    def test_falls_back_to_the_pane_shell_when_the_agent_is_gone(self):
        self._write_stub("pgrep", "#!/bin/sh\nexit 1\n")
        header, payload = self.run_discovery()
        self.assertEqual(header["TMUXWEB_SESSION"], self.OLD_ID)


@unittest.skipUnless(shutil.which("bash"), "bash required")
class RestartInfoShellTests(unittest.TestCase):
    """Run the real agent_args helper against a stubbed ``ps``/``pgrep``."""

    def run_args(self, args_line: str) -> str:
        body = SCRIPT.split("agent_args() {", 1)[1].split("\n}\n", 1)[0]
        script = (
            "set -u\n"
            "pgrep() { return 1; }\n"
            f"ps() {{ printf '%s\\n' {args_line!r}; }}\n"
            "agent_args() {" + body + "\n}\n"
            "agent_args 4242 || true\n"
        )
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_direct_agent_argv_is_returned(self):
        self.assertEqual(
            self.run_args("claude --resume 11111111-2222-3333-4444-555555555555"),
            "claude --resume 11111111-2222-3333-4444-555555555555")

    def test_node_wrapped_codex_is_returned(self):
        self.assertEqual(
            self.run_args("node /usr/local/bin/codex resume 0199aaaa-bbbb-cccc-dddd-eeeeffff0000"),
            "node /usr/local/bin/codex resume 0199aaaa-bbbb-cccc-dddd-eeeeffff0000")

    def test_shebang_script_agent_is_returned(self):
        self.assertEqual(
            self.run_args("bash /tmp/bin/claude --resume 11111111-2222-3333-4444-555555555555"),
            "bash /tmp/bin/claude --resume 11111111-2222-3333-4444-555555555555")

    def test_command_string_after_dash_c_is_not_the_agent(self):
        self.assertEqual(self.run_args("bash -c claude"), "")
        self.assertEqual(self.run_args("python3 -c hermes"), "")

    def test_shell_whose_command_mentions_an_agent_is_not_the_agent(self):
        self.assertEqual(
            self.run_args("zsh -c claude --resume 11111111-2222-3333-4444-555555555555"), "")

    def test_plain_shell_returns_nothing(self):
        self.assertEqual(self.run_args("bash"), "")

    def test_restart_info_branch_prints_provider_session_argv_and_pid(self):
        branch = SCRIPT.split('if [ "${TMUXWEB_RESTART_INFO:-0}" = 1 ]; then', 1)[1]
        branch = branch.split("fi\n", 1)[0]
        for header in ("TMUXWEB_PROVIDER", "TMUXWEB_SESSION", "TMUXWEB_ARGV", "TMUXWEB_PANE_PID"):
            self.assertIn(header, branch)
        self.assertIn('hint=$(session_hint "$pane_pid")', branch)
        self.assertIn('args=$(agent_args "$pane_pid")', branch)
        # the branch runs right after provider detection, before any transcript work
        self.assertLess(SCRIPT.index("TMUXWEB_RESTART_INFO"),
                        SCRIPT.index('if [ "$provider" = claude ]; then'))


if __name__ == "__main__":
    unittest.main()
