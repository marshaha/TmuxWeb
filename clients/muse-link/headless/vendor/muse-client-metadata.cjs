"use strict";

const CLIENT_HEADERS = new Map(Object.entries({
  "user-agent": "userAgent",
  "accept-language": "acceptLanguage",
  "sec-ch-ua": "secChUa",
  "sec-ch-ua-mobile": "secChUaMobile",
  "sec-ch-ua-platform": "secChUaPlatform",
  "sec-ch-ua-arch": "secChUaArch",
  "sec-ch-ua-bitness": "secChUaBitness",
  "sec-ch-ua-full-version-list": "secChUaFullVersionList",
  "sec-ch-ua-model": "secChUaModel",
  "sec-ch-ua-platform-version": "secChUaPlatformVersion",
  "sec-ch-ua-wow64": "secChUaWow64",
}));

const OUTPUT_HEADERS = new Map(Object.entries({
  userAgent: "User-Agent",
  acceptLanguage: "Accept-Language",
  secChUa: "sec-ch-ua",
  secChUaMobile: "sec-ch-ua-mobile",
  secChUaPlatform: "sec-ch-ua-platform",
  secChUaArch: "sec-ch-ua-arch",
  secChUaBitness: "sec-ch-ua-bitness",
  secChUaFullVersionList: "sec-ch-ua-full-version-list",
  secChUaModel: "sec-ch-ua-model",
  secChUaPlatformVersion: "sec-ch-ua-platform-version",
  secChUaWow64: "sec-ch-ua-wow64",
}));

const DEFAULT_CLIENT = Object.freeze({
  userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.7871.250 Safari/537.36",
  acceptLanguage: "zh-CN",
});

function normalizeClient(input) {
  if (input === undefined || input === null) return { ...DEFAULT_CLIENT };
  if (typeof input !== "object" || Array.isArray(input)) {
    throw Object.assign(new Error("Session client metadata must be an object"), {
      code: "MUSE_SESSION_INVALID",
    });
  }
  const client = {};
  for (const [key, output] of OUTPUT_HEADERS) {
    const value = input[key];
    if (value === undefined) continue;
    if (typeof value !== "string" || value.trim().length === 0 || /[\r\n]/.test(value)
      || value.length > 4096) {
      throw Object.assign(new Error(`Invalid session client field: ${key}`), {
        code: "MUSE_SESSION_INVALID",
      });
    }
    client[key] = value;
  }
  return { ...DEFAULT_CLIENT, ...client };
}

function parseRequestHeaderText(serialized) {
  if (typeof serialized !== "string" || serialized.trim().length === 0) {
    throw Object.assign(new Error("Request header text is empty"), {
      code: "MUSE_SESSION_INVALID",
    });
  }
  let cookieHeader = null;
  const rawClient = {};
  for (const line of serialized.split(/\r?\n/)) {
    const separator = line.indexOf(":");
    if (separator <= 0) continue;
    const name = line.slice(0, separator).trim().toLowerCase();
    const value = line.slice(separator + 1).trim();
    if (name === "cookie") {
      if (cookieHeader !== null || !value) {
        throw Object.assign(new Error("Request header text must contain one nonempty Cookie header"), {
          code: "MUSE_SESSION_INVALID",
        });
      }
      cookieHeader = value;
    } else if (CLIENT_HEADERS.has(name)) {
      rawClient[CLIENT_HEADERS.get(name)] = value;
    }
  }
  if (cookieHeader === null) {
    const singleLine = serialized.trim().replace(/^Cookie:\s*/i, "");
    if (/[\r\n]/.test(singleLine)) {
      throw Object.assign(new Error("No Cookie header found in request header text"), {
        code: "MUSE_SESSION_INVALID",
      });
    }
    cookieHeader = singleLine;
  }
  let gateway = null;
  const bodyStart = serialized.search(/\r?\n\r?\n/);
  if (bodyStart >= 0) {
    const body = serialized.slice(bodyStart).trim();
    if (body.startsWith("{")) {
      try {
        const payload = JSON.parse(body);
        if (typeof payload?.vmAddress === "string" && typeof payload?.vmName === "string") {
          gateway = { gatewayUrl: payload.vmAddress, vmId: payload.vmName };
        }
      } catch {}
    }
  }
  return { cookieHeader, client: normalizeClient(rawClient), gateway };
}

function requestHeaders(client) {
  const normalized = normalizeClient(client);
  const headers = {};
  for (const [key, output] of OUTPUT_HEADERS) {
    if (normalized[key] !== undefined) headers[output] = normalized[key];
  }
  return headers;
}

module.exports = {
  DEFAULT_CLIENT,
  normalizeClient,
  parseRequestHeaderText,
  requestHeaders,
};
