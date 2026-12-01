import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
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

    def test_host_jobs_and_federation_authorization(self):
        client, _, grants = make_client()
        calls = []
        def worker(*args):
            calls.append(args)
            return {"previous":"1.0.0","current":"1.1.0"} if args else {"items":[]}
        with client, patch.object(maintenance, "perform", side_effect=worker):
            path = "/api/hosts/localhost/harnesses"
            self.assertEqual(client.get(path).status_code, 401)
            client.post("/login", data={"password":"unit-test-admin-password"})
            self.assertEqual(client.get(path).json()["items"], [])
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
            client.post("/api/fed/policy", json={"admin":True})
            view = grants.issue("viewer", ["view"], "all", 600)
            headers = {"Authorization":"Bearer "+view["token"]}
            self.assertFalse(client.get("/api/fed/harnesses",headers=headers).json()["can_manage"])
            self.assertEqual(client.post("/api/fed/harnesses", json=payload, headers=headers).status_code,403)
            token = grants.issue("some panes", ["view","admin"], ["%4"], 600)
            headers = {"Authorization":"Bearer "+token["token"]}
            self.assertEqual(client.post("/api/fed/harnesses",json=payload,headers=headers).status_code,403)
            self.assertEqual(client.post("/api/fed/panes/%2599/restart-resume",headers=headers).status_code,403)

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
                for _ in range(50):
                    if (cwd/"actual").is_file() and "original-id" in (cwd/"actual").read_text():
                        break
                    time.sleep(.02)
                self.assertEqual((cwd/"actual").read_text().splitlines(), [str(cwd),"resume","original-id"])
                self.assertNotEqual(run("display-message","-p","-t",pane,"#{pane_pid}"), pid)
            finally:
                run("kill-server")
