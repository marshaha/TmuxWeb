"use strict";

// Vendored 2026-12-27 from the owner-supplied
// muse-side-chat-internal-headless-2026-12-27 package (code only:
// this file, its test and chrome-muse-session-exporter/exporter.js;
// no account/session files).  Local divergence, kept minimal: the
// returned session export also carries nodeId (the exporter drops
// it, but the vendored Noise core in index.cjs requires
// gatewayUrl/vmId/nodeId, and a fresh server-side login has no
// pre-existing account bundle to merge it from).

const readline = require("node:readline/promises");
const { chromium } = require("playwright-core");
const { buildSessionExport, validateAccountId } = require("./chrome-muse-session-exporter/exporter.js");

const MUSE_LOGIN_URL = "https://muse.ai/";
const DEFAULT_HEADLESS_TIMEOUT_MS = 180000;
const MAX_CODE_ATTEMPTS = 3;
const LOGIN_NAVIGATION_ATTEMPTS = 2;
const CODE_INPUT_SELECTOR = [
  'input[autocomplete="one-time-code"]',
  'input[inputmode="numeric"]',
  'input[aria-label*="验证码"]',
  'input[placeholder*="验证码"]',
  'input[aria-label*="verification code" i]',
  'input[placeholder*="verification code" i]',
  'input[name*="code" i]',
].join(", ");
const IDENTIFIER_INPUT_SELECTOR = [
  'input[aria-label="手机号或邮箱"]',
  'input[placeholder="手机号或邮箱"]',
  'input[name="email"]',
  'input[type="email"]',
  'input[type="tel"]',
].join(", ");

function headlessLoginError(code, message) {
  const error = new Error(message);
  error.code = code;
  return error;
}

function macosUserAgent(browserVersion) {
  const major = String(browserVersion || "").split(".")[0];
  if (!/^\d+$/.test(major)) {
    throw headlessLoginError("MUSE_HEADLESS_BROWSER_UNAVAILABLE", "Cannot determine the Chrome version");
  }
  return `Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${major}.0.0.0 Safari/537.36`;
}

function requiredValue(value, name) {
  if (typeof value !== "string" || value.trim().length === 0) {
    throw headlessLoginError("MUSE_HEADLESS_INPUT_REQUIRED", `${name} is required`);
  }
  return value.trim();
}

function safeUrl(value) {
  try {
    const url = new URL(value);
    return `${url.origin}${url.pathname}`;
  } catch {
    return "unknown";
  }
}

