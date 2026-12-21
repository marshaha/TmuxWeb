"""Content-addressed, stdlib-only sleep owner for SSH nodes without TmuxWeb."""
from functools import lru_cache
import hashlib
from io import BytesIO
from pathlib import Path
import shlex
import re
import zipfile


@lru_cache(maxsize=2)
def archive(snapshots=False):
    root = Path(__file__).resolve().parent.parent
    sources = ["terminal_selection.py", "transcript_reader.py", "agent_prompts.py", "tmuxweb/__init__.py",
               "tmuxweb/hermes_sleep.py", "tmuxweb/kimi_presence.py", "tmuxweb/snapshot_identity.py",
               "tmuxweb/sleep_owner.py", "tmuxweb/sleep_probe.py", "tmuxweb/hibernation.py",
               "tmuxweb/pane_restart.py", "tmuxweb/harness_maintenance.py", "tmuxweb/agent_status.py"]
    sources += [str(p.relative_to(root)) for p in sorted((root / "providers").glob("*.py"))]
    if snapshots:
        sources += ["tmuxweb/snapshots.py", "tmuxweb/sleep_bundle.py"]
    data = BytesIO()
    with zipfile.ZipFile(data, "w") as package:
        for name in sources:
            package.writestr(zipfile.ZipInfo(name), (root / name).read_bytes(), zipfile.ZIP_DEFLATED)
        if snapshots:
            # A resumed CLI outlives the temporary snapshot runner.
            package.writestr(zipfile.ZipInfo("tmuxweb/owner.pyz"), archive()[1])
        package.writestr(zipfile.ZipInfo("__main__.py"),
                         "from tmuxweb.snapshots import main\nmain()\n" if snapshots else
                         "from tmuxweb.sleep_probe import main\nmain()\n")
    body = data.getvalue()
    return hashlib.sha256(body).hexdigest(), body


_INSTALL = """import hashlib, os, sys, tempfile
from pathlib import Path
if sys.version_info < (3, 9): sys.exit(78)
root = Path.home()/'.local/share/tmuxweb/sleep'
root.mkdir(parents=True, mode=0o700, exist_ok=True)
if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077: sys.exit(2)
sha = sys.argv[1]
path = root/(sha+'.pyz')
if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
    data = sys.stdin.buffer.read()
    if hashlib.sha256(data).hexdigest() != sha: sys.exit(2)
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as f:
        f.write(data)
        temp = f.name
    os.replace(temp,path)
print(path)
"""


def install(runner):
    sha, data = archive()
    proc = runner.run("python3 -I -c " + shlex.quote(_INSTALL) + " " + sha,
                      input_bytes=data, timeout=12)
    if proc.returncode in (78, 127):
        return None
    path = proc.stdout.decode().strip()
    if proc.returncode or not Path(path).is_absolute() or Path(path).name != sha + ".pyz" or "\n" in path:
        raise RuntimeError("unable to install native sleep owner on this host")
    return path


def invoke(runner, pane, action, *args):
    import json
    sha = pane.get("sleep_build") or archive()[0]
    if not re.fullmatch(r"[a-f0-9]{64}", sha):
        raise ValueError("invalid sleep owner archive")
    # Existing Kimi supervisors speak the same socket protocol. Use the
    # controller's current probe without replacing the running supervisor.
    current = archive()[0]
    upgrade = (action in ("park", "wake") and pane.get("sleep_owner") == "kimi"
               and pane.get("sleep_controller") and pane["sleep_controller"] == runner.host.get("id")
               and sha != current)
    if upgrade:
        sha = current
    path = '"$HOME/.local/share/tmuxweb/sleep/' + sha + '.pyz"'
    command = 'python3 -I ' + path + ' ' + shlex.join([action, pane["pane_id"], str(pane["pane_pid"]), *map(str,args)])
    if upgrade:
        command = "test -f " + path + " || exit 78; " + command
    proc = runner.run(command, timeout=12)
    if upgrade and proc.returncode == 78 and install(runner):
        proc = runner.run(command, timeout=12)
    if proc.returncode:
        raise RuntimeError("远程休眠管理程序无法核对此窗格")
    return json.loads(proc.stdout)

def input_guard(pane_id):
    """Guard raw remote writes even when their caller has no pane listing."""
    target = shlex.quote(pane_id)
    return (f'm=$(${{TMUX_BIN:-tmux}} display-message -p -t {target} '
            '"#{@tmuxweb_sleep}|#{@tmuxweb_sleep_build}|#{pane_pid}") || exit 1; '
            'case "$m" in kimi/*|hermes/*) rest=${m#*|}; b=${rest%|*}; p=${rest##*|}; '
            'case "$b" in ""|*[!0-9a-f]*) exit 1 ;; esac; '
            f'python3 -I "$HOME/.local/share/tmuxweb/sleep/$b.pyz" input-guard {target} "$p" || exit 1 ;; esac; ')
