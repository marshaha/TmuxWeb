(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.MuseSessionExporter = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  function validateAccountId(value) {
    const accountId = typeof value === "string" ? value.trim() : "";
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(accountId)) {
      throw new Error("账号 ID 需以字母或数字开头，仅含字母、数字、_ 或 -");
    }
    return accountId;
  }

  function normalizeCookie(cookie) {
    const normalized = {
      name: cookie.name,
      value: cookie.value,
      domain: cookie.domain,
      path: cookie.path || "/",
      secure: cookie.secure !== false,
      httpOnly: cookie.httpOnly === true,
    };
    if (Number.isFinite(cookie.expirationDate)) {
      normalized.expires = new Date(cookie.expirationDate * 1000).toISOString();
    }
    if (cookie.sameSite === "lax" || cookie.sameSite === "strict") {
      normalized.sameSite = cookie.sameSite;
    } else if (cookie.sameSite === "no_restriction") {
      normalized.sameSite = "none";
    }
    return normalized;
  }

  function buildSessionExport({ accountId, cookies, context }) {
    const id = validateAccountId(accountId);
    if (!context?.gatewayUrl || !context?.vmId) {
      throw new Error("当前页面没有完整网关信息，请在已登录的 Muse 聊天页面重试");
    }
    const normalizedCookies = (Array.isArray(cookies) ? cookies : [])
      .filter((cookie) => {
        const domain = String(cookie?.domain || "").toLowerCase().replace(/^\./, "");
        return domain === "muse.ai" || domain.endsWith(".muse.ai");
      })
      .map(normalizeCookie);
    if (!normalizedCookies.some((cookie) => cookie.name === "hatch_sess" && cookie.value)) {
      throw new Error("未找到 Muse 登录会话，请先登录当前账号");
    }
    return {
      kind: "muse-session-export",
      version: 1,
      accountId: id,
      cookies: normalizedCookies,
      client: context.client || {},
      gateway: {
        gatewayUrl: context.gatewayUrl,
        vmId: context.vmId,
      },
    };
  }

  function downloadName(accountId, now = new Date()) {
    const id = validateAccountId(accountId);
    const stamp = now.toISOString().replace(/[-:]/g, "").replace(/\.\d{3}Z$/, "Z");
    return `muse-session-${id}-${stamp}.json`;
  }

  return Object.freeze({ buildSessionExport, downloadName, validateAccountId });
});
