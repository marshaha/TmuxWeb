"""Session file management for muse-link chats (server side).

The files live on the Muse's own machine; this module is only the
server half of the proxy. The browser talks HTTP to
``/api/muse/sessions/{sid}/files*`` and the plugin relays each
operation to the session's daemon as ``file.op`` / ``file.chunk``
frames over the link WebSocket (see plugins/muse/README.md for the
frame contract). Nothing is stored server-side except an upload the
browser is still sending: chunks buffer in a TemporaryFile (the same
resumable semantics as attachment uploads) and, once complete, the
whole file is pushed to the daemon in 256 KiB frame chunks.

Limits mirror the attachment ones: 32 MiB per file either way, browser
upload chunks of at most 4 MiB, an unfinished upload forgotten after
900 s. A directory listing is capped at 2000 entries server-side too,
whatever the daemon sent, so a buggy daemon cannot flood the client.

Path safety is defence in depth: the server rejects absolute paths,
``..`` segments and control characters before a frame is ever sent
(422), and the daemon jails the relative path under the session root
again on its side. Paths are POSIX-style relative paths; "" is the
session root.
"""

import asyncio
from base64 import b64decode
import binascii
import mimetypes
from tempfile import TemporaryFile

from fastapi import HTTPException
from fastapi.responses import JSONResponse

FILE_MAX_BYTES = 32 * 1024 * 1024
FILE_LIST_MAX_ENTRIES = 2000
FILE_FRAME_CHUNK_BYTES = 256 * 1024
FILE_UPLOAD_CHUNK_MAX_BYTES = 4 * 1024 * 1024
FILE_UPLOAD_EXPIRY_SECONDS = 900

# daemon file.result error code -> HTTP status. ``io`` (and any code
# this server does not know) is a daemon-side failure, hence 502.
FILE_ERROR_STATUS = {
    "not_found": 404,
    "forbidden": 403,
    "conflict": 409,
    "too_large": 413,
    "invalid": 422,
    "io": 502,
}

OFFLINE_DETAIL = "Muse 不在线，无法访问文件"
UNSUPPORTED_DETAIL = "该 Muse 未声明文件管理"


def clean_rel_path(value, allow_empty=True):
    """A normalized relative path, or raise 422.

    Rejects absolute paths, ``..`` segments and control characters;
    empty and ``.`` segments collapse, so ``a//./b`` is ``a/b`` and
    ``""`` / ``"."`` are the session root. The daemon re-jails the
    result under the session root (symlinks included); this check only
    keeps obviously bad paths off the wire.
    """
    if not isinstance(value, str):
        raise HTTPException(422, "无效的路径")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise HTTPException(422, "无效的路径")
    if value.startswith("/"):
        raise HTTPException(422, "路径必须是相对路径")
    if len(value) > 4096:
        raise HTTPException(422, "路径过长")
    parts = []
    for segment in value.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            raise HTTPException(422, "路径不能包含 ..")
        parts.append(segment)
    path = "/".join(parts)
    if not path and not allow_empty:
        raise HTTPException(422, "缺少路径")
    return path


def clean_name(value):
    """A single path component (rename target, upload name), or 422."""
    if not isinstance(value, str) or not value \
            or value in (".", "..") or "/" in value \
            or len(value.encode()) > 255 \
            or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise HTTPException(422, "无效的文件名")
    return value


def join_rel(directory, name):
    return directory + "/" + name if directory else name


def split_rel(path):
    """(parent, basename) of a non-empty relative path; parent "" = root."""
    parent, _, name = path.rpartition("/")
    return parent, name


def file_error_exception(error):
    """A daemon ``file.result`` error -> the HTTPException to raise.

    The contract shape is ``{"code": ..., "message": ...}``; a bare
    string (or anything else) is treated as an io failure carrying
    that message, so a daemon that has not learned codes still
    produces a readable error instead of a crash.
    """
    code, message = "io", ""
    if isinstance(error, dict):
        if isinstance(error.get("code"), str):
            code = error["code"]
        if isinstance(error.get("message"), str):
            message = error["message"]
    elif isinstance(error, str):
        message = error
    status = FILE_ERROR_STATUS.get(code, 502)
    return HTTPException(status, message.strip()[:2000]
                         or "Muse 文件操作失败")


