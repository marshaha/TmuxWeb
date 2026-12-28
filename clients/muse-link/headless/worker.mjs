// Headless Noise worker: one prompt per process, JSON lines in/out.
//
// The daemon spawns this per prompt (default OFF; see daemon.py
// MUSE_HEADLESS_ENABLED).  Protocol:
//   stdin  one line: {type:"send", id, chat_id, text, credential,
//                     ingress_host, proxy?, timeout_ms?, poll_ms?,
//                     create?, attachments?}  -- attachments:
//                     [{path, filename, mime, kind?}] local files the
//                     server staged from its attachment store; text
//                     may be empty when attachments ride along.
//                     create: chat_id is a fresh uuid the
//                     server pre-allocated; chat.stream creates the
//                     side chat on this first send (same wire shape
//                     as createSideChat), so no history baseline.
//          or      {type:"probe", credential, ingress_host, proxy?}
//          or      {type:"list", credential, ingress_host, proxy?}
//          or      {type:"history", chat_id, credential,
//                     ingress_host, proxy?}
//          or      {type:"approvals", credential, ingress_host, proxy?}
//          or      {type:"approval_decide", approval_id, decision,
//                     credential, ingress_host, proxy?}
//          or      {type:"widget_respond", chat_id, widget_id,
//                     option_index, assistant_message_id?,
//                     credential, ingress_host, proxy?}
//          or      {type:"files_list", session_id?, directory?,
//                     credential, ingress_host, proxy?}
//          or      {type:"files_stat", path, credential,
//                     ingress_host, proxy?}
//          or      {type:"files_read", path, max_bytes?,
//                     credential, ingress_host, proxy?}
//   stdout lines:    {type:"sent"}                 -- prompt accepted
//                    {type:"delta", text}          -- reply increment
//                    {type:"done", text}           -- final reply
//                    {type:"probe_result", state, detail}
//                    {type:"list_result", sessions:[{session_id,
//                     title, created_at?, updated_at?}]}
//                    {type:"history_result", chat_id, messages:
//                     [{id, role, text, at?, widgets?}]} -- text has
//                     [[hatch_widget:...]] embed tokens stripped;
//                     option widgets ride structured in widgets.
//                    {type:"widget_result", status, selected_text,
//                     option_index, widget_id}
//                    {type:"files_list_result", directory, missing,
//                     entries:[{name, path, type, size,
//                     modified_at, read_only}]}
//                    {type:"files_stat_result", path, name,
//                     kind:"dir"|"file", size, modified_ms,
//                     read_only}
//                    {type:"files_read_chunk", offset, data_base64}
//                     (<=512KiB raw per line) then
//                    {type:"files_read_result", path, size}
//                    {type:"error", phase, code, error}
// list/history never send a prompt, so their failures are always
// phase "pre_send".  Credentials arrive on stdin only and are never
// echoed on stdout/stderr.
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

function fail(phase, code, error, extra = {}) {
  emit({ type: "error", phase, code,
         error: String(error).slice(0, 500), ...extra });
}

// Bounded retry for transient pre-send connection failures (0.179:
// robo mihomo proxy first-hit to muse.ai 000/5s, immediate retry
// 200/1.4s -- node jitter; the worker opened a fresh connection per
// prompt with zero retries and the raw English TLS error landed in
// the bubble).  Retries happen ONLY before sendMessage, so a retry
// can never double-send; exhaustion stays phase pre_send.
//
// 0.185 root-cause pass (2026-12-28, retry-3 exhausted then manual
// resend worked): the muse.ai/metaaivm.com DOMAIN-SUFFIX->GPT
// rules never matched -- an earlier RuleSet(ProxyGFW) sent both to
// PROXY[us_t0], whose hysteria2 server dial timed out at exactly
// 5.03s on ~65% of fresh connections (curl 2/10 muse.ai, 4/10
// ingress; mihomo log "dial PROXY ... context deadline exceeded";
// CONNECT itself answers 200 immediately, so the client sees TLS
// EOF after ClientHello).  Per-attempt success p~=0.35 makes
// 3 attempts fail-all ~27% of sends; user-facing sends therefore
// get 6 attempts (fail-all ~7.5% even on a bad node) while
// background list/history/probe stay at 3 so a dead node cannot
// pile up 30s+ sync workers.  Backoff is short because each failed
// attempt already burns the ~5s dial timeout.  The proxy-side fix
// (PROXY/GPT selectors moved to a healthy node, 16/16 curl success,
// TLS 0.65s->0.24s) is operator state, not code; this depth is the
// guard for the next bad node.
export const CONNECT_ATTEMPTS = 3;
export const SEND_CONNECT_ATTEMPTS = 6;
const RETRY_BACKOFF_MS = [300, 600, 1200, 2400, 4000];

