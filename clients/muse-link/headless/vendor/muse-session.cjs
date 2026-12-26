"use strict";

const fs = require("node:fs");
const path = require("node:path");
const https = require("node:https");
const { randomUUID } = require("node:crypto");
const { Cookie, CookieJar } = require("tough-cookie");
const { HttpsProxyAgent } = require("https-proxy-agent");
const {
  normalizeClient,
  parseRequestHeaderText,
  requestHeaders,
} = require("./muse-client-metadata.cjs");

const MUSE_ORIGIN = "https://muse.ai";
const TOKEN_URL = `${MUSE_ORIGIN}/api/hatch/token`;
const SESSION_KIND = "muse-session";
const SESSION_EXPORT_KIND = "muse-session-export";

function sessionError(code, message) {
  const error = new Error(message);
  error.code = code;
  return error;
}

function requiredString(value, name) {
  if (typeof value !== "string" || value.trim().length === 0) {
    throw sessionError("MUSE_SESSION_INVALID", `${name} must be a non-empty string`);
  }
  return value;
}

function atomicWriteJson(file, value) {
  const resolved = path.resolve(file);
  fs.mkdirSync(path.dirname(resolved), { recursive: true, mode: 0o700 });
  const temporary = path.join(
    path.dirname(resolved),
    `.${path.basename(resolved)}.${process.pid}.${randomUUID()}.tmp`,
  );
  let descriptor;
  let pending = true;
  try {
    descriptor = fs.openSync(temporary, "wx", 0o600);
    fs.writeFileSync(descriptor, `${JSON.stringify(value, null, 2)}\n`, "utf8");
    fs.fsyncSync(descriptor);
    fs.closeSync(descriptor);
    descriptor = undefined;
    fs.renameSync(temporary, resolved);
    pending = false;
    fs.chmodSync(resolved, 0o600);
  } finally {
    if (descriptor !== undefined) {
      try { fs.closeSync(descriptor); } catch {}
    }
    if (pending) {
      try { fs.rmSync(temporary, { force: true }); } catch {}
    }
  }
}

function resolveSessionPath(configPath, sessionFile) {
  requiredString(sessionFile, "sessionFile");
  const root = path.dirname(path.resolve(configPath));
  const resolved = path.resolve(root, sessionFile);
  const relative = path.relative(root, resolved);
  if (!relative || relative.startsWith("..") || path.isAbsolute(relative)) {
    throw sessionError(
      "MUSE_SESSION_PATH_INVALID",
      "sessionFile must identify a separate file inside the configuration directory",
    );
  }
  return resolved;
}

function assertMuseCookie(input, index) {
  if (!input || typeof input !== "object" || Array.isArray(input)) {
    throw sessionError("MUSE_SESSION_INVALID", `cookies[${index}] must be an object`);
  }
  const name = requiredString(input.name, `cookies[${index}].name`);
  if (!/^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/.test(name)) {
    throw sessionError("MUSE_SESSION_INVALID", `cookies[${index}].name is invalid`);
  }
  const value = requiredString(input.value, `cookies[${index}].value`);
  if (/[\r\n;]/.test(value)) {
    throw sessionError("MUSE_SESSION_INVALID", `cookies[${index}].value is invalid`);
  }
  const inputDomain = requiredString(input.domain ?? "muse.ai", `cookies[${index}].domain`)
    .toLowerCase();
  if (inputDomain !== "muse.ai" && inputDomain !== ".muse.ai" && !inputDomain.endsWith(".muse.ai")) {
    throw sessionError("MUSE_SESSION_INVALID", "Only muse.ai cookies can be imported");
  }
  const domain = inputDomain.replace(/^\./, "");
  const cookiePath = input.path ?? "/";
  if (typeof cookiePath !== "string" || !cookiePath.startsWith("/") || /[\r\n;]/.test(cookiePath)) {
    throw sessionError("MUSE_SESSION_INVALID", `cookies[${index}].path is invalid`);
  }
  return new Cookie({
    key: name,
    value,
    domain,
    path: cookiePath,
    secure: true,
    httpOnly: input.httpOnly !== false,
    ...(typeof input.sameSite === "string" ? { sameSite: input.sameSite } : {}),
    ...(typeof input.expires === "string" || typeof input.expires === "number"
      ? { expires: new Date(input.expires) }
      : {}),
  });
}

