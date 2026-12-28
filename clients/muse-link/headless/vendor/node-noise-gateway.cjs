"use strict";

const { EventEmitter } = require("node:events");
const { webcrypto } = require("node:crypto");
const WebSocket = require("ws");
const { HttpsProxyAgent } = require("https-proxy-agent");
const { NoiseXXInitiator, EMPTY } = require("./lib/noise-xx.cjs");
const { NoiseTransport, decodeVmChallenge } = require("./lib/noise-protocol.cjs");

const DEFAULT_INGRESS = "wss://hatch.metaaivm.com/v1/noise";
const DEFAULT_ROUTES = Object.freeze({
  "sessions.list": { httpMethod: "GET", path: "/api/session/list" },
  "vm.health": { httpMethod: "GET", path: "/health" },
  "chat.history": { httpMethod: "GET", path: "/chat/history" },
  "chat.stream": { httpMethod: "POST", path: "/chat/stream" },
  "widgets.state.set": { httpMethod: "POST", path: "/widgets/state" },
  "fs.write": { httpMethod: "POST", path: "/fs/write" },
  "fs.list": { httpMethod: "POST", path: "/fs/list" },
  "fs.read": { httpMethod: "POST", path: "/fs/read" },
  "fs.stat": { httpMethod: "POST", path: "/fs/stat" },
  "fs.rename": { httpMethod: "POST", path: "/fs/rename" },
  "fs.delete": { httpMethod: "POST", path: "/fs/delete" },
  "egress.approvals": { httpMethod: "GET", path: "/approvals", service: "sentinel" },
  "egress.approval": { httpMethod: "GET", path: "/approvals/{approval_id}", service: "sentinel" },
  "egress.approval.decide": {
    httpMethod: "POST",
    path: "/approvals/{approval_id}/decide",
    service: "sentinel",
  },
  "egress.approval.history": {
    httpMethod: "GET",
    path: "/approvals/history",
    service: "sentinel",
  },
});
function createMessage1ProtocolV1() {
  // The current primary-VM handshake carries a fresh 32-byte client nonce as
  // protobuf field 1 (length-delimited), producing a 34-byte cleartext payload.
  const payload = new Uint8Array(34);
  payload.set([10, 32]);
  webcrypto.getRandomValues(payload.subarray(2));
  return payload;
}

function assertNonEmptyString(value, name) {
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new TypeError(`${name} must be a non-empty string`);
  }
}

function encodeQuery(path, params, excludedKeys = new Set()) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params ?? {})) {
    if (excludedKeys.has(key) || value === null || value === undefined) continue;
    if (Array.isArray(value)) {
      for (const item of value) {
        if (item !== null && item !== undefined) query.append(key, String(item));
      }
    } else if (typeof value === "object") {
      query.append(key, JSON.stringify(value));
    } else {
      query.append(key, String(value));
    }
  }
  const serialized = query.toString();
  return serialized ? `${path}?${serialized}` : path;
}

function resolveRoutePath(pathTemplate, params, pathKeys) {
  return pathTemplate.replace(/\{([A-Za-z0-9_]+)\}/g, (_match, key) => {
    const value = params?.[key];
    assertNonEmptyString(value, `route parameter ${key}`);
    pathKeys.add(key);
    return encodeURIComponent(value);
  });
}

function buildNoiseUrl({
  ingressUrl,
  vmId,
  token,
  notaryToken,
  appId,
  requestId,
  allowInsecure,
}) {
  const url = new URL(ingressUrl);
  if (url.protocol !== "wss:" && !(allowInsecure && url.protocol === "ws:")) {
    throw new Error("Noise ingress must use wss://");
  }
  if (url.username || url.password || url.search || url.hash) {
    throw new Error("Noise ingress must not contain credentials, query, or hash");
  }

  url.searchParams.set("vm_id", vmId);
  url.searchParams.set("auth_token", token);
  if (notaryToken) url.searchParams.set("notary_token", notaryToken);
  url.searchParams.set("app_id", appId);
  url.searchParams.set("app_version", "2");
  url.searchParams.set("request_id", requestId);
  return url.toString();
}

