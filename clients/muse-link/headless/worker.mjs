// Headless Noise worker: one prompt per process, JSON lines in/out.
//
// The daemon spawns this per prompt (default OFF; see daemon.py
// MUSE_HEADLESS_ENABLED).  Protocol:
//   stdin  one line: {type:"send", id, chat_id, text, credential,
//                     ingress_host, proxy?, timeout_ms?, poll_ms?}
//          or      {type:"probe", credential, ingress_host, proxy?}
//   stdout lines:    {type:"sent"}                 -- prompt accepted
//                    {type:"delta", text}          -- reply increment
//                    {type:"done", text}           -- final reply
//                    {type:"probe_result", state, detail}
//                    {type:"error", phase, code, error}
// phase is the daemon's fallback contract: "pre_send" means the
// prompt provably never reached Muse, so the daemon may fall back
// to the hook inbox; "post_send" means it may have been delivered,
// so the daemon must NOT fall back (that would double-send).
//
// The Noise core itself is vendored under vendor/ (see
// vendor/README.md for the adapter contract and provenance rules).
// Without it this worker answers pre_send/core_missing and the
// daemon falls back to the hook -- never a silent drop.
//
// Reply capture is chat.history based: snapshot message ids before
// sending, then poll history for the first new assistant message
// and stream its growth as deltas until it is complete (or stable
// for `stable_polls` consecutive polls when the core does not flag
// completion).

import { createRequire } from "node:module";
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const INGRESS_HOST = "hatch.metaaivm.com";

