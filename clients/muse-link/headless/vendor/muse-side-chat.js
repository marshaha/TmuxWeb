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
    // Main Chat acknowledgements are non-thread and do not consistently repeat
    // is_primary, even though sessions.list marks the same session as primary.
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

  function isAlternateFirst(sxsId) {
    let checksum = 0;
    for (const byte of new TextEncoder().encode(sxsId)) checksum += byte;
    return checksum % 2 === 1;
  }

  function normalizeSxsInteraction(event, sessionId) {
    if (event?.event_name !== "message.assistant") return null;
    const sxs = event.payload?.sxs;
    if (sxs === null || typeof sxs !== "object" || Array.isArray(sxs)) return null;

    const stringFields = ["sxs_id", "primary_candidate_id", "alternate_candidate_id"];
    if (stringFields.some((field) => typeof sxs[field] !== "string" || sxs[field].trim().length === 0)
      || typeof sxs.alternate_text !== "string"
      || typeof event.message_id !== "string" || event.message_id.trim().length === 0) {
      return null;
    }

    const alternateFirst = isAlternateFirst(sxs.sxs_id);
    const selectedCandidateId = typeof sxs.selected_candidate_id === "string"
      && sxs.selected_candidate_id.trim().length > 0
      ? sxs.selected_candidate_id
      : null;
    const primaryText = typeof event.payload.content === "string"
      ? event.payload.content
      : typeof event.display_text === "string" ? event.display_text : "";

    return {
      kind: "sxs",
      sessionId,
      seq: typeof event.seq === "number" ? event.seq : null,
      sxsId: sxs.sxs_id,
      assistantMessageId: event.message_id,
      replyToMessageId: typeof event.reply_to_message_id === "string"
        ? event.reply_to_message_id
        : null,
      status: selectedCandidateId === null ? "pending" : "selected",
      selectedCandidateId,
      candidates: [
        {
          label: alternateFirst ? "B" : "A",
          role: "primary",
          candidateId: sxs.primary_candidate_id,
          text: primaryText,
        },
        {
          label: alternateFirst ? "A" : "B",
          role: "alternate",
          candidateId: sxs.alternate_candidate_id,
          text: sxs.alternate_text,
        },
      ],
    };
  }

  function parseJsonObject(value) {
    let parsed = value;
    if (typeof parsed === "string") {
      try {
        parsed = JSON.parse(parsed);
      } catch {
        return null;
      }
    }
    return parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)
      ? parsed
      : null;
  }

  function optionalString(value) {
    return typeof value === "string" && value.trim().length > 0 ? value : null;
  }

  function optionalTimestamp(value) {
    return Number.isSafeInteger(value) && value >= 0 ? value : null;
  }

  function normalizeDecisionOptions(value) {
    if (!Array.isArray(value)) return null;
    const options = value.map((option) => {
      if (typeof option === "string") return option;
      return option && typeof option === "object" ? option.kind : null;
    }).filter((option) => typeof option === "string" && option.trim().length > 0);
    return [...new Set(options)];
  }

  function normalizeApproval(value) {
    const raw = parseJsonObject(value);
    const approvalId = optionalString(raw?.approval_id ?? raw?.approvalId);
    if (raw === null || approvalId === null) return null;
    const editableMessage = parseJsonObject(raw.editable_message);
    return {
      approvalId,
      requestId: optionalString(raw.request_id ?? raw.requestId),
      messageId: optionalString(raw.message_id ?? raw.messageId),
      taskId: optionalString(raw.task_id ?? raw.taskId),
      status: optionalString(raw.status) ?? "unknown",
      decision: optionalString(raw.decision),
      decisionOptions: normalizeDecisionOptions(raw.decision_options ?? raw.decisionOptions),
      host: optionalString(raw.host),
      method: optionalString(raw.method),
      path: optionalString(raw.path),
      purposeSummary: optionalString(raw.purpose_summary ?? raw.purposeSummary)
        ?? optionalString(raw.short_explanation)
        ?? optionalString(raw.reason)
        ?? optionalString(raw.action_description),
      requestedAtMs: optionalTimestamp(raw.requested_at_ms ?? raw.requestedAtMs),
      requestExpiresAtMs: optionalTimestamp(raw.request_expires_at_ms ?? raw.requestExpiresAtMs),
      scope: raw.scope ?? null,
      allowAlwaysScope: raw.allow_always_scope ?? raw.always_scope ?? raw.allowAlwaysScope ?? null,
      editableMessageAvailable: raw.editable_message_available === true
        || raw.editableMessageAvailable === true || editableMessage !== null,
      messageRevision: optionalTimestamp(raw.message_revision ?? raw.messageRevision),
      isActionable: raw.is_actionable !== false && raw.isActionable !== false,
    };
  }

  function normalizeApprovalList(value) {
    const raw = parseJsonObject(value);
    if (raw === null) {
      const error = new Error("审批响应必须是对象");
      error.code = "MUSE_INVALID_APPROVALS";
      throw error;
    }
    const pending = raw.pending_approvals ?? raw.pending ?? [];
    const recent = raw.recent_approvals ?? raw.recent ?? [];
    if (!Array.isArray(pending) || !Array.isArray(recent)) {
      const error = new Error("审批响应中的 pending/recent 必须是数组");
      error.code = "MUSE_INVALID_APPROVALS";
      throw error;
    }
    return {
      pending: pending.map(normalizeApproval).filter(Boolean),
      recent: recent.map(normalizeApproval).filter(Boolean),
    };
  }

  function approvalError(code, message, extra = {}) {
    const error = new Error(message);
    error.code = code;
    Object.assign(error, extra);
    return error;
  }

  function isTerminalApproval(approval, approvalId) {
    return approval && approval.approvalId === approvalId
      && ["approved", "denied", "timed_out"].includes(approval.status);
  }

  function normalizeWidgetState(state) {
    const wrapper = parseJsonObject(state);
    if (wrapper === null) return { version: 0, data: {} };
    const nestedData = parseJsonObject(wrapper.data);
    if (nestedData !== null) {
      return {
        version: Number.isSafeInteger(wrapper.version) && wrapper.version >= 0
          ? wrapper.version
          : 0,
        data: nestedData,
      };
    }
    // Some history responses omit the {data, version} wrapper.
    return { version: 0, data: wrapper };
  }

  function normalizeOptionInteraction(event, widget, sessionId) {
    if (event?.event_name !== "message.assistant" || widget?.kind !== "option") return null;
    if (typeof event.message_id !== "string" || event.message_id.trim().length === 0
      || typeof widget.widget_id !== "string" || widget.widget_id.trim().length === 0) {
      return null;
    }
    const data = parseJsonObject(widget.data);
    if (data === null || !Array.isArray(data.options)
      || data.options.length === 0
      || data.options.some((option) => typeof option !== "string" || option.trim().length === 0)) {
      return null;
    }

    const state = normalizeWidgetState(widget.state);
    const rawSelectedText = typeof state.data.selectedText === "string"
      ? state.data.selectedText
      : null;
    const selectedOptionIndex = rawSelectedText === null
      ? null
      : data.options.indexOf(rawSelectedText);
    const customInput = parseJsonObject(data.custom_input);
    const allowsCustomText = customInput !== null;
    const selectedText = rawSelectedText !== null
      && (selectedOptionIndex >= 0 || allowsCustomText)
      ? rawSelectedText
      : null;
    const options = data.options.map((text, index) => ({
      index,
      label: String.fromCharCode(65 + index),
      text,
    }));

    return {
      kind: "option",
      sessionId,
      seq: typeof event.seq === "number" ? event.seq : null,
      widgetId: widget.widget_id,
      assistantMessageId: event.message_id,
      replyToMessageId: typeof event.reply_to_message_id === "string"
        ? event.reply_to_message_id
        : null,
      status: selectedText === null ? "pending" : "selected",
      stateVersion: state.version,
      selectedText,
      selectedOptionIndex: selectedText !== null && selectedOptionIndex >= 0
        ? selectedOptionIndex
        : null,
      options,
      buttonStyle: typeof data.button_style === "string" ? data.button_style : null,
      customInputPlaceholder: typeof customInput?.placeholder === "string"
        ? customInput.placeholder
        : null,
    };
  }

  function normalizeEventInteractions(event, sessionId) {
    const interactions = [];
    const sxs = normalizeSxsInteraction(event, sessionId);
    if (sxs !== null) interactions.push(sxs);
    const widgets = Array.isArray(event?.payload?.widgets) ? event.payload.widgets : [];
    for (const widget of widgets) {
      const option = normalizeOptionInteraction(event, widget, sessionId);
      if (option !== null) interactions.push(option);
    }
    return interactions;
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
   * @param {(input: object) => Promise<object>} [options.prepareAttachments]
   *   Prepares local attachments using the resolved account's gateway.
   * @param {() => string | Promise<string>} [options.createSessionId]
   *   Optional UUID generator, mainly for tests or controlled ID generation.
   */
  function createClient(options = {}) {
    assertObject(options, "options");

    const {
      resolveContext = () => resolveBrowserContext(),
      expectedNodeId,
      validateContext,
      prepareAttachments,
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
    if (prepareAttachments !== undefined && typeof prepareAttachments !== "function") {
      throw new TypeError("prepareAttachments 必须是函数");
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

    function messageParams(items, sessionId, nodeId, extraParams) {
      if (extraParams !== undefined) assertObject(extraParams, "options.extraParams");
      // Core routing fields come last and cannot be overridden by extraParams.
      return {
        ...extraParams,
        items,
        node_id: nodeId,
        session_id: sessionId,
      };
    }

    function inlineMessageBytes(items) {
      return items.reduce((total, item) => {
        if (item.type === "text") return total;
        const contentBytes = item.type === "file_ref"
          ? 0
          : Math.floor(3 * item.data_base64.length / 4);
        return total + contentBytes + 3 * (item.filename?.length ?? 0);
      }, 65536);
    }

    async function dispatchSideChat(text, sessionId, options, expectedKind = "side") {
      assertNonEmptyString(sessionId, "sessionId");
      assertObject(options, "options");
      if (typeof text !== "string") throw new TypeError("text 必须是字符串");
      const {
        attachments = [],
        extraParams,
        requestOptions,
        forceFileRef = false,
        supportsVideoFileRefs = true,
        onProgress,
      } = options;
      if (!Array.isArray(attachments)) throw new TypeError("options.attachments 必须是数组");
      if (text.trim().length === 0 && (text.length > 0 || attachments.length === 0)) {
        throw new TypeError("text 必须是非空字符串，或提供 attachments");
      }
      if (requestOptions !== undefined) assertObject(requestOptions, "options.requestOptions");

      let prepared = null;
      let items = [];
      let dispatchStarted = false;
      try {
        let gateway;
        let nodeId;
        if (attachments.length > 0) {
          if (!prepareAttachments) {
            const error = new Error("当前客户端未配置 prepareAttachments，不能发送附件");
            error.code = "MUSE_ATTACHMENTS_UNSUPPORTED";
            throw error;
          }
          ({ gateway, nodeId } = await getContext());
          prepared = await prepareAttachments({
            attachments,
            gateway,
            nodeId,
            text,
            requestOptions,
            forceFileRef,
            supportsVideoFileRefs,
            onProgress,
          });
          assertObject(prepared, "prepareAttachments() 返回值");
          if (!Array.isArray(prepared.items) || prepared.items.length === 0) {
            throw new TypeError("prepareAttachments() 必须返回非空 items 数组");
          }

          // Uploads use the originally resolved gateway. Revalidate immediately
          // before dispatch so an account/device switch cannot cross targets.
          const latest = await getContext();
          if (latest.gateway !== gateway || latest.nodeId !== nodeId) {
            const error = new Error("附件准备期间账号或设备上下文发生变化，已阻止发送");
            error.code = "MUSE_CONTEXT_MISMATCH";
            throw error;
          }
          items = [...prepared.items];
        } else {
          ({ gateway, nodeId } = await getContext());
        }

        if (text.length > 0) items.push({ type: "text", text });
        const estimatedBytes = 3 * text.length + inlineMessageBytes(items);
        if (estimatedBytes > 0xffd100) {
          const error = new Error("内联附件与文本超过单条加密请求预算；请改用 file_ref");
          error.code = "MUSE_INLINE_TOO_LARGE";
          error.estimatedInlineBytes = estimatedBytes;
          error.limit = 0xffd100;
          throw error;
        }

        // No automatic retry: after this call starts, even a timeout can mean
        // the server accepted the message and its attachments.
        dispatchStarted = true;
        const result = await gateway.sendRequest(
          "chat.stream",
          messageParams(items, sessionId, nodeId, extraParams),
          requestOptions,
        );
        const acknowledged = normalizeAck(result, sessionId, expectedKind);
        if (prepared?.summaries) acknowledged.attachments = prepared.summaries;
        return acknowledged;
      } catch (error) {
        if (!dispatchStarted && typeof prepared?.cleanup === "function") {
          try { await prepared.cleanup(); } catch {}
        }
        if (prepared?.uploadedPaths) error.uploadedPaths = [...prepared.uploadedPaths];
        throw error;
      }
    }

    async function createSideChat(text, options = {}) {
      const sessionId = await createSessionId();
      assertNonEmptyString(sessionId, "createSessionId() 返回值");
      return dispatchSideChat(text, sessionId, options, "side");
    }

    async function sendChat(text, sessionId, options = {}) {
      return dispatchSideChat(text, sessionId, options, "any");
    }

    async function sendSideChat(text, sessionId, options = {}) {
      return dispatchSideChat(text, sessionId, options, "side");
    }

    async function checkHealth(options = {}) {
      assertObject(options, "options");
      const { requestOptions } = options;
      if (requestOptions !== undefined) {
        assertObject(requestOptions, "options.requestOptions");
      }

      const { gateway } = await getContext();
      return gateway.sendRequest("vm.health", {}, requestOptions);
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

    // -- account workspace files (fs.list / fs.read / fs.stat) -------
    // Wire shapes verified against a live account VM (2026-12-28):
    //   fs.list {path} -> {path, entries: [{name,
    //     type: "directory"|"file", size? (files), modifiedAt (ISO),
    //     read_only}]}; a missing directory is HTTP 404 not_found,
    //     absolute paths HTTP 400.  GET is ACL-refused; POST only.
    //   fs.read {path, offset, len} -> {path: "/workspace/...",
    //     offset (clamped to size), len (actual), eof, data_base64,
    //     text? (UTF-8 files), read_only}; one call returns at most
    //     2 MiB however large len is, so full reads chunk by offset
    //     until eof.  Missing file 404, directory/traversal 400.
    //   fs.stat {path} -> {kind: "dir"|"file", size, modified_ms,
    //     path: "/workspace/...", read_only}.
    // Paths are jailed client-side to workspace/ as defence in
    // depth; the VM re-jails on its side.
    const FILE_READ_CHUNK = 2 * 1024 * 1024;
    const FILE_READ_MAX = 512 * 1024 * 1024;

    function normalizeWorkspacePath(value, name = "path") {
      assertNonEmptyString(value, name);
      if (/[\0-\x1f\x7f\\?#]/.test(value)) {
        const error = new Error(`${name} 无效`);
        error.code = "MUSE_FILE_PATH_INVALID";
        throw error;
      }
      const normalized = value.replace(/^\/+/, "").replace(/\/+$/, "");
      if ((normalized !== "workspace"
            && !normalized.startsWith("workspace/"))
          || normalized.split("/").some(
            (part) => !part || part === "." || part === "..")) {
        const error = new Error(`${name} 必须是 workspace/ 下的规范路径`);
        error.code = "MUSE_FILE_PATH_INVALID";
        throw error;
      }
      return normalized;
    }

    function fileEntry(raw, directory) {
      if (!raw || typeof raw !== "object"
          || typeof raw.name !== "string" || !raw.name
          || raw.name.includes("/")) {
        return null;
      }
      const isDir = raw.type === "directory" || raw.type === "dir";
      return {
        name: raw.name,
        path: `${directory}/${raw.name}`,
        type: isDir ? "dir" : "file",
        size: Number.isSafeInteger(raw.size) && raw.size >= 0
          ? raw.size : 0,
        modifiedAt: typeof raw.modifiedAt === "string"
          ? raw.modifiedAt : null,
        readOnly: raw.read_only === true,
      };
    }

    // Generated-file listing: with a sessionId the default directory
    // is that side chat's generated-files dir
    // (workspace/side-chats/<sessionId>); an explicit directory
    // (any workspace/ path) wins, and neither means workspace/.
    // A session that generated nothing has no such directory
    // upstream (404) -- that is an empty listing, not an error,
    // but only for the implicit session directory: an explicit
    // directory that is missing stays a 404 so typos surface.
    async function listGeneratedFiles(options = {}) {
      assertObject(options, "options");
      const { sessionId, directory, requestOptions } = options;
      if (sessionId !== undefined) {
        assertNonEmptyString(sessionId, "sessionId");
        if (/[\0-\x1f\x7f\\/]/.test(sessionId)) {
          const error = new Error("sessionId 无效");
          error.code = "MUSE_FILE_PATH_INVALID";
          throw error;
        }
      }
      if (requestOptions !== undefined) {
        assertObject(requestOptions, "options.requestOptions");
      }
      const implicit = directory === undefined && sessionId !== undefined;
      const dir = normalizeWorkspacePath(
        directory ?? (sessionId !== undefined
          ? `workspace/side-chats/${sessionId}` : "workspace"),
        "directory");
      const { gateway } = await getContext();
      let result;
      try {
        result = await gateway.sendRequest(
          "fs.list", { path: dir }, requestOptions);
      } catch (error) {
        if (implicit && error?.httpStatus === 404) {
          return { directory: dir, entries: [], missing: true };
        }
        throw error;
      }
      if (!Array.isArray(result?.entries)) {
        const error = new Error("fs.list 响应缺少 entries 数组");
        error.code = "MUSE_INVALID_FILE_LIST";
        throw error;
      }
      return {
        directory: dir,
        entries: result.entries
          .map((raw) => fileEntry(raw, dir)).filter(Boolean),
        missing: false,
      };
    }

    async function statWorkspaceFile(remotePath, options = {}) {
      assertObject(options, "options");
      const { requestOptions } = options;
      if (requestOptions !== undefined) {
        assertObject(requestOptions, "options.requestOptions");
      }
      const path = normalizeWorkspacePath(remotePath, "remotePath");
      const { gateway } = await getContext();
      const result = await gateway.sendRequest(
        "fs.stat", { path }, requestOptions);
      return {
        path,
        name: path.split("/").pop(),
        type: result?.kind === "dir" ? "dir" : "file",
        size: Number.isSafeInteger(result?.size) && result.size >= 0
          ? result.size : 0,
        modifiedMs: typeof result?.modified_ms === "number"
          ? result.modified_ms : null,
        readOnly: result?.read_only === true,
      };
    }

    function decodeBase64(text) {
      const binary = root.atob(text);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i += 1) {
        bytes[i] = binary.charCodeAt(i);
      }
      return bytes;
    }

    // Full binary read, chunked at the VM's 2 MiB per-call cap.
    // maxBytes defaults to the upstream 512 MiB ceiling; callers
    // serving HTTP pass a tighter bound.  The size is statted first
    // so an oversize file fails before any bytes move, and every
    // chunk's offset/len is verified against the request -- a
    // short or shifted chunk is an error, never silent corruption.
    // onChunk(bytes, offset) fires per chunk (streaming callers);
    // the complete Uint8Array is still returned.
    async function readWorkspaceFile(remotePath, options = {}) {
      assertObject(options, "options");
      const {
        maxBytes = FILE_READ_MAX, requestOptions, onChunk,
      } = options;
      if (!Number.isSafeInteger(maxBytes) || maxBytes < 0
          || maxBytes > FILE_READ_MAX) {
        throw new TypeError(
          `maxBytes 必须是 0..${FILE_READ_MAX} 的整数`);
      }
      if (requestOptions !== undefined) {
        assertObject(requestOptions, "options.requestOptions");
      }
      if (onChunk !== undefined && typeof onChunk !== "function") {
        throw new TypeError("onChunk 必须是函数");
      }
      const path = normalizeWorkspacePath(remotePath, "remotePath");
      const stat = await statWorkspaceFile(path, { requestOptions });
      if (stat.type !== "file") {
        const error = new Error("path is not a file");
        error.code = "MUSE_FILE_NOT_FILE";
        error.httpStatus = 400;
        throw error;
      }
      if (stat.size > maxBytes) {
        const error = new Error(
          `文件 ${stat.size} 字节超过上限 ${maxBytes}`);
        error.code = "MUSE_FILE_TOO_LARGE";
        error.httpStatus = 413;
        error.size = stat.size;
        throw error;
      }
      const { gateway } = await getContext();
      const out = new Uint8Array(stat.size);
      let offset = 0;
      while (offset < stat.size) {
        const len = Math.min(FILE_READ_CHUNK, stat.size - offset);
        const result = await gateway.sendRequest(
          "fs.read", { path, offset, len },
          { maxResponseBytes: 8 * 1024 * 1024, ...requestOptions });
        const bytes = typeof result?.data_base64 === "string"
          ? decodeBase64(result.data_base64) : null;
        if (!bytes || result.offset !== offset
            || result.len !== bytes.length
            || bytes.length === 0 || bytes.length > len) {
          const error = new Error("fs.read 分段响应无效");
          error.code = "MUSE_INVALID_FILE_READ";
          throw error;
        }
        out.set(bytes, offset);
        onChunk?.(bytes, offset);
        offset += bytes.length;
        if (result.eof && offset < stat.size) {
          const error = new Error("fs.read 提前 eof，文件可能已变化");
          error.code = "MUSE_INVALID_FILE_READ";
          throw error;
        }
      }
      return out;
    }

    async function listApprovals(options = {}) {
      assertObject(options, "options");
      const { pendingOnly = false, requestOptions } = options;
      if (typeof pendingOnly !== "boolean") {
        throw new TypeError("pendingOnly 必须是布尔值");
      }
      if (requestOptions !== undefined) assertObject(requestOptions, "options.requestOptions");

      const { gateway } = await getContext();
      const result = await gateway.sendRequest("egress.approvals", {}, requestOptions);
      const approvals = normalizeApprovalList(result);
      return {
        pending: approvals.pending,
        recent: pendingOnly ? [] : approvals.recent,
      };
    }

    async function getApproval(approvalId, options = {}) {
      assertNonEmptyString(approvalId, "approvalId");
      assertObject(options, "options");
      const { requestOptions } = options;
      if (requestOptions !== undefined) assertObject(requestOptions, "options.requestOptions");

      const { gateway } = await getContext();
      const result = await gateway.sendRequest(
        "egress.approval",
        { approval_id: approvalId },
        requestOptions,
      );
      const approval = normalizeApproval(result?.approval);
      if (approval === null) {
        throw approvalError(
          "MUSE_APPROVAL_NOT_FOUND",
          "未找到该审批，或服务端返回了无法识别的审批记录",
          { approvalId },
        );
      }
      if (approval.approvalId !== approvalId) {
        throw approvalError(
          "MUSE_APPROVAL_MISMATCH",
          "审批详情与请求的 approvalId 不一致，已阻止决策",
          { approvalId },
        );
      }
      return approval;
    }

    async function decideApproval(approvalId, decision, options = {}) {
      assertNonEmptyString(approvalId, "approvalId");
      assertNonEmptyString(decision, "decision");
      assertObject(options, "options");
      const { scope, expectedMessageRevision, requestOptions } = options;
      if (requestOptions !== undefined) assertObject(requestOptions, "options.requestOptions");

      // Preflight is always read-only. Never invent options or broaden a grant.
      const target = await getApproval(approvalId, { requestOptions });
      if (target.status !== "pending") {
        throw approvalError(
          "MUSE_APPROVAL_ALREADY_RESOLVED",
          "该审批已处理，不能重复提交决策",
          { approvalId, status: target.status },
        );
      }
      if (!target.isActionable) {
        throw approvalError("MUSE_APPROVAL_NOT_ACTIONABLE", "该审批当前不可操作", { approvalId });
      }
      if (!target.decisionOptions?.includes(decision)) {
        throw approvalError(
          "MUSE_APPROVAL_DECISION_UNAVAILABLE",
          "所选决策不在服务端返回的 decisionOptions 中",
          { approvalId, decision, decisionOptions: target.decisionOptions },
        );
      }
      const persistent = decision === "allow_always" || decision === "deny_always";
      // Default to the scope the server itself returned for this
      // approval (never invented/broadened locally).
      const effectiveScope = scope ?? target.allowAlwaysScope ?? target.scope;
      if (persistent && (effectiveScope === null || typeof effectiveScope !== "object" || Array.isArray(effectiveScope))) {
        throw approvalError(
          "MUSE_APPROVAL_SCOPE_REQUIRED",
          "持久授权必须显式提供对象形式的 scope",
          { approvalId, decision },
        );
      }
      const revision = target.editableMessageAvailable
        ? expectedMessageRevision ?? target.messageRevision
        : undefined;
      if (target.editableMessageAvailable
        && (!Number.isSafeInteger(revision) || revision < 0)) {
        throw approvalError(
          "MUSE_APPROVAL_REVISION_REQUIRED",
          "可编辑审批必须提供非负整数 expectedMessageRevision",
          { approvalId },
        );
      }

      const params = {
        approval_id: approvalId,
        decision,
        ...(target.editableMessageAvailable ? { expected_message_revision: revision } : {}),
        ...(persistent ? { always_scope: effectiveScope } : {}),
        ...(decision === "allow_always" ? { allow_always_scope: effectiveScope } : {}),
        notification_channel: "ui",
      };
      let writeResult = null;
      let writeError = null;
      try {
        // Exactly one decision write. An exception can mean the server accepted
        // the write but the response was lost, so it is never blindly replayed.
        writeResult = await getContext().then(({ gateway }) =>
          gateway.sendRequest("egress.approval.decide", params, requestOptions));
      } catch (error) {
        writeError = error;
      }

      const returned = normalizeApproval(writeResult?.approval);
      if (isTerminalApproval(returned, approvalId)) {
        return {
          status: returned.status,
          confirmation: "egress.approval.decide",
          approvalId,
          decision,
          approval: returned,
        };
      }

      // The web client reconciles ambiguous outcomes against the authoritative
      // list. Do the same at most twice, using reads only.
      let lastReconcileError = null;
      for (let attempt = 0; attempt < 2; attempt += 1) {
        try {
          const latest = await listApprovals({ requestOptions });
          const match = [...latest.recent, ...latest.pending]
            .find((approval) => isTerminalApproval(approval, approvalId));
          if (match) {
            return {
              status: match.status,
              confirmation: "egress.approvals",
              approvalId,
              decision,
              approval: match,
            };
          }
        } catch (error) {
          lastReconcileError = error;
        }
      }

      throw approvalError(
        "MUSE_UNCONFIRMED_APPROVAL",
        "审批结果未确认；禁止重复提交，请稍后使用 approvals 只读核实",
        {
          approvalId,
          decision,
          cause: writeError ?? lastReconcileError,
          outcome: writeResult === null ? "unconfirmed" : "pending",
        },
      );
    }

    async function getSideChatInteractions(sessionId, options = {}) {
      assertNonEmptyString(sessionId, "sessionId");
      assertObject(options, "options");
      const { limit = 200, pendingOnly = false, requestOptions } = options;
      if (!Number.isInteger(limit) || limit < 1 || limit > 1000) {
        throw new TypeError("limit 必须是 1 到 1000 之间的整数");
      }
      if (typeof pendingOnly !== "boolean") {
        throw new TypeError("pendingOnly 必须是布尔值");
      }
      if (requestOptions !== undefined) {
        assertObject(requestOptions, "options.requestOptions");
      }

      const { gateway } = await getContext();
      const result = await gateway.sendRequest(
        "chat.history",
        { limit, transcript_mode: "messages", session_id: sessionId },
        requestOptions,
      );
      if (!Array.isArray(result?.chat_events)) {
        const error = new Error("chat.history 响应缺少 chat_events 数组");
        error.code = "MUSE_INVALID_CHAT_HISTORY";
        error.result = result;
        throw error;
      }

      return result.chat_events
        .flatMap((event) => normalizeEventInteractions(event, sessionId))
        .filter((interaction) => !pendingOnly || interaction.status === "pending")
        .sort((a, b) => (b.seq ?? 0) - (a.seq ?? 0));
    }

    /**
     * Respond to an option widget using the same two-step protocol as the web app.
     * Only an existing option can be selected; arbitrary custom input is not
     * accepted by this API. Neither chat.stream nor widgets.state.set is retried.
     */
    async function respondSideChatInteraction(sessionId, response, options = {}) {
      assertNonEmptyString(sessionId, "sessionId");
      assertObject(response, "response");
      assertObject(options, "options");
      assertNonEmptyString(response.widgetId, "response.widgetId");
      if (response.assistantMessageId !== undefined) {
        assertNonEmptyString(response.assistantMessageId, "response.assistantMessageId");
      }

      const hasOptionIndex = response.optionIndex !== undefined;
      const hasText = response.text !== undefined;
      if (hasOptionIndex === hasText) {
        throw new TypeError("response.optionIndex 与 response.text 必须且只能提供一个");
      }
      if (hasOptionIndex
        && (!Number.isInteger(response.optionIndex) || response.optionIndex < 0)) {
        throw new TypeError("response.optionIndex 必须是非负整数");
      }
      if (hasText) assertNonEmptyString(response.text, "response.text");

      const {
        limit = 200,
        requestOptions,
        createInteractionId = () => root.crypto?.randomUUID?.(),
        createMutationId = () => root.crypto?.randomUUID?.(),
      } = options;
      if (typeof createInteractionId !== "function"
        || typeof createMutationId !== "function") {
        throw new TypeError("createInteractionId 和 createMutationId 必须是函数");
      }
      if (requestOptions !== undefined) {
        assertObject(requestOptions, "options.requestOptions");
      }

      const interactions = await getSideChatInteractions(sessionId, {
        limit,
        requestOptions,
      });
      const matches = interactions.filter((interaction) =>
        interaction.kind === "option"
        && interaction.widgetId === response.widgetId
        && (response.assistantMessageId === undefined
          || interaction.assistantMessageId === response.assistantMessageId));
      if (matches.length === 0) {
        const error = new Error("未找到匹配的 option 交互；请重新读取 interactions");
        error.code = "MUSE_INTERACTION_NOT_FOUND";
        throw error;
      }
      if (matches.length > 1) {
        const error = new Error("widget 匹配到多个交互；请提供 assistantMessageId");
        error.code = "MUSE_INTERACTION_AMBIGUOUS";
        throw error;
      }

      const target = matches[0];
      if (target.status !== "pending") {
        const error = new Error("该交互已经完成，不能重复提交");
        error.code = "MUSE_INTERACTION_ALREADY_RESOLVED";
        error.selectedText = target.selectedText;
        error.selectedOptionIndex = target.selectedOptionIndex;
        throw error;
      }

      let selectedOption;
      if (hasOptionIndex) {
        selectedOption = target.options[response.optionIndex];
      } else {
        const textMatches = target.options.filter((option) => option.text === response.text);
        if (textMatches.length > 1) {
          const error = new Error("候选原文不唯一，请改用 optionIndex");
          error.code = "MUSE_OPTION_AMBIGUOUS";
          throw error;
        }
        selectedOption = textMatches[0];
      }
      if (!selectedOption) {
        const error = new Error("所选项不在服务端返回的候选列表中；不支持自定义输入");
        error.code = "MUSE_OPTION_NOT_FOUND";
        throw error;
      }

      // Generate and validate both IDs before the first write. A generator
      // failure after chat.stream would otherwise make the outcome ambiguous.
      const interactionId = await createInteractionId();
      const mutationId = await createMutationId();
      assertNonEmptyString(interactionId, "createInteractionId() 返回值");
      assertNonEmptyString(mutationId, "createMutationId() 返回值");
      if (interactionId === mutationId) {
        throw new TypeError("interactionId 与 mutationId 必须独立且不同");
      }

      const baseStateVersion = target.stateVersion;

      // Node gateways expose their route table. Detect a missing state route
      // before chat.stream so a local capability gap cannot leave a half-click.
      const { gateway: preflightGateway } = await getContext();
      const configuredRoutes = preflightGateway.config?.routes;
      if (configuredRoutes !== null && typeof configuredRoutes === "object"
        && !configuredRoutes["widgets.state.set"]) {
        const error = new Error("当前网关缺少 widgets.state.set 路由，已在发送消息前阻止");
        error.code = "MUSE_INTERACTION_STATE_ROUTE_MISSING";
        throw error;
      }

      let accepted = null;
      let writeError;
      let phase = "chat.stream";
      try {
        // sendChat (any kind): option widgets also live in the
        // main chat, whose ack is non-thread (2026-12-27).
        accepted = await sendChat(selectedOption.text, sessionId, {
          extraParams: {
            metadata: {
              message_origin: {
                kind: "options_widget",
                widget_id: target.widgetId,
                message_id: target.assistantMessageId,
                option_index: selectedOption.index,
                interaction_id: interactionId,
              },
            },
          },
          requestOptions,
        });
      } catch (error) {
        writeError = error;
      }

      let stateVersion = null;
      if (accepted !== null) {
        phase = "widgets.state.set";
        try {
          const { gateway } = await getContext();
          const stateResult = await gateway.sendRequest("widgets.state.set", {
            base_version: baseStateVersion,
            mutation_id: mutationId,
            state: { selectedText: selectedOption.text },
            widget_id: target.widgetId,
          }, requestOptions);
          const returnedStateWrapper = parseJsonObject(stateResult?.state);
          const returnedState = normalizeWidgetState(returnedStateWrapper);
          const hasReturnedVersion = parseJsonObject(returnedStateWrapper?.data) !== null
            && Number.isSafeInteger(returnedStateWrapper?.version)
            && returnedStateWrapper.version >= 0;
          if (stateResult?.applied === true
            && returnedState.data.selectedText === selectedOption.text) {
            stateVersion = hasReturnedVersion ? returnedState.version : null;
            return {
              status: "selected",
              confirmation: "widgets.state.set",
              sessionId,
              widgetId: target.widgetId,
              assistantMessageId: target.assistantMessageId,
              optionIndex: selectedOption.index,
              selectedText: selectedOption.text,
              interactionId,
              mutationId,
              baseStateVersion,
              stateVersion,
              messageId: accepted.messageId,
              acceptedUserMessageId: accepted.messageId,
            };
          }
          writeError = new Error("widgets.state.set 未确认应用了目标状态");
          writeError.code = "MUSE_WIDGET_STATE_UNCONFIRMED";
          writeError.result = stateResult;
        } catch (error) {
          writeError = error;
        }
      }

      // Exactly one read-only confirmation attempt is allowed after a write
      // error. In particular, never resend the already accepted user message.
      try {
        const latest = await getSideChatInteractions(sessionId, {
          limit,
          requestOptions,
        });
        const confirmed = latest.find((interaction) =>
          interaction.kind === "option"
          && interaction.widgetId === target.widgetId
          && interaction.assistantMessageId === target.assistantMessageId
          && interaction.status === "selected"
          && interaction.selectedOptionIndex === selectedOption.index
          && interaction.selectedText === selectedOption.text
          && interaction.stateVersion > baseStateVersion);
        if (confirmed) {
          return {
            status: "selected",
            confirmation: "chat.history",
            sessionId,
            widgetId: target.widgetId,
            assistantMessageId: target.assistantMessageId,
            optionIndex: selectedOption.index,
            selectedText: selectedOption.text,
            interactionId,
            mutationId,
            baseStateVersion,
            stateVersion: confirmed.stateVersion,
            messageId: accepted?.messageId ?? null,
            acceptedUserMessageId: accepted?.messageId ?? null,
          };
        }
      } catch {
        // The original write error is retained as cause; no further request is
        // made because another read still could not make a retry safe.
      }

      const error = new Error(
        "交互结果未确认；消息可能已被接受，禁止重发，请稍后只读检查 interactions",
      );
      error.code = "MUSE_UNCONFIRMED_INTERACTION";
      error.phase = phase;
      error.sessionId = sessionId;
      error.widgetId = target.widgetId;
      error.assistantMessageId = target.assistantMessageId;
      error.optionIndex = selectedOption.index;
      error.interactionId = interactionId;
      error.mutationId = mutationId;
      error.messageId = accepted?.messageId ?? null;
      error.acceptedUserMessageId = accepted?.messageId ?? null;
      error.cause = writeError;
      throw error;
    }

    return Object.freeze({
      createSideChat,
      sendChat,
      sendSideChat,
      checkHealth,
      listChats,
      listSideChats,
      listGeneratedFiles,
      statWorkspaceFile,
      readWorkspaceFile,
      listApprovals,
      getApproval,
      decideApproval,
      getSideChatInteractions,
      respondSideChatInteraction,
    });
  }

  return Object.freeze({
    createClient,
    resolveBrowserContext,
    normalizeApproval,
    normalizeApprovalList,
  });
});
