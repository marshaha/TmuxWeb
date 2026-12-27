import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const { createClient } = require("../vendor/muse-side-chat.js");

// Main-chat support re-vendored 2026-12-27: listChats returns the
// primary (non-thread) main chat beside side chats, and sendChat
// accepts the main chat's non-thread ack.  Fakes only -- no account
// or session data.
function gatewayWith(sessions, ack) {
  const calls = [];
  return {
    calls,
    getDeviceId: () => "node-1",
    getAccountId: () => "personal",
    async sendRequest(method, params, options) {
      calls.push({ method, params, options });
      if (method === "sessions.list") return { sessions };
      if (method === "chat.stream") {
        return { ...ack, session_id: params.session_id };
      }
      throw new Error(`unexpected method ${method}`);
    },
  };
}

function clientFor(gateway) {
  return createClient({
    expectedNodeId: "node-1",
    resolveContext: () => ({
      gateway, nodeId: "node-1", accountId: "personal",
    }),
  });
}

test("listChats returns main + side, drops non-chat rows", async () => {
  const gateway = gatewayWith([
    { session_id: "primary", is_thread: false, is_primary: true },
    { session_id: "side-a", is_thread: true, is_primary: false },
    { session_id: "not-chat", is_thread: false, is_primary: false },
  ]);
  const rows = await clientFor(gateway).listChats({ view: "active" });
  assert.deepEqual(rows.map((r) => r.session_id),
                   ["primary", "side-a"]);
  assert.deepEqual(gateway.calls[0].params,
                   { include_peer_sidechats: true, view: "active" });
});

test("listSideChats alias stays side-only", async () => {
  const gateway = gatewayWith([
    { session_id: "primary", is_thread: false, is_primary: true },
    { session_id: "side-a", is_thread: true, is_primary: false },
  ]);
  const rows = await clientFor(gateway).listSideChats();
  assert.deepEqual(rows.map((r) => r.session_id), ["side-a"]);
});

test("sendChat accepts the main chat non-thread ack", async () => {
  const gateway = gatewayWith([], {
    is_thread: false, is_primary: true, message_id: "main-message",
  });
  const result = await clientFor(gateway)
    .sendChat("main follow up", "primary");
  assert.equal(result.sessionId, "primary");
  assert.equal(result.messageId, "main-message");
  assert.deepEqual(gateway.calls[0].params, {
    items: [{ type: "text", text: "main follow up" }],
    node_id: "node-1",
    session_id: "primary",
  });
});

test("sendChat still rejects a non-primary non-thread ack", async () => {
  const gateway = gatewayWith([], {
    is_thread: false, is_primary: false, message_id: "x",
  });
  await assert.rejects(
    clientFor(gateway).sendChat("hi", "not-chat"),
    (error) => error.code === "MUSE_UNCONFIRMED_SIDE_CHAT");
});
