import gzip
import json
import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock
from unittest.mock import patch

import relay


def relay_status(text):
    return relay.classify(text)
from pathlib import Path

import remote_hosts
from tmuxweb import host_history
import transcript_reader

from remote_hosts import (PROCESS_TABLE_MARK, FIELD_SEPARATOR, REMOTE_LIST_SCRIPT,
                          REMOTE_TRANSCRIPT_TAIL_SCRIPT, TRANSCRIPT_CACHE,
                          TRANSCRIPT_STATE, RemoteHostStore, SSHRunner, pane_ref, parse_remote_listing,
                          parse_tmux_panes, parse_transcript_response, split_pane_ref, ssh_mux_path,
                          validate_private_key_text)


FAKE_SSH_HOST = {"id": "probe", "hostname": "10.0.0.9", "port": 22, "username": "ubuntu",
                 "auth_type": "agent", "host_key": "10.0.0.9 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAbc"}


def clear_tmux_cache(host):
    key = remote_hosts.tmux_cache_key(host)
    remote_hosts._TMUX_BIN_CACHE.pop(key, None)
    remote_hosts._TMUX_BIN_FAILED.pop(key, None)


class StreamFileTests(unittest.TestCase):
    """慢链路下载：按块回传，只有"长时间没有数据"才算失败。"""

    def make_runner(self):
        import remote_hosts
        return remote_hosts.SSHRunner({"id": "h1", "username": "u", "hostname": "100.0.0.1",
                                       "port": 22, "auth_type": "key"})

    def fake_process(self, payload: bytes, code: int = 0):
        import os
        import threading
        read_fd, write_fd = os.pipe()
        # 管道只有 64KB 缓冲：大块数据必须边写边读，否则测试自己会死锁
        def writer():
            try:
                with os.fdopen(write_fd, "wb") as handle:
                    handle.write(payload)
            except BrokenPipeError:
                pass
        threading.Thread(target=writer, daemon=True).start()

        class Process:
            def __init__(self):
                self.stdout = os.fdopen(read_fd, "rb")
                self.stderr = None
            def wait(self, timeout=None):
                return code
            def poll(self):
                return code
            def kill(self):
                pass
        return Process()

    def test_streams_the_file_in_chunks(self):
        from unittest import mock
        runner = self.make_runner()
        payload = b"a" * 200000
        with mock.patch.object(runner, "spawn", return_value=(self.fake_process(payload), "/tmp")), \
                mock.patch("remote_hosts.shutil.rmtree"):
            chunks = list(runner.stream_file("/x", max_bytes=1_000_000, chunk=65536))
        self.assertEqual(b"".join(chunks), payload)
        self.assertGreater(len(chunks), 2)

    def test_refuses_a_file_over_the_limit(self):
        from unittest import mock
        runner = self.make_runner()
        with mock.patch.object(runner, "spawn",
                               return_value=(self.fake_process(b"z" * 500000), "/tmp")), \
                mock.patch("remote_hosts.shutil.rmtree"):
            with self.assertRaises(RuntimeError):
                list(runner.stream_file("/x", max_bytes=100000))

    def test_reports_a_remote_error(self):
        from unittest import mock
        runner = self.make_runner()
        with mock.patch.object(runner, "spawn",
                               return_value=(self.fake_process(b"", code=44), "/tmp")), \
                mock.patch("remote_hosts.shutil.rmtree"):
            with self.assertRaises(RuntimeError):
                list(runner.stream_file("/x", max_bytes=1000))


class HermesFreshPaneTests(unittest.TestCase):
    """新建 pane 的会话还是空的，不能因此把别人的旧对话挑过来。"""

    def test_the_sql_no_longer_prefers_sessions_that_have_messages(self):
        import remote_hosts
        script = remote_hosts.REMOTE_TRANSCRIPT_SCRIPT
        self.assertIn("order by abs(coalesce(s.started_at,0) - $started_at) asc limit 1", script)
        self.assertNotIn("coalesce(m.content,'')<>'')=0", script)


class HermesSessionChoiceTests(unittest.TestCase):
    """同一个 cwd 里并存多个 hermes 会话时，每个 pane 要落到自己的那个。"""

    def setUp(self):
        self.script = remote_hosts.REMOTE_TRANSCRIPT_SCRIPT

    def test_picks_the_session_started_closest_to_the_pane(self):
        # 按「最近活跃」挑会让同 cwd 的所有 pane 显示同一个对话（#34/#35/#37 都撞在一起）
        self.assertIn("abs(coalesce(s.started_at,0) - $started_at)", self.script)
        self.assertIn("ps -o etime=", self.script)

    def test_session_hint_walks_four_levels_of_the_process_tree(self):
        self.assertIn("great=$(for child in $grand; do pgrep -P \"$child\"", self.script)
        self.assertIn("for pid in $root $kids $grand $great", self.script)

    def test_elapsed_time_is_converted_to_an_epoch(self):
        self.assertIn("NF==4) s=$1*86400+$2*3600+$3*60+$4", self.script)
        self.assertIn("started_at=$(( $(date +%s) - pane_elapsed ))", self.script)

    def test_falls_back_when_the_cwd_has_no_session(self):
        # oracle 的 pane 换过目录，cwd 在库里没有会话：不能整条对话空着
        # ……但只认本 agent 启动前后建的会话：不设窗口，新窗口会配到别的目录的旧对话（ctyun #58）
        self.assertIn("select s.id from sessions s where coalesce(s.started_at,0) between "
                      "$started_at - 5 and $started_at + 120 order by", self.script)
        self.assertNotIn("select s.id from sessions s order by", self.script)
        self.assertIn('"$limit" "$started_at" "$history_id" <<\'PYTHON\'', self.script)


class RemoteTranscriptEncodingTests(unittest.TestCase):
    """header 声明了 gzip，写 payload 的分支就必须过 emit。"""

    def setUp(self):
        self.script = remote_hosts.REMOTE_TRANSCRIPT_SCRIPT

    def test_every_writer_honours_the_declared_encoding(self):
        # 每一条 header ... 后面要么走 emit，要么自己声明 encoding=none
        self.assertIn('| emit', self.script)
        self.assertIn('then gzip -c; else cat; fi', self.script)

    def test_hermes_sqlite_binary_branch_pipes_through_emit(self):
        """macmini 上 sqlite3 存在；这条分支曾经输出明文却声明 gzip，
        客户端报 `Not a gzipped file (b'[{')`，#36 就是它。"""
        self.assertIn('order by id desc limit $limit" 2>/dev/null | emit', self.script)

    def test_hermes_python_fallback_declares_plain_text(self):
        self.assertIn("TMUXWEB_ENCODING%snone", self.script)

    def test_gzipped_payload_is_decompressed(self):
        body = b'[{"id":1,"role":"user","content":"hi"}]'
        payload = gzip.compress(body)
        stdout = (b'TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_ENCODING<::>gzip\n'
                  b'TMUXWEB_PAYLOAD\n' + payload)
        header, text = parse_transcript_response(stdout)
        self.assertEqual(header["TMUXWEB_PROVIDER"], "hermes")
        self.assertEqual(text, body.decode())

    def test_plain_payload_is_left_alone(self):
        stdout = b'TMUXWEB_ENCODING<::>none\nTMUXWEB_PAYLOAD\n[{"id":1}]'
        _, text = parse_transcript_response(stdout)
        self.assertEqual(text, '[{"id":1}]')


