"use strict";

const { webcrypto } = require("node:crypto");

const PROTOCOL_NAME = "Noise_XX_25519_AESGCM_SHA256";
const EMPTY = new Uint8Array(0);

function concat(...arrays) {
  const length = arrays.reduce((total, value) => total + value.length, 0);
  const output = new Uint8Array(length);
  let offset = 0;
  for (const value of arrays) {
    output.set(value, offset);
    offset += value.length;
  }
  return output;
}

function wipe(value) {
  value?.fill?.(0);
}

async function hmac(key, data) {
  const imported = await webcrypto.subtle.importKey(
    "raw",
    key,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  return new Uint8Array(await webcrypto.subtle.sign("HMAC", imported, data));
}

async function hkdf2(chainingKey, inputKeyMaterial) {
  const temporary = await hmac(chainingKey, inputKeyMaterial);
  const first = await hmac(temporary, new Uint8Array([1]));
  const second = await hmac(temporary, concat(first, new Uint8Array([2])));
  wipe(temporary);
  return [first, second];
}

function nonce(counter) {
  const output = new Uint8Array(12);
  const view = new DataView(output.buffer);
  view.setUint32(4, Math.floor(counter / 0x100000000), false);
  view.setUint32(8, counter >>> 0, false);
  return output;
}

class CipherState {
  #encryptKey = null;
  #decryptKey = null;
  #hasKey = false;
  #counter = 0;
  #poisoned = false;
  #queue = Promise.resolve();

  async initializeKey(key) {
    this.#assertHealthy();
    const material = new Uint8Array(key);
    const [encryptKey, decryptKey] = await Promise.all([
      webcrypto.subtle.importKey("raw", material, "AES-GCM", false, ["encrypt"]),
      webcrypto.subtle.importKey("raw", material, "AES-GCM", false, ["decrypt"]),
    ]);
    this.#encryptKey = encryptKey;
    this.#decryptKey = decryptKey;
    this.#hasKey = true;
    this.#counter = 0;
    wipe(key);
    wipe(material);
  }

  hasKey() {
    return this.#hasKey;
  }

  encryptWithAd(additionalData, plaintext) {
    return this.#serialize(() => this.#crypt(true, additionalData, plaintext));
  }

  decryptWithAd(additionalData, ciphertext) {
    return this.#serialize(() => this.#crypt(false, additionalData, ciphertext));
  }

  #assertHealthy() {
    if (this.#poisoned) {
      throw new Error("CipherState: poisoned after prior failure");
    }
  }

  async #serialize(operation) {
    let release;
    const previous = this.#queue;
    this.#queue = new Promise((resolve) => { release = resolve; });
    await previous;
    try {
      return await operation();
    } finally {
      release();
    }
  }

  async #crypt(encrypt, additionalData, input) {
    this.#assertHealthy();
    if (!this.#hasKey) return new Uint8Array(input);
    if (this.#counter >= Number.MAX_SAFE_INTEGER) {
      this.#poisoned = true;
      throw new Error("CipherState: nonce exhausted");
    }

    const iv = nonce(this.#counter++);
    try {
      const method = encrypt ? "encrypt" : "decrypt";
      const key = encrypt ? this.#encryptKey : this.#decryptKey;
      const output = await webcrypto.subtle[method](
        { name: "AES-GCM", iv, additionalData, tagLength: 128 },
        key,
        input,
      );
      return new Uint8Array(output);
    } catch (error) {
      this.#poisoned = true;
      throw error;
    }
  }
}

class SymmetricState {
  chainingKey = new Uint8Array(32);
  hash = new Uint8Array(32);
  cipher = new CipherState();

  async initialize() {
    const name = new TextEncoder().encode(PROTOCOL_NAME);
    const initial = new Uint8Array(32);
    initial.set(name);
    this.hash = initial;
    this.chainingKey = new Uint8Array(initial);
    await this.mixHash(EMPTY);
  }

  async mixHash(data) {
    this.hash = new Uint8Array(
      await webcrypto.subtle.digest("SHA-256", concat(this.hash, data)),
    );
  }

  async mixKey(inputKeyMaterial) {
    const [nextChainingKey, nextCipherKey] = await hkdf2(
      this.chainingKey,
      inputKeyMaterial,
    );
    wipe(this.chainingKey);
    this.chainingKey = nextChainingKey;
    this.cipher = new CipherState();
    await this.cipher.initializeKey(nextCipherKey);
  }

  async encryptAndHash(plaintext) {
    const ciphertext = await this.cipher.encryptWithAd(this.hash, plaintext);
    await this.mixHash(ciphertext);
    return ciphertext;
  }

  async decryptAndHash(ciphertext) {
    const plaintext = await this.cipher.decryptWithAd(this.hash, ciphertext);
    await this.mixHash(ciphertext);
    return plaintext;
  }

  async split() {
    const [first, second] = await hkdf2(this.chainingKey, EMPTY);
    wipe(this.chainingKey);
    wipe(this.hash);
    const write = new CipherState();
    const read = new CipherState();
    await write.initializeKey(first);
    await read.initializeKey(second);
    return [write, read];
  }

  handshakeHash() {
    return new Uint8Array(this.hash);
  }
}

