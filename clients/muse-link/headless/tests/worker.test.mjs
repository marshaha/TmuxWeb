import assert from "node:assert/strict";
import test from "node:test";

import { runProbe, runSend } from "../worker.mjs";

function capture(fn) {
  const lines = [];
  const original = process.stdout.write.bind(process.stdout);
  process.stdout.write = (chunk) => { lines.push(String(chunk)); return true; };
  return Promise.resolve()
    .then(fn)
    .finally(() => { process.stdout.write = original; })
    .then((code) => ({
      code,
      events: lines.join("").trim().split("\n").filter(Boolean)
        .map((line) => JSON.parse(line)),
    }));
}

const noSleep = async () => {};
const request = {
  type: "send", id: "1", chat_id: "chat-1", text: "hello",
  credential: { cookie: "a=b" }, poll_ms: 1, stable_polls: 2,
};

test("missing core is a pre-send failure (hook fallback)", async () => {
  const { code, events } = await capture(
    () => runSend(request, null, noSleep));
  assert.equal(code, 2);
  assert.equal(events[0].phase, "pre_send");
  assert.equal(events[0].code, "core_missing");
});

test("non-whitelisted ingress is refused pre-send", async () => {
  const { events } = await capture(() => runSend(
    { ...request, ingress_host: "evil.example.com" },
    async () => ({}), noSleep));
  assert.equal(events[0].phase, "pre_send");
  assert.equal(events[0].code, "ingress_not_allowed");
});

test("history capture streams deltas then done", async () => {
  let polls = 0;
  const factory = async () => ({
    async connect() {},
    async history() {
      polls += 1;
      if (polls === 1) {
        return [{ id: "old", role: "assistant", text: "旧回复",
                  complete: true }];
      }
      if (polls === 2) {
        return [{ id: "old", role: "assistant", text: "旧回复" },
                { id: "new", role: "assistant", text: "你" }];
      }
      return [{ id: "old", role: "assistant", text: "旧回复" },
              { id: "new", role: "assistant", text: "你好",
                complete: true }];
    },
    async sendMessage(chatId, text) {
      assert.equal(chatId, "chat-1");
      assert.equal(text, "hello");
    },
    async close() {},
  });
  const { code, events } = await capture(
    () => runSend(request, factory, noSleep));
  assert.equal(code, 0);
  assert.deepEqual(events.map((e) => e.type),
                   ["sent", "delta", "delta", "done"]);
  assert.equal(events.at(-1).text, "你好");
});

test("ambiguous send failure is post-send (no fallback)", async () => {
  const factory = async () => ({
    async history() { return []; },
    async sendMessage() { throw new Error("socket reset"); },
    async close() {},
  });
  const { events } = await capture(
    () => runSend(request, factory, noSleep));
  assert.equal(events[0].phase, "post_send");
});

test("core-marked pre-send failure stays pre-send", async () => {
  const factory = async () => ({
    async history() { return []; },
    async sendMessage() {
      const error = new Error("reauth required");
      error.phase = "pre_send";
      throw error;
    },
    async close() {},
  });
  const { events } = await capture(
    () => runSend(request, factory, noSleep));
  assert.equal(events[0].phase, "pre_send");
});

test("probe without core reports core_missing", async () => {
  const { events } = await capture(
    () => runProbe({ type: "probe", credential: {} }, null));
  assert.equal(events[0].state, "core_missing");
});

test("chat.history event shape (message.assistant) is captured", async () => {
  let polls = 0;
  const factory = async () => ({
    async history() {
      polls += 1;
      if (polls === 1) return [];
      return [
        { id: "u1", type: "message.user", text: "hello" },
        { id: "a1", type: "message.assistant", text: "原型OK",
          complete: true },
      ];
    },
    async sendMessage() {},
    async close() {},
  });
  const { code, events } = await capture(
    () => runSend(request, factory, noSleep));
  assert.equal(code, 0);
  assert.equal(events.at(-1).type, "done");
  assert.equal(events.at(-1).text, "原型OK");
});

test("vendored-core history shape (event_name/display_text) is captured", async () => {
  // Live shape 2026-12-26: event_name + display_text +
  // payload.{content,status:"completed"}; text/content absent.
  let polls = 0;
  const factory = async () => ({
    async history() {
      polls += 1;
      if (polls === 1) return [];
      return [
        { id: "u1", event_name: "message.user", role: "user",
          display_text: "hello", payload: { content: "hello" } },
        { id: "a1", event_name: "message.assistant", role: "assistant",
          display_text: "vendorOK",
          payload: { content: "vendorOK", status: "completed" } },
      ];
    },
    async sendMessage() {},
    async close() {},
  });
  const { code, events } = await capture(
    () => runSend(request, factory, noSleep));
  assert.equal(code, 0);
  assert.equal(events.at(-1).type, "done");
  assert.equal(events.at(-1).text, "vendorOK");
});
