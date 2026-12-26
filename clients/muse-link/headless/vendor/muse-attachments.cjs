"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { randomUUID } = require("node:crypto");

const CHUNK_SIZE = 524288;
const FILE_REF_THRESHOLD = 0xa00000;
const VIDEO_FILE_REF_THRESHOLD_WITHOUT_CAPABILITY = 0x3c00000;
const MAX_DOCUMENT_BYTES = 0x1900000;
const MAX_VIDEO_BYTES = 0x6400000;
const IMAGE_INLINE_BUDGET = 0x800000;
const MAX_INLINE_MESSAGE_BYTES = 0xffd100;

const MIME_BY_EXTENSION = Object.freeze({
  ".avif": "image/avif",
  ".csv": "text/csv",
  ".doc": "application/msword",
  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  ".gif": "image/gif",
  ".heic": "image/heic",
  ".heif": "image/heif",
  ".html": "text/html",
  ".jpeg": "image/jpeg",
  ".jpg": "image/jpeg",
  ".json": "application/json",
  ".md": "text/markdown",
  ".mp3": "audio/mpeg",
  ".mp4": "video/mp4",
  ".pdf": "application/pdf",
  ".png": "image/png",
  ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  ".txt": "text/plain",
  ".wav": "audio/wav",
  ".webm": "video/webm",
  ".webp": "image/webp",
  ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  ".xml": "application/xml",
  ".zip": "application/zip",
});

let uploadSequence = 0;

function attachmentError(code, message, extra = {}) {
  const error = new Error(message);
  error.code = code;
  Object.assign(error, extra);
  return error;
}

function assertObject(value, name) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new TypeError(`${name} must be an object`);
  }
}

function assertNonEmptyString(value, name) {
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new TypeError(`${name} must be a non-empty string`);
  }
}

function inferMimeType(filename, kind) {
  const mimeType = MIME_BY_EXTENSION[path.extname(filename).toLowerCase()];
  if (mimeType) return mimeType;
  return kind === "image" ? "image/*" : "application/octet-stream";
}

function categoryFor(mimeType, kind) {
  if (kind === "image" || mimeType.startsWith("image/")) return "image";
  if (mimeType.startsWith("video/")) return "video";
  return "file";
}

function createUploadPath(filename, options = {}) {
  assertNonEmptyString(filename, "filename");
  const dot = filename.lastIndexOf(".");
  const stem = dot > 0 ? filename.slice(0, dot) : filename;
  const extension = dot > 0 ? filename.slice(dot) : "";
  const cleaned = stem.replace(/[^a-zA-Z0-9._-]/g, "_")
    + extension.replace(/[^a-zA-Z0-9.]/g, "_");
  const finalDot = cleaned.lastIndexOf(".");
  const finalStem = finalDot > 0 ? cleaned.slice(0, finalDot) : cleaned;
  const finalExtension = finalDot > 0 ? cleaned.slice(finalDot) : "";
  const sequence = options.sequence ?? uploadSequence++;
  const randomSuffix = options.randomSuffix ?? Math.random().toString(36).slice(2, 6);
  if (!Number.isSafeInteger(sequence) || sequence < 0 || !/^[a-z0-9]{4}$/.test(randomSuffix)) {
    throw new TypeError("Upload path sequence or random suffix is invalid");
  }
  return `workspace/user/files/${finalStem}_${sequence}_${randomSuffix}${finalExtension}`;
}

function normalizeRemotePath(value, { allowLeadingSlash = true } = {}) {
  assertNonEmptyString(value, "remotePath");
  if (value.includes("\0") || value.includes("\\") || value.includes("?") || value.includes("#")) {
    throw attachmentError("MUSE_ATTACHMENT_PATH_INVALID", "Remote attachment path is invalid");
  }
  const normalized = value.startsWith("/") ? value.slice(1) : value;
  if ((!allowLeadingSlash && normalized !== value)
    || !normalized.startsWith("workspace/")
    || normalized.split("/").some((part) => !part || part === "." || part === "..")) {
    throw attachmentError("MUSE_ATTACHMENT_PATH_INVALID", "Remote attachment path must be a normalized workspace path");
  }
  return normalized;
}

