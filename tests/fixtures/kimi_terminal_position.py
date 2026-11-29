"""Opt-in real Kimi TUI check using a private tmux socket and a loopback model.

Example: python tests/fixtures/kimi_terminal_position.py --binary /path/to/kimi --multi
"""
import argparse
import http.server
import json
from pathlib import Path
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from terminal_owner import PrivateTerminal, wait


class Model(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        tool_messages = [item for item in request["messages"] if item["role"] == "tool"]
        self.server.answers.extend(tool_messages)
        if tool_messages:
            events = [({"role":"assistant","content":"Fixture complete."}, None), ({}, "stop")]
        else:
            options = [{"label":s, "description":"Fixture " + s} for s in ["Blue", "Green", "Orange"]]
            args = {"questions":[{"header":"Colors", "question":"Which color?", "options":options,
                                  "multi_select":self.server.multi}]}
            name = "AskUserQuestion"
            if self.server.approval:
                name, args = "Bash", {"command":"printf fixture", "description":"Print fixture"}
            events = [({"role":"assistant", "tool_calls":[{"index":0, "id":"fixture", "type":"function",
                       "function":{"name":name, "arguments":json.dumps(args)}}]}, None), ({}, "tool_calls")]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, reason in events:
            data = {"id":"fixture", "object":"chat.completion.chunk", "created":1, "model":"fixture",
                    "choices":[{"index":0, "delta":delta, "finish_reason":reason}]}
            self.wfile.write(("data: " + json.dumps(data) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


def run(args, root, model):
    env = {"HOME":str(root), "KIMI_CODE_HOME":str(root / ".kimi-code"), "PATH":"/usr/bin:/bin",
           "TMPDIR":str(root), "TERM":"xterm-256color", "LANG":"C.UTF-8", "KIMI_CODE_NO_AUTO_UPDATE":"1",
           "HTTP_PROXY":"http://127.0.0.1:1", "HTTPS_PROXY":"http://127.0.0.1:1", "NO_PROXY":"127.0.0.1,localhost"}
    directory = root / ".kimi-code"
    directory.mkdir()
    config = (f'default_model="fixture"\n[providers.fixture]\ntype="openai"\n'
              f'base_url="http://127.0.0.1:{model.server_port}/v1"\napi_key="fixture"\n')
    for name in ("fixture", "blue", "green", "orange"):
        config += f'\n[models.{name}]\nprovider="fixture"\nmodel="{name}"\nprotocol="openai"\nmax_context_size=32768\n'
    config += '\n[[permission.rules]]\ndecision="ask"\npattern="Bash"\n'
    (directory / "config.toml").write_text(config)
    fixture = PrivateTerminal(root, env, [args.binary], "kimi", args.cols, worker=args.worker, browser_width=args.browser_width, federated=args.federated)
    card, position, native, screen = fixture.card, fixture.position, fixture.native, fixture.screen
    type_command = fixture.type_command
    try:
        trust = card("Trust this folder?")
        trust = position(trust, target=1)
        assert trust["selected"] == 1 and "Trust this folder?" in screen()
        trust = position(trust, target=0)
        native("Enter")  # human confirmation inside this fixture only
        wait(lambda:"Welcome to Kimi" in screen() and "│ >" in screen())
        type_command("/model")
        menu = card("Select a model  (type to search)")
        menu = position(menu, target=2)
        assert menu["selected"] == 2
        native("Escape")
        wait(lambda:"│ >" in screen())
        type_command("fixture question")
        if args.approval:
            menu = card("Run this command?")
            menu = position(menu, target=2)
            assert menu["selected"] == 2 and "$ printf fixture" in menu["summary"]
            assert not model.answers and "Run this command?" in screen()
            print("Real Kimi approval positioned at Reject and left pending", flush=True)
            return
        menu = card("Which color?")
        assert len(menu["choices"]) == 4
        if args.multi:
            selection = [False, True, True, False]
            menu = position(menu, checked=selection)
            assert menu["navigation"]["checked"] == selection
        else:
            menu = position(menu, target=1)
            assert menu["selected"] == 1
        assert not model.answers
        assert "Which color?" in screen()
        if args.multi:
            native("Tab")
        else:
            native("Enter")
        wait(lambda:"Review" in screen() or "Submit answers" in screen())
        native("Enter")
        answer = wait(lambda:model.answers)
        content = json.dumps(answer, ensure_ascii=False)
        assert "Green" in content and ("Orange" in content) == args.multi, content
        print(f"Kimi {args.cols} columns, multi={args.multi}: native confirmation returned the expected answer", flush=True)
    finally:
        fixture.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--federated", action="store_true", help="route through a second service over loopback HTTP")
    parser.add_argument("--browser-width", type=int, choices=[390, 768, 834, 900, 1024, 1180, 1440])
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--approval", action="store_true")
    parser.add_argument("--multi", action="store_true")
    parser.add_argument("--cols", type=int, default=95)
    args = parser.parse_args()
    args.binary = str(Path(args.binary).resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="tw-private-kimi-") as temp:
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
            model.answers, model.multi, model.approval = [], args.multi, args.approval
            threading.Thread(target=model.serve_forever, daemon=True).start()
            try:
                run(args, Path(temp), model)
            finally:
                model.shutdown()
