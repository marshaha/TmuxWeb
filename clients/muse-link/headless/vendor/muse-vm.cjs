"use strict";

const https = require("node:https");
const { randomUUID } = require("node:crypto");
const { HttpsProxyAgent } = require("https-proxy-agent");
const { requestHeaders } = require("./muse-client-metadata.cjs");
const {
  loadSessionRecord,
  MUSE_ORIGIN,
  sessionError,
} = require("./muse-session.cjs");

const STATUS_URL = `${MUSE_ORIGIN}/api/session?vm_state=live`;
const WAKE_URL = `${MUSE_ORIGIN}/api/hatch/vm/wake`;

function vmError(code, message) {
  const error = new Error(message);
  error.code = code;
  return error;
}

function requestJson({ url, method = "GET", body = null, cookieHeader, client, proxyUrl }) {
  return new Promise((resolve, reject) => {
    const serialized = body === null ? null : JSON.stringify(body);
    const request = https.request(url, {
      method,
      headers: {
        Accept: "*/*",
        ...requestHeaders(client),
        ...(method === "GET" ? {
          "Cache-Control": "no-cache",
          Pragma: "no-cache",
        } : {}),
        ...(method === "GET" && Intl.DateTimeFormat().resolvedOptions().timeZone ? {
          "X-Hatch-Client-Timezone": Intl.DateTimeFormat().resolvedOptions().timeZone,
        } : {}),
        ...(serialized === null ? {} : {
          "Content-Type": "application/json",
          "Content-Length": Buffer.byteLength(serialized),
        }),
        Cookie: cookieHeader,
        ...(method === "GET" ? {} : { Origin: MUSE_ORIGIN }),
        Referer: `${MUSE_ORIGIN}/`,
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
      },
      ...(proxyUrl ? { agent: new HttpsProxyAgent(proxyUrl) } : {}),
    }, (response) => {
      const chunks = [];
      let size = 0;
      response.on("data", (chunk) => {
        size += chunk.length;
        if (size > 1024 * 1024) {
          request.destroy(new Error("VM response exceeded 1 MiB"));
          return;
        }
        chunks.push(chunk);
      });
      response.on("end", () => {
        let json = null;
        try { json = JSON.parse(Buffer.concat(chunks).toString("utf8")); } catch {}
        resolve({ status: response.statusCode ?? 0, json });
      });
    });
    request.setTimeout(15000, () => request.destroy(new Error("VM request timed out")));
    request.on("error", (error) => {
      reject(vmError("MUSE_VM_REQUEST_FAILED", `VM request failed: ${error.message}`));
    });
    request.end(serialized ?? undefined);
  });
}

function sessionContext(sessionPath, accountId, loadSessionImpl) {
  const context = loadSessionImpl(sessionPath, accountId);
  return {
    jar: context.jar,
    client: context.client,
  };
}

function assertResponse(response, operation) {
  if (!response || !Number.isInteger(response.status)) {
    throw vmError(`MUSE_${operation}_FAILED`, `VM ${operation.toLowerCase()} returned an invalid response`);
  }
  if (response.status === 401 || response.status === 403) {
    throw sessionError(
      "MUSE_SESSION_EXPIRED",
      `Muse login session was rejected with HTTP ${response.status}; import a fresh session`,
    );
  }
  if (response.status < 200 || response.status >= 300) {
    throw vmError(
      `MUSE_${operation}_FAILED`,
      `VM ${operation.toLowerCase()} failed with HTTP ${response.status}`,
    );
  }
}

async function getVmStatus({
  account,
  sessionPath,
  proxyUrl,
  requestImpl = requestJson,
  loadSessionImpl = loadSessionRecord,
}) {
  const { jar, client } = sessionContext(sessionPath, account.accountId, loadSessionImpl);
  const cookieHeader = jar.getCookieStringSync(STATUS_URL);
  if (!cookieHeader) {
    throw sessionError("MUSE_SESSION_EXPIRED", "No usable Muse session cookies remain; import a fresh session");
  }
  const response = await requestImpl({
    url: STATUS_URL,
    method: "GET",
    cookieHeader,
    client,
    proxyUrl,
  });
  assertResponse(response, "STATUS");
  if (!response.json || typeof response.json !== "object" || Array.isArray(response.json)) {
    throw vmError("MUSE_STATUS_FAILED", "VM status returned an invalid JSON response");
  }
  const candidates = [response.json, ...(Array.isArray(response.json.vms) ? response.json.vms : [])]
    .filter((entry) => entry && typeof entry === "object");
  const vm = candidates.find((entry) => entry.vm_id === account.vmId);
  if (!vm) throw vmError("MUSE_VM_NOT_FOUND", "Configured VM was not found in the status response");
  return {
    assignmentStatus: response.json.status ?? null,
    vmState: vm.vm_state ?? null,
    vmStateSource: vm.vm_state_source ?? null,
    vmIdMatches: vm.vm_id === account.vmId,
  };
}

async function wakeVm({
  account,
  sessionPath,
  proxyUrl,
  requestImpl = requestJson,
  loadSessionImpl = loadSessionRecord,
}) {
  const { jar, client } = sessionContext(sessionPath, account.accountId, loadSessionImpl);
  const cookieHeader = jar.getCookieStringSync(WAKE_URL);
  if (!cookieHeader) {
    throw sessionError("MUSE_SESSION_EXPIRED", "No usable Muse session cookies remain; import a fresh session");
  }
  const response = await requestImpl({
    url: WAKE_URL,
    method: "POST",
    body: {
      vm_id: account.vmId,
      retry_count: 0,
      connect_attempt_id: randomUUID(),
      wake_trigger: "reconnect",
    },
    cookieHeader,
    client,
    proxyUrl,
  });
  assertResponse(response, "WAKE");
  return { responseStatus: response.json?.status ?? null };
}

module.exports = {
  STATUS_URL,
  WAKE_URL,
  getVmStatus,
  requestJson,
  wakeVm,
};