function estimateInlineMessageBytes(text, items) {
  const normalizedText = typeof text === "string" ? text : "";
  return items.reduce((total, item) => {
    const contentBytes = item.type === "file_ref"
      ? 0
      : Math.floor(3 * item.data_base64.length / 4);
    return total + contentBytes + 3 * item.filename.length;
  }, 3 * normalizedText.length + 65536);
}

function isNotFoundError(error) {
  return error?.httpStatus === 404
    || error?.kind === "not_found"
    || error?.gatewayCode === "not_found"
    || /not[ _-]?found/i.test(String(error?.message ?? ""));
}

async function sendFsRequest(gateway, method, params, requestOptions, signal) {
  const options = { ...requestOptions };
  if (signal === false) delete options.signal;
  else if (signal) options.signal = signal;
  return gateway.sendRequest(method, params, options);
}

/** Upload exactly once. No fs.write/fs.rename call is automatically replayed. */
async function uploadFile(options) {
  assertObject(options, "options");
  const {
    gateway,
    remotePath,
    size,
    readChunk,
    requestOptions,
    signal,
    onProgress,
    createTemporaryId = randomUUID,
    stageBeforePublish = true,
  } = options;
  if (typeof gateway?.sendRequest !== "function") {
    throw new TypeError("gateway.sendRequest must be a function");
  }
  if (!Number.isSafeInteger(size) || size < 0) {
    throw new TypeError("size must be a non-negative safe integer");
  }
  if (typeof readChunk !== "function") throw new TypeError("readChunk must be a function");
  if (typeof createTemporaryId !== "function") throw new TypeError("createTemporaryId must be a function");
  if (onProgress !== undefined && typeof onProgress !== "function") {
    throw new TypeError("onProgress must be a function");
  }

  const normalizedPath = normalizeRemotePath(remotePath);
  const finalPath = normalizedPath;
  const chunkCount = Math.ceil(size / CHUNK_SIZE);
  const staged = stageBeforePublish === true && chunkCount > 1;
  const parent = finalPath.slice(0, finalPath.lastIndexOf("/") + 1);
  const temporaryPath = staged ? `${parent}.upload-${createTemporaryId()}.part` : finalPath;
  const targetPath = staged ? temporaryPath : finalPath;
  const write = (method, params, allowSignal = true) => sendFsRequest(
    gateway, method, params, requestOptions, allowSignal ? signal : false,
  );

  try {
    if (chunkCount === 0) {
      await write("fs.write", {
        path: targetPath,
        data_base64: "",
        overwrite: true,
        append: false,
        create_parent: true,
      });
      onProgress?.({ loadedBytes: 0, totalBytes: 0, percent: 100 });
    }

    for (let index = 0; index < chunkCount; index += 1) {
      signal?.throwIfAborted();
      const offset = index * CHUNK_SIZE;
      const length = Math.min(CHUNK_SIZE, size - offset);
      const chunk = await readChunk(offset, length);
      if (!ArrayBuffer.isView(chunk) || chunk.byteLength !== length) {
        throw attachmentError("MUSE_ATTACHMENT_READ_CHANGED", "Local attachment changed or ended during upload", {
          offset, expectedBytes: length, actualBytes: chunk?.byteLength ?? null,
        });
      }
      const dataBase64 = Buffer.from(chunk.buffer, chunk.byteOffset, chunk.byteLength).toString("base64");
      await write("fs.write", {
        path: targetPath,
        data_base64: dataBase64,
        overwrite: index === 0,
        append: index !== 0,
        create_parent: index === 0,
      });
      const loadedBytes = offset + length;
      onProgress?.({
        loadedBytes,
        totalBytes: size,
        percent: Math.round(loadedBytes / size * 100),
      });
    }

    if (staged) {
      const temporaryStat = await write("fs.stat", { path: temporaryPath });
      if (temporaryStat?.kind !== "file" || temporaryStat?.size !== size) {
        throw attachmentError("MUSE_UPLOAD_SIZE_MISMATCH", "Uploaded temporary file failed size validation", {
          expectedBytes: size,
          actualBytes: temporaryStat?.size ?? null,
        });
      }

      try {
        await write("fs.rename", {
          source: temporaryPath,
          destination: finalPath,
          create_parent: true,
          overwrite: true,
        });
      } catch (renameError) {
        try {
          let temporaryStillExists = true;
          try {
            await write("fs.stat", { path: temporaryPath });
          } catch (statError) {
            if (!isNotFoundError(statError)) throw statError;
            temporaryStillExists = false;
          }
          const finalStat = await write("fs.stat", { path: finalPath });
          if (!temporaryStillExists && finalStat?.kind === "file" && finalStat?.size === size) {
            return {
              path: normalizedPath,
              size,
              chunks: chunkCount,
              staged: true,
              publishConfirmation: "fs.stat",
            };
          }
        } catch {
          // The original rename error remains authoritative. Never replay it.
        }
        throw renameError;
      }
    }

    return {
      path: normalizedPath,
      size,
      chunks: chunkCount,
      staged,
      publishConfirmation: staged ? "fs.rename" : "fs.write",
    };
  } catch (error) {
    if (staged) {
      try {
        await write("fs.delete", { path: temporaryPath, recursive: false }, false);
      } catch {}
    }
    throw error;
  }
}