class RemoteHostTests(unittest.TestCase):
    def test_history_survives_reload_merges_runs_and_limits_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hosts.db"
            history = host_history.HostHistory(path)
            sample = dict(status="online", listing="fresh", stage="ok", auth="password", route="ssh", at=100)
            history.record("a", sample)
            history.record("a", dict(sample, at=121))
            reason = host_history.reason_for(RuntimeError("alice@foo: Permission denied (secret)"))
            self.assertNotIn("secret", reason)
            history.record("a", dict(sample, at=131, reason=reason, stage="ssh", listing="cached"))
            recent, previous = host_history.HostHistory(path).read("a")
            self.assertEqual(previous["count"], 2)
            self.assertEqual(recent["last_success"], 121)
            for n in range(60):
                history.record("a", dict(sample, at=200 + n * 600))
            self.assertEqual(len(history.read("a")), host_history.LIMIT)
            history.remove("a")
            self.assertEqual(host_history.HostHistory(path).read("a"), [])

    def test_ssh_timings_split_at_remote_shell_without_second_login(self):
        def probe(script, timings):
            return host_history.timed_ssh(["sh", "-c", script], timings, timeout=1,
                                          env=os.environ.copy(), pass_fds=())
        times = {}
        result = probe("echo welcome >&2; echo TMUXWEB_LIST_READY; echo pane", times)
        self.assertEqual(result.stdout, b"pane\n")
        self.assertIn("ssh_ms", times)
        result = probe("echo denied >&2; exit 255", times)
        self.assertNotIn("ssh_ms", times)
        self.assertEqual(result.returncode, 255)
        with self.assertRaises(subprocess.TimeoutExpired):
            probe("echo TMUXWEB_LIST_READY; exec sleep 3", times)
        self.assertIn("ssh_ms", times)

    def test_tmux_listing_error_is_not_hidden_by_the_process_table(self):
        runner = SSHRunner(FAKE_SSH_HOST)
        runner.list_timings = {}
        def run(command, **kwargs):
            return subprocess.run(["sh", "-c", command], env={"TMUX_BIN": "/bin/false"}, capture_output=True)
        runner.run = run
        with self.assertRaisesRegex(RuntimeError, "tmux failed"):
            runner.list_panes()

    def test_multiple_server_keys_keep_preferred_and_distinct_fingerprints(self):
        output = "# server\nh ssh-rsa AQID\nh ssh-ed25519 BAUG\nh ssh-rsa AQID\nh ssh-rsa BwgJ\n"
        with patch("remote_hosts.subprocess.run", return_value=mock.Mock(stdout=output)) as run:
            result = remote_hosts.scan_host_key("h")
        run.assert_called_once()
        self.assertEqual(result["host_key"], "h ssh-ed25519 BAUG")
        self.assertEqual([k["algorithm"] for k in result["keys"]], ["ssh-ed25519", "ssh-rsa", "ssh-rsa"])
        self.assertEqual(len({k["fingerprint"] for k in result["keys"]}), 3)

    def test_named_identity_and_jump_use_only_the_selected_file(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, "home", return_value=Path(directory)):
            base = Path(directory)
            keys = base / ".ssh"
            keys.mkdir()
            for name in ("id_work", "other", "other.pub", "config", "known_hosts"):
                (keys / name).touch()
            (keys / "id_link").symlink_to(keys / "other")
            self.assertEqual(remote_hosts.local_identity_files(), ["id_work", "other"])
            store = RemoteHostStore(base / "hosts.db", base / "key")
            host = store.add_host(name="test", hostname="h", port=22, username="u", auth_type="agent",
                                  credential="", host_key="", fingerprint="", identity_file="~/.ssh/id_work",
                                  jump_spec="u@jump:22")
            host = store.update_host(host["id"], name="renamed")
            self.assertEqual(host["identity_file"], "id_work")
            host["jump_chain"] = store.jump_chain(host)
            runner = SSHRunner(host)
            proxy, _ = runner.build_jump_proxy(base)
            identity, _ = runner._prepare_auth(host, base, "")
            command, _ = runner.command("true", identity_file=identity, multiplex=False)
            self.assertEqual(command[command.index("-i")+1], str(keys / "id_work"))
            self.assertIn("IdentitiesOnly=yes", command)
            self.assertIn(str(keys / "id_work"), proxy)
            self.assertIn("IdentitiesOnly=yes", proxy)
            with patch("remote_hosts.ssh_mux_dir", return_value=base):
                self.assertNotEqual(ssh_mux_path(host), ssh_mux_path(dict(host, identity_file="other")))
            for name in ("../other", "/tmp/id", "id_%h", "~/.ssh/../key"):
                with self.assertRaises(ValueError):
                    store.update_host(host["id"], identity_file=name)
            for name in ("id_link", "missing"):
                with self.assertRaises(RuntimeError):
                    runner._prepare_auth(dict(host, identity_file=name), base, "")
            self.assertEqual(store.update_host(host["id"], identity_file="")["identity_file"], "")
            store.update_host(host["id"], identity_file="other")
            self.assertEqual(store.update_host(host["id"], auth_type="password", credential="pass")["identity_file"], "")

    def test_agent_auth_uses_the_local_keys_without_a_credential(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RemoteHostStore(Path(directory) / "hosts.db", Path(directory) / "key")
            host = store.add_host(name="agent-box", hostname="10.0.0.7", port=22, username="ubuntu",
                                  auth_type="agent", credential="", host_key="10.0.0.7 ssh-ed25519 AAAA",
                                  fingerprint="SHA256:abc")
            stored = store.get_host(host["id"], include_credential=True)
        self.assertEqual(stored["auth_type"], "agent")
        self.assertEqual(stored["credential"], "")
        self.assertEqual(stored["fingerprint"], "SHA256:abc")

    def test_agent_auth_builds_a_non_interactive_publickey_command(self):
        runner = SSHRunner({"id": "0123456789abcdef", "hostname": "host", "port": 22, "username": "user",
                            "auth_type": "agent", "credential": "", "host_key": "host ssh-ed25519 AAAA"})
        command, environment = runner.command("true", known_hosts="/dev/null", multiplex=False)
        self.assertIn("BatchMode=yes", command)
        # ssh honours only the first value of an option; a leading BatchMode=no
        # made agent mode hang on a password prompt instead of failing fast.
        self.assertNotIn("BatchMode=no", command)
        self.assertIn("PreferredAuthentications=publickey", command)
        self.assertIn("PasswordAuthentication=no", command)
        self.assertNotIn("-i", command)
        self.assertNotIn("IdentitiesOnly=yes", command)
        self.assertEqual(environment, {})

    def test_password_auth_keeps_an_interactive_prompt(self):
        runner = SSHRunner({"id": "0123456789abcdef", "hostname": "host", "port": 22, "username": "user",
                            "auth_type": "password", "credential": "secret", "host_key": "host ssh-ed25519 AAAA"})
        command, environment = runner.command("true", known_hosts="/dev/null", multiplex=False)
        self.assertIn("BatchMode=no", command)
        self.assertNotIn("BatchMode=yes", command)
        self.assertIn("PreferredAuthentications=password", command)
        self.assertIn("NumberOfPasswordPrompts=1", command)
        self.assertEqual(environment.get("SSH_ASKPASS_REQUIRE"), "force")

    def test_key_auth_disables_prompts(self):
        runner = SSHRunner({"id": "0123456789abcdef", "hostname": "host", "port": 22, "username": "user",
                            "auth_type": "key", "credential": "PRIVATE", "host_key": "host ssh-ed25519 AAAA"})
        command, _ = runner.command("true", known_hosts="/dev/null", identity_file="/tmp/key", multiplex=False)
        self.assertIn("BatchMode=yes", command)
        self.assertNotIn("BatchMode=no", command)
        self.assertIn("IdentitiesOnly=yes", command)

    def test_jump_hosts_are_validated_and_cleared_on_delete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = RemoteHostStore(root / "hosts.db", root / "master.key")
            bastion = store.add_host(name="bastion", hostname="10.0.0.1", port=22, username="jump",
                                     auth_type="agent", credential="", host_key="", fingerprint="")
            target = store.add_host(name="target", hostname="10.0.0.2", port=22, username="app",
                                    auth_type="agent", credential="", host_key="", fingerprint="",
                                    jump_host_id=bastion["id"])
            self.assertEqual(target["jump_host_id"], bastion["id"])
            self.assertEqual(store.jump_host(target)["name"], "bastion")
            self.assertIsNone(store.jump_host(store.get_host(bastion["id"])))

            # a host cannot jump through itself, through an unknown id, or in a loop
            with self.assertRaises(ValueError):
                store.update_host(bastion["id"], jump_host_id=bastion["id"])
            with self.assertRaises(ValueError):
                store.update_host(bastion["id"], jump_host_id="deadbeefdeadbeef")
            with self.assertRaises(ValueError):
                store.update_host(bastion["id"], jump_host_id=target["id"])

            # editing without touching the hop keeps it
            store.update_host(target["id"], name="target-renamed")
            self.assertEqual(store.get_host(target["id"])["jump_host_id"], bastion["id"])

            # deleting the bastion falls back to a direct connection
            store.delete_host(bastion["id"])
            self.assertEqual(store.get_host(target["id"])["jump_host_id"], "")

    def test_a_jump_host_becomes_a_proxy_command(self):
        jump = {"id": "aaaa", "hostname": "bastion.example", "port": 2222, "username": "hop",
                "auth_type": "agent", "credential": "", "host_key": "bastion ssh-ed25519 AAAA"}
        runner = SSHRunner({"id": "bbbb", "hostname": "target.example", "port": 22, "username": "app",
                            "auth_type": "key", "credential": "PRIVATE", "host_key": "target ssh-ed25519 BBBB",
                            "jump": jump})
        with tempfile.TemporaryDirectory() as directory:
            proxy, _ = runner.build_jump_proxy(Path(directory))
        command, _ = runner.command("true", known_hosts="/dev/null", identity_file="/tmp/key",
                                    multiplex=False, jump_proxy=proxy)
        proxy = next(item for item in command if item.startswith("ProxyCommand="))
        self.assertIn("bastion.example", proxy)
        self.assertIn("-p 2222", proxy)
        self.assertIn("-W %h:%p", proxy)
        self.assertIn("hop@bastion.example", proxy)
        # the hop is pinned like any other host
        self.assertIn("StrictHostKeyChecking=yes", proxy)
        self.assertEqual(runner.jump_description(), "hop@bastion.example:2222")

    def test_a_jump_chain_is_resolved_in_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = RemoteHostStore(root / "hosts.db", root / "master.key")
            outer = store.add_host(name="outer", hostname="10.0.0.1", port=22, username="hop",
                                   auth_type="agent", credential="", host_key="", fingerprint="")
            middle = store.add_host(name="middle", hostname="10.0.0.2", port=22, username="hop",
                                    auth_type="agent", credential="", host_key="", fingerprint="",
                                    jump_host_id=outer["id"])
            inner = store.add_host(name="inner", hostname="10.0.0.3", port=22, username="app",
                                   auth_type="agent", credential="", host_key="", fingerprint="",
                                   jump_host_id=middle["id"])
            self.assertEqual([hop["name"] for hop in store.jump_chain(store.get_host(inner["id"]))],
                             ["middle", "outer"])
            self.assertEqual(store.jump_chain(store.get_host(inner["id"]), limit=1)[0]["name"], "middle")
            # closing the loop is rejected
            with self.assertRaises(ValueError):
                store.update_host(outer["id"], jump_host_id=inner["id"])

    def test_two_hops_become_nested_proxy_commands(self):
        middle = {"id": "bbbb", "hostname": "mid.example", "port": 2201, "username": "hop",
                  "auth_type": "key", "credential": "PRIVATE-B", "host_key": ""}
        outer = {"id": "cccc", "hostname": "outer.example", "port": 2202, "username": "hop",
                 "auth_type": "key", "credential": "PRIVATE-C", "host_key": ""}
        runner = SSHRunner({"id": "dddd", "hostname": "target.example", "port": 22, "username": "app",
                            "auth_type": "agent", "credential": "", "host_key": "",
                            "jump_chain": [middle, outer]})
        with tempfile.TemporaryDirectory() as directory:
            proxy, passwords = runner.build_jump_proxy(Path(directory))
        self.assertIn("mid.example", proxy)
        self.assertIn("outer.example", proxy)
        # the outer hop is dialled by the middle one: it sits inside the nested
        # ProxyCommand, which the middle ssh runs before connecting itself
        nested_at = proxy.index("ProxyCommand=")
        self.assertLess(proxy.index("-p 2201"), nested_at)          # middle port in the outer options
        self.assertGreater(proxy.index("outer.example"), nested_at)  # outer hop is nested
        self.assertGreater(proxy.index("hop@mid.example"), nested_at)  # its own destination comes last
        self.assertGreater(proxy.index("-p 2202"), nested_at)
        self.assertEqual(passwords, [])
        self.assertEqual(runner.jump_description(), "hop@mid.example:2201 -> hop@outer.example:2202")

    def test_a_password_hop_and_a_password_target_share_one_askpass(self):
        hop = {"id": "eeee", "hostname": "hop.example", "port": 22, "username": "hop",
               "auth_type": "password", "credential": "hop-secret", "host_key": ""}
        runner = SSHRunner({"id": "ffff", "hostname": "target.example", "port": 22, "username": "app",
                            "auth_type": "password", "credential": "target-secret", "host_key": "",
                            "jump_chain": [hop]})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proxy, passwords = runner.build_jump_proxy(root)
            target_password = root / "password"
            target_password.write_text("target-secret")
            askpass = root / "askpass.sh"
            runner._write_askpass(root, target_password, passwords, askpass)
            body = askpass.read_text()
            hop_secret_file = passwords[0][1].read_text()
        self.assertEqual(len(passwords), 1)
        self.assertEqual(hop_secret_file, "hop-secret")
        self.assertIn("hop.example", body)
        # the target's own password is the fallback branch
        self.assertIn(str(target_password), body)
        self.assertTrue(body.startswith("#!/bin/sh"))

    def test_a_jump_host_can_be_typed_instead_of_saved(self):
        self.assertEqual(RemoteHostStore.parse_jump_spec("bastion.example", default_user="app"),
                         {"hostname": "bastion.example", "port": 22, "username": "app"})
        self.assertEqual(RemoteHostStore.parse_jump_spec("ops@bastion.example:2222"),
                         {"hostname": "bastion.example", "port": 2222, "username": "ops"})
        self.assertEqual(RemoteHostStore.parse_jump_spec("[::1]:2200", default_user="app")["port"], 2200)
        for bad in ("", "host:abc", "::1"):
            with self.assertRaises(ValueError):
                RemoteHostStore.parse_jump_spec(bad, default_user="app")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = RemoteHostStore(root / "hosts.db", root / "master.key")
            host = store.add_host(name="inner", hostname="10.0.0.9", port=22, username="app",
                                  auth_type="password", credential="target-secret",
                                  host_key="", fingerprint="",
                                  jump_spec="ops@bastion.example:2222")
            self.assertEqual(host["jump_spec"], "ops@bastion.example:2222")
            chain = store.jump_chain(host)
            self.assertEqual(len(chain), 1)
            self.assertTrue(chain[0]["inline"])
            self.assertEqual(chain[0]["username"], "ops")
            self.assertEqual(chain[0]["port"], 2222)
            # it borrows the target's own credential, which keeps secrets in one place
            self.assertEqual(chain[0]["credential"], "target-secret")

            runner = SSHRunner({**host, "jump_chain": chain})
            with tempfile.TemporaryDirectory() as nested:
                proxy, _ = runner.build_jump_proxy(Path(nested))
            self.assertIn("ops@bastion.example", proxy)
            self.assertIn("-p 2222", proxy)

            # a saved hop and a typed one are mutually exclusive
            with self.assertRaises(ValueError):
                store.add_host(name="clash", hostname="10.0.0.10", port=22, username="app",
                               auth_type="agent", credential="", host_key="", fingerprint="",
                               jump_host_id=host["id"], jump_spec="bastion.example")

    def test_database_file_is_owner_only(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "hosts.db"
            RemoteHostStore(db_path, Path(directory) / "key")
            self.assertEqual(db_path.stat().st_mode & 0o777, 0o600)

    def test_store_encrypts_credentials_and_round_trips_host(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = RemoteHostStore(root / "hosts.db", root / "master.key")
            host = store.add_host(
                name="build-box", hostname="10.0.0.8", port=22, username="ubuntu",
                auth_type="password", credential="super-secret",
                host_key="example ssh-ed25519 AAAATEST", fingerprint="SHA256:test",
            )
            raw = (root / "hosts.db").read_bytes()
            self.assertNotIn(b"super-secret", raw)
            loaded = store.get_host(host["id"], include_credential=True)
            self.assertEqual(loaded["credential"], "super-secret")
            self.assertEqual(loaded["fingerprint"], "SHA256:test")
            self.assertEqual((root / "master.key").stat().st_mode & 0o777, 0o600)

    def test_tmux_parser_adds_host_scoped_refs(self):
        fields = ["%4", "s:0.1", "s", "0", "main", "1", "claude", "Review", "/work", "1", "120", "40"]
        raw = FIELD_SEPARATOR.join(fields) + "\n"
        host_id = "0123456789abcdef"
        panes = parse_tmux_panes(raw, host_id)
        self.assertEqual(panes[0]["id"], f"{host_id}~%4")
        self.assertEqual(panes[0]["pane_id"], "%4")
        self.assertEqual(panes[0]["window_name"], "main")
        self.assertEqual(split_pane_ref(panes[0]["id"]), (host_id, "%4"))
        self.assertEqual(pane_ref("localhost", "%4"), "%4")

    def test_remote_tmux_format_avoids_control_characters(self):
        # tmux rewrites control characters (and non-ASCII) in -F output when the
        # remote locale is not UTF-8, so the field separator must be printable.
        runner = SSHRunner({"id": "0123456789abcdef", "hostname": "host", "port": 22,
                            "username": "user", "auth_type": "password", "credential": "x",
                            "host_key": "host ssh-ed25519 AAAA"})
        captured = {}

        class Result:
            returncode = 0
            stdout = b""
            stderr = b""

        def fake_run(command, **kwargs):
            captured["command"] = command
            return Result()

        runner.run = fake_run
        runner.list_panes()
        self.assertIn(FIELD_SEPARATOR, captured["command"])
        self.assertNotIn("\t", captured["command"])
        self.assertNotIn("\\t", captured["command"])

    def test_remote_panes_get_a_provider_even_when_the_shell_is_in_front(self):
        """远端 #92 那种：pane_current_command 是 zsh，里面跑着 codex。"""
        runner = SSHRunner({"id": "0123456789abcdef", "hostname": "host", "port": 22,
                            "username": "user", "auth_type": "password", "credential": "x",
                            "host_key": "host ssh-ed25519 AAAA"})
        fields = ["%132", "codexrt:0.0", "codexrt195", "0", "codexrt", "0", "zsh", "title",
                  "/home/demo/project", "1", "120", "40", "1793742663", "3239203"]
        panes_raw = FIELD_SEPARATOR.join(fields) + "\n"
        processes = " 3239203 1 zsh\n 3239300 3239203 node /opt/codex/bin/codex.js\n"

        class Result:
            returncode = 0
            stdout = (panes_raw + "\n" + PROCESS_TABLE_MARK + "\n" + processes).encode()
            stderr = b""

        runner.run = lambda command, **kwargs: Result()
        panes = runner.list_panes()
        self.assertEqual(len(panes), 1)
        self.assertEqual(panes[0]["command"], "zsh")
        self.assertEqual(panes[0]["pane_pid"], "3239203")
        self.assertEqual(panes[0]["provider"], "codex")

    def test_find_suffix_is_one_pruned_find_over_ssh(self):
        """深层路径搜索在远端只发一条 find，且跳过 .git/node_modules 这些目录。"""
        runner = SSHRunner({"id": "0123456789abcdef", "hostname": "host", "port": 22,
                            "username": "user", "auth_type": "password", "credential": "x",
                            "host_key": "host ssh-ed25519 AAAA"})
        captured = {}

        class Result:
            returncode = 0
            stdout = b"./runs/001/reports/sample/note.md\n./other/reports/sample/note.md\n"
            stderr = b""

        runner.run = lambda command, **kwargs: (captured.setdefault("command", command), Result())[1]
        hits = runner.find_suffix("/home/u/project/worktree", "reports/sample/note.md")
        self.assertEqual(hits, ["/home/u/project/worktree/runs/001/reports/sample/note.md",
                                "/home/u/project/worktree/other/reports/sample/note.md"])
        command = captured["command"]
        self.assertIn("cd /home/u/project/worktree", command)
        self.assertIn("-maxdepth 4", command)
        self.assertIn("-name .git", command)
        self.assertIn("-name node_modules", command)
        self.assertIn("-path '*reports/sample/note.md'", command)
        # 不接受穿越和换行
        self.assertEqual(runner.find_suffix("/tmp", "../../etc/passwd"), [])
        self.assertEqual(runner.find_suffix("/tmp", "a\nb"), [])

    def test_the_transcript_script_detects_an_agent_behind_a_shell(self):
        source = Path("remote_hosts.py").read_text()
        self.assertIn("detect_provider()", source)
        self.assertIn("args_match()", source)
        # 前台命令是 shell 时不能直接报 unsupported，要去看进程树
        self.assertIn('provider=$(detect_provider', source)

    def test_ssh_command_multiplexes_and_forces_a_utf8_locale(self):
        runner = SSHRunner({"id": "0123456789abcdef", "hostname": "host.example", "port": 22,
                            "username": "user", "auth_type": "password", "credential": "x",
                            "host_key": "host ssh-ed25519 AAAA"})
        command, _ = runner.command("tmux list-panes")
        joined = " ".join(command)
        self.assertIn("ControlMaster=auto", joined)
        self.assertIn("ControlPersist=600", joined)
        self.assertIn("ControlPath=", joined)
        self.assertIn("LC_ALL=", command[-1])
        direct, _ = runner.command("tmux list-panes", multiplex=False)
        self.assertNotIn("ControlMaster=auto", " ".join(direct))

    def test_multiplexing_can_be_disabled_by_environment(self):
        runner = SSHRunner({"id": "0123456789abcdef", "hostname": "host.example", "port": 22,
                            "username": "user", "auth_type": "password", "credential": "x",
                            "host_key": "host ssh-ed25519 AAAA"})
        with mock.patch.dict("os.environ", {"TMUX_WEB_SSH_MUX": "0"}):
            command, _ = runner.command("tmux list-panes")
        self.assertNotIn("ControlMaster=auto", " ".join(command))

    def test_mux_directory_is_private(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.dict("os.environ", {"TMUX_WEB_SSH_MUX_DIR": directory + "/mux"}):
                path = ssh_mux_path({"id": "0123456789abcdef", "hostname": "h", "port": 22, "username": "u"})
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
                self.assertLess(len(str(path)), 108)

    def test_shell_questions_require_matching_cursor_and_explicit_label(self):
        from tmuxweb import shell_prompt
        def frame(line, job="bash", x=None, below=0):
            width = len(line) if x is None else x
            return f"TW-CURSOR {width} 0 {below+1} 1 0 0 {job} %9 123 456\n{line}  \n"
        for label,kind,answer,job in [("Name: ", "text", "demo", "bsd-csh"),
                                     ("Continue? [y/N] ", "confirm", "n", "bash"),
                                     ("Press Enter to continue", "continue", "", "tcsh")]:
            raw=frame(label,job)
            q=remote_hosts.unpack_screen(raw)[1]["question"]
            self.assertEqual(q["kind"],kind)
            build=lambda data, value: shell_prompt.answer_args("%9",data,remote_hosts.ANSI_RE,q["id"],value)
            args=build(raw,answer)
            self.assertIn("send-keys -t %9 -H "+(answer+"\r").encode().hex(" "),args)
            self.assertIsNone(build(raw.replace("123 456","124 456"),answer))
            self.assertIsNone(build(raw.replace(label,"Password: "),answer))
            with self.assertRaises(ValueError):
                build(raw,"bad;\n")
        for raw in [frame("Name: ",x=0),frame("Name: ",below=1),frame("Name: ",job="vim"),
                    frame("Password: "),frame("Enter API token: "),frame("Continue? [y/N] n"),
                    frame("echo Continue? [y/N] ",job="codex"),frame("$ echo Continue? [y/N] "),
                    frame("Project name: ")+ "done\n"]:
            self.assertNotIn("question",remote_hosts.unpack_screen(raw)[1],raw)

    def test_cursor_screen_ignores_hidden_copy_and_alternate_modes(self):
        for flags in ("0 0 0","1 1 0","1 0 1","1 0 "):
            text, cursor = remote_hosts.unpack_screen("TW-CURSOR 3 1 20 "+flags+" bash\nresult")
            self.assertEqual((text,cursor), ("result",None))
        self.assertNotIn("-S", remote_hosts.screen_args("%9", 120, visible_only=True))
        self.assertRaises(ValueError, remote_hosts.screen_args, "%9;other", 20)

    def test_snapshot_ansi_uses_a_remote_digest_before_transferring_text(self):
        runner = SSHRunner({"id": "0123456789abcdef", "hostname": "host", "port": 22,
                            "username": "user", "auth_type": "password", "credential": "x",
                            "host_key": "host ssh-ed25519 AAAA"})
        calls = []

        class Result:
            def __init__(self, stdout=b"", returncode=0):
                self.stdout = stdout
                self.stderr = b""
                self.returncode = returncode

        def fake_run(command, **kwargs):
            calls.append(command)
            if command.endswith("| cksum"):
                return Result(b"3141592653 8192\n")
            return Result(b"TW-CURSOR 4 2 12 1 0 0 bash\npane text\n")

        runner.run = fake_run
        digest, content, cursor = runner.snapshot_ansi("%9", 500, "3141592653 8192")
        self.assertEqual(digest, "3141592653 8192")
        self.assertIsNone(content)
        self.assertEqual(len(calls), 1)
        digest, content, cursor = runner.snapshot_ansi("%9", 500, "1 1")
        self.assertEqual(content, "pane text\n")
        self.assertEqual(cursor, {"x":4, "below":9, "command":"bash"})
        self.assertTrue(all("display-message" in cmd and "capture-pane" in cmd for cmd in calls))
        self.assertEqual(len(calls), 3)

    def fake_transcript_runner(self, stdout: bytes, returncode: int = 0, stderr: bytes = b""):
        runner = self.make_runner()

        class Result:
            def __init__(self):
                self.stdout, self.stderr, self.returncode = stdout, stderr, returncode

        runner.run = lambda command, **kwargs: Result()
        return runner

    def test_remote_transcript_pulls_bytes_and_parses_them_here(self):
        payload = "\n".join([
            json.dumps({"type": "session_meta", "payload": {"cwd": "/srv/work"}}),
            json.dumps({"type": "response_item", "payload": {
                "type": "message", "role": "user", "id": "m1",
                "content": [{"type": "input_text", "text": "远端问题"}]}}),
            json.dumps({"type": "response_item", "payload": {
                "type": "message", "role": "assistant", "id": "m2",
                "content": [{"type": "output_text", "text": "远端回答"}]}}),
        ]) + "\n"
        stdout = b"TMUXWEB_PROVIDER<::>codex\nTMUXWEB_SESSION<::>abc-123\n" \
                 b"TMUXWEB_FORMAT<::>jsonl\nTMUXWEB_PAYLOAD\n" + payload.encode()
        runner = self.fake_transcript_runner(stdout)
        data = runner.transcript("%9", 20)
        self.assertEqual(data["provider"], "codex")
        self.assertEqual(data["session_id"], "abc-123")
        self.assertEqual([(item["role"], item["text"]) for item in data["messages"]],
                         [("user", "远端问题"), ("assistant", "远端回答")])
        self.assertEqual(data["pane"], "%9")

    def test_remote_transcript_needs_no_python_on_the_host(self):
        payload = "\n".join([
            json.dumps({"role": "user", "content": "问题"}),
            json.dumps({"role": "assistant", "content": "回答"}),
        ]) + "\n"
        stdout = b"TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>20261012_1\n" \
                 b"TMUXWEB_FORMAT<::>hermes-jsonl\nTMUXWEB_PAYLOAD\n" + payload.encode()
        runner = self.make_runner()
        captured = {}

        class Result:
            def __init__(self):
                self.stdout, self.stderr, self.returncode = stdout, b"", 0

        def fake_run(command, **kwargs):
            captured["command"] = command
            return Result()

        runner.run = fake_run
        data = runner.transcript("%9", 10)
        command = captured["command"]
        # transcripts are pulled as file bytes (tail) and parsed locally; sqlite3 and
        # a Hermes-only python3 runtime are last-resort paths, never the default
        self.assertIn("tail -c", command)
        # discovery scans only the newest files' tails, never whole 300 MB logs
        self.assertIn("ls -t", command)
        self.assertIn("head -3", command)
        self.assertIn("grep -qF", command)
        self.assertNotIn("grep -lF", command)
        # the python3 *runtime* (Hermes sqlite fallback) stays a last resort,
        # after the tail-based discovery; the bare word also appears in
        # agent_args as a name to match against, which never runs it
        self.assertLess(command.index("tail -c"), command.index("command -v python3"))
        self.assertNotIn("--pane", command)  # the old python reader invocation is gone
        self.assertEqual([item["text"] for item in data["messages"]], ["问题", "回答"])

    def test_restart_info_parses_the_live_argv(self):
        runner = self.make_runner()
        captured = {}

        class Result:
            def __init__(self, stdout):
                self.stdout, self.stderr, self.returncode = stdout, b"", 0

        def fake_run(command, **kwargs):
            captured["command"] = command
            return Result(b"TMUXWEB_PROVIDER<::>codex\n"
                          b"TMUXWEB_SESSION<::>0199aaaa-bbbb-cccc-dddd-eeeeffff0000\n"
                          b"TMUXWEB_ARGV<::>codex --model 'gpt 5' resume 0199aaaa-bbbb-cccc-dddd-eeeeffff0000\n"
                          b"TMUXWEB_PANE_PID<::>4242\n")

        runner.run = fake_run
        info = runner.restart_info("%9")
        self.assertIn("TMUXWEB_RESTART_INFO=1", captured["command"])
        self.assertIn("%9", captured["command"])
        self.assertEqual(info, {
            "provider": "codex",
            "session_id": "0199aaaa-bbbb-cccc-dddd-eeeeffff0000",
            "argv": ["codex", "--model", "gpt 5", "resume",
                     "0199aaaa-bbbb-cccc-dddd-eeeeffff0000"],
            "pane_pid": "4242"})

    def test_restart_info_surfaces_a_remote_error(self):
        runner = self.make_runner()

        class Result:
            def __init__(self):
                self.stdout = b"TMUXWEB_ERROR<::>unsupported pane command: zsh\n"
                self.stderr, self.returncode = b"", 0

        runner.run = lambda command, **kwargs: Result()
        with self.assertRaises(RuntimeError):
            runner.restart_info("%9")

    def test_large_remote_codex_pages_count_chat_messages_and_follow_real_offsets(self):
        # Exercise the actual discovery + append scripts. No connection to a live tmux.
        runner = self.make_runner()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sid = '11111111-1111-1111-1111-111111111111'
            path = home / '.codex' / 'sessions' / (sid + '.jsonl')
            path.parent.mkdir(parents=True)
            for name, script in {
                "tmux": 'case "$5" in *pane_current_path*) echo "/example<::>demo<::>codex";; *pane_pid*) echo 789;; *) echo demo;; esac',
                "ps": "echo codex resume " + sid,
                "pgrep": "exit 1",
            }.items():
                f = home / name
                f.write_text('#!/bin/sh\n' + script + '\n')
                f.chmod(0o700)
            def msg(i):
                return json.dumps({"type": "response_item", "timestamp": i, "payload": {
                    "type": "message", "role": "user" if i % 2 else "assistant", "id": f"id{i}",
                    "content": [{"type": "input_text", "text": f"turn {i}"},
                                {"type": "input_image", "image_url": "omitted-image"}]}}) + "\n"
            noise = json.dumps({"type": "response_item", "payload": {
                "type": "reasoning", "data": "x" * 150000}}) + "\n"
            path.write_text("".join(msg(i) for i in range(520)) + noise * 32 + msg(520))
            env = dict(os.environ, HOME=tmp, PATH=tmp + os.pathsep + os.environ["PATH"], TMUX_BIN=str(home / "tmux"))
            reads = []
            def run(command, **kwargs):
                res = subprocess.run(["sh", "-c", command], env=env, capture_output=True, check=True, timeout=10)
                reads.append(remote_hosts.parse_transcript_response(res.stdout))
                return res
            runner.run = run
            page = runner.transcript("%9", 300)
            self.assertTrue(page["has_more"])
            self.assertEqual([m["id"] for m in page["messages"]], [f"id{i}" for i in range(221, 521)])
            self.assertNotIn("omitted-image", reads[0][1])
            self.assertLess(len(reads[0][1]), 150000)
            full = runner.transcript("%9", 500)
            self.assertEqual(full["messages"][0]["id"], "id21")
            self.assertTrue(full["has_more"])
            with path.open("a") as f:
                f.write(msg(521))
            TRANSCRIPT_CACHE.clear()
            updated = runner.transcript("%9", 500)
            self.assertEqual([m["id"] for m in updated["messages"]], [f"id{i}" for i in range(22, 522)])
            self.assertEqual(reads[-1][1], msg(521))
            self.assertEqual(reads[-1][0]["TMUXWEB_MODE"], "append")

    def test_incremental_transcript_only_transfers_new_bytes(self):
        runner = self.make_runner()
        calls = []

        first_lines = [
            json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "id": "m1",
                                                             "content": [{"type": "input_text", "text": "问题一"}]}}),
            json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant", "id": "m2",
                                                             "content": [{"type": "output_text", "text": "回答一"}]}}),
        ]
        discovery = (b"TMUXWEB_PROVIDER<::>codex\nTMUXWEB_SESSION<::>abc\nTMUXWEB_FORMAT<::>jsonl\n"
                     b"TMUXWEB_PRIMARY<::>/home/user/.codex/sessions/a.jsonl\n"
                     b"TMUXWEB_STAMP<::>1793000000 " + str(len("\n".join(first_lines) + "\n")).encode() +
                     b"\nTMUXWEB_PAYLOAD\n") + ("\n".join(first_lines) + "\n").encode()

        appended = [json.dumps({"type": "response_item", "payload": {
            "type": "message", "role": "assistant", "id": "m3", "content": [{"type": "output_text", "text": "回答二"}]}})]
        size_after = len("\n".join(first_lines) + "\n") + len(appended[0] + "\n")
        follow = (b"TMUXWEB_MODE<::>append\nTMUXWEB_STAMP<::>1793000005 " + str(size_after).encode() +
                  b"\nTMUXWEB_PAYLOAD\n") + (appended[0] + "\n").encode()

        class Result:
            def __init__(self, stdout):
                self.stdout, self.stderr, self.returncode = stdout, b"", 0

        def fake_run(command, **kwargs):
            calls.append(command)
            # 增量请求按偏移 tail（`tail -c +N`），发现请求是整段脚本
            return Result(follow if "tail -c +" in command else discovery)
            # discovery script contains the Claude/Codex locator; the follow script stats + tails

        runner.run = fake_run
        first = runner.transcript("%9", 20)
        self.assertEqual([item["text"] for item in first["messages"]], ["问题一", "回答一"])
        TRANSCRIPT_CACHE.clear()  # simulate the next poll after the 2s TTL
        self.assertIn("TMUXWEB_PAYLOAD", discovery.decode())

        second = runner.transcript("%9", 20)
        # the follow-up command carries the file and the byte offset, not a refetch
        self.assertIn("/home/user/.codex/sessions/a.jsonl", calls[-1])
        self.assertIn(str(len("\n".join(first_lines) + "\n")), calls[-1])
        self.assertEqual([item["text"] for item in second["messages"]], ["问题一", "回答一", "回答二"])

    def test_incremental_transcript_resets_when_the_file_is_rewritten(self):
        runner = self.make_runner()
        calls = []
        line = json.dumps({"role": "assistant", "content": "旧内容"}) + "\n"
        rebuilt = json.dumps({"role": "assistant", "content": "新内容"}) + "\n"
        discovery = (b"TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s1\nTMUXWEB_FORMAT<::>hermes-jsonl\n"
                     b"TMUXWEB_PRIMARY<::>/home/user/.hermes/sessions/s1.jsonl\nTMUXWEB_STAMP<::>1793000000 "
                     + str(len(line)).encode() + b"\nTMUXWEB_PAYLOAD\n") + line.encode()
        rewritten = (b"TMUXWEB_MODE<::>full\nTMUXWEB_STAMP<::>1793000100 " + str(len(rebuilt)).encode() +
                     b"\nTMUXWEB_PAYLOAD\n") + rebuilt.encode()

        class Result:
            def __init__(self, stdout):
                self.stdout, self.stderr, self.returncode = stdout, b"", 0

        def fake_run(command, **kwargs):
            calls.append(command)
            return Result(discovery if len(calls) == 1 else rewritten)

        runner.run = fake_run
        first = runner.transcript("%9", 20)
        self.assertEqual([item["text"] for item in first["messages"]], ["旧内容"])
        TRANSCRIPT_CACHE.clear()
        second = runner.transcript("%9", 20)
        self.assertEqual([item["text"] for item in second["messages"]], ["新内容"])

    def test_incremental_transcript_falls_back_to_discovery_when_the_file_vanishes(self):
        runner = self.make_runner()
        calls = []
        line = json.dumps({"role": "assistant", "content": "仍在"}) + "\n"
        discovery = (b"TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s1\nTMUXWEB_FORMAT<::>hermes-jsonl\n"
                     b"TMUXWEB_PRIMARY<::>/home/user/.hermes/sessions/s1.jsonl\nTMUXWEB_STAMP<::>1793000000 "
                     + str(len(line)).encode() + b"\nTMUXWEB_PAYLOAD\n") + line.encode()
        missing = b"TMUXWEB_ERROR<::>file missing\n"

        class Result:
            def __init__(self, stdout, returncode=0):
                self.stdout, self.stderr, self.returncode = stdout, b"", returncode

        def fake_run(command, **kwargs):
            calls.append(command)
            if len(calls) == 1:
                return Result(discovery)
            if len(calls) == 2:
                return Result(missing, returncode=25)
            return Result(discovery)

        runner.run = fake_run
        runner.transcript("%9", 20)
        TRANSCRIPT_CACHE.clear()
        runner.transcript("%9", 20)  # follow fails -> full discovery runs again
        TRANSCRIPT_CACHE.clear()
        self.assertEqual(len(calls), 3)
        self.assertEqual([item["text"] for item in runner.transcript("%9", 20)["messages"]], ["仍在"])

    def test_gzipped_payloads_are_decoded(self):
        import gzip as gziplib
        payload = "\n".join([
            json.dumps({"role": "user", "content": "压缩的问题"}),
            json.dumps({"role": "assistant", "content": "压缩的回答"}),
        ]) + "\n"
        stdout = (b"TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s9\nTMUXWEB_FORMAT<::>hermes-jsonl\n"
                  b"TMUXWEB_ENCODING<::>gzip\nTMUXWEB_PAYLOAD\n") + gziplib.compress(payload.encode())
        header, decoded = parse_transcript_response(stdout)
        self.assertEqual(header["TMUXWEB_ENCODING"], "gzip")
        self.assertEqual(decoded, payload)

        runner = self.make_runner()

        class Result:
            def __init__(self, stdout):
                self.stdout, self.stderr, self.returncode = stdout, b"", 0

        runner.run = lambda command, **kwargs: Result(stdout)
        data = runner.transcript("%9", 10)
        self.assertEqual([item["text"] for item in data["messages"]], ["压缩的问题", "压缩的回答"])

    def test_a_broken_gzip_payload_is_reported(self):
        stdout = (b"TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s9\nTMUXWEB_FORMAT<::>hermes-jsonl\n"
                  b"TMUXWEB_ENCODING<::>gzip\nTMUXWEB_PAYLOAD\nnot-gzip")
        with self.assertRaisesRegex(RuntimeError, "cannot decode"):
            parse_transcript_response(stdout)

    def test_follow_rediscovers_when_the_pane_starts_a_new_session(self):
        runner = self.make_runner()
        calls = []
        old_line = json.dumps({"role": "assistant", "content": "旧会话"}) + "\n"
        new_line = json.dumps({"role": "assistant", "content": "新会话"}) + "\n"
        discovery = (
            "TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s1\nTMUXWEB_FORMAT<::>hermes-jsonl\n"
            "TMUXWEB_TITLE<::>旧任务\nTMUXWEB_PRIMARY<::>/home/user/.hermes/sessions/s1.jsonl\n"
            f"TMUXWEB_STAMP<::>1793000000 {len(old_line.encode())}\nTMUXWEB_PAYLOAD\n" + old_line
        ).encode()
        # the pinned file is still there and unchanged, but the pane title moved on
        follow = (
            "TMUXWEB_MODE<::>append\nTMUXWEB_TRUNCATED<::>0\nTMUXWEB_ENCODING<::>none\n"
            "TMUXWEB_TITLE<::>新任务\n"
            f"TMUXWEB_STAMP<::>1793000000 {len(old_line.encode())}\nTMUXWEB_PAYLOAD\n"
        ).encode()
        rediscovered = (
            "TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s2\nTMUXWEB_FORMAT<::>hermes-jsonl\n"
            "TMUXWEB_TITLE<::>新任务\nTMUXWEB_PRIMARY<::>/home/user/.hermes/sessions/s2.jsonl\n"
            f"TMUXWEB_STAMP<::>1793000100 {len(new_line.encode())}\nTMUXWEB_PAYLOAD\n" + new_line
        ).encode()

        class Result:
            def __init__(self, stdout):
                self.stdout, self.stderr, self.returncode = stdout, b"", 0

        def fake_run(command, **kwargs):
            calls.append(command)
            if len(calls) == 1:
                return Result(discovery)
            if "tail -c +" in command:
                return Result(follow)
            return Result(rediscovered)

        runner.run = fake_run
        first = runner.transcript("%9", 20)
        self.assertEqual([message["text"] for message in first["messages"]], ["旧会话"])
        TRANSCRIPT_CACHE.clear()
        second = runner.transcript("%9", 20)
        # the stale file is abandoned instead of being tailed forever
        self.assertEqual([message["text"] for message in second["messages"]], ["新会话"])
        self.assertEqual(len(calls), 3)

    def test_relocation_interval_forces_a_lookup(self):
        runner = self.make_runner()
        line = json.dumps({"role": "assistant", "content": "内容"}) + "\n"
        discovery = (
            "TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s1\nTMUXWEB_FORMAT<::>hermes-jsonl\n"
            "TMUXWEB_TITLE<::>任务\nTMUXWEB_PRIMARY<::>/home/user/.hermes/sessions/s1.jsonl\n"
            f"TMUXWEB_STAMP<::>1793000000 {len(line.encode())}\nTMUXWEB_PAYLOAD\n" + line
        ).encode()
        calls = []

        class Result:
            def __init__(self):
                self.stdout, self.stderr, self.returncode = discovery, b"", 0

        runner.run = lambda command, **kwargs: (calls.append(command), Result())[1]
        runner.transcript("%9", 20)
        TRANSCRIPT_CACHE.clear()
        TRANSCRIPT_STATE[("0123456789abcdef", "%9")]["relocated_at"] = 0
        with mock.patch.dict("os.environ", {"TMUXWEB_TRANSCRIPT_RELOCATE": "1"}):
            runner.transcript("%9", 20)
        self.assertIn("pane=$1", calls[-1])  # discovery ran again instead of the tail

    def test_follow_keeps_the_relocation_clock(self):
        """每次跟读都把 relocated_at 重置回现在的话，30 秒重定位永远等不到：
        session 换了也只能靠标题变化才发现。"""
        runner = self.make_runner()
        line = json.dumps({"role": "assistant", "content": "内容"}) + "\n"
        discovery = (
            "TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s1\nTMUXWEB_FORMAT<::>hermes-jsonl\n"
            "TMUXWEB_TITLE<::>任务\nTMUXWEB_PRIMARY<::>/home/user/.hermes/sessions/s1.jsonl\n"
            f"TMUXWEB_STAMP<::>1793000000 {len(line.encode())}\nTMUXWEB_PAYLOAD\n" + line
        ).encode()
        follow = (
            "TMUXWEB_MODE<::>append\nTMUXWEB_TRUNCATED<::>0\nTMUXWEB_ENCODING<::>none\n"
            "TMUXWEB_TITLE<::>任务\n"
            f"TMUXWEB_STAMP<::>1793000000 {len(line.encode())}\nTMUXWEB_PAYLOAD\n"
        ).encode()
        calls = []

        class Result:
            def __init__(self, stdout):
                self.stdout, self.stderr, self.returncode = stdout, b"", 0

        def fake_run(command, **kwargs):
            calls.append(command)
            if "tail -c +" in command:
                return Result(follow)
            return Result(discovery)

        runner.run = fake_run
        clock = {"now": 1000.0}
        with mock.patch("time.monotonic", side_effect=lambda: clock["now"]):
            runner.transcript("%9", 20)  # discovery at t=1000
            TRANSCRIPT_CACHE.clear()
            state = TRANSCRIPT_STATE[("0123456789abcdef", "%9")]
            self.assertEqual(state["relocated_at"], 1000.0)
            clock["now"] = 1005.0
            runner.transcript("%9", 20)  # follow at t=1005
            TRANSCRIPT_CACHE.clear()
            state = TRANSCRIPT_STATE[("0123456789abcdef", "%9")]
            self.assertEqual(state["relocated_at"], 1000.0, "跟读不该刷新重定位时钟")
            clock["now"] = 1000.0 + 31.0
            runner.transcript("%9", 20)  # 30 秒到了：重发现
            self.assertIn("pane=$1", calls[-1])

    def test_refresh_drops_the_incremental_state(self):
        runner = self.make_runner()
        line = json.dumps({"role": "assistant", "content": "内容"}) + "\n"
        discovery = (
            "TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s1\nTMUXWEB_FORMAT<::>hermes-jsonl\n"
            "TMUXWEB_TITLE<::>任务\nTMUXWEB_PRIMARY<::>/home/user/.hermes/sessions/s1.jsonl\n"
            f"TMUXWEB_STAMP<::>1793000000 {len(line.encode())}\nTMUXWEB_PAYLOAD\n" + line
        ).encode()

        class Result:
            def __init__(self):
                self.stdout, self.stderr, self.returncode = discovery, b"", 0

        calls = []
        runner.run = lambda command, **kwargs: (calls.append(command), Result())[1]
        runner.transcript("%9", 20)
        self.assertIn(("0123456789abcdef", "%9"), TRANSCRIPT_STATE)
        runner.transcript("%9", 20, refresh=True)
        self.assertIn("pane=$1", calls[-1])

    def test_remote_transcript_surfaces_helper_errors(self):
        stdout = b"TMUXWEB_ERROR<::>no Codex transcript for /srv/work\n"
        runner = self.fake_transcript_runner(stdout, returncode=23)
        with self.assertRaisesRegex(RuntimeError, "no Codex transcript"):
            runner.transcript("%9", 10)

    def test_remote_transcript_rejects_empty_sessions(self):
        stdout = b"TMUXWEB_PROVIDER<::>claude\nTMUXWEB_SESSION<::>abc\n" \
                 b"TMUXWEB_FORMAT<::>jsonl\nTMUXWEB_PAYLOAD\n"
        runner = self.fake_transcript_runner(stdout)
        with self.assertRaisesRegex(RuntimeError, "no messages"):
            runner.transcript("%9", 10)

    def make_runner(self):
        TRANSCRIPT_CACHE.clear()
        TRANSCRIPT_STATE.clear()
        return SSHRunner({"id": "0123456789abcdef", "hostname": "host", "port": 22,
                          "username": "user", "auth_type": "password", "credential": "x",
                          "host_key": "host ssh-ed25519 AAAA"})

    def test_remote_directory_listing_needs_no_python_on_the_host(self):
        runner = self.make_runner()
        captured = {}

        class Result:
            def __init__(self, stdout=b"", stderr=b"", returncode=0):
                self.stdout, self.stderr, self.returncode = stdout, stderr, returncode

        listing = (
            b"TMUXWEB_PATH\t/srv/work\n"
            b"f\t12\t1793000000.5\t/srv/work/notes.md\n"
            b"d\t4096\t1793000001.0\t/srv/work/src\n"
            b"f\t3\t1793000002.0\t/srv/work/.env\n"
        )

        def fake_run(command, **kwargs):
            captured["command"] = command
            return Result(listing)

        runner.run = fake_run
        data = runner.list_files("/srv/work")
        self.assertNotIn("python3", captured["command"])
        self.assertIn('find "$dir" -mindepth 1 -maxdepth 1', captured["command"])
        self.assertEqual(data["path"], "/srv/work")
        self.assertEqual([entry["name"] for entry in data["entries"]], ["src", "notes.md"])
        self.assertEqual(data["entries"][1]["size"], 12)
        self.assertEqual(data["parent"], "/srv")
        self.assertEqual(data["host_id"], "0123456789abcdef")

    def test_remote_listing_parser_handles_gnu_stat_and_bsd_stat_formats(self):
        directory = "/srv/work"
        gnu = ("TMUXWEB_PATH\t/srv/work\n"
               "regular file\t42\t1793000000\t/srv/work/a.sql\n"
               "directory\t4096\t1793000001\t/srv/work/sub\n"
               "symbolic link\t7\t1793000002\t/srv/work/link\n")
        parsed = parse_remote_listing(gnu, directory, show_hidden=True)
        self.assertEqual([(entry["name"], entry["type"]) for entry in parsed["entries"]],
                         [("sub", "dir"), ("a.sql", "file"), ("link", "link")])
        self.assertEqual(parsed["entries"][1]["size"], 42)
        bsd = ("TMUXWEB_PATH\t/srv/work\n"
               "Regular File\t9\t1793000000\t/srv/work/b.sql\n"
               "Directory\t4096\t1793000001\t/srv/work/sub\n")
        parsed = parse_remote_listing(bsd, directory)
        self.assertEqual([(entry["name"], entry["type"]) for entry in parsed["entries"]],
                         [("sub", "dir"), ("b.sql", "file")])

    def test_remote_listing_parser_reports_errors_and_limits(self):
        with self.assertRaises(RuntimeError):
            parse_remote_listing("TMUXWEB_ERROR\tnot a directory: /etc/hosts\n", "/etc/hosts")
        raw = "TMUXWEB_PATH\t/srv\n" + "".join(
            f"f\t1\t1793000000\t/srv/f{index}.txt\n" for index in range(5)
        )
        parsed = parse_remote_listing(raw, "/srv", limit=2)
        self.assertEqual(len(parsed["entries"]), 2)
        self.assertTrue(parsed["truncated"])

    def test_remote_listing_script_runs_with_plain_sh(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "visible.txt").write_text("x" * 7)
            Path(directory, ".hidden").write_text("x")
            Path(directory, "sub").mkdir()
            completed = subprocess.run(["sh", "-c", REMOTE_LIST_SCRIPT, "sh", directory],
                                       capture_output=True, text=True)
            parsed = parse_remote_listing(completed.stdout, directory)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual([(entry["name"], entry["type"], entry["size"]) for entry in parsed["entries"]],
                         [("sub", "dir", 0), ("visible.txt", "file", 7)])

    def test_the_listing_script_avoids_gnu_and_bsd_exclusive_formats(self):
        """macOS 的 stat 没有 %HT、find 没有 -printf：都写死会让远端列表整个空掉。

        之前 macmini 的文件面板就是空的 —— 脚本走了 BSD 分支，`stat -f '%HT…'` 打不出类型，
        解析器扔掉所有行（fields != 4）。现在类型用 POSIX test 判断，stat 只用来取大小/时间。
        """
        self.assertNotIn("-printf", REMOTE_LIST_SCRIPT)
        self.assertNotIn("%HT", REMOTE_LIST_SCRIPT)
        self.assertIn('if [ -L "$p" ]; then k=l', REMOTE_LIST_SCRIPT)
        self.assertIn('elif [ -d "$p" ]; then k=d', REMOTE_LIST_SCRIPT)
        self.assertIn('elif [ -f "$p" ]; then k=f', REMOTE_LIST_SCRIPT)
        # GNU 与 BSD 的 stat 各来一次，谁在前都行，但两边都得有
        self.assertIn('stat -c %s "$p"', REMOTE_LIST_SCRIPT)
        self.assertIn('stat -f %z "$p"', REMOTE_LIST_SCRIPT)
        self.assertIn('printf "%s\\t%s\\t%s\\t%s\\n" "$k" "$size" "$mtime" "$p"', REMOTE_LIST_SCRIPT)

    def test_remote_file_size_limit_is_enforced_before_transfer(self):
        runner = self.make_runner()

        class Result:
            def __init__(self, stdout=b"", stderr=b"", returncode=0):
                self.stdout, self.stderr, self.returncode = stdout, stderr, returncode

        runner.run = lambda command, **kwargs: Result(b"x" * 11)
        with self.assertRaisesRegex(RuntimeError, "download limit"):
            runner.download_file("/srv/work/big.bin", 10)
        self.assertEqual(runner.download_file("/srv/work/small.bin", 100), b"x" * 11)

    def test_probe_finds_tmux_outside_the_noninteractive_path(self):
        with tempfile.TemporaryDirectory() as home:
            binary = Path(home, "bin", "tmux")
            binary.parent.mkdir(parents=True)
            binary.write_text("#!/bin/sh\nexit 0\n")
            binary.chmod(0o755)
            completed = subprocess.run(
                ["/bin/sh", "-c", remote_hosts.TMUX_PROBE_SCRIPT], capture_output=True, text=True,
                env={"HOME": home, "PATH": str(binary.parent)},
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), str(binary))

    def test_the_tmux_path_is_saved_with_the_host(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RemoteHostStore(Path(directory) / "hosts.db", Path(directory) / "key")
            host = store.add_host(name="mac", hostname="10.0.0.8", port=22, username="mars",
                                  auth_type="agent", credential="", host_key="", fingerprint="")
            self.assertEqual(host.get("tmux_path", ""), "")
            updated = store.update_host(host["id"], tmux_path="/opt/homebrew/bin/tmux")
            self.assertEqual(updated["tmux_path"], "/opt/homebrew/bin/tmux")
            self.assertEqual(store.get_host(host["id"])["tmux_path"], "/opt/homebrew/bin/tmux")
            # editing something else must not drop it
            renamed = store.update_host(host["id"], name="mac-mini")
            self.assertEqual(renamed["tmux_path"], "/opt/homebrew/bin/tmux")

    def test_a_saved_tmux_path_skips_the_probe(self):
        host = dict(FAKE_SSH_HOST, tmux_path="/opt/homebrew/bin/tmux")
        clear_tmux_cache(host)
        runner = SSHRunner(host)

        def must_not_probe(*args, **kwargs):
            raise AssertionError("a saved tmux path must not trigger a probe")

        runner.run = must_not_probe
        self.assertEqual(runner.tmux_binary(), "/opt/homebrew/bin/tmux")

    def test_a_successful_probe_hands_the_path_to_the_app(self):
        host = dict(FAKE_SSH_HOST)
        clear_tmux_cache(host)
        runner = SSHRunner(host)

        class Result:
            returncode = 0
            stdout = b"/opt/homebrew/bin/tmux\n"
            stderr = b""

        runner.run = lambda command, **kwargs: Result()
        saved = []
        runner.on_tmux_bin = saved.append
        self.assertEqual(runner.tmux_binary(), "/opt/homebrew/bin/tmux")
        self.assertEqual(saved, ["/opt/homebrew/bin/tmux"])

    def test_the_terminal_attach_uses_the_resolved_tmux(self):
        """`zsh: command not found: tmux` came from the PTY attach missing TMUX_BIN."""
        host = dict(FAKE_SSH_HOST, id="mac", tmux_path="/opt/homebrew/bin/tmux")
        clear_tmux_cache(host)
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch("subprocess.Popen") as popen, \
                mock.patch("os.openpty", return_value=(9, 10)), \
                mock.patch("os.close"), \
                mock.patch.object(remote_hosts.RemoteTerminalSession, "_set_size"):
            session = remote_hosts.RemoteTerminalSession(host, "%13", 80, 24)
            argv = popen.call_args[0][0]
            remote = argv[-1]
        self.assertIn("export TMUX_BIN=/opt/homebrew/bin/tmux", remote)
        self.assertIn("S=%13", remote)
        self.assertIn('$TM attach-session -t "$S"', remote)
        # leaving a phone-sized window behind breaks the next viewer: restore the size,
        # and drop the `window-size manual` that resize-window forces
        self.assertIn("resize-window", remote)
        self.assertIn("show-options -w -v", remote)          # the window's own size mode
        self.assertIn('set-option -w -t "$S" window-size', remote)
        self.assertIn('set-option -w -t "$S" window-size', remote)
        self.assertEqual(session.pane_id, "%13")

    def test_a_failed_remote_attach_closes_both_pty_fds(self):
        """Popen raising (EMFILE) must not leak the fresh pty pair on remote attaches."""
        host = dict(FAKE_SSH_HOST)
        opened = []
        real_openpty = os.openpty

        def record_openpty():
            pair = real_openpty()
            opened.append(pair)
            return pair

        with mock.patch("subprocess.Popen", side_effect=OSError(24, "Too many open files")), \
                mock.patch("os.openpty", side_effect=record_openpty), \
                mock.patch.object(remote_hosts.SSHRunner, "tmux_binary", return_value="/usr/bin/tmux"), \
                mock.patch.object(remote_hosts.RemoteTerminalSession, "_set_size"):
            with self.assertRaises(OSError):
                remote_hosts.RemoteTerminalSession(host, "%80", 80, 24)
        self.assertEqual(len(opened), 1)
        master, slave = opened[0]
        try:
            with self.assertRaises(OSError):
                os.fstat(master)
            with self.assertRaises(OSError):
                os.fstat(slave)
        finally:
            for fd in (master, slave):
                try:
                    os.close(fd)
                except OSError:
                    pass

    def test_status_many_asks_every_pane_in_one_ssh(self):
        """A 35-pane host must not cost 35 round trips just to learn busy/idle."""
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)
        seen = {}

        def fake_run(command, **kwargs):
            seen["command"] = command
            return subprocess.CompletedProcess([], 0, b"\x1f%8 idle\n\x1f%9 busy\n", b"")

        with mock.patch.object(runner, "run", side_effect=fake_run):
            states = runner.status_many(["%8", "%9", "bogus"])
        self.assertEqual(states, {"%8": "idle", "%9": "busy"})
        command = seen["command"]
        self.assertIn("for pane in %8 %9", command)          # the bogus id is dropped
        self.assertIn("TMUXWEB_STATUS_ONLY=1", command)
        self.assertIn("TMUXWEB_STATUS", command)

    def test_status_many_splits_a_big_host_into_parallel_chunks(self):
        """17 panes on one host must not pay the per-pane loop serially (7s+)."""
        import re
        import threading
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)
        calls = []
        lock = threading.Lock()

        def fake_run(command, **kwargs):
            listed = re.search(r"for pane in ([^;]+);", command).group(1)
            panes = re.findall(r"%\d+", listed)
            with lock:
                calls.append(tuple(panes))
            lines = "".join("\x1f%s idle\n" % pane for pane in panes)
            return subprocess.CompletedProcess([], 0, lines.encode(), b"")

        ids = ["%%%d" % i for i in range(1, 18)]
        with mock.patch.object(runner, "run", side_effect=fake_run):
            states = runner.status_many(ids)
        self.assertEqual(len(states), 17)
        self.assertEqual(set(states), set(ids))
        self.assertTrue(all(state == "idle" for state in states.values()))
        self.assertGreater(len(calls), 1)          # chunked, not one serial loop
        self.assertLessEqual(len(calls), 4)
        asked = [pane for call in calls for pane in call]
        self.assertEqual(sorted(asked), sorted(ids))  # every pane asked exactly once

    def test_status_many_keeps_other_chunks_when_one_fails(self):
        """A dead chunk must not lose the verdicts the other chunks already got."""
        import re
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)

        def fake_run(command, **kwargs):
            listed = re.search(r"for pane in ([^;]+);", command).group(1)
            panes = re.findall(r"%\d+", listed)
            if "%1" in panes:
                raise RuntimeError("ssh hiccup")
            lines = "".join("\x1f%s busy\n" % pane for pane in panes)
            return subprocess.CompletedProcess([], 0, lines.encode(), b"")

        ids = ["%%%d" % i for i in range(1, 18)]
        with mock.patch.object(runner, "run", side_effect=fake_run):
            states = runner.status_many(ids)
        # chunk 0 holds %1..%5 (contiguous split); the other 12 panes still land
        self.assertEqual(len(states), 12)
        self.assertNotIn("%1", states)
        self.assertEqual(states["%17"], "busy")

    def test_verdicts_many_returns_status_and_decision_in_one_ssh(self):
        """One SSH call must carry both the verdict and the decision point:
        %9 is busy with an outstanding call (a permission wait), %8 idle."""
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)
        seen = {}

        def fake_run(command, **kwargs):
            seen["command"] = command
            return subprocess.CompletedProcess(
                [], 0, b"\x1f%8 idle no\n\x1f%9 busy yes\n", b"")

        with mock.patch.object(runner, "run", side_effect=fake_run):
            states, decisions = runner.verdicts_many(["%8", "%9", "bogus"])
        self.assertEqual(states, {"%8": "idle", "%9": "busy"})
        self.assertEqual(decisions, {"%8": False, "%9": True})
        command = seen["command"]
        self.assertIn("for pane in %8 %9", command)          # the bogus id is dropped
        self.assertIn("TMUXWEB_STATUS_ONLY=1", command)
        self.assertIn("TMUXWEB_DECISION", command)

    def test_verdicts_many_treats_a_missing_decision_token_as_no(self):
        """Old 2-token output (no decision token) must still parse — and the
        pane decides False, fail closed, never guessed."""
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)

        def fake_run(command, **kwargs):
            return subprocess.CompletedProcess([], 0, b"\x1f%8 idle\n\x1f%9 busy\n", b"")

        with mock.patch.object(runner, "run", side_effect=fake_run):
            states, decisions = runner.verdicts_many(["%8", "%9"])
        self.assertEqual(states, {"%8": "idle", "%9": "busy"})
        self.assertEqual(decisions, {"%8": False, "%9": False})

    def test_verdicts_many_keeps_other_chunks_when_one_fails(self):
        """A dead chunk must not lose the verdicts the other chunks already got."""
        import re
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)

        def fake_run(command, **kwargs):
            listed = re.search(r"for pane in ([^;]+);", command).group(1)
            panes = re.findall(r"%\d+", listed)
            if "%1" in panes:
                raise RuntimeError("ssh hiccup")
            lines = "".join("\x1f%s busy yes\n" % pane for pane in panes)
            return subprocess.CompletedProcess([], 0, lines.encode(), b"")

        ids = ["%%%d" % i for i in range(1, 18)]
        with mock.patch.object(runner, "run", side_effect=fake_run):
            states, decisions = runner.verdicts_many(ids)
        self.assertEqual(len(states), 12)
        self.assertNotIn("%1", states)
        self.assertEqual(states["%17"], "busy")
        self.assertTrue(all(decisions[pane] for pane in states))

    def test_status_many_still_strips_the_decision_token(self):
        """status_many keeps its old contract: 3-token lines parse to statuses
        only, the decision token is ignored (callers that want it use
        verdicts_many)."""
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)

        def fake_run(command, **kwargs):
            return subprocess.CompletedProcess([], 0, b"\x1f%8 idle no\n\x1f%9 busy yes\n", b"")

        with mock.patch.object(runner, "run", side_effect=fake_run):
            states = runner.status_many(["%8", "%9"])
        self.assertEqual(states, {"%8": "idle", "%9": "busy"})

    def test_the_remote_attach_records_and_restores_the_window_size(self):
        """A phone-sized attach must not leave the oracle window at 47 columns."""
        host = dict(FAKE_SSH_HOST)
        with mock.patch("subprocess.Popen") as popen, \
                mock.patch.object(remote_hosts.SSHRunner, "tmux_binary", return_value="/usr/bin/tmux"), \
                mock.patch("os.openpty", return_value=(9, 10)), \
                mock.patch("os.close"), \
                mock.patch.object(remote_hosts.RemoteTerminalSession, "_set_size"):
            session = remote_hosts.RemoteTerminalSession(host, "%80", 80, 24)
            remote = popen.call_args[0][0][-1]
        self.assertIn("/tmp/.tmuxweb-geom-80", remote)                    # remembered across the attach
        self.assertIn('printf', remote)
        self.assertIn("resize-window", remote)
        self.assertIn('set-option -w -t "$S" window-size', remote)

        with mock.patch("subprocess.run") as run, \
                mock.patch.object(remote_hosts.SSHRunner, "tmux_binary", return_value="/usr/bin/tmux"):
            session.restore_geometry()
            command = run.call_args[0][0][-1]
        self.assertIn("list-clients", command)                            # only when nobody is watching
        self.assertIn("resize-window", command)
        self.assertIn("rm -f", command)

    def test_capture_many_batches_panes_into_one_call(self):
        """The status sweep must not spend one ssh round trip per pane."""
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)
        seen = {}

        class Result:
            returncode = 0
            stderr = b""
            stdout = ("\x1e%1\n❯ \n\x1e%2\n\x1b[31mesc to interrupt\x1b[0m\n").encode()

        def run(command, **kwargs):
            seen["command"] = command
            return Result()

        runner.run = run
        texts = runner.capture_many(["%1", "%2", "not-a-pane"], 40)
        self.assertEqual(sorted(texts), ["%1", "%2"])
        self.assertIn("❯", texts["%1"])
        self.assertNotIn("\x1b[", texts["%2"])          # ansi stripped locally
        self.assertIn("esc to interrupt", texts["%2"])
        self.assertEqual(texts["%1"].strip(), "❯")
        self.assertIn("for pane in", seen["command"])
        self.assertIn("capture-pane", seen["command"])
        self.assertEqual(relay_status(texts["%1"]), "idle")
        self.assertEqual(relay_status(texts["%2"]), "busy")

    def test_a_slow_host_keeps_its_transcript_parse_longer(self):
        remote_hosts._TRANSCRIPT_TTL.pop("slowhost", None)
        self.assertEqual(remote_hosts.transcript_ttl("slowhost"), remote_hosts.TRANSCRIPT_CACHE_TTL)
        remote_hosts.note_transcript_latency("slowhost", 4.6)
        self.assertEqual(remote_hosts.transcript_ttl("slowhost"), 4.6)
        remote_hosts.note_transcript_latency("slowhost", 0.1)   # never below the floor
        self.assertEqual(remote_hosts.transcript_ttl("slowhost"), remote_hosts.TRANSCRIPT_CACHE_TTL)
        remote_hosts.note_transcript_latency("slowhost", 60)    # and never unbounded
        self.assertEqual(remote_hosts.transcript_ttl("slowhost"), 10.0)
        remote_hosts._TRANSCRIPT_TTL.pop("slowhost", None)

    def test_the_transcript_window_adapts_to_the_link(self):
        """No knob: a slow pull halves the tail, a fast one grows it back."""
        host = dict(FAKE_SSH_HOST, id="adaptive")
        remote_hosts._PAYLOAD_WINDOW.pop("adaptive", None)
        self.assertEqual(remote_hosts.payload_window(host), remote_hosts.PAYLOAD_WINDOW_DEFAULT)
        remote_hosts.note_pull_duration(host, 12.0)
        self.assertEqual(remote_hosts.payload_window(host), remote_hosts.PAYLOAD_WINDOW_DEFAULT // 2)
        for _ in range(10):
            remote_hosts.note_pull_duration(host, 30.0)
        self.assertEqual(remote_hosts.payload_window(host), remote_hosts.PAYLOAD_WINDOW_MIN)
        self.assertGreaterEqual(remote_hosts.PAYLOAD_WINDOW_MIN, 1024 * 1024)  # keep enough tail for history
        for _ in range(8):
            remote_hosts.note_pull_duration(host, 0.4)
        self.assertEqual(remote_hosts.payload_window(host), remote_hosts.PAYLOAD_WINDOW_MAX)
        # a middling pull keeps whatever was learned
        before = remote_hosts.payload_window(host)
        remote_hosts.note_pull_duration(host, 5.0)
        self.assertEqual(remote_hosts.payload_window(host), before)
        runner = SSHRunner(host)
        argv, _environment = runner.command("true")
        self.assertIn(f"export TMUXWEB_PAYLOAD_BYTES={before};", argv[-1])
        remote_hosts._PAYLOAD_WINDOW.pop("adaptive", None)

    def test_a_stalled_transcript_blames_the_link(self):
        """A hung ssh must surface as 'slow network', not as a broken transcript."""
        host = dict(FAKE_SSH_HOST)
        clear_tmux_cache(host)
        runner = SSHRunner(host)

        def stall(*args, **kwargs):
            raise RuntimeError("remote command timed out after 30s")

        runner.run = stall
        with self.assertRaises(RuntimeError) as caught:
            runner.transcript("%10", 20)
        self.assertIn("网络", str(caught.exception))
        self.assertLessEqual(runner.transcript_timeout, 600)

    def test_a_stalled_transcript_shrinks_the_window(self):
        """反复超时的主机不能永远保持 4MB 窗口：超时也要记一次慢，窗口减半、
        缓存 TTL 拉长，下次重试拉得更少、问得更稀；再超时继续减半直到 1MB 下限。"""
        host = dict(FAKE_SSH_HOST)
        clear_tmux_cache(host)
        remote_hosts._PAYLOAD_WINDOW.pop("probe", None)
        remote_hosts._TRANSCRIPT_TTL.pop("probe", None)
        runner = SSHRunner(host)

        def stall(*args, **kwargs):
            raise RuntimeError("remote command timed out after 30s")

        runner.run = stall
        with self.assertRaises(RuntimeError):
            runner.transcript("%10", 20)
        self.assertEqual(remote_hosts.payload_window(host),
                         remote_hosts.PAYLOAD_WINDOW_DEFAULT // 2)
        self.assertEqual(remote_hosts.transcript_ttl("probe"), 10.0)
        with self.assertRaises(RuntimeError):
            runner.transcript("%10", 20)
        self.assertEqual(remote_hosts.payload_window(host), remote_hosts.PAYLOAD_WINDOW_MIN)

    def test_the_transcript_timeout_is_configurable(self):
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)
        with patch.dict(os.environ, {"TMUX_WEB_TRANSCRIPT_TIMEOUT": "12"}):
            self.assertEqual(runner.transcript_timeout, 12)
        with patch.dict(os.environ, {"TMUX_WEB_TRANSCRIPT_TIMEOUT": "0"}):
            self.assertGreaterEqual(runner.transcript_timeout, 5)   # never spin instantly

    def test_probe_is_empty_when_tmux_is_missing(self):
        with tempfile.TemporaryDirectory() as home:
            completed = subprocess.run(
                ["/bin/sh", "-c", remote_hosts.TMUX_PROBE_SCRIPT], capture_output=True, text=True,
                env={"HOME": home, "PATH": str(Path(home, "empty"))},
            )
        self.assertEqual(completed.stdout.strip(), "")

    def test_a_host_without_tmux_gets_an_actionable_error(self):
        host = dict(FAKE_SSH_HOST)
        clear_tmux_cache(host)
        runner = SSHRunner(host)

        class Result:
            returncode = 0
            stdout = b""
            stderr = b""

        runner.run = lambda command, **kwargs: Result()
        with self.assertRaises(RuntimeError) as caught:
            runner.tmux_binary()
        message = str(caught.exception)
        self.assertIn("brew install tmux", message)
        self.assertIn("/opt/homebrew/bin", message)

    def test_probe_knows_common_mac_prefixes(self):
        for path in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/opt/local/bin/tmux"):
            self.assertIn(path, remote_hosts.TMUX_PROBE_SCRIPT)

    def test_tmux_path_can_be_forced_through_the_environment(self):
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)
        with mock.patch.dict("os.environ", {"TMUX_WEB_TMUX_PATH": "/custom/bin/tmux"}):
            self.assertEqual(runner.tmux_binary(), "/custom/bin/tmux")

    def test_an_unpinned_host_is_accepted_once_and_then_remembered(self):
        host = dict(FAKE_SSH_HOST, host_key="")
        runner = SSHRunner(host)
        self.assertFalse(runner.host_key_pinned())
        command, _ = runner.command("true", host_key_pinned=False)
        self.assertIn("StrictHostKeyChecking=accept-new", " ".join(command))
        pinned_command, _ = runner.command("true", host_key_pinned=True)
        self.assertIn("StrictHostKeyChecking=yes", " ".join(pinned_command))

        captured = []
        runner.on_host_key = captured.append
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "known_hosts")
            path.write_text("10.0.0.9 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAbc\n")
            runner._remember_host_key(path)
        self.assertEqual(captured, ["10.0.0.9 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAbc"])

    def test_remote_commands_export_the_resolved_binary(self):
        host = dict(FAKE_SSH_HOST)
        runner = SSHRunner(host)
        command, _ = runner.command("true", tmux_bin="/opt/homebrew/bin/tmux")
        self.assertIn("export TMUX_BIN=/opt/homebrew/bin/tmux;", command[-1])
        plain, _ = runner.command("true")
        self.assertNotIn("TMUX_BIN=", plain[-1])

        runner.tmux_binary = lambda: "/opt/homebrew/bin/tmux"
        seen = {}
        original = runner.command

        def capture(remote_command, **kwargs):
            seen.update(kwargs)
            return original(remote_command, **kwargs)

        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"ok", stderr=b"")
        runner.command = capture
        with mock.patch("remote_hosts.subprocess.run", return_value=completed):
            runner.run("printf done", timeout=1)
        self.assertEqual(seen.get("tmux_bin"), "/opt/homebrew/bin/tmux")

    def test_remote_download_reports_a_missing_file(self):
        runner = self.make_runner()

        class Result:
            def __init__(self):
                self.stdout = b""
                self.stderr = "no such file: /srv/work/gone.md".encode()
                self.returncode = 44

        runner.run = lambda command, **kwargs: Result()
        with self.assertRaisesRegex(RuntimeError, "no such file"):
            runner.download_file("/srv/work/gone.md", 1024)

    def test_remote_download_probes_then_quotes_odd_paths(self):
        runner = self.make_runner()
        seen = []

        class Result:
            def __init__(self):
                self.stdout, self.stderr, self.returncode = b"data", b"", 0

        runner.run = lambda command, **kwargs: (seen.append(command), Result())[1]
        self.assertEqual(runner.download_file("/srv/work/ITER5H_结论.md", 16), b"data")
        self.assertIn("[ ! -f ", seen[-1])
        self.assertIn("ITER5H_结论.md", seen[-1])
        self.assertIn("head -c 17", seen[-1])

    def test_remote_upload_streams_bytes_and_creates_parent(self):
        runner = self.make_runner()
        captured = {}

        class Result:
            stdout = b""
            stderr = b""
            returncode = 0

        def fake_run(command, **kwargs):
            captured["command"] = command
            captured["input"] = kwargs.get("input_bytes")
            return Result()

        runner.run = fake_run
        runner.upload_file("/srv/work/sub/file.bin", b"\x00binary\xff")
        self.assertIn("mkdir -p", captured["command"])
        self.assertIn("cat >", captured["command"])
        self.assertEqual(captured["input"], b"\x00binary\xff")

    def transcript_runner(self, header_extra: str, payload_text: str):
        """Fake runner that serves a transcript response and counts SSH calls."""
        calls = []

        class Result:
            def __init__(self, stdout=b"", returncode=0):
                self.stdout, self.stderr, self.returncode = stdout, b"", returncode

        body = ("TMUXWEB_PROVIDER<::>claude\nTMUXWEB_SESSION<::>sess-1\n"
                "TMUXWEB_FORMAT<::>jsonl\n" + header_extra + "TMUXWEB_PAYLOAD\n" + payload_text).encode()

        def fake_run(command, **kwargs):
            calls.append(command)
            if command.startswith("stat "):
                return Result(b"1793000100 4096\n")
            return Result(body)

        runner = self.make_runner()
        runner.run = fake_run
        return runner, calls

    def test_transcript_carries_the_file_mtime(self):
        payload = json.dumps({"type": "user", "uuid": "u1",
                              "message": {"content": [{"type": "text", "text": "hi"}]}}) + "\n"
        runner, _calls = self.transcript_runner(
            "TMUXWEB_PRIMARY<::>/srv/work/sess-1.jsonl\nTMUXWEB_STAMP<::>1793000100 4096\n", payload)
        data = runner.transcript("%9", 20)
        self.assertEqual(data["mtime"], 1793000100.0)
        self.assertEqual([item["text"] for item in data["messages"]], ["hi"])

    def test_repeated_polls_hit_the_cache_then_a_single_stat(self):
        payload = json.dumps({"type": "user", "uuid": "u1",
                              "message": {"content": [{"type": "text", "text": "hi"}]}}) + "\n"
        runner, calls = self.transcript_runner(
            "TMUXWEB_PRIMARY<::>/srv/work/sess-1.jsonl\nTMUXWEB_STAMP<::>1793000100 4096\n", payload)
        first = runner.transcript("%9", 20)
        self.assertEqual(len(calls), 1)
        second = runner.transcript("%9", 20)          # inside the TTL: no SSH at all
        self.assertEqual(len(calls), 1)
        self.assertEqual(first["messages"], second["messages"])
        key = next(iter(TRANSCRIPT_CACHE))
        TRANSCRIPT_CACHE[key]["at"] = 0                # expire the entry
        third = runner.transcript("%9", 20)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[-1].startswith("stat "))
        self.assertEqual(third["messages"], first["messages"])

    def test_changed_stamp_triggers_a_refetch(self):
        payload = json.dumps({"type": "user", "uuid": "u1",
                              "message": {"content": [{"type": "text", "text": "hi"}]}}) + "\n"
        runner, calls = self.transcript_runner(
            "TMUXWEB_PRIMARY<::>/srv/work/sess-1.jsonl\nTMUXWEB_STAMP<::>1793000100 4096\n", payload)
        runner.transcript("%9", 20)
        key = next(iter(TRANSCRIPT_CACHE))
        TRANSCRIPT_CACHE[key]["at"] = 0

        class Result:
            def __init__(self, stdout=b"", returncode=0):
                self.stdout, self.stderr, self.returncode = stdout, b"", returncode

        def fake_run(command, **kwargs):
            calls.append(command)
            if command.startswith("stat "):
                return Result(b"1793000200 8192\n")  # the file grew
            return Result(("TMUXWEB_PROVIDER<::>claude\nTMUXWEB_SESSION<::>sess-1\n"
                           "TMUXWEB_FORMAT<::>jsonl\nTMUXWEB_PRIMARY<::>/srv/work/sess-1.jsonl\n"
                           "TMUXWEB_STAMP<::>1793000200 8192\nTMUXWEB_PAYLOAD\n" + payload).encode())

        runner.run = fake_run
        data = runner.transcript("%9", 20)
        self.assertEqual(len(calls), 3)  # stat + full fetch
        self.assertTrue(calls[-1].startswith("sh -c"))
        self.assertEqual(data["mtime"], 1793000200.0)

    def test_hermes_rows_also_probe_the_write_ahead_log(self):
        rows = json.dumps([{"id": 2, "role": "assistant", "content": "回答", "timestamp": "t"}])
        runner = self.make_runner()

        class Result:
            def __init__(self, stdout=b"", returncode=0):
                self.stdout, self.stderr, self.returncode = stdout, b"", returncode

        body = ("TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s1\nTMUXWEB_FORMAT<::>hermes-rows\n"
                "TMUXWEB_PRIMARY<::>/home/u/.hermes/state.db\n"
                "TMUXWEB_STAMP<::>1793000100 4096\nTMUXWEB_PAYLOAD\n" + rows).encode()
        probed = []

        def fake_run(command, **kwargs):
            probed.append(command)
            return Result(b"1793000100 4096\n" if command.startswith("stat ") else body)

        runner.run = fake_run
        runner.transcript("%9", 20)
        key = next(iter(TRANSCRIPT_CACHE))
        self.assertEqual(TRANSCRIPT_CACHE[key]["probe"],
                         ["/home/u/.hermes/state.db", "/home/u/.hermes/state.db-wal"])
        TRANSCRIPT_CACHE[key]["at"] = 0
        runner.transcript("%9", 20)
        self.assertIn("state.db-wal", probed[-1])

    @staticmethod
    def _rows_body(rows: str, stamp: str = "1793000100 4096") -> bytes:
        return ("TMUXWEB_PROVIDER<::>hermes\nTMUXWEB_SESSION<::>s1\nTMUXWEB_FORMAT<::>hermes-rows\n"
                "TMUXWEB_PRIMARY<::>/home/u/.hermes/state.db\n"
                f"TMUXWEB_STAMP<::>{stamp}\nTMUXWEB_PAYLOAD\n" + rows).encode()

    def _hermes_rows_runner(self, bodies, tail_body=b""):
        """Fake runner serving hermes-rows discovery bodies in order.

        stat probes always report a changed stamp, so each poll past the TTL
        refetches instead of serving the cache. The tail script, if invoked,
        answers with ``tail_body``.
        """
        calls = []
        state = {"discoveries": 0}

        class Result:
            def __init__(self, stdout=b"", returncode=0):
                self.stdout, self.stderr, self.returncode = stdout, b"", returncode

        def fake_run(command, **kwargs):
            calls.append(command)
            if command.startswith("stat "):
                return Result(b"1793000200 8192\n")
            if "tail -c +" in command:
                return Result(tail_body)
            index = min(state["discoveries"], len(bodies) - 1)
            state["discoveries"] += 1
            return Result(bodies[index])

        runner = self.make_runner()
        runner.run = fake_run
        return runner, calls

    def test_hermes_older_page_isolated_from_live_tail(self):
        def body(ids):
            return self._rows_body(json.dumps([
                dict(id=i, role="user", content=str(i), timestamp=i) for i in ids
            ]))
        runner, calls = self._hermes_rows_runner([body([9,8,7]), body([5,4,3])])
        self.assertEqual(runner.transcript("%9", 2)["messages"][-1]["text"], "9")
        old = runner.transcript("%9", 2, pane={"_history_id":5})
        self.assertEqual([m["text"] for m in old["messages"]], ["4","5"])
        self.assertTrue(calls[-1].endswith(" 2 5"))
        self.assertEqual(runner.transcript("%9", 2)["messages"][-1]["text"], "9")
        self.assertEqual(len(calls), 2)

    def test_hermes_rows_never_tails_the_database(self):
        """#57：跟读把 state.db 的二进制页追加进 JSON 缓冲，下一轮解析必坏。
        rows 的 primary 是库不是文本文件，所以永远不走跟读，只重发现。"""
        first_rows = json.dumps([
            {"id": 2, "role": "assistant", "content": "回答一", "timestamp": "t"},
            {"id": 1, "role": "user", "content": "问题一", "timestamp": "t"},
        ])
        second_rows = json.dumps([
            {"id": 3, "role": "assistant", "content": "回答二", "timestamp": "t"},
            {"id": 2, "role": "assistant", "content": "回答一", "timestamp": "t"},
            {"id": 1, "role": "user", "content": "问题一", "timestamp": "t"},
        ])
        tail = (b"TMUXWEB_MODE<::>append\nTMUXWEB_STAMP<::>1793000200 8192\n"
                b"TMUXWEB_PAYLOAD\n" + b"\x00\x01SQLite format 3\x00binary\xff\n")
        runner, calls = self._hermes_rows_runner(
            [self._rows_body(first_rows), self._rows_body(second_rows)], tail_body=tail)
        first = runner.transcript("%9", 20)
        self.assertEqual([item["text"] for item in first["messages"]], ["问题一", "回答一"])
        key = next(iter(TRANSCRIPT_CACHE))
        TRANSCRIPT_CACHE[key]["at"] = 0  # expire the entry: next poll must refetch
        second = runner.transcript("%9", 20)
        self.assertEqual([item["text"] for item in second["messages"]],
                         ["问题一", "回答一", "回答二"])
        self.assertFalse(any("tail -c +" in command for command in calls),
                         "the follow path must never tail a database primary")

    def test_hermes_rows_bad_payload_serves_the_last_good_parse_while_fresh(self):
        """取坏的包（传输截断）不该直接清空对话挂粉条：上一次取好的还新鲜就先顶着。"""
        good_rows = json.dumps([
            {"id": 2, "role": "assistant", "content": "回答一", "timestamp": "t"},
            {"id": 1, "role": "user", "content": "问题一", "timestamp": "t"},
        ])
        runner, _calls = self._hermes_rows_runner(
            [self._rows_body(good_rows), self._rows_body(good_rows[:30])])
        first = runner.transcript("%9", 20)
        self.assertEqual([item["text"] for item in first["messages"]], ["问题一", "回答一"])
        key = next(iter(TRANSCRIPT_CACHE))
        # TTL 已过（要走到重新发现），但上一次成功还在 60 秒回退窗口里
        TRANSCRIPT_CACHE[key]["at"] = time.monotonic() - 30
        second = runner.transcript("%9", 20)
        self.assertEqual([item["text"] for item in second["messages"]],
                         [item["text"] for item in first["messages"]])

    def test_hermes_rows_bad_payload_still_errors_once_the_last_good_parse_ages_out(self):
        """持久失败不能一直藏着：上一次成功超过 60 秒，报错必须浮出来。"""
        good_rows = json.dumps([
            {"id": 2, "role": "assistant", "content": "回答一", "timestamp": "t"},
            {"id": 1, "role": "user", "content": "问题一", "timestamp": "t"},
        ])
        runner, _calls = self._hermes_rows_runner(
            [self._rows_body(good_rows), self._rows_body(good_rows[:30])])
        runner.transcript("%9", 20)
        key = next(iter(TRANSCRIPT_CACHE))
        TRANSCRIPT_CACHE[key]["at"] = time.monotonic() - 3600
        with self.assertRaises(transcript_reader.TranscriptError):
            runner.transcript("%9", 20)

    def test_invalid_pane_refs_are_rejected(self):
        for value in ["host~bad", "../%4", "host/name~%4", "host~%x"]:
            with self.assertRaises(ValueError):
                split_pane_ref(value)

    def test_password_is_not_present_in_ssh_arguments_or_environment(self):
        runner = SSHRunner({
            "hostname": "example.test", "port": 2222, "username": "alice",
            "auth_type": "password", "credential": "top-secret",
            "host_key": "example.test ssh-ed25519 AAAA", "id": "0123456789abcdef",
        })
        command, environment = runner.command("tmux list-panes")
        self.assertNotIn("top-secret", " ".join(command))
        self.assertNotIn("top-secret", " ".join(environment.values()))
        self.assertEqual(environment["SSH_ASKPASS_REQUIRE"], "force")

    def test_public_key_is_rejected_as_private_key(self):
        with self.assertRaisesRegex(ValueError, "public key"):
            validate_private_key_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest user@example")


