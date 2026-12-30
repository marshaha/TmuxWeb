"""Data-only extension format. Never import code or interpolate CSS from a package."""

import base64
import hashlib
import json
import re
import unicodedata

LIMIT = 32768
BUILTIN_THEMES = frozenset("orca warm chatgpt claude github claude-code night momo studio".split())
COMMANDS = {"composer.quote": "引用到草稿", "clipboard.copyMarkdown": "复制 Markdown"}
ID = r"[a-z][a-z0-9-]{0,39}\.[a-z][a-z0-9-]{0,39}"
VERSION = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"
COLORS = "page surface sidebar card cardHover bubble line lineStrong ink muted accent onAccent success warning danger focus".split()
DEFAULTS = {
    "dark": "#101B1A #172422 #12201E #1B2C29 #263C38 #213633 #374D49 #77958F #EDF8F5 #B1C8C2 #84E3C2 #10201D #96E9B1 #FFDA96 #FFAFA9 #99D9FF",
    "light": "#FFFFFF #FAFBFC #F3F5F7 #FFFFFF #EDF1F5 #EFF4FA #D9DFE6 #677485 #132032 #465568 #09549C #FFFFFF #14633A #794800 #9D2237 #12539B",
}


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def parse(raw, limit=LIMIT):
    def pairs(entries):
        data = dict(entries)
        if len(entries) != len(data):
            raise ValueError("重复字段")
        return data

    if len(raw) > limit:
        raise ValueError("文件过大")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
        if not isinstance(value, dict):
            raise ValueError()
        pending = [(value, 1)]
        while pending:
            node, depth = pending.pop()
            if depth > 12:
                raise ValueError()
            children = node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
            pending.extend((child, depth + 1) for child in children if isinstance(child, (list, dict)))
        canonical(value)
        return value
    except (ValueError, RecursionError) as exc:
        raise ValueError("JSON 无效，检查编码、重复字段和嵌套深度") from exc


def label(text, limit):
    if (
        not isinstance(text, str)
        or not text.strip()
        or len(text) > limit
        or any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zp", "Zl") for c in text)
    ):
        raise ValueError("名称或说明含不可见字符、为空或过长")


def palette(theme):
    if (
        not isinstance(theme, dict)
        or set(theme) != {"base", "tokens"}
        or theme["base"] not in ("light", "dark")
    ):
        raise ValueError("无效的基础色板")
    tokens = theme["tokens"]
    if (
        not isinstance(tokens, dict)
        or not {"page", "surface", "ink", "muted", "accent", "onAccent"} <= tokens.keys()
        or tokens.keys() - set(COLORS)
        or not all(isinstance(v, str) and re.fullmatch("#[a-fA-F0-9]{6}", v) for v in tokens.values())
    ):
        raise ValueError("颜色字段无效，请使用六位十六进制颜色")
    colors = dict(zip(COLORS, DEFAULTS[theme["base"]].split())) | tokens

    def luminance(color):
        rgb = [n / 255 for n in bytes.fromhex(color[1:])]
        return 0.05 + sum(
            w * (x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4)
            for x, w in zip(rgb, (0.2126, 0.7152, 0.0722))
        )

    lum = {k: luminance(v) for k, v in colors.items()}
    for fg in ("ink", "muted", "accent", "onAccent", "danger", "warning", "success", "focus"):
        backgrounds = ["accent"] if fg == "onAccent" else COLORS[:6]
        for bg in backgrounds:
            ratio = max(lum[fg], lum[bg]) / min(lum[fg], lum[bg])
            if ratio < (3 if fg == "focus" else 4.5):
                raise ValueError(f"{fg} 与 {bg} 对比度不足")
    return colors


def validate(item):
    if not isinstance(item, dict) or len(canonical(item)) > LIMIT:
        raise ValueError("清单须为 32 KiB 以内的对象")
    kind = item.get("kind")
    if (
        kind not in ("theme", "actions")
        or type(item.get("manifestVersion")) is not int
        or item["manifestVersion"] != 1
        or set(item) != {"manifestVersion", "id", "version", "kind", "name", "description", "license", kind}
    ):
        raise ValueError("仅支持 v1 主题或动作清单，禁止额外字段")
    for field, limit in (("name", 40), ("description", 200), ("license", 80), ("version", 32), ("id", 81)):
        label(item[field], limit)
    if not re.fullmatch(ID, item["id"]) or not re.fullmatch(VERSION, item["version"]):
        raise ValueError("扩展 ID 或版本号无效")
    if kind == "theme":
        palette(item[kind])
    else:
        rows = item[kind]
        if not isinstance(rows, list) or not 1 <= len(rows) <= len(COMMANDS):
            raise ValueError("菜单动作数量无效")
        seen = set()
        for row in rows:
            if (
                not isinstance(row, dict)
                or set(row) != {"slot", "command", "label"}
                or row["slot"] != "chat.message.menu"
                or not isinstance(row["command"], str)
                or row["command"] not in COMMANDS
                or row["command"] in seen
            ):
                raise ValueError("未知或重复的菜单动作")
            label(row["label"], 40)
            seen.add(row["command"])
    return item