async function cleanupUploadedPaths(gateway, uploadedPaths, requestOptions) {
  const errors = [];
  for (const uploadedPath of uploadedPaths) {
    try {
      await sendFsRequest(gateway, "fs.delete", {
        path: normalizeRemotePath(uploadedPath),
        recursive: false,
      }, requestOptions);
    } catch (error) {
      errors.push(error);
    }
  }
  return errors;
}

async function preflightAttachment(descriptor, index, options) {
  assertObject(descriptor, `attachments[${index}]`);
  const filename = descriptor.filename
    ?? (descriptor.filePath ? path.basename(descriptor.filePath) : null)
    ?? (descriptor.existingFilePath ? path.basename(descriptor.existingFilePath) : null);
  assertNonEmptyString(filename, `attachments[${index}].filename`);

  if (descriptor.existingFilePath !== undefined) {
    if (descriptor.filePath !== undefined || descriptor.requiresFileRef === false) {
      throw attachmentError("MUSE_ATTACHMENT_INVALID", "existingFilePath cannot be combined with filePath or requiresFileRef=false");
    }
    const existingPath = normalizeRemotePath(descriptor.existingFilePath, { allowLeadingSlash: false });
    const mimeType = descriptor.mimeType ?? "application/octet-stream";
    return {
      filename,
      mimeType,
      category: "file",
      size: 0,
      existingPath,
      useFileRef: true,
      item: { type: "file_ref", mime_type: mimeType, path: existingPath, filename },
    };
  }

  assertNonEmptyString(descriptor.filePath, `attachments[${index}].filePath`);
  const kind = descriptor.kind ?? "file";
  if (!["file", "image"].includes(kind)) {
    throw new TypeError(`attachments[${index}].kind must be file or image`);
  }
  const mimeType = descriptor.mimeType ?? inferMimeType(filename, kind);
  assertNonEmptyString(mimeType, `attachments[${index}].mimeType`);
  if (kind === "image" && mimeType === "image/*") {
    throw attachmentError("MUSE_ATTACHMENT_MIME_UNKNOWN", `Cannot infer an image MIME type: ${filename}`);
  }
  const category = categoryFor(mimeType, kind);
  const filePath = path.resolve(descriptor.filePath);
  const stat = await fs.promises.stat(filePath);
  if (!stat.isFile()) {
    throw attachmentError("MUSE_ATTACHMENT_NOT_FILE", `Attachment is not a regular file: ${filename}`);
  }
  if (!Number.isSafeInteger(stat.size) || stat.size < 0) {
    throw attachmentError("MUSE_ATTACHMENT_SIZE_INVALID", `Attachment size is not supported: ${filename}`);
  }
  if (category === "video" && stat.size > MAX_VIDEO_BYTES) {
    throw attachmentError("MUSE_ATTACHMENT_TOO_LARGE", `Video exceeds the 100 MiB frontend limit: ${filename}`, {
      size: stat.size, limit: MAX_VIDEO_BYTES,
    });
  }
  if (category === "file" && stat.size > MAX_DOCUMENT_BYTES) {
    throw attachmentError("MUSE_ATTACHMENT_TOO_LARGE", `File exceeds the 25 MiB frontend limit: ${filename}`, {
      size: stat.size, limit: MAX_DOCUMENT_BYTES,
    });
  }

  const threshold = category === "video" && options.supportsVideoFileRefs === false
    ? VIDEO_FILE_REF_THRESHOLD_WITHOUT_CAPABILITY
    : FILE_REF_THRESHOLD;
  const imageBudgetExceeded = category === "image"
    && options.inlineImageBytes + stat.size > IMAGE_INLINE_BUDGET;
  const useFileRef = descriptor.requiresFileRef === true
    || options.forceFileRef === true
    || imageBudgetExceeded
    || (category !== "image" && stat.size >= threshold);
  if (!useFileRef && ["image/heic", "image/heif", "image/avif"].includes(mimeType)) {
    throw attachmentError(
      "MUSE_IMAGE_CONVERSION_REQUIRED",
      `${filename} requires browser image conversion; use requiresFileRef or --file-ref`,
    );
  }

  return {
    filePath,
    sourceStat: stat,
    filename,
    mimeType,
    category,
    size: stat.size,
    useFileRef,
    uploadPath: useFileRef ? options.createPath(filename) : null,
  };
}