class RemoteNewWindowShellTests(unittest.TestCase):
    """macOS 节点的登录 shell 是 zsh：裸写的 ``=name`` 会被当成命令查找。"""

    def window(self, session):
        runner = SSHRunner(dict(FAKE_SSH_HOST))
        sent = []

        sha, bundle = remote_hosts.sleep_bundle.archive()

        def run(command, **kwargs):
            sent.append(command)
            if len(sent) == 1:
                self.assertEqual(kwargs["input_bytes"], bundle)
                self.assertIn(sha, command)
                return subprocess.CompletedProcess([], 0, f"/tmp/test/{sha}.pyz\n".encode(), b"")
            return subprocess.CompletedProcess([], 0, b"%7\n", b"")
        with patch.object(runner, "run", side_effect=run):
            created = runner.create_session("hermes", "", ["/opt/bin/hermes"], in_session=session)
        self.assertEqual(len(sent), 2)
        self.assertIn(f"/tmp/test/{sha}.pyz own {runner.host['id']} hermes", sent[1])
        return created, sent[1]

    def test_the_session_target_reaches_tmux_from_zsh(self):
        for session in ("tofel", "my work", "it's"):
            created, command = self.window(session)
            self.assertEqual((created["session"], created["pane_id"]), (session, "%7"))
            for shell in ("zsh", "sh"):
                if not __import__("shutil").which(shell):
                    continue
                done = subprocess.run([shell, "-c", command], capture_output=True, text=True,
                                      env={**os.environ, "TMUX_BIN": "echo"})
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(f"-t ={session}: -n hermes", done.stdout)