const LOW_ORDER_KEYS = [
  new Uint8Array(32).fill(0),
  new Uint8Array([1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
  new Uint8Array([224, 235, 122, 124, 59, 65, 184, 174, 22, 86, 227, 250, 241, 159, 196, 106, 218, 9, 141, 235, 156, 50, 177, 253, 134, 98, 5, 22, 95, 73, 184, 0]),
  new Uint8Array([95, 156, 149, 188, 163, 80, 140, 36, 177, 208, 177, 85, 156, 131, 239, 91, 4, 68, 92, 196, 88, 28, 142, 134, 216, 34, 78, 221, 208, 159, 17, 87]),
  new Uint8Array([236, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 127]),
  new Uint8Array([237, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 127]),
  new Uint8Array([238, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 127]),
];

function equal(left, right) {
  if (left.length !== right.length) return false;
  let difference = 0;
  for (let index = 0; index < left.length; index += 1) {
    difference |= left[index] ^ right[index];
  }
  return difference === 0;
}

async function generateX25519KeyPair() {
  const pair = await webcrypto.subtle.generateKey(
    { name: "X25519" },
    false,
    ["deriveBits"],
  );
  const publicKey = new Uint8Array(
    await webcrypto.subtle.exportKey("raw", pair.publicKey),
  );
  return { privateKey: pair.privateKey, publicKey };
}

async function x25519(privateKey, publicKey) {
  if (publicKey.length !== 32) {
    throw new Error("x25519: invalid public key length");
  }
  for (const lowOrder of LOW_ORDER_KEYS) {
    if (equal(publicKey, lowOrder)) {
      throw new Error("x25519: rejected low-order public key");
    }
  }

  const importedPublic = await webcrypto.subtle.importKey(
    "raw",
    publicKey,
    { name: "X25519" },
    false,
    [],
  );
  const shared = new Uint8Array(await webcrypto.subtle.deriveBits(
    { name: "X25519", public: importedPublic },
    privateKey,
    256,
  ));
  if (equal(shared, new Uint8Array(32))) {
    wipe(shared);
    throw new Error("x25519: DH produced all-zeros output");
  }
  return shared;
}

class NoiseXXInitiator {
  #symmetric = new SymmetricState();
  #ephemeral = null;
  #static = null;
  #remoteEphemeral = null;
  #remoteStatic = null;
  #phase = 0;

  async initialize() {
    this.#expect(0, "initialize");
    await this.#symmetric.initialize();
    this.#phase = 1;
  }

  async writeMessage1(payload = EMPTY) {
    this.#expect(1, "writeMessage1");
    try {
      this.#ephemeral = await generateX25519KeyPair();
      await this.#symmetric.mixHash(this.#ephemeral.publicKey);
      const encryptedPayload = await this.#symmetric.encryptAndHash(payload);
      this.#phase = 2;
      return concat(this.#ephemeral.publicKey, encryptedPayload);
    } catch (error) {
      this.destroy();
      throw error;
    }
  }

  async readMessage2(message) {
    this.#expect(2, "readMessage2");
    if (message.length < 96) {
      this.destroy();
      throw new Error("NoiseXX: message 2 too short");
    }

    try {
      let offset = 0;
      this.#remoteEphemeral = new Uint8Array(message.subarray(0, 32));
      await this.#symmetric.mixHash(this.#remoteEphemeral);
      offset += 32;

      let shared = await x25519(
        this.#ephemeral.privateKey,
        this.#remoteEphemeral,
      );
      await this.#symmetric.mixKey(shared);
      wipe(shared);

      this.#remoteStatic = await this.#symmetric.decryptAndHash(
        message.subarray(offset, offset + 48),
      );
      offset += 48;

      shared = await x25519(this.#ephemeral.privateKey, this.#remoteStatic);
      await this.#symmetric.mixKey(shared);
      wipe(shared);

      const payload = await this.#symmetric.decryptAndHash(message.subarray(offset));
      this.#phase = 3;
      return payload;
    } catch (error) {
      this.destroy();
      throw error;
    }
  }

  async writeMessage3(payload = EMPTY) {
    this.#expect(3, "writeMessage3");
    try {
      this.#static = await generateX25519KeyPair();
      const encryptedStatic = await this.#symmetric.encryptAndHash(
        this.#static.publicKey,
      );
      const shared = await x25519(
        this.#static.privateKey,
        this.#remoteEphemeral,
      );
      await this.#symmetric.mixKey(shared);
      wipe(shared);
      const encryptedPayload = await this.#symmetric.encryptAndHash(payload);
      this.#phase = 4;
      return concat(encryptedStatic, encryptedPayload);
    } catch (error) {
      this.destroy();
      throw error;
    }
  }

  async split() {
    this.#expect(4, "split");
    this.#phase = 5;
    return this.#symmetric.split();
  }

  remoteStaticPublicKey() {
    return this.#remoteStatic ? new Uint8Array(this.#remoteStatic) : null;
  }

  handshakeHash() {
    return this.#symmetric.handshakeHash();
  }

  destroy() {
    wipe(this.#ephemeral?.publicKey);
    wipe(this.#static?.publicKey);
    wipe(this.#remoteEphemeral);
    wipe(this.#remoteStatic);
    this.#phase = 6;
  }

  #expect(expected, operation) {
    if (this.#phase === 6) {
      throw new Error(`NoiseXX: ${operation} called on dead handshake`);
    }
    if (this.#phase !== expected) {
      throw new Error(
        `NoiseXX: ${operation} called in wrong phase; expected ${expected}, got ${this.#phase}`,
      );
    }
  }
}

module.exports = {
  EMPTY,
  PROTOCOL_NAME,
  CipherState,
  SymmetricState,
  NoiseXXInitiator,
  concat,
  generateX25519KeyPair,
  hmac,
  hkdf2,
  wipe,
  x25519,
};
