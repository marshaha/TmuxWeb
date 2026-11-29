"""A private shell restarts real Kimi with the same menu and the same tmux pane ID."""
import argparse
import hashlib
from pathlib import Path
import shlex
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from terminal_owner import PrivateTerminal, wait
import terminal_selection


def run(binary, root):
    cfg = root/".kimi-code"
    cfg.mkdir()
    (cfg/"config.toml").write_text('default_model="fixture"\n[providers.fixture]\ntype="openai"\n'
        'base_url="http://127.0.0.1:1/v1"\napi_key="fixture"\n[models.fixture]\nprovider="fixture"\n'
        'model="fixture"\nprotocol="openai"\nmax_context_size=32768\n')
    env = {"HOME":str(root), "KIMI_CODE_HOME":str(cfg), "TMPDIR":str(root), "LANG":"C.UTF-8",
           "TERM":"xterm-256color", "PATH":"/usr/bin:/bin", "PS1":"fixture$ ", "KIMI_CODE_NO_AUTO_UPDATE":"1",
           "HTTP_PROXY":"http://127.0.0.1:1", "HTTPS_PROXY":"http://127.0.0.1:1", "NO_PROXY":"127.0.0.1,localhost"}
    t = PrivateTerminal(root, env, ["/bin/bash", "--noprofile", "--norc"], "kimi", 105, worker=True)
    try:
        sink = root/"neighbor"
        t.command("split-window", "-d", "-t", t.pane, "-l", "4", "stty raw -echo && cat >"+shlex.quote(str(sink)))
        wait(sink.exists)
        wait(lambda:"fixture$" in t.screen())
        shell = t.command("display-message", "-p", "-t", t.pane, "#{pane_pid} #{pane_current_command}")
        def returned():
            return t.command("display-message", "-p", "-t", t.pane, "#{pane_pid} #{pane_current_command}") == shell
        def notice():
            return t.app.get(t.base+"/tail?color=1").json().get("cursor_menu_notice") or {}
        def exit_trust():
            t.native("Down")
            wait(lambda:"❯ Exit" in t.screen())
            t.native("Enter")
            wait(returned)
            wait(lambda:t.screen().rstrip().endswith("fixture$"))
        t.type_command("clear; "+shlex.quote(binary))
        first = t.card("Trust this folder?")
        stamp = first["navigation"]
        initial = {"state":stamp["state"], "snapshot":stamp["snapshot"], "target":1}
        def refused():
            assert t.app.post(t.base+"/position", json=initial).status_code == 409
        frame = t.command(*terminal_selection.cursor_frame_args(t.pane, foreground=True))
        pane_pid = shell.split()[0]
        sampled = terminal_selection.inspect(frame, t.pane, pane_pid, "kimi", owner=True)
        saved_command = terminal_selection.guarded_key_args(sampled, "Down")
        t.command("set-window-option", "-t", t.pane, "synchronize-panes", "on")
        assert t.command(*saved_command).strip() == "refused"
        assert "❯ Trust and continue" in t.screen()
        refused()
        wait(lambda:"单独输入" in notice().get("navigation_note",""))
        assert sink.read_bytes() == b""
        t.command("set-window-option", "-t", t.pane, "synchronize-panes", "off")
        t.command("copy-mode", "-t", t.pane)
        refused()
        t.command("send-keys", "-X", "-t", t.pane, "cancel")
        first = t.card("Trust this folder?")
        stamp = first["navigation"]
        initial.update(state=stamp["state"], snapshot=stamp["snapshot"])
        exit_trust()
        screen = t.screen()
        refused()
        assert t.screen() == screen
        t.type_command(shlex.quote(binary))
        wait(lambda:"重复菜单" in notice().get("navigation_note",""))
        refused()
        exit_trust()
        t.type_command("clear; "+shlex.quote(binary))
        # Restart twice from the same cleared viewport, isolating process identity
        # from dimensions, historical menu rows and rotation of the signed ticket.
        first = t.card("Trust this folder?")
        stamp = first["navigation"]
        initial.update(state=stamp["state"], snapshot=stamp["snapshot"])
        exit_trust()
        t.type_command("clear; "+shlex.quote(binary))
        second = t.card("Trust this folder?")
        assert first["choices"] == second["choices"] and first["selected"] == second["selected"]
        assert first["navigation"]["identity"] != second["navigation"]["identity"]
        secret = hashlib.sha256(b"terminal-position:test-secret").digest()
        assert terminal_selection.accepts(secret, t.pane, stamp["state"], stamp["snapshot"]), "fixture ticket expired"
        refused()
        assert t.position(second, target=1)["selected"] == 1
        assert sink.read_bytes() == b""
        # Let Kimi finish its own session writes before removing the test HOME.
        t.native("Enter")
        wait(returned)
        wait(lambda:t.screen().rstrip().endswith("fixture$"))
        print("Real Kimi restart, copy mode, duplicate history and synchronized panes verified", flush=True)
    finally:
        t.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="tw-kimi-safety-") as directory:
        run(str(Path(args.binary).resolve(strict=True)), Path(directory))
