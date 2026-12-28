"use strict";

// Adapter between headless/worker.mjs and the vendored Noise core
// (muse-side-chat.js + node-noise-gateway.cjs + lib/, owner-approved
// vendoring 2026-12-26; code only, no credentials/fixtures).
//
// createClient({credential, ingressHost, proxy}) -> {
//   connect(), history(chatId),
//   listGeneratedFiles({sessionId?, directory?}),
//   statWorkspaceFile(path), readWorkspaceFile(path, {maxBytes?,
//     onChunk?}) -- account workspace files via fs.list/read/stat,
//   sendMessage(chatId, text, attachments?),
//   respondInteraction(chatId, {widgetId, optionIndex,
//     assistantMessageId?}) -- option widget two-step protocol,
//   createSideChat(text, attachments?), listChats(), probe(),
//   close() }
// attachments: [{path, filename?, mime?, kind?}] -- local files the
// server staged (attachment store blobs); the vendored
// muse-attachments core inlines small ones and uploads the rest via
// fs.write + file_ref.  Preparation failures (missing/oversize file,
// upload RPC) happen before chat.stream and are tagged pre_send.
//
// Credential shapes accepted (all arrive at runtime, none baked in):
//   account bundle {accountId, gatewayUrl, vmId, nodeId,
//                   accessToken, notaryToken?}
//   session export {kind:"muse-session-export", accountId, cookies,
//                   gateway:{gatewayUrl, vmId}, nodeId?}
//                   (tokens refreshed in-memory via muse.ai token
//                   endpoint; nothing is written to disk)
//   snake_case variants of the above, optionally nested under
//   credential.account.  Ingress is pinned by the worker to
//   hatch.metaaivm.com before this factory is called.

const { createClient: createSideChatClient } = require("./muse-side-chat.js");
const { prepareNodeAttachments } = require("./muse-attachments.cjs");
const { NoiseGateway } = require("./node-noise-gateway.cjs");
const {
  jarFromExport, postTokenRequest, TOKEN_URL,
} = require("./muse-session.cjs");
const { normalizeClient } = require("./muse-client-metadata.cjs");
const { requestJson, WAKE_URL } = require("./muse-vm.cjs");
const { randomUUID } = require("node:crypto");

function pick(obj, ...keys) {
  for (const key of keys) {
    const value = obj?.[key];
    if (typeof value === "string" && value.trim()) return value;
  }
  return undefined;
}

function preSend(code, message) {
  const error = new Error(message);
  error.code = code;
  error.phase = "pre_send";
  error.preSend = true;
  return error;
}

const FILE_REF_ONLY_MIMES = new Set(
  ["image/heic", "image/heif", "image/avif"]);

// Worker attachment descriptors -> muse-attachments descriptors.
// The blob on disk is <aid>.bin, so filename/mime must ride along
// explicitly; kind defaults from the mime.  HEIC/HEIF/AVIF cannot be
// inlined (no browser Canvas conversion headless), so they always
// take the file_ref upload path.
function normalizeAttachments(attachments) {
  if (attachments === undefined || attachments === null) return [];
  if (!Array.isArray(attachments) || attachments.length > 8) {
    throw preSend("bad_attachments",
      "attachments 必须是至多 8 项的数组");
  }
  return attachments.map((item, index) => {
    const filePath = item?.path ?? item?.filePath;
    if (typeof filePath !== "string" || !filePath.trim()) {
      throw preSend("bad_attachments",
        `attachments[${index}] 缺 path`);
    }
    const filename = item.filename ?? item.name;
    const mimeType = item.mime ?? item.mimeType;
    const kind = item.kind
      ?? (typeof mimeType === "string" && mimeType.startsWith("image/")
        ? "image" : "file");
    if (kind !== "file" && kind !== "image") {
      throw preSend("bad_attachments",
        `attachments[${index}].kind 必须是 file 或 image`);
    }
    return {
      filePath,
      ...(typeof filename === "string" && filename.trim()
        ? { filename } : {}),
      ...(typeof mimeType === "string" && mimeType.trim()
        ? { mimeType } : {}),
      kind,
      ...(FILE_REF_ONLY_MIMES.has(mimeType)
        ? { requiresFileRef: true } : {}),
    };
  });
}

async function prepareAttachments(input) {
  // Everything in here (preflight, inline read, fs.* upload) runs
  // before chat.stream is dispatched, so a failure provably never
  // delivered the prompt: tag it pre_send for the worker contract.
  try {
    return await prepareNodeAttachments(input);
  } catch (error) {
    if (error && typeof error === "object" && !error.phase) {
      error.phase = "pre_send";
      error.preSend = true;
    }
    throw error;
  }
}

