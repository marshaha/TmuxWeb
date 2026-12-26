// Headless login worker: one Muse sign-in per process, JSON lines.
//
// The server (plugins/muse/headless_login.py) spawns this when the
// owner starts a headless login from the account settings.  It
// drives the vendored muse-headless-login core (Playwright Chromium,
// identifier + one-time code, no visible browser) and speaks:
//
//   stdin  line 1: {type:"start", identifier, account_id?,
//                   proxy?, chrome_path?, timeout_ms?}
//          later:  {type:"otp", code}        (one per code prompt;
//                   a rejected code prompts again, max 3 attempts
//                   inside the core)
//   stdout lines:  {type:"stage", stage}     (core stage names only:
//                   launch/open-login/identifier/waiting-code/
//                   submit-code/waiting-auth/export/complete ...)
//                  {type:"need_otp", attempt}
//                  {type:"done", credential} (session export incl.
//                   nodeId; goes to the server only, which encrypts
//                   it into the account store)
//                  {type:"error", code, message, stage?}
//
// The identifier and codes arrive on stdin only: never argv, never
// logged, never written to disk, and scrubbed out of any error text
// before it leaves the process.  stderr stays silent for the same
// reason (Playwright errors can echo page/input content); the
// server discards it anyway.

import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));

// Core stages worth surfacing.  The core also emits navigation/http/
// request-failed diagnostics (URLs, statuses) -- those stay inside
// the process; the server only needs a progress label.
const STAGES = new Set([
  "browser-launched", "open-login", "identifier", "identifier-filled",
  "identifier-submitted", "identifier-after-restart",
  "identifier-resubmitted-after-restart", "waiting-code",
  "code-required", "code-filled", "code-submit-result",
  "code-auth-result", "export", "session-context-ready", "complete",
]);

function loadLogin() {
  const require = createRequire(import.meta.url);
  return require(join(here, "vendor", "muse-headless-login.cjs"))
    .headlessLogin;
}

// Async line queue over stdin: the first line is the start request,
// later lines answer code prompts.  Lines are consumed in order;
// a code that arrives before its prompt is held for it.
export function lineQueue(lines) {
  const buffered = [];
  const waiters = [];
  let ended = false;
  (async () => {
    try {
      for await (const line of lines) {
        const text = String(line).trim();
        if (!text) continue;
        if (waiters.length) waiters.shift()(text);
        else buffered.push(text);
      }
    } catch { /* stdin error: treat as EOF */ }
    ended = true;
    while (waiters.length) waiters.shift()(null);
  })();
  return {
    next() {
      if (buffered.length) return Promise.resolve(buffered.shift());
      if (ended) return Promise.resolve(null);
      return new Promise((resolve) => waiters.push(resolve));
    },
  };
}

function scrub(text, secrets) {
  let out = String(text ?? "");
  for (const secret of secrets) {
    if (typeof secret === "string" && secret.length >= 3) {
      out = out.split(secret).join("[REDACTED]");
    }
  }
  return out.slice(0, 500);
}

export async function runLoginWorker({ lines, emit, loginImpl }) {
  const queue = lineQueue(lines);
  const secrets = [];
  let start;
  try {
    const first = await queue.next();
    start = JSON.parse(first ?? "");
  } catch {
    emit({ type: "error", code: "bad_request",
           message: "login worker 输入不是 JSON" });
    return 2;
  }
  const identifier = typeof start.identifier === "string"
    ? start.identifier.trim() : "";
  if (!identifier) {
    emit({ type: "error", code: "bad_request",
           message: "login worker 需要 identifier" });
    return 2;
  }
  secrets.push(identifier);
  const accountId = typeof start.account_id === "string"
    && start.account_id.trim() ? start.account_id.trim() : "headless";
  const timeoutMs = Number.isInteger(start.timeout_ms)
    && start.timeout_ms >= 1000 ? start.timeout_ms : undefined;
  let attempt = 0;
  // The core asks through prompt() only for the verification code
  // (the identifier is always supplied up front).  Each prompt is
  // one need_otp event; the answer is the next stdin line.
  const prompt = async () => {
    attempt += 1;
    emit({ type: "need_otp", attempt });
    const line = await queue.next();
    if (line === null) {
      const error = new Error("登录已取消");
      error.code = "MUSE_HEADLESS_CANCELLED";
      throw error;
    }
    let code = line;
    try {
      const parsed = JSON.parse(line);
      if (parsed && typeof parsed === "object") {
        code = String(parsed.code ?? parsed.otp ?? "");
      }
    } catch { /* a bare code line is accepted too */ }
    code = code.trim();
    if (code) secrets.push(code);
    return code;
  };
  try {
    const credential = await loginImpl({
      accountId,
      identifier,
      proxyUrl: typeof start.proxy === "string" && start.proxy
        ? start.proxy : undefined,
      chromePath: typeof start.chrome_path === "string"
        && start.chrome_path ? start.chrome_path : undefined,
      ...(timeoutMs ? { timeoutMs } : {}),
      prompt,
      onEvent: (event) => {
        if (event && STAGES.has(event.stage)) {
          emit({ type: "stage", stage: event.stage,
                 ...(Number.isInteger(event.attempt)
                   ? { attempt: event.attempt } : {}) });
        }
      },
    });
    emit({ type: "done", credential });
    return 0;
  } catch (error) {
    emit({
      type: "error",
      code: String(error?.code || "MUSE_HEADLESS_LOGIN_FAILED"),
      message: scrub(error?.message || error, secrets),
      ...(error?.details?.stage
        ? { stage: String(error.details.stage) } : {}),
    });
    return 2;
  }
}

async function main() {
  const emit = (obj) => process.stdout.write(JSON.stringify(obj) + "\n");
  let loginImpl;
  try {
    loginImpl = loadLogin();
  } catch (error) {
    emit({ type: "error", code: "core_missing",
           message: "headless login core 不可用（vendor 未安装 "
             + "playwright-core？npm ci 后重试）: "
             + String(error?.message || error).slice(0, 200) });
    process.exit(2);
  }
  process.stdin.setEncoding("utf8");
  let pending = "";
  async function* stdinLines() {
    for await (const chunk of process.stdin) {
      pending += chunk;
      let index;
      while ((index = pending.indexOf("\n")) >= 0) {
        yield pending.slice(0, index);
        pending = pending.slice(index + 1);
      }
    }
    if (pending.trim()) yield pending;
  }
  process.exit(await runLoginWorker(
    { lines: stdinLines(), emit, loginImpl }));
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main();
}
