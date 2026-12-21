import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import threading
import tempfile
import time
import unittest
from unittest.mock import patch

from tests.test_federation import make_client
from tmuxweb import harness_maintenance as maintenance, pane_restart


class HostMaintenanceTests(unittest.TestCase):
    def test_hermes_refuses_open_tool_calls_even_in_an_old_quiet_database(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ,HERMES_HOME=home):
            with sqlite3.connect(Path(home)/"state.db") as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id, active, role, finish_reason, tool_calls, timestamp)")
                db.execute("INSERT INTO messages VALUES (1,'session-a',1,'assistant','stop',NULL,1)")
                db.commit()
                self.assertTrue(maintenance.hermes_finished("session-a"))
                db.execute("INSERT INTO messages VALUES (2,'session-a',1,'assistant','tool_calls','[]',1)")
                db.commit()
                self.assertFalse(maintenance.hermes_finished("session-a"))

    @unittest.skipUnless(shutil.which("tmux") and Path("/proc/self/stat").exists(), "requires Linux tmux")
    def test_managed_hermes_uses_its_tty_session_before_and_after_guarded_respawn(self):
        from tmux_web import TmuxBackend
        from unittest.mock import patch
        import shlex
        import sys
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp, HERMES_HOME=tmp+"/.hermes"):
            root = Path(tmp)
            hermes = root/".hermes"
            package = hermes/"hermes-agent/hermes_cli"
            package.mkdir(parents=True)
            (package/"__init__.py").touch()
            crumbs = hermes/"terminal-sessions"
            crumbs.mkdir()
            session = "local-" + "a"*64
            (package/"main.py").write_text(
                'import json, os, sys, time\nfrom pathlib import Path\ndef main():\n'
                '    tty = os.ttyname(0).strip("/").replace("/", "-")\n'
                '    session = sys.argv[2] if sys.argv[1:2]==["--resume"] else '+repr(session)+'\n'
                '    record = dict(cwd=os.getcwd(), session_id=session, ts=time.time())\n'
                '    (Path.home()/".hermes/terminal-sessions"/("tty-"+tty)).write_text(json.dumps(record))\n'
                '    time.sleep(60)\n')
            binary = root/".local/bin/hermes"
            binary.parent.mkdir(parents=True)
            code = ("import sys\nsys.path.insert(0,"+repr(str(package.parent))+")\n"
                    "from hermes_cli.main import main\nsys.exit(main())")
            binary.write_text("#!/bin/sh\nexec "+shlex.join([sys.executable,"-I","-c",code])+' "$@"\n')
            binary.chmod(0o700)
            with sqlite3.connect(hermes/"state.db") as db:
                db.execute("CREATE TABLE sessions(id PRIMARY KEY,cwd,parent_session_id)")
                db.executemany("INSERT INTO sessions VALUES (?,?,NULL)", [(session,tmp),("other-session",tmp)])
                db.execute("CREATE TABLE messages(id,session_id,role,finish_reason,tool_calls,timestamp,active,content)")
                db.execute("INSERT INTO messages VALUES(1,?,'assistant','stop',NULL,1,1,'Original reply')",(session,))
                db.execute("CREATE TABLE session_turn_leases(conversation_id,expires_at)")
            class Isolated(TmuxBackend):
                def _run(self,*args,**kwargs):
                    return subprocess.check_output(["tmux","-S",str(root/"socket"),"-f","/dev/null",*args],text=True)
            tx = Isolated()
            pane = tx._run("new-session","-d","-c",tmp,"-P","-F","#{pane_id}",str(binary),"-c","named fixture").strip()
            context = {"path":tmp,"provider":"hermes","command":"python3"}
            try:
                for _ in range(80):
                    if tx.restart_info(pane,context).get("hermes_transcript_id")==session:
                        break
                    time.sleep(.05)
                pid = tx.pane_pid(pane)
                with sqlite3.connect(hermes/"state.db") as db:
                    db.execute("INSERT INTO session_turn_leases VALUES(?,?)",(session,time.time()+30))
                with self.assertRaises(pane_restart.RestartResumeError):
                    pane_restart.restart_and_resume(tx,pane,context,"hermes")
                self.assertEqual(pid,tx.pane_pid(pane))
                with sqlite3.connect(hermes/"state.db") as db:
                    db.execute("DELETE FROM session_turn_leases")
                with patch("tmux_web.agent_catalog.probe_local", return_value=[{"name":"hermes","path":str(binary)}]):
                    result = pane_restart.restart_and_resume(tx,pane,context,"hermes",verify_timeout=6,verify_poll=.05)
                self.assertEqual(result["session_id"],session)
                self.assertTrue(result["verified"])
                self.assertNotEqual(pid,tx.pane_pid(pane))
                chat = tx.transcript(pane, pane=dict(context,pane_pid=tx.pane_pid(pane)))
                self.assertEqual(chat["session_id"], session)
                self.assertEqual(chat["messages"][-1]["text"], "Original reply")
            finally:
                tx._run("kill-server")

    def test_native_upgrade_verifies_the_binary_and_rejects_a_stale_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / ".local/share/claude/versions"
            directory.mkdir(parents=True)
            binary = directory / "fixture"
            binary.write_text('#!/bin/sh\nif [ "$1" = "--version" ]; then cat "$HOME/version"; '
                              'elif [ "$1" = update ]; then echo 2.2.0 > "$HOME/version"; else exit 2; fi\n')
            binary.chmod(0o700)
            (root/"version").write_text("2.1.0")
            with patch.dict(os.environ, HOME=tmp), patch.object(maintenance, "executable", return_value=str(binary)):
                self.assertTrue(maintenance.inspect("claude")["upgrade"])
                self.assertEqual(maintenance.perform("claude", "2.1.0"), {"previous":"2.1.0","current":"2.2.0"})
                with self.assertRaises(ValueError):
                    maintenance.perform("claude", "2.1.0")

    def test_native_kimi_upgrade_rechecks_version_and_uses_unattended_command(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp, PATH="/usr/bin:/bin"):
            binary = Path(tmp)/".kimi-code/bin/kimi"
            binary.parent.mkdir(parents=True)
            binary.write_text('#!/bin/sh\ncase "$*" in\n'
                              '  --version) cat "$HOME/version";;\n'
                              '  "upgrade --yes") echo 2.8.1 > "$HOME/version";;\n'
                              '  *) exit 2;;\nesac\n')
            binary.chmod(0o700)
            (Path(tmp)/"version").write_text("2.7.2")
            self.assertTrue(maintenance.inspect("kimi")["upgrade"])
            self.assertEqual(maintenance.perform("kimi", "2.7.2"), {"previous":"2.7.2","current":"2.8.1"})
            with self.assertRaisesRegex(ValueError, "版本发生变化"):
                maintenance.perform("kimi", "2.7.2")

    def test_kimi_probe_failure_can_recover_and_keeps_the_verified_version(self):
        with patch.object(maintenance, "executable", return_value="/fixture/kimi"), \
                patch.object(maintenance, "output", side_effect=[subprocess.TimeoutExpired("kimi", 15),
                    subprocess.CompletedProcess([], 0, "kimi 2.8.1"), subprocess.CompletedProcess([], 0, "2.8.1")]), \
                patch.object(maintenance, "updater", side_effect=[OSError(), ["kimi", "upgrade", "--yes"]]) as updater:
            first = maintenance.inspect("kimi")
            self.assertFalse(first["upgrade"])
            self.assertIn("超时", first["probe_error"])
            updater.assert_not_called()
            second = maintenance.inspect("kimi")
            self.assertEqual(second["version"], "2.8.1")
            self.assertIn("升级方式", second["probe_error"])
            self.assertFalse(second["upgrade"])
            self.assertTrue(maintenance.inspect("kimi")["upgrade"])

    def test_host_jobs_and_federation_authorization(self):
        client, _, grants = make_client()
        calls = []
        def worker(*args):
            calls.append(args)
            return {"previous":"1.0.0","current":"1.1.0"} if args else {"items":[{"name":"codex","version":"1.0.0"}]}
        with client, patch.object(maintenance, "perform", side_effect=worker):
            path = "/api/hosts/localhost/harnesses"
            self.assertEqual(client.get(path).status_code, 401)
            client.post("/login", data={"password":"unit-test-admin-password"})
            self.assertEqual(client.get(path).json()["items"][0]["version"], "1.0.0")
            client.get(path)
            self.assertEqual(calls, [()])
            payload = {"name":"codex","version":"1.0.0"}
            self.assertEqual(client.post(path, json=payload).status_code, 200)
            for _ in range(40):
                job = client.get(path).json()["job"]
                if not job["running"]:
                    break
                time.sleep(.02)
            self.assertEqual(job["current"], "1.1.0")
            self.assertEqual(client.get(path).json()["items"][0]["version"], "1.1.0")
            self.assertEqual(calls.count(()), 1)
            client.post("/api/fed/policy", json={"admin":True})
            view = grants.issue("viewer", ["view"], "all", 600)
            headers = {"Authorization":"Bearer "+view["token"]}
            self.assertFalse(client.get("/api/fed/harnesses",headers=headers).json()["can_manage"])
            self.assertEqual(client.post("/api/fed/harnesses", json=payload, headers=headers).status_code,403)
            token = grants.issue("some panes", ["view","admin"], ["%4"], 600)
            headers = {"Authorization":"Bearer "+token["token"]}
            self.assertEqual(client.post("/api/fed/harnesses",json=payload,headers=headers).status_code,403)
            self.assertEqual(client.post("/api/fed/panes/%2599/restart-resume",headers=headers).status_code,403)

    def test_batch_refuses_overlap_and_continues_after_a_missing_pane(self):
        client, _, grants = make_client()
        entered, release = threading.Event(), threading.Event()
        def resume(*args, **kwargs):
            entered.set()
            if not release.wait(6):
                raise AssertionError("batch stalled")
            return {"status":"resumed"}
        path = "/api/hosts/localhost/harnesses"
        targets = {"panes":[{"pane":pid,"provider":"codex"} for pid in ("%4","%4","%999")]}
        with client, patch.object(pane_restart, "restart_and_resume", side_effect=resume) as restart, \
                patch.object(maintenance, "perform", return_value={"items":[]}):
            self.assertEqual(client.post(path+"/restart-batch",json=targets).status_code, 401)
            client.post("/login",data={"password":"unit-test-admin-password"})
            bad = {"panes":[{"pane":"other~%4","provider":"codex"}]}
            self.assertEqual(client.post(path+"/restart-batch",json=bad).status_code,422)
            mixed = {"panes":[{"pane":"%4","provider":"codex"},{"pane":"%4","provider":"kimi"}]}
            self.assertEqual(client.post(path+"/restart-batch", json=mixed).status_code, 422)
            client.post("/api/fed/policy", json={"admin":True})
            grant = grants.issue("admin", ["view","admin"], "all", 600)
            self.assertEqual(client.post("/api/fed/harnesses/restart-batch", json=mixed,
                                         headers={"Authorization":"Bearer "+grant["token"]}).status_code, 422)
            restart.assert_not_called()
            response = client.post(path+"/restart-batch",json=targets).json()
            self.assertEqual((response["provider"], response["total"]), ("codex",2))
            self.assertTrue(entered.wait(4))
            try:
                self.assertEqual(client.post(path+"/restart-batch",json=targets).status_code,409)
                self.assertEqual(client.post(path,json={"name":"codex","version":"1.0.0"}).status_code,409)
            finally:
                release.set()
            for _ in range(80):
                batch = client.get(path).json()["batch"]
                if not batch["running"]:
                    break
                time.sleep(.025)
            self.assertEqual([r["status"] for r in batch["results"]],["resumed","skipped"])
            self.assertEqual(batch["done"],2)
            restart.assert_called_once()
            view = grants.issue("viewer",["view"],"all",600)
            headers = {"Authorization":"Bearer "+view["token"]}
            self.assertEqual(client.get("/api/fed/harnesses",headers=headers).json()["batch"],{})
            self.assertEqual(client.post("/api/fed/harnesses/restart-batch",json=targets,headers=headers).status_code,403)

    def test_progress_is_visible_before_the_updater_exits_and_is_scoped_to_its_job(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,HOME=tmp):
            maintenance.progress_file().parent.mkdir(parents=True)
            done = Path(tmp)/"finish"
            command = ["sh","-c",'test -t 1 && test -t 2 && ! test -t 0 || exit 2; printf "Downloading 40%%\\r" >&2; while [ ! -f "$HOME/finish" ]; do sleep .05; done; echo verified']
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(1) as pool:
                task = pool.submit(maintenance.run_upgrade,command,"example")
                try:
                    for _ in range(100):
                        item = maintenance.read_progress("example")
                        if "40%" in item.get("output",""):
                            break
                        time.sleep(.02)
                    self.assertEqual(item["phase"],"install")
                    self.assertIn("40%",item["output"])
                    self.assertEqual(maintenance.read_progress("previous"),{})
                    self.assertFalse(task.done())
                finally:
                    done.touch()
                self.assertIn("verified",task.result(timeout=5))

    @unittest.skipUnless(shutil.which("tmux"), "requires tmux")
    def test_guarded_respawn_preserves_directory_pane_and_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cwd = root / "work dir"
            cwd.mkdir()
            binary = root / "fake codex"
            binary.write_text('#!/bin/sh\npwd > actual; printf "%s\\n" "$@" >> actual; exec sleep 60\n')
            binary.chmod(0o700)
            def run(*args):
                return subprocess.check_output(["tmux","-S",str(root/"socket"),"-f","/dev/null",*args],text=True).strip()
            pane = run("new-session","-d","-c",str(cwd),"-P","-F","#{pane_id}","sleep","60")
            try:
                pid = run("display-message","-p","-t",pane,"#{pane_pid}")
                def restart(identity):
                    return run(*pane_restart.guarded_respawn(pane, identity, ["codex","resume","original-id"],
                                                             [{"name":"codex","path":str(binary)}]))
                self.assertEqual(restart("999999999"), "changed")
                self.assertEqual(run("display-message","-p","-t",pane,"#{pane_pid}"), pid)
                self.assertEqual(restart(pid), "")
                # CI runners can take well over a second to exec the respawned
                # shell; wait on a deadline instead of a fixed 50x20ms budget,
                # and tolerate the file appearing mid-write.
                deadline = time.monotonic() + 10
                actual = []
                while time.monotonic() < deadline:
                    try:
                        actual = (cwd/"actual").read_text().splitlines()
                    except OSError:
                        actual = []
                    if actual == [str(cwd),"resume","original-id"]:
                        break
                    time.sleep(.02)
                self.assertEqual(actual, [str(cwd),"resume","original-id"])
                self.assertNotEqual(run("display-message","-p","-t",pane,"#{pane_pid}"), pid)
            finally:
                run("kill-server")