class HomeDirectoryWordTests(unittest.TestCase):
    """Host-row + prefills "$HOME/workspace": the remote shell must
    expand its own home, never create a literal $HOME/~ directory."""

    def test_home_prefixes_expand_on_the_remote(self):
        word = remote_hosts.home_directory_word
        self.assertEqual(word("$HOME/workspace"), '"$HOME"\'/workspace\'')
        self.assertEqual(word("${HOME}/workspace"), '"$HOME"\'/workspace\'')
        self.assertEqual(word("~/workspace"), '"$HOME"\'/workspace\'')
        self.assertEqual(word("$HOME"), '"$HOME"')
        self.assertEqual(word("~"), '"$HOME"')
        # Only a leading home prefix expands; the rest stays quoted.
        self.assertEqual(word("$HOME/my proj"), '"$HOME"\'/my proj\'')
        self.assertEqual(word("$HOME/a'b"), "\"$HOME\"'/a'\\''b'")
        self.assertEqual(word("/srv/$HOME"), "'/srv/$HOME'")
        self.assertEqual(word("$HOMEBREW/x"), "'$HOMEBREW/x'")

    def test_create_session_command_uses_the_expanding_word(self):
        runner = SSHRunner(dict(FAKE_SSH_HOST))
        sent = []

        def run(command, **kwargs):
            sent.append(command)
            return subprocess.CompletedProcess(
                [], 0, b"TMUXWEB_DIR_EXISTED\n", b"")
        with patch.object(runner, "run", side_effect=run):
            runner.create_session("dev", "$HOME/workspace")
        self.assertIn('mkdir -p "$HOME"\'/workspace\'', sent[0])
        self.assertIn('-c "$HOME"\'/workspace\'', sent[0])
        self.assertNotIn("'$HOME/workspace'", sent[0])


