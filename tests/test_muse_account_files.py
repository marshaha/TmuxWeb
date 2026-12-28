"""Muse account workspace files: list/show/download gateway.

The fake worker speaks the worker.mjs files_* protocol (which the
node tests pin against the live-verified fs.list/fs.read/fs.stat
wire shapes, 2026-12-28): files_list/files_stat/files_read with
<=512KiB base64 chunks, typed pre_send errors.  State is a
{path: base64} file map; directories are derived from prefixes.
"""

import base64
import json
import sys
import tempfile
from pathlib import Path
from unittest import TestCase

from tests.test_muse_accounts import CREDENTIAL
from tests.test_muse_link import CHAT, muse_app, wait_for

ROOT = Path(__file__).resolve().parent.parent

FAKE_WORKER = r'''
import base64, json, sys
state_path = sys.argv[1]
req = json.loads(sys.stdin.readline())
def emit(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)
try:
    state = json.loads(open(state_path, encoding="utf-8").read())
except Exception:
    state = {}
files = {p: base64.b64decode(v)
         for p, v in (state.get("files") or {}).items()}
kind = req.get("type")
if kind == "probe":
    emit({"type": "probe_result", "state": "connected",
          "detail": "fake"})
elif kind == "list":
    emit({"type": "list_result",
          "sessions": state.get("sessions") or []})
elif kind == "history":
    emit({"type": "history_result", "chat_id": req.get("chat_id"),
          "messages": []})
elif kind == "files_list":
    directory = req.get("directory")
    implicit = False
    if not directory and req.get("session_id"):
        directory = "workspace/side-chats/" + req["session_id"]
        implicit = True
    directory = directory or "workspace"
    prefix = directory + "/"
    names = {}
    for path, data in files.items():
        if not path.startswith(prefix):
            continue
        rest = path[len(prefix):]
        head, _, tail = rest.partition("/")
        if tail:
            names[head] = {"name": head,
                           "path": prefix + head, "type": "dir",
                           "size": 0,
                           "modified_at": "2026-12-28T00:00:00.000Z",
                           "read_only": False}
        else:
            names[head] = {"name": head, "path": path,
                           "type": "file", "size": len(data),
                           "modified_at": "2026-12-28T00:00:00.000Z",
                           "read_only": False}
    if not names and directory != "workspace":
        if implicit:
            emit({"type": "files_list_result",
                  "directory": directory, "missing": True,
                  "entries": []})
        else:
            emit({"type": "error", "phase": "pre_send",
                  "code": "not_found", "error": "path not found"})
    else:
        emit({"type": "files_list_result", "directory": directory,
              "missing": False,
              "entries": [names[k] for k in sorted(names)]})
elif kind == "files_stat":
    path = req.get("path") or ""
    if path in files:
        emit({"type": "files_stat_result", "path": path,
              "name": path.rsplit("/", 1)[-1], "kind": "file",
              "size": len(files[path]),
              "modified_ms": 1798327643902, "read_only": False})
    elif path == "workspace" or any(
            p.startswith(path + "/") for p in files):
        emit({"type": "files_stat_result", "path": path,
              "name": path.rsplit("/", 1)[-1], "kind": "dir",
              "size": 0, "modified_ms": 1798327643902,
              "read_only": False})
    else:
        emit({"type": "error", "phase": "pre_send",
              "code": "not_found", "error": "path not found"})
elif kind == "files_read":
    path = req.get("path") or ""
    if path not in files:
        emit({"type": "error", "phase": "pre_send",
              "code": "not_found", "error": "path not found"})
    elif len(files[path]) > (req.get("max_bytes") or 0):
        emit({"type": "error", "phase": "pre_send",
              "code": "too_large", "error": "too big"})
    else:
        data = files[path]
        offset = 0
        while offset < len(data):
            part = data[offset:offset + 100]
            emit({"type": "files_read_chunk",
                  "offset": offset + (1 if state.get("corrupt")
                                      and offset else 0),
                  "data_base64": base64.b64encode(part).decode()})
            offset += len(part)
        emit({"type": "files_read_result", "path": path,
              "size": len(data), "emitted": len(data)})
else:
    emit({"type": "error", "phase": "pre_send",
          "code": "bad_request", "error": "unknown type"})
'''


