"use strict";

// Vendored with muse-headless-login.cjs (2026-12-27); the upstream
// muse-cli reconnect tests are dropped (the CLI is not vendored).


const test = require("node:test");
const assert = require("node:assert/strict");
const {
  headlessLogin,
  normalizePlaywrightCookie,
  redactDiagnosticText,
} = require("./muse-headless-login.cjs");

function fakeBrowser({
  password = false,
  autoSubmit = false,
  clickTimeout = false,
  delayedAuth = false,
  progressAlert = false,
  identifierClickTimeout = false,
  restartOnce = false,
  navigationFailures = 0,
} = {}) {
  const events = [];
  const captured = {};
  const pageHandlers = {};
  let remainingNavigationFailures = navigationFailures;
  let navigationPolls = 0;
  let restartEmitted = false;
  const page = {
    state: "login",
    on(event, handler) { pageHandlers[event] = handler; },
    mainFrame() { return null; },
    async goto(url) {
      events.push(["goto", url]);
      if (remainingNavigationFailures > 0) {
        remainingNavigationFailures -= 1;
        throw Object.assign(new Error("Timeout 45000ms exceeded"), { name: "TimeoutError" });
      }
    },
    async waitForTimeout() {
      if (page.state === "navigating" || (delayedAuth && navigationPolls > 0 && page.state === "code")) {
        navigationPolls += 1;
        page.state = navigationPolls >= 2 ? "ready" : "code";
      }
    },
    locator(selector) {
      const kind = selector.includes("one-time-code") ? "code"
        : selector.includes("手机号或邮箱") ? "identifier"
          : selector === 'button[type="submit"]' ? "submit"
            : selector === 'input[type="password"]' ? "password" : "other";
      const visible = () => kind === "code" ? page.state === "code"
        : kind === "identifier" ? page.state === "login"
          : kind === "submit" ? ["login", "code"].includes(page.state)
            : kind === "password" ? page.state === "password" : false;
      const locator = {
        async count() { return visible() ? 1 : 0; },
        nth() { return locator; },
        async isVisible() { return visible(); },
        async isEnabled() { return !(kind === "submit" && page.state === "code" && autoSubmit); },
        async fill(value) {
          events.push(["fill", kind, value]);
          if (kind === "code" && autoSubmit) page.state = "ready";
          if (kind === "code" && delayedAuth) page.state = "navigating";
        },
        async click() {
          events.push(["submit", page.state]);
          if (page.state === "login") {
            if (identifierClickTimeout) {
              throw Object.assign(new Error("Timeout 30000ms exceeded"), { name: "TimeoutError" });
            }
            if (restartOnce && !restartEmitted) {
              restartEmitted = true;
              pageHandlers.response?.({
                url: () => "https://muse.ai/api/auth/native/restart",
                status: () => 201,
                request: () => ({ resourceType: () => "fetch", method: () => "POST" }),
              });
              return;
            }
            page.state = password ? "password" : "code";
          } else if (page.state === "code") {
            page.state = "ready";
            if (clickTimeout) {
              throw Object.assign(new Error("Timeout 30000ms exceeded; element detached"), {
                name: "TimeoutError",
              });
            }
          }
        },
      };
      return locator;
    },
    getByRole() {
      const visible = () => progressAlert && ["code", "navigating"].includes(page.state);
      const locator = {
        async count() { return visible() ? 1 : 0; },
        nth() { return locator; },
        async isVisible() { return visible(); },
      };
      return locator;
    },
    async evaluate(fn) {
      const source = fn.toString();
      if (source.includes("formatBrands")) {
        return {
          gatewayUrl: "wss://gateway.example.test/",
          vmId: "vm-personal",
          nodeId: "node-personal",
          client: { userAgent: captured.contextOptions.userAgent, acceptLanguage: "zh-CN" },
        };
      }
      if (source.includes("controls:")) {
        return {
          url: "https://muse.ai/?private-query=1",
          title: "Muse",
          text: "Login person@example.test",
          gatewayReady: false,
          controls: [],
        };
      }
      return page.state === "ready";
    },
  };
  const context = {
    async newPage() { return page; },
    async cookies() {
      return [{
        name: "hatch_sess",
        value: "fake-session-cookie",
        domain: ".muse.ai",
        path: "/",
        secure: true,
        httpOnly: true,
        expires: 2000000000,
        sameSite: "Lax",
      }];
    },
  };
  const browser = {
    version() { return "159.0.8154.113"; },
    async newContext(options) {
      captured.contextOptions = options;
      return context;
    },
    async close() { events.push(["close"]); },
  };
  return { browser, captured, events, page };
}

