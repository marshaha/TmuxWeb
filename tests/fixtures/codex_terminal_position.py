"""Check the real Codex model, reasoning and permission pickers on a private tmux socket."""
import argparse
import http.server
import json
import threading
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from terminal_owner import PrivateTerminal, wait


class ResponsesFixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        has_command = any(tool.get("name") == "exec_command" for tool in data.get("tools", []))
        if has_command:
            self.server.requests += 1
            self.server.answers.extend(item.get("output") for item in data.get("input", [])
                if isinstance(item, dict) and item.get("type") == "function_call_output" and item.get("call_id") == "call_fixture")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(name, **body):
            frame = {"type":name, **body}
            self.wfile.write(("event: " + name + "\ndata: " + json.dumps(frame) + "\n\n").encode())

        response = {"id":"resp_fixture", "object":"response", "created_at":1, "model":"fixture",
                    "output":[], "status":"in_progress"}
        event("response.created", response=response)
        if has_command and self.server.requests == 1:
            name = "exec_command"
            args = {"cmd":"printf fixture", "sandbox_permissions":"require_escalated",
                    "justification":"Print the local fixture marker?"}
            if self.server.questions:
                name = "request_user_input"
                spec = [("color","Fixture colors?",["Blue","Green","Orange"]), ("engine","Fixture engine?",["local","remote"])]
                args = {"questions":[{"header":key.title(), "id":key, "question":title,
                         "options":[{"label":v, "description":v+" description."} for v in labels]}
                         for key, title, labels in spec[:self.server.questions]]}
            item = {"type":"function_call", "id":"fc_fixture", "call_id":"call_fixture",
                    "name":name, "arguments":json.dumps(args)}
            event("response.output_item.added", output_index=0, item={**item, "arguments":""})
            event("response.function_call_arguments.delta", output_index=0, item_id=item["id"], delta=item["arguments"])
            event("response.output_item.done", output_index=0, item=item)
            response["output"] = [item]
        response["status"] = "completed"
        event("response.completed", response=response)


def run(args, root, server):
    config = root / ".codex"
    config.mkdir()
    (config / "config.toml").write_text(
        'model="fixture"\nmodel_provider="fixture"\n[model_providers.fixture]\nname="fixture"\n'
        f'base_url="http://127.0.0.1:{server.server_port}/v1"\nwire_api="responses"\nrequires_openai_auth=false\n')
    binary = Path(args.binary).resolve(strict=True)
    env = {"HOME":str(root), "CODEX_HOME":str(config), "PATH":str(binary.parent)+":/usr/local/bin:/usr/bin:/bin",
           "TMPDIR":str(root), "TERM":"xterm-256color", "LANG":"C.UTF-8", "HTTP_PROXY":"http://127.0.0.1:1",
           "HTTPS_PROXY":"http://127.0.0.1:1", "NO_PROXY":"127.0.0.1,localhost"}
    argv = [str(binary), "--no-alt-screen", "--ask-for-approval", "on-request", "--sandbox", "read-only"]
    fixture = PrivateTerminal(root, env, argv, "codex", args.cols, worker=args.worker, browser_width=args.browser_width, federated=args.federated)
    try:
        wait(lambda:"Do you trust the contents" in fixture.screen())
        fixture.native("Enter")  # initial trust of this disposable directory
        wait(lambda:"/model to change" in fixture.screen() and "› " in fixture.screen())
        if args.questions:
            fixture.type_command("/plan")
            # The slash-command completion list also contains "Plan mode". Wait
            # for Codex's actual mode-change notice before populating the editor.
            def in_plan():
                screen = " ".join(fixture.screen().split())
                return "for Plan mode." in screen and "› /plan" not in screen
            try:
                wait(in_plan, timeout=3)
            except AssertionError:
                if not any(line.strip() == "› /plan" for line in fixture.screen().splitlines()):
                    raise
                fixture.native("Enter")
                wait(in_plan)
            fixture.type_command("Ask fixture questions")
            first = fixture.card("Fixture colors?")
            fixture.native("Tab")
            wait(lambda:"tab or esc to clear notes" in fixture.screen())
            wait(lambda:not fixture.app.get(fixture.base+"/tail?color=1").json().get("cursor_menu_notice"))
            fixture.native("Escape")
            first = fixture.card("Fixture colors?")
            assert fixture.position(first, target=1)["selected"] == 1 and not server.answers
            fixture.native("Enter")
            if args.questions == 2:
                second = fixture.card("Fixture engine?")
                assert fixture.position(second, target=1)["selected"] == 1 and not server.answers
                fixture.native("Enter")
            wait(lambda:server.answers)
            assert "Green" in json.dumps(server.answers)
            if args.questions == 2:
                assert "remote" in json.dumps(server.answers)
            print("Real Codex question highlights and terminal-confirmed answers verified", flush=True)
            return
        fixture.type_command("/model")
        menu = fixture.card("Select Model and Effort")
        menu = fixture.position(menu, target=1)
        assert menu["selected"] == 1 and "Select Model and Effort" in fixture.screen()
        model = menu["choices"][1].split()[0]
        fixture.native("Enter")
        effort = fixture.card("Select Reasoning Level for " + model)
        index = 0 if effort["selected"] else 1
        assert fixture.position(effort, target=index)["selected"] == index
        fixture.native("Escape")
        wait(lambda:"Select Model and Effort" in fixture.screen())
        fixture.native("Escape")
        wait(lambda:"Select Model and Effort" not in fixture.screen())
        fixture.type_command("/permissions")
        menu = fixture.card("Update Model Permissions")
        final = fixture.position(menu, target=1)
        assert final["selected"] == 1 and final["choices"] == menu["choices"]
        assert "Update Model Permissions" in fixture.screen()
        fixture.native("Escape")  # close without applying a permission policy
        if args.approval:
            wait(lambda:"Update Model Permissions" not in fixture.screen())
            fixture.type_command("Fixture permission request")
            menu = fixture.card("Would you like to run the following command?")
            assert "$ printf fixture" in menu["summary"]
            index = len(menu["choices"])-1
            assert fixture.position(menu, target=index)["selected"] == index
            assert server.requests == 1 and "Would you like to run the following command?" in fixture.screen()
            print("Real Codex command approval positioned at rejection and left pending", flush=True)
        print(f"Real Codex {args.cols} columns, three pickers verified", flush=True)
    finally:
        fixture.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--cols", type=int, default=105)
    parser.add_argument("--questions", type=int, choices=(1, 2))
    parser.add_argument("--approval", action="store_true")
    parser.add_argument("--federated", action="store_true", help="route through a second service over loopback HTTP")
    parser.add_argument("--browser-width", type=int, choices=[390, 768, 834, 900, 1024, 1180, 1440])
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="tw-private-codex-") as root:
        with http.server.ThreadingHTTPServer(("127.0.0.1",0), ResponsesFixture) as server:
            server.requests = 0
            server.answers, server.questions = [], args.questions
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                run(args, Path(root), server)
            finally:
                server.shutdown()
