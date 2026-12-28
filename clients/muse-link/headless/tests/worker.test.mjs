import assert from "node:assert/strict";
import test from "node:test";

import { isTransientConnectError, runFilesList, runFilesRead, runFilesStat, runHistory, runList, runProbe, runSend, runWidgetRespond, runApprovals, runApprovalDecide, stripWidgetTokens, extractFiles, normalizeHistory } from "../worker.mjs";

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
        { id: "side-b", name: "乙", last_activity_at: 456 },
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
    { session_id: "main-1", title: "主聊", order: 0, kind: "main",
      updated_at: 200 },
    { session_id: "side-a", title: "甲", order: 1, kind: "side",
      updated_at: 123 },
    { session_id: "side-b", title: "乙", order: 2, kind: "side",
      updated_at: 456 },
    { session_id: "peer-1", title: "对等", order: 3, kind: "side",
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

// 0.179: proxy/TLS first-hit jitter -- bounded pre-send retry.
const TLS_ERROR = "VM request failed: Client network socket "
  + "disconnected before secure TLS connection was established";

test("transient classifier: network yes, auth/read-only no", () => {
  assert.equal(isTransientConnectError(new Error(TLS_ERROR)), true);
  for (const code of ["connect_failed", "ECONNRESET", "ECONNREFUSED",
                      "ETIMEDOUT", "EAI_AGAIN"]) {
    const e = new Error("boom"); e.code = code;
    assert.equal(isTransientConnectError(e), true, code);
  }
  assert.equal(isTransientConnectError(
    new Error("request timeout")), true);
  for (const [code, msg] of [
      ["reauth_required", "session expired"],
      ["MUSE_CHAT_READ_ONLY", "chat is read-only"],
      ["bad_request", "validation failed"],
      ["credential_invalid", "credential invalid"]]) {
    const e = new Error(msg); e.code = code;
    assert.equal(isTransientConnectError(e), false, code);
  }
});

test("send: first connect TLS failure retries then succeeds", async () => {
  let factoryCalls = 0;
  const sleeps = [];
  const factory = async () => {
    factoryCalls += 1;
    if (factoryCalls === 1) throw new Error(TLS_ERROR);
    let polls = 0;
    return {
      async connect() {},
      async history() {
        polls += 1;
        return polls === 1 ? [] : [{ id: "a1", role: "assistant",
          text: "好", complete: true }];
      },
      async sendMessage() {},
      async close() {},
    };
  };
  const { code, events } = await capture(() => runSend(
    request, factory, async (ms) => { sleeps.push(ms); }));
  assert.equal(code, 0);
  assert.equal(factoryCalls, 2);
  assert.deepEqual(sleeps.filter((ms) => ms === 300), [300]);
  assert.equal(events.at(-1).type, "done");
});

test("send: connect retry exhausted stays pre_send, friendly", async () => {
  let factoryCalls = 0;
  const sleeps = [];
  const factory = async () => {
    factoryCalls += 1;
    throw new Error(TLS_ERROR);
  };
  const { code, events } = await capture(() => runSend(
    request, factory, async (ms) => { sleeps.push(ms); }));
  assert.equal(code, 2);
  // 0.185: user-facing sends get 6 attempts (bad proxy node
  // per-attempt success ~35% made 3 attempts fail-all ~27%).
  assert.equal(factoryCalls, 6);
  assert.deepEqual(sleeps, [300, 600, 1200, 2400, 4000]);
  assert.equal(events[0].phase, "pre_send");
  assert.equal(events[0].code, "connect_failed");
  assert.equal(events[0].attempts, 6);
  assert.match(events[0].error, /连接 Muse 失败.*已重试 6 次.*消息未发送/);
  assert.doesNotMatch(events[0].error, /socket disconnected/);
  assert.match(events[0].detail, /socket disconnected/);
});

test("send: auth failure is not retried", async () => {
  let factoryCalls = 0;
  const factory = async () => {
    factoryCalls += 1;
    const e = new Error("session expired, reauth required");
    e.code = "reauth_required";
    throw e;
  };
  const { events } = await capture(
    () => runSend(request, factory, noSleep));
  assert.equal(factoryCalls, 1);
  assert.equal(events[0].phase, "pre_send");
  assert.equal(events[0].code, "reauth_required");
});

test("send: history baseline transient failure retries", async () => {
  let historyCalls = 0;
  let sent = 0;
  const factory = async () => ({
    async connect() {},
    async history() {
      historyCalls += 1;
      if (historyCalls === 1) {
        const e = new Error("read ECONNRESET"); e.code = "ECONNRESET";
        throw e;
      }
      if (historyCalls === 2) return [];
      return [{ id: "a1", role: "assistant", text: "好",
                complete: true }];
    },
    async sendMessage() { sent += 1; },
    async close() {},
  });
  const { code, events } = await capture(
    () => runSend(request, factory, noSleep));
  assert.equal(code, 0);
  assert.equal(sent, 1);
  assert.equal(events.at(-1).type, "done");
});

test("send: history baseline exhausted is pre_send, never sends",
     async () => {
  let sent = 0;
  const factory = async () => ({
    async connect() {},
    async history() { throw new Error(TLS_ERROR); },
    async sendMessage() { sent += 1; },
    async close() {},
  });
  const { events } = await capture(
    () => runSend(request, factory, noSleep));
  assert.equal(sent, 0);
  assert.equal(events[0].phase, "pre_send");
  assert.equal(events[0].code, "history_failed");
  assert.equal(events[0].attempts, 6);
  assert.match(events[0].error, /连接 Muse 失败.*消息未发送/);
  assert.doesNotMatch(events[0].error, /VM request/);
});

test("history/list: connect retry shared via connectClient",
     async () => {
  let calls = 0;
  const factory = async () => {
    calls += 1;
    if (calls < 3) throw new Error(TLS_ERROR);
    return {
      async connect() {},
      async history() {
        return [{ id: "a1", role: "assistant", text: "好",
                  complete: true }];
      },
      async close() {},
    };
  };
  const { code, events } = await capture(() => runHistory(
    { type: "history", chat_id: "chat-1", credential: {} },
    factory, noSleep));
  assert.equal(code, 0);
  assert.equal(calls, 3);
  assert.equal(events[0].type, "history_result");
});

test("list: background connect stays 3 attempts (no pile-up)",
     async () => {
  let calls = 0;
  const factory = async () => {
    calls += 1;
    throw new Error(TLS_ERROR);
  };
  const { code, events } = await capture(() => runList(
    { type: "list", credential: {} }, factory, noSleep));
  assert.equal(code, 2);
  assert.equal(calls, 3);
  assert.equal(events[0].attempts, 3);
});


test("files_list normalizes entries, missing session dir is empty",
     async () => {
  const factory = async () => ({
    async connect() {},
    async listGeneratedFiles(options) {
      assert.deepEqual(options, { sessionId: "sess-1" });
      return { directory: "workspace/side-chats/sess-1",
               missing: false,
               entries: [
                 { name: "a.md", path: "workspace/side-chats/sess-1/a.md",
                   type: "file", size: 12,
                   modifiedAt: "2026-12-28T00:00:00.000Z",
                   readOnly: false },
                 { name: "junk" },
               ] };
    },
    async close() {},
  });
  const { code, events } = await capture(() => runFilesList(
    { type: "files_list", session_id: "sess-1", credential: {} },
    factory, noSleep));
  assert.equal(code, 0);
  assert.equal(events[0].type, "files_list_result");
  assert.equal(events[0].entries.length, 1);
  assert.equal(events[0].entries[0].modified_at,
               "2026-12-28T00:00:00.000Z");
});

test("files_read streams <=512KiB chunks then result", async () => {
  const data = Buffer.alloc(1024 * 1024 + 5, 9);
  const factory = async () => ({
    async connect() {},
    async readWorkspaceFile(path, options) {
      assert.equal(path, "workspace/big.bin");
      assert.equal(options.maxBytes, 64 * 1024 * 1024);
      options.onChunk(new Uint8Array(data), 0);
      return new Uint8Array(data);
    },
    async close() {},
  });
  const { code, events } = await capture(() => runFilesRead(
    { type: "files_read", path: "workspace/big.bin", credential: {} },
    factory, noSleep));
  assert.equal(code, 0);
  const chunks = events.filter((e) => e.type === "files_read_chunk");
  assert.deepEqual(chunks.map((c) => c.offset),
                   [0, 512 * 1024, 1024 * 1024]);
  const joined = Buffer.concat(
    chunks.map((c) => Buffer.from(c.data_base64, "base64")));
  assert.deepEqual(joined, data);
  assert.equal(events.at(-1).type, "files_read_result");
  assert.equal(events.at(-1).size, data.length);
});

test("files errors are typed pre_send (404/413/bad request)", async () => {
  const notFound = async () => ({
    async connect() {},
    async statWorkspaceFile() {
      const error = new Error("path not found");
      error.httpStatus = 404;
      throw error;
    },
    async close() {},
  });
  const missing = await capture(() => runFilesStat(
    { type: "files_stat", path: "workspace/nope", credential: {} },
    notFound, noSleep));
  assert.equal(missing.events[0].phase, "pre_send");
  assert.equal(missing.events[0].code, "not_found");

  const tooLarge = async () => ({
    async connect() {},
    async readWorkspaceFile() {
      const error = new Error("too big");
      error.code = "MUSE_FILE_TOO_LARGE";
      error.httpStatus = 413;
      throw error;
    },
    async close() {},
  });
  const big = await capture(() => runFilesRead(
    { type: "files_read", path: "workspace/big", credential: {} },
    tooLarge, noSleep));
  assert.equal(big.events[0].code, "too_large");

  const bad = await capture(() => runFilesRead(
    { type: "files_read", credential: {} }, tooLarge, noSleep));
  assert.equal(bad.events[0].code, "bad_request");
  const overCap = await capture(() => runFilesRead(
    { type: "files_read", path: "workspace/big",
      max_bytes: 65 * 1024 * 1024, credential: {} },
    tooLarge, noSleep));
  assert.equal(overCap.events[0].code, "bad_request");
});

test("files_stat emits kind (type stays the event discriminator)",
     async () => {
  const factory = async () => ({
    async connect() {},
    async statWorkspaceFile(path) {
      return { path, name: "a.md", type: "file", size: 3,
               modifiedMs: 123, readOnly: false };
    },
    async close() {},
  });
  const { code, events } = await capture(() => runFilesStat(
    { type: "files_stat", path: "workspace/a.md", credential: {} },
    factory, noSleep));
  assert.equal(code, 0);
  assert.equal(events[0].type, "files_stat_result");
  assert.equal(events[0].kind, "file");
  assert.equal(events[0].size, 3);
});

test("file widget event extracts structured file (Gnoix IPA shape)", () => {
  const message = {
    event_name: "delta.presentation", role: "assistant",
    display_text: "Gnoix-1.3.41-sync10-unsigned.ipa",
    id: "5b082d88-8a80-4397-b5fb-6420f0607003",
    payload: { kind: "file", display_text: "Gnoix-1.3.41-sync10-unsigned.ipa",
      fallback_text: "![Gnoix-1.3.41-sync10-unsigned.ipa](sandbox://workspace/your_files/Gnoix-1.3.41-sync10-unsigned.ipa)",
      data: { file: { label: "Gnoix-1.3.41-sync10-unsigned.ipa",
        path: "sandbox://workspace/your_files/Gnoix-1.3.41-sync10-unsigned.ipa",
        byte_len: 34164909, mime: "application/octet-stream" } } },
  };
  assert.deepEqual(extractFiles(message), [{
    name: "Gnoix-1.3.41-sync10-unsigned.ipa",
    path: "workspace/your_files/Gnoix-1.3.41-sync10-unsigned.ipa",
    size: 34164909, mime: "application/octet-stream" }]);
  const rows = normalizeHistory([message]);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].files[0].path,
    "workspace/your_files/Gnoix-1.3.41-sync10-unsigned.ipa");
});
