import assert from "node:assert/strict";
import test from "node:test";

import { runHistory, runList, runProbe, runSend, runWidgetRespond, runApprovals, runApprovalDecide, stripWidgetTokens } from "../worker.mjs";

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

test("list normalizes sessions and drops junk rows", async () => {
  const factory = async () => ({
    async connect() {},
    async listChats() {
      return [
        { session_id: "main-1", title: "主聊", is_primary: true,
          is_thread: false, updated_at: 200 },
        { session_id: "side-a", title: "甲", updated_at: 123 },
        { id: "side-b", name: "乙" },
        { session_id: "peer-1", title: "对等", can_send_messages: false,
          read_only_reason: "peer", channel: "peer" },
        { session_id: "side-a", title: "重复" },
        { title: "无 id" },
        "junk",
      ];
    },
    async close() {},
  });
  const { code, events } = await capture(
    () => runList({ type: "list", credential: {} }, factory));
  assert.equal(code, 0);
  assert.equal(events[0].type, "list_result");
  assert.deepEqual(events[0].sessions, [
    { session_id: "main-1", title: "主聊", kind: "main",
      updated_at: 200 },
    { session_id: "side-a", title: "甲", kind: "side",
      updated_at: 123 },
    { session_id: "side-b", title: "乙", kind: "side" },
    { session_id: "peer-1", title: "对等", kind: "side",
      can_send_messages: false, read_only: true,
      read_only_reason: "peer", channel: "peer" },
  ]);
});

test("list refuses non-whitelisted ingress and missing core", async () => {
  const bad = await capture(() => runList(
    { type: "list", credential: {}, ingress_host: "evil.example.com" },
    async () => ({})));
  assert.equal(bad.events[0].phase, "pre_send");
  assert.equal(bad.events[0].code, "ingress_not_allowed");
  const missing = await capture(
    () => runList({ type: "list", credential: {} }, null));
  assert.equal(missing.events[0].code, "core_missing");
});

test("history normalizes roles/text and skips non-chat events", async () => {
  const factory = async () => ({
    async connect() {},
    async history(chatId) {
      assert.equal(chatId, "chat-9");
      return [
        { id: "u1", event_name: "message.user", role: "user",
          display_text: "问", payload: { content: "问" } },
        { id: "a1", event_name: "message.assistant", role: "assistant",
          display_text: "答",
          payload: { content: "答", status: "completed" } },
        { id: "s1", event_name: "system.note", role: "system",
          display_text: "忽略" },
        { id: "a2", event_name: "message.assistant", display_text: "" },
      ];
    },
    async close() {},
  });
  const { code, events } = await capture(() => runHistory(
    { type: "history", chat_id: "chat-9", credential: {} }, factory));
  assert.equal(code, 0);
  assert.equal(events[0].type, "history_result");
  assert.equal(events[0].chat_id, "chat-9");
  assert.deepEqual(events[0].messages, [
    { id: "u1", role: "user", text: "问", complete: false },
    { id: "a1", role: "assistant", text: "答",
      status: "completed", complete: true },
  ]);
});

test("history without chat_id is a pre-send bad request", async () => {
  const { code, events } = await capture(
    () => runHistory({ type: "history", credential: {} }, async () => ({})));
  assert.equal(code, 2);
  assert.equal(events[0].code, "bad_request");
});

test("create send skips the history baseline", async () => {
  let historyCalls = 0;
  const factory = async () => ({
    async connect() {},
    async history() {
      historyCalls += 1;
      if (historyCalls === 1) throw new Error("chat not found");
      return [{ id: "a1", role: "assistant", text: "新对话回复",
                complete: true }];
    },
    async sendMessage(chatId, text) {
      assert.equal(chatId, "fresh-uuid");
      assert.equal(text, "第一句");
    },
    async close() {},
  });
  const { code, events } = await capture(() => runSend(
    { ...request, chat_id: "fresh-uuid", text: "第一句",
      create: true }, factory, noSleep));
  assert.equal(code, 0);
  assert.deepEqual(events.map((e) => e.type), ["sent", "delta", "done"]);
  assert.equal(events.at(-1).text, "新对话回复");
});


