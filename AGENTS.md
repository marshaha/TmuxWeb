# TmuxWeb releases

For completed changes to the running application, bump `VERSION` according to SemVer, move the release notes into a matching numbered section in `CHANGELOG.md`, run the isolated checks, then deploy to both configured production nodes in the same task. Report the version, package ID and per-node verification. A request for review only, a deployment pause or an explicit user scope takes precedence.

The local maintenance fleet uses the workflow in [docs/fleet-releases.md](docs/fleet-releases.md). Package the named, tested files. Keep unrelated edits, runtime databases, credentials and uploads out of deployments. Use a fake pane or terminal for interaction tests.

After the isolated checks and deployment verification succeed on all intended nodes, automatically commit the release in the maintenance checkout and push the release branch to GitHub in the same task. The default target is `origin/main`. Follow any explicit user override. Stage only the verified release files and related documentation or repository metadata. Exclude private handovers, runtime data and node-specific edits. Check the staged diff, use a normal fast-forward push, verify the remote commit ID and report it. If verification fails or the remote branch diverges, report the blocker and never force-push.
