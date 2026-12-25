"""Attachment blobs for muse-link chats.

Files a user sends to a Muse (and files the agent sends back) are stored
under the plugin data dir as ``attachments/<sid>/<aid>.bin`` plus a
``<aid>.json`` metadata sidecar. The aid is a UUID: for user uploads it is
the upload token itself, so the receipt the client holds is the id the
daemon later pulls by; for agent uploads the daemon picks it.

Limits are sized for the agent scenario, not for file sharing: a prompt
attachment is something the agent reads or looks at (a screenshot, a log,
a document), so 32 MiB per file and 8 files per message cover that with
room to spare while keeping one message from becoming an unbounded blob
transfer over the link. Uploads arrive in chunks of at most 4 MiB so a
phone on a flaky connection can resume instead of restarting, and an
unfinished upload is forgotten after 900 s (the same expiry the dsh
plugin uses), which is long enough to retry and short enough that
abandoned partials do not pile up.
"""

import asyncio
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
from tempfile import TemporaryFile
import time
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastapi.responses import JSONResponse

ATTACHMENT_MAX_BYTES = 32 * 1024 * 1024
ATTACHMENT_MAX_PER_MESSAGE = 8
ATTACHMENT_CHUNK_MAX_BYTES = 4 * 1024 * 1024
ATTACHMENT_UPLOAD_EXPIRY_SECONDS = 900

_SID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_META_KEYS = ("id", "name", "mime", "size", "sha256")


def valid_name(name):
    """A display filename only: no path separators or control characters."""
    return bool(name) and len(name.encode()) <= 255 \
        and name not in (".", "..") \
        and all(c not in "/\\" and ord(c) >= 32 and ord(c) != 127
                for c in name)


