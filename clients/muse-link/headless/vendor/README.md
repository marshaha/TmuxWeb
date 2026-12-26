# Headless Noise core (vendored)

Vendored 2026-12-26 with the owner's explicit go-ahead, from the
owner-supplied `muse-side-chat-internal-2026-12-26` package.
**Code only** — no credentials, account files, session exports or
fixtures. Files: `muse-side-chat.js`, `node-noise-gateway.cjs`,
`lib/noise-xx.cjs`, `lib/noise-protocol.cjs`, `muse-session.cjs`,
`muse-client-metadata.cjs`, `muse-vm.cjs`. `index.cjs` is the
TmuxWeb adapter implementing the worker contract below.
Dependencies are pinned in `package.json`/`package-lock.json`;
the daemon host installs with `npm ci` in this directory
(`node_modules/` is gitignored). No default proxy/host/account is
baked in — all of it arrives via the factory argument.

## Adapter contract

`index.cjs` exports `createClient({credential, ingressHost, proxy})`
returning:

| method | meaning |
|---|---|
| `connect()` | Noise session to `ingressHost` (worker pins `hatch.metaaivm.com`); sleeping-VM HTTP 502 with cookies present → wake + token refresh + one retry |
| `history(chatId)` | `chat.history` events with stable `id`s, in order |
| `sendMessage(chatId, text)` | one native user turn; validation errors carry `phase:"pre_send"`, anything ambiguous stays post-send (daemon must not fall back) |
| `createSideChat(text)` | new side chat via fresh session UUID |
| `listSideChats()` | `sessions.list` filtered to non-primary threads, raw rows |
| `probe()` | `vm.health` → `{state, detail}` |
| `close()` | tear down, wipe in-memory tokens |

Credential shapes: account bundle `{accountId, gatewayUrl, vmId,
nodeId, accessToken, notaryToken?}` or session export
`{kind:"muse-session-export", accountId, cookies,
gateway:{gatewayUrl, vmId}, nodeId?}` (snake_case accepted,
optionally nested under `credential.account`). Cookie bundles
refresh short-lived gateway tokens in memory only — nothing is
written to disk. Gateway host must be `*.metaaivm.com`.