test("history strips widget token and surfaces option widget", async () => {
  const factory = async () => ({
    async connect() {},
    async history() {
      return [
        { id: "a1", event_name: "message.assistant", role: "assistant",
          display_text: "想吃热乎的还是随便对付一口？\n[[hatch_widget:widget-1]]",
          payload: { content: "想吃热乎的还是随便对付一口？",
            status: "completed",
            widgets: [{ kind: "option", widget_id: "widget-1",
              data: JSON.stringify({ options: ["帮我找附近吃的", "给我几个外卖灵感"] }),
              state: { version: 0, data: {} } }] } },
        { id: "a2", event_name: "message.assistant", role: "assistant",
          display_text: "[[hatch_widget:widget-2]]",
          payload: { widgets: [{ kind: "html", widget_id: "widget-2" }] } },
        { id: "a3", event_name: "message.assistant", role: "assistant",
          display_text: "旧形状 [[hatch_widget:widget-3]]", payload: {} },
      ];
    },
    async close() {},
  });
  const { code, events } = await capture(() => runHistory(
    { type: "history", chat_id: "chat-9", credential: {} }, factory));
  assert.equal(code, 0);
  const msgs = events[0].messages;
  assert.equal(msgs[0].text, "想吃热乎的还是随便对付一口？");
  assert.deepEqual(msgs[0].widgets, [{
    kind: "option", widget_id: "widget-1",
    options: ["帮我找附近吃的", "给我几个外卖灵感"],
    status: "pending", selected_text: null, selected_index: null }]);
  assert.equal(msgs[1].text, "");
  assert.deepEqual(msgs[1].widgets,
    [{ kind: "html", widget_id: "widget-2", unknown: true }]);
  assert.equal(msgs[2].text, "旧形状");
  assert.deepEqual(msgs[2].widgets,
    [{ kind: "unknown", widget_id: "", unknown: true }]);
  assert.equal(stripWidgetTokens("a [[hatch_widget:x]] b"), "a  b");
});

test("widget respond runs core interaction and reports selected", async () => {
  let seen = null;
  const factory = async () => ({
    async connect() {},
    async respondInteraction(chatId, response) {
      seen = { chatId, response };
      return { status: "selected", selectedText: "帮我找附近吃的",
               optionIndex: 0 };
    },
    async close() {},
  });
  const { code, events } = await capture(() => runWidgetRespond(
    { type: "widget_respond", chat_id: "chat-9", widget_id: "widget-1",
      option_index: 0, assistant_message_id: "a1", credential: {} },
    factory));
  assert.equal(code, 0);
  assert.deepEqual(seen, { chatId: "chat-9", response: {
    widgetId: "widget-1", optionIndex: 0, assistantMessageId: "a1" } });
  assert.equal(events[0].type, "widget_result");
  assert.equal(events[0].selected_text, "帮我找附近吃的");
});

test("widget respond unconfirmed is post_send, bad request pre_send", async () => {
  const factory = async () => ({
    async connect() {},
    async respondInteraction() {
      const e = new Error("未确认"); e.code = "MUSE_UNCONFIRMED_INTERACTION";
      throw e;
    },
    async close() {},
  });
  const un = await capture(() => runWidgetRespond(
    { type: "widget_respond", chat_id: "c", widget_id: "w",
      option_index: 1, credential: {} }, factory));
  assert.equal(un.events[0].phase, "post_send");
  const bad = await capture(() => runWidgetRespond(
    { type: "widget_respond", chat_id: "c", credential: {} }, factory));
  assert.equal(bad.events[0].phase, "pre_send");
  assert.equal(bad.events[0].code, "bad_request");
});


test("approvals list normalizes pending rows", async () => {
  const factory = async () => ({
    async connect() {},
    async listApprovals() {
      return { pending: [{
        approvalId: "ap-1", status: "pending",
        decisionOptions: ["allow_once", "deny"],
        host: "example.com", method: "GET", path: "/x",
        purposeSummary: "访问示例站", isActionable: true }],
        recent: [] };
    },
    async close() {},
  });
  const { code, events } = await capture(() => runApprovals(
    { type: "approvals", credential: {} }, factory));
  assert.equal(code, 0);
  assert.equal(events[0].pending[0].approval_id, "ap-1");
  assert.deepEqual(events[0].pending[0].decision_options,
    ["allow_once", "deny"]);
  assert.equal(events[0].pending[0].purpose, "访问示例站");
});