function jarFromExport(payload, expectedAccountId) {
  if (payload?.kind !== SESSION_EXPORT_KIND || payload.version !== 1) {
    throw sessionError("MUSE_SESSION_INVALID", "Unexpected session export format");
  }
  if (payload.accountId !== expectedAccountId) {
    throw sessionError("MUSE_SESSION_ACCOUNT_MISMATCH", "Session export belongs to a different accountId");
  }
  if (!Array.isArray(payload.cookies) || payload.cookies.length === 0) {
    throw sessionError("MUSE_SESSION_INVALID", "At least one muse.ai cookie is required");
  }
  const jar = new CookieJar();
  for (const [index, input] of payload.cookies.entries()) {
    jar.setCookieSync(assertMuseCookie(input, index), `${MUSE_ORIGIN}/`);
  }
  return { jar, client: normalizeClient(payload.client), gateway: payload.gateway ?? null };
}

function jarFromCookieHeader(serialized) {
  const { cookieHeader, client, gateway } = parseRequestHeaderText(serialized);
  const jar = new CookieJar();
  const parts = cookieHeader.split(";");
  for (const [index, part] of parts.entries()) {
    const separator = part.indexOf("=");
    if (separator <= 0) {
      throw sessionError("MUSE_SESSION_INVALID", `Cookie segment ${index + 1} is invalid`);
    }
    const cookie = assertMuseCookie({
      name: part.slice(0, separator).trim(),
      value: part.slice(separator + 1).trim(),
      domain: "muse.ai",
      path: "/",
      httpOnly: true,
      secure: true,
    }, index);
    jar.setCookieSync(cookie, `${MUSE_ORIGIN}/`);
  }
  return { jar, client, gateway };
}

function readSessionExport(file, expectedAccountId) {
  const resolved = path.resolve(file);
  let serialized;
  try {
    serialized = fs.readFileSync(resolved, "utf8");
  } catch (error) {
    throw sessionError("MUSE_SESSION_READ_FAILED", `Cannot read session export: ${error.message}`);
  }
  if (path.extname(resolved).toLowerCase() === ".txt") {
    return jarFromCookieHeader(serialized);
  }
  let payload;
  try {
    payload = JSON.parse(serialized);
  } catch (error) {
    if (error instanceof SyntaxError) {
      throw sessionError("MUSE_SESSION_INVALID", "Session export is not valid JSON");
    }
    throw error;
  }
  return jarFromExport(payload, expectedAccountId);
}

function saveSession(file, accountId, jar, client) {
  atomicWriteJson(file, {
    kind: SESSION_KIND,
    version: 1,
    accountId,
    jar: jar.serializeSync(),
    client: normalizeClient(client),
  });
}

function loadSessionRecord(file, expectedAccountId) {
  let payload;
  try {
    payload = JSON.parse(fs.readFileSync(path.resolve(file), "utf8"));
  } catch (error) {
    if (error instanceof SyntaxError) {
      throw sessionError("MUSE_SESSION_INVALID", "Session file is not valid JSON");
    }
    throw sessionError("MUSE_SESSION_READ_FAILED", `Cannot read session file: ${error.message}`);
  }
  if (payload?.kind !== SESSION_KIND || payload.version !== 1 || payload.accountId !== expectedAccountId) {
    throw sessionError("MUSE_SESSION_INVALID", "Session file identity or format is invalid");
  }
  try {
    return {
      jar: CookieJar.deserializeSync(payload.jar),
      client: normalizeClient(payload.client),
    };
  } catch (error) {
    if (error?.code === "MUSE_SESSION_INVALID") throw error;
    throw sessionError("MUSE_SESSION_INVALID", "Session cookie jar is invalid");
  }
}

