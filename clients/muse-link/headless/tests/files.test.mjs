import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const { createClient } = require("../vendor/muse-side-chat.js");

// Fake gateway speaking the live-verified fs.* wire shapes
// (2026-12-28): fs.list {path} -> {path, entries:[{name,
// type:"directory"|"file", size?, modifiedAt, read_only}]};
// fs.read {path, offset, len} -> {path:"/workspace/...", offset,
// len, eof, data_base64, read_only} capped at 2MiB per call;
// fs.stat {path} -> {kind, size, modified_ms, path, read_only}.
function fakeClient(files) {
  const calls = [];
  const gateway = {
    async sendRequest(method, params) {
      calls.push([method, params]);
      if (method === "fs.list") {
        const dir = params.path;
        const prefix = dir + "/";
        const names = new Map();
        for (const path of Object.keys(files)) {
          if (!path.startsWith(prefix)) continue;
          const rest = path.slice(prefix.length);
          const [head, ...tail] = rest.split("/");
          if (tail.length) {
            names.set(head, { name: head, type: "directory",
                              modifiedAt: "2026-12-28T00:00:00.000Z",
                              read_only: false });
          } else {
            names.set(head, { name: head, type: "file",
                              size: files[path].length,
                              modifiedAt: "2026-12-28T00:00:00.000Z",
                              read_only: false });
          }
        }
        if (!names.size && !(dir in files)) {
          const error = new Error("path not found");
          error.httpStatus = 404;
          throw error;
        }
        return { path: dir, entries: [...names.values()] };
      }
      if (method === "fs.stat") {
        const data = files[params.path];
        if (data === undefined) {
          const error = new Error("path not found");
          error.httpStatus = 404;
          throw error;
        }
        return { kind: "file", size: data.length,
                 modified_ms: 1798327643902,
                 path: "/" + params.path, read_only: false };
      }
      if (method === "fs.read") {
        const data = files[params.path];
        if (data === undefined) {
          const error = new Error("path not found");
          error.httpStatus = 404;
          throw error;
        }
        const offset = Math.min(params.offset, data.length);
        const len = Math.min(params.len, 2 * 1024 * 1024,
                             data.length - offset);
        const part = data.subarray(offset, offset + len);
        return { path: "/" + params.path, offset, len,
                 eof: offset + len >= data.length,
                 data_base64: Buffer.from(part).toString("base64"),
                 read_only: false };
      }
      throw new Error("unexpected method " + method);
    },
  };
  const client = createClient({
    resolveContext: () => ({ gateway, nodeId: "node-1" }),
  });
  return { client, calls };
}

const small = Buffer.from("hello generated file");
const big = Buffer.alloc(5 * 1024 * 1024 + 123, 7);

test("listGeneratedFiles defaults to the side-chat directory", async () => {
  const { client, calls } = fakeClient({
    "workspace/side-chats/sess-1/report.md": small,
    "workspace/side-chats/sess-1/sub/inner.txt": small,
    "workspace/other.txt": small,
  });
  const result = await client.listGeneratedFiles({ sessionId: "sess-1" });
  assert.deepEqual(calls[0],
                   ["fs.list", { path: "workspace/side-chats/sess-1" }]);
  assert.equal(result.directory, "workspace/side-chats/sess-1");
  assert.equal(result.missing, false);
  const byName = Object.fromEntries(
    result.entries.map((e) => [e.name, e]));
  assert.equal(byName["report.md"].type, "file");
  assert.equal(byName["report.md"].path,
               "workspace/side-chats/sess-1/report.md");
  assert.equal(byName["report.md"].size, small.length);
  assert.equal(byName.sub.type, "dir");
});

test("implicit session directory missing is an empty listing", async () => {
  const { client } = fakeClient({ "workspace/a.txt": small });
  const result = await client.listGeneratedFiles({ sessionId: "nope" });
  assert.deepEqual(result.entries, []);
  assert.equal(result.missing, true);
  // An explicit directory that is missing stays a 404.
  await assert.rejects(
    client.listGeneratedFiles({ directory: "workspace/nope" }),
    (error) => error.httpStatus === 404);
});

test("listGeneratedFiles jails paths to workspace/", async () => {
  const { client } = fakeClient({ "workspace/a.txt": small });
  for (const directory of ["../etc", "workspace/../etc", "/etc",
                           "workspace//a", "workspace/./a", ""]) {
    await assert.rejects(
      client.listGeneratedFiles({ directory }),
      (error) => error.code === "MUSE_FILE_PATH_INVALID"
        || error instanceof TypeError, directory);
  }
  await assert.rejects(
    client.listGeneratedFiles({ sessionId: "../x" }),
    (error) => error.code === "MUSE_FILE_PATH_INVALID");
});

test("readWorkspaceFile chunks at 2MiB and returns full bytes", async () => {
  const { client, calls } = fakeClient({
    "workspace/big.bin": big,
  });
  const chunks = [];
  const bytes = await client.readWorkspaceFile("workspace/big.bin", {
    onChunk: (chunk, offset) => chunks.push([offset, chunk.length]),
  });
  assert.equal(bytes.length, big.length);
  assert.deepEqual(Buffer.from(bytes), big);
  const reads = calls.filter(([m]) => m === "fs.read");
  assert.deepEqual(reads.map(([, p]) => [p.offset, p.len]), [
    [0, 2 * 1024 * 1024],
    [2 * 1024 * 1024, 2 * 1024 * 1024],
    [4 * 1024 * 1024, 1024 * 1024 + 123],
  ]);
  assert.deepEqual(chunks.map(([o]) => o),
                   [0, 2 * 1024 * 1024, 4 * 1024 * 1024]);
});

test("readWorkspaceFile enforces maxBytes before reading", async () => {
  const { client, calls } = fakeClient({ "workspace/big.bin": big });
  await assert.rejects(
    client.readWorkspaceFile("workspace/big.bin", { maxBytes: 1024 }),
    (error) => error.code === "MUSE_FILE_TOO_LARGE"
      && error.httpStatus === 413 && error.size === big.length);
  assert.equal(calls.filter(([m]) => m === "fs.read").length, 0);
});

test("statWorkspaceFile normalizes the stat shape", async () => {
  const { client } = fakeClient({ "workspace/a.txt": small });
  const stat = await client.statWorkspaceFile("workspace/a.txt");
  assert.deepEqual(stat, {
    path: "workspace/a.txt", name: "a.txt", type: "file",
    size: small.length, modifiedMs: 1798327643902, readOnly: false,
  });
});

