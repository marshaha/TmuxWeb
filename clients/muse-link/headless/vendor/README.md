# Headless Noise core (vendored)

Vendored 2026-12-26 with the owner's explicit go-ahead, from the
owner-supplied `muse-side-chat-internal-2026-12-26` package;
attachment support re-vendored the same day from
`muse-side-chat-internal-attachments-2026-12-26` (only the
attachment increments: `muse-attachments.cjs` added,
`muse-side-chat.js` gained `prepareAttachments` dispatch,
`node-noise-gateway.cjs` gained the `fs.write`/`fs.stat`/
`fs.rename`/`fs.delete` routes — local whitelist/adapter code in
`index.cjs` untouched). **Code only** — no credentials, account
files, session exports or fixtures. Files: `muse-side-chat.js`,
`muse-attachments.cjs`, `node-noise-gateway.cjs`,
`lib/noise-xx.cjs`, `lib/noise-protocol.cjs`, `muse-session.cjs`,
`muse-client-metadata.cjs`, `muse-vm.cjs`. `index.cjs` is the
TmuxWeb adapter implementing the worker contract below.
Dependencies are pinned in `package.json`/`package-lock.json`;
the daemon host installs with `npm ci` in this directory
(`node_modules/` is gitignored). No default proxy/host/account is
baked in — all of it arrives via the factory argument.

Headless login re-vendored 2026-12-27 from
`muse-side-chat-internal-headless-2026-12-27` (owner-supplied, code
only): `muse-headless-login.cjs` + its test (upstream muse-cli
reconnect tests dropped -- the CLI is not vendored) and
`chrome-muse-session-exporter/exporter.js`, keeping the exporter's
relative path so the require is unchanged.  One local divergence:
the login result also carries `nodeId` (the exporter drops it; the
adapter below requires it and a fresh login has no account bundle
to merge from).  `playwright-core` is pinned in
`package.json`/`package-lock.json`; the browser binary itself is
not vendored -- the server resolves a Playwright-cache Chromium or
system Chrome (see `plugins/muse/headless_login.py`).  The server
drives it through `../login-worker.mjs` (identifier/OTP on stdin,
stage/need_otp/done/error JSON lines on stdout).

Main-chat support re-vendored 2026-12-27 from the owner-supplied
`muse-side-chat-internal-headless-2026-12-27` update (code only;
account/session files in the package were not read or copied):
`muse-side-chat.js` gained `listChats()` (main + side) and
`sendChat()` accepting the main chat ack (`is_primary:true,
is_thread:false`); `listSideChats()`/`sendSideChat()` remain as
side-only aliases.  The local `includePrimary` list option is
retired -- the adapter calls `listChats()` and the worker tags
rows `kind: main/side`.  `muse-headless-login.cjs` in that package
predates the local `nodeId` divergence above and was not taken.

## Adapter contract

`index.cjs` exports `createClient({credential, ingressHost, proxy})`
returning:

| method | meaning |
|---|---|
| `connect()` | Noise session to `ingressHost` (worker pins `hatch.metaaivm.com`); sleeping-VM HTTP 502 with cookies present → wake + token refresh + one retry |
| `history(chatId)` | `chat.history` events with stable `id`s, in order |
| `sendMessage(chatId, text, attachments?)` | one native user turn in a main or side chat (core `sendChat` accepts the main chat's non-thread ack); `attachments` are staged local files `[{path, filename, mime, kind?}]` (small ones inline, large/HEIC via `fs.write` + `file_ref`); attachment preparation and validation errors carry `phase:"pre_send"`, anything ambiguous stays post-send (daemon must not fall back) |
| `createSideChat(text, attachments?)` | new side chat via fresh session UUID |
| `listChats()` | `sessions.list` filtered to main chat (`is_primary:true, is_thread:false`) + side chats (threads), raw rows; worker tags `kind: main/side` |
| `probe()` | `vm.health` → `{state, detail}` |
| `close()` | tear down, wipe in-memory tokens |

Credential shapes: account bundle `{accountId, gatewayUrl, vmId,
nodeId, accessToken, notaryToken?}` or session export
`{kind:"muse-session-export", accountId, cookies,
gateway:{gatewayUrl, vmId}, nodeId?}` (snake_case accepted,
optionally nested under `credential.account`). Cookie bundles
refresh short-lived gateway tokens in memory only — nothing is
written to disk. Gateway host must be `*.metaaivm.com`.