def bundled():
    def package(slug, name, description, kind, payload):
        return validate(
            dict(
                manifestVersion=1,
                id="tmuxweb." + slug,
                version="1.0.0",
                name=name,
                description=description,
                license="MIT",
                kind=kind,
                **{kind: payload},
            )
        )

    return [
        package(
            "pine",
            "松林",
            "深松绿背景，薄荷色强调。",
            "theme",
            dict(base="dark", tokens=dict(zip(COLORS, DEFAULTS["dark"].split()))),
        ),
        package(
            "harbor",
            "晴港",
            "浅灰底色与海蓝色强调。",
            "theme",
            dict(base="light", tokens=dict(zip(COLORS, DEFAULTS["light"].split()))),
        ),
        package(
            "quote",
            "引用与复制",
            "将消息引用到当前草稿，或复制 Markdown 原文。",
            "actions",
            [dict(slot="chat.message.menu", command=k, label=v) for k, v in COMMANDS.items()],
        ),
        *(
            package(slug, name, description, "theme", dict(base=base, tokens=dict(zip(COLORS, colors.split()))))
            for slug, name, description, base, colors in (
                ("ink-navy", "墨蓝", "深邃墨蓝背景，冰蓝强调。", "dark", "#0D1420 #121C2E #0F1828 #16233A #1E2F4D #1B2C47 #2A3F63 #7E97BE #EAF1FC #AEC2DE #8FC1FF #0D1B30 #8FE3B0 #FFDA96 #FFAFA9 #9FD8FF"),
                ("violet-night", "紫夜", "深紫夜幕背景，薰衣草紫强调。", "dark", "#16121F #1E1830 #191328 #241C3D #2F2450 #2A2147 #3E3266 #9A8AC4 #F2EDFC #C4B8E2 #C4A6FF #1E1433 #96E9B1 #FFDA96 #FFB3C2 #A6D8FF"),
                ("obsidian", "曜石", "近黑曜石灰背景，银白强调。", "dark", "#101012 #17171A #131316 #1D1D21 #28282E #232329 #34343C #8E8E99 #F4F4F5 #BCBCC4 #E8E8EC #141416 #96E9B1 #FFDA96 #FFAFA9 #99D9FF"),
                ("amber-dusk", "晚霞", "暖棕暮色背景，琥珀橙强调。", "dark", "#1C1410 #261B14 #211711 #2E211A #3D2C22 #37271E #4D382B #B08D74 #FBF0E6 #DCC0AA #FFBE82 #2A1808 #A8E6A1 #FFE29A #FFB09A #FFD29A"),
                ("sakura", "樱粉", "浅樱粉底色，深玫红强调。", "light", "#FFF7F9 #FFF0F4 #FDE8EE #FFFFFF #FBE3EB #FCE9F0 #F2CBD8 #8A5A6B #3A1F2A #6B4254 #A4134F #FFFFFF #14633A #7A4A00 #9D2237 #A4134F"),
                ("matcha", "抹茶", "清浅抹茶绿底色，深绿强调。", "light", "#F7FAF0 #EFF5E2 #E8F0D8 #FFFFFF #E2EDCC #EAF2DA #CBDDB0 #5F7350 #22301A #47593A #3E6212 #FFFFFF #14633A #7A4A00 #9D2237 #3E6212"),
                ("paper-ink", "纸墨", "暖纸米白底色，墨棕强调。", "light", "#FAF8F2 #F4F0E6 #EFE9DC #FFFFFF #EDE6D6 #F2ECDD #DDD3BC #6E6450 #26221A #554E3E #7A4A12 #FFFFFF #14633A #7A4A00 #9D2237 #7A4A12"),
                ("sea-salt", "海盐", "清透海盐蓝底色，深海蓝强调。", "light", "#F2F8FA #E8F2F5 #DFF0F4 #FFFFFF #DCEBF0 #E4F1F5 #BFD9E2 #52707C #16303A #3E5A66 #0B5E75 #FFFFFF #14633A #7A4A00 #9D2237 #0B5E75"),
            )
        ),
    ]


def verify_index(raw, public_key):
    """One immutable, complete offline catalog signed by its configured reviewer."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.exceptions import InvalidSignature

    obj = parse(raw, 2**20)
    try:
        signature = base64.b64decode(obj.pop("signature"), validate=True)
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True)).verify(
            signature, canonical(obj)
        )
    except (KeyError, ValueError, TypeError, InvalidSignature) as exc:
        raise ValueError("目录签名无效") from exc
    if (
        set(obj) != {"sequence", "packages", "revoked"}
        or type(obj["sequence"]) is not int
        or not 0 < obj["sequence"] < 2**63
        or not isinstance(obj["packages"], list)
        or not isinstance(obj["revoked"], list)
        or not all(isinstance(x, str) and re.fullmatch("[a-f0-9]{64}", x) for x in obj["revoked"])
    ):
        raise ValueError("目录格式错误")
    seen = set()
    for item in obj["packages"]:
        if validate(item)["id"].split(".")[0] in ("example", "tmuxweb", "system"):
            raise ValueError("目录使用保留名称")
        key = (item["id"], item["version"])
        if key in seen or digest(item) in obj["revoked"]:
            raise ValueError("重复或已撤回的目录项")
        seen.add(key)
    return obj
