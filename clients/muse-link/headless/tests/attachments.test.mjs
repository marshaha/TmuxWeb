import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { normalizeAttachments, runSend } from "../worker.mjs";

const require = createRequire(import.meta.url);
const { createClient } = require("../vendor/muse-side-chat.js");
const { prepareNodeAttachments } =
  require("../vendor/muse-attachments.cjs");
const adapter = require("../vendor/index.cjs");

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

test("worker passes staged attachments and allows empty text", async () => {
  let seen = null;
  let polls = 0;
  const factory = async () => ({
    async connect() {},
    async history() {
      polls += 1;
      return polls === 1 ? []
        : [{ id: "a1", role: "assistant", text: "看到了",
             complete: true }];
    },
    async sendMessage(chatId, text, attachments) {
      seen = { chatId, text, attachments };
    },
    async close() {},
  });
  const { code, events } = await capture(() => runSend({
    type: "send", id: "1", chat_id: "chat-1", text: "  ",
    credential: {}, poll_ms: 1, stable_polls: 1,
    attachments: [{ path: "/data/attachments/s/a.bin",
                    filename: "截图.png", mime: "image/png",
                    junk: "dropped" }],
  }, factory, noSleep));
  assert.equal(code, 0);
  assert.equal(events.at(-1).type, "done");
  assert.deepEqual(seen, {
    chatId: "chat-1", text: "",
    attachments: [{ path: "/data/attachments/s/a.bin",
                    filename: "截图.png", mime: "image/png" }],
  });
});

test("malformed attachments fail pre-send before connecting", async () => {
  let factoryCalled = false;
  const factory = async () => { factoryCalled = true; return {}; };
  for (const attachments of ["nope", [{ filename: "x" }],
                             Array(9).fill({ path: "/tmp/x" })]) {
    const { code, events } = await capture(() => runSend({
      type: "send", id: "1", chat_id: "c", text: "hi",
      credential: {}, attachments,
    }, factory, noSleep));
    assert.equal(code, 2);
    assert.equal(events[0].phase, "pre_send");
    assert.equal(events[0].code, "bad_attachments");
  }
  assert.equal(factoryCalled, false);
  assert.deepEqual(normalizeAttachments(undefined), []);
});

test("adapter maps HEIC to file_ref and rejects bad shapes pre-send", () => {
  const [heic, note] = adapter.normalizeAttachments([
    { path: "/tmp/a.bin", filename: "a.heic", mime: "image/heic" },
    { path: "/tmp/b.bin", filename: "n.txt", mime: "text/plain" },
  ]);
  assert.equal(heic.kind, "image");
  assert.equal(heic.requiresFileRef, true);
  assert.equal(note.kind, "file");
  assert.equal(note.requiresFileRef, undefined);
  assert.throws(() => adapter.normalizeAttachments([{ filename: "x" }]),
    (error) => error.phase === "pre_send"
      && error.code === "bad_attachments");
});

// Fake Noise gateway speaking fs.* + chat.stream, recording calls.
function fakeGateway() {
  const calls = [];
  const files = new Map();
  return {
    calls, files,
    getDeviceId: () => "node-1",
    getAccountId: () => "personal",
    async sendRequest(method, params) {
      calls.push({ method, params });
      if (method === "fs.write") {
        const content = Buffer.from(params.data_base64, "base64");
        const previous = params.append ? files.get(params.path) : null;
        files.set(params.path, previous
          ? Buffer.concat([previous, content]) : content);
        return { ok: true };
      }
      if (method === "fs.stat") {
        const content = files.get(params.path);
        if (!content) {
          const error = new Error("not found");
          error.httpStatus = 404;
          throw error;
        }
        return { path: params.path, kind: "file", size: content.length };
      }
      if (method === "fs.rename") {
        files.set(params.destination, files.get(params.source));
        files.delete(params.source);
        return { ok: true };
      }
      if (method === "fs.delete") {
        files.delete(params.path);
        return { ok: true };
      }
      if (method === "chat.stream") {
        return { is_thread: true, session_id: params.session_id,
                 message_id: "m1", reply_to_message_id: "m1" };
      }
      throw new Error(`unexpected method ${method}`);
    },
  };
}

function coreClient(gateway) {
  return createClient({
    expectedNodeId: "node-1",
    prepareAttachments: prepareNodeAttachments,
    resolveContext: () => ({
      gateway, nodeId: "node-1", accountId: "personal",
    }),
  });
}

test("small file inlines beside the text item", async () => {
  const dir = mkdtempSync(join(tmpdir(), "tw-att-"));
  const blob = join(dir, "aid.bin");
  writeFileSync(blob, "hello attachment");
  const gateway = fakeGateway();
  const result = await coreClient(gateway).sendSideChat(
    "请看附件", "chat-1", {
      attachments: [{ filePath: blob, filename: "note.txt",
                      mimeType: "text/plain", kind: "file" }],
    });
  assert.equal(result.attachments[0].mode, "inline");
  const stream = gateway.calls.find((c) => c.method === "chat.stream");
  assert.deepEqual(stream.params.items, [
    { type: "file", mime_type: "text/plain",
      data_base64: Buffer.from("hello attachment").toString("base64"),
      filename: "note.txt" },
    { type: "text", text: "请看附件" },
  ]);
  assert.equal(gateway.calls.some((c) => c.method.startsWith("fs.")),
               false);
});

test("large file uploads chunked and sends a file_ref", async () => {
  const dir = mkdtempSync(join(tmpdir(), "tw-att-"));
  const blob = join(dir, "aid.bin");
  const payload = Buffer.alloc(600 * 1024, 0x61); // > 512 KiB chunk
  writeFileSync(blob, payload);
  const gateway = fakeGateway();
  const result = await coreClient(gateway).sendSideChat("", "chat-1", {
    attachments: [{ filePath: blob, filename: "big.bin",
                    mimeType: "application/octet-stream",
                    kind: "file", requiresFileRef: true }],
  });
  assert.equal(result.attachments[0].mode, "file_ref");
  assert.deepEqual(gateway.calls.map((c) => c.method),
    ["fs.write", "fs.write", "fs.stat", "fs.rename", "chat.stream"]);
  const stream = gateway.calls.at(-1);
  assert.equal(stream.params.items.length, 1); // attachment-only
  assert.equal(stream.params.items[0].type, "file_ref");
  assert.equal(stream.params.items[0].filename, "big.bin");
  const uploaded = gateway.files.get(stream.params.items[0].path);
  assert.deepEqual(uploaded, payload);
});

test("missing attachment file never reaches chat.stream", async () => {
  const gateway = fakeGateway();
  await assert.rejects(
    coreClient(gateway).sendSideChat("hi", "chat-1", {
      attachments: [{ filePath: "/nonexistent/aid.bin",
                      filename: "gone.txt", mimeType: "text/plain",
                      kind: "file" }],
    }),
    /ENOENT|no such file/);
  assert.deepEqual(gateway.calls, []);
});