test("approval decide reports status, unconfirmed is post_send", async () => {
  const okFactory = async () => ({
    async connect() {},
    async decideApproval(id, decision) {
      assert.equal(id, "ap-1"); assert.equal(decision, "deny");
      return { status: "denied" };
    },
    async close() {},
  });
  const ok = await capture(() => runApprovalDecide(
    { type: "approval_decide", approval_id: "ap-1",
      decision: "deny", credential: {} }, okFactory));
  assert.equal(ok.events[0].status, "denied");
  const badFactory = async () => ({
    async connect() {},
    async decideApproval() {
      const e = new Error("未确认");
      e.code = "MUSE_UNCONFIRMED_APPROVAL"; throw e;
    },
    async close() {},
  });
  const un = await capture(() => runApprovalDecide(
    { type: "approval_decide", approval_id: "ap-1",
      decision: "allow_once", credential: {} }, badFactory));
  assert.equal(un.events[0].phase, "post_send");
});


test("history keeps incomplete assistant as status marker", async () => {
  const factory = async () => ({
    async connect() {},
    async history() {
      return [
        { id: "u1", event_name: "message.user", role: "user",
          display_text: "查一下", payload: { content: "查一下" } },
        { id: "a1", event_name: "message.assistant", role: "assistant",
          display_text: "",
          payload: { content: "", status: "streaming",
                     tool: { name: "web_search" } } },
      ];
    },
    async close() {},
  });
  const { events } = await capture(() => runHistory(
    { type: "history", chat_id: "chat-9", credential: {} }, factory));
  const last = events[0].messages.at(-1);
  assert.equal(last.status, "streaming");
  assert.equal(last.complete, false);
  assert.equal(last.tool, "web_search");
});

test("send done carries option widgets + remote_id (no sync wait)", async () => {
  let polls = 0;
  const factory = async () => ({
    async history() {
      polls += 1;
      if (polls === 1) return [];
      return [{ id: "a1", event_name: "message.assistant",
        role: "assistant",
        display_text: "挑一个。\n[[hatch_widget:widget-1]]",
        payload: { status: "completed", widgets: [{
          kind: "option", widget_id: "widget-1",
          data: JSON.stringify({ options: ["牛肉面", "麻辣烫"] }),
          state: JSON.stringify({ version: 0, data: {} }),
        }] } }];
    },
    async sendMessage() {},
    async close() {},
  });
  const { code, events } = await capture(
    () => runSend(request, factory, noSleep));
  assert.equal(code, 0);
  const done = events.at(-1);
  assert.equal(done.type, "done");
  assert.equal(done.text, "挑一个。");
  assert.equal(done.remote_id, "a1");
  assert.deepEqual(done.widgets[0].options, ["牛肉面", "麻辣烫"]);
});

test("send waits widget grace when payload lags token", async () => {
  // 0.176: text completed with only the [[hatch_widget:]] token;
  // payload.widgets attached two polls later. Done must carry
  // the real options, not settle minutes before a sync.
  let polls = 0;
  const factory = async () => ({
    async history() {
      polls += 1;
      if (polls === 1) return [];
      const base = { id: "a1", event_name: "message.assistant",
        role: "assistant",
        display_text: "挑一个。\n[[hatch_widget:widget-1]]" };
      if (polls < 4) {
        return [{ ...base, payload: { status: "completed" } }];
      }
      return [{ ...base, payload: { status: "completed", widgets: [{
        kind: "option", widget_id: "widget-1",
        data: JSON.stringify({ options: ["牛肉面", "麻辣烫"] }),
        state: JSON.stringify({ version: 0, data: {} }),
      }] } }];
    },
    async sendMessage() {},
    async close() {},
  });
  const { code, events } = await capture(
    () => runSend(request, factory, noSleep));
  assert.equal(code, 0);
  const done = events.at(-1);
  assert.equal(done.type, "done");
  assert.deepEqual(done.widgets[0].options, ["牛肉面", "麻辣烫"]);
});
