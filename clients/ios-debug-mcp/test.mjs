// Unit + stdio integration tests. Run: node --test
// (also wired into the robo regression via
// tests/test_ios_debug_server.py).
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import test from "node:test";
import {
  TOOLS, baseURL, callTool, classifyHttpError,
  classifyNetworkError, isAllowedDebugHost, isLanHost,
  isTailnetHost, loadConfig,
} from "./lib.mjs";

const CFG = {
  host: "100.100.1.2", token: "test-token-0123456789",
  port: 8765, timeoutMs: 2000,
};

test("tailnet host判定", () => {
  assert.equal(isTailnetHost("100.64.0.1"), true);
  assert.equal(isTailnetHost("100.127.255.254"), true);
  assert.equal(isTailnetHost("100.128.0.1"), false);
  assert.equal(isTailnetHost("192.168.1.5"), false);
  assert.equal(isTailnetHost("8.8.8.8"), false);
  assert.equal(isTailnetHost("fd7a:115c:a1e0::1"), true);
  assert.equal(isTailnetHost("fd00::1"), false);
  assert.equal(isTailnetHost("iphone.tail1234.ts.net"), true);
  assert.equal(isTailnetHost("example.com"), false);
});

test("LAN host判定", () => {
  assert.equal(isLanHost("192.168.1.5"), true);
  assert.equal(isLanHost("10.0.0.5"), true);
  assert.equal(isLanHost("172.31.0.1"), true);
  assert.equal(isLanHost("172.32.0.1"), false);
  assert.equal(isLanHost("169.254.1.1"), true);
  assert.equal(isLanHost("fd00::1"), true);
  assert.equal(isLanHost("fe80::1%en0"), true);
  assert.equal(isLanHost("8.8.8.8"), false);
  assert.equal(isLanHost("127.0.0.1"), false);
  assert.equal(isAllowedDebugHost("192.168.1.5"), true);
  assert.equal(isAllowedDebugHost("100.100.1.2"), true);
  assert.equal(isAllowedDebugHost("8.8.8.8"), false);
});

test("config refuses public / missing token, allows LAN", () => {
  assert.throws(() => loadConfig({}), /HOST is required/);
  assert.throws(
    () => loadConfig({ TMUXWEB_IOS_DEBUG_HOST: "100.64.0.1" }),
    /TOKEN is required/);
  assert.throws(
    () => loadConfig({
      TMUXWEB_IOS_DEBUG_HOST: "8.8.8.8",
      TMUXWEB_IOS_DEBUG_TOKEN: "x",
    }), /not a LAN\/tailnet/);
  const lan = loadConfig({
    TMUXWEB_IOS_DEBUG_HOST: "192.168.1.5",
    TMUXWEB_IOS_DEBUG_TOKEN: "x",
  });
  assert.equal(lan.host, "192.168.1.5");
  const ok = loadConfig({
    TMUXWEB_IOS_DEBUG_HOST: "100.64.0.1",
    TMUXWEB_IOS_DEBUG_TOKEN: "x",
  });
  assert.equal(ok.port, 8765);
});

test("tools are read-only GET with bearer, tail clamped", async () => {
  const seen = [];
  const fetchImpl = async (url, opts) => {
    seen.push([url, opts]);
    return {
      ok: true, status: 200,
      json: async () => ({ ok: true }),
      arrayBuffer: async () => new Uint8Array([137, 80]).buffer,
    };
  };
  for (const tool of TOOLS) {
    const out = await callTool(
      tool.name, { tail: 99999 }, CFG, fetchImpl);
    assert.ok(out.content.length >= 1, tool.name);
  }
  assert.equal(seen.length, TOOLS.length);
  for (const [url, opts] of seen) {
    assert.equal(opts.method, "GET");
    assert.equal(opts.headers.Authorization,
                 `Bearer ${CFG.token}`);
    assert.ok(!url.includes(CFG.token), "token not in URL");
  }
  assert.ok(seen.some(([u]) => u.endsWith("/logs?tail=2000")));
  assert.equal(baseURL({ ...CFG, host: "fd7a:115c:a1e0::1" }),
               "http://[fd7a:115c:a1e0::1]:8765");
});

test("auth failure surfaces without leaking token", async () => {
  const fetchImpl = async () => ({
    ok: false, status: 401,
    json: async () => ({ error: "unauthorized" }),
  });
  await assert.rejects(
    callTool("ios_debug_state", {}, CFG, fetchImpl),
    (err) => /401/.test(err.message) &&
      !err.message.includes(CFG.token));
});

