"use strict";

const { webcrypto } = require("node:crypto");
const protobuf = require("protobufjs");
const { EMPTY, concat, wipe } = require("./noise-xx.cjs");

const MAX_CHUNK_PAYLOAD = 65489;
const MAX_CHUNKS = 256;
const MAX_ASSEMBLIES = 16;
const MAX_ASSEMBLY_BYTES = 0x1000000;

const { root } = protobuf.parse(`
  syntax = "proto3";
  package hatch.noise;

  message NoiseTransportFrame {
    optional int64 chunk_id = 1;
    optional uint32 chunk_index = 2;
    optional uint32 total_chunks = 3;
    optional bytes payload = 4;
  }

  message ServiceRequest {
    ServiceType service = 1;
    bytes payload = 2;
  }

  message ServiceResponse {
    bytes payload = 1;
  }

  message ServiceFrame {
    int64 stream_id = 1;
    oneof kind {
      ApplicationRequest request = 2;
      ApplicationResponse response = 3;
      BodyChunk body_chunk = 4;
      Reset reset = 5;
    }
  }

  message Header {
    string key = 1;
    string value = 2;
  }

  message ApplicationRequest {
    string verb = 1;
    string path = 2;
    repeated Header headers = 3;
    bytes body = 4;
    bool end_body = 5;
  }

  message ApplicationResponse {
    int32 status = 1;
    repeated Header headers = 2;
    bytes body = 3;
    bool end_body = 4;
  }

  message BodyChunk {
    bytes data = 1;
    bool end_body = 2;
  }

  message Reset {
    Code code = 1;
    string reason = 2;

    enum Code {
      CODE_UNSPECIFIED = 0;
      CANCELLED = 1;
      TIMEOUT = 2;
      PROTOCOL_ERROR = 3;
      REFUSED_STREAM = 4;
      INTERNAL_ERROR = 5;
      SERVICE_UNAVAILABLE = 6;
    }
  }

  enum ServiceType {
    SERVICE_DAEMON = 0;
    SERVICE_SENTINEL = 1;
    SERVICE_VAULT = 2;
    SERVICE_AUTHD = 3;
    SERVICE_SSH_ACCESS = 4;
    SERVICE_YOLK = 5;
  }
`);

const NoiseTransportFrame = root.lookupType("hatch.noise.NoiseTransportFrame");
const ServiceRequest = root.lookupType("hatch.noise.ServiceRequest");
const ServiceResponse = root.lookupType("hatch.noise.ServiceResponse");
const ServiceFrame = root.lookupType("hatch.noise.ServiceFrame");
const ServiceType = root.lookupEnum("hatch.noise.ServiceType").values;

const SERVICES = Object.freeze({
  daemon: ServiceType.SERVICE_DAEMON,
  sentinel: ServiceType.SERVICE_SENTINEL,
  vault: ServiceType.SERVICE_VAULT,
  authd: ServiceType.SERVICE_AUTHD,
  ssh_access: ServiceType.SERVICE_SSH_ACCESS,
  yolk: ServiceType.SERVICE_YOLK,
});

function encode(type, value) {
  return type.encode(type.fromObject(value)).finish();
}

function decode(type, bytes) {
  return type.decode(bytes);
}

function encodeTransportFrame(chunkId, chunkIndex, totalChunks, payload) {
  return encode(NoiseTransportFrame, {
    chunkId: chunkId.toString(),
    chunkIndex,
    totalChunks,
    payload,
  });
}

class FrameAssembler {
  #assemblies = new Map();
  #poisoned = false;

