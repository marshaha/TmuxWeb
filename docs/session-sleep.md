# Session sleep and wake

An agent session that nobody has used for 24 hours is put to sleep: the
agent process exits and frees its memory, the tmux pane stays, and the
conversation is kept by the agent's own session file. Opening the Chat, or
typing in the pane, starts the agent again on the same conversation.

## Which sessions

| Agent | Where it sleeps | Wake command |
| --- | --- | --- |
| Hermes | this node, SSH and WS hosts, child nodes | `hermes --resume <id>` |
| Kimi | this node, SSH hosts, child nodes | `kimi --session <id>` |
| Claude Code | this node and child nodes | `claude --resume <id>` |
| Codex | this node and child nodes | `codex resume <id>` |

Only a session started or restarted from TmuxWeb is covered, because the
agent has to run under the sleep supervisor (`tmuxweb/sleep_owner.py`). A
pane the supervisor owns carries the tmux option `@tmuxweb_sleep`. A session
started by hand in a terminal never sleeps. Restart it from TmuxWeb to bring
it under supervision. An existing Hermes process stays untouched until an
explicit restart and resume. New Hermes sessions restored from a snapshot
also run under supervision. Remote scheduled restores use the controller
recorded when the schedule was installed. Reapply an older schedule to
install the updated runner.

Hermes supports the standard user data directory and plain interactive
launches, including `--yolo` and one explicit `--resume` or `-r` ID. Local Bot
profiles are checked against the Bot's Chat directory and the supervisor's
original data directory. Custom homes and gateway processes stay outside
this workflow.
The supervisor signals only its own foreground CLI and leaves the shared
gateway running.

A launch is supervised only when waking can reproduce it by adding the resume
arguments: the plain command, known flags, and at most one resume ID. A start
prompt, `--continue`, `-p`, `codex exec` and unknown flags are left alone
(`hibernation.supports_launch`).

Set `TMUX_WEB_AUTO_HIBERNATE=0` on a node to turn the feature off.

## When a session sleeps

Every item must be established. An item that cannot be read counts as "no".

- The last turn ended cleanly at least 24 hours ago, and nothing was written
  after it except the agent's own bookkeeping rows.
- The pane has shown no activity and nobody has opened its Chat for 24 hours.
- No terminal client is attached to its tmux session.
- The composer is empty. The only menu exception is Kimi's verified cache
  expiry menu on native resume, still on the default choice, with no native
  queue and window activity within 30 seconds of launch. Wake verifies the
  same session again and leaves the choice to the user. A completed main
  compaction counts as a clean turn. An ongoing or aborted one blocks sleep.
- Nothing is queued for it, and it owes no reply to another agent.
  An old delivered message with no requested return or a completed result
  already submitted back stops blocking sleep after seven days without
  changes to delivery or task state. This preserves the actual receipt.
  Active tasks, uncertain returns and unanswered requests remain protected.
- It runs no sub-agent, background shell or background terminal.
- The conversation to resume is known from the live process, not from the
  start arguments.

How the last three are read differs by agent:

| | Conversation in use | Running work | Unsent text |
| --- | --- | --- | --- |
| Claude Code | `~/.claude/sessions/<pid>.json`, matched to the process by its start time. It follows `/clear` and `/resume`. | the same record: only `idle` passes (`busy` is a turn, `shell` a background shell) | the prompt box between the two rules holds only `❯` |
| Codex | the newest session file of the folder, when the end of its last reply is on screen and no other Codex pane shares the folder | children other than Codex's own helpers and its configured tool servers; the text "background terminal" on screen | the `›` row is empty or shows only the dim hint |
| Hermes | the foreground process, terminal breadcrumb written after launch, working directory and original SQLite session must agree | the final turn, active leases including parents, compression, delegated work and child processes are checked again before exit | the cursor is in a framed editor with an italic idle example from the installed Hermes locale files |
| Kimi | native worker registration, with a welcome panel fallback for older clients | the session roster and outstanding background tasks | the input row is empty |

The viewing record is saved next to the home database as
`sleep-attention.json`, so a service restart does not postpone sleeping by
another 24 hours. A node with no record yet waits one full day first.

## Waking

- Opening the Chat wakes the session. History is shown at once from the
  session file; the status strip reads 已休眠 · 正在唤醒原会话 until the agent
  is back.
- A share visitor who may send messages wakes it the same way. A read-only
  visitor sees the history and leaves it asleep.