def b64(data):
    return base64.b64encode(data).decode()


class AccountFilesTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.worker = root / "fake_worker.py"
        self.worker.write_text(FAKE_WORKER)
        self.state_path = root / "state.json"
        self.report = ("# 报告\n" * 60).encode()
        self.write_state({
            "sessions": [
                {"session_id": "remote-a", "title": "甲对话",
                 "updated_at": 1000},
                {"session_id": "remote-b", "title": "乙对话",
                 "updated_at": 1000},
            ],
            "files": {
                "workspace/side-chats/remote-a/report.md":
                    b64(self.report),
                "workspace/side-chats/remote-a/.hidden.txt":
                    b64(b"secret-ish"),
                "workspace/your_files/note.txt": b64(b"note"),
                "workspace/top.txt": b64(b"top"),
            },
        })

    def write_state(self, state):
        self.state_path.write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8")

    def app(self, **config):
        config.setdefault("headless_worker",
                          [sys.executable, str(self.worker),
                           str(self.state_path)])
        config.setdefault("headless_proxy", "http://127.0.0.1:7890")
        config.setdefault("account_sync_interval_s", 3600)
        config.setdefault("account_history_sync_interval_s", 0)
        return muse_app(config_extra=config)

    def setup_account(self, client):
        response = client.post("/api/muse/accounts", json={
            "credential": CREDENTIAL, "name": "个人", "id": "personal",
            "headless_enabled": True, "source": "test"}, headers=CHAT)
        self.assertEqual(response.status_code, 201, response.text)
        response = client.patch("/api/muse/headless/settings",
                                json={"headless_enabled": True},
                                headers=CHAT)
        self.assertEqual(response.status_code, 200, response.text)
        plugin = client.app.state.plugins.loaded["muse"]
        wait_for(lambda: (plugin.account_sync.get("personal")
                          or {}).get("last_ok"),
                 description="first background sync")
        response = client.post("/api/muse/accounts/personal/sync",
                               json={}, headers=CHAT)
        self.assertEqual(response.status_code, 200, response.text)
        sessions = client.get("/api/muse/sessions").json()["items"]
        return {s["remote_chat_id"]: s for s in sessions
                if s.get("remote_chat_id")}

    # -- account gateway ---------------------------------------------
    def test_account_list_show_download(self):
        with self.app() as (client, _):
            self.setup_account(client)
            base = "/api/muse/accounts/personal/files"

            listed = client.get(base)
            self.assertEqual(listed.status_code, 200, listed.text)
            body = listed.json()
            self.assertTrue(body["readonly"])
            self.assertEqual(body["directory"], "workspace")
            names = {e["name"]: e for e in body["entries"]}
            self.assertEqual(names["side-chats"]["type"], "dir")
            self.assertEqual(names["top.txt"]["path"],
                             "workspace/top.txt")

            by_session = client.get(
                base, params={"session_id": "remote-a"})
            self.assertEqual(by_session.status_code, 200,
                             by_session.text)
            body = by_session.json()
            self.assertEqual(body["directory"],
                             "workspace/side-chats/remote-a")
            self.assertFalse(body["missing"])
            entry = {e["name"]: e for e in body["entries"]}["report.md"]
            self.assertEqual(entry["size"], len(self.report))
            self.assertGreater(entry["mtime"], 0)

            # A session that generated nothing: empty, not an error.
            empty = client.get(base, params={"session_id": "remote-b"})
            self.assertEqual(empty.status_code, 200, empty.text)
            self.assertTrue(empty.json()["missing"])
            self.assertEqual(empty.json()["entries"], [])

            explicit = client.get(base, params={
                "directory": "workspace/your_files"})
            self.assertEqual(
                [e["name"] for e in explicit.json()["entries"]],
                ["note.txt"])
            missing = client.get(base, params={
                "directory": "workspace/nope"})
            self.assertEqual(missing.status_code, 404, missing.text)

            stat = client.get(base + "/stat", params={
                "path": "workspace/side-chats/remote-a/report.md"})
            self.assertEqual(stat.status_code, 200, stat.text)
            self.assertEqual(stat.json()["size"], len(self.report))
            self.assertEqual(stat.json()["type"], "file")

            shown = client.get(base + "/show", params={
                "path": "workspace/side-chats/remote-a/report.md"})
            self.assertEqual(shown.status_code, 200, shown.text)
            self.assertEqual(shown.content, self.report)
            self.assertIn("inline",
                          shown.headers["content-disposition"])
            self.assertIn("text/markdown",
                          shown.headers["content-type"])

            downloaded = client.get(base + "/download", params={
                "path": "/workspace/side-chats/remote-a/report.md"})
            self.assertEqual(downloaded.status_code, 200)
            self.assertEqual(downloaded.content, self.report)
            self.assertIn("attachment",
                          downloaded.headers["content-disposition"])

            gone = client.get(base + "/download", params={
                "path": "workspace/nope.txt"})
            self.assertEqual(gone.status_code, 404, gone.text)
            unknown = client.get("/api/muse/accounts/nope/files")
            self.assertEqual(unknown.status_code, 404)

    def test_account_files_path_jail(self):
        with self.app() as (client, _):
            self.setup_account(client)
            base = "/api/muse/accounts/personal/files"
            for path in ("../etc/passwd", "/etc/passwd",
                         "workspace/../etc/passwd",
                         "workspace/./top.txt", "workspace//top.txt",
                         "workspace\\top.txt", ""):
                response = client.get(base + "/download",
                                      params={"path": path})
                self.assertEqual(response.status_code, 422,
                                 (path, response.text))
            for directory in ("../etc", "/etc", "workspace/../etc"):
                response = client.get(base, params={
                    "directory": directory})
                self.assertEqual(response.status_code, 422,
                                 (directory, response.text))
            bad_session = client.get(base, params={
                "session_id": "../x"})
            self.assertEqual(bad_session.status_code, 422)

    def test_corrupt_chunk_is_502_not_partial_file(self):
        with self.app() as (client, _):
            self.setup_account(client)
            state = json.loads(self.state_path.read_text())
            state["corrupt"] = True
            self.write_state(state)
            response = client.get(
                "/api/muse/accounts/personal/files/download",
                params={"path":
                        "workspace/side-chats/remote-a/report.md"})
            self.assertEqual(response.status_code, 502, response.text)

    # -- session surface (existing Web/iOS files UI) -------------------
    def test_session_files_readonly_surface(self):
        with self.app() as (client, _):
            sessions = self.setup_account(client)
            row_a = sessions["remote-a"]
            self.assertTrue(row_a["capabilities"]["files"])
            sid = row_a["id"]
            base = "/api/muse/sessions/%s/files" % sid

            root = client.get(base)
            self.assertEqual(root.status_code, 200, root.text)
            body = root.json()
            self.assertTrue(body["readonly"])
            self.assertEqual(body["path"], "side-chats/remote-a")
            self.assertEqual(body["parent"], "side-chats")
            # Hidden entries filtered unless asked.
            self.assertEqual([e["name"] for e in body["entries"]],
                             ["report.md"])
            self.assertEqual(body["entries"][0]["path"],
                             "side-chats/remote-a/report.md")
            with_hidden = client.get(base, params={"hidden": True})
            self.assertEqual(
                {e["name"] for e in with_hidden.json()["entries"]},
                {"report.md", ".hidden.txt"})

            parent = client.get(base, params={"path": "side-chats"})
            self.assertEqual(parent.json()["parent"], ".")
            workspace = client.get(base, params={"path": "."})
            self.assertEqual(workspace.json()["path"], ".")
            self.assertIsNone(workspace.json()["parent"])
            self.assertIn("top.txt",
                          {e["name"]
                           for e in workspace.json()["entries"]})

            raw = client.get(base + "/raw", params={
                "path": "side-chats/remote-a/report.md"})
            self.assertEqual(raw.status_code, 200, raw.text)
            self.assertEqual(raw.content, self.report)
            download = client.get(base + "/download", params={
                "path": "side-chats/remote-a/report.md"})
            self.assertEqual(download.content, self.report)
            stat = client.get(base + "/stat", params={
                "path": "side-chats/remote-a/report.md"})
            self.assertEqual(stat.json()["size"], len(self.report))

            # Writes are 501 read-only, before any buffering.
            upload = client.put(
                base + "/upload",
                params={"name": "x.txt", "offset": 0, "total": 1},
                content=b"x", headers=CHAT)
            self.assertEqual(upload.status_code, 501, upload.text)
            for suffix, payload in (
                    ("/rename", {"path": "top.txt", "name": "y.txt"}),
                    ("/delete", {"paths": ["top.txt"]}),
                    ("/mkdir", {"path": "newdir"})):
                response = client.post(base + suffix, json=payload,
                                       headers=CHAT)
                self.assertEqual(response.status_code, 501,
                                 (suffix, response.text))

    def test_session_without_generated_dir_falls_back_to_workspace(self):
        with self.app() as (client, _):
            sessions = self.setup_account(client)
            sid = sessions["remote-b"]["id"]
            root = client.get("/api/muse/sessions/%s/files" % sid)
            self.assertEqual(root.status_code, 200, root.text)
            body = root.json()
            self.assertEqual(body["path"], ".")
            self.assertIsNone(body["parent"])
            self.assertTrue(body["readonly"])
            self.assertIn("top.txt",
                          {e["name"] for e in body["entries"]})


