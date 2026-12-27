/*
 * Muse side-chat client
 *
 * Browser console / <script>:
 *   const muse = MuseSideChat.createClient();
 *   const created = await muse.createSideChat("hello");
 *   await muse.sendSideChat("follow up", created.sessionId);
 *   const chats = await muse.listSideChats();
 *
 * CommonJS:
 *   const { createClient } = require("./muse-side-chat.js");
 *
 * Authentication stays inside each page's gateway. This file neither reads nor
 * stores cookies, tokens, or account credentials.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory(root);
  } else {
    root.MuseSideChat = factory(root);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function (root) {
  "use strict";

  function assertNonEmptyString(value, name) {
    if (typeof value !== "string" || value.trim().length === 0) {
      throw new TypeError(`${name} 必须是非空字符串`);
    }
  }

  function assertObject(value, name) {
    if (value === null || typeof value !== "object" || Array.isArray(value)) {
      throw new TypeError(`${name} 必须是对象`);
    }
  }

  function resolveBrowserContext(page = root) {
    const gateway = page.__hatchEarlyGatewayRuntimeState
      ?.activeRuntime
      ?.getSnapshot?.();

    const nodeId = page.__hatch_store__
      ?.getState?.()
      ?.deviceContext
      ?.local
      ?.deviceId;

    return { gateway, nodeId };
  }

  function normalizeAck(result, requestedSessionId, expectedKind = "any") {
    const isSideChatAck = result?.is_thread === true;
    // Main Chat acks are non-thread and do not consistently repeat
    // is_primary (upstream fix 2026-12-27).
    const isMainChatAck = result?.is_thread === false;
    const matchesChatKind = expectedKind === "side"
      ? isSideChatAck
      : expectedKind === "main"
        ? isMainChatAck
        : isSideChatAck || isMainChatAck;
    if (
      result === null ||
      typeof result !== "object" ||
      !matchesChatKind ||
      result.session_id !== requestedSessionId
    ) {
      const error = new Error("服务端未确认目标会话；请先用 listChats 检查状态，勿直接重试");
      error.code = "MUSE_UNCONFIRMED_SIDE_CHAT";
      error.requestedSessionId = requestedSessionId;
      error.result = result;
      error.details = {
        requestedSessionId,
        expectedKind,
        acknowledgement: result && typeof result === "object"
          ? {
            sessionId: result.session_id ?? null,
            messageId: result.message_id ?? null,
            isThread: result.is_thread ?? null,
            isPrimary: result.is_primary ?? null,
            channel: result.channel ?? null,
            keys: Object.keys(result).sort(),
          }
          : null,
      };
      throw error;
    }

    return {
      sessionId: result.session_id,
      messageId: result.message_id ?? null,
      replyToMessageId: result.reply_to_message_id ?? null,
      raw: result,
    };
  }

  /**
   * Create an isolated client. The context is resolved again before every call,
   * so reconnecting a gateway does not leave a stale snapshot in this client.
   *
   * @param {object} [options]
   * @param {() => object | Promise<object>} [options.resolveContext]
   *   Returns { gateway, nodeId, ...accountSpecificFields }.
   * @param {string} [options.expectedNodeId]
   *   Optional device binding. nodeId identifies a device, not an account.
   * @param {(context: object) => void} [options.validateContext]
   *   Optional account validation, e.g. compare a user ID supplied by your app.
   * @param {() => string | Promise<string>} [options.createSessionId]
   *   Optional UUID generator, mainly for tests or controlled ID generation.
   */
  function createClient(options = {}) {
    assertObject(options, "options");

    const {
      resolveContext = () => resolveBrowserContext(),
      expectedNodeId,
      validateContext,
      createSessionId = () => root.crypto?.randomUUID?.(),
    } = options;

    if (typeof resolveContext !== "function") {
      throw new TypeError("resolveContext 必须是函数");
    }
    if (expectedNodeId !== undefined) {
      assertNonEmptyString(expectedNodeId, "expectedNodeId");
    }
    if (validateContext !== undefined && typeof validateContext !== "function") {
      throw new TypeError("validateContext 必须是函数");
    }
    if (typeof createSessionId !== "function") {
      throw new TypeError("createSessionId 必须是函数");
    }

    async function getContext() {
      const context = await resolveContext();
      assertObject(context, "resolveContext() 返回值");

      const { gateway, nodeId } = context;
      if (typeof gateway?.sendRequest !== "function") {
        throw new Error("当前上下文没有可用的 gateway.sendRequest");
      }
      assertNonEmptyString(nodeId, "nodeId");

      if (expectedNodeId !== undefined && nodeId !== expectedNodeId) {
        const error = new Error("当前设备上下文与此客户端绑定不一致，已阻止发送");
        error.code = "MUSE_CONTEXT_MISMATCH";
        throw error;
      }

      // Account identity belongs to the gateway/login context. Applications
      // handling multiple accounts should verify their own account ID here.
      validateContext?.(context);

      return { gateway, nodeId };
    }

    function messageParams(text, sessionId, nodeId, extraParams) {
      if (extraParams !== undefined) {
        assertObject(extraParams, "options.extraParams");
      }

      // Core routing fields come last and cannot be overridden by extraParams.
      return {
        ...extraParams,
        items: [{ type: "text", text }],
        node_id: nodeId,
        session_id: sessionId,
      };
    }

    async function createSideChat(text, options = {}) {
      assertNonEmptyString(text, "text");
      assertObject(options, "options");

      const { extraParams, requestOptions } = options;
      if (requestOptions !== undefined) {
        assertObject(requestOptions, "options.requestOptions");
      }

      const sessionId = await createSessionId();
      assertNonEmptyString(sessionId, "createSessionId() 返回值");

      // Resolve after ID creation, immediately before the request. No automatic
      // retry: after a timeout, the server may already have created the thread.
      const { gateway, nodeId } = await getContext();
      const result = await gateway.sendRequest(
        "chat.stream",
        messageParams(text, sessionId, nodeId, extraParams),
        requestOptions,
      );

      return normalizeAck(result, sessionId, "side");
    }

    async function sendChat(text, sessionId, options = {}) {
      assertNonEmptyString(text, "text");
      assertNonEmptyString(sessionId, "sessionId");
      assertObject(options, "options");

      const { extraParams, requestOptions } = options;
      if (requestOptions !== undefined) {
        assertObject(requestOptions, "options.requestOptions");
      }

      const { gateway, nodeId } = await getContext();
      const result = await gateway.sendRequest(
        "chat.stream",
        messageParams(text, sessionId, nodeId, extraParams),
        requestOptions,
      );

      return normalizeAck(result, sessionId, "any");
    }

    async function sendSideChat(text, sessionId, options = {}) {
      // Strict side-only ack: route through sendChat would accept a
      // main (non-thread) ack for a side target.
      assertNonEmptyString(text, "text");
      assertNonEmptyString(sessionId, "sessionId");
      assertObject(options, "options");
      const { extraParams, requestOptions } = options;
      if (requestOptions !== undefined) {
        assertObject(requestOptions, "options.requestOptions");
      }
      const { gateway, nodeId } = await getContext();
      const result = await gateway.sendRequest(
        "chat.stream",
        messageParams(text, sessionId, nodeId, extraParams),
        requestOptions,
      );
      return normalizeAck(result, sessionId, "side");
    }

    async function listChats(options = {}) {
      assertObject(options, "options");

      const {
        includePeerSideChats = true,
        view,
        requestOptions,
      } = options;

      if (typeof includePeerSideChats !== "boolean") {
        throw new TypeError("includePeerSideChats 必须是布尔值");
      }
      if (view !== undefined) {
        assertNonEmptyString(view, "view");
      }
      if (requestOptions !== undefined) {
        assertObject(requestOptions, "options.requestOptions");
      }

      // Listing does not need nodeId, but resolving the same context ensures
      // account/device validation is consistently applied to every operation.
      const { gateway } = await getContext();
      const result = await gateway.sendRequest(
        "sessions.list",
        {
          include_peer_sidechats: includePeerSideChats,
          ...(view !== undefined ? { view } : {}),
        },
        requestOptions,
      );

      if (!Array.isArray(result?.sessions)) {
        const error = new Error("sessions.list 响应缺少 sessions 数组");
        error.code = "MUSE_INVALID_SESSION_LIST";
        error.result = result;
        throw error;
      }

      return result.sessions.filter(
        (session) => session?.is_thread === true || session?.is_primary === true,
      );
    }

    async function listSideChats(options = {}) {
      const chats = await listChats(options);
      return chats.filter((session) => session.is_primary === false);
    }

    const HISTORY_METHODS = [
      "sessions.history", "chat.history", "sessions.messages",
      "chat.messages", "sessions.get", "chat.get",
    ];

    function extractMessages(result) {
      const list = Array.isArray(result) ? result
        : result?.messages ?? result?.items ?? result?.history
          ?? result?.turns ?? result?.session?.messages;
      if (!Array.isArray(list)) return null;
      return list.map((m) => ({
        id: m?.id ?? m?.message_id ?? null,
        role: m?.role ?? m?.speaker ?? m?.author?.role ?? null,
        text: typeof m?.text === "string" ? m.text
          : Array.isArray(m?.items)
            ? m.items.filter((i) => i?.type === "text")
                .map((i) => i.text).join("")
            : typeof m?.content === "string" ? m.content : "",
      }));
    }

    async function fetchHistory(sessionId) {
      assertNonEmptyString(sessionId, "sessionId");
      const { gateway } = await getContext();
      const attempts = [];
      for (const method of HISTORY_METHODS) {
        for (const params of [{ session_id: sessionId },
                              { sessionId }, { id: sessionId }]) {
          try {
            const messages = extractMessages(
              await gateway.sendRequest(method, params));
            if (messages) return { method, messages };
            attempts.push({ method, error: "no message list" });
            break;
          } catch (e) {
            attempts.push({ method, error: String(e?.message ?? e).slice(0, 120) });
          }
        }
      }
      return { method: null, messages: null, attempts };
    }

    async function waitForReply(sessionId, options = {}) {
      const { afterMessageId = null, timeoutMs = 300_000,
              pollMs = 2_000, knownIds = [] } = options;
      const known = new Set(knownIds);
      const deadline = Date.now() + timeoutMs;
      let last = null;
      while (Date.now() <= deadline) {
        last = await fetchHistory(sessionId);
        if (last.messages) {
          const idx = afterMessageId
            ? last.messages.findIndex((m) => m.id === afterMessageId) : -1;
          const fresh = last.messages.filter((m, i) =>
            (idx >= 0 ? i > idx : !known.has(m.id))
            && m.role !== "user" && m.text.trim());
          if (fresh.length) {
            return { method: last.method, messages: fresh,
                     text: fresh.map((m) => m.text).join("\n") };
          }
        }
        if (Date.now() + pollMs > deadline) break;
        await new Promise((r) => setTimeout(r, pollMs));
      }
      return { method: last?.method ?? null, messages: [],
               text: "", attempts: last?.attempts ?? [] };
    }

    async function probeGateway() {
      const { gateway, nodeId } = await getContext();
      const names = (o) => o && typeof o === "object"
        ? Object.keys(o).slice(0, 100) : [];
      return {
        hasSendRequest: typeof gateway.sendRequest === "function",
        hasNodeId: Boolean(nodeId),
        gatewayKeys: names(gateway),
        gatewayFunctions: names(gateway)
          .filter((k) => typeof gateway[k] === "function"),
        historyCandidates: HISTORY_METHODS,
      };
    }

    return Object.freeze({
      createSideChat,
      sendChat,
      sendSideChat,
      listChats,
      listSideChats,
      fetchHistory,
      waitForReply,
      probeGateway,
    });
  }

  return Object.freeze({
    createClient,
    resolveBrowserContext,
  });
});
