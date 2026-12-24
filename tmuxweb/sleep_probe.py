"""Native observations on the SSH host. The controller owns queue and viewer facts."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import terminal_selection
import transcript_reader as tr
from tmuxweb import hibernation as h, pane_restart, sleep_owner, hermes_sleep, kimi_presence


def inspect(pane, sid, cwd, screen, table, *, owner=None, capture=None):
    try:
        registration = kimi_presence.locate(Path.home(), cwd, pane["pane_pid"])
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"reason": "session_unverified"}
    if registration:
        sid = registration[0]
    if not sid:
        return {"reason": "session_unverified"}
    cache = bool(owner and capture and h.visible_draft("kimi", screen) is None
                 and h.kimi_startup_cache(pane, owner, registration, capture))
    if not cache and terminal_selection.possible("\n".join(screen.splitlines()[-40:])):
        return {"reason": "waiting"}
    agent = tr.agent_argv_from_table(pane["pane_pid"], table)
    if not agent or agent[0] != "kimi":
        return {}
    try:
        data = tr.read_transcript("kimi", cwd, "", 1, hint=sid)
    except (tr.TranscriptError, OSError):
        return {"reason": "transcript_unavailable"}
    info = dict(provider=agent[0], argv=agent[1], session_id=tr.explicit_resume_id(*agent),
                pane_pid=pane["pane_pid"], live_session=registration[0] if registration else None)
    if h.live_session("kimi", info, data, dict(pane, path=cwd), screen) != sid:
        return {}
    db = Path.home()/".config/tmuxweb-agent/interactions.sqlite3"
    if db.exists():
        from contextlib import closing
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True, timeout=.2)) as con:
            if con.execute("SELECT 1 FROM waits WHERE pane=? AND pid=? AND provider='kimi' AND title!='' LIMIT 1",
                           (pane["id"], pane["pane_pid"])).fetchone():
                return {}
    return dict(session=sid, completed=h.last_clean_completion("kimi", data.get("path")),
                draft=False if cache else h.visible_draft("kimi", screen), children=h.child_evidence(
                    "kimi", data, sid, pane["pane_pid"], table, live=registration[2] if registration else None))


def main():
    if sys.argv[1] == "own":
        _, _, controller, *argv = sys.argv
        os.environ["TMUXWEB_SLEEP_CONTROLLER"] = controller
        os.environ["TMUXWEB_SLEEP_ARCHIVE"] = Path(sys.argv[0]).stem
        sys.argv = [sys.argv[0], *argv]
        sleep_owner.main()
        return
    action, pane_id, pid, *args = sys.argv[1:]
    if not tr.PANED_ID_RE.fullmatch(pane_id) or not pid.isdigit():
        raise ValueError("invalid pane")
    pane = {"id":pane_id,"pane_pid":pid}
    def tmux(*argv):
        return subprocess.check_output([sleep_owner.tmux_program(), *argv], text=True, timeout=3).rstrip("\n")
    fields = tmux("display-message","-p","-t",pane_id,
                  "#{pane_pid}\t#{session_attached}\t#{window_activity}\t#{@tmuxweb_sleep}\t#{pane_current_path}").split("\t",4)
    if len(fields) != 5 or fields[0] != pid:
        raise ValueError("pane changed")
    _, attached, activity, marker, cwd = fields
    pane["activity"] = int(activity)
    def capture():
        return tmux(*terminal_selection.cursor_frame_args(pane_id, foreground=True))
    provider, _, saved = marker.partition("/")
    if provider not in ("kimi","hermes"):
        raise ValueError("unmanaged pane")
    owner = sleep_owner.exchange(pane,"status")
    if owner.get("provider") != provider:
        raise ValueError("different owner")
    if action == "read":
        saved = saved or owner.get("session")
        if not saved or saved != args[0] or owner["session"] != saved:
            raise ValueError("checkpoint changed")
        data = tr.read_transcript(provider, cwd, "", min(500,max(1,int(args[1]))), hint=saved)
        if data.get("session_id") != saved:
            raise ValueError("session mismatch")
        answer = dict(data, hibernated=True, pane=pane_id)
    elif action in ("wake","input","input-guard"):
        answer = sleep_owner.exchange(pane, "input" if action == "input-guard" else action, session=saved)
        if saved and answer.get("phase") == "restoring":
            if provider=="hermes":
                ready=hermes_sleep.verified_ready(pane,answer,tmux,saved)
            else:
                screen = tmux("capture-pane","-J","-p","-t",pane_id)
                native, _ = pane_restart.kimi_welcome(screen, cwd, allow_short_path=True)
                registration = None
                try:
                    registration = kimi_presence.locate(Path.home(), cwd, answer["child"])
                    if registration:
                        native = registration[0]
                except (OSError, ValueError, subprocess.SubprocessError):
                    native = None
                draft = h.visible_draft(provider, screen)
                ready = (native == saved and (draft is False or
                         (draft is None and h.kimi_startup_cache(pane, answer, registration, capture)))
                         and tr.read_transcript(provider, cwd, "", 1, hint=saved).get("session_id") == saved)
            if ready:
                answer = sleep_owner.exchange(pane,"ready",session=saved,child=answer["child"])
    elif action == "park":
        if not args or args[0] != tmux("show-option", "-pqv", "-t", pane_id, "@tmuxweb_sleep_controller"):
            raise ValueError("different owning controller")
        idle = h.idle_window(args[1] if len(args) > 1 else "24")
        answer = dict(owner, reason="attached" if attached != "0" else "idle_window")
        if owner["phase"] == "awake" and not saved and attached == "0" and 0 < int(activity) < time.time()-idle:
            if provider=="hermes":
                facts = hermes_sleep.inspect(pane,owner,tmux)
                sid = facts.get("session")
            else:
                screen = tmux("capture-pane","-J","-p","-t",pane_id,"-S","-5000")
                sid, _ = pane_restart.kimi_welcome(screen, cwd, allow_short_path=True)
                output = subprocess.check_output(["ps","-A","-o","pid=,ppid=,args="], text=True, timeout=3)
                table = tr.parse_process_table(output)
                facts = inspect(pane,sid,cwd,screen,table,owner=owner,capture=capture)
                sid = facts.get("session")
            verdict = h.assess(provider, now=time.time(), idle_seconds=idle, completed=facts.get("completed"),
                    session=facts.get("session"), last_activity=int(activity), last_visit=0, waiting=facts.get("waiting",False),
                    queued=False, delegated=False, attached=False, foreground=False,
                    children=facts.get("children"), draft=facts.get("draft"))
            if verdict["eligible"]:
                answer = sleep_owner.exchange(pane,"park",session=sid,child=owner["child"],activity=int(activity))
                if answer["phase"] == "awake":
                    answer["reason"] = "owner_refused"
                elif answer["phase"] == "parking":
                    answer["confirmed_asleep"] = sleep_owner.confirm_asleep(pane, sid)
            else:
                answer["reason"] = facts.get("reason") or verdict["reasons"][0]
    else:
        raise ValueError("unexpected sleep action")
    if action == "input-guard":
        if answer.get("phase") != "awake":
            sys.exit("正在恢复原会话，请稍后重试发送")
    else:
        print(json.dumps(answer,ensure_ascii=False))
