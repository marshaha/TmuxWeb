"""Run rename and session-window creation against a private tmux socket."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from fastapi.testclient import TestClient
from tests.test_federation import federation_app, memory_stores
from tmux_web import TmuxBackend, TmuxError


@unittest.skipUnless(shutil.which("tmux"), "requires tmux")
class SidebarPaneTests(unittest.TestCase):
    def test_create_in_existing_session_and_rename_without_losing_harness_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            socket = str(Path(tmp) / "server")

            class PrivateTmux(TmuxBackend):
                def _run(self, *args, **kwargs):
                    proc = subprocess.run(["tmux", "-S", socket, "-f", "/dev/null", *args],
                                          capture_output=True, text=True, timeout=8)
                    if proc.returncode:
                        raise TmuxError(proc.stderr.strip())
                    return proc.stdout

            backend = PrivateTmux()
            anchor = backend._run("new-session", "-dP", "-F", "#{pane_id}", "-s", "sample", "sleep 120").strip()
            try:
                store, grants = memory_stores()
                client = TestClient(federation_app(backend, store, grants))
                client.post("/login", data={"password": "unit-test-admin-password"})
                url = "/api/panes/" + anchor.replace("%", "%25")
                response = client.post(url + "/windows", json={"host": "unrelated", "name": "second"})
                self.assertEqual(response.status_code, 201, response.text)
                rows = response.json()["panes"]
                self.assertEqual(len(rows), 1)
                self.assertNotEqual(rows[0]["id"], anchor)
                self.assertEqual(rows[0]["session"], "sample")
                self.assertEqual(backend._run("display-message", "-p", "-t", "=sample:", "#{pane_id}").strip(), anchor)
                backend._run("select-pane", "-t", anchor, "-T", "original")
                for name in ("发布 #{pid};", "0", ""):
                    self.assertEqual(client.post(url + "/name", json={"name": name}).status_code, 200)
                    self.assertEqual(backend._run("display-message", "-p", "-t", anchor, "#{pane_title}").strip(),
                                     name or "original")
                    self.assertEqual(backend.validate_pane(anchor)["title"], "original")
                client.post("/api/fed/policy", json={"admin": True})
                scoped = grants.issue("limited", ["view", "admin"], [anchor], 600)
                headers = {"Authorization": "Bearer " + scoped["token"]}
                remote = url.replace("/api/", "/api/fed/")
                denied = remote.replace(anchor.replace("%", "%25"), rows[0]["id"].replace("%", "%25"))
                self.assertEqual(client.post(denied + "/name", json={"name":"wrong"}, headers=headers).status_code, 403)
                self.assertEqual(client.post(remote + "/name", json={"name":"远端"}, headers=headers).status_code, 200)
                added = client.post(remote + "/windows", json={"name":"remote"}, headers=headers)
                self.assertEqual(added.status_code, 201, added.text)
                self.assertEqual(added.json()["panes"], [])
                self.assertNotIn("pane_id", added.json()["session"])
                client.close()
            finally:
                backend._run("kill-server")