def decode_frame_chunk(frame, expected_offset, buffered):
    """Validate one daemon ``file.chunk``; returns the decoded bytes.

    Chunks must arrive in order (offset == bytes so far), carry at
    most 256 KiB of raw data and keep the file within the 32 MiB cap.
    Any violation raises the HTTPException the waiting request should
    settle with; the caller drops the waiter, so the rest of that
    transfer (including its file.result) is ignored as unknown.
    """
    offset, data = frame.get("offset"), frame.get("data")
    if not isinstance(offset, int) or isinstance(offset, bool) \
            or offset != expected_offset or not isinstance(data, str) \
            or len(data) > 4 * ((FILE_FRAME_CHUNK_BYTES + 2) // 3):
        raise HTTPException(502, "Muse 文件数据帧无效")
    try:
        raw = b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(502, "Muse 文件数据帧无效")
    if len(raw) > FILE_FRAME_CHUNK_BYTES:
        raise HTTPException(502, "Muse 文件数据帧过大")
    if buffered + len(raw) > FILE_MAX_BYTES:
        raise HTTPException(413, "文件大小超出范围")
    return raw


def mime_for(name, declared=None):
    """A safe Content-Type: the daemon's if it looks like one, else guessed."""
    if isinstance(declared, str) and declared \
            and len(declared) <= 255 \
            and all(32 < ord(c) < 127 for c in declared) \
            and "/" in declared:
        return declared
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _entry(raw):
    if not isinstance(raw, dict):
        return None
    name, path = raw.get("name"), raw.get("path")
    if not isinstance(name, str) or not isinstance(path, str):
        return None
    kind = raw.get("type")
    size, mtime, mode = raw.get("size"), raw.get("mtime"), raw.get("mode")
    return {
        "name": name,
        "path": path,
        "type": kind if kind in ("dir", "file", "link") else "file",
        "size": size if isinstance(size, int)
                and not isinstance(size, bool) and size >= 0 else 0,
        "mtime": float(mtime) if isinstance(mtime, (int, float))
                 and not isinstance(mtime, bool) else 0.0,
        "mode": mode if isinstance(mode, str) else "",
    }


def clean_list_data(data, requested_path):
    """The daemon's list payload in contract shape, capped at 2000."""
    entries = []
    truncated = bool(data.get("truncated"))
    raw_entries = data.get("entries")
    if isinstance(raw_entries, list):
        for raw in raw_entries:
            entry = _entry(raw)
            if entry is not None:
                entries.append(entry)
    if len(entries) > FILE_LIST_MAX_ENTRIES:
        entries = entries[:FILE_LIST_MAX_ENTRIES]
        truncated = True
    path = data.get("path")
    parent = data.get("parent")
    return {
        "path": path if isinstance(path, str) else requested_path,
        "parent": parent if isinstance(parent, str) else None,
        "entries": entries,
        "truncated": truncated,
    }


def clean_stat_data(data, requested_path):
    entry = _entry(data) or {
        "name": split_rel(requested_path)[1], "path": requested_path,
        "type": "file", "size": 0, "mtime": 0.0, "mode": ""}
    entry["exists"] = bool(data.get("exists", True))
    return entry


class _FileUpload:
    def __init__(self, name, total):
        self.name = name
        self.total = total
        self.file = TemporaryFile()
        self.offset = 0
        self.lock = asyncio.Lock()
        self.expiry = None


class FileUploads:
    """Resumable browser uploads buffered server-side, keyed by target.

    The chunk semantics mirror AttachmentUploads (409 with the
    expected offset on a gap, 900 s expiry, bounded unfinished
    count), with two differences that follow from there being no
    upload token: the key is (sid, dir, name), so one target uploads
    at a time, and a completed upload is forgotten immediately, so
    uploading the same name again really re-sends it. A failed push
    to the daemon (offline, conflict, ...) keeps the buffered file:
    retrying the final chunk re-attempts the push without the
    browser re-sending the body.
    """

    def __init__(self):
        self.entries = {}

    def forget(self, key):
        entry = self.entries.pop(key, None)
        if entry is not None:
            entry.file.close()

    async def chunk(self, key, name, total, offset, request, finish):
        if not 0 <= offset <= total <= FILE_MAX_BYTES:
            raise HTTPException(413, "文件大小超出范围")
        entry = self.entries.get(key)
        if entry is None:
            if offset:
                return self.conflict(0)
            if len(self.entries) >= 512 or sum(
                    e.offset < e.total for e in self.entries.values()) >= 16:
                raise HTTPException(429, "未完成的上传过多，请稍后重试")
            entry = self.entries[key] = _FileUpload(name, total)
        if (entry.name, entry.total) != (name, total):
            raise HTTPException(422, "文件信息不一致")
        if entry.lock.locked():
            raise HTTPException(503, "该文件仍在上传")
        async with entry.lock:
            if entry.expiry:
                entry.expiry.cancel()
            try:
                if offset != entry.offset and entry.offset != total:
                    return self.conflict(entry.offset)
                if entry.offset < total:
                    data = bytearray()
                    async for part in request.stream():
                        if len(data) + len(part) > min(
                                FILE_UPLOAD_CHUNK_MAX_BYTES, total - offset):
                            raise HTTPException(413, "上传块过大")
                        data.extend(part)
                    if not data:
                        raise HTTPException(422, "缺少文件数据")
                    await asyncio.to_thread(entry.file.seek, offset)
                    await asyncio.to_thread(entry.file.write, data)
                    entry.offset += len(data)
                if entry.offset < total:
                    return {"offset": entry.offset}
                result = await finish(entry.file)
                # Success forgets the entry: the next upload of this
                # name starts fresh instead of replaying this result.
                self.entries.pop(key, None)
                entry.file.close()
                return result
            finally:
                if self.entries.get(key) is entry:
                    entry.expiry = asyncio.get_running_loop().call_later(
                        FILE_UPLOAD_EXPIRY_SECONDS, self.forget, key)

    @staticmethod
    def conflict(offset):
        return JSONResponse({"offset": offset}, status_code=409,
                            headers={"X-Upload-Offset": str(offset)})