const NON_TRANSIENT = /reauth|auth|unauthorized|forbidden|credential|session (?:expired|invalid)|login required|read[-_ ]?only|validation|invalid|bad_request|not[_ ]found|ambiguous|unsupported|ingress|core_missing|permission/i;
const TRANSIENT_CODE = /^(?:connect_failed|history_failed|ECONNRESET|ECONNREFUSED|ECONNABORTED|ETIMEDOUT|EAI_AGAIN|ENOTFOUND|EPIPE|EHOSTUNREACH|ENETUNREACH|UND_ERR.*|ERR_SOCKET.*|ERR_TLS.*)$/i;
const TRANSIENT_MSG = /vm request|tls|socket (?:disconnected|hang up|closed|reset)|disconnected before secure|timed? ?out|econnreset|econnrefused|econnaborted|etimedout|eai_again|enotfound|epipe|connection (?:reset|refused|closed|aborted)|network|fetch failed|proxy/i;

export function isTransientConnectError(error) {
  const code = String(error?.code || "");
  const message = String(error?.message || error || "");
  // Auth/session/read-only/validation never heal by retrying, even
  // when the wording also mentions the network.
  if (NON_TRANSIENT.test(code) || NON_TRANSIENT.test(message)) {
    return false;
  }
  return TRANSIENT_CODE.test(code) || TRANSIENT_MSG.test(message)
    || TRANSIENT_MSG.test(code);
}

export async function withTransientRetry(fn, sleep = defaultSleep,
                                         attempts = CONNECT_ATTEMPTS) {
  let lastError;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      return await fn(attempt);
    } catch (error) {
      lastError = error;
      if (attempt >= attempts || !isTransientConnectError(error)) {
        if (error && typeof error === "object") {
          error.attempts = attempt;
        }
        throw error;
      }
      await sleep(RETRY_BACKOFF_MS[attempt - 1] ?? 2000);
    }
  }
  throw lastError;
}

// Friendly bubble text for exhausted pre-send connection failures;
// the raw detail rides in `detail` for server logs/debug only.
export function friendlyConnectError(code, attempts = CONNECT_ATTEMPTS) {
  const tried = attempts > 1 ? `（代理/TLS 抖动，已重试 ${attempts} 次）` : "";
  return `连接 Muse 失败${tried}，消息未发送，请再发一次`;
}

function failConnect(code, error) {
  const attempts = error?.attempts || 1;
  const transient = isTransientConnectError(error);
  if (transient) {
    fail("pre_send", code, friendlyConnectError(code, attempts),
         { detail: String(error?.message || error).slice(0, 500),
           attempts });
  } else {
    fail("pre_send", code, error?.message || error, { attempts });
  }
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

// Muse structured widgets embed as [[hatch_widget:<id>]] tokens in
// display_text; the payload carries payload.widgets[] with the real
// data (option kind: data.options + state.selectedText).  Clients
// must never see the raw token: strip it from text and surface the
// widget structured.  Unknown kinds keep a placeholder entry so the
// UI can say "unsupported widget" instead of leaking the token.
const WIDGET_TOKEN = /\[\[hatch_widget:[^\]]*\]\]/g;

export function stripWidgetTokens(text) {
  if (typeof text !== "string") return "";
  return text.replace(WIDGET_TOKEN, "")
    .replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n")
    .trim();
}

function parseWidgetJson(value) {
  let parsed = value;
  if (typeof parsed === "string") {
    try { parsed = JSON.parse(parsed); } catch { return null; }
  }
  return parsed && typeof parsed === "object" && !Array.isArray(parsed)
    ? parsed : null;
}

