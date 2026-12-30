import copy
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_plugins import PASSWORD, make_app
from tmuxweb.extension_manifest import COLORS, DEFAULTS, bundled, digest, palette, parse, validate, verify_index
from tmuxweb.extension_market import Market, create_market, public_key
from tmuxweb.extensions import PREFIX, Registry


def sample(index=0):
    item = bundled()[index]
    item["id"] = item["id"].replace("tmuxweb.", "artist.")
    return item


class ManifestTests(unittest.TestCase):
    def test_bundled_catalog(self):
        items = bundled()
        self.assertEqual(len(items), 11)
        self.assertEqual(
            [(item["id"], item["name"], item["kind"]) for item in items[:3]],
            [
                ("tmuxweb.pine", "松林", "theme"),
                ("tmuxweb.harbor", "晴港", "theme"),
                ("tmuxweb.quote", "引用与复制", "actions"),
            ],
        )
        self.assertEqual(items[0]["theme"]["tokens"], dict(zip(COLORS, DEFAULTS["dark"].split())))
        self.assertEqual(items[1]["theme"]["tokens"], dict(zip(COLORS, DEFAULTS["light"].split())))
        self.assertEqual(
            [(item["id"], item["name"], item["theme"]["base"]) for item in items[3:]],
            [
                ("tmuxweb.ink-navy", "墨蓝", "dark"),
                ("tmuxweb.violet-night", "紫夜", "dark"),
                ("tmuxweb.obsidian", "曜石", "dark"),
                ("tmuxweb.amber-dusk", "晚霞", "dark"),
                ("tmuxweb.sakura", "樱粉", "light"),
                ("tmuxweb.matcha", "抹茶", "light"),
                ("tmuxweb.paper-ink", "纸墨", "light"),
                ("tmuxweb.sea-salt", "海盐", "light"),
            ],
        )
        themes = [item for item in items if item["kind"] == "theme"]
        self.assertEqual(len(themes), 10)
        self.assertEqual(sum(item["theme"]["base"] == "dark" for item in themes), 5)
        self.assertEqual(sum(item["theme"]["base"] == "light" for item in themes), 5)
        self.assertEqual(sum(item["kind"] == "actions" for item in items), 1)
        self.assertEqual(len({item["id"] for item in items}), len(items))
        for item in items:
            validate(item)
            self.assertEqual((item["version"], item["license"]), ("1.0.0", "MIT"))
            if item["kind"] == "theme":
                palette(item["theme"])  # raises unless every contrast ratio passes

    def test_examples_and_invalid_input(self):
        for file in (Path(__file__).resolve().parents[1] / "docs/extensions/examples").glob("*.json"):
            validate(parse(file.read_bytes()))
        for raw in (
            b'{"id":"one","id":"two"}',
            b'{"a":NaN}',
            b"[]",
            b"{}" + b" " * 32768,
            b'{"a":' * 14 + b"0" + b"}" * 14,
        ):
            with self.assertRaises(ValueError):
                parse(raw)
        bad_color = sample()
        bad_color["theme"]["tokens"]["accent"] = "url(https://example.test)"
        low = sample()
        low["theme"]["tokens"]["ink"] = low["theme"]["tokens"]["surface"]
        for item in (
            bad_color,
            low,
            dict(sample(), entry="plugin.py"),
            dict(sample(), name="a\u202eb"),
            dict(sample(), manifestVersion=True),
            dict(sample(), version="01.2.3"),
            dict(sample(), id="../path"),
            dict(sample(), kind=[]),
            dict(sample(2), actions=sample(2)["actions"][:1] * 2),
            dict(sample(2), actions=[dict(sample(2)["actions"][0], command="exec")]),
        ):
            with self.assertRaises(ValueError):
                validate(item)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "extensions.db")
        self.key = Ed25519PrivateKey.generate()
        self.db = Registry(self.path, public_key(self.key))
        self.addCleanup(self.db.close)

    def change(self, op, item=None, body=None):
        rev = str(self.db.catalog()["revision"])
        return self.db.change("owner", "request-" + rev, rev, op, item["id"] if item else "", body or {})

    def apply(self, item):
        plan = self.db.plan("owner", dict(manifest=item))
        return self.change("apply", body=dict(planId=plan["planId"]))

    def test_bundled_themes_on_fresh_and_upgraded_database(self):
        expected = {item["id"] for item in bundled()}
        fresh = {row["manifest"]["id"] for row in self.db.catalog(manage=True)["packages"]}
        self.assertEqual(fresh, expected)

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "extensions.db")
            with patch("tmuxweb.extensions.bundled", return_value=bundled()[:3]):
                old = Registry(path)
            try:
                before = {row["manifest"]["id"] for row in old.catalog(manage=True)["packages"]}
            finally:
                old.close()
            self.assertEqual(before, {item["id"] for item in bundled()[:3]})
            upgraded = Registry(path)
            try:
                after = {row["manifest"]["id"] for row in upgraded.catalog(manage=True)["packages"]}
            finally:
                upgraded.close()
            self.assertEqual(after, expected)

    def test_replay_stale_revision_concurrent_apply_and_restart(self):
        item = sample()
        plan = self.db.plan("owner", dict(manifest=item))
        args = ("0", "apply", "", dict(planId=plan["planId"]))
        with self.assertRaises(HTTPException):
            self.db.change("stranger", "request-0", *args)

        def attempt(i):
            try:
                return self.db.change("owner", "compete-" + str(i), *args)
            except HTTPException as exc:
                return exc.status_code

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, [1, 2]))
        self.assertIn(412, results)
        success = next(x for x in results if isinstance(x, dict))
        self.assertEqual(self.db.change("owner", success["requestId"], *args), success)
        with self.assertRaises(HTTPException) as err:
            self.db.change("owner", success["requestId"], "1", "disable", item["id"], {})
        self.assertEqual(err.exception.status_code, 409)
        self.assertFalse(self.db.catalog()["themes"])
        self.change("enable", item)
        other = Registry(self.path)
        self.addCleanup(other.close)
        self.assertEqual(other.catalog()["themes"][0]["name"], item["id"])
        self.change("disable", item)
        self.assertFalse(other.catalog()["themes"])
        self.assertEqual(len(other.history()), 3)

    def test_scoped_storage_cursors_and_stale_writes(self):
        self.assertEqual(self.db.storage("a", "settings"), dict(value=None, revision=0))
        self.db.storage("a", "settings", revision=0, value={"one": 1})
        self.assertIsNone(self.db.storage("b", "settings")["value"])
        self.db.storage("a", "settings", revision=1, value=None)
        with self.assertRaises(HTTPException):
            self.db.storage("a", "settings", revision=0, value={"two": 2})
        self.apply(sample())
        self.change("enable", sample())
        events = self.db.events(1)
        self.assertEqual(events["cursor"], 2)
        self.assertEqual([e["state"] for e in events["items"]], ["enabled"])
        self.assertFalse(self.db.events(2)["items"])

    def test_upgrade_rollback_and_expiration(self):
        item = sample(2)
        self.apply(item)
        self.change("enable", item)
        self.assertEqual(len(self.db.catalog()["actions"]), 2)
        with self.assertRaises(HTTPException):
            self.apply(dict(item, name="replaced"))
        self.apply(dict(item, version="1.10.0"))
        self.assertFalse(self.db.catalog()["actions"])
        self.assertEqual(self.change("rollback", item)["version"], "1.0.0")
        self.change("uninstall", item)
        plan = self.db.plan("owner", dict(manifest=item))
        with patch("tmuxweb.extensions.time.time", return_value=plan["expires"]):
            with self.assertRaises(HTTPException):
                self.change("apply", body=dict(planId=plan["planId"]))
        with self.assertRaises(HTTPException):
            self.apply(bundled()[0])

    def test_author_bound_submission_approval_signature_install_and_withdrawal(self):
        path = self.path + ".market"
        market = Market(path)
        app = create_market(path, {"artist": "A" * 32, "someone": "B" * 32})
        headers = {"Authorization": "Bearer " + "A" * 32}
        item = sample()
        payload = dict(manifest=item, source="https://example.test/source", changes="release")
        with TestClient(app) as c:
            self.assertEqual(c.post("/v1/submissions", json=payload).status_code, 401)
            res = c.post("/v1/submissions", headers=headers, json=payload)
            self.assertEqual(res.status_code, 201, res.text)
            ticket = res.json()["id"]
            self.assertEqual(
                c.get(
                    "/v1/submissions/" + ticket, headers={"Authorization": "Bearer " + "B" * 32}
                ).status_code,
                404,
            )
            self.assertEqual(c.post("/v1/submissions", headers=headers, json=payload).status_code, 422)
            market.review(ticket, "approve", self.key)
            self.assertEqual(c.get("/v1/packages?q=artist&kind=theme").json()["total"], 1)
            self.assertEqual(c.get("/v1/packages/artist.pine/versions/1.0.0").json()["sha256"], digest(item))
            first = c.get("/v1/index").json()
            fake = copy.deepcopy(first)
            fake["packages"][0]["name"] = "tampered"
            with self.assertRaises(ValueError):
                self.change("index", body=fake)
            self.change("index", body=first)
            plan = self.db.plan("owner", dict(id=item["id"], version=item["version"]))
            self.change("apply", body=dict(planId=plan["planId"]))
            self.change("enable", item)
            market.review(ticket, "revoke", self.key, "withdrawn")
            self.assertEqual(c.get("/v1/packages").json()["total"], 0)
            revoked = c.get("/v1/index")
            self.assertEqual(verify_index(revoked.content, public_key(self.key))["revoked"], [digest(item)])
            self.change("index", body=revoked.json())
            self.assertEqual(self.db.catalog()["themes"], [])
            with self.assertRaises(HTTPException):
                self.change("index", body=first)
            with self.assertRaises(HTTPException):
                self.db.plan("owner", dict(id=item["id"], version=item["version"]))


