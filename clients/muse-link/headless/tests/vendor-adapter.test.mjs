import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const { createClient } = require("../vendor/index.cjs");

test("incomplete credential is a pre-send error", () => {
  assert.throws(
    () => createClient({ credential: { cookie: "a=b" } }),
    (error) => error.phase === "pre_send"
      && error.code === "credential_incomplete");
});

test("non-whitelisted gateway host is refused pre-send", () => {
  assert.throws(
    () => createClient({
      credential: {
        accountId: "x", gatewayUrl: "https://evil.example.com",
        vmId: "vm", nodeId: "node", accessToken: "t",
      },
    }),
    (error) => error.phase === "pre_send"
      && error.code === "gateway_not_allowed");
});

test("snake_case account bundle builds a client without connecting", () => {
  const client = createClient({
    credential: {
      account_id: "x",
      gateway_url: "https://vm.metaaivm.com",
      vm_id: "vm", node_id: "node", access_token: "t",
    },
    ingressHost: "hatch.metaaivm.com",
  });
  for (const method of ["connect", "history", "sendMessage",
                        "createSideChat", "listSideChats", "probe",
                        "close"]) {
    assert.equal(typeof client[method], "function", method);
  }
});