function normalizeCredential(credential) {
  if (!credential || typeof credential !== "object") {
    throw preSend("credential_invalid", "credential 必须是对象");
  }
  const base = credential.account && typeof credential.account === "object"
    ? { ...credential, ...credential.account } : credential;
  const gateway = base.gateway && typeof base.gateway === "object"
    ? base.gateway : {};
  const account = {
    accountId: pick(base, "accountId", "account_id") || "headless",
    gatewayUrl: pick(base, "gatewayUrl", "gateway_url", "vm_url")
      || pick(gateway, "gatewayUrl", "gateway_url"),
    vmId: pick(base, "vmId", "vm_id", "vmName", "vm_name")
      || pick(gateway, "vmId", "vm_id", "vmName", "vm_name"),
    nodeId: pick(base, "nodeId", "node_id", "deviceId", "device_id")
      || pick(gateway, "nodeId", "node_id"),
    accessToken: pick(base, "accessToken", "access_token", "token"),
    notaryToken: pick(base, "notaryToken", "notary_token") || null,
    appId: pick(base, "appId", "app_id"),
    requestLocale: pick(base, "requestLocale", "request_locale"),
  };
  return { account, raw: base };
}

async function refreshTokens(account, raw, proxy) {
  // Session-export shape: cookies -> short-lived gateway tokens,
  // in memory only (mirrors muse-session refreshGatewayCredentials
  // without its on-disk session file).
  const payload = raw.kind === "muse-session-export" ? raw : {
    kind: "muse-session-export", version: 1,
    accountId: account.accountId, cookies: raw.cookies,
    client: raw.client,
  };
  const { jar, client } = jarFromExport(payload, account.accountId);
  const cookieHeader = jar.getCookieStringSync(TOKEN_URL);
  if (!cookieHeader) {
    throw preSend("reauth_required", "会话 cookie 已失效，需要重新登录");
  }
  const response = await postTokenRequest({
    cookieHeader,
    body: {
      vmAddress: account.gatewayUrl, vmName: account.vmId,
      force_refresh: true,
    },
    proxyUrl: proxy || undefined,
    client: normalizeClient(client),
  });
  if (response.status === 401 || response.status === 403) {
    throw preSend("reauth_required",
      `登录会话被拒绝（HTTP ${response.status}），需要重新登录`);
  }
  if (response.status < 200 || response.status >= 300
      || typeof response.json?.token !== "string") {
    throw preSend("refresh_failed",
      `gateway token 刷新失败（HTTP ${response.status}）`);
  }
  account.accessToken = response.json.token;
  account.notaryToken = typeof response.json.notary_token === "string"
    ? response.json.notary_token : null;
}

