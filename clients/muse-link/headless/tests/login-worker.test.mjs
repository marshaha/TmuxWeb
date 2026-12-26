import assert from "node:assert/strict";
import test from "node:test";

import { runLoginWorker } from "../login-worker.mjs";

async function* lines(...rows) {
  for (const row of rows) yield row;
}

test("start -> stage/need_otp -> otp -> done, diagnostics filtered",
  async () => {
    const events = [];
    let seen;
    const code = await runLoginWorker({
      lines: lines(
        JSON.stringify({
          type: "start", identifier: "person@example.test",
          account_id: "acct-1", proxy: "http://127.0.0.1:7890",
          chrome_path: "/fake/chrome", timeout_ms: 60000,
        }),
        JSON.stringify({ type: "otp", code: "123456" }),
      ),
      emit: (event) => events.push(event),
      loginImpl: async (options) => {
        seen = options;
        options.onEvent({ stage: "open-login" });
        // Navigation/http diagnostics must not leave the worker.
        options.onEvent({ stage: "http", url: "https://muse.ai/x",
                          status: 200 });
        options.onEvent({ stage: "waiting-code", attempt: 1 });
        const otp = await options.prompt("验证码: ");
        assert.equal(otp, "123456");
        return { kind: "muse-session-export", accountId: "acct-1",
                 nodeId: "node-1", cookies: [] };
      },
    });
    assert.equal(code, 0);
    assert.equal(seen.identifier, "person@example.test");
    assert.equal(seen.accountId, "acct-1");
    assert.equal(seen.proxyUrl, "http://127.0.0.1:7890");
    assert.equal(seen.chromePath, "/fake/chrome");
    assert.equal(seen.timeoutMs, 60000);
    assert.deepEqual(events.map((e) => e.type),
                     ["stage", "stage", "need_otp", "done"]);
    assert.equal(events[2].attempt, 1);
    assert.equal(events[3].credential.nodeId, "node-1");
    // The identifier never appears on stdout.
    assert.equal(JSON.stringify(events)
      .includes("person@example.test"), false);
  });

test("rejected code prompts again with the next attempt", async () => {
  const events = [];
  const answers = [];
  const code = await runLoginWorker({
    lines: lines(
      JSON.stringify({ identifier: "person@example.test" }),
      JSON.stringify({ type: "otp", code: "000000" }),
      "123456",
    ),
    emit: (event) => events.push(event),
    loginImpl: async (options) => {
      answers.push(await options.prompt("验证码: "));
      answers.push(await options.prompt("验证码: "));
      return { kind: "muse-session-export", cookies: [] };
    },
  });
  assert.equal(code, 0);
  assert.deepEqual(answers, ["000000", "123456"]);
  assert.deepEqual(
    events.filter((e) => e.type === "need_otp")
      .map((e) => e.attempt), [1, 2]);
});

test("error text is scrubbed of identifier and code", async () => {
  const events = [];
  const code = await runLoginWorker({
    lines: lines(
      JSON.stringify({ identifier: "person@example.test" }),
      JSON.stringify({ type: "otp", code: "123456" }),
    ),
    emit: (event) => events.push(event),
    loginImpl: async (options) => {
      await options.prompt("验证码: ");
      const error = new Error(
        "login failed for person@example.test with 123456");
      error.code = "MUSE_HEADLESS_LOGIN_FAILED";
      error.details = { stage: "waiting-auth",
                        page: { text: "person@example.test" } };
      throw error;
    },
  });
  assert.equal(code, 2);
  const failure = events.at(-1);
  assert.equal(failure.type, "error");
  assert.equal(failure.code, "MUSE_HEADLESS_LOGIN_FAILED");
  assert.equal(failure.stage, "waiting-auth");
  const text = JSON.stringify(events);
  assert.equal(text.includes("person@example.test"), false);
  assert.equal(text.includes("123456"), false);
});

test("bad start line is a named error, core never runs", async () => {
  const events = [];
  const code = await runLoginWorker({
    lines: lines("not json"),
    emit: (event) => events.push(event),
    loginImpl: async () => { throw new Error("must not run"); },
  });
  assert.equal(code, 2);
  assert.equal(events[0].code, "bad_request");
});
