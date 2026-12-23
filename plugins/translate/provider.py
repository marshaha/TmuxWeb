"""Provider transport. The optional SSH worker can only use its operator-defined route."""
import asyncio
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
from urllib.parse import urlsplit

from dotenv import dotenv_values

DEFAULT_MODEL = "deepseek-flash"
MODEL = re.compile(r"[\w][\w.:/@+-]{0,127}")


def directory():
    return Path.home() / ".config" / "tmuxweb"


def read(name):
    try:
        data = json.loads((directory() / name).read_text())
        if isinstance(data, dict):
            return data
        raise ValueError()
    except FileNotFoundError:
        return {}


def default_route():
    # Never merge a client-supplied URL or key into this trust domain.
    item = read("translate-default.json")
    if item.get("ssh"):
        return {"ssh": item["ssh"]}
    key = os.environ.get("TMUXWEB_TRANSLATE_KEY") or os.environ.get("DEEPSEEK_API_KEY", "")
    if item.get("key_env"):
        key = os.environ.get(item["key_env"], "")
        if item.get("env_file"):
            key = dotenv_values(Path(item["env_file"]).expanduser(), interpolate=False).get(item["key_env"])
    return {"url": item.get("url", "https://api.deepseek.com"), "key": key, "operator": True}


def custom_route(url, key):
    if not isinstance(url, str) or not isinstance(key, str):
        raise ValueError()
    item = {"url": url.rstrip("/"), "key": key}
    validate(item)
    return item


def validate(item):
    url = item["url"]
    if len(url) > 512 or not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[\w./~-]*)?", url):
        raise ValueError()
    parsed = urlsplit(url)
    if not parsed.hostname or parsed.port == 0 or '..' in parsed.path or not re.fullmatch(
            r"[\x21-\x7e]{1,1024}", item.get("key") or ""):
        raise ValueError()
    return parsed


def write(settings):
    folder = directory()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder, mode="w", delete=False) as temp:
        try:
            json.dump(settings, temp)
            temp.close()
            os.replace(temp.name, folder / "translate.json")
        finally:
            Path(temp.name).unlink(missing_ok=True)


def connect(info, trusted):
    addresses = socket.getaddrinfo(info.hostname, info.port or 443, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError()
    for *_, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if not trusted and (not ip.is_global or ip.is_multicast or ip.is_reserved or
                            getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None)
                            or ip in ipaddress.ip_network("64:ff9b::/96")):
            raise ValueError()
    return addresses[0]


async def local(item, payload):
    # Pin the checked IP while TLS still verifies the original hostname. Never follow redirects.
    import httpx
    info = validate(item)
    address = (await asyncio.to_thread(connect, info, item.get("operator")))[4][0]
    uri = httpx.URL(item["url"].rstrip("/") + ("/models" if payload is None else "/chat/completions"))
    headers = {"Authorization": "Bearer " + item["key"], "Host": info.netloc, "Accept-Encoding": "identity"}
    async with httpx.AsyncClient(timeout=25, follow_redirects=False, trust_env=False) as client:
        async with client.stream("GET" if payload is None else "POST", uri.copy_with(host=address),
                                 json=payload, headers=headers, extensions={"sni_hostname": info.hostname}) as res:
            if res.status_code != 200:
                raise ValueError()
            buf = bytearray()
            async for part in res.aiter_bytes():
                buf.extend(part)
                if len(buf) > 512_000:
                    raise ValueError()
    data = json.loads(buf)
    if payload is None:
        return list(dict.fromkeys(m["id"] for m in data["data"] if isinstance(m, dict)
                    and isinstance(m.get("id"), str) and MODEL.fullmatch(m["id"]) and item["key"] not in m["id"]))[:512]
    choice = data["choices"][0]
    if choice.get("finish_reason") != "stop":
        raise ValueError()
    text = choice["message"]["content"]
    if not isinstance(text, str) or (len(item["key"]) >= 8 and item["key"] in text):
        raise ValueError()
    return text


async def call(item, payload):
    if "ssh" not in item:
        return await local(item, payload)
    # Only an operator file can name an SSH target and installed worker command.
    ssh = item["ssh"]
    proc = await asyncio.create_subprocess_exec(
        "ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=6",
        "-oClearAllForwardings=yes", "--", ssh["target"], ssh["worker"],
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        result, _ = await proc.communicate(json.dumps(payload, ensure_ascii=False).encode())
        if proc.returncode or len(result) > 512_000:
            raise ValueError()
        return json.loads(result)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def worker():
    payload = json.loads(sys.stdin.buffer.read(200_000))
    async with asyncio.timeout(30):
        result = await local(default_route(), payload)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        asyncio.run(worker())
    except Exception:
        sys.exit(1)
