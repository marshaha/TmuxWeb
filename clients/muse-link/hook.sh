#!/usr/bin/env bash
# Muse hook detector for muse-link: wake the agent when the daemon has
# dropped a new prompt into inbox/ that has not woken it yet.
#
# Install as a Muse hook script (see README.md). Uses the standard
# HATCH_HOOK_RUNTIME helpers (wake/silent/hook_state_get/hook_state_set);
# the woken-id set lives in hook state, so each prompt wakes exactly once.
# Ids whose inbox file disappeared (job finished + cleaned up) are pruned,
# so a later prompt reusing the same id wakes again.
#
# Side-chat channels: register one hook per channel with
# MUSE_LINK_INBOX_DIR=<home>/channels/<cid>/inbox and
# MUSE_LINK_CHANNEL_ID=<cid> (payload then carries channel_id).
# MUSE_LINK_HOME stays the daemon home either way -- the supervisor
# revive logic below always looks there. Each hook needs its own
# hook id/state, or woken-id sets prune each other.
set -u

RUNTIME="${HATCH_HOOK_RUNTIME:-$HOME/hooks/runtime/hatch_hook_runtime.sh}"
if [[ -f "$RUNTIME" ]]; then
    # shellcheck disable=SC1090
    source "$RUNTIME"
else
    # Minimal fallback so the script also works standalone / in tests.
    _emit() {
        printf '\nHATCH_HOOK_RESULT:{"decision":"%s","reason":%s,"payload":%s}\n' \
            "$1" "$(printf '%s' "${2-}" | jq -Rs .)" "${3:-{\}}"
        exit 0
    }
    silent() { _emit silent "${1-}" "${2-}"; }
    wake() { _emit wake "${1-}" "${2-}"; }
    _state_file() {
        local dir="${HATCH_HOOK_STATE_DIR:-${MUSE_LINK_HOME:-$HOME/workspace/muse-link}/.hook-state}"
        mkdir -p "$dir"
        # Standalone fallback only: a channel hook without an explicit
        # hook id gets its own state file, so main/channel woken-id
        # sets cannot prune each other into re-wake loops.
        local name="${HATCH_HOOK_ID:-muse-link}"
        if [[ -z "${HATCH_HOOK_ID:-}" && "${MUSE_LINK_CHANNEL_ID:-}" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$ ]]; then
            name="muse-link-$MUSE_LINK_CHANNEL_ID"
        fi
        printf '%s/%s.json' "$dir" "$name"
    }
    hook_state_get() {
        local f; f="$(_state_file)"
        [[ -f "$f" ]] && jq -ce 'select(type == "object")' <"$f" 2>/dev/null || printf '{}\n'
    }
    hook_state_set() {
        [[ "${HATCH_HOOK_DRY_RUN:-0}" == "1" ]] && return 0
        local f; f="$(_state_file)"
        printf '%s\n' "$1" >"$f.tmp" && mv -f "$f.tmp" "$f"
    }
fi

HOME_DIR="${MUSE_LINK_HOME:-$HOME/workspace/muse-link}"
# Channel hooks watch their channel inbox; revive below still uses
# HOME_DIR (the daemon home) regardless.
INBOX="${MUSE_LINK_INBOX_DIR:-$HOME_DIR/inbox}"
mkdir -p "$INBOX"

# Self-heal the daemon (0.130.0): this hook is the one thing the runtime
# restarts after a VM reboot, while the supervisor+daemon have no init
# of their own -- a reboot used to leave Muse offline until a human ran
# run.sh start. Every poll first revives a dead supervisor idempotently.
# Cheap when alive (one pidfile read + kill -0, no fork of run.sh), and
# an explicit `run.sh stop` (the .stop flag) is honoured: a deliberate
# stop is never resurrected behind the operator's back. Failures are
# swallowed -- inbox detection below must still run.
_muse_link_revive() {
    [[ -f "$HOME_DIR/.stop" ]] && return 0
    local pid=""
    [[ -f "$HOME_DIR/supervisor.pid" ]] && pid="$(cat "$HOME_DIR/supervisor.pid" 2>/dev/null)"
    if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
        return 0
    fi
    local run_sh="${MUSE_LINK_RUN_SH:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/run.sh}"
    [[ -x "$run_sh" ]] || return 0
    # Background + disown: a slow start (proxy env, python boot) must not
    # eat the hook's poll budget; the next 5s poll re-checks the pidfile.
    nohup "$run_sh" start >>"$HOME_DIR/supervisor.log" 2>&1 &
}
_muse_link_revive || true
# hook_state_set writes into $HATCH_HOOK_STATE_DIR without creating it.
[[ -n "${HATCH_HOOK_STATE_DIR:-}" ]] && mkdir -p "$HATCH_HOOK_STATE_DIR"

# Current inbox ids (file stems), one per line.
current_ids="$(find "$INBOX" -maxdepth 1 -name '*.json' -printf '%f\n' 2>/dev/null \
    | sed 's/\.json$//' | sort)"

state="$(hook_state_get)"
woken_json="$(printf '%s' "$state" | jq -c '.woken // []')"

# Prune woken ids no longer in inbox; collect fresh ids.
fresh_json='[]'
kept_json='[]'
while IFS= read -r id; do
    [[ -n "$id" ]] || continue
    if printf '%s' "$woken_json" | jq -e --arg id "$id" 'index($id)' >/dev/null; then
        kept_json="$(printf '%s' "$kept_json" | jq -c --arg id "$id" '. + [$id]')"
    else
        fresh_json="$(printf '%s' "$fresh_json" | jq -c --arg id "$id" '. + [$id]')"
    fi
done <<<"$current_ids"

if [[ "$fresh_json" == "[]" ]]; then
    # Persist pruned set so finished ids can wake again if reused.
    if [[ "$kept_json" != "$woken_json" ]]; then
        hook_state_set "$(jq -cn --argjson woken "$kept_json" '{woken: $woken}')"
    fi
    silent "no new muse-link prompts"
fi

new_woken="$(jq -cn --argjson a "$kept_json" --argjson b "$fresh_json" '$a + $b')"
hook_state_set "$(jq -cn --argjson woken "$new_woken" '{woken: $woken}')"

payload="$(jq -cn --argjson ids "$fresh_json" --arg inbox "$INBOX" \
    --arg channel_id "${MUSE_LINK_CHANNEL_ID:-}" \
    '{ids: $ids, inbox: $inbox,
      files: [$ids[] | ($inbox + "/" + . + ".json")]}
     + (if $channel_id != "" then {channel_id: $channel_id} else {} end)')"
count="$(printf '%s' "$fresh_json" | jq 'length')"
wake "$count new muse-link prompt(s) in inbox" "$payload"