- A key pressed in the pane wakes it too.
- Text sent while it is waking is refused with 正在恢复原会话，请稍后重试发送.
  Input is released only when the agent runs the same conversation again and
  its empty composer is on screen. A start-up prompt of the agent, such as
  Codex's update offer, has to be answered in the terminal first.

## Kimi verification

Kimi Code may start a worker below its TUI. TmuxWeb checks the worker PID,
host, process age, working directory and session state before using its
native registration. If registrations conflict, automatic sleep stays blocked.
Unfinished tasks, incomplete task evidence and wire logs over 64 MiB also
block automatic sleep. This size limit applies only to the task check.
The controller can update the probe for its own SSH sessions while leaving
an existing supervisor running.

Run `python3 tests/fixtures/kimi_native_sleep.py /absolute/path/to/kimi`
on an isolated test host with tmux. The fixture uses a temporary HOME,
a private socket and a loopback model stub. It advances only the eligibility
probe's clock, checks the sleeping transcript, and races three wake requests
through two cycles. An optional second argument selects an older trusted
supervisor archive for a compatibility run.

## Bringing existing sessions under supervision

In **服务器管理 → 会话休眠 → 未托管会话**, use **预检本机** or check one row.
The check is read-only. It applies the same idle period as automatic sleep
and requires a local Linux Hermes or Kimi foreground process, an identified
native session and no other active jobs. When an older Hermes has no
terminal breadcrumb, explicit takeover requires an open handle to the exact
database, a foreground CLI, a unique resumable conversation in the working
directory and recent turns matching the screen. An existing conflicting
registration always blocks takeover. The gateway may mark an older row
`startup_orphan_reap` and leave it resumable. Kimi without presence must
match the native welcome ID, directory, worker lifetime and recent turns.
Neither fallback grants permission to answer prompts or auto-restart a pane.

Takeover replaces the pane's CLI and shell. Shell-local environment changes
will be lost. Shells with other jobs stay untouched. Ordinary message
receipts stop holding sleep after their 24-hour tracking window. Unfinished
delegations and unconfirmed asynchronous returns still keep both sides awake.

Select eligible rows individually and confirm **接管所选** within five minutes.
The server rechecks each row, restarts the CLI in that pane with its original
session ID, then checks the new supervisor and the native session. Unverified
results require a terminal check. No automatic retries or mass adoption run
on service upgrade. Old Bot supervisors without profile verification need
an explicit restart after the original session can be identified.

## Checking one pane

`GET /api/panes/{pane}/hibernation` returns the verdict and the reasons that
hold it back, for example `idle_window`, `foreground`, `draft`,
`children_unknown`, `session_unverified`.

## Controller diagnostics

Open **服务器管理 → 会话休眠** or read the authenticated `GET /api/hibernation`.
This lists local harnesses and discovered SSH panes managed by this controller.
Each federated node makes its own decisions. The inventory refreshes every
minute. Refreshing the report does not start a sleep cycle or visit a Chat.
A marker alone is an unconfirmed checkpoint. Only a supervisor reporting
`asleep` counts as confirmed. An older SSH supervisor can withhold the exact
reason or phase until a managed restart. A missing Kimi session ID leaves
the CLI running. For Hermes, `hermes_text_only` means that recent messages matched
a conversation but the terminal binding could not be confirmed. The
process keeps running. Unrecognized terminal themes and unavailable
database tables also block automatic sleep.

Hermes may run a background command through its gateway, outside the pane's
process tree. The preflight and sleep checks read the profile's bounded
`processes.json` registry, including ownership by a conversation before
compression. A live PID with matching kernel start time reports
`hermes_background`. An unreadable registry or an unverifiable matching
command reports `hermes_background_unknown`. Both keep the CLI awake. The
registry is never edited, and the checks do not run during wake verification.

The controller keeps the latest 256 observed transitions in
`sleep-history.json` beside the home database (mode 0600). Events contain the
pane reference, process generation, harness, time, phase, reason codes and
optional process-group RSS before parking. Shared pages can inflate RSS.
The report shows the most recent check separately from the last transition.

Set `TMUX_WEB_HIBERNATE_HOURS` to 2, 6, 12 or 24 at service start. The default
and invalid-value fallback are 24. This interval applies to completion,
activity, views and initial observation. New remote Kimi and Hermes supervisors use the
controller's interval. Older archives keep their 24-hour safeguard.