function abortError(message = "Operation aborted") {
  return new DOMException(message, "AbortError");
}

function responseError(message, code, extra = {}) {
  const error = new Error(message);
  error.code = code;
  Object.assign(error, extra);
  return error;
}

class NoiseGateway extends EventEmitter {
  constructor(options) {
    super();
    if (!options || typeof options !== "object") {
      throw new TypeError("options must be an object");
    }

    const {
      gatewayUrl,
      vmId,
      nodeId,
      accountId,
      getToken,
      getNotaryToken,
      appId = "hatch-web",
      ingressUrl = DEFAULT_INGRESS,
      allowInsecure = false,
      proxyUrl = process.env.MUSE_PROXY_URL
        ?? process.env.HTTPS_PROXY
        ?? process.env.https_proxy,
      requestLocale = "en-US",
      connectTimeoutMs = 15000,
      requestTimeoutMs = 60000,
      routes = {},
      webSocketFactory,
    } = options;

    assertNonEmptyString(gatewayUrl, "gatewayUrl");
    assertNonEmptyString(vmId, "vmId");
    assertNonEmptyString(nodeId, "nodeId");
    assertNonEmptyString(accountId, "accountId");
    assertNonEmptyString(appId, "appId");
    if (typeof getToken !== "function") {
      throw new TypeError("getToken must be a function");
    }
    if (getNotaryToken !== undefined && typeof getNotaryToken !== "function") {
      throw new TypeError("getNotaryToken must be a function");
    }

    const parsedGateway = new URL(gatewayUrl);
    if (!["https:", "wss:"].includes(parsedGateway.protocol)) {
      throw new Error("gatewayUrl must use https:// or wss://");
    }
    if (parsedGateway.username || parsedGateway.password || parsedGateway.search) {
      throw new Error("gatewayUrl must not contain credentials or query parameters");
    }

    this.config = {
      gatewayUrl,
      vmId,
      nodeId,
      accountId,
      getToken,
      getNotaryToken,
      appId,
      ingressUrl,
      allowInsecure,
      proxyUrl,
      requestLocale,
      connectTimeoutMs,
      requestTimeoutMs,
      routes: { ...DEFAULT_ROUTES, ...routes },
      webSocketFactory,
    };
    this.ws = null;
    this.transport = null;
    this.pending = new Map();
    this.eventStreams = new Map();
    this.eventListeners = new Map();
    this.latestApprovalsSnapshot = null;
    this.connectPromise = null;
    this.handshakeWaiter = null;
    this.decryptChain = Promise.resolve();
    this.closed = false;
  }

  getDeviceId() {
    return this.config.nodeId;
  }

  getAccountId() {
    return this.config.accountId;
  }

  onEvent(name, listener) {
    assertNonEmptyString(name, "event name");
    if (typeof listener !== "function") throw new TypeError("event listener must be a function");
    if (!this.eventListeners.has(name)) this.eventListeners.set(name, new Set());
    const listeners = this.eventListeners.get(name);
    listeners.add(listener);

    // Match the web runtime: a new approvals listener first receives the most
    // recent snapshot, then live updates. Each gateway owns its own cache.
    if (name === "approvals.snapshot" && this.latestApprovalsSnapshot) {
      const { payload, meta } = this.latestApprovalsSnapshot;
      this.#notifyEventListener(listener, name, payload, meta);
    }
    return () => {
      listeners.delete(listener);
      if (listeners.size === 0 && this.eventListeners.get(name) === listeners) {
        this.eventListeners.delete(name);
      }
    };
  }

