import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import federation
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
        grant = self.owner.post("/api/relay/grants", json=self.route)
        self.assertEqual(grant.status_code, 201, grant.text)
        self.header = {"Authorization": "Bearer " + grant.json()["token"]}
        self.grant_id = grant.json()["id"]

    def rpc(self, method, params=None, owner=False):
        client = self.owner if owner else self.hub
        return client.post("/mcp", headers={} if owner else self.header, json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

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
        windows.auto_reply = "received"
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