class SSHRunnerPingTests(unittest.TestCase):
    """ping() is the console's online/offline handshake: one cheap check."""

    class _Completed:
        def __init__(self, returncode=0, stdout=b"", stderr=b""):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    class Runner(remote_hosts.SSHRunner):
        def __init__(self, returncode=0, stderr=b"", jump=None):
            host = {"id": "test", "hostname": "example.test", "port": 2222}
            if jump:
                host["jump_chain"] = [jump]
            super().__init__(host)
            self.calls = []
            self.returncode = returncode
            self.stderr = stderr

        def run(self, command, *, input_bytes=None, timeout=15, resolve_tmux=True):
            self.calls.append((command, timeout, resolve_tmux))
            return SSHRunnerPingTests._Completed(self.returncode, b"", self.stderr)

    def test_ping_is_a_tcp_connect_with_no_ssh_and_no_tmux(self):
        runner = self.Runner()
        seen = []

        def fake_connect(address, timeout=None):
            seen.append((address, timeout))
            return mock.MagicMock()

        with mock.patch("remote_hosts.socket.create_connection", fake_connect):
            self.assertIsNone(runner.ping(timeout=2.5))
        # A cold `ssh true` costs seconds (17s on one of our links); a socket
        # to the ssh port answers in milliseconds and needs no credentials.
        self.assertEqual(seen, [(("example.test", 2222), 2.5)])
        self.assertEqual(runner.calls, [])

    def test_ping_raises_when_the_port_refuses(self):
        def refuse(address, timeout=None):
            raise ConnectionRefusedError(111, "Connection refused")

        with mock.patch("remote_hosts.socket.create_connection", refuse):
            with self.assertRaises(RuntimeError) as caught:
                self.Runner().ping()
        self.assertIn("example.test:2222", str(caught.exception))

    def test_a_jump_host_still_pings_over_ssh(self):
        # The far end is not reachable directly, so the socket proves nothing:
        # this is the one case that pays for `true` over SSH.
        runner = self.Runner(jump={"id": "hop", "hostname": "hop.test", "port": 22})
        with mock.patch("remote_hosts.socket.create_connection") as connect:
            self.assertIsNone(runner.ping(timeout=3))
        connect.assert_not_called()
        self.assertEqual(runner.calls, [("true", 3, False)])

    def test_a_failed_ssh_ping_carries_the_reason(self):
        runner = self.Runner(returncode=255, stderr=b"ssh: connect to host: refused",
                             jump={"id": "hop", "hostname": "hop.test", "port": 22})
        with self.assertRaises(RuntimeError) as caught:
            runner.ping()
        self.assertIn("refused", str(caught.exception))


