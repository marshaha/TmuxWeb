#!/usr/bin/env bash
# Run from the maintenance checkout with an isolated copy already synced to it.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd -P)"
tested="${TMUXWEB_TEST_TREE:-/tmp/tw-review}"
config="${TMUXWEB_FLEET_CONFIG:-$HOME/.config/tmuxweb-release/fleet.json}"
baseline="${TMUXWEB_BASELINE:-}"
if [[ -z "$baseline" ]]; then
  baseline=$(python3 -c 'import json,sys; print(next(n["root"] for n in json.load(open(sys.argv[1]))["nodes"] if not n.get("ssh")))' "$config")
fi
python_bin="${TMUXWEB_TEST_PYTHON:-$baseline/.venv/bin/python}"

tools="${XDG_DATA_HOME:-$HOME/.local/share}/tmuxweb-release/test-tools"
if [[ -x "$tools/python/playwright/driver/node" ]]; then
  export PATH="$tools/python/playwright/driver:$PATH"
  export PYTHONPATH="$tools/python${PYTHONPATH:+:$PYTHONPATH}"
  export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$tools/browsers}"
fi
python_bin="$(command -v "$python_bin")"
node_bin="$(command -v node)"
ui=()
while [[ "${1:-}" == --browser ]]; do
  [[ "$2" =~ ^[a-z_]+$ ]] || { echo "Invalid browser test name" >&2; exit 2; }
  ui+=("$2")
  shift 2
done
[[ $# -gt 0 ]] || { echo "Usage: publish_release.sh [--browser NAME]... FILE..." >&2; exit 2; }
tested="$(cd "$tested" && pwd -P)"
[[ "$tested" == /tmp/* && "$tested" != "$root" && "$tested" != "$(cd "$baseline" && pwd -P)" ]] || exit 2
checks=$(mktemp -d /tmp/tmuxweb-release-checks.XXXXXXXX)
echo "Release checks: $checks"
# TMUXWEB_TEST_HOST=user@host runs the checks on that machine instead of this one (the release controller
# may be a small box). The tested tree is copied there; the same commands run in a disposable HOME and the
# logs come back here, where release_fleet.py reads them as usual. The host needs what
# scripts/remote_regression.sh needs.
test_host="${TMUXWEB_TEST_HOST:-}"
if [[ -n "$test_host" ]]; then
  ssh_do() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$test_host" "$@"; }
  echo "Running the checks on $test_host"
  work=$(ssh_do 'mktemp -d /tmp/tmuxweb-release-src.XXXXXXXX')
  [[ "$work" == /tmp/tmuxweb-release-src.* ]] || { echo "No work directory on $test_host" >&2; exit 2; }
  tar -C "$tested" --exclude=.git --exclude='*.db' --exclude='*.db-*' --exclude=__pycache__ -czf - . \
    | ssh_do "mkdir -p '$work/src' '$work/logs' && tar -xzf - -C '$work/src'"
  status=0
  ssh_do "WORK='$work' SUITES='${ui[*]:-}' bash -s" <<'REMOTE' || status=$?
set -euo pipefail
d=$HOME/.local/share/tmuxweb-regression
python=${TMUXWEB_REMOTE_PYTHON:-$HOME/workspace/TmuxWeb/.venv/bin/python}
node_dir=$(ls -d "$HOME"/.hermes/tools/node-*/bin 2>/dev/null | sort -V | tail -1)
export PYTHONPATH="$d/pylib" PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright"
unset TMUX TMUX_PANE
mkdir "$WORK/home"
export HOME="$WORK/home" TMUX_TMPDIR="$WORK/home"
export PATH="$(dirname "$python"):${node_dir:+$node_dir:}$(getconf PATH)"
cd "$WORK/src"
"$python" -m unittest discover -s tests >"$WORK/logs/python.log" 2>&1
node --test tests/*.test.mjs tests/js/*.test.mjs >"$WORK/logs/node.log" 2>&1
for suite in $SUITES; do
  "$python" "tests/browser/$suite.py" >"$WORK/logs/$suite.log" 2>&1
done
touch "$WORK/logs/PASS"
REMOTE
  ssh_do "tar -C '$work/logs' -czf - ." | tar -xzf - -C "$checks"
  ssh_do "rm -rf '$work'"
  [[ "$status" == 0 ]] || { echo "Checks failed on $test_host; logs in $checks" >&2; exit 1; }
else
test_home=$(mktemp -d /tmp/tmuxweb-release-home.XXXXXXXX)
(
  cd "$tested"
  unset TMUX TMUX_PANE
  export HOME="$test_home" TMUX_TMPDIR="$test_home"
  # Keep the installer dry-run from discovering the operator's interactive CLIs.
  export PATH="$(dirname "$python_bin"):$(dirname "$node_bin"):${TMUXWEB_TEST_PATH:-$(getconf PATH)}"
  "$python_bin" -m unittest discover -s tests >"$checks/python.log" 2>&1
  node --test tests/*.test.mjs tests/js/*.test.mjs >"$checks/node.log" 2>&1
  for suite in "${ui[@]}"; do
    "$python_bin" "tests/browser/$suite.py" >"$checks/$suite.log" 2>&1
  done
  touch "$checks/PASS"
)
fi
options=()
for suite in "${ui[@]}"; do options+=(--browser "$suite"); done
archive=$(python3 "$root/scripts/release_fleet.py" prepare --baseline "$baseline" --tested "$tested" \
          --checks "$checks" "${options[@]}" "$@")
echo "Verified package: $archive"
exec python3 "$root/scripts/release_fleet.py" deploy --config "$config" "$archive"
