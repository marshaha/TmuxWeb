"""Bounded, resumable uploads shared by the DSH and room composers."""
import asyncio
from tempfile import TemporaryFile

from fastapi import HTTPException
from fastapi.responses import JSONResponse


MAX_FILE = 256 * 1024 * 1024
CHUNK = 4 * 1024 * 1024


class Upload:
    def __init__(self, name, total):
        self.name = name
        self.total = total
        self.file = TemporaryFile()
        self.offset = 0
        self.receipt = None
        self.lock = asyncio.Lock()
        self.expiry = None


class Uploads:
    def __init__(self):
        self.entries = {}

    def forget(self, key):
        entry = self.entries.pop(key)
        entry.file.close()

    async def chunk(self, key, name, total, offset, request, finish):
        if not (name and len(name.encode()) <= 255 and name not in (".", "..")
                and all(c not in "/\\" and ord(c) >= 32 and ord(c) != 127 for c in name)):
            raise HTTPException(422, "无效的附件名")
        if not 0 <= offset <= total <= MAX_FILE:
            raise HTTPException(413, "附件大小超出范围")
        entry = self.entries.get(key)
        if entry is None:
            if offset:
                return self.conflict(0)
            if len(self.entries) >= 512 or sum(not e.receipt for e in self.entries.values()) >= 16:
                raise HTTPException(429, "未完成的上传过多，请稍后重试")
            entry = self.entries[key] = Upload(name, total)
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
                        if len(data) + len(part) > min(CHUNK, total-offset):
                            raise HTTPException(413, "上传块过大")
                        data.extend(part)
                    if not data:
                        raise HTTPException(422, "缺少文件数据")
                    await asyncio.to_thread(entry.file.seek, offset)
                    await asyncio.to_thread(entry.file.write, data)
                    entry.offset += len(data)
                if entry.offset < total:
                    return {"offset": entry.offset}
                await asyncio.to_thread(entry.file.seek, 0)
                entry.receipt = await finish(entry.file)
                entry.file.close()
                return entry.receipt
            finally:
                entry.expiry = asyncio.get_running_loop().call_later(900, self.forget, key)

    @staticmethod
    def conflict(offset):
        return JSONResponse({"offset":offset}, status_code=409, headers={"X-Upload-Offset":str(offset)})
