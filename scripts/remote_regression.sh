#!/usr/bin/env bash
# Run the regression suites on a bigger machine, many groups at once.
#
#   scripts/remote_regression.sh [--host user@host] [--jobs N] [--browser SUITE]... [--all-browsers]
#
# The current worktree (tracked and new files, nothing ignored) is copied to
# ~/.local/share/tmuxweb-regression/src on the host and tested there by
# scripts/test_parallel.py, each group in its own disposable copy, HOME and
# tmux server. Nothing on the host's own installation is read or changed.
#
# The host needs, once:
#   - a Python with the project's packages (default: the venv of its TmuxWeb checkout)
#   - node (default: the newest under ~/.hermes/tools, else PATH)
#   - for browser suites: playwright in ~/.local/share/tmuxweb-regression/pylib
#     (pip install --target ... playwright) and its Chromium in ~/.cache/ms-playwright
set -euo pipefail
host=""; jobs=24; browsers=(); all=0
while [ $# -gt 0 ]; do
  case "$1" in
    --host) host=$2; shift 2;;
    --jobs) jobs=$2; shift 2;;
    --browser) browsers+=("$2"); shift 2;;
    --all-browsers) all=1; shift;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done
cd "$(dirname "$0")/.."
if [ -z "$host" ]; then
  host=$(python3 - <<'PY'
import json, os
nodes = json.load(open(os.path.expanduser("~/.config/tmuxweb-release/fleet.json")))["nodes"]
print(next(node["ssh"] for node in nodes if node.get("ssh")))
PY
)
fi
if [ "$all" = 1 ]; then
  while IFS= read -r name; do browsers+=("$name"); done < <(
    ls tests/browser | sed -n 's/\.py$//p' | grep -v -e fixture -e '^_' | sort)
fi
case "$jobs" in ''|*[!0-9]*) echo "--jobs needs a number" >&2; exit 2;; esac
flags=""
for name in "${browsers[@]}"; do
  case "$name" in *[!A-Za-z0-9_]*) echo "bad suite name: $name" >&2; exit 2;; esac
  flags="$flags --browser $name"
done
ssh_do() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" "$@"; }

echo "Copying the worktree to $host"
python3 - <<'PY' | ssh_do 'set -e; d=$HOME/.local/share/tmuxweb-regression; rm -rf "$d/src"; mkdir -p "$d/src"; tar -xzf - -C "$d/src"; cd "$d/src"; git init -q . 2>/dev/null'
import os, subprocess, sys, tarfile
names = subprocess.check_output(["git", "ls-files", "-co", "--exclude-standard", "-z"]).split(b"\0")
with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz", compresslevel=3) as archive:
    for name in sorted(set(filter(None, names))):
        path = os.fsdecode(name)
        if os.path.isfile(path) and not os.path.islink(path):
            archive.add(path)
PY

ssh_do "JOBS=$jobs FLAGS='$flags' bash -s" <<'REMOTE'
set -e
d=$HOME/.local/share/tmuxweb-regression
python=${TMUXWEB_REMOTE_PYTHON:-$HOME/workspace/TmuxWeb/.venv/bin/python}
node_dir=$(ls -d "$HOME"/.hermes/tools/node-*/bin 2>/dev/null | sort -V | tail -1)
[ -n "$node_dir" ] && PATH="$node_dir:$PATH"
command -v node >/dev/null || { echo "node not found on the host" >&2; exit 2; }
unset TMUX TMUX_PANE
export PATH PYTHONPATH="$d/pylib" PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright"
cd "$d/src"
status=0
"$python" scripts/test_parallel.py --jobs "$JOBS" $FLAGS > "$d/last.log" 2>&1 || status=$?
# Every regression also probes the free translation providers.
echo "Free translation provider connectivity:"
"$python" scripts/check_translate_free.py || status=1
grep -v -e 'cloned an empty repository' -e DeprecationWarning -e 'import TestClient' "$d/last.log"
logs=$(sed -n 's/^Logs: //p' "$d/last.log")
for label in $(sed -n 's/^\([a-z0-9_-]*\): exit=[1-9][0-9]*,.*/\1/p' "$d/last.log"); do
  echo; echo "===== $label (last lines of $logs/$label.log)"
  grep -v -e DeprecationWarning -e ResourceWarning -e '^  warn' "$logs/$label.log" | tail -40
done
exit $status
REMOTE