class SSHRunnerSendTests(unittest.TestCase):
    """Remote send() resends Enter until the text leaves the prompt, and says so when it cannot."""

    class _Completed:
        def __init__(self, returncode=0, stdout=b"", stderr=b""):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    class Runner(remote_hosts.SSHRunner):
        def __init__(self, screens):
            super().__init__({"id": "test", "host": "example.test", "port": 22})
            self.screens = list(screens)
            self.runs = []

        def run(self, command, *, input_bytes=None, timeout=15, resolve_tmux=True):
            self.runs.append(command)
            if "capture-pane" in command:
                text = self.screens.pop(0) if self.screens else ""
                return SSHRunnerSendTests._Completed(0, text.encode(), b"")
            return SSHRunnerSendTests._Completed(0, b"", b"")

    def presses(self, runner):
        return [command for command in runner.runs if "C-m" in command]

    def captures(self, runner):
        return [command for command in runner.runs if "capture-pane" in command]

    def run_send(self, runner, text="hello world"):
        with patch("remote_hosts.time.sleep"):
            return runner.send("%9", text, True)

    def test_sends_once_when_the_paste_shows_up_and_submits(self):
        runner = self.Runner(["❯ hello world\n", ""])
        self.assertTrue(self.run_send(runner))
        self.assertEqual(len(self.presses(runner)), 1)
        first_capture = next(i for i, command in enumerate(runner.runs) if "capture-pane" in command)
        first_enter = next(i for i, command in enumerate(runner.runs) if "C-m" in command)
        self.assertLess(first_capture, first_enter, "first Enter only fires after a capture saw the paste")

    def test_submitted_message_left_in_the_transcript_is_not_still_in_the_prompt(self):
        runner = self.Runner(["❯ hello world\n", "hello world\nx\n─\n❯ \n",
                              "hello world\nx\n─\n❯ \n"])
        self.assertTrue(self.run_send(runner))
        self.assertEqual(len(self.presses(runner)), 1)

    def test_presses_again_when_the_first_enter_is_swallowed(self):
        runner = self.Runner(["❯ hello world\n", "❯ hello world\n", ""])
        self.assertTrue(self.run_send(runner))
        self.assertEqual(len(self.presses(runner)), 2)

    def test_returns_false_and_warns_after_five_unanswered_enters(self):
        runner = self.Runner(["❯ hello world\n"] + ["❯ hello world\n"] * 30)
        with self.assertLogs("tmuxweb.remote", level="WARNING") as logs:
            self.assertFalse(self.run_send(runner))
        self.assertEqual(len(self.presses(runner)), 5)
        self.assertTrue(any("not submitted" in line and "%9" in line for line in logs.output))

    def test_no_enter_and_true_when_submit_is_false(self):
        runner = self.Runner([])
        with patch("remote_hosts.time.sleep"):
            self.assertTrue(runner.send("%9", "hello world", False))
        self.assertEqual(self.presses(runner), [])

    def test_accepts_source_and_client_id_like_local_transport(self):
        # Regression: send_input passes source/client_id to every transport;
        # SSHRunner rejected them, so remote panes 500'd while terminal worked.
        runner = self.Runner(["❯ hello world\n", ""])
        with patch("remote_hosts.time.sleep"):
            self.assertTrue(runner.send("%9", "hello world", True,
                                        source="ios", client_id="c-1"))


