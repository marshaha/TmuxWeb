"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { createClient } = require("../muse-side-chat.js");

function makeGateway(sessions = []) {
  const calls = [];

  return {
    calls,
    async sendRequest(method, params, options) {
      calls.push({ method, params, options });

      if (method === "sessions.list") {
        return { sessions };
      }

      if (method === "chat.stream") {
        return {
          channel: "main",
          is_thread: true,
          message_id: "message-test",
          reply_to_message_id: "message-test",
          session_id: params.session_id,
        };
      }

      throw new Error(`Unexpected method: ${method}`);
    },
  };
}

function context(gateway, nodeId = "device-a", extra = {}) {
  return { gateway, nodeId, ...extra };
}

test("createSideChat 创建新 ID，并保护核心路由字段", async () => {
  const gateway = makeGateway();
  const client = createClient({
    resolveContext: () => context(gateway),
    createSessionId: () => "session-new",
  });

  const requestOptions = { signal: "signal-test" };
  const result = await client.createSideChat("  hello  ", {
    extraParams: {
      capabilities: ["test"],
      items: [],
      node_id: "wrong-device",
      session_id: "wrong-session",
    },
    requestOptions,
  });

  assert.equal(result.sessionId, "session-new");
  assert.equal(result.messageId, "message-test");
  assert.equal(gateway.calls.length, 1);
  assert.deepEqual(gateway.calls[0], {
    method: "chat.stream",
    params: {
      capabilities: ["test"],
      items: [{ type: "text", text: "  hello  " }],
      node_id: "device-a",
      session_id: "session-new",
    },
    options: requestOptions,
  });
});

test("sendSideChat 使用调用者指定的现有旁聊 ID", async () => {
  const gateway = makeGateway();
  const client = createClient({
    resolveContext: () => context(gateway),
  });

  const result = await client.sendSideChat("follow up", "session-existing");

  assert.equal(result.sessionId, "session-existing");
  assert.deepEqual(gateway.calls[0].params, {
    items: [{ type: "text", text: "follow up" }],
    node_id: "device-a",
    session_id: "session-existing",
  });
});

test("listSideChats 只返回非主会话的 thread，并传递归档参数", async () => {
  const sessions = [
    { session_id: "side-a", is_thread: true, is_primary: false },
    { session_id: "primary", is_thread: true, is_primary: true },
    { session_id: "not-thread", is_thread: false, is_primary: false },
    { session_id: "side-b", is_thread: true, is_primary: false },
  ];
  const gateway = makeGateway(sessions);
  const client = createClient({
    resolveContext: () => context(gateway),
  });

  const result = await client.listSideChats({ view: "archived" });

  assert.deepEqual(result.map((item) => item.session_id), ["side-a", "side-b"]);
  assert.deepEqual(gateway.calls[0].params, {
    include_peer_sidechats: true,
    view: "archived",
  });
});

test("sendChat 接受 Main Chat 的非 thread 回执", async () => {
  const gateway = makeGateway();
  gateway.sendRequest = async (method, params, options) => {
    gateway.calls.push({ method, params, options });
    return { is_thread: false, is_primary: true,
             message_id: "main-message", session_id: params.session_id };
  };
  const client = createClient({ resolveContext: () => context(gateway) });
  const result = await client.sendChat("main follow up", "primary");
  assert.equal(result.sessionId, "primary");
  assert.equal(result.messageId, "main-message");
});

test("listChats 返回 Main Chat 和 Side Chat，排除其他记录", async () => {
  const sessions = [
    { session_id: "side-a", is_thread: true, is_primary: false },
    { session_id: "primary", is_thread: false, is_primary: true },
    { session_id: "not-chat", is_thread: false, is_primary: false },
  ];
  const gateway = makeGateway(sessions);
  const client = createClient({ resolveContext: () => context(gateway) });
  const result = await client.listChats({ view: "active" });
  assert.deepEqual(result.map((item) => item.session_id),
                   ["side-a", "primary"]);
});

test("上下文在每次调用前重新解析，避免缓存旧网关", async () => {
  const firstGateway = makeGateway();
  const secondGateway = makeGateway();
  let currentGateway = firstGateway;

  const client = createClient({
    resolveContext: () => context(currentGateway),
    createSessionId: () => "session-dynamic",
  });

  await client.createSideChat("first");
  currentGateway = secondGateway;
  await client.sendSideChat("second", "session-dynamic");

  assert.equal(firstGateway.calls.length, 1);
  assert.equal(secondGateway.calls.length, 1);
});

test("设备绑定不一致时阻止请求", async () => {
  const gateway = makeGateway();
  const client = createClient({
    resolveContext: () => context(gateway, "device-b"),
    expectedNodeId: "device-a",
  });

  await assert.rejects(
    client.sendSideChat("must not send", "session-a"),
    { code: "MUSE_CONTEXT_MISMATCH" },
  );
  assert.equal(gateway.calls.length, 0);
});

test("应用账号校验失败时阻止请求", async () => {
  const gateway = makeGateway();
  const client = createClient({
    resolveContext: () => context(gateway, "device-a", { accountId: "account-b" }),
    validateContext(current) {
      if (current.accountId !== "account-a") {
        const error = new Error("wrong account");
        error.code = "APP_ACCOUNT_MISMATCH";
        throw error;
      }
    },
  });

  await assert.rejects(
    client.sendSideChat("must not send", "session-a"),
    { code: "APP_ACCOUNT_MISMATCH" },
  );
  assert.equal(gateway.calls.length, 0);
});

test("确认响应异常时不自动重试", async () => {
  const gateway = makeGateway();
  gateway.sendRequest = async (method, params) => ({
    is_thread: false,
    session_id: params.session_id,
  });
  gateway.calls = [];
  const originalSend = gateway.sendRequest;
  gateway.sendRequest = async (...args) => {
    gateway.calls.push(args);
    return originalSend(...args);
  };

  const client = createClient({
    resolveContext: () => context(gateway),
    createSessionId: () => "session-uncertain",
  });

  await assert.rejects(
    client.createSideChat("uncertain"),
    { code: "MUSE_UNCONFIRMED_SIDE_CHAT" },
  );
  assert.equal(gateway.calls.length, 1);
});

test("空文本在解析账号上下文和发送前即被拒绝", async () => {
  let resolved = false;
  const client = createClient({
    resolveContext: () => {
      resolved = true;
      return context(makeGateway());
    },
  });

  await assert.rejects(client.createSideChat("   "), TypeError);
  assert.equal(resolved, false);
});

test("waitForReply 经 history 候选方法捕获 assistant 回复", async () => {
  const gateway = {
    async sendRequest(method, params) {
      if (method === "sessions.history") {
        assert.equal(params.session_id, "s1");
        return { messages: [
          { id: "m1", role: "user", text: "hi" },
          { id: "m2", speaker: "assistant",
            items: [{ type: "text", text: "pong" }] },
        ] };
      }
      throw new Error("unknown method");
    },
  };
  const client = createClient({ resolveContext: () => context(gateway) });
  const reply = await client.waitForReply("s1",
    { afterMessageId: "m1", timeoutMs: 1000, pollMs: 10 });
  assert.equal(reply.method, "sessions.history");
  assert.equal(reply.text, "pong");
});

test("probeGateway 只报方法名不泄凭据", async () => {
  const gateway = makeGateway();
  gateway.subscribe = () => {};
  const client = createClient({ resolveContext: () => context(gateway) });
  const probe = await client.probeGateway();
  assert.equal(probe.hasSendRequest, true);
  assert.equal(probe.hasNodeId, true);
  assert.ok(probe.gatewayFunctions.includes("subscribe"));
});
