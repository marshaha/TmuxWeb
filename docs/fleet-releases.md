# Local fleet releases

Ubuntu drives the release and reaches the second installation through SSH. The release command uses each installation's existing `scripts/run_service.sh` supervisor and login configuration. Configure the controller's private `~/.config/tmuxweb-release/fleet.json` with a `nodes` array. Each node has a unique `name`, an absolute checkout `root` and, for a remote node, an SSH destination in `ssh`.

Update `VERSION` and `CHANGELOG.md`. Sync the intended files into the isolated `/tmp/tw-review` worktree. Include added files and remove intentionally deleted files from the copy. The local node in the fleet configuration supplies the baseline checkout and its Python virtual environment. Override with `TMUXWEB_BASELINE` or `TMUXWEB_TEST_PYTHON` when needed. Put the project's Python and Node on PATH and make the Playwright installation available to the test environment. The controller can keep Playwright and its Node binary in `~/.local/share/tmuxweb-release/test-tools/python` and the matching browser binaries in the adjacent `browsers` directory. The publisher loads them before it isolates HOME. From the maintenance checkout, run:

```bash
scripts/publish_release.sh --browser terminal_keyboard web/index.html web/assets/console-base.css
```

The checks are heavy for a small controller. `TMUXWEB_TEST_HOST=user@host` in front of the command runs them
on that machine instead: the tested tree is copied to a temporary directory there, the same Python, Node and
browser commands run in a disposable HOME, and the logs come back to be verified here. The host needs what
`scripts/remote_regression.sh` needs (see `docs/remote-regression.md`).


Pass all changed files intended for the release, including updated tests. Repeat `--browser` for additional UI checks. VERSION and CHANGELOG.md are included automatically. The script runs the Python and Node suites with a temporary HOME, isolated tmux socket directory, and a PATH containing the selected Python, Node, and system utilities. Set `TMUXWEB_TEST_PATH` if a fixture needs additional utilities. Browser suites must pass at 1440, 1180, 1024, 900, 834, 768 and 390 px. It compares the selected source files with the test copy, builds the package, preflights every node, applies the release sequentially, and verifies each booted version and served console. In a managed sandbox the preparation and deployment can run separately using `scripts/release_fleet.py prepare` and `deploy`. Only deployment needs live host access.

Every node retains the archive, file digests, test summary and pre-deployment copies in `~/.local/state/tmuxweb/releases/<version>/`. The controller records the most recent successful rollout in `last-deployment.json` in the releases directory. An interrupted rollout can resume from the original archive. A different build cannot replace an activated numbered release. If preflight stopped before activation, a corrected package can reuse the proposed number. The rejected package is retained in a separate preflight directory. If only release notes differ, merge them and pass each reviewed node copy with `prepare --prior-changelog PATH`. The manifest records the accepted prior digests and rollback restores the node-specific original. Failed health checks initiate rollback. For an operator rollback of the currently installed release, run from each production checkout with its normal service environment:

```bash
set -a
. ./.env
set +a
./.venv/bin/python "$HOME/.local/state/tmuxweb/releases/<version>/release_node.py" rollback
```

The authenticated `/api/version` reports the semantic release and the release-plus-revision marker used by the browser. Reloading a service at the same release keeps the marker stable.

## 项目侧边栏的旧缓存回归（0.50.0 → 0.50.1）

0.50.0 的 Chat、Home 和多窗口页仍引用 `sidebar-toolbar.js?v=3`。该地址有一年的 `immutable` 缓存；回访用户可能拿到缺少 `projectPaneRef` 的旧脚本。点击「项目」时，成员渲染抛出 `window.TmuxSidebar.projectPaneRef is not a function`，画面留下上一次的服务器列表。干净浏览器能正常显示同一批项目。

- **资源校验**　`HomeBoardTests.test_sidebars_use_the_same_scrollable_toolbar` 核对三个页面的 JS、CSS 地址，版本值必须与实际响应内容的哈希一致。
- **浏览器回归**　`tests/browser/home_navigation.py` 给旧地址模拟缺少该方法的脚本，保留其他侧边栏功能。使用带项目成员的模拟服务器，在三页切到「项目」并普通刷新，检查选中状态、项目和成员、服务器树已移除，以及是否出现上述异常。覆盖 1440、1180、1024、900、834、768、390 像素。
- **复现**　在临时测试副本中，把 `web/index.html` 的侧边栏 JS 地址改回 `sidebar-toolbar.js?v=3`，运行下方浏览器用例即可触发旧故障。使用原模板重复运行应通过。GitHub Actions 在 push 和 pull request 时运行这两项检查。

在装有测试依赖及 Playwright Chromium 的隔离副本执行：

```sh
python -m unittest tests.test_home_board.HomeBoardTests.test_sidebars_use_the_same_scrollable_toolbar
python tests/browser/home_navigation.py
```