  decode(bytes) {
    if (this.#poisoned) {
      throw new Error("NoiseFrameDecoder: poisoned after prior failure");
    }

    try {
      const frame = decode(NoiseTransportFrame, bytes);
      const chunkId = String(frame.chunkId ?? "0");
      const chunkIndex = frame.chunkIndex ?? 0;
      const totalChunks = frame.totalChunks ?? 1;
      const payload = frame.payload ?? EMPTY;
      const numericChunkId = BigInt(chunkId);

      if (numericChunkId < -(1n << 63n) || numericChunkId > (1n << 63n) - 1n) {
        throw new Error("chunkId outside int64 range");
      }
      if (totalChunks < 1 || totalChunks > MAX_CHUNKS) {
        throw new Error(`invalid totalChunks: ${totalChunks}`);
      }
      if (chunkIndex < 0 || chunkIndex >= totalChunks) {
        throw new Error(`chunkIndex ${chunkIndex} out of range`);
      }
      if (payload.length > MAX_CHUNK_PAYLOAD) {
        throw new Error("payload too large for noise frame");
      }

      if (!this.#assemblies.has(chunkId)) {
        if (this.#assemblies.size >= MAX_ASSEMBLIES) {
          throw new Error("too many pending noise frame assemblies");
        }
        this.#assemblies.set(chunkId, {
          chunks: new Map(),
          total: totalChunks,
          totalBytes: 0,
        });
      }

      const assembly = this.#assemblies.get(chunkId);
      if (assembly.total !== totalChunks) {
        this.#assemblies.delete(chunkId);
        throw new Error("inconsistent totalChunks for chunkId");
      }
      if (assembly.chunks.has(chunkIndex)) {
        this.#assemblies.delete(chunkId);
        throw new Error(`duplicate chunkIndex ${chunkIndex}`);
      }

      assembly.totalBytes += payload.length;
      if (assembly.totalBytes > MAX_ASSEMBLY_BYTES) {
        this.#assemblies.delete(chunkId);
        throw new Error("assembly exceeded byte budget");
      }

      assembly.chunks.set(chunkIndex, payload);
      if (assembly.chunks.size < assembly.total) return null;
      this.#assemblies.delete(chunkId);

      if (assembly.total === 1) return assembly.chunks.get(0);
      const parts = [];
      for (let index = 0; index < assembly.total; index += 1) {
        const part = assembly.chunks.get(index);
        if (!part) throw new Error(`missing chunk ${index}/${assembly.total}`);
        parts.push(part);
      }
      return concat(...parts);
    } catch (error) {
      this.#poisoned = true;
      throw error;
    }
  }
}

function splitServiceRequest(bytes) {
  const random = webcrypto.getRandomValues(new Uint32Array(2));
  const unsigned = BigInt(random[0]) | (BigInt(random[1]) << 32n);
  const chunkId = BigInt.asIntN(64, unsigned);
  const totalChunks = Math.max(1, Math.ceil(bytes.length / MAX_CHUNK_PAYLOAD));
  if (totalChunks > MAX_CHUNKS) {
    throw new Error("payload too large for noise framing");
  }
  if (bytes.length === 0) {
    return [encodeTransportFrame(chunkId, 0, 1, EMPTY)];
  }

  const frames = [];
  for (let index = 0; index < totalChunks; index += 1) {
    const start = index * MAX_CHUNK_PAYLOAD;
    frames.push(encodeTransportFrame(
      chunkId,
      index,
      totalChunks,
      bytes.subarray(start, Math.min(start + MAX_CHUNK_PAYLOAD, bytes.length)),
    ));
  }
  return frames;
}

class NoiseTransport {
  #writeCipher;
  #readCipher;
  #assembler = new FrameAssembler();
  #streamId = 1;
  #dead = false;
  #acceptRequests;

  constructor(writeCipher, readCipher, { acceptRequests = false } = {}) {
    this.#writeCipher = writeCipher;
    this.#readCipher = readCipher;
    this.#acceptRequests = acceptRequests;
  }

  async encryptHttpRequest(request) {
    const streamId = this.#streamId++;
    const frame = {
      streamId,
      request: {
        verb: request.httpMethod,
        path: request.path,
        headers: request.headers ?? [],
        body: request.body ?? EMPTY,
        endBody: true,
      },
    };
    const frames = await this.encryptServiceFrame(request.service ?? "daemon", frame);
    return { streamId, frames };
  }