class WebTests(unittest.TestCase):
    def test_corrupt_database_does_not_block_the_console(self):
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / "extensions.db"
            bad.write_bytes(b"broken file")
            with (
                self.assertLogs("tmuxweb.extensions", level="ERROR"),
                make_app(extension_db=str(bad)) as client,
            ):
                client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
                self.assertEqual(client.get("/api/prefs").status_code, 200)
                self.assertEqual(client.get(PREFIX + "/catalog").status_code, 503)
                self.assertEqual(bad.read_bytes(), b"broken file")

    def test_admin_only_origins_and_preferences(self):
        with patch.dict(os.environ, {"TMUX_WEB_API_TOKEN": "machine"}), make_app() as client:
            path = PREFIX + "/catalog"
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.get(path, headers={"Authorization": "Bearer machine"}).status_code, 403)
            machine = {"Authorization": "Bearer machine"}
            self.assertNotIn("extensions", client.get("/api/prefs", headers=machine).json())
            self.assertEqual(client.post("/api/plugins/agent/disable", headers=machine).status_code, 403)
            client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
            tag = client.get(path).headers["etag"]
            self.assertEqual(client.get(path, headers={"If-None-Match": tag}).status_code, 304)
            self.assertEqual(
                client.post(PREFIX + "/plan", json={}, headers={"Origin": "https://evil.test"}).status_code,
                403,
            )
            self.assertEqual(client.put("/api/prefs", json={"theme": "tmuxweb.pine"}).status_code, 400)
            plan = client.post(PREFIX + "/plan", json=dict(id="tmuxweb.pine", version="1.0.0")).json()
            for rev, op in enumerate(["apply", "tmuxweb.pine/enable", "tmuxweb.pine/disable"]):
                result = client.post(
                    PREFIX + "/" + op,
                    json={"planId": plan["planId"]} if rev == 0 else {},
                    headers={"If-Match": f'"{rev}"', "Idempotency-Key": f"request-{rev}"},
                )
                self.assertEqual(result.status_code, 200, result.text)
                if rev == 1:
                    self.assertEqual(
                        client.put("/api/prefs", json={"theme": "tmuxweb.pine"}).status_code, 200
                    )
            self.assertEqual(client.get("/api/prefs").json()["prefs"]["theme"], "orca")

    def test_explicit_market_sync_and_offline_cache(self):
        key = Ed25519PrivateKey.generate()
        with tempfile.TemporaryDirectory() as tmp:
            market = Market(Path(tmp) / "market.db")
            ticket = market.submit(
                "artist", dict(manifest=sample(), source="https://example.test", changes="v1")
            )
            market.review(ticket["id"], "approve", key)
            url = "https://market.example.test/v1/index"
            env = {"TMUX_WEB_MARKET_URL": url, "TMUX_WEB_MARKET_PUBLIC_KEY": public_key(key)}
            with (
                patch.dict(os.environ, env),
                patch("tmuxweb.extensions.fetch_index", new_callable=AsyncMock) as read,
                make_app() as client,
            ):
                read.return_value = parse(market.index())
                client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
                self.assertTrue(client.get(PREFIX + "/installed").json()["online"])
                read.assert_not_called()

                def sync(rev, body):
                    return client.post(
                        PREFIX + "/sync",
                        json=body,
                        headers={"If-Match": str(rev), "Idempotency-Key": "refresh-" + str(rev)},
                    )

                self.assertEqual(sync(0, {"url": "https://other.test"}).status_code, 422)
                read.assert_not_called()
                self.assertEqual(sync(0, {}).status_code, 200)
                read.assert_awaited_once_with(url)
                read.side_effect = TimeoutError()
                self.assertEqual(sync(1, {}).status_code, 504)
                self.assertEqual(client.get(PREFIX + "/installed").json()["sequence"], 1)

    def test_plugin_setup_failure_and_live_revocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("bad", "good", "invalid"):
                folder = Path(tmp) / name
                folder.mkdir()
                (folder / "plugin.toml").write_text(
                    "api = " + ("true" if name == "invalid" else "1") + '\npermissions=["mcp"]'
                )
                (folder / "plugin.py").write_text("""from plugin_api import Plugin
from fastapi import WebSocket
class Example(Plugin):
    def setup(self,ctx):
        @ctx.app.get("/fixture/"+ctx.name+"/{value}")
        def handler(value:str):
            return value
        @ctx.app.websocket("/fixture/"+ctx.name+"/ws/{key}")
        async def stream(websocket:WebSocket,key:str):
            await websocket.accept()
            await websocket.receive_text()
        if ctx.name=="bad":
            ctx.add_mcp_tool("send_agent","invalid",{},lambda data:None)
""")
            with make_app(plugins_dir=tmp, plugins="all") as client:
                manager = client.app.state.plugins
                self.assertEqual(set(manager.errors), {"bad", "invalid"})
                self.assertEqual(client.get("/fixture/bad/abc").status_code, 404)
                self.assertEqual(client.get("/fixture/good/abc").status_code, 200)
                client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
                with patch("plugin_api.os.replace", side_effect=OSError()):
                    self.assertGreaterEqual(client.post("/api/plugins/good/disable").status_code, 400)
                self.assertTrue(manager.is_enabled("good"))
                ctx = manager.contexts["good"]
                self.assertEqual(ctx.storage("theme", revision=0, value={"test": True})["revision"], 1)
                with client.websocket_connect("/fixture/good/ws/1") as ws:
                    self.assertEqual(client.post("/api/plugins/good/disable").status_code, 200)
                    self.assertEqual(ws.receive()["code"], 1008)
                with self.assertRaisesRegex(RuntimeError, "disabled"):
                    ctx.storage("theme")
                self.assertEqual(client.get("/fixture/good/abc").status_code, 404)
                with self.assertRaises(WebSocketDisconnect):
                    with client.websocket_connect("/fixture/good/ws/2"):
                        self.fail("disabled WS accepted")


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_isolated_directories_and_revocable_reads(self):
        import asyncio
        from plugin_api import PluginManager, PluginServices

        plugins = PluginManager(None, PluginServices(None, ".", "."))
        observed = []
        started = asyncio.Event()

        class Provider:
            def relay_target(self, target):
                return target

            async def with_chat_sessions(self, snapshot):
                observed.append(copy.deepcopy(snapshot))
                await asyncio.wait_for(started.wait(), 1)
                snapshot["hosts"][0].update(
                    name="ignored",
                    panes=[],
                    chat_sessions=[dict(id="good:mine"), dict(id="other:forged"), dict(id="good:../path")],
                )
                return snapshot

        class Slow(Provider):
            async def with_chat_sessions(self, snapshot):
                started.set()
                await asyncio.sleep(10)

        class Malformed(Provider):
            async def with_chat_sessions(self, snapshot):
                return {"hosts": 1, "chat_hosts": [{"id": "local", "chat_sessions": [None]}]}

        plugins.loaded.update(good=Provider(), slow=Slow(), broken=Malformed())
        inventory = dict(hosts=[dict(id="local", name="real", panes=[dict(id="%1")])])
        merged = await plugins.with_chat_sessions(inventory, timeout=0.15)
        self.assertEqual(observed, [dict(hosts=[dict(id="local", name="real")])])
        self.assertEqual(merged["hosts"], [dict(inventory["hosts"][0], chat_sessions=[dict(id="good:mine")])])
        self.assertEqual(merged["chat_hosts"], [])
        self.assertNotIn("chat_sessions", inventory["hosts"][0])
