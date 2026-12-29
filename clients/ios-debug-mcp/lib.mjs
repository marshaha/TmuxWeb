// TmuxWeb iOS remote-debug MCP client library.
// Talks read-only HTTP to the in-app debug server
// (Settings -> 远程调试, default off, LAN/tailnet + Bearer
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
      "Latest AppLog lines, sanitized per line " +
      "(bearer tokens, token/password/secret/api_key/" +
      "authorization values and JWT-like triplets " +
      "redacted, lines capped at 600 chars). STILL " +
      "SENSITIVE: timestamps, pane/session/chat/host " +
      "ids, request ids, keyboard/focus/canvas state " +
      "and error summaries remain. Payload lists " +
      "redacted_fields and sensitive_fields.",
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
      "Gated by LAN/tailnet + token on the device.",
    inputSchema: { type: "object", properties: {} },
    route: "/screenshot",
    image: true,
  },
];

function ipv4Octets(h) {
  const v4 = h.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (!v4) return null;
  const o = v4.slice(1).map(Number);
  return o.some((n) => n > 255) ? null : o;
}

export function isTailnetHost(host) {
  const h = String(host || "").trim().toLowerCase()
    .replace(/^\[|\]$/g, "");
  if (h.endsWith(".ts.net")) return true;
  const o = ipv4Octets(h);
  if (o) return o[0] === 100 && o[1] >= 64 && o[1] <= 127;
  // Tailscale ULA fd7a:115c:a1e0::/48 (expanded or not,
  // the first three groups are never compressed away in
  // practice; require them literally, fail closed).
  return h.startsWith("fd7a:115c:a1e0:");
}

/// LAN host (user allowed LAN 2026-12-29): RFC1918,
/// IPv4 link-local, IPv6 ULA / link-local. Public and
/// loopback stay refused.
export function isLanHost(host) {
  const h = String(host || "").trim().toLowerCase()
    .replace(/^\[|\]$/g, "").split("%")[0];
  const o = ipv4Octets(h);
  if (o) {
    return o[0] === 10
      || (o[0] === 172 && o[1] >= 16 && o[1] <= 31)
      || (o[0] === 192 && o[1] === 168)
      || (o[0] === 169 && o[1] === 254);
  }
  const first = h.split(":")[0];
  if (!/^[0-9a-f]{1,4}$/.test(first) || !h.includes(":")) {
    return false;
  }
  const v = parseInt(first, 16);
  return (v & 0xfe00) === 0xfc00 || (v & 0xffc0) === 0xfe80;
}

export function isAllowedDebugHost(host) {
  return isTailnetHost(host) || isLanHost(host);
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
      "(device LAN/tailnet IP or *.ts.net name)");
  }
  if (!token) {
    throw new Error(
      "TMUXWEB_IOS_DEBUG_TOKEN is required " +
      "(copy it from Settings -> 远程调试 on the device)");
  }
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error("TMUXWEB_IOS_DEBUG_PORT is invalid");
  }
  // Refuse to send the token anywhere but LAN/tailnet.
  // The escape hatch exists only for local mock tests.
  if (!isAllowedDebugHost(host) &&
      env.TMUXWEB_IOS_DEBUG_ALLOW_NON_TAILNET !== "1") {
    throw new Error(
      "host is not a LAN/tailnet address " +
      "(RFC1918/link-local/ULA, 100.64.0.0/10, " +
      "fd7a:115c:a1e0::/48, *.ts.net); " +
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

/// Typed failure classification. Background suspension
/// is the common case: iOS freezes the process, so the
/// socket either refuses (listener gone with the
/// process), times out (frozen mid-connection), or
/// resets (toggle off / token rotation disconnects).
/// Each maps to a stable code + operator hint; no token
/// or credential ever appears in the message.
export function classifyNetworkError(err) {
  const code = err?.cause?.code || err?.code || "";
  const name = err?.name || "";
  if (code === "ECONNREFUSED") {
    return {
      code: "debug_disabled_or_suspended",
      hint: "connection refused: 远程调试 toggle is off, " +
        "the app relaunched (always lands off), or iOS " +
        "suspended it in the background",
    };
  }
  if (code === "ETIMEDOUT" || name === "TimeoutError" ||
      name === "AbortError") {
    return {
      code: "background_suspended_or_unreachable",
      hint: "timed out: app likely suspended in the " +
        "background (bring it to foreground) or the " +
        "LAN/tailnet path is down",
    };
  }
  if (code === "ECONNRESET" || code === "EPIPE" ||
      code === "UND_ERR_SOCKET") {
    return {
      code: "connection_reset",
      hint: "connection reset: toggle turned off or " +
        "token rotated (old connections are " +
        "disconnected) while the request was in flight",
    };
  }
  if (code === "ENOTFOUND" || code === "EAI_AGAIN") {
    return {
      code: "host_unresolvable",
      hint: "host name did not resolve; check the " +
        "LAN/tailnet name/IP and that the network is up",
    };
  }
  return {
    code: "network_error",
    hint: "is 远程调试 enabled on the device and the " +
      "LAN/tailnet up?",
  };
}

export function classifyHttpError(status, code) {
  if (status === 429 || code === "rate_limited") {
    return { code: "rate_limited",
             hint: "rate limited on device; wait for " +
               "retry_after_s and slow down polling" };
  }
  if (status === 503 && code === "app_background") {
    return { code: "app_background",
             hint: "app is in the background; bring it " +
               "to the foreground (only /health answers " +
               "while backgrounded)" };
  }
  if (status === 503) {
    return { code: "debug_disabled",
             hint: "debug server disabled on device" };
  }
  if (status === 401) {
    return { code: "unauthorized",
             hint: "token mismatch — re-copy or rotate " +
               "in Settings (rotation disconnects old " +
               "connections)" };
  }
  if (status === 403) {
    return { code: "forbidden_source",
             hint: "source not on LAN/tailnet" };
  }
  return { code: code || `http_${status}`, hint: "" };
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
    const typed = classifyNetworkError(err);
    const e = new Error(
      `debug server unreachable [${typed.code}]: ` +
      typed.hint);
    e.code = typed.code;
    throw e;
  }
  if (!response.ok) {
    let body = {};
    try { body = await response.json(); }
    catch { /* non-JSON error body */ }
    const typed = classifyHttpError(
      response.status, body?.error || "");
    const retry = body?.retry_after_s
      ? `; retry after ${body.retry_after_s}s` : "";
    const e = new Error(
      `debug server HTTP ${response.status} ` +
      `[${typed.code}]` +
      (typed.hint ? `: ${typed.hint}` : "") + retry);
    e.code = typed.code;
    throw e;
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