  async encryptServiceFrame(service, frame) {
    this.#assertHealthy();
    try {
      if (!Object.hasOwn(SERVICES, service)) throw new Error(`unknown Noise service: ${service}`);
      const serviceFrameBytes = encode(ServiceFrame, frame);
      const envelopeBytes = this.#acceptRequests
        ? encode(ServiceResponse, { payload: serviceFrameBytes })
        : encode(ServiceRequest, {
            service: SERVICES[service],
            payload: serviceFrameBytes,
          });
      const chunks = splitServiceRequest(envelopeBytes);
      const encrypted = [];
      for (const chunk of chunks) {
        encrypted.push(await this.#writeCipher.encryptWithAd(EMPTY, chunk));
      }
      return encrypted;
    } catch (error) {
      this.#dead = true;
      throw error;
    }
  }

  async decryptFrame(encrypted) {
    this.#assertHealthy();
    try {
      const framed = await this.#readCipher.decryptWithAd(EMPTY, encrypted);
      const assembled = this.#assembler.decode(framed);
      if (assembled === null) return null;

      const envelope = decode(this.#acceptRequests ? ServiceRequest : ServiceResponse, assembled);
      if (envelope.payload.length === 0) {
        throw new Error("empty Noise service envelope payload");
      }
      const frame = decode(ServiceFrame, envelope.payload);
      const kind = typeof frame.kind === "string" ? frame.kind : frame.kind?.case;
      const streamId = String(frame.streamId);

      if (kind === "response") {
        return { case: "response", streamId, response: frame.response };
      }
      if (kind === "bodyChunk") {
        return {
          case: "bodyChunk",
          streamId,
          data: frame.bodyChunk.data,
          endBody: frame.bodyChunk.endBody,
        };
      }
      if (kind === "reset") {
        return { case: "reset", streamId, reset: frame.reset };
      }
      if (kind === "request" && this.#acceptRequests) {
        return { case: "request", streamId, request: frame.request };
      }
      if (kind === "request") {
        throw new Error("NoiseTransport: unexpected request frame from server");
      }
      return null;
    } catch (error) {
      this.#dead = true;
      throw error;
    }
  }

  #assertHealthy() {
    if (this.#dead) throw new Error("NoiseTransport: dead after prior failure");
  }
}

function decodeVmChallenge(bytes) {
  // A standard VM may return opaque attestation metadata. The owner-RV
  // challenge has a strict protobuf shape; only that shape requires recovery
  // credentials and a proof-bearing third handshake message.
  try {
    const reader = protobuf.Reader.create(bytes);
    let attestation;
    let state;
    let vmNonce;
    let vmProof;
    let chipBinding;

    while (reader.pos < reader.len) {
      const tag = reader.uint32();
      const field = tag >>> 3;
      const wireType = tag & 7;
      switch (field) {
        case 1:
          if (wireType !== 2 || attestation !== undefined) return null;
          attestation = new Uint8Array(reader.bytes());
          break;
        case 2:
          if (wireType !== 0 || state !== undefined) return null;
          state = reader.int32();
          break;
        case 3:
          if (wireType !== 2 || vmNonce !== undefined) return null;
          vmNonce = new Uint8Array(reader.bytes());
          break;
        case 4:
          if (wireType !== 2 || vmProof !== undefined) return null;
          vmProof = new Uint8Array(reader.bytes());
          break;
        case 5:
          if (wireType !== 2 || chipBinding !== undefined) return null;
          chipBinding = new Uint8Array(reader.bytes());
          break;
        default:
          if (field === 0) return null;
          reader.skipType(wireType);
      }
    }

    if (attestation === undefined || vmNonce?.length !== 32) return null;
    const common = {
      attestation,
      vmNonce,
      ...(chipBinding === undefined ? {} : { chipBinding }),
    };
    if (state === 1) {
      if (vmProof !== undefined) return null;
      return { state: "unprovisioned", ...common };
    }
    if (state === 2) {
      if (vmProof?.length !== 32) return null;
      return { state: "provisioned", vmProof, ...common };
    }
    return null;
  } catch {
    return null;
  }
}

module.exports = {
  MAX_CHUNK_PAYLOAD,
  NoiseTransport,
  ServiceFrame,
  ServiceResponse,
  ServiceType,
  concat,
  decode,
  decodeVmChallenge,
  encode,
  splitServiceRequest,
  wipe,
};
