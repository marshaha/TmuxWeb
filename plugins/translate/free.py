"""Free machine-translation providers, ported from KISS Translator.

Protocol shapes (endpoints, params, response fields, language codes) follow
fishjar/kiss-translator builtin plugins: microsoft / google / google2 /
yandexfree / deeplfree. No API key needed; google2 carries the public
web-client key KISS ships. These are unofficial endpoints: they can rate
limit or break without notice, so failures surface as a plain 502 upstream.
"""
import html
import os
import random
import re
import uuid

import httpx

PROVIDERS = ("microsoft", "google", "google2", "yandexfree", "deeplfree")
DEFAULT_PROVIDER = "google2"
LABELS = {"microsoft": "Microsoft", "google": "Google", "google2": "Google2",
          "yandexfree": "Yandex Free", "deeplfree": "DeepL Free"}
# target en/zh -> provider language code (KISS languageMappings)
CODES = {
    "microsoft": {"en": "en", "zh": "zh-Hans"},
    "google": {"en": "en", "zh": "zh-CN"},
    "google2": {"en": "en", "zh": "zh-CN"},
    "yandexfree": {"en": "en", "zh": "zh"},
    "deeplfree": {"en": "en-US", "zh": "zh-Hans"},
}
SOURCE = {  # auto-detect marker per provider
    "microsoft": "", "google": "auto", "google2": "auto",
    "yandexfree": "", "deeplfree": "",
}
GOOGLE2_KEY = os.environ.get("TMUXWEB_TRANSLATE_GOOGLE2_KEY", "AIzaSyATBXajvzQLTDHEQbcpq0Ihe0vWDHmO520")


def _request(provider, text, target):
    """(method, url, kwargs) for one provider, KISS request shape."""
    to = CODES[provider][target]
    src = SOURCE[provider]
    if provider == "microsoft":
        return "POST", "https://edge.microsoft.com/translate/translatetext", {
            "params": {"from": src, "to": to, "isEnterpriseClient": "false"},
            "json": [text], "headers": {"Content-Type": "application/json"}}
    if provider == "google":
        return "GET", "https://translate.googleapis.com/translate_a/single", {
            "params": {"client": "gtx", "dt": "t", "dj": 1, "ie": "UTF-8",
                       "sl": src, "tl": to, "q": text}}
    if provider == "google2":
        body = [[[re.sub(r"\r\n|\r|\n", "<br>", text)], src, to], "wt_lib"]
        return "POST", "https://translate-pa.googleapis.com/v1/translateHtml", {
            "json": body,
            "headers": {"Content-Type": "application/json+protobuf",
                        "X-Goog-API-Key": GOOGLE2_KEY}}
    if provider == "yandexfree":
        ident = "".join(random.choice("0123456789abcdef") for _ in range(32))
        return "POST", "https://translate.yandex.net/api/v1/tr.json/translate", {
            "params": {"id": f"{ident}-0-0", "srv": "android",
                       "source_lang": src, "target_lang": to, "text": text}}
    # deeplfree: oneshot endpoint the official Chrome extension / iOS app use
    # for stateless translation (OwO-Network/DLX #217). The legacy
    # www2.deepl.com/jsonrpc iOS 2.9.1 disguise (KISS) now returns a
    # forced-upgrade notice; oneshot is anonymous with Authorization: None.
    body = {"text": [text], "target_lang": to, "usage_type": "Translate",
            "app_information": {"os": "brex_macOS",
                                "os_version": "brex_chrome_120.0.0.0",
                                "app_version": "1.86.0",
                                "app_build": "chrome_web_store",
                                "instance_id": str(uuid.uuid4())}}
    return "POST", "https://oneshot-free.www.deepl.com/v1/translate", {
        "json": body,
        "headers": {"Content-Type": "application/json",
                    "Authorization": "None",
                    "Origin": "chrome-extension://cofdbpoegempjloogbagkncekinflcnj",
                    "Accept-Language": "en-US,en;q=0.9",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                                  "Chrome/120.0.0.0 Safari/537.36"}}


def _parse(provider, data):
    """Translated text from a provider response, KISS response shape."""
    if provider == "microsoft":
        return " ".join(t["text"] for t in data[0]["translations"])
    if provider == "google":
        return " ".join(s["trans"] for s in data["sentences"])
    if provider == "google2":
        raw = re.sub(r"<br\s*/?>[\t ]*", "\n", data[0][0], flags=re.I)
        return html.unescape(raw)
    if provider == "yandexfree":
        return data["text"][0]
    text = " ".join(t["text"] for t in data["translations"])
    if "older version of DeepL" in text:  # forced-upgrade notice, not a translation
        raise ValueError("deeplfree upgrade required")
    return text


_BLOCK = re.compile(r"^([ \t]*(?:#{1,6}|[-*+>]|\d+[.)])[ \t]+)")


def restore_blocks(source, translated):
    """Keep source list/heading prefixes even when a service strips their spaces."""
    before, after = source.splitlines(), translated.splitlines()
    if not any(_BLOCK.match(line) for line in before):
        return translated
    original = [line for line in before if line.strip()]
    output = [line for line in after if line.strip()]
    if len(original) != len(output):
        raise ValueError("Markdown layout changed")
    lines = iter(output)
    for i, line in enumerate(before):
        if not line.strip():
            continue
        part = next(lines)
        if match := _BLOCK.match(line):
            prefix = match[1]
            marker = prefix.strip()
            part = part.lstrip()
            if part.startswith(marker):
                part = part[len(marker):].lstrip()
            if not part:
                raise ValueError("Missing list item")
            part = prefix + part
        before[i] = part
    return "\n".join(before)


async def translate(provider, text, target):
    if provider not in PROVIDERS:
        raise ValueError(provider)
    method, url, kwargs = _request(provider, text, target)
    proxy = os.environ.get("TMUXWEB_TRANSLATE_PROXY") or os.environ.get("https_proxy") or None
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, proxy=proxy) as client:
        res = await client.request(method, url, **kwargs)
    if res.status_code != 200 or len(res.content) > 512_000:
        raise ValueError(f"{provider} {res.status_code}")
    return _parse(provider, res.json())


async def probe_all():
    """Connectivity of every free provider: {name: (ok, detail)}.

    Used by the regression run so a dead free node is reported every time,
    not discovered by a user. Detail is the translation or the error type.
    """
    import asyncio
    async def one(name):
        try:
            text = await translate(name, "hello world", "zh")
            return name, (bool(text.strip()), text.strip()[:40])
        except Exception as exc:  # noqa: BLE001 - report, never raise
            return name, (False, type(exc).__name__)
    return dict(await asyncio.gather(*(one(n) for n in PROVIDERS)))