function loadSession(file, expectedAccountId) {
  return loadSessionRecord(file, expectedAccountId).jar;
}

function postTokenRequest({ cookieHeader, body, proxyUrl, client }) {
  return new Promise((resolve, reject) => {
    const options = {
      method: "POST",
      headers: {
        Accept: "*/*",
        ...requestHeaders(client),
        "Content-Type": "application/json",
        Cookie: cookieHeader,
        Origin: MUSE_ORIGIN,
        Referer: `${MUSE_ORIGIN}/`,
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
      },
      ...(proxyUrl ? { agent: new HttpsProxyAgent(proxyUrl) } : {}),
    };
    const request = https.request(TOKEN_URL, options, (response) => {
      const chunks = [];
      let size = 0;
      response.on("data", (chunk) => {
        size += chunk.length;
        if (size > 1024 * 1024) {
          request.destroy(new Error("Token response exceeded 1 MiB"));
          return;
        }
        chunks.push(chunk);
      });
      response.on("end", () => {
        let json = null;
        try { json = JSON.parse(Buffer.concat(chunks).toString("utf8")); } catch {}
        resolve({
          status: response.statusCode ?? 0,
          json,
          setCookie: response.headers["set-cookie"] ?? [],
        });
      });
    });
    request.setTimeout(15000, () => request.destroy(new Error("Token request timed out")));
    request.on("error", (error) => reject(sessionError("MUSE_REFRESH_FAILED", error.message)));
    request.end(JSON.stringify(body));
  });
}

async function refreshGatewayCredentials({
  account,
  sessionPath,
  proxyUrl,
  requestImpl = postTokenRequest,
}) {
  const { jar, client } = loadSessionRecord(sessionPath, account.accountId);
  const cookieHeader = jar.getCookieStringSync(TOKEN_URL);
  if (!cookieHeader) {
    throw sessionError("MUSE_SESSION_EXPIRED", "No usable Muse session cookies remain; import a fresh session");
  }
  const body = {
    vmAddress: account.gatewayUrl,
    vmName: account.vmId,
    force_refresh: true,
  };
  let response;
  try {
    response = await requestImpl({ cookieHeader, body, proxyUrl, client });
  } catch (error) {
    if (error?.code) throw error;
    throw sessionError("MUSE_REFRESH_FAILED", "Gateway token refresh request failed");
  }
  if (!response || !Number.isInteger(response.status)) {
    throw sessionError("MUSE_REFRESH_FAILED", "Gateway token refresh returned an invalid response");
  }
  if (Array.isArray(response.setCookie)) {
    for (const value of response.setCookie) {
      if (typeof value !== "string") continue;
      try { jar.setCookieSync(value, TOKEN_URL); } catch {}
    }
    if (response.setCookie.length > 0) saveSession(sessionPath, account.accountId, jar, client);
  }
  if (response.status === 401 || response.status === 403) {
    throw sessionError(
      "MUSE_SESSION_EXPIRED",
      `Muse login session was rejected with HTTP ${response.status}; import a fresh session`,
    );
  }
  if (response.status < 200 || response.status >= 300) {
    throw sessionError("MUSE_REFRESH_FAILED", `Gateway token refresh failed with HTTP ${response.status}`);
  }
  if (typeof response.json?.token !== "string" || response.json.token.trim().length === 0) {
    throw sessionError("MUSE_REFRESH_FAILED", "Gateway token refresh response has no token");
  }
  return {
    accessToken: response.json.token,
    notaryToken: typeof response.json.notary_token === "string"
      ? response.json.notary_token
      : null,
  };
}

module.exports = {
  MUSE_ORIGIN,
  SESSION_EXPORT_KIND,
  SESSION_KIND,
  TOKEN_URL,
  atomicWriteJson,
  jarFromExport,
  loadSession,
  loadSessionRecord,
  postTokenRequest,
  readSessionExport,
  refreshGatewayCredentials,
  resolveSessionPath,
  saveSession,
  sessionError,
};