class SSHRunnerFingerprintWindowTests(unittest.TestCase):
    """Same multi-line prompt window case as FingerprintWindowTests, remote side.

    The remote check lives inline in send() (via _capture_bottom), so the
    region rule is asserted on _capture_bottom directly as well as end to end
    through send().
    """

    TEXT = (
        "vendor 問題 , 简单说是整个8533数模混合时钟通路一路缩小duty "
        "cycle直到最后不work。修的方式也是整个通路上找合适的多个PMOS和NMOS，"
        "用analog方式删一点finger，每个MOS修一点点来调整duty。累计达到效果。\n\n"
        "所以問題處在 duty cycle 到後面快被擠占沒了, "
        "需要我們基於這個信息 做正向的行爲模型建模 驗證 以及 walkaround 問題 , 目標是 7500 跑穩定"
    )

    SCREEN = (
        "● Compacted while idle, before the prompt cache expired\n"
        "● +4 more tasks completed\n"
        "────────────────────────────────────────────────────────────────────\n"
        "❯ vendor 問題 ,  简单说是整个8533数模混合时钟通路一路缩小duty\n"
        "  cycle直到最后不work。修的方式也是整个通路上找合适的多个PMOS和NMO\n"
        "  S，用analog方式删一点finger，每个MOS修一点点来调整duty。累计达到\n"
        "  效果。\n"
        "\n"
        "  所以問題處在 duty cycle  到後面快被擠占沒了,\n"
        "  需要我們基於這個信息 做正向的行爲模型建模  驗證 以及 walkaround\n"
        "  問題 , 目標是 7500 跑穩定\n"
        "────────────────────────────────────────────────────────────────────\n"
        "  ⏵⏵ auto mode on · 3 shells · ⧉ 6\n"
    )

    class Runner(remote_hosts.SSHRunner):
        def __init__(self, screens):
            super().__init__({"id": "test", "host": "example.test", "port": 22})
            self.screens = list(screens)
            self.runs = []

        def run(self, command, *, input_bytes=None, timeout=15, resolve_tmux=True):
            self.runs.append(command)
            if "capture-pane" in command:
                text = self.screens.pop(0) if self.screens else ""
                return SSHRunnerSendTests._Completed(0, text.encode(), b"")
            return SSHRunnerSendTests._Completed(0, b"", b"")

    def presses(self, runner):
        return [command for command in runner.runs if "C-m" in command]

    def run_send(self, runner, text):
        with patch("remote_hosts.time.sleep"):
            return runner.send("%9", text, True)

    @staticmethod
    def fingerprint(text):
        return " ".join((text or "").split())[-40:]

    def test_capture_bottom_sees_the_multiline_prompt_tail(self):
        runner = self.Runner([self.SCREEN])
        region = runner._capture_bottom("${TMUX_BIN:-tmux}", "%9", lines=3)
        self.assertIn(self.fingerprint(self.TEXT), region)

    def test_send_presses_five_times_and_warns_when_the_multiline_prompt_never_leaves(self):
        runner = self.Runner([self.SCREEN] * 8)
        with self.assertLogs("tmuxweb.remote", level="WARNING") as logs:
            self.assertFalse(self.run_send(runner, self.TEXT))
        self.assertEqual(len(self.presses(runner)), 5)
        self.assertTrue(any("not submitted" in line and "%9" in line for line in logs.output))

    def test_mid_word_wrap_does_not_hide_the_fingerprint(self):
        # Same wrap as the local case: "walkaround" split as "walkar" / "ound".
        screen = self.SCREEN.replace("驗證 以及 walkaround\n  問題",
                                     "驗證 以及 walkar\n  ound 問題")
        runner = self.Runner([screen])
        region = runner._capture_bottom("${TMUX_BIN:-tmux}", "%9", lines=3)
        fingerprint = self.fingerprint(self.TEXT)
        self.assertIn("".join(fingerprint.split()), "".join(region.split()))