export function extractWidgets(message, rawText) {
  const widgets = [];
  const list = Array.isArray(message?.payload?.widgets)
    ? message.payload.widgets : [];
  for (const widget of list.slice(0, 8)) {
    if (!widget || typeof widget !== "object") continue;
    const widgetId = typeof widget.widget_id === "string"
      ? widget.widget_id : "";
    if (widget.kind === "option") {
      const data = parseWidgetJson(widget.data);
      const options = Array.isArray(data?.options)
        ? data.options.filter(
            (o) => typeof o === "string" && o.trim()).slice(0, 12)
        : [];
      if (!widgetId || !options.length) {
        widgets.push({ kind: "unknown", widget_id: widgetId });
        continue;
      }
      const state = parseWidgetJson(widget.state);
      const stateData = parseWidgetJson(state?.data) || state || {};
      const selected = typeof stateData.selectedText === "string"
        && options.includes(stateData.selectedText)
        ? stateData.selectedText : null;
      widgets.push({
        kind: "option", widget_id: widgetId, options,
        status: selected ? "selected" : "pending",
        selected_text: selected,
        selected_index: selected ? options.indexOf(selected) : null,
      });
    } else {
      widgets.push({
        kind: typeof widget.kind === "string" && widget.kind
          ? widget.kind : "unknown",
        widget_id: widgetId, unknown: true,
      });
    }
  }
  // Token in text but no payload widgets (older history shape):
  // still hide the token behind an unknown placeholder.
  if (!widgets.length && typeof rawText === "string"
      && rawText.includes("[[hatch_widget:")) {
    widgets.push({ kind: "unknown", widget_id: "", unknown: true });
  }
  return widgets;
}

// Generated-file deliveries are their own history event:
// event_name "delta.presentation", payload.kind "file",
// payload.data.file {label, path:"sandbox://workspace/...",
// byte_len, mime}, display_text is only the bare filename and
// payload.fallback_text carries the markdown sandbox link
// (live-verified robo 2026-12-28, Gnoix IPA).  Extract structured
// files so clients render a download chip, not a filename bubble.
export function extractFiles(message) {
  const files = [];
  const seen = new Set();
  const add = (rawPath, label, size, mime) => {
    if (typeof rawPath !== "string") return;
    const match = rawPath.match(/^sandbox:\/\/(workspace\/[^\s)\]]+)$/);
    if (!match || seen.has(match[1]) || files.length >= 8) return;
    seen.add(match[1]);
    const name = typeof label === "string" && label.trim()
      ? label.trim() : match[1].split("/").pop();
    files.push({ name, path: match[1],
      ...(Number.isFinite(size) ? { size } : {}),
      ...(typeof mime === "string" && mime ? { mime } : {}) });
  };
  const payload = message?.payload;
  const candidates = [];
  if (payload?.kind === "file") candidates.push(payload);
  if (Array.isArray(payload?.widgets)) {
    for (const w of payload.widgets) {
      if (w?.kind === "file") candidates.push(w);
    }
  }
  for (const c of candidates) {
    const data = parseWidgetJson(c.data) || c.data || {};
    const file = data.file || c.file || {};
    add(file.path, file.label || file.name,
        file.byte_len ?? file.size, file.mime);
  }
  if (!files.length) {
    const fallback = payload?.fallback_text || message?.fallback_text;
    if (typeof fallback === "string") {
      for (const m of fallback.matchAll(
          /!?\[([^\]]*)\]\(sandbox:\/\/(workspace\/[^)\s]+)\)/g)) {
        add("sandbox://" + m[2], m[1]);
      }
    }
  }
  return files;
}

