# Headless Noise core (vendor)

`worker.mjs` talks to Muse's Noise ingress through a vendored core
placed in this directory as `index.cjs` (or pointed to by
`MUSE_HEADLESS_CORE`). The core is **not in this commit**: the only
available copy lives outside the repo and its provenance/licence
have not been confirmed for redistribution, so vendoring it needs
the owner's explicit go-ahead. Until then the worker answers
`pre_send/core_missing` and the daemon falls back to the hook path
— headless stays off by default and nothing breaks.

## Adapter contract

`index.cjs` must export `createClient({credential, ingressHost,
proxy})` returning (or resolving to) an object with:

| method | meaning |
|---|---|
| `connect()` | establish the Noise session to `ingressHost` (must be `hatch.metaaivm.com`; the worker enforces this before calling) |
| `history(chatId)` | `chat.history`: array of `{id, role, text, complete?}` in order |
| `sendMessage(chatId, text)` | deliver one user turn into the side chat. Throw with `error.phase = "pre_send"` (or `error.preSend = true`) **only** when the prompt provably never left this machine; any other throw is treated as post-send and the daemon will not fall back |
| `probe()` (optional) | read-only auth/connection check → `{state, detail}` |
| `close()` | tear the session down |

Rules for whoever vendors the core:

- Strip every credential, account file, session export and test
  fixture that carries real material. Code only.
- No default proxy, host or account baked in; all of it arrives via
  the factory argument / environment.
- Keep the dependency list explicit (`package.json` here) and pin
  versions; the daemon host installs with `npm ci` in this dir.
- Record upstream source + commit in this file when vendoring.
