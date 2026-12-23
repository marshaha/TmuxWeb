"""MCP surface for a bearer credential bound to a single child-to-child route."""

import re

from mcp_relay import tool_schemas, wants_result, handoff_schemas


FIELDS = {"list_agents": (), "send_agent": ("target", "text", "return_result", "request_id"),
          "ask_agent": ("target", "question", "timeout"),
          "relay_receipts": ("request_id", "delivery", "close_tracking")}


def schemas(handle):
    result = []
    for tool in tool_schemas():
        name = tool["name"]
        if name not in FIELDS:
            continue
        schema = tool["inputSchema"]
        schema["properties"] = {k: v for k, v in schema["properties"].items() if k in FIELDS[name]}
        if "target" in schema["properties"]:
            schema["properties"]["target"] = {"type": "string", "enum": [handle]}
        if name == "send_agent":
            schema["properties"]["request_id"] = {"type": "string", "pattern": "^[A-Za-z0-9_-]{8,80}$",
                "description": "Supply a stable unique ID with return_result=true for asynchronous delivery. Reuse the ID after a lost response."}
            schema["properties"]["return_result"]["description"] = (
                "True with request_id: return a durable receipt immediately. True alone: wait for the permitted target’s marked answer and return it in this MCP call. "
                "False or omitted: submit a one-way message.")
        tool["description"] = {"list_agents": "List the agent permitted by this route.",
                               "send_agent": "Send to the permitted agent. Set return_result=true when you need its reply.",
                               "ask_agent": "Ask the permitted agent and wait for its marked reply."}[name]
        result.append(tool)
    result.append({"name":"relay_receipts", "description":"Read an asynchronous receipt by request_id. Without arguments, list results awaiting local delivery. The device connector reports delivery.",
        "inputSchema":{"type":"object","additionalProperties":False,"properties":{
            "request_id":{"type":"string","pattern":"^[A-Za-z0-9_-]{8,80}$"},
            "close_tracking":{"type":"boolean","description":"Stop tracking this request and release its slot. The target task may continue."},
            "delivery":{"type":"string","enum":["stored","received","session_changed","uncertain"]}}}})
    return result + handoff_schemas()


def validate(name, args, handle):
    if name not in FIELDS or not isinstance(args, dict) or args.keys() - set(FIELDS[name]):
        raise ValueError("403: tool or arguments outside this relay grant")
    if "request_id" in args and (not isinstance(args["request_id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", args["request_id"])):
        raise ValueError("422: invalid request_id")
    if name == "relay_receipts":
        if "close_tracking" in args and (args["close_tracking"] is not True or "request_id" not in args or "delivery" in args):
            raise ValueError("422: close_tracking requires a request_id and no delivery acknowledgement")
        if "delivery" in args and ("request_id" not in args or args["delivery"] not in ("stored","received","session_changed","uncertain")):
            raise ValueError("422: invalid delivery acknowledgement")
        return
    if name == "send_agent" and "request_id" in args and args.get("return_result") is not True:
        raise ValueError("422: asynchronous receipts require return_result=true")
    if name == "list_agents":
        return
    if name == "send_agent":
        wants_result(args)
    if args.get("target") != handle:
        raise ValueError("403: target outside this relay grant")
    message = args.get("text" if name == "send_agent" else "question")
    if not isinstance(message, str) or not message.strip() or len(message) > 20000:
        raise ValueError("422: expected a nonempty message of at most 20000 characters")
    if any(ord(char) < 32 and char not in "\n\t" or ord(char) == 127 for char in message):
        raise ValueError("422: terminal controls are not supported")
    timeout = args.get("timeout", 240)
    if type(timeout) is not int or not 5 <= timeout <= 600:
        raise ValueError("422: timeout must be between 5 and 600 seconds")
