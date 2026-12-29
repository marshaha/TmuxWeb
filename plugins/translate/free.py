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
import time

import httpx

PROVIDERS = ("microsoft", "google", "google2", "yandexfree", "deeplfree")
LABELS = {"microsoft": "Microsoft", "google": "Google", "google2": "Google2",
          "yandexfree": "Yandex Free", "deeplfree": "DeepL Free"}
# target en/zh -> provider language code (KISS languageMappings)
CODES = {
    "microsoft": {"en": "en", "zh": "zh-Hans"},
    "google": {"en": "en", "zh": "zh-CN"},
    "google2": {"en": "en", "zh": "zh-CN"},
    "yandexfree": {"en": "en", "zh": "zh"},
    "deeplfree": {"en": "EN", "zh": "ZH"},
}
SOURCE = {  # auto-detect marker per provider
    "microsoft": "", "google": "auto", "google2": "auto",
    "yandexfree": "", "deeplfree": "auto",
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
    # deeplfree: JSON-RPC with the iCount timestamp alignment KISS uses.
    i_count = text.count("i") + 1
    stamp = int(time.time() * 1000)
    stamp += i_count - (stamp % i_count)
    body = {"jsonrpc": "2.0", "method": "LMT_handle_texts", "params": {
        "splitting": "newlines",
        "lang": {"target_lang": to, "source_lang_user_selected": src},
        "commonJobParams": {"wasSpoken": False, "transcribe_as": "",
                            **({"regionalVariant": "zh-Hans"} if target == "zh" else {})},
        "id": random.randint(100000000, 999999999), "timestamp": stamp,
        "texts": [{"text": text, "requestAlternatives": 3}]}}
    return "POST", "https://www2.deepl.com/jsonrpc", {
        "json": body,
        "headers": {"Content-Type": "application/json", "Accept": "*/*",
                    "x-app-os-name": "iOS", "x-app-os-version": "16.3.0",
                    "Accept-Language": "en-US,en;q=0.9",
                    "x-app-device": "iPhone13,2",
                    "User-Agent": "DeepL-iOS/2.9.1 iOS 16.3.0 (iPhone13,2)",
                    "x-app-build": "510265", "x-app-version": "2.9.1"}}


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
    text = " ".join(t["text"] for t in data["result"]["texts"])
    if "older version of DeepL" in text:  # forced-upgrade notice, not a translation
        raise ValueError("deeplfree upgrade required")
    return text


async def translate(provider, text, target):
    if provider not in PROVIDERS:
        raise ValueError(provider)
    method, url, kwargs = _request(provider, text, target)
    proxy = os.environ.get("TMUXWEB_TRANSLATE_PROXY") or os.environ.get("https_proxy") or None
    try:
        client = httpx.AsyncClient(timeout=20, follow_redirects=False, proxy=proxy)
    except Exception:
        client = httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False)
    async with client:
        res = await client.request(method, url, **kwargs)
    if res.status_code != 200 or len(res.content) > 512_000:
        raise ValueError(f"{provider} {res.status_code}")
    return _parse(provider, res.json())