function redactDiagnosticText(value, secrets) {
  let text = String(value ?? "").replace(/\u001b\[[0-9;]*m/g, "");
  for (const secret of secrets) {
    if (typeof secret === "string" && secret.length >= 3) {
      const flexible = Array.from(secret)
        .map((character) => character.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
        .join("\\s*");
      text = text.replace(new RegExp(flexible, "g"), "[REDACTED]");
    }
  }
  return text;
}

async function pageDiagnostic(page, secrets) {
  if (!page) return null;
  try {
    const summary = await page.evaluate(() => ({
      url: location.href,
      title: document.title,
      text: (document.body?.innerText || "").slice(0, 2000),
      gatewayReady: Boolean(
        globalThis.__hatchEarlyGatewayRuntimeState?.activeRuntime?.getSnapshot?.()
          ?.connectionAuthority?.gatewayUrl
        && globalThis.__hatch_store__?.getState?.()?.deviceContext?.local?.deviceId,
      ),
      controls: Array.from(document.querySelectorAll("button, input")).slice(0, 40).map((element) => ({
        tag: element.tagName.toLowerCase(),
        type: element.getAttribute("type"),
        text: (element.innerText || "").trim().slice(0, 120),
        disabled: element.disabled === true,
        name: element.getAttribute("name"),
        autocomplete: element.getAttribute("autocomplete"),
        placeholder: element.getAttribute("placeholder"),
        ariaLabel: element.getAttribute("aria-label"),
        event: element.getAttribute("data-pel-click"),
      })),
    }));
    return {
      ...summary,
      url: safeUrl(summary.url),
      title: redactDiagnosticText(summary.title, secrets),
      text: redactDiagnosticText(summary.text, secrets),
    };
  } catch {
    return { unavailable: true, url: safeUrl(page.url?.()) };
  }
}

function normalizePlaywrightCookie(cookie) {
  return {
    name: cookie.name,
    value: cookie.value,
    domain: cookie.domain,
    path: cookie.path || "/",
    secure: cookie.secure !== false,
    httpOnly: cookie.httpOnly === true,
    ...(Number.isFinite(cookie.expires) && cookie.expires > 0
      ? { expirationDate: cookie.expires }
      : {}),
    ...(cookie.sameSite === "Lax" ? { sameSite: "lax" } : {}),
    ...(cookie.sameSite === "Strict" ? { sameSite: "strict" } : {}),
    ...(cookie.sameSite === "None" ? { sameSite: "no_restriction" } : {}),
  };
}

async function firstVisible(locator) {
  const count = await locator.count();
  for (let index = 0; index < count; index += 1) {
    const candidate = locator.nth(index);
    if (await candidate.isVisible()) return candidate;
  }
  return null;
}

async function visibleCodeInputs(page) {
  const locator = page.locator(CODE_INPUT_SELECTOR);
  const inputs = [];
  const count = await locator.count();
  for (let index = 0; index < count; index += 1) {
    const candidate = locator.nth(index);
    if (await candidate.isVisible()) inputs.push(candidate);
  }
  return inputs;
}

async function hasGatewayContext(page) {
  return page.evaluate(() => {
    const snapshot = globalThis.__hatchEarlyGatewayRuntimeState?.activeRuntime?.getSnapshot?.();
    const authority = snapshot?.connectionAuthority;
    const nodeId = globalThis.__hatch_store__?.getState?.()?.deviceContext?.local?.deviceId;
    return Boolean(authority?.gatewayUrl && authority?.vmName && nodeId);
  }).catch(() => false);
}

async function readGatewayContext(page) {
  return page.evaluate(async () => {
    const formatBrands = (brands) => {
      if (!Array.isArray(brands) || brands.length === 0) return undefined;
      return brands
        .filter((item) => item && typeof item.brand === "string" && typeof item.version === "string")
        .map((item) => JSON.stringify(item.brand) + ";v=" + JSON.stringify(item.version))
        .join(", ");
    };
    const snapshot = globalThis.__hatchEarlyGatewayRuntimeState?.activeRuntime?.getSnapshot?.();
    const authority = snapshot?.connectionAuthority;
    const nodeId = globalThis.__hatch_store__?.getState?.()?.deviceContext?.local?.deviceId;
    if (!authority?.gatewayUrl || !authority?.vmName || !nodeId) return null;
    const client = {
      userAgent: navigator.userAgent,
      acceptLanguage: navigator.language || "en-US",
    };
    const data = navigator.userAgentData;
    if (data) {
      const brands = formatBrands(data.brands);
      if (brands) client.secChUa = brands;
      client.secChUaMobile = data.mobile ? "?1" : "?0";
      if (data.platform) client.secChUaPlatform = JSON.stringify(data.platform);
      if (typeof data.getHighEntropyValues === "function") {
        try {
          const high = await data.getHighEntropyValues([
            "architecture", "bitness", "fullVersionList", "model", "platformVersion", "wow64",
          ]);
          const full = formatBrands(high.fullVersionList);
          if (full) client.secChUaFullVersionList = full;
          if (high.architecture) client.secChUaArch = JSON.stringify(high.architecture);
          if (high.bitness) client.secChUaBitness = JSON.stringify(high.bitness);
          if (high.model) client.secChUaModel = JSON.stringify(high.model);
          if (high.platformVersion) client.secChUaPlatformVersion = JSON.stringify(high.platformVersion);
          if (typeof high.wow64 === "boolean") client.secChUaWow64 = high.wow64 ? "?1" : "?0";
        } catch {}
      }
    }
    return { gatewayUrl: authority.gatewayUrl, vmId: authority.vmName, nodeId, client };
  });
}

async function waitForCodeOrGateway(page, deadline) {
  while (Date.now() < deadline) {
    if (await hasGatewayContext(page)) return { ready: true, inputs: [] };
    const inputs = await visibleCodeInputs(page);
    if (inputs.length > 0) return { ready: false, inputs };
    const password = await firstVisible(page.locator('input[type="password"]'));
    if (password) {
      throw headlessLoginError(
        "MUSE_HEADLESS_MANUAL_REQUIRED",
        "The login flow requires a password or another unsupported challenge; use browser reconnect",
      );
    }
    await page.waitForTimeout(250);
  }
  throw headlessLoginError(
    "MUSE_HEADLESS_TIMEOUT",
    "Headless login did not reach a verification-code step or an authenticated chat in time",
  );
}

async function waitForCodeResult(page, inputs, deadline) {
  while (Date.now() < deadline) {
    if (await hasGatewayContext(page)) return { ready: true, reason: "gateway-ready" };
    const invalidCode = await page.evaluate(() => (
      /incorrect|invalid|wrong|expired|不正确|验证码错误|无效|已过期/i.test(document.body?.innerText || "")
    )).catch(() => false);
    if (invalidCode) return { ready: false, retry: true, reason: "code-rejected" };
    const identifier = await firstVisible(page.locator(IDENTIFIER_INPUT_SELECTOR));
    if (identifier) return { ready: false, retry: false, reason: "identifier-returned" };
    // Hidden or detached inputs usually mean navigation is in progress. Never
    // interpret that alone as failure and ask for the same OTP a second time.
    await page.waitForTimeout(250);
  }
  throw headlessLoginError(
    "MUSE_HEADLESS_TIMEOUT",
    "The verification-code step did not reach an authenticated gateway in time",
  );
}

async function submitVisibleForm(page, { verificationCode = false } = {}) {
  const submit = await firstVisible(page.locator('button[type="submit"]'));
  if (!submit) {
    if (verificationCode) return { clicked: false, reason: "auto-submit" };
    throw headlessLoginError(
      "MUSE_HEADLESS_MANUAL_REQUIRED",
      "No visible login submit control was found; use browser reconnect",
    );
  }
  if (verificationCode) {
    const enabled = await submit.isEnabled().catch(() => false);
    if (!enabled) return { clicked: false, reason: "disabled-or-detached" };
  }
  try {
    await submit.click(verificationCode ? { timeout: 3000, noWaitAfter: true } : {});
    return { clicked: true };
  } catch (error) {
    if (!verificationCode) throw error;
    // Muse may auto-submit a complete OTP and detach this button during navigation.
    // The authentication result, not the click promise, determines success.
    return { clicked: false, reason: "navigation-pending" };
  }
}

async function openLoginPage(page, timeoutMs) {
  let lastError;
  for (let attempt = 0; attempt < LOGIN_NAVIGATION_ATTEMPTS; attempt += 1) {
    try {
      return await page.goto(MUSE_LOGIN_URL, {
        waitUntil: "domcontentloaded",
        timeout: Math.min(timeoutMs, 45000),
      });
    } catch (error) {
      lastError = error;
      if (attempt + 1 < LOGIN_NAVIGATION_ATTEMPTS) await page.waitForTimeout(500);
    }
  }
  const wrapped = headlessLoginError(
    "MUSE_HEADLESS_TIMEOUT",
    `Muse login page could not be loaded after ${LOGIN_NAVIGATION_ATTEMPTS} attempts; retry the command`,
  );
  wrapped.cause = lastError;
  throw wrapped;
}

function createTerminalPrompt() {
  const interface_ = readline.createInterface({ input: process.stdin, output: process.stderr });
  return {
    question: (message) => interface_.question(message),
    close: () => interface_.close(),
  };
}

async function headlessLogin({
  accountId,
  identifier,
  verificationCode = null,
  proxyUrl,
  chromePath,
  timeoutMs = DEFAULT_HEADLESS_TIMEOUT_MS,
  chromiumImpl = chromium,
  prompt,
  onEvent,
}) {
  const id = validateAccountId(accountId);
  if (!Number.isInteger(timeoutMs) || timeoutMs < 1000) {
    throw headlessLoginError("MUSE_ARGUMENT_INVALID", "timeoutMs must be an integer of at least 1000");
  }
  const terminalPrompt = !prompt && (identifier == null || verificationCode == null)
    ? createTerminalPrompt()
    : null;
  const ask = prompt ?? terminalPrompt?.question;
  let suppliedCode = verificationCode;
  const startedAt = Date.now();
  const events = [];
  const secrets = [];
  let currentStage = "launch";
  let browser;
  let page;
  let restartCompleted = false;
  const emit = (stage, detail = {}) => {
    const event = { elapsedMs: Date.now() - startedAt, stage, ...detail };
    events.push(event);
    if (events.length > 100) events.shift();
    try { onEvent?.(event); } catch {}
  };
  try {
    const launchOptions = {
      headless: true,
      ...(chromePath ? { executablePath: chromePath } : { channel: "chrome" }),
      ...(proxyUrl && proxyUrl.toLowerCase() !== "none" ? { proxy: { server: proxyUrl } } : {}),
    };
    browser = await chromiumImpl.launch(launchOptions);
    const userAgent = macosUserAgent(browser.version());
    emit("browser-launched", { userAgent });
    const context = await browser.newContext({ locale: "zh-CN", userAgent });
    page = await context.newPage();
    if (typeof page.on === "function") {
      page.on("framenavigated", (frame) => {
        if (frame === page.mainFrame()) emit("navigation", { url: safeUrl(frame.url()) });
      });
      page.on("response", (response) => {
        const url = response.url();
        const resourceType = response.request().resourceType();
        if (new URL(url).hostname === "muse.ai"
          && new URL(url).pathname === "/api/auth/native/restart"
          && response.status() >= 200 && response.status() < 300) {
          restartCompleted = true;
        }
        if (["document", "fetch", "xhr"].includes(resourceType)
          && /(^|\.)muse\.ai$|(^|\.)meta\.com$/.test(new URL(url).hostname)) {
          emit("http", {
            method: response.request().method(),
            status: response.status(),
            resourceType,
            url: safeUrl(url),
          });
        }
      });
      page.on("requestfailed", (request) => {
        emit("request-failed", {
          method: request.method(),
          resourceType: request.resourceType(),
          url: safeUrl(request.url()),
          error: request.failure()?.errorText || "unknown",
        });
      });
    }
    const deadline = Date.now() + timeoutMs;
    currentStage = "open-login";
    emit(currentStage);
    await openLoginPage(page, timeoutMs);
    if (await hasGatewayContext(page)) {
      throw headlessLoginError(
        "MUSE_HEADLESS_EXISTING_SESSION",
        "The clean headless context unexpectedly started with an authenticated session",
      );
    }

    currentStage = "identifier";
    emit(currentStage);
    const loginIdentifier = requiredValue(
      identifier ?? await ask("手机号或邮箱: "),
      "identifier",
    );
    secrets.push(loginIdentifier);
    const identifierInput = await firstVisible(page.locator(IDENTIFIER_INPUT_SELECTOR));
    if (!identifierInput) {
      throw headlessLoginError(
        "MUSE_HEADLESS_MANUAL_REQUIRED",
        "The Muse identifier input was not found; use browser reconnect",
      );
    }
    await identifierInput.fill(loginIdentifier);
    emit("identifier-filled");
    await submitVisibleForm(page);
    emit("identifier-submitted");
    await page.waitForTimeout(750);
    if (restartCompleted && !(await hasGatewayContext(page))
      && (await visibleCodeInputs(page)).length === 0) {
      const restartInput = await firstVisible(page.locator(IDENTIFIER_INPUT_SELECTOR));
      if (restartInput) {
        restartCompleted = false;
        currentStage = "identifier-after-restart";
        emit(currentStage);
        await restartInput.fill(loginIdentifier);
        await submitVisibleForm(page);
        emit("identifier-resubmitted-after-restart");
      }
    }

    let authenticated = await hasGatewayContext(page);
    for (let attempt = 0; !authenticated && attempt < MAX_CODE_ATTEMPTS; attempt += 1) {
      currentStage = "waiting-code";
      emit(currentStage, { attempt: attempt + 1 });
      const progress = await waitForCodeOrGateway(page, deadline);
      if (progress.ready) {
        authenticated = true;
        break;
      }
      emit("code-required", { inputCount: progress.inputs.length });
      const code = requiredValue(suppliedCode ?? await ask("验证码: "), "verification code");
      suppliedCode = null;
      secrets.push(code);
      if (progress.inputs.length === 1) {
        await progress.inputs[0].fill(code);
      } else {
        const characters = Array.from(code);
        if (characters.length !== progress.inputs.length) {
          throw headlessLoginError(
            "MUSE_HEADLESS_CODE_FORMAT",
            `The login page expects ${progress.inputs.length} verification-code characters`,
          );
        }
        for (let index = 0; index < progress.inputs.length; index += 1) {
          await progress.inputs[index].fill(characters[index]);
        }
      }
      currentStage = "submit-code";
      emit("code-filled", { inputCount: progress.inputs.length });
      const submission = await submitVisibleForm(page, { verificationCode: true });
      emit("code-submit-result", submission);
      currentStage = "waiting-auth";
      const result = await waitForCodeResult(page, progress.inputs, deadline);
      emit("code-auth-result", result);
      if (result.ready) {
        authenticated = true;
        break;
      }
      if (!result.retry) {
        throw headlessLoginError(
          "MUSE_HEADLESS_LOGIN_INCOMPLETE",
          `Headless login returned to the identifier step: ${result.reason}`,
        );
      }
      if (verificationCode !== null) {
        throw headlessLoginError(
          "MUSE_HEADLESS_CODE_REJECTED",
          "The supplied one-time code was not accepted; provide a fresh code",
        );
      }
    }
    if (!authenticated) {
      throw headlessLoginError(
        "MUSE_HEADLESS_LOGIN_INCOMPLETE",
        "Headless login did not authenticate; check the code or use browser reconnect for additional challenges",
      );
    }

    currentStage = "export";
    emit(currentStage);
    const gatewayContext = await readGatewayContext(page);
    if (!gatewayContext) {
      throw headlessLoginError(
        "MUSE_HEADLESS_CONTEXT_UNAVAILABLE",
        "The authenticated page did not expose complete gateway and device context",
      );
    }
    const cookies = await context.cookies([MUSE_LOGIN_URL, `${MUSE_LOGIN_URL}api/hatch/token`]);
    emit("session-context-ready", { cookieCount: cookies.length });
    currentStage = "complete";
    return {
      ...buildSessionExport({
        accountId: id,
        cookies: cookies.map(normalizePlaywrightCookie),
        context: gatewayContext,
      }),
      nodeId: gatewayContext.nodeId,
    };
  } catch (error) {
    let failure = error;
    if (!failure?.code) {
      if (failure?.name === "TimeoutError" || /Timeout\s+\d+ms\s+exceeded/i.test(failure?.message ?? "")) {
        failure = headlessLoginError("MUSE_HEADLESS_TIMEOUT", "Headless login timed out");
      } else {
        failure = headlessLoginError(
          "MUSE_HEADLESS_LOGIN_FAILED",
          redactDiagnosticText(failure?.message ?? failure, secrets),
        );
      }
    }
    if (failure.code === "MUSE_HEADLESS_TIMEOUT" && !failure.message.includes(currentStage)) {
      failure.message = `${failure.message}; stage: ${currentStage}`;
    }
    failure.details = {
      ...(failure.details || {}),
      stage: currentStage,
      events: events.slice(-40),
      page: await pageDiagnostic(page, secrets),
    };
    throw failure;
  } finally {
    terminalPrompt?.close();
    if (browser) await browser.close();
  }
}

module.exports = {
  DEFAULT_HEADLESS_TIMEOUT_MS,
  MUSE_LOGIN_URL,
  headlessLogin,
  macosUserAgent,
  normalizePlaywrightCookie,
  redactDiagnosticText,
};
