"""Exercise the installed Claude Code model picker without contacting a model provider."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import time
import threading
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from claude_model import Model
from terminal_owner import PrivateTerminal, wait


def run(args, root, server):
    config = root / ".claude"
    config.mkdir()
    key = "sk-ant-local-test-fixture-client"
    (root / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding":True, "theme":"dark",
                                          "customApiKeyResponses":{"approved":[key[-20:]], "rejected":[]}}))
    (config / ".claude.json").write_bytes((root / ".claude.json").read_bytes())
    env = {"HOME":str(root), "PATH":"/usr/local/bin:/usr/bin:/bin", "TERM":"xterm-256color",
           "LANG":"C.UTF-8", "TMPDIR":str(root), "ANTHROPIC_API_KEY":key, "ANTHROPIC_BASE_URL":f"http://127.0.0.1:{server.server_port}",
           "HTTP_PROXY":"http://127.0.0.1:1", "HTTPS_PROXY":"http://127.0.0.1:1", "NO_PROXY":"127.0.0.1,localhost",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC":"1", "DISABLE_AUTOUPDATER":"1"}
    fixture = PrivateTerminal(root, env, [str(Path(args.binary).resolve(strict=True))], "claude",
                              args.cols, worker=args.worker, browser_width=args.browser_width, federated=args.federated)
    try:
        wait(lambda:"Quick safety check" in fixture.screen())
        time.sleep(1.1)
        if "❯ No, exit" in fixture.screen():
            fixture.native("Down")
        wait(lambda:"❯ Yes, I trust this folder" in fixture.screen())
        time.sleep(.5)
        fixture.native("Enter")
        try:
            wait(lambda:"API Usage Billing" in fixture.screen() and "❯" in fixture.screen())
        except AssertionError as exc:
            raise AssertionError(fixture.screen()) from exc
        fixture.type_command("/model")
        menu = fixture.card("Select model")
        target = 1 if menu["selected"] != 1 else 2
        after = fixture.position(menu, target=target)
        assert after["selected"] == target and menu["choices"] == after["choices"]
        assert "Enter to save" in fixture.screen()
        fixture.native("Escape")
        wait(lambda:"Enter to save" not in fixture.screen())
        fixture.type_command("Ask fixture question")
        form = fixture.card("Fixture colors?")
        if args.multi:
            desired = [True, True, False, False]
            assert fixture.position(form, checked=desired)["navigation"]["checked"] == desired
            assert "Submit" in fixture.screen()
        else:
            assert fixture.position(form, target=1)["selected"] == 1
            assert "❯ 2. Green" in fixture.screen()
        assert not server.tool_results and "Fixture colors?" in fixture.screen()
        print("Real Claude Code model picker and question verified, answer pending native confirmation", flush=True)
    finally:
        fixture.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--cols", type=int, default=105)
    parser.add_argument("--multi", action="store_true")
    parser.add_argument("--federated", action="store_true", help="route through a second service over loopback HTTP")
    parser.add_argument("--browser-width", type=int, choices=[390, 768, 834, 900, 1024, 1180, 1440])
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="tw-private-claude-") as root:
        with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
            server.tool_results = []
            server.question = {"questions":[{"question":"Fixture colors?", "header":"Colors", "multiSelect":args.multi,
                               "options":[{"label":v, "description":v+" description"} for v in ("Blue", "Green", "Orange")]}]}
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                run(args, Path(root), server)
            finally:
                server.shutdown()
