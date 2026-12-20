#!/usr/bin/env python3
"""假 WorkBuddy worker：同样的 JSON 行协议，不开浏览器。供 test_workbuddy 用。"""
import base64
import json
import os
import sys
from pathlib import Path

TASKS = [{"id": "task-1", "url": "https://www.workbuddy.ai/app/task-1",
          "title": "旧任务", "created_at": 1, "updated_at": 2}]


def handle(cmd, args):
    if cmd == "status":
        return {"logged_in": True, "url": "https://www.workbuddy.ai/app",
                "model": "Deepseek-V4.1-Flash", "viewport": {"w": 1280, "h": 800}}
    if cmd == "screen":
        return {"image": base64.b64encode(b"\xff\xd8fake-jpeg").decode(),
                "media_type": "image/jpeg", "url": "https://www.workbuddy.ai/app",
                "logged_in": True}
    if cmd == "input":
        return {"url": "https://www.workbuddy.ai/app", "logged_in": True, "echo": args}
    if cmd == "tasks":
        return {"tasks": TASKS}
    if cmd in ("create", "send"):
        if args.get("prompt") == "DIE":
            os._exit(3)
        if args.get("prompt") == "FAIL":
            return ("not_logged_in", "WorkBuddy 未登录（假）")
        files = [{"name": Path(p).name, "content": Path(p).read_text()}
                 for p in args.get("files") or []]
        return {"id": "task-1", "url": "https://www.workbuddy.ai/app/task-1",
                "title": args.get("prompt", "")[:20], "running": True,
                "messages": [], "raw_text": "", "files": files}
    if cmd == "task":
        return {**TASKS[0], "running": False, "raw_text": "pineapple-42",
                "messages": [{"role": "assistant", "text": "pineapple-42"}]}
    if cmd == "stop":
        return {"stopped": True}
    if cmd == "cookie":
        return {"cookie": ""}
    if cmd == "import_cookies":
        return {"imported": len(args.get("cookies") or []), "logged_in": True,
                "url": "https://www.workbuddy.ai/app"}
    if cmd == "netlog":
        return {"entries": [{"method": "POST", "host": "www.workbuddy.ai",
                             "path": "/api/fake", "status": 200, "at": 1}]}
    return ("unknown_cmd", cmd)


for line in sys.stdin:
    frame = json.loads(line)
    result = handle(frame["cmd"], frame.get("args") or {})
    if isinstance(result, tuple):
        out = {"id": frame["id"], "ok": False,
               "error": {"code": result[0], "message": result[1]}}
    else:
        out = {"id": frame["id"], "ok": True, "result": result}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()