def parse_aid(value):
    """The canonical UUID string for an attachment id, or None.

    Only the canonical lowercase form the server itself issues is
    accepted, so an id can never smuggle a path segment into the store.
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError, TypeError):
        return None
    return value if str(parsed) == value else None


def mime_for(name):
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def public_meta(meta):
    """The wire shape of an attachment: history, frames and done all use it."""
    return {key: meta[key] for key in _META_KEYS}


def clean_attachment_metas(raw):
    """Well-formed public metas from persisted state, dropping the rest."""
    cleaned = []
    if not isinstance(raw, list):
        return cleaned
    for item in raw[:ATTACHMENT_MAX_PER_MESSAGE]:
        if not isinstance(item, dict):
            continue
        aid = parse_aid(item.get("id"))
        size = item.get("size")
        if aid is None or not valid_name(item.get("name") or "") \
                or not isinstance(item.get("mime"), str) \
                or not item["mime"] or len(item["mime"]) > 255 \
                or not isinstance(size, int) or isinstance(size, bool) \
                or not 0 <= size <= ATTACHMENT_MAX_BYTES \
                or not isinstance(item.get("sha256"), str) \
                or not _SHA256.fullmatch(item["sha256"]):
            continue
        cleaned.append({"id": aid, "name": item["name"],
                        "mime": item["mime"], "size": size,
                        "sha256": item["sha256"]})
    return cleaned


def validate_upload(name, total, offset):
    """The shared upload-parameter checks (422 name, 413 size range)."""
    if not valid_name(name or ""):
        raise HTTPException(422, "无效的附件名")
    if not 0 <= offset <= total <= ATTACHMENT_MAX_BYTES:
        raise HTTPException(413, "附件大小超出范围")


class AttachmentStore:
    """Blobs + metadata sidecars under ``<data_dir>/attachments/<sid>/``."""

    def __init__(self, data_dir):
        self.root = Path(data_dir) / "attachments"

    def _paths(self, sid, aid):
        if not isinstance(sid, str) or not _SID.fullmatch(sid) \
                or parse_aid(aid) is None:
            return None
        directory = self.root / sid
        return directory / (aid + ".bin"), directory / (aid + ".json")

    def blob_path(self, sid, aid):
        paths = self._paths(sid, aid)
        return paths[0] if paths else None

    def load(self, sid, aid):
        """Stored metadata for (sid, aid), or None if absent or corrupt.

        The blob must exist too: a sidecar alone is not a usable
        attachment, so receipts and done frames validate against this.
        """
        paths = self._paths(sid, aid)
        if paths is None:
            return None
        blob, sidecar = paths
        try:
            raw = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or raw.get("id") != aid \
                or not blob.is_file():
            return None
        cleaned = clean_attachment_metas([raw])
        if not cleaned:
            return None
        meta = cleaned[0]
        created = raw.get("created")
        meta["created"] = float(created) \
            if isinstance(created, (int, float)) \
            and not isinstance(created, bool) else 0.0
        return meta

    def save_file(self, sid, aid, name, handle):
        """Store a spooled upload; returns the full metadata dict.

        Runs in a worker thread. The blob lands before the sidecar, so a
        visible sidecar always implies a complete blob. Re-saving the
        same (sid, aid) replaces both (a daemon retrying its upload).
        """
        paths = self._paths(sid, aid)
        if paths is None:
            raise HTTPException(422, "无效的附件")
        blob, sidecar = paths
        blob.parent.mkdir(parents=True, exist_ok=True)
        temporary = blob.with_name(aid + ".bin.tmp-" + uuid4().hex)
        digest = hashlib.sha256()
        size = 0
        try:
            handle.seek(0)
            with open(temporary, "wb") as out:
                while True:
                    part = handle.read(1024 * 1024)
                    if not part:
                        break
                    size += len(part)
                    if size > ATTACHMENT_MAX_BYTES:
                        raise HTTPException(413, "附件大小超出范围")
                    digest.update(part)
                    out.write(part)
                out.flush()
                os.fsync(out.fileno())
            temporary.chmod(0o600)
            os.replace(temporary, blob)
        finally:
            temporary.unlink(missing_ok=True)
        meta = {"id": aid, "name": name, "mime": mime_for(name),
                "size": size, "sha256": digest.hexdigest(),
                "created": time.time()}
        temporary = sidecar.with_name(aid + ".json.tmp-" + uuid4().hex)
        try:
            with open(temporary, "w", encoding="utf-8") as out:
                json.dump(meta, out, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
            temporary.chmod(0o600)
            os.replace(temporary, sidecar)
        finally:
            temporary.unlink(missing_ok=True)
        return meta


class _Upload:
    def __init__(self, name, total):
        self.name = name
        self.total = total
        self.file = TemporaryFile()
        self.offset = 0
        self.receipt = None
        self.lock = asyncio.Lock()
        self.expiry = None


class AttachmentUploads:
    """Bounded, resumable chunked uploads, keyed by (sid, token).

    The chunk semantics mirror the dsh plugin's uploads (409 with the
    expected offset on a gap, an idempotent receipt once complete, a
    900 s expiry for unfinished entries); only the limits differ, so
    this is a separate implementation rather than an import.
    """

    def __init__(self):
        self.entries = {}

    def forget(self, key):
        entry = self.entries.pop(key, None)
        if entry is not None:
            entry.file.close()

    async def chunk(self, key, name, total, offset, request, finish):
        validate_upload(name, total, offset)
        entry = self.entries.get(key)
        if entry is None:
            if offset:
                return self.conflict(0)
            if len(self.entries) >= 512 or sum(
                    not e.receipt for e in self.entries.values()) >= 16:
                raise HTTPException(429, "未完成的上传过多，请稍后重试")
            entry = self.entries[key] = _Upload(name, total)
        if (entry.name, entry.total) != (name, total):
            raise HTTPException(422, "附件信息不一致")
        if entry.lock.locked():
            raise HTTPException(503, "该附件仍在上传")
        async with entry.lock:
            if entry.expiry:
                entry.expiry.cancel()
            try:
                if entry.receipt:
                    return entry.receipt
                if offset != entry.offset and entry.offset != total:
                    return self.conflict(entry.offset)
                if entry.offset < total:
                    data = bytearray()
                    async for part in request.stream():
                        if len(data) + len(part) > min(
                                ATTACHMENT_CHUNK_MAX_BYTES, total - offset):
                            raise HTTPException(413, "上传块过大")
                        data.extend(part)
                    if not data:
                        raise HTTPException(422, "缺少文件数据")
                    await asyncio.to_thread(entry.file.seek, offset)
                    await asyncio.to_thread(entry.file.write, data)
                    entry.offset += len(data)
                if entry.offset < total:
                    return {"offset": entry.offset}
                entry.receipt = await finish(entry.file)
                entry.file.close()
                return entry.receipt
            finally:
                entry.expiry = asyncio.get_running_loop().call_later(
                    ATTACHMENT_UPLOAD_EXPIRY_SECONDS, self.forget, key)

    @staticmethod
    def conflict(offset):
        return JSONResponse({"offset": offset}, status_code=409,
                            headers={"X-Upload-Offset": str(offset)})