function createClient({ credential, ingressHost, proxy } = {}) {
  const { account, raw } = normalizeCredential(credential);
  if (!account.gatewayUrl || !account.vmId || !account.nodeId) {
    throw preSend("credential_incomplete",
      "credential 缺 gatewayUrl/vmId/nodeId（账号包或带 gateway 的会话导出）");
  }
  const gatewayHost = new URL(account.gatewayUrl).hostname;
  if (!gatewayHost.endsWith(".metaaivm.com")) {
    throw preSend("gateway_not_allowed",
      `gateway 域名不在白名单: ${gatewayHost}`);
  }
  let gateway = null;
  let sideChat = null;
  const hasCookies = Array.isArray(raw.cookies) && raw.cookies.length > 0;

  async function wake() {
    // Sleeping VM: Noise ingress answers HTTP 502.  Wake via the
    // muse.ai session (cookies), then refresh tokens and retry
    // once -- bounded, pre-send, never a blind write replay.
    const payload = raw.kind === "muse-session-export" ? raw : {
      kind: "muse-session-export", version: 1,
      accountId: account.accountId, cookies: raw.cookies,
      client: raw.client,
    };
    const { jar, client } = jarFromExport(payload, account.accountId);
    const cookieHeader = jar.getCookieStringSync(WAKE_URL);
    if (!cookieHeader) {
      throw preSend("reauth_required", "会话 cookie 已失效，需要重新登录");
    }
    const response = await requestJson({
      url: WAKE_URL, method: "POST",
      body: {
        vm_id: account.vmId, retry_count: 0,
        connect_attempt_id: randomUUID(), wake_trigger: "reconnect",
      },
      cookieHeader, client: normalizeClient(client),
      proxyUrl: proxy || undefined,
    });
    if (response.status === 401 || response.status === 403) {
      throw preSend("reauth_required",
        `登录会话被拒绝（HTTP ${response.status}），需要重新登录`);
    }
    if (response.status < 200 || response.status >= 300) {
      throw preSend("wake_failed", `VM 唤醒失败（HTTP ${response.status}）`);
    }
    await refreshTokens(account, raw, proxy);
    await new Promise((resolve) => setTimeout(resolve, 3000));
  }

  async function connectOnce() {
    if (!account.accessToken) {
      if (!hasCookies) {
        throw preSend("credential_incomplete",
          "credential 缺 accessToken 且无 cookies 可刷新");
      }
      await refreshTokens(account, raw, proxy);
    }
    gateway = new NoiseGateway({
      gatewayUrl: account.gatewayUrl,
      vmId: account.vmId,
      nodeId: account.nodeId,
      accountId: account.accountId,
      getToken: async () => account.accessToken,
      getNotaryToken: async () => account.notaryToken,
      ingressUrl: `wss://${ingressHost || "hatch.metaaivm.com"}/v1/noise`,
      proxyUrl: proxy || undefined,
      ...(account.appId ? { appId: account.appId } : {}),
      ...(account.requestLocale
        ? { requestLocale: account.requestLocale } : {}),
    });
    await gateway.connect();
    sideChat = createSideChatClient({
      expectedNodeId: account.nodeId,
      prepareAttachments,
      resolveContext: () => ({
        gateway, nodeId: gateway.getDeviceId(),
        accountId: gateway.getAccountId(),
      }),
      validateContext(context) {
        if (context.accountId !== account.accountId) {
          throw preSend("context_mismatch", "账号上下文不一致，已阻止发送");
        }
      },
    });
  }

  async function connect() {
    if (gateway?.isConnected()) return;
    try {
      await connectOnce();
    } catch (error) {
      gateway = null;
      sideChat = null;
      // A sleeping VM answers 502, and a superseded access token
      // (wake/refresh rotates it in memory only) fails the WS
      // handshake outright.  Both are pre-send: wake + refresh from
      // cookies and retry exactly once.
      const sleeping = /HTTP 502|MUSE_WS_HTTP_ERROR|WebSocket connection failed/.test(
        `${error?.code || ""} ${error?.message || ""}`);
      if (!sleeping || !hasCookies) throw error;
      await wake();
      await connectOnce();
    }
  }

  async function assertNotReadOnly(chatId) {
    // Read-only (peer) chats report can_send_messages=false; block
    // before any write.  A list failure does not block (the stream
    // ack remains authoritative).
    try {
      const chats = await sideChat.listChats();
      const target = (chats || []).find(
        (chat) => chat?.session_id === chatId);
      if (target?.can_send_messages === false) {
        const reason = target.read_only_reason || "unknown";
        const error = new Error(
          `目标会话为只读会话（${reason}），已阻止发送`);
        error.code = "MUSE_CHAT_READ_ONLY";
        error.phase = "pre_send";
        error.preSend = true;
        error.details = {
          sessionId: chatId, readOnlyReason: reason,
          channel: target.channel ?? null,
        };
        throw error;
      }
    } catch (error) {
      if (error?.code === "MUSE_CHAT_READ_ONLY") throw error;
    }
  }

  return {
    connect,
    async history(chatId) {
      await connect();
      const result = await gateway.sendRequest("chat.history", {
        limit: 200, transcript_mode: "messages", session_id: chatId,
      });
      const events = Array.isArray(result?.chat_events)
        ? result.chat_events : [];
      return events.map((event, index) => ({
        ...event,
        id: String(event.id ?? event.message_id ?? event.event_id
          ?? `${chatId}:${index}`),
      }));
    },
    async sendMessage(chatId, text, attachments) {
      const prepared = normalizeAttachments(attachments);
      await connect();
      await assertNotReadOnly(chatId);
      // sendChat validates before chat.stream; anything thrown
      // after the request leaves is ambiguous and stays post-send
      // (worker contract) unless already marked pre_send (attachment
      // preparation failures are, see prepareAttachments above).
      return sideChat.sendChat(text ?? "", chatId,
        prepared.length ? { attachments: prepared } : {});
    },
    async respondInteraction(chatId, response) {
      await connect();
      await assertNotReadOnly(chatId);
      return sideChat.respondSideChatInteraction(chatId, response);
    },
    async listGeneratedFiles(options) {
      await connect();
      return sideChat.listGeneratedFiles(options || {});
    },
    async statWorkspaceFile(path) {
      await connect();
      return sideChat.statWorkspaceFile(path);
    },
    async readWorkspaceFile(path, options) {
      await connect();
      return sideChat.readWorkspaceFile(path, options || {});
    },
    async listApprovals() {
      await connect();
      return sideChat.listApprovals();
    },
    async decideApproval(approvalId, decision) {
      await connect();
      return sideChat.decideApproval(approvalId, decision);
    },
    async createSideChat(text, attachments) {
      const prepared = normalizeAttachments(attachments);
      await connect();
      return sideChat.createSideChat(text ?? "",
        prepared.length ? { attachments: prepared } : {});
    },
    async listChats() {
      await connect();
      // sessions.list filtered by the core to main chat
      // (is_primary, non-thread) + side chats (threads); raw rows
      // ({session_id, title?, is_primary, ...}) -- the worker
      // normalizes them (kind main/side) before they leave.
      return sideChat.listChats();
    },
    async probe() {
      await connect();
      const health = await gateway.sendRequest("vm.health", {});
      return { state: "connected", detail: `vm.health ${JSON.stringify(health).slice(0, 120)}` };
    },
    async close() {
      const current = gateway;
      gateway = null;
      sideChat = null;
      account.accessToken = "";
      account.notaryToken = null;
      await current?.close();
    },
  };
}

module.exports = { createClient, normalizeAttachments };