class AccountFilesContractTest(TestCase):
    """Static parity: every surface carries the readonly files entry.

    A face missed here renders write buttons that 501 (or hides the
    entry entirely) while the others work -- the leak this guards.
    """

    def read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_gateway_and_worker_routes(self):
        gateway = self.read(
            "clients/muse-link/headless/vendor/node-noise-gateway.cjs")
        self.assertIn('"fs.list": { httpMethod: "POST", path: "/fs/list" }',
                      gateway)
        self.assertIn('"fs.read": { httpMethod: "POST", path: "/fs/read" }',
                      gateway)
        worker = self.read("clients/muse-link/headless/worker.mjs")
        for marker in ('"files_list"', '"files_stat"', '"files_read"',
                       "files_list_result", "files_read_chunk"):
            self.assertIn(marker, worker)
        side_chat = self.read(
            "clients/muse-link/headless/vendor/muse-side-chat.js")
        for marker in ("listGeneratedFiles", "readWorkspaceFile",
                       "statWorkspaceFile"):
            self.assertIn(marker, side_chat)

    def test_web_readonly_hides_writes(self):
        web = self.read("web/assets/console-app.js")
        self.assertIn("function filesReadonly()", web)
        self.assertIn("state.filesData?.readonly", web)
        self.assertIn("账号文件 · 只读", web)

    def test_ios_readonly_hides_writes(self):
        api = self.read("clients/ios/TmuxWeb/APIClient+Files.swift")
        self.assertIn("var readonly: Bool", api)
        view = self.read("clients/ios/TmuxWeb/Views/FilesView.swift")
        self.assertIn("isReadonly", view)
        self.assertIn("if !isReadonly", view)
        caps = self.read("clients/ios/TmuxWeb/APIClient+DSH.swift")
        self.assertIn("caps.files = true", caps)