test("screenshot returns image content", async () => {
  const fetchImpl = async () => ({
    ok: true, status: 200,
    arrayBuffer: async () =>
      new Uint8Array([137, 80, 78, 71]).buffer,
  });
  const out = await callTool(
    "ios_debug_screenshot", {}, CFG, fetchImpl);
  assert.equal(out.content[0].type, "image");
  assert.equal(out.content[0].mimeType, "image/png");
});

test("background suspension error typing", async () => {
  const refused = Object.assign(new Error("x"), {
    cause: { code: "ECONNREFUSED" } });
  assert.equal(classifyNetworkError(refused).code,
               "debug_disabled_or_suspended");
  const timeout = Object.assign(new Error("x"), {
    name: "TimeoutError" });
  assert.equal(classifyNetworkError(timeout).code,
               "background_suspended_or_unreachable");
  const reset = Object.assign(new Error("x"), {
    cause: { code: "ECONNRESET" } });
  assert.equal(classifyNetworkError(reset).code,
               "connection_reset");
  assert.equal(
    classifyHttpError(503, "app_background").code,
    "app_background");
  assert.equal(classifyHttpError(429, "rate_limited").code,
               "rate_limited");
  // End to end: typed code rides the thrown error.
  const fetchImpl = async () => { throw refused; };
  await assert.rejects(
    callTool("ios_debug_state", {}, CFG, fetchImpl),
    (err) => err.code ===
        "debug_disabled_or_suspended" &&
      !err.message.includes(CFG.token));
  const bg = async () => ({
    ok: false, status: 503,
    json: async () => ({ error: "app_background" }),
  });
  await assert.rejects(
    callTool("ios_debug_state", {}, CFG, bg),
    (err) => err.code === "app_background");
  const limited = async () => ({
    ok: false, status: 429,
    json: async () => ({ error: "rate_limited",
                          retry_after_s: 42 }),
  });
  await assert.rejects(
    callTool("ios_debug_screenshot", {}, CFG, limited),
    (err) => err.code === "rate_limited" &&
      /42s/.test(err.message));
});

test("stdio MCP: initialize/list/call against mock device",
  async () => {
    const device = createServer((req, res) => {
      if (req.headers.authorization !== "Bearer mocktok") {
        res.writeHead(401, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ error: "unauthorized" }));
        return;
      }
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true, url: req.url }));
    });
    await new Promise((r) => device.listen(0, "127.0.0.1", r));
    const port = device.address().port;
    try {
      const child = spawn(process.execPath, ["server.mjs"], {
        cwd: new URL(".", import.meta.url).pathname,
        env: {
          ...process.env,
          TMUXWEB_IOS_DEBUG_HOST: "127.0.0.1",
          TMUXWEB_IOS_DEBUG_PORT: String(port),
          TMUXWEB_IOS_DEBUG_TOKEN: "mocktok",
          // Local mock only; production refuses non-tailnet.
          TMUXWEB_IOS_DEBUG_ALLOW_NON_TAILNET: "1",
        },
      });
      const lines = [];
      child.stdout.setEncoding("utf8");
      const done = new Promise((resolve) => {
        let buf = "";
        child.stdout.on("data", (chunk) => {
          buf += chunk;
          while (buf.includes("\n")) {
            const [line, ...rest] = buf.split("\n");
            buf = rest.join("\n");
            if (line.trim()) lines.push(JSON.parse(line));
          }
          if (lines.length >= 3) resolve();
        });
      });
      child.stdin.write(JSON.stringify({
        jsonrpc: "2.0", id: 1, method: "initialize",
        params: { protocolVersion: "2024-11-05" },
      }) + "\n");
      child.stdin.write(JSON.stringify({
        jsonrpc: "2.0", method: "notifications/initialized",
      }) + "\n");
      child.stdin.write(JSON.stringify({
        jsonrpc: "2.0", id: 2, method: "tools/list",
      }) + "\n");
      child.stdin.write(JSON.stringify({
        jsonrpc: "2.0", id: 3, method: "tools/call",
        params: { name: "ios_debug_read_logs",
                  arguments: { tail: 5 } },
      }) + "\n");
      await done;
      child.kill();
      assert.equal(lines[0].result.serverInfo.name,
                   "tmuxweb-ios-debug");
      assert.deepEqual(
        lines[1].result.tools.map((t) => t.name),
        TOOLS.map((t) => t.name));
      assert.match(lines[2].result.content[0].text,
                   /\/logs\?tail=5/);
    } finally {
      device.close();
    }
  });
