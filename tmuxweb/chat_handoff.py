"""Build an authenticated, bounded handoff from two provider transcripts."""
import hashlib
import hmac
import json
import re

PREFIX = "[TmuxWeb handoff v1 "
REQUEST = "\n\n当前请求\n"
LIMIT = 12_000  # Historical context, measured in UTF-8 bytes.


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def identity(pane, transcript):
    if not transcript.get("session_id") or not transcript.get("provider"):
        raise ValueError("尚未取得原生会话 ID，请先在该会话完成一轮对话")
    return digest([pane, transcript["provider"], transcript["session_id"]])


def unpack(secret, text):
    header, separator, body = text.partition("\n")
    if not separator or not header.startswith(PREFIX):
        return None
    match = re.fullmatch(r"([a-f0-9]{64}) ([a-f0-9]{64}) ([a-f0-9]{64}) ([0-9]{1,6}) ([a-f0-9]{64})\]", header[len(PREFIX):])
    if not match:
        return None
    source, target, anchor, offset, signature = match.groups()
    signed = header[:header.rfind(" ")] + "\n" + body
    if not hmac.compare_digest(signature, hmac.digest(secret, signed.encode(), "sha256").hex()):
        return None
    index = int(offset)
    if body[index:index+len(REQUEST)] != REQUEST:
        return None
    return source, target, anchor, body[index+len(REQUEST):]


def messages(tx):
    return [m for m in tx.get("messages", []) if m.get("role") in ("user", "assistant")
            and isinstance(m.get("text"), str) and m["text"].strip() and m.get("id")]


def cursor(msg):
    return digest([msg["id"], msg["role"], msg["text"]])


def prepare(secret, source, target, source_tx, target_tx, request):
    request = request.strip()
    if not request or source == target:
        raise ValueError("请选择另一个会话并填写本次请求")
    origin, destination = identity(source, source_tx), identity(target, target_tx)
    if (source_tx["provider"], source_tx["session_id"]) == (target_tx["provider"], target_tx["session_id"]):
        raise ValueError("两个窗格指向同一个原生会话")
    records = messages(source_tx)
    if not records:
        raise ValueError("来源会话还没有可交接的消息")
    start = 0
    incremental = False
    for row in reversed(messages(target_tx)):
        receipt = unpack(secret, row["text"]) if row["role"] == "user" else None
        if receipt and receipt[:2] == (origin, destination):
            start = next((i+1 for i,m in enumerate(records) if cursor(m) == receipt[2]), 0)
            incremental = bool(start)
            break
    entries = []
    for row in records[start:]:
        text = row["text"]
        receipt = unpack(secret, text) if row["role"] == "user" else None
        if receipt:
            if receipt[:2] == (destination, origin) and not incremental:
                # Returning to the source of the last handoff starts that leg of the conversation.
                entries.clear()
            text = receipt[3]
        entries.append(("用户" if row["role"] == "user" else "助手") + "：" + text)
    # Reserve the first request and prefer the most recent entries for the remaining space.
    chosen = {}
    budget = LIMIT
    for i in ([0, *range(len(entries)-1, 0, -1)] if entries else []):
        raw = entries[i].encode()
        if len(raw)+2 <= budget:
            chosen[i] = entries[i]
            budget -= len(raw)+2
        elif i in (0, len(entries)-1) and budget >= 80:
            allowance = min(budget-20, LIMIT//4 if i==0 and len(entries)>1 else budget-20)
            chosen[i] = raw[:allowance].decode(errors="ignore")+"…（节选）"
            budget -= len(chosen[i].encode())+2
    history = "\n\n".join(chosen[i] for i in sorted(chosen))
    context = "以下为历史对话记录。当前请求见末尾。\n\n"+(history or "没有新增对话。")
    header = f"{PREFIX}{origin} {destination} {cursor(records[-1])} {len(context)}"
    body = context + REQUEST + request
    signature = hmac.digest(secret, (header+"\n"+body).encode(), "sha256").hex()
    text = f"{header} {signature}]\n{body}"
    return {"text":text, "history":history, "revision":digest(text), "target_session":target_tx["session_id"],
            "count":len(chosen), "omitted":len(entries)-len(chosen), "incremental":incremental,
            "limited": bool((not incremental and source_tx.get("has_more")) or
                            any(chosen[i] != entries[i] for i in chosen))}