class SSHRunnerFingerprintInPromptTests(unittest.TestCase):
    """fingerprint_in_prompt for the background loop, remote side.

    A failed capture used to return "" here, so the final check in send()
    read "fingerprint not found" as submitted.  It now raises, and the
    callers that already catch (RuntimeError, OSError) turn that into a
    straight not-submitted instead of a false success.
    """

    class Runner(remote_hosts.SSHRunner):
        def __init__(self, screens, fail_capture_at=None):
            super().__init__({"id": "test", "host": "example.test", "port": 22})
            self.screens = list(screens)
            self.fail_capture_at = fail_capture_at
            self.captures = 0
            self.runs = []

        def run(self, command, *, input_bytes=None, timeout=15, resolve_tmux=True):
            self.runs.append(command)
            if "capture-pane" in command:
                self.captures += 1
                if self.fail_capture_at is not None and self.captures == self.fail_capture_at:
                    return SSHRunnerSendTests._Completed(1, b"", b"can't find pane: %9")
                text = self.screens.pop(0) if self.screens else ""
                return SSHRunnerSendTests._Completed(0, text.encode(), b"")
            return SSHRunnerSendTests._Completed(0, b"", b"")

    def test_fingerprint_in_the_prompt_region_is_found(self):
        runner = self.Runner(["top\n❯ hello world\n─\n❯ \n"])
        self.assertTrue(runner.fingerprint_in_prompt("%9", "hello world"))

    def test_fingerprint_only_in_the_transcript_is_not_found(self):
        runner = self.Runner(["❯ hello world\ntop\n─\n❯ \n"])
        self.assertFalse(runner.fingerprint_in_prompt("%9", "hello world"))

    def test_failed_capture_raises_instead_of_returning_empty(self):
        with self.assertRaises(RuntimeError):
            self.Runner([], fail_capture_at=1)._capture_bottom("${TMUX_BIN:-tmux}", "%9")
        with self.assertRaises(RuntimeError):
            self.Runner([], fail_capture_at=1).fingerprint_in_prompt("%9", "hello world")

    def test_send_reports_not_submitted_when_the_final_capture_fails(self):
        # A failing send burns 6 captures: wait 1 + press checks 4 + final 1.
        runner = self.Runner(["❯ hello world\n"] * 6, fail_capture_at=6)
        with patch("remote_hosts.time.sleep"):
            with self.assertLogs("tmuxweb.remote", level="WARNING") as logs:
                self.assertFalse(runner.send("%9", "hello world", True))
        self.assertEqual(len([command for command in runner.runs if "C-m" in command]), 5)
        self.assertTrue(any("not submitted" in line and "%9" in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()
