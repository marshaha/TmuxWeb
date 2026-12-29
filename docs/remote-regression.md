# Regression on a larger machine

`scripts/remote_regression.sh` copies the current worktree to another machine
and runs the Python, Node and browser suites there, many groups at once. On a
48-core host the 1600 Python cases and the Node tests finish in about a minute
and a half, several times faster than the single-core release controller.

```bash
scripts/remote_regression.sh                      # Python and Node, 24 groups
scripts/remote_regression.sh --jobs 32 --browser dsh_manage --browser bot_share
scripts/remote_regression.sh --all-browsers       # every suite in tests/browser
```

`--host user@host` names the machine. Without it the first SSH node of
`~/.config/tmuxweb-release/fleet.json` is used.

The copy holds tracked and new files and nothing that `.gitignore` excludes.
It goes to `~/.local/share/tmuxweb-regression/src` on the host and replaces the
previous copy. `scripts/test_parallel.py` then gives every group its own copy,
HOME and tmux server under the host's temporary directory, so the host's own
TmuxWeb installation, tmux sessions and configuration are neither read nor
changed. The output ends with one line per group and, for a failing group, the
last lines of its log. The exit status is non-zero when any group failed.
Every run also probes the free translation providers
(`scripts/check_translate_free.py`): one line per provider, and the run
fails when the default fallback provider (google2) is unreachable.

## What the host needs

- A Python with the project's packages. Default: `.venv` of the host's TmuxWeb
  checkout at `~/workspace/TmuxWeb`; set `TMUXWEB_REMOTE_PYTHON` on the host to
  use another.
- `node`: the newest under `~/.hermes/tools/node-*`, else the one on PATH.
- For browser suites, Playwright outside the production environment:

  ```bash
  ~/workspace/TmuxWeb/.venv/bin/python -m pip install \
      --target ~/.local/share/tmuxweb-regression/pylib playwright==1.58.0
  ```

  with the matching Chromium in `~/.cache/ms-playwright` (1.58.0 uses
  `chromium_headless_shell-1208`).

This run is a fast check before a release. `scripts/publish_release.sh` still
runs its own tests on the controller before it packages anything.