async function prepareNodeAttachments(options) {
  assertObject(options, "options");
  const {
    attachments,
    gateway,
    text = "",
    requestOptions,
    forceFileRef = false,
    supportsVideoFileRefs = true,
    onProgress,
    createPath = createUploadPath,
  } = options;
  if (!Array.isArray(attachments)) throw new TypeError("attachments must be an array");
  if (typeof gateway?.sendRequest !== "function" && attachments.length > 0) {
    throw new TypeError("gateway.sendRequest must be a function");
  }
  if (typeof createPath !== "function") throw new TypeError("createPath must be a function");
  if (typeof text !== "string" && text !== null && text !== undefined) {
    throw new TypeError("text must be a string");
  }

  const preflightItems = [];
  let inlineImageBytes = 0;
  for (let index = 0; index < attachments.length; index += 1) {
    const pending = await preflightAttachment(attachments[index], index, {
      forceFileRef,
      supportsVideoFileRefs,
      inlineImageBytes,
      createPath,
    });
    preflightItems.push(pending);
    if (!pending.useFileRef && pending.category === "image") inlineImageBytes += pending.size;
  }

  const estimatedInlineBytes = 3 * (text ?? "").length + 65536 + preflightItems.reduce(
    (sum, item) => sum + (item.useFileRef ? 0 : item.size) + 3 * item.filename.length,
    0,
  );
  if (estimatedInlineBytes > MAX_INLINE_MESSAGE_BYTES) {
    throw attachmentError(
      "MUSE_INLINE_TOO_LARGE",
      "Inline attachments do not fit one encrypted request; use requiresFileRef or --file-ref",
      { estimatedInlineBytes, limit: MAX_INLINE_MESSAGE_BYTES },
    );
  }

  const uploadedPaths = [];
  const items = [];
  const summaries = [];
  let cleaned = false;
  const cleanup = async () => {
    if (cleaned) return [];
    cleaned = true;
    return cleanupUploadedPaths(gateway, uploadedPaths, requestOptions);
  };

  try {
    for (let index = 0; index < preflightItems.length; index += 1) {
      const pending = preflightItems[index];
      const signal = requestOptions?.signal;
      if (pending.existingPath) {
        items.push(pending.item);
        summaries.push({
          filename: pending.filename,
          mimeType: pending.mimeType,
          mode: "existing_file_ref",
          path: pending.existingPath,
        });
        continue;
      }

      const handle = await fs.promises.open(pending.filePath, "r");
      try {
        const currentStat = await handle.stat();
        if (!currentStat.isFile() || currentStat.size !== pending.size
          || currentStat.mtimeMs !== pending.sourceStat.mtimeMs) {
          throw attachmentError("MUSE_ATTACHMENT_READ_CHANGED", `Attachment changed after preflight: ${pending.filename}`);
        }

        if (pending.useFileRef) {
          const uploaded = await uploadFile({
            gateway,
            remotePath: `/${pending.uploadPath}`,
            size: pending.size,
            readChunk: async (offset, length) => {
              const buffer = Buffer.allocUnsafe(length);
              const { bytesRead } = await handle.read(buffer, 0, length, offset);
              return buffer.subarray(0, bytesRead);
            },
            requestOptions,
            signal,
            ...(onProgress ? { onProgress: (progress) => onProgress({ index, ...progress }) } : {}),
          });
          uploadedPaths.push(uploaded.path);
          items.push({
            type: "file_ref",
            mime_type: pending.mimeType,
            path: uploaded.path,
            filename: pending.filename,
          });
          summaries.push({
            filename: pending.filename,
            mimeType: pending.mimeType,
            size: pending.size,
            mode: "file_ref",
            path: uploaded.path,
            chunks: uploaded.chunks,
            publishConfirmation: uploaded.publishConfirmation,
          });
        } else {
          const data = await handle.readFile();
          if (data.length !== pending.size) {
            throw attachmentError("MUSE_ATTACHMENT_READ_CHANGED", `Attachment changed while reading: ${pending.filename}`);
          }
          items.push({
            type: pending.category === "image" ? "image" : "file",
            mime_type: pending.mimeType,
            data_base64: data.toString("base64"),
            filename: pending.filename,
          });
          summaries.push({
            filename: pending.filename,
            mimeType: pending.mimeType,
            size: pending.size,
            mode: "inline",
          });
        }
      } finally {
        await handle.close();
      }
    }
  } catch (error) {
    // chat.stream has not started, so completed unique uploads are safe to clean.
    await cleanup();
    error.uploadedPaths = [...uploadedPaths];
    throw error;
  }

  const actualInlineBytes = estimateInlineMessageBytes(text ?? "", items);
  if (actualInlineBytes > MAX_INLINE_MESSAGE_BYTES) {
    await cleanup();
    throw attachmentError("MUSE_INLINE_TOO_LARGE", "Serialized attachments exceed the inline request budget", {
      estimatedInlineBytes: actualInlineBytes,
      limit: MAX_INLINE_MESSAGE_BYTES,
    });
  }

  return {
    items,
    summaries,
    uploadedPaths: [...uploadedPaths],
    estimatedInlineBytes: actualInlineBytes,
    cleanup,
  };
}

module.exports = {
  CHUNK_SIZE,
  FILE_REF_THRESHOLD,
  IMAGE_INLINE_BUDGET,
  MAX_DOCUMENT_BYTES,
  MAX_INLINE_MESSAGE_BYTES,
  MAX_VIDEO_BYTES,
  VIDEO_FILE_REF_THRESHOLD_WITHOUT_CAPABILITY,
  cleanupUploadedPaths,
  createUploadPath,
  estimateInlineMessageBytes,
  inferMimeType,
  normalizeRemotePath,
  prepareNodeAttachments,
  uploadFile,
};
