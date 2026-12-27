// TmuxWeb iOS remote-debug MCP client library.
// Talks read-only HTTP to the in-app debug server
// (Settings -> 远程调试, default off, tailnet + Bearer
// token only). The token comes from the environment and
// is never logged, echoed, or put in an error message.

export const TOOLS = [
  {
    name: "ios_debug_list",
    description:
      "Health + available read-only routes of the iOS " +
      "debug server (app version, uptime, counters).",
    inputSchema: { type: "object", properties: {} },
    route: "/health",
  },
  {
    name: "ios_debug_state",
    description:
      "App state snapshot: version, scene, current " +
      "surface/session, canvas, keyboard/focus, cover, " +
      "memory, recent network summary.",
    inputSchema: { type: "object", properties: {} },
    route: "/state",
  },
  {
    name: "ios_debug_read_logs",
    description:
      "Latest sanitized AppLog lines (decision chain " +
      "only, no message text, no tokens).",
    inputSchema: {
      type: "object",
      properties: {
        tail: { type: "integer", minimum: 1, maximum: 2000 },
      },
    },
    route: "/logs",
    tail: true,
  },
  {
    name: "ios_debug_perf",
    description:
      "PerfProbe summary: enabled, current window " +
      "fps/hitches/worst frame, last 10s flush line, memory.",
    inputSchema: { type: "object", properties: {} },
    route: "/perf",
  },
  {
    name: "ios_debug_network",
    description:
      "REST network decision chain (method/path/status/" +
      "ms/request-id; no query, headers or body).",
    inputSchema: {
      type: "object",
      properties: {
        tail: { type: "integer", minimum: 1, maximum: 2000 },
      },
    },
    route: "/network",
    tail: true,
  },
  {
    name: "ios_debug_screenshot",
    description:
      "Current key-window screenshot (PNG). SENSITIVE: " +
      "contains whatever is on the user's screen. " +
      "Gated by tailnet + token on the device.",
    inputSchema: { type: "object", properties: {} },
    route: "/screenshot",
    image: true,
  },
];

export function isTailnetHost(host) {
  const h = String(host || "").trim().toLowerCase()
    .replace(/^\[|\]$/g, "");
  if (h.endsWith(".ts.net")) return true;
  const v4 = h.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (v4) {
    const o = v4.slice(1).map(Number);
    if (o.some((n) => n > 255)) return false;
    return o[0] === 100 && o[1] >= 64 && o[1] <= 127;
  }
  // Tailscale ULA fd7a:115c:a1e0::/48 (expanded or not,
  // the first three groups are never compressed away in
  // practice; require them literally, fail closed).
  return h.startsWith("fd7a:115c:a1e0:");
}

export function loadConfig(env = process.env) {
  const host = env.TMUXWEB_IOS_DEBUG_HOST || "";
  const token = env.TMUXWEB_IOS_DEBUG_TOKEN || "";
  const port = Number(env.TMUXWEB_IOS_DEBUG_PORT || 8765);
  const timeoutMs = Number(
    env.TMUXWEB_IOS_DEBUG_TIMEOUT_MS || 10000);
  if (!host) {
    throw new Error(
      "TMUXWEB_IOS_DEBUG_HOST is required " +
      "(device tailnet IP or *.ts.net name)");
  }
  if (!token) {
    throw new Error(
      "TMUXWEB_IOS_DEBUG_TOKEN is required " +
      "(copy it from Settings -> 远程调试 on the device)");
  }
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error("TMUXWEB_IOS_DEBUG_PORT is invalid");
  }
  // Refuse to send the token anywhere but the tailnet.
  // The escape hatch exists only for local mock tests.
  if (!isTailnetHost(host) &&
      env.TMUXWEB_IOS_DEBUG_ALLOW_NON_TAILNET !== "1") {
    throw new Error(
      "host is not a tailnet address " +
      "(100.64.0.0/10, fd7a:115c:a1e0::/48, *.ts.net); " +
      "refusing to send the debug token there");
  }
  return { host, token, port, timeoutMs };
}

export function baseURL(config) {
  const host = config.host.includes(":") &&
    !config.host.startsWith("[")
    ? `[${config.host}]` : config.host;
  return `http://${host}:${config.port}`;
}

export async function callTool(name, args, config,
                               fetchImpl = fetch) {
  const tool = TOOLS.find((t) => t.name === name);
  if (!tool) throw new Error(`unknown tool: ${name}`);
  let url = baseURL(config) + tool.route;
  if (tool.tail) {
    const tail = Math.min(
      Math.max(Number(args?.tail) || 200, 1), 2000);
    url += `?tail=${tail}`;
  }
  let response;
  try {
    response = await fetchImpl(url, {
      method: "GET",
      headers: { Authorization: `Bearer ${config.token}` },
      signal: AbortSignal.timeout(config.timeoutMs),
    });
  } catch (err) {
    // No token, no URL credentials in errors. A refused
    // connection usually means the toggle is off (the
    // port closes immediately on toggle-off / relaunch).
    throw new Error(
      `debug server unreachable (${err.cause?.code ||
        err.name || "network error"}); is 远程调试 ` +
      "enabled on the device and the tailnet up?");
  }
  if (!response.ok) {
    let code = "";
    try {
      code = (await response.json())?.error || "";
    } catch { /* non-JSON error body */ }
    throw new Error(
      `debug server HTTP ${response.status}` +
      (code ? ` (${code})` : "") +
      (response.status === 401
        ? "; token mismatch — re-copy or rotate in Settings"
        : response.status === 403
          ? "; source not on tailnet"
          : ""));
  }
  if (tool.image) {
    const buf = Buffer.from(await response.arrayBuffer());
    return {
      content: [{
        type: "image",
        data: buf.toString("base64"),
        mimeType: "image/png",
      }],
    };
  }
  const payload = await response.json();
  return {
    content: [{
      type: "text",
      text: JSON.stringify(payload, null, 2),
    }],
  };
}