function emit(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

function fail(phase, code, error) {
  emit({ type: "error", phase, code, error: String(error).slice(0, 500) });
}

export function loadCore(env = process.env) {
  const candidates = [
    env.MUSE_HEADLESS_CORE,
    join(here, "vendor", "index.cjs"),
    join(here, "vendor", "index.mjs"),
    join(here, "vendor", "index.js"),
  ].filter(Boolean);
  for (const path of candidates) {
    if (!existsSync(path)) continue;
    const require = createRequire(import.meta.url);
    const core = require(path);
    const factory = core.createClient || core.default?.createClient
      || core.createMuseClient;
    if (typeof factory === "function") return factory;
    throw new Error(`headless core at ${path} exports no createClient`);
  }
  return null;
}

function messageText(message) {
  if (!message || typeof message !== "object") return "";
  // chat.history events (live-verified 2026-12-26 via robo + host
  // 7890 proxy, vendored core): {event_name:"message.user"|
  // "message.assistant", role, display_text, payload:{content,
  // display_text, status:"completed"}}.  Older shapes used
  // .type/.text/.content or nested under .message.
  if (typeof message.display_text === "string" && message.display_text) {
    return message.display_text;
  }
  const payload = message.payload && typeof message.payload === "object"
    ? message.payload : null;
  if (typeof payload?.display_text === "string" && payload.display_text) {
    return payload.display_text;
  }
  if (typeof payload?.content === "string") return payload.content;
  const inner = message.message && typeof message.message === "object"
    ? message.message : message;
  if (typeof inner.text === "string") return inner.text;
  if (typeof inner.content === "string") return inner.content;
  if (Array.isArray(inner.parts)) {
    return inner.parts
      .map((part) => (typeof part === "string" ? part : part?.text || ""))
      .join("");
  }
  return "";
}

function isAssistant(message) {
  const name = message?.event_name || message?.type;
  if (name === "message.assistant") return true;
  if (name === "message.user") return false;
  const role = String(message?.role || message?.author
    || message?.payload?.role || message?.message?.role || "").toLowerCase();
  return role === "assistant" || role === "agent" || role === "muse";
}

function isComplete(message) {
  const status = message?.status || message?.payload?.status;
  return Boolean(message?.complete || message?.done
    || status === "complete" || status === "completed" || status === "done"
    || message?.finished_at || message?.finishedAt);
}

export async function runSend(request, coreFactory, sleep = defaultSleep) {
  const ingress = request.ingress_host || INGRESS_HOST;
  if (ingress !== INGRESS_HOST) {
    fail("pre_send", "ingress_not_allowed",
         `ingress 白名单仅 ${INGRESS_HOST}`);
    return 2;
  }
  if (!coreFactory) {
    fail("pre_send", "core_missing",
         "headless Noise core 未 vendor（见 headless/vendor/README.md）");
    return 2;
  }
  let client;
  try {
    client = await coreFactory({
      credential: request.credential,
      ingressHost: ingress,
      proxy: request.proxy || process.env.HTTPS_PROXY
        || process.env.https_proxy || undefined,
    });
    if (client.connect) await client.connect();
  } catch (error) {
    fail("pre_send", "connect_failed", error?.message || error);
    return 2;
  }
  const chatId = request.chat_id;
  let baseline = new Set();
  try {
    const before = await client.history(chatId);
    baseline = new Set((before || []).map((m) => String(m.id)));
  } catch (error) {
    // History unreadable before sending: we could not tell our reply
    // from an old one, so do not send at all.
    fail("pre_send", "history_failed", error?.message || error);
    await closeQuietly(client);
    return 2;
  }
  try {
    await client.sendMessage(chatId, request.text);
  } catch (error) {
    // A send error is ambiguous unless the core marks it pre-send
    // (validation/auth before any bytes left).  Ambiguous = post.
    const phase = error?.phase === "pre_send" || error?.preSend
      ? "pre_send" : "post_send";
    fail(phase, error?.code || "send_failed", error?.message || error);
    await closeQuietly(client);
    return 2;
  }
  emit({ type: "sent" });
  const timeoutMs = request.timeout_ms || 10 * 60 * 1000;
  const pollMs = request.poll_ms || 2000;
  const stableNeeded = request.stable_polls || 3;
  const deadline = Date.now() + timeoutMs;
  let emitted = "";
  let stable = 0;
  try {
    while (Date.now() < deadline) {
      await sleep(pollMs);
      let history;
      try {
        history = await client.history(chatId);
      } catch {
        continue; // transient; the turn is already sent, keep waiting
      }
      const reply = (history || []).find(
        (m) => isAssistant(m) && !baseline.has(String(m.id)));
      if (!reply) continue;
      const text = messageText(reply);
      if (text.length > emitted.length
          && text.startsWith(emitted)) {
        emit({ type: "delta", text: text.slice(emitted.length) });
        emitted = text;
        stable = 0;
      } else if (text === emitted && text) {
        stable += 1;
      }
      if (text && (isComplete(reply) || stable >= stableNeeded)) {
        emit({ type: "done", text });
        await closeQuietly(client);
        return 0;
      }
    }
    fail("post_send", "reply_timeout",
         "已发送但 chat.history 在超时内没有完整回复（不回退 hook）");
    await closeQuietly(client);
    return 2;
  } catch (error) {
    fail("post_send", "capture_failed", error?.message || error);
    await closeQuietly(client);
    return 2;
  }
}

export async function runProbe(request, coreFactory) {
  const ingress = request.ingress_host || INGRESS_HOST;
  if (ingress !== INGRESS_HOST) {
    emit({ type: "probe_result", state: "invalid",
           detail: `ingress 白名单仅 ${INGRESS_HOST}` });
    return 2;
  }
  if (!coreFactory) {
    emit({ type: "probe_result", state: "core_missing",
           detail: "headless Noise core 未 vendor" });
    return 2;
  }
  let client;
  try {
    client = await coreFactory({
      credential: request.credential,
      ingressHost: ingress,
      proxy: request.proxy || process.env.HTTPS_PROXY || undefined,
    });
    if (client.connect) await client.connect();
    const state = client.probe ? await client.probe() : "connected";
    emit({ type: "probe_result", state: String(state?.state || state),
           detail: String(state?.detail || "Noise 连接建立") });
    await closeQuietly(client);
    return 0;
  } catch (error) {
    emit({ type: "probe_result",
           state: error?.code === "reauth_required"
             ? "reauth_required" : "network_blocked",
           detail: String(error?.message || error).slice(0, 300) });
    await closeQuietly(client);
    return 2;
  }
}

async function closeQuietly(client) {
  try { await client?.close?.(); } catch { /* already gone */ }
}

function defaultSleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function main() {
  let input = "";
  process.stdin.setEncoding("utf8");
  for await (const chunk of process.stdin) {
    input += chunk;
    if (input.includes("\n")) break;
  }
  let request;
  try {
    request = JSON.parse(input.split("\n")[0]);
  } catch {
    fail("pre_send", "bad_request", "worker 输入不是 JSON");
    process.exit(2);
  }
  let factory = null;
  try {
    factory = loadCore();
  } catch (error) {
    fail("pre_send", "core_invalid", error?.message || error);
    process.exit(2);
  }
  const code = request.type === "probe"
    ? await runProbe(request, factory)
    : await runSend(request, factory);
  process.exit(code);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main();
}