class RemoteFileLinkTests(TestCase):
    """Sandbox links in muse replies -> remote_files chips."""

    def extract(self, text):
        from plugins.muse.plugin import extract_remote_files
        return extract_remote_files(text)

    def test_ipa_image_link(self):
        text, files = self.extract(
            "新包在这。\n\n![TmuxWeb-0.187.0-unsigned.ipa]"
            "(sandbox://workspace/your_files/"
            "TmuxWeb-0.187.0-unsigned.ipa)")
        self.assertEqual(text, "新包在这。")
        self.assertEqual(files, [{
            "name": "TmuxWeb-0.187.0-unsigned.ipa",
            "path": "workspace/your_files/"
                    "TmuxWeb-0.187.0-unsigned.ipa"}])

    def test_md_label_kept_and_bare_link(self):
        text, files = self.extract(
            "看 [说明](sandbox://workspace/docs/a%20b.md) 和 "
            "sandbox://workspace/x.zip")
        self.assertIn("说明", text)
        self.assertEqual([f["path"] for f in files],
                         ["workspace/docs/a b.md", "workspace/x.zip"])

    def test_traversal_not_extracted(self):
        text, files = self.extract(
            "[x](sandbox://workspace/../etc/passwd)")
        self.assertEqual(files, [])

    def test_surfaces_render_remote_files(self):
        web = (ROOT / "web/assets/console-app.js").read_text(
            encoding="utf-8")
        self.assertIn("function museRemoteFilesHtml", web)
        self.assertIn("/files/", web)
        self.assertIn("remote_files", web)
        model = (ROOT / "clients/ios/TmuxWeb/APIClient+DSH.swift"
                 ).read_text(encoding="utf-8")
        self.assertIn("remoteFiles", model)
        view = (ROOT / "clients/ios/TmuxWeb/Views/DSHChatView.swift"
                ).read_text(encoding="utf-8")
        self.assertIn("MuseRemoteFileChip", view)
        self.assertIn("museDownloadFile", view)

    def test_image_marker_extracted(self):
        text, files = self.extract(
            "[image:image/png workspace/user/media_library/image/"
            "pasted-20261228.png]")
        self.assertEqual(text, "")
        self.assertEqual(files, [{
            "name": "pasted-20261228.png",
            "path": "workspace/user/media_library/image/"
                    "pasted-20261228.png"}])