  #notifyEventListener(listener, name, payload, meta) {
    try {
      listener(payload, meta);
    } catch (error) {
      this.emit("eventListenerError", { name, error, accountId: this.config.accountId });
    }
  }

  #emitNamedEvent(name, payload, meta) {
    if (name === "approvals.snapshot") this.latestApprovalsSnapshot = { payload, meta };
    const listeners = this.eventListeners.get(name);
    if (!listeners) return;
    for (const listener of [...listeners]) {
      this.#notifyEventListener(listener, name, payload, meta);
    }
  }

  isConnected() {
    return this.ws?.readyState === WebSocket.OPEN && this.transport !== null;
  }

  async connect({ signal } = {}) {
    if (this.isConnected()) return this;
    if (this.connectPromise) return this.connectPromise;
    if (this.closed) throw new Error("Noise gateway is closed");

    this.connectPromise = this.#open(signal).finally(() => {
      this.connectPromise = null;
    });
    return this.connectPromise;
  }

  async #open(signal) {
    signal?.throwIfAborted();

    const token = await this.config.getToken({ forceRefresh: false, signal });
    assertNonEmptyString(token, "getToken() result");
    const notaryToken = this.config.getNotaryToken
      ? await this.config.getNotaryToken({ signal })
      : null;
    if (notaryToken !== null && notaryToken !== undefined) {
      assertNonEmptyString(notaryToken, "getNotaryToken() result");
    }

    // This URL contains short-lived credentials. Never include it in logs or errors.
    const target = buildNoiseUrl({
      ingressUrl: this.config.ingressUrl,
      vmId: this.config.vmId,
      token,
      notaryToken,
      appId: this.config.appId,
      requestId: webcrypto.randomUUID(),
      allowInsecure: this.config.allowInsecure,
    });
    const agent = this.config.proxyUrl
      ? new HttpsProxyAgent(this.config.proxyUrl)
      : undefined;
    const factory = this.config.webSocketFactory
      ?? ((url, options) => new WebSocket(url, options));
    const ws = factory(target, {
      agent,
      origin: "https://muse.ai",
      maxPayload: 1024 * 1024,
      perMessageDeflate: false,
    });
    this.ws = ws;

    const abort = () => {
      try { ws.close(); } catch {}
    };
    signal?.addEventListener("abort", abort, { once: true });

    try {
      await this.#waitForOpen(ws, signal);
      const handshake = new NoiseXXInitiator();
      await handshake.initialize();

      const message2Promise = this.#waitForHandshakeMessage(ws);
      const message1Payload = createMessage1ProtocolV1();
      const message1 = await handshake.writeMessage1(message1Payload);
      ws.send(message1);
      const message2 = await message2Promise;
      const challenge = await handshake.readMessage2(message2);

      const vmChallenge = decodeVmChallenge(challenge);
      if (vmChallenge) {
        const error = responseError(
          "This account requires a confidential-VM attestation or recovery-key challenge; the standard Node handshake cannot continue",
          "MUSE_VM_CHALLENGE_UNSUPPORTED",
          { vmState: vmChallenge.state },
        );
        handshake.destroy();
        throw error;
      }

      const message3 = await handshake.writeMessage3(EMPTY);
      ws.send(message3);
      const [writeCipher, readCipher] = await handshake.split();
      this.transport = new NoiseTransport(writeCipher, readCipher);
      this.closed = false;
      this.emit("connected", {
        accountId: this.config.accountId,
        vmId: this.config.vmId,
      });
    } catch (error) {
      try { ws.close(); } catch {}
      this.transport = null;
      if (this.ws === ws) this.ws = null;
      if (signal?.aborted) throw abortError();
      throw error;
    } finally {
      signal?.removeEventListener("abort", abort);
      this.#rejectHandshakeWaiter(new Error("Noise handshake ended"));
    }
  }

  #waitForOpen(ws, signal) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        cleanup();
        reject(new Error("Noise WebSocket open timed out"));
      }, this.config.connectTimeoutMs);
      const onOpen = () => { cleanup(); resolve(); };
      const onError = () => {
        cleanup();
        reject(new Error("Noise WebSocket connection failed"));
      };
      const onClose = (code) => {
        cleanup();
        reject(responseError(
          `Noise WebSocket closed before opening (code ${code})`,
          "MUSE_WS_CLOSED_BEFORE_OPEN",
          { closeCode: code },
        ));
      };
      const onUnexpectedResponse = (_request, response) => {
        cleanup();
        reject(responseError(
          `Noise WebSocket refused with HTTP ${response.statusCode}`,
          "MUSE_WS_HTTP_ERROR",
          { httpStatus: response.statusCode },
        ));
      };
      const onAbort = () => {
        cleanup();
        reject(abortError());
      };
      const cleanup = () => {
        clearTimeout(timer);
        ws.off("open", onOpen);
        ws.off("error", onError);
        ws.off("close", onClose);
        ws.off("unexpected-response", onUnexpectedResponse);
        signal?.removeEventListener("abort", onAbort);
      };
      ws.once("open", onOpen);
      ws.once("error", onError);
      ws.once("close", onClose);
      ws.once("unexpected-response", onUnexpectedResponse);
      signal?.addEventListener("abort", onAbort, { once: true });
      ws.on("message", (data) => this.#onMessage(data));
      ws.on("close", (code) => this.#onClose(code));
      ws.on("error", (error) => this.emit("transportError", error));
    });
  }

  #waitForHandshakeMessage(ws) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.handshakeWaiter = null;
        reject(new Error("Noise handshake timed out"));
      }, this.config.connectTimeoutMs);
      this.handshakeWaiter = {
        resolve: (data) => {
          clearTimeout(timer);
          this.handshakeWaiter = null;
          resolve(data);
        },
        reject: (error) => {
          clearTimeout(timer);
          this.handshakeWaiter = null;
          reject(error);
        },
      };
      if (ws.readyState !== WebSocket.OPEN) {
        this.handshakeWaiter.reject(new Error("Noise WebSocket is not open"));
      }
    });
  }

  #rejectHandshakeWaiter(error) {
    this.handshakeWaiter?.reject(error);
  }

  #onMessage(data) {
    const bytes = data instanceof Uint8Array
      ? new Uint8Array(data.buffer, data.byteOffset, data.byteLength)
      : new Uint8Array(data);

    if (this.handshakeWaiter) {
      this.handshakeWaiter.resolve(bytes);
      return;
    }
    if (!this.transport) return;

    this.decryptChain = this.decryptChain
      .then(async () => {
        const frame = await this.transport.decryptFrame(bytes);
        if (frame) await this.#dispatch(frame);
      })
      .catch((error) => {
        this.emit("transportError", error);
        this.#rejectAll(responseError("Noise channel closed", "MUSE_NOISE_CLOSED"));
      });
  }

  #onClose(closeCode) {
    this.#rejectHandshakeWaiter(responseError(
      `Noise WebSocket closed during handshake (code ${closeCode ?? "unknown"})`,
      "MUSE_HANDSHAKE_CLOSED",
      { closeCode },
    ));
    this.#rejectAll(responseError("Noise channel closed", "MUSE_NOISE_CLOSED"));
    this.eventStreams.clear();
    this.transport = null;
    this.emit("disconnected", { closeCode });
  }

  async #dispatch(frame) {
    const pending = this.pending.get(frame.streamId);
    if (!pending) {
      // Keep the original frame-level event for compatibility and diagnostics.
      this.emit("event", frame);
      this.#dispatchEventFrame(frame);
      return;
    }

    if (frame.case === "response") {
      pending.status = frame.response.status;
      pending.headers = frame.response.headers;
      this.#appendBody(pending, frame.response.body);
      if (frame.response.endBody) this.#finish(frame.streamId);
      return;
    }
    if (frame.case === "bodyChunk") {
      this.#appendBody(pending, frame.data);
      if (frame.endBody) this.#finish(frame.streamId);
      return;
    }
    if (frame.case === "reset") {
      this.pending.delete(frame.streamId);
      clearTimeout(pending.timer);
      pending.reject(responseError(
        `Stream reset: ${frame.reset.reason || "unknown reason"}`,
        "MUSE_STREAM_RESET",
      ));
    }
  }

  #dispatchEventFrame(frame) {
    if (!["response", "bodyChunk", "reset"].includes(frame.case)) return;
    if (frame.case === "reset") {
      this.eventStreams.delete(frame.streamId);
      this.emit("unknownEvent", { streamId: frame.streamId, reason: "stream_reset", frame });
      return;
    }

    let stream = this.eventStreams.get(frame.streamId);
    if (!stream) {
      stream = { status: 0, headers: [], bodyParts: [], receivedBytes: 0 };
      this.eventStreams.set(frame.streamId, stream);
    }
    const bytes = frame.case === "response" ? frame.response.body : frame.data;
    const endBody = frame.case === "response" ? frame.response.endBody : frame.endBody;
    if (frame.case === "response") {
      stream.status = frame.response.status;
      stream.headers = frame.response.headers;
    }
    if (bytes?.length) {
      stream.receivedBytes += bytes.length;
      if (stream.receivedBytes > 16 * 1024 * 1024) {
        this.eventStreams.delete(frame.streamId);
        this.emit("unknownEvent", { streamId: frame.streamId, reason: "response_too_large" });
        return;
      }
      stream.bodyParts.push(new Uint8Array(bytes));
    }
    if (endBody) this.#finishEvent(frame.streamId);
  }

  #finishEvent(streamId) {
    const stream = this.eventStreams.get(streamId);
    if (!stream) return;
    this.eventStreams.delete(streamId);
    const length = stream.bodyParts.reduce((sum, part) => sum + part.length, 0);
    const body = new Uint8Array(length);
    let offset = 0;
    for (const part of stream.bodyParts) {
      body.set(part, offset);
      offset += part.length;
    }

    let parsed;
    try {
      parsed = JSON.parse(new TextDecoder().decode(body));
    } catch {
      this.emit("unknownEvent", { streamId, reason: "invalid_json", body });
      return;
    }
    const envelope = parsed?.type === "event"
      ? parsed
      : parsed?.ok === true && parsed.result?.type === "event" ? parsed.result : null;
    if (!envelope || typeof envelope.event !== "string" || envelope.event.trim().length === 0
      || stream.status >= 400) {
      this.emit("unknownEvent", { streamId, reason: "unrecognized_envelope", envelope: parsed });
      return;
    }

    const payload = Object.hasOwn(envelope, "payload") ? envelope.payload : null;
    const meta = {
      accountId: this.config.accountId,
      vmId: this.config.vmId,
      streamId,
      status: stream.status,
      headers: stream.headers,
      ...(Number.isSafeInteger(envelope.seq) ? { seq: envelope.seq } : {}),
    };
    this.emit("decodedEvent", { event: envelope.event, payload, meta });
    this.#emitNamedEvent(envelope.event, payload, meta);
  }

  #appendBody(pending, bytes) {
    if (!bytes?.length) return;
    pending.receivedBytes += bytes.length;
    if (pending.receivedBytes > pending.maxResponseBytes) {
      pending.reject(responseError("Noise response exceeded byte limit", "MUSE_RESPONSE_TOO_LARGE"));
      this.pending.delete(pending.streamId);
      clearTimeout(pending.timer);
      return;
    }
    pending.bodyParts.push(new Uint8Array(bytes));
  }

  #finish(streamId) {
    const pending = this.pending.get(streamId);
    if (!pending) return;
    this.pending.delete(streamId);
    clearTimeout(pending.timer);
    pending.detachAbort();

    const length = pending.bodyParts.reduce((sum, part) => sum + part.length, 0);
    const body = new Uint8Array(length);
    let offset = 0;
    for (const part of pending.bodyParts) {
      body.set(part, offset);
      offset += part.length;
    }
    const text = new TextDecoder().decode(body);

    if (pending.status >= 400) {
      let message = `HTTP ${pending.status}`;
      try {
        const parsed = JSON.parse(text);
        message = parsed.error?.message ?? parsed.error ?? parsed.message ?? message;
      } catch {}
      pending.reject(responseError(message, "MUSE_HTTP_ERROR", {
        httpStatus: pending.status,
      }));
      return;
    }
    if (!text) {
      pending.resolve(null);
      return;
    }

    try {
      const parsed = JSON.parse(text);
      if (parsed?.ok === true && "result" in parsed) {
        pending.resolve(parsed.result);
      } else if (parsed?.error) {
        pending.reject(responseError(
          parsed.error.message ?? String(parsed.error),
          "MUSE_GATEWAY_ERROR",
        ));
      } else {
        pending.resolve(parsed);
      }
    } catch {
      pending.resolve(body);
    }
  }

  async sendRequest(method, params = {}, options = {}) {
    const route = this.config.routes[method];
    if (!route) throw new Error(`No Noise route registered for ${method}`);
    options.signal?.throwIfAborted();
    await this.connect({ signal: options.signal });
    if (!this.isConnected()) throw new Error("Noise gateway is not connected");

    const isGet = route.httpMethod === "GET";
    const pathKeys = new Set();
    const routePath = resolveRoutePath(route.path, params, pathKeys);
    const path = isGet ? encodeQuery(routePath, params, pathKeys) : routePath;
    const body = isGet || route.requestBody === "empty"
      ? EMPTY
      : new TextEncoder().encode(JSON.stringify(params));
    const headers = [
      { key: "x-app-id", value: this.config.appId },
      { key: "x-request-id", value: webcrypto.randomUUID() },
      { key: "Accept-Language", value: options.requestLocale ?? this.config.requestLocale },
      ...(!isGet && route.requestBody !== "empty"
        ? [{ key: "Content-Type", value: "application/json" }]
        : []),
      ...(options.extraHeaders ?? []),
    ];

    const { streamId, frames } = await this.transport.encryptHttpRequest({
      httpMethod: route.httpMethod,
      path,
      body,
      headers,
      service: route.service ?? "daemon",
    });

    return new Promise((resolve, reject) => {
      const timeoutMs = options.timeoutMs ?? this.config.requestTimeoutMs;
      const maxResponseBytes = options.maxResponseBytes ?? 16 * 1024 * 1024;
      const onAbort = () => {
        const current = this.pending.get(String(streamId));
        if (!current) return reject(abortError());
        this.pending.delete(String(streamId));
        clearTimeout(current.timer);
        reject(abortError());
      };
      const pending = {
        streamId: String(streamId),
        resolve,
        reject,
        bodyParts: [],
        receivedBytes: 0,
        maxResponseBytes,
        status: 0,
        headers: [],
        timer: null,
        detachAbort: () => options.signal?.removeEventListener("abort", onAbort),
      };
      pending.timer = setTimeout(() => {
        this.pending.delete(String(streamId));
        reject(responseError(`Request timed out: ${method}`, "MUSE_REQUEST_TIMEOUT"));
      }, timeoutMs);

      this.pending.set(String(streamId), pending);
      options.signal?.addEventListener("abort", onAbort, { once: true });
      if (options.signal?.aborted) {
        onAbort();
        return;
      }

      try {
        for (const frame of frames) {
          if (this.ws?.readyState !== WebSocket.OPEN) {
            throw new Error("Noise channel closed during send");
          }
          this.ws.send(frame);
        }
      } catch (error) {
        this.pending.delete(String(streamId));
        clearTimeout(pending.timer);
        pending.detachAbort();
        reject(error);
      }
    });
  }

  #rejectAll(error) {
    for (const pending of this.pending.values()) {
      clearTimeout(pending.timer);
      pending.detachAbort();
      pending.reject(error);
    }
    this.pending.clear();
  }

  async close() {
    this.closed = true;
    this.#rejectAll(responseError("Noise gateway closed", "MUSE_GATEWAY_CLOSED"));
    this.#rejectHandshakeWaiter(new Error("Noise gateway closed"));
    if (!this.ws) return;
    const ws = this.ws;
    this.ws = null;
    this.transport = null;
    if (ws.readyState === WebSocket.CLOSED) return;
    await new Promise((resolve) => {
      const timer = setTimeout(resolve, 2000);
      ws.once("close", () => { clearTimeout(timer); resolve(); });
      try { ws.close(1000, "client shutdown"); } catch { clearTimeout(timer); resolve(); }
    });
  }
}

async function createNoiseGateway(options) {
  const gateway = new NoiseGateway(options);
  await gateway.connect({ signal: options.signal });
  return gateway;
}

module.exports = {
  DEFAULT_INGRESS,
  NoiseGateway,
  buildNoiseUrl,
  createNoiseGateway,
  encodeQuery,
};
