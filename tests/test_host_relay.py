import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import federation
import relay_device
from tests.test_federation import FakeTmux, federation_app, memory_stores


class HostRelayTests(unittest.TestCase):
    def setUp(self):
        self.nodes, grants = memory_stores()
        self.hub_tmux = FakeTmux()
        self.hub = TestClient(federation_app(self.hub_tmux, self.nodes, grants))
        self.owner = TestClient(self.hub.app)
        self.owner.post("/login", data={"password": "unit-test-admin-password"})
        self.children = {}
        self.ids = {}
        for name in ("omen", "windows"):
            store, child_grants = memory_stores()
            backend = FakeTmux()
            http = TestClient(federation_app(backend, store, child_grants))
            http.post("/login", data={"password": "unit-test-admin-password"})
            http.post("/api/fed/policy", json={"input": True})
            token = child_grants.issue("host", ["view", "input"], ["%4"], 600)["token"]
            url = f"http://{name}.invalid"
            self.ids[name] = self.nodes.add(name, name, url, "", token)["id"]
            self.children[url] = (http, backend)
        def route(client, method, path, data=None, headers=None, **kwargs):
            http, _ = self.children[client.base_url]
            response = http.request(method, path, content=data,
                                    headers={"Authorization": "Bearer " + client.token, **(headers or {})})
            if response.status_code in (401, 403):
                raise federation.FederationAccessError("child refused")
            response.raise_for_status()
            return response.json()
        get = patch.object(federation.FedClient, "_get", lambda c, p, timeout=None: route(c, "GET", p))
        call = patch.object(federation.FedClient, "_call", route)
        get.start()
        call.start()
        self.addCleanup(get.stop)
        self.addCleanup(call.stop)
        # Independent child databases may assign different human numbers to the same tmux id.
        self.handles = {}
        for name in self.ids:
            number = federation.FedTransport(self.nodes.by_prefix(name)).list_panes()[0]["number"]
            self.handles[name] = f"{name}#{number}"
        self.route = {"caller": self.handles["omen"], "target": self.handles["windows"]}
        self.device = Ed25519PrivateKey.generate()
        self.public = self.device.public_key().public_bytes_raw().hex()
        self.binding = f"/api/fed/nodes/{self.ids['omen']}/relay-device"
        self.assertEqual(self.owner.post("/api/relay/grants", json=self.route).status_code, 409)
        self.assertEqual(self.owner.put(self.binding, json={"public_key": self.public}).status_code, 200)
        grant = self.owner.post("/api/relay/grants", json=self.route)
        self.assertEqual(grant.status_code, 201, grant.text)
        self.token = grant.json()["token"]
        self.header = {"Authorization": "Bearer " + self.token}
        self.grant_id = grant.json()["id"]

    def rpc(self, method, params=None, owner=False):
        client = self.owner if owner else self.hub
        data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode()
        headers = {"Content-Type": "application/json"} if owner else relay_device.signed_headers(self.device, self.token, data)
        return client.post("/mcp", headers=headers, content=data)

    def tool(self, name, arguments=None, *, error=False, owner=False):
        response = self.rpc("tools/call", {"name": name, "arguments": arguments or {}}, owner)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertEqual(result["isError"], error, result)
        return json.loads(result["content"][0]["text"])

    def test_discovery_cold_routing_and_marked_reply(self):
        target = self.route["target"]
        tools = self.rpc("tools/list").json()["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, {"list_agents", "send_agent", "ask_agent"})
        self.assertEqual(self.tool("list_agents")["agents"], [
            {"target": target, "handle": target, "provider": "codex"}])
        result = self.tool("send_agent", {"target": target, "text": "hello"})
        self.assertTrue(result["submitted"])
        _, windows = self.children["http://windows.invalid"]
        self.assertEqual(windows.sent, [("%4", "hello", True)])
        self.assertFalse(result["return_result"])
        send_schema = next(t for t in tools if t["name"]=="send_agent")["inputSchema"]
        self.assertEqual(send_schema["properties"]["return_result"]["type"],"boolean")
        self.tool("send_agent", {"target":target,"text":"skip","return_result":"false"}, error=True)
        self.assertEqual(len(windows.sent), 1)
        windows.auto_reply = "received"
        receipt = self.tool("send_agent", {"target":target,"text":"finish this","return_result":True})
        self.assertEqual((receipt["return_state"],receipt["reply"]), ("inline","received"))
        self.assertEqual(self.tool("ask_agent", {"target": target, "question": "ready?", "timeout": 5})["reply"],
                         "received")
        self.assertFalse(self.hub_tmux.sent)
        self.assertFalse(self.children["http://omen.invalid"][1].sent)
        agents = self.tool("list_agents", owner=True)["agents"]
        handles = {a["target"]: a["handle"] for a in agents}
        for name, node_id in self.ids.items():
            self.assertEqual(handles[node_id + "~%4"], self.handles[name])
        result = self.tool("send_agent", dict(self.route, text="headless"), owner=True)
        self.assertTrue(result["submitted"])
        self.assertEqual(windows.sent[-1], ("%4", "headless", True))

    def test_local_target_with_independent_grant(self):
        local = self.hub_tmux.panes[0]
        local["pane_pid"] = "9999999"
        number = self.owner.get("/api/panes").json()["panes"][0]["number"]
        target = f"#{number}"
        route = dict(self.route, target=target)
        sibling_token = self.token
        response = self.owner.post("/api/relay/grants", json=route)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertIn("403", self.tool("send_agent", {"target": target, "text": "x"}, error=True)["error"])
        self.token = response.json()["token"]
        self.assertEqual(self.tool("list_agents")["agents"], [
            {"target": target, "handle": target, "provider": "codex"}])
        self.assertIn("403", self.tool("send_agent", {"target": self.route["target"], "text": "x"}, error=True)["error"])
        self.assertTrue(self.tool("send_agent", {"target": target, "text": "hello"})["submitted"])
        self.hub_tmux.auto_reply = "here"
        self.assertEqual(self.tool("ask_agent", {"target": target, "question": "ready?", "timeout": 5})["reply"], "here")
        sent = list(self.hub_tmux.sent)
        local["pane_pid"] = "9999998"
        self.assertIn("409", self.tool("send_agent", {"target": target, "text": "x"}, error=True)["error"])
        self.assertEqual(self.hub_tmux.sent, sent)
        self.owner.delete("/api/relay/grants/" + response.json()["id"])
        self.assertEqual(self.rpc("tools/list").status_code, 401)
        self.token = sibling_token
        self.assertEqual(self.tool("list_agents")["agents"][0]["target"], self.route["target"])
        self.assertEqual(self.owner.post("/api/relay/grants", json=dict(route, target="#99999")).status_code, 404)
        self.assertEqual(self.owner.post("/api/relay/grants", json=dict(route, target="#999999")).status_code, 422)

    def test_grant_boundaries_and_revocation(self):
        target = self.route["target"]
        for name, args in [
            ("send_agent", {"target": self.route["caller"], "text": "x"}),
            ("send_agent", {"target": target, "text": "x", "caller": "%4"}),
            ("ask_agent", {"target": target, "question": "x", "force": True}),
            ("run_command", {}), ("read_agent", {}), ("send_file", {})]:
            self.assertIn("403", self.tool(name, args, error=True)["error"])
        self.assertEqual(self.hub.get("/api/relay/peers", headers=self.header).status_code, 401)
        self.assertEqual(self.hub.post("/api/relay/grants", headers=self.header, json=self.route).status_code, 401)
        http, windows = self.children["http://windows.invalid"]
        http.post("/api/fed/policy", json={"input": False})
        for name, args in [("send_agent", {"text":"denied"}), ("ask_agent", {"question":"denied"})]:
            self.assertIn("403", self.tool(name, dict(args, target=target), error=True)["error"])
        self.assertFalse(windows.sent)
        self.assertEqual(self.owner.delete("/api/relay/grants/" + self.grant_id).status_code, 200)
        self.assertEqual(self.rpc("tools/list").status_code, 401)

    def test_expiry_and_removed_registration(self):
        with patch("federation.time.time", return_value=10**11):
            self.assertEqual(self.rpc("tools/list").status_code, 401)
        self.owner.delete("/api/fed/nodes/" + self.ids["windows"])
        self.nodes.add("windows", "windows", "http://replacement.invalid", "", "unused")
        self.assertEqual(self.rpc("tools/list").status_code, 401)

    def test_binding_blocks_copied_token_and_key_substitution(self):
        visitor = Ed25519PrivateKey.generate()
        foreign_public = visitor.public_key().public_bytes_raw().hex()
        for method, params in [("tools/list", {}), ("tools/call", {"name": "list_agents"}),
                               ("tools/call", {"name": "send_agent", "arguments": {
                                   "target": self.route["target"], "text": "test"}})]:
            data = json.dumps({"id": 1, "method": method, "params": params}).encode()
            for headers in (self.header, relay_device.signed_headers(visitor, self.token, data)):
                self.assertEqual(self.hub.post("/mcp", headers=headers, content=data).status_code, 401)
        self.assertFalse(self.children["http://windows.invalid"][1].sent)
        self.assertEqual(self.hub.put(self.binding, headers=self.header, json={"public_key": foreign_public}).status_code, 401)
        sibling = f"/api/fed/nodes/{self.ids['windows']}/relay-device"
        self.assertEqual(self.owner.put(sibling, json={"public_key": self.public}).status_code, 409)
        # Idempotent binding retains active routes. Rotation revokes even if the old key returns.
        self.owner.put(self.binding, json={"public_key": self.public})
        self.assertEqual(self.rpc("ping").status_code, 200)
        self.owner.put(self.binding, json={"public_key": foreign_public})
        self.owner.put(self.binding, json={"public_key": self.public})
        self.assertEqual(self.rpc("ping").status_code, 401)
        self.assertEqual(self.owner.delete(self.binding).status_code, 200)
        self.assertEqual(self.owner.post("/api/relay/grants", json=self.route).status_code, 409)

    def test_proof_covers_body_time_route_and_single_use(self):
        data = b'{"id":1,"method":"ping"}'
        headers = relay_device.signed_headers(self.device, self.token, data)
        self.assertEqual(self.hub.post("/mcp", headers=headers, content=data+b" ").status_code, 401)
        another = self.owner.post("/api/relay/grants", json=self.route).json()["token"]
        switched = dict(headers, Authorization="Bearer " + another)
        self.assertEqual(self.hub.post("/mcp", headers=switched, content=data).status_code, 401)
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: self.hub.post("/mcp", headers=headers, content=data).status_code, range(2)))
        self.assertEqual(sorted(statuses), [200, 401])
        with patch("relay_device.time.time", return_value=time.time()-120):
            stale = relay_device.signed_headers(self.device, self.token, data)
        self.assertEqual(self.hub.post("/mcp", headers=stale, content=data).status_code, 401)

    def test_existing_bearer_only_grant_and_anonymous_mode(self):
        self.owner.delete(self.binding)
        # Model the row layout installed by 0.31.0.
        legacy = "twrelay_" + "a"*64
        with self.nodes.lock, self.nodes.connection:
            self.nodes.connection.execute("INSERT INTO host_relay_grants(id,digest,caller_node,caller_number,target_node,target_number,expires_at) VALUES(?,?,?,?,?,?,?)",
                ("legacy", federation.hash_secret(legacy), self.ids["omen"], 1, self.ids["windows"], 2, time.time()+600))
        self.assertIsNone(self.nodes.verify_relay(legacy))
        self.owner.put(self.binding, json={"public_key": self.public})
        self.assertIsNone(self.nodes.verify_relay(legacy))
        with patch.dict("os.environ", {"TMUX_WEB_MCP_AUTH": "off"}):
            hub = TestClient(federation_app(FakeTmux(), self.nodes, memory_stores()[1]))
            self.assertEqual(hub.post("/mcp", json={"id":1, "method":"tools/list"}).status_code, 401)

    def test_stdio_signer_to_hub(self):
        class Wire:
            def open(wire, req, timeout):
                result = self.hub.post("/mcp", content=req.data, headers=dict(req.header_items()))
                self.assertEqual(result.status_code, 202 if b"notifications/" in req.data else 200)
                return io.BytesIO(result.content)
        lines = [b'{"jsonrpc":"2.0","id":1,"method":"initialize"}',
                 b'{"jsonrpc":"2.0","method":"notifications/initialized"}',
                 b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"list_agents"}}']
        sink = io.BytesIO()
        relay_device.serve(io.BytesIO(b"\n".join(lines)), sink, Wire(), "https://host.invalid/mcp", self.device, self.token)
        replies = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2])
        listed = json.loads(replies[1]["result"]["content"][0]["text"])
        self.assertEqual(listed["agents"][0]["target"], self.route["target"])