class FileWidgetRemoteFileTests(TestCase):
    """delta.presentation file widget -> remote_files (2026-12-28).

    Live shape: payload.kind=file, data.file.path sandbox://...,
    display_text is the bare filename.  The worker surfaces
    files[]; the plugin sanitizes into remote_files.
    """

    def test_sanitize_worker_files(self):
        from plugins.muse.plugin import sanitize_remote_files
        files = sanitize_remote_files([{
            "name": "Gnoix-1.3.41-sync10-unsigned.ipa",
            "path": "workspace/your_files/"
                    "Gnoix-1.3.41-sync10-unsigned.ipa",
            "size": 34164909, "mime": "application/octet-stream"}])
        self.assertEqual(files, [{
            "name": "Gnoix-1.3.41-sync10-unsigned.ipa",
            "path": "workspace/your_files/"
                    "Gnoix-1.3.41-sync10-unsigned.ipa",
            "size": 34164909, "mime": "application/octet-stream"}])

    def test_sanitize_rejects_traversal_and_foreign(self):
        from plugins.muse.plugin import sanitize_remote_files
        self.assertEqual(sanitize_remote_files([
            {"name": "x", "path": "workspace/../etc/passwd"},
            {"name": "y", "path": "/etc/passwd"},
            {"name": "z", "path": "https://evil.example/x"},
        ]), [])

    def test_worker_extracts_file_widget(self):
        worker = (ROOT / "clients/muse-link/headless/worker.mjs"
                  ).read_text(encoding="utf-8")
        self.assertIn("export function extractFiles", worker)
        self.assertIn("row.files = files", worker)
        self.assertIn("payload?.kind === \"file\"", worker)
