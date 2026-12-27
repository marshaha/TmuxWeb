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

test("sendChat accepts main ack without is_primary (2026-12-27 fix)", async () => {
  // Main Chat acks do not consistently repeat is_primary.
  const gateway = gatewayWith([], {
    is_thread: false, message_id: "main-message",
  });
  const result = await clientFor(gateway).sendChat("hi", "primary");
  assert.equal(result.sessionId, "primary");
  assert.equal(result.messageId, "main-message");
});

test("sendSideChat stays strict: non-thread ack rejected with details", async () => {
  const gateway = gatewayWith([], {
    is_thread: false, message_id: "x", channel: "peer",
  });
  await assert.rejects(
    clientFor(gateway).sendSideChat("hi", "side-a"),
    (error) => error.code === "MUSE_UNCONFIRMED_SIDE_CHAT"
      && error.details?.expectedKind === "side"
      && error.details?.acknowledgement?.isThread === false
      && error.details?.acknowledgement?.channel === "peer");
});

test("sendChat rejects ack for a different session", async () => {
  const gateway = {
    getDeviceId: () => "node-1",
    getAccountId: () => "personal",
    async sendRequest() {
      return { session_id: "other", is_thread: false, message_id: "x" };
    },
  };
  await assert.rejects(
    clientFor(gateway).sendChat("hi", "primary"),
    (error) => error.code === "MUSE_UNCONFIRMED_SIDE_CHAT");
});
