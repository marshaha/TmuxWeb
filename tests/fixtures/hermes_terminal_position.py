"""Run the shipped Hermes Ink renderer against an isolated loopback WebSocket gateway."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import tempfile

from websockets.asyncio.server import serve

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from terminal_owner import PrivateTerminal, wait

SESSION = "fixture-session"


async def main(args, root):
    answers = []
    async def gateway(ws):
        async def event(kind, payload, session=None):
            params = {"type":kind, "payload":payload}
            if session:
                params["session_id"] = session
            await ws.send(json.dumps({"jsonrpc":"2.0","method":"event","params":params}))

        async def question():
            await asyncio.sleep(.6)
            if args.approval:
                await ws.send(json.dumps({"jsonrpc":"2.0","id":"srq-approval-fixture","method":"approval",
                                          "params":{"session_id":SESSION, "description":"Print fixture",
                                                    "command":"printf fixture"}}))
                return
            qs = [{"question":"Which provider?", "qid":"p", "choices":["Local","Remote"], "multi_select":args.multi},
                  {"question":"Which model?", "qid":"m", "choices":["Blue","Green"]}]
            await ws.send(json.dumps({"jsonrpc":"2.0","id":"srq-clarify-fixture","method":"clarify",
                                      "params":{"session_id":SESSION, "questions":qs}}))

        await event("gateway.ready", {"version":"fixture","replay_epoch":"fixture"})
        prompt = None
        try:
            async for raw in ws:
                req = json.loads(raw)
                method = req.get("method")
                if req.get("id") in ("srq-clarify-fixture", "srq-approval-fixture") and not method:
                    answers.append(req.get("result"))
                    continue
                if method == "clarify.respond":
                    answers.append(req.get("params"))
                result = {"session_id":SESSION, "id":SESSION, "model":"fixture", "messages":[], "sessions":[],
                          "items":[], "entries":[], "subagents":[], "processes":[], "active":[], "commands":[]}
                if method == "clarify.lock":
                    params = req["params"]
                    answers.append(params)
                    result = {"status":"ok", "remaining":["m"] if params["question_id"] == "p" else []}
                if "id" in req:
                    await ws.send(json.dumps({"id":req["id"], "jsonrpc":"2.0", "result":result}))
                if method == "session.create" and prompt is None:
                    prompt = asyncio.create_task(question())
        finally:
            if prompt:
                prompt.cancel()

    async with serve(gateway, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        def exercise():
            env = {"HOME":str(root), "HERMES_HOME":str(root/".hermes"), "PATH":"/usr/bin:/bin", "LANG":"C.UTF-8",
                   "TERM":"xterm-256color", "TMPDIR":str(root), "HERMES_TUI_GATEWAY_URL":f"ws://127.0.0.1:{port}/api/ws",
                   "HERMES_TUI_WORKSPACE_CWD":str(root), "HTTP_PROXY":"http://127.0.0.1:1",
                   "HTTPS_PROXY":"http://127.0.0.1:1", "NO_PROXY":"127.0.0.1,localhost"}
            entry = str(Path(args.entry).resolve(strict=True))
            fixture = PrivateTerminal(root, env, [args.node, entry], "hermes", args.cols, worker=args.worker, browser_width=args.browser_width, federated=args.federated,
                                      command_name="node")
            try:
                if args.approval:
                    first = fixture.card("⚠ approval required · Print fixture")
                    assert "printf fixture" in first["summary"]
                    fixture.position(first, target=first["choices"].index("Deny"), confirm_cache=True)
                    wait(lambda: bool(answers))
                    assert "deny" in json.dumps(answers), answers
                    print("Real Hermes Ink received Deny from Chat", flush=True)
                    return
                first = fixture.card("Which provider?")
                assert not answers and first["navigation"].get("confirm_cache")
                if args.multi:
                    fixture.position(first, checked=[True,True,False], confirm_cache=True)
                else:
                    fixture.position(first, target=1, confirm_cache=True)
                second = fixture.card("Which model?")
                assert first["revision"] != second["revision"] and len(answers) == 1
                fixture.position(second, target=1, confirm_cache=True)
                wait(lambda:len(answers) >= 2)
                answer = json.dumps(answers, ensure_ascii=False)
                assert "Green" in answer and "Remote" in answer and ("Local" in answer) == args.multi, answer
                print("Real Hermes Ink selection verified on both questions; Chat delivered the answers",
                      flush=True)
            finally:
                fixture.close()
        await asyncio.to_thread(exercise)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", required=True)
    parser.add_argument("--entry", required=True)
    parser.add_argument("--cols", type=int, default=97)
    parser.add_argument("--multi", action="store_true")
    parser.add_argument("--approval", action="store_true")
    parser.add_argument("--federated", action="store_true", help="route through a second service over loopback HTTP")
    parser.add_argument("--browser-width", type=int, choices=[390, 768, 834, 900, 1024, 1180, 1440])
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="tw-private-hermes-") as root:
        asyncio.run(main(args, Path(root)))