test("Headless 登录用真实验证码完成标识、提交和会话导出", async () => {
  const fake = fakeBrowser();
  let launchOptions;
  const prompts = [];
  const payload = await headlessLogin({
    accountId: "personal",
    identifier: "+15550000000",
    proxyUrl: "http://127.0.0.1:7890",
    chromiumImpl: { launch: async (options) => {
      launchOptions = options;
      return fake.browser;
    } },
    prompt: async (message) => {
      prompts.push(message);
      return "123456";
    },
  });

  assert.equal(launchOptions.headless, true);
  assert.equal(launchOptions.channel, "chrome");
  assert.equal(launchOptions.proxy.server, "http://127.0.0.1:7890");
  assert.match(fake.captured.contextOptions.userAgent, /Macintosh; Intel Mac OS X 10_15_7/);
  assert.match(fake.captured.contextOptions.userAgent, /Chrome\/159\.0\.0\.0/);
  assert.doesNotMatch(fake.captured.contextOptions.userAgent, /HeadlessChrome/);
  assert.deepEqual(prompts, ["验证码: "]);
  assert.equal(payload.kind, "muse-session-export");
  assert.equal(payload.accountId, "personal");
  assert.equal(payload.gateway.vmId, "vm-personal");
  assert.equal(payload.nodeId, "node-personal");
  assert.equal(payload.client.userAgent, fake.captured.contextOptions.userAgent);
  assert.equal(payload.cookies[0].name, "hatch_sess");
  assert.equal(payload.cookies[0].sameSite, "lax");
  assert.equal(fake.events.at(-1)[0], "close");
  assert.deepEqual(fake.events.filter(([event]) => event === "fill"), [
    ["fill", "identifier", "+15550000000"],
    ["fill", "code", "123456"],
  ]);
});

test("一次性验证码参数可在没有终端输入时完成登录", async () => {
  const fake = fakeBrowser();
  const payload = await headlessLogin({
    accountId: "personal",
    identifier: "person@example.test",
    verificationCode: "123456",
    chromiumImpl: { launch: async () => fake.browser },
  });
  assert.equal(payload.accountId, "personal");
  assert.deepEqual(fake.events.filter(([event]) => event === "fill"), [
    ["fill", "identifier", "person@example.test"],
    ["fill", "code", "123456"],
  ]);
});

test("restart 成功但仍在账号页时只重新推进一次", async () => {
  const fake = fakeBrowser({ restartOnce: true });
  const payload = await headlessLogin({
    accountId: "personal",
    identifier: "person@example.test",
    verificationCode: "123456",
    chromiumImpl: { launch: async () => fake.browser },
  });
  assert.equal(payload.accountId, "personal");
  assert.deepEqual(fake.events.filter(([event]) => event === "submit"), [
    ["submit", "login"],
    ["submit", "login"],
    ["submit", "code"],
  ]);
  assert.equal(fake.events.filter(([event, kind]) => event === "fill" && kind === "identifier").length, 2);
});

