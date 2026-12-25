#!/usr/bin/env bash
# muse-link daemon supervisor: start / stop / status / restart.
#
# `start` is idempotent and launches a small supervisor loop that restarts
# daemon.py whenever it exits (keepalive), until `stop` writes the stop
# flag. Safe to call `start` periodically (cron/hook) to revive a dead
# supervisor. The daemon itself additionally holds a single-instance flock,
# so duplicates can never both connect.
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${MUSE_LINK_HOME:-$HOME/workspace/muse-link}"
SUPERVISOR_PID_FILE="$HOME_DIR/supervisor.pid"
DAEMON_PID_FILE="$HOME_DIR/daemon.pid"
STOP_FLAG="$HOME_DIR/.stop"
PYTHON="${PYTHON:-python3}"

mkdir -p "$HOME_DIR"

# Proxy fallback (0.130.0): the daemon dials wss:// through the egress
# proxy, but a hook/cron/restart environment often lacks HTTPS_PROXY
# (the login shell exports it, the hook runtime does not). Source the
# platform egress profile when the proxy vars are missing so a revived
# daemon can actually connect. The proxy URL may carry credentials: it
# is only ever read from the environment / that profile at runtime,
# never written into this repo or the logs.
if [[ -z "${HTTPS_PROXY:-}" && -z "${https_proxy:-}" \
      && -z "${HTTP_PROXY:-}" && -z "${http_proxy:-}" ]]; then
    for _egress in /etc/profile.d/hatch-egress.sh; do
        # shellcheck disable=SC1090
        [[ -f "$_egress" ]] && source "$_egress" >/dev/null 2>&1
    done
    unset _egress
fi
export HTTPS_PROXY="${HTTPS_PROXY:-${https_proxy:-}}"
export HTTP_PROXY="${HTTP_PROXY:-${http_proxy:-}}"
export NO_PROXY="${NO_PROXY:-${no_proxy:-}}"

_pid_alive() {
    local pid_file="$1" pid
    [[ -f "$pid_file" ]] || return 1
    pid="$(cat "$pid_file" 2>/dev/null)" || return 1
    [[ "$pid" =~ ^[0-9]+$ ]] || return 1
    kill -0 "$pid" 2>/dev/null
}

_supervise() {
    # Internal: restart daemon.py until the stop flag appears.
    echo $$ >"$SUPERVISOR_PID_FILE"
    local child=""
    trap '[[ -n "$child" ]] && kill "$child" 2>/dev/null; exit 0' TERM INT
    while [[ ! -f "$STOP_FLAG" ]]; do
        "$PYTHON" "$SCRIPT_DIR/daemon.py" >>"$HOME_DIR/daemon.stderr.log" 2>&1 &
        child=$!
        wait "$child"
        local rc=$?
        child=""
        [[ -f "$STOP_FLAG" ]] && break
        echo "$(date '+%F %T') daemon exited rc=$rc, restarting in 2s" \
            >>"$HOME_DIR/daemon.stderr.log"
        sleep 2
    done
    rm -f "$SUPERVISOR_PID_FILE"
}

start() {
    if _pid_alive "$SUPERVISOR_PID_FILE"; then
        echo "already running (supervisor pid $(cat "$SUPERVISOR_PID_FILE"))"
        return 0
    fi
    rm -f "$STOP_FLAG" "$SUPERVISOR_PID_FILE"
    nohup "$0" _supervise >>"$HOME_DIR/supervisor.log" 2>&1 &
    # Wait briefly for the supervisor (and daemon lock) to come up.
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        _pid_alive "$SUPERVISOR_PID_FILE" && break
        sleep 0.3
    done
    if _pid_alive "$SUPERVISOR_PID_FILE"; then
        echo "started (supervisor pid $(cat "$SUPERVISOR_PID_FILE"), home $HOME_DIR)"
    else
        echo "failed to start; see $HOME_DIR/supervisor.log and $HOME_DIR/daemon.log" >&2
        return 1
    fi
}

stop() {
    touch "$STOP_FLAG"
    if _pid_alive "$SUPERVISOR_PID_FILE"; then
        kill "$(cat "$SUPERVISOR_PID_FILE")" 2>/dev/null
    fi
    if _pid_alive "$DAEMON_PID_FILE"; then
        kill "$(cat "$DAEMON_PID_FILE")" 2>/dev/null
    fi
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
        _pid_alive "$SUPERVISOR_PID_FILE" || _pid_alive "$DAEMON_PID_FILE" || break
        sleep 0.3
    done
    rm -f "$SUPERVISOR_PID_FILE"
    if _pid_alive "$DAEMON_PID_FILE"; then
        echo "daemon still running (pid $(cat "$DAEMON_PID_FILE"))" >&2
        return 1
    fi
    echo "stopped"
}

status() {
    local sup="not running" dae="not running"
    _pid_alive "$SUPERVISOR_PID_FILE" && sup="running (pid $(cat "$SUPERVISOR_PID_FILE"))"
    _pid_alive "$DAEMON_PID_FILE" && dae="running (pid $(cat "$DAEMON_PID_FILE"))"
    echo "supervisor: $sup"
    echo "daemon:     $dae"
    echo "home:       $HOME_DIR"
    echo "log:        $HOME_DIR/daemon.log"
    [[ "$dae" == running* ]]
}

case "${1:-status}" in
    start) start ;;
    stop) stop ;;
    restart) stop; start ;;
    status) status ;;
    _supervise) _supervise ;;
    *) echo "usage: $0 {start|stop|restart|status}" >&2; exit 2 ;;
esac