function rawMessageText(message) {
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

function messageText(message) {
  return stripWidgetTokens(rawMessageText(message));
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

export function normalizeAttachments(raw) {
  // Shape check only -- existence/size/mime preflight is the core's
  // job (tagged pre_send there).  Returns null on a malformed list.
  if (raw === undefined || raw === null) return [];
  if (!Array.isArray(raw) || raw.length > 8) return null;
  const rows = [];
  for (const item of raw) {
    if (!item || typeof item !== "object"
        || typeof item.path !== "string" || !item.path.trim()) {
      return null;
    }
    rows.push({
      path: item.path,
      ...(typeof item.filename === "string" && item.filename.trim()
        ? { filename: item.filename } : {}),
      ...(typeof item.name === "string" && item.name.trim()
        && !item.filename ? { filename: item.name } : {}),
      ...(typeof item.mime === "string" && item.mime.trim()
        ? { mime: item.mime } : {}),
      ...(item.kind === "file" || item.kind === "image"
        ? { kind: item.kind } : {}),
    });
  }
  return rows;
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
  const attachments = normalizeAttachments(request.attachments);
  if (attachments === null) {
    fail("pre_send", "bad_attachments",
         "attachments 必须是至多 8 项、每项带 path 的数组");
    return 2;
  }
  // Whitespace-only text beside attachments means attachment-only:
  // the core rejects a blank-but-present text item.
  const rawText = typeof request.text === "string" ? request.text : "";
  const text = attachments.length && !rawText.trim() ? "" : rawText;
  if (!text.trim() && attachments.length === 0) {
    fail("pre_send", "bad_request", "send 需要 text 或 attachments");
    return 2;
  }
  let client;
  try {
    client = await withTransientRetry(async () => {
      let candidate;
      try {
        candidate = await coreFactory({
          credential: request.credential,
          ingressHost: ingress,
          proxy: request.proxy || process.env.HTTPS_PROXY
            || process.env.https_proxy || undefined,
        });
        if (candidate.connect) await candidate.connect();
        return candidate;
      } catch (error) {
        await closeQuietly(candidate);
        throw error;
      }
    }, sleep, SEND_CONNECT_ATTEMPTS);
  } catch (error) {
    failConnect(error?.code && !isTransientConnectError(error)
      ? error.code : "connect_failed", error);
    return 2;
  }
  const chatId = request.chat_id;
  let baseline = new Set();
  if (request.create) {
    // First send into a pre-allocated uuid: the chat does not exist
    // yet, so there is no history to baseline (and asking would fail
    // the send pre-send).  Every assistant message is new.
  } else try {
    const before = await withTransientRetry(
      () => client.history(chatId), sleep, SEND_CONNECT_ATTEMPTS);
    baseline = new Set((before || []).map((m) => String(m.id)));
  } catch (error) {
    // History unreadable before sending: we could not tell our reply
    // from an old one, so do not send at all.
    failConnect(error?.code && !isTransientConnectError(error)
      ? error.code : "history_failed", error);
    await closeQuietly(client);
    return 2;
  }
  try {
    await client.sendMessage(chatId, text, attachments);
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
  let widgetWaitSince = 0;
  const widgetGraceMs = request.widget_grace_ms ?? 15000;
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
      // Structured widgets ride the same history event; the done
      // frame must carry them or the settled row renders without
      // option buttons until a later history sync (0.175 root
      // cause: buttons appeared minutes late, after sync+reopen).
      const widgets = extractWidgets(reply, rawMessageText(reply));
      const files = extractFiles(reply);
      if (text.length > emitted.length
          && text.startsWith(emitted)) {
        emit({ type: "delta", text: text.slice(emitted.length) });
        emitted = text;
        stable = 0;
      } else if (text === emitted && (text || widgets.length)) {
        stable += 1;
      }
      // The widget token can land in display_text before
      // payload.widgets is attached (0.176: text completed at
      // 14:54:42, buttons only after a later sync, minutes
      // late). Hold done for a short grace while the token has
      // no real option widget yet, polling history each round.
      const rawText = rawMessageText(reply);
      const widgetPending = rawText.includes("[[hatch_widget:")
        && !widgets.some((w) => w.widget_id);
      if (widgetPending && !widgetWaitSince) {
        widgetWaitSince = Date.now();
      }
      const widgetGrace = widgetPending
        && Date.now() - widgetWaitSince < widgetGraceMs;
      if ((text || widgets.length || files.length) && !widgetGrace
          && (isComplete(reply) || stable >= stableNeeded)) {
        emit({ type: "done", text,
               ...(widgets.length ? { widgets } : {}),
               ...(files.length ? { files } : {}),
               remote_id: String(reply.id ?? reply.message_id
                                 ?? reply.event_id ?? "") || undefined });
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


async function connectClient(request, coreFactory,
                             sleep = defaultSleep,
                             attempts = CONNECT_ATTEMPTS) {
  // Shared connect for list/history: same ingress whitelist and
  // proxy resolution as send/probe.  Throws {code, message}; the
  // caller turns it into a pre_send error line.
  const ingress = request.ingress_host || INGRESS_HOST;
  if (ingress !== INGRESS_HOST) {
    const error = new Error(`ingress 白名单仅 ${INGRESS_HOST}`);
    error.code = "ingress_not_allowed";
    throw error;
  }
  if (!coreFactory) {
    const error = new Error(
      "headless Noise core 未 vendor（见 headless/vendor/README.md）");
    error.code = "core_missing";
    throw error;
  }
  return withTransientRetry(async () => {
    let client;
    try {
      client = await coreFactory({
        credential: request.credential,
        ingressHost: ingress,
        proxy: request.proxy || process.env.HTTPS_PROXY
          || process.env.https_proxy || undefined,
      });
      if (client.connect) await client.connect();
      return client;
    } catch (error) {
      if (error && typeof error === "object" && !error.code) {
        error.code = "connect_failed";
      }
      await closeQuietly(client);
      throw error;
    }
  }, sleep, attempts);
}

function sessionTitle(session) {
  for (const key of ["title", "name", "display_title", "subject"]) {
    const value = session?.[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return "";
}

function sessionStamp(session, keys) {
  for (const key of keys) {
    const value = session?.[key];
    if (typeof value === "number" && value > 0) return value;
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return undefined;
}

export function normalizeSessions(sessions) {
  const rows = [];
  let order = 0;
  const seen = new Set();
  for (const session of sessions || []) {
    if (!session || typeof session !== "object") continue;
    const id = session.session_id ?? session.id ?? session.chat_id;
    if (typeof id !== "string" || !id.trim() || seen.has(id)) continue;
    seen.add(id);
    const row = { session_id: id, title: sessionTitle(session),
      order: order++,
      kind: session.is_primary === true ? "main" : "side" };
    // Read-only (peer) chats: can_send_messages=false upstream.
    // Surface it so the server/UI can mark the row and block sends
    // with a clear reason instead of a confusing stream failure.
    if (session.can_send_messages === false) {
      row.can_send_messages = false;
      row.read_only = true;
      if (typeof session.read_only_reason === "string"
          && session.read_only_reason.trim()) {
        row.read_only_reason = session.read_only_reason.trim();
      }
      if (typeof session.channel === "string" && session.channel.trim()) {
        row.channel = session.channel.trim();
      }
    }
    const created = sessionStamp(session,
      ["created_at", "createdAt", "created"]);
    const updated = sessionStamp(session,
      ["updated_at", "updatedAt", "last_message_at", "lastMessageAt",
       "last_activity_at", "lastActivityAt", "last_active_at",
       "lastActiveAt", "last_used_at", "lastUsedAt", "activity_at",
       "modified_at", "modifiedAt"]);
    if (created !== undefined) row.created_at = created;
    if (updated !== undefined) row.updated_at = updated;
    rows.push(row);
  }
  return rows;
}

export async function runList(request, coreFactory,
                              sleep = defaultSleep) {
  let client;
  try {
    client = await connectClient(request, coreFactory, sleep);
    if (typeof client.listChats !== "function") {
      fail("pre_send", "list_unsupported",
           "headless core 不支持 listChats");
      await closeQuietly(client);
      return 2;
    }
    const sessions = await withTransientRetry(
      () => client.listChats(), sleep);
    emit({ type: "list_result", sessions: normalizeSessions(sessions) });
    await closeQuietly(client);
    return 0;
  } catch (error) {
    if (isTransientConnectError(error)) {
      failConnect("connect_failed", error);
    } else {
      fail("pre_send", error?.code || "list_failed",
           error?.message || error);
    }
    await closeQuietly(client);
    return 2;
  }
}

function messageRole(message) {
  if (isAssistant(message)) return "assistant";
  const name = message?.event_name || message?.type;
  if (name === "message.user") return "user";
  const role = String(message?.role || message?.author
    || message?.payload?.role || message?.message?.role || "")
    .toLowerCase();
  return role === "user" || role === "human" ? "user" : null;
}

export function normalizeHistory(messages) {
  const rows = [];
  for (const message of messages || []) {
    if (!message || typeof message !== "object") continue;
    const role = messageRole(message);
    const text = messageText(message);
    const widgets = extractWidgets(message, rawMessageText(message));
    const files = extractFiles(message);
    // Status wiring: an incomplete assistant message means a turn
    // is in flight remotely (thinking / tool running), even with
    // no text yet -- keep the row so the server can derive state.
    const status = String(message.status
      || message.payload?.status || "").toLowerCase();
    const complete = isComplete(message);
    const tool = message.payload?.tool || message.payload?.tool_name
      || message.tool || null;
    if (!role || (!text && !widgets.length && !files.length
                  && !(role === "assistant" && status && !complete))) {
      continue;
    }
    const row = {
      id: String(message.id ?? message.message_id
                 ?? message.event_id ?? ""),
      role, text,
    };
    if (widgets.length) row.widgets = widgets;
    if (files.length) row.files = files;
    if (status) row.status = status;
    row.complete = complete;
    if (typeof tool === "string" && tool) row.tool = tool.slice(0, 80);
    else if (tool && typeof tool === "object"
             && typeof tool.name === "string") {
      row.tool = tool.name.slice(0, 80);
    }
    const at = sessionStamp(message,
      ["created_at", "createdAt", "timestamp", "at", "ts",
       "finished_at", "finishedAt"]);
    if (at !== undefined) row.at = at;
    rows.push(row);
  }
  return rows;
}

export async function runHistory(request, coreFactory,
                                 sleep = defaultSleep) {
  const chatId = request.chat_id;
  if (typeof chatId !== "string" || !chatId.trim()) {
    fail("pre_send", "bad_request", "history 需要 chat_id");
    return 2;
  }
  let client;
  try {
    client = await connectClient(request, coreFactory, sleep);
    const messages = await withTransientRetry(
      () => client.history(chatId), sleep);
    emit({ type: "history_result", chat_id: chatId,
           messages: normalizeHistory(messages) });
    await closeQuietly(client);
    return 0;
  } catch (error) {
    if (isTransientConnectError(error)) {
      failConnect("history_failed", error);
    } else {
      fail("pre_send", error?.code || "history_failed",
           error?.message || error);
    }
    await closeQuietly(client);
    return 2;
  }
}

// -- account workspace files (read-only; failures always pre_send) --
// fs.list/fs.read/fs.stat on the account VM (wire shapes verified
// live 2026-12-28; see vendor/muse-side-chat.js).  User-facing taps,
// so connect gets the send-depth retry; the list RPC itself is an
// idempotent read and also retries transient failures, while a
// chunked read never replays (chunks already emitted would dup).
export const FILES_READ_MAX_BYTES = 64 * 1024 * 1024;
const FILES_CHUNK_EMIT_BYTES = 512 * 1024;

function filesErrorCode(error, fallback) {
  if (error?.httpStatus === 404) return "not_found";
  if (error?.httpStatus === 400) return "invalid_params";
  if (error?.httpStatus === 413
      || error?.code === "MUSE_FILE_TOO_LARGE") return "too_large";
  return error?.code || fallback;
}

function failFiles(error, fallback) {
  if (isTransientConnectError(error)) {
    failConnect("connect_failed", error);
  } else {
    fail("pre_send", filesErrorCode(error, fallback),
         error?.message || error,
         error?.httpStatus ? { http_status: error.httpStatus } : {});
  }
}

export function normalizeFileEntries(entries) {
  const rows = [];
  for (const entry of entries || []) {
    if (!entry || typeof entry.name !== "string"
        || typeof entry.path !== "string") continue;
    rows.push({
      name: entry.name, path: entry.path,
      type: entry.type === "dir" ? "dir" : "file",
      size: Number.isSafeInteger(entry.size) && entry.size >= 0
        ? entry.size : 0,
      modified_at: typeof entry.modifiedAt === "string"
        ? entry.modifiedAt : null,
      read_only: entry.readOnly === true,
    });
  }
  return rows;
}

export async function runFilesList(request, coreFactory,
                                   sleep = defaultSleep) {
  const sessionId = request.session_id;
  const directory = request.directory;
  if ((sessionId !== undefined
        && (typeof sessionId !== "string" || !sessionId.trim()))
      || (directory !== undefined
        && (typeof directory !== "string" || !directory.trim()))) {
    fail("pre_send", "bad_request",
         "files_list 的 session_id/directory 必须是非空字符串");
    return 2;
  }
  let client;
  try {
    client = await connectClient(
      request, coreFactory, sleep, SEND_CONNECT_ATTEMPTS);
    if (typeof client.listGeneratedFiles !== "function") {
      fail("pre_send", "files_unsupported",
           "headless core 不支持账号文件列表");
      await closeQuietly(client);
      return 2;
    }
    const result = await withTransientRetry(
      () => client.listGeneratedFiles({
        ...(sessionId ? { sessionId } : {}),
        ...(directory ? { directory } : {}),
      }), sleep);
    emit({ type: "files_list_result",
           directory: result.directory,
           missing: result.missing === true,
           entries: normalizeFileEntries(result.entries) });
    await closeQuietly(client);
    return 0;
  } catch (error) {
    failFiles(error, "files_list_failed");
    await closeQuietly(client);
    return 2;
  }
}

export async function runFilesStat(request, coreFactory,
                                   sleep = defaultSleep) {
  const path = request.path;
  if (typeof path !== "string" || !path.trim()) {
    fail("pre_send", "bad_request", "files_stat 需要 path");
    return 2;
  }
  let client;
  try {
    client = await connectClient(
      request, coreFactory, sleep, SEND_CONNECT_ATTEMPTS);
    if (typeof client.statWorkspaceFile !== "function") {
      fail("pre_send", "files_unsupported",
           "headless core 不支持账号文件 stat");
      await closeQuietly(client);
      return 2;
    }
    const result = await withTransientRetry(
      () => client.statWorkspaceFile(path), sleep);
    emit({ type: "files_stat_result", path: result.path,
           name: result.name,
           kind: result.type === "dir" ? "dir" : "file",
           size: result.size,
           modified_ms: result.modifiedMs ?? null,
           read_only: result.readOnly === true });
    await closeQuietly(client);
    return 0;
  } catch (error) {
    failFiles(error, "files_stat_failed");
    await closeQuietly(client);
    return 2;
  }
}

export async function runFilesRead(request, coreFactory,
                                   sleep = defaultSleep) {
  const path = request.path;
  const maxBytes = request.max_bytes ?? FILES_READ_MAX_BYTES;
  if (typeof path !== "string" || !path.trim()
      || !Number.isSafeInteger(maxBytes) || maxBytes < 0
      || maxBytes > FILES_READ_MAX_BYTES) {
    fail("pre_send", "bad_request",
         `files_read 需要 path，max_bytes 上限 ${FILES_READ_MAX_BYTES}`);
    return 2;
  }
  let client;
  try {
    client = await connectClient(
      request, coreFactory, sleep, SEND_CONNECT_ATTEMPTS);
    if (typeof client.readWorkspaceFile !== "function") {
      fail("pre_send", "files_unsupported",
           "headless core 不支持账号文件读取");
      await closeQuietly(client);
      return 2;
    }
    // Emit in <=512KiB lines: the server's worker reader caps a
    // line at 16MiB, and a whole-file base64 line would blow it
    // (and pin the file twice in memory on both sides).
    let emitted = 0;
    const bytes = await client.readWorkspaceFile(path, {
      maxBytes,
      onChunk(chunk, offset) {
        for (let at = 0; at < chunk.length;
             at += FILES_CHUNK_EMIT_BYTES) {
          const part = chunk.subarray(
            at, Math.min(at + FILES_CHUNK_EMIT_BYTES, chunk.length));
          emit({ type: "files_read_chunk", offset: offset + at,
                 data_base64: Buffer.from(
                   part.buffer, part.byteOffset,
                   part.byteLength).toString("base64") });
          emitted += part.length;
        }
      },
    });
    emit({ type: "files_read_result", path,
           size: bytes.length, emitted });
    await closeQuietly(client);
    return 0;
  } catch (error) {
    failFiles(error, "files_read_failed");
    await closeQuietly(client);
    return 2;
  }
}

export async function runWidgetRespond(request, coreFactory,
                              sleep = defaultSleep) {
  const chatId = request.chat_id;
  const widgetId = request.widget_id;
  const optionIndex = request.option_index;
  if (typeof chatId !== "string" || !chatId.trim()
      || typeof widgetId !== "string" || !widgetId.trim()
      || !Number.isInteger(optionIndex) || optionIndex < 0) {
    fail("pre_send", "bad_request",
         "widget_respond 需要 chat_id/widget_id/option_index");
    return 2;
  }
  let client;
  try {
    client = await connectClient(request, coreFactory, sleep, SEND_CONNECT_ATTEMPTS);
    if (typeof client.respondInteraction !== "function") {
      fail("pre_send", "widget_unsupported",
           "headless core 不支持 widget respond");
      await closeQuietly(client);
      return 2;
    }
    const result = await client.respondInteraction(chatId, {
      widgetId, optionIndex,
      ...(typeof request.assistant_message_id === "string"
          && request.assistant_message_id
        ? { assistantMessageId: request.assistant_message_id } : {}),
    });
    emit({ type: "widget_result", status: result?.status || "selected",
           selected_text: result?.selectedText || "",
           option_index: result?.optionIndex ?? optionIndex,
           widget_id: widgetId });
    await closeQuietly(client);
    return 0;
  } catch (error) {
    // Unconfirmed = the option message may already be accepted;
    // phase post_send so no caller retries it as a plain send.
    const unconfirmed = error?.code === "MUSE_UNCONFIRMED_INTERACTION";
    if (!unconfirmed && isTransientConnectError(error)) {
      failConnect("connect_failed", error);
      await closeQuietly(client);
      return 2;
    }
    fail(unconfirmed ? "post_send" : "pre_send",
         error?.code || "widget_respond_failed",
         error?.message || error);
    await closeQuietly(client);
    return 2;
  }
}



function normalizeApprovalRow(a) {
  if (!a || typeof a !== "object" || !a.approvalId) return null;
  return {
    approval_id: String(a.approvalId),
    status: a.status || "unknown",
    decision: a.decision ?? null,
    decision_options: Array.isArray(a.decisionOptions)
      ? a.decisionOptions.filter((d) => typeof d === "string") : [],
    host: a.host ?? null, method: a.method ?? null,
    path: a.path ?? null,
    purpose: a.purposeSummary ?? null,
    message_id: a.messageId ?? null, task_id: a.taskId ?? null,
    requested_at_ms: a.requestedAtMs ?? null,
    expires_at_ms: a.requestExpiresAtMs ?? null,
    is_actionable: a.isActionable !== false,
  };
}

export async function runApprovals(request, coreFactory,
                              sleep = defaultSleep) {
  let client;
  try {
    client = await connectClient(request, coreFactory, sleep);
    if (typeof client.listApprovals !== "function") {
      fail("pre_send", "approvals_unsupported",
           "headless core 不支持 approvals");
      await closeQuietly(client);
      return 2;
    }
    const result = await withTransientRetry(
      () => client.listApprovals(), sleep);
    emit({ type: "approvals_result",
           pending: (result?.pending || [])
             .map(normalizeApprovalRow).filter(Boolean),
           recent: (result?.recent || [])
             .map(normalizeApprovalRow).filter(Boolean) });
    await closeQuietly(client);
    return 0;
  } catch (error) {
    if (isTransientConnectError(error)) {
      failConnect("connect_failed", error);
    } else {
      fail("pre_send", error?.code || "approvals_failed",
           error?.message || error);
    }
    await closeQuietly(client);
    return 2;
  }
}

export async function runApprovalDecide(request, coreFactory,
                              sleep = defaultSleep) {
  const approvalId = request.approval_id;
  const decision = request.decision;
  if (typeof approvalId !== "string" || !approvalId.trim()
      || typeof decision !== "string" || !decision.trim()) {
    fail("pre_send", "bad_request",
         "approval_decide 需要 approval_id/decision");
    return 2;
  }
  let client;
  try {
    client = await connectClient(request, coreFactory, sleep, SEND_CONNECT_ATTEMPTS);
    if (typeof client.decideApproval !== "function") {
      fail("pre_send", "approvals_unsupported",
           "headless core 不支持 approval decide");
      await closeQuietly(client);
      return 2;
    }
    const result = await client.decideApproval(approvalId, decision);
    emit({ type: "approval_result", status: result?.status || "",
           approval_id: approvalId, decision });
    await closeQuietly(client);
    return 0;
  } catch (error) {
    const unconfirmed = error?.code === "MUSE_UNCONFIRMED_APPROVAL";
    if (!unconfirmed && isTransientConnectError(error)) {
      failConnect("connect_failed", error);
      await closeQuietly(client);
      return 2;
    }
    fail(unconfirmed ? "post_send" : "pre_send",
         error?.code || "approval_decide_failed",
         error?.message || error);
    await closeQuietly(client);
    return 2;
  }
}

export async function runProbe(request, coreFactory,
                               sleep = defaultSleep) {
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
    client = await connectClient(request, coreFactory, sleep);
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
  let code;
  if (request.type === "probe") code = await runProbe(request, factory);
  else if (request.type === "list") code = await runList(request, factory);
  else if (request.type === "history") {
    code = await runHistory(request, factory);
  } else if (request.type === "approvals") {
    code = await runApprovals(request, factory);
  } else if (request.type === "approval_decide") {
    code = await runApprovalDecide(request, factory);
  } else if (request.type === "widget_respond") {
    code = await runWidgetRespond(request, factory);
  } else if (request.type === "files_list") {
    code = await runFilesList(request, factory);
  } else if (request.type === "files_stat") {
    code = await runFilesStat(request, factory);
  } else if (request.type === "files_read") {
    code = await runFilesRead(request, factory);
  } else if (request.type === "send" || request.type === undefined) {
    code = await runSend(request, factory);
  } else {
    fail("pre_send", "bad_request",
         `未知 worker 请求类型: ${String(request.type).slice(0, 40)}`);
    code = 2;
  }
  process.exit(code);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main();
}