test("验证码自动提交且按钮 disabled 时直接等待认证成功", async () => {
  const fake = fakeBrowser({ autoSubmit: true });
  const payload = await headlessLogin({
    accountId: "personal",
    identifier: "person@example.test",
    chromiumImpl: { launch: async () => fake.browser },
    prompt: async () => "123456",
  });
  assert.equal(payload.accountId, "personal");
  assert.deepEqual(fake.events.filter(([event]) => event === "submit"), [["submit", "login"]]);
  assert.equal(fake.events.at(-1)[0], "close");
});

test("验证码点击超时但页面已经导航时不误报失败", async () => {
  const fake = fakeBrowser({ clickTimeout: true });
  const payload = await headlessLogin({
    accountId: "personal",
    identifier: "person@example.test",
    chromiumImpl: { launch: async () => fake.browser },
    prompt: async () => "123456",
  });
  assert.equal(payload.gateway.vmId, "vm-personal");
  assert.deepEqual(fake.events.filter(([event]) => event === "submit"), [
    ["submit", "login"],
    ["submit", "code"],
  ]);
});

test("Muse 登录页加载超时自动进行一次安全重试", async () => {
  const fake = fakeBrowser({ navigationFailures: 1 });
  const payload = await headlessLogin({
    accountId: "personal",
    identifier: "person@example.test",
    chromiumImpl: { launch: async () => fake.browser },
    prompt: async () => "123456",
  });
  assert.equal(payload.accountId, "personal");
  assert.equal(fake.events.filter(([event]) => event === "goto").length, 2);
});

test("认证跳转中验证码框重新出现也不会重复询问同一个验证码", async () => {
  const fake = fakeBrowser({ delayedAuth: true, progressAlert: true });
  let prompts = 0;
  const payload = await headlessLogin({
    accountId: "personal",
    identifier: "person@example.test",
    chromiumImpl: { launch: async () => fake.browser },
    prompt: async () => { prompts += 1; return "123456"; },
  });
  assert.equal(payload.accountId, "personal");
  assert.equal(prompts, 1);
});

test("超时错误包含阶段、事件和脱敏页面摘要", async () => {
  const fake = fakeBrowser({ identifierClickTimeout: true });
  const identifier = "person@example.test";
  await assert.rejects(headlessLogin({
    accountId: "personal",
    identifier,
    chromiumImpl: { launch: async () => fake.browser },
    prompt: async () => "123456",
  }), (error) => {
    assert.equal(error.code, "MUSE_HEADLESS_TIMEOUT");
    assert.equal(error.details.stage, "identifier");
    assert.ok(error.details.events.length > 0);
    assert.equal(error.details.page.url, "https://muse.ai/");
    assert.equal(error.details.page.text.includes(identifier), false);
    assert.equal(JSON.stringify(error.details).includes(identifier), false);
    return true;
  });
});

test("Headless 遇到密码或其他不支持挑战时关闭浏览器并要求人工接管", async () => {
  const fake = fakeBrowser({ password: true });
  let prompts = 0;
  await assert.rejects(headlessLogin({
    accountId: "personal",
    identifier: "person@example.test",
    chromiumImpl: { launch: async () => fake.browser },
    prompt: async () => { prompts += 1; return "123456"; },
  }), { code: "MUSE_HEADLESS_MANUAL_REQUIRED" });
  assert.equal(prompts, 0);
  assert.equal(fake.events.at(-1)[0], "close");
});

test("诊断脱敏覆盖逐行显示的验证码", () => {
  assert.equal(
    redactDiagnosticText("安全码\n1\n2\n3\n4\n5\n6", ["123456"]),
    "安全码\n[REDACTED]",
  );
});

test("Playwright Cookie 转换为现有会话导入格式", () => {
  assert.deepEqual(normalizePlaywrightCookie({
    name: "hatch_sess",
    value: "secret",
    domain: ".muse.ai",
    path: "/",
    secure: true,
    httpOnly: true,
    expires: -1,
    sameSite: "None",
  }), {
    name: "hatch_sess",
    value: "secret",
    domain: ".muse.ai",
    path: "/",
    secure: true,
    httpOnly: true,
    sameSite: "no_restriction",
  });
});
