# Changelog

## 0.55.2

- Give Hermes Bots physical named profiles so gateway restarts reuse the node runtime and preserve the Bot’s own sessions.

## 0.55.1

- Give new Bots an editable Soul starter covering purpose, voice and boundaries.

- Initialize an existing blank Hermes Bot profile from its node when opening a Chat or resuming Hermes.

## 0.55.0

- Browse Bot chats across enabled nodes in one sidebar. Start a Chat from its Bot row and manage creation, documents and removal in Bot 管理. Removing an inactive Bot archives its local files.

## 0.54.0

- Seed new bots with model and provider settings on their owning node, preserving separate history, Soul and Memory. Reuse native login storage where supported.

## 0.53.1

- Launch Hermes bots as named profiles of the node’s installation so new chats, resumed sessions and interaction helpers reuse its Python environment. Existing bot data stays in place.

## 0.53.0

- Add a shared Bot sidebar to Chat, Home and Grid. Pick a node, start a bot or a child chat, and edit the bot’s Soul and Memory with revision checks. Registered child nodes gain a configurable bot creation switch. Existing enabled registrations retain access.

## 0.52.0

- Create a node-owned bot home for installed Hermes, Kimi, Codex and Claude Code. Each Chat starts in its own subdirectory, with native profile state shared within the bot. Open another Chat from the host or the bot session.

## 0.51.0

- Add durable asynchronous receipts to device-bound host relay. A stable request ID deduplicates submissions, and the originating device collects marked results for its original conversation after reconnecting.

## 0.50.3

- Let MCP callers request completion reports with the boolean `send_agent.return_result`. Normal clients receive an asynchronous result in the original agent session. Device-bound relay clients receive the marked answer in their tool call.

## 0.50.2

- Remove personal screenshots and replace private deployment details with example addresses and accounts in the host settings, documentation and test fixtures.

## 0.50.1

- Restore the project sidebar for returning browsers on Chat, Home and Grid by giving the shared toolbar script and stylesheet content-based cache keys.

## 0.50.0

- Rename the Settings section to harness管理. Show live installer output, follow the latest download line, and distinguish active, successful and failed upgrades. Collapsing the section dismisses the completed preview for that host and job.

## 0.40.4

- Clear the outbound Chat receipt once the originating conversation acknowledges its delegated reply. The original request and reply remain available in history.

## 0.40.3

- Restore inline pin, rename and favorite controls in Recent sessions, the green pinned group and the tinted active row.

## 0.40.2

- Put session names first in project lists and group recent-session actions under a single disclosure across Chat, Home and Grid.

## 0.40.1

- Show delegated answers once per Chat, in the reverse-direction MCP card. Keep the original request and its delivery status together.

## 0.40.0

- Return delegated replies to the originating agent conversation and render their direction in both Chats. The relay records the recipient turn, the result and the return submission separately.

## 0.39.0

- Delegate from Chat by selecting an agent with a leading @. The picker prioritizes shared projects and searches host, project and pane names. Delivery receipts and task results remain in the inbox.

## 0.38.0

- Share sidebar navigation, host/project views, host and pane totals, and the Settings footer across Chat, Home and Grid.
- Manage harness upgrades and session restarts inside Settings. Installed versions appear first, followed by cached stable-channel versions fetched from upstream.

## 0.37.3

- Resume native Hermes CLI conversations by their foreground terminal binding and exact database record, including gateway-backed local session IDs. Recheck the binding after respawn.

## 0.37.2

- Verify native Kimi restart and resume against its welcome box and transcript, including conversations ending in a failed user turn and Kimi processes that overwrite their launch arguments.

## 0.37.1

- Scope batch restart and resume to one harness on one host. Home names the harness in the confirmation and progress.
- Allow more time to detect Kimi on a cold start and show a retry action when version or updater detection fails.

## 0.37.0

- Restart and resume the selected host’s conversations in one batch, or choose all conversations for one CLI. Home keeps the controls in place while reporting upgrade output and individual restart outcomes.

## 0.36.0

- Inspect and upgrade installed harness CLIs by host from Home. Restart an idle CLI pane in place and verify the resumed conversation, including on administratively authorized federated nodes.

## 0.35.3

- Group backend modules under tmuxweb/ and command-line utilities under scripts/. Keep the existing launchers and data paths. Shorten both READMEs and move the full guides into docs/.

## 0.35.2

- Indent member rows beneath their project headings in the sidebar.

## 0.35.1

- Report a foreground shell at its prompt as idle even if a finished command left progress hints in the scrollback.

## 0.35.0

- Render matched structured relay replies as readable fields with the original JSON available. Return complete object and array answers over the relay while preserving legacy text replies.

## 0.34.1

- Fit outgoing relay receipts to their content inside the chat column on desktop and mobile.

## 0.34.0

- Support signed child relay routes to numbered panes on the host, with independent credentials and a check on the target pane identity.

## 0.33.1

- Discover the installed Hermes command registry in system lib and share prefixes as well as user installations.

## 0.33.0

- Search harness slash commands alongside installed skills. Discover Hermes CLI commands and aliases on the pane host and match underscore spellings to the canonical command. Page long suggestion lists.
- Display cached model choices immediately while refreshing in the background. Read federated model catalogs on the owning node and isolate concurrent Hermes provider lookups by host.

## 0.32.0

- Bind child relay routes to an administrator-enrolled device public key. Require a fresh signed MCP request for discovery and messaging, reject replay across workers and restarts, and ship a stdio signer. Reissue 0.31.0 bearer-only routes after device enrollment.
- Require MCP authentication on hosts with registered child nodes, including hosts previously configured for anonymous standalone use.

## 0.31.0

- Let a child harness use a revocable, expiring host MCP credential to discover, message and query one permitted sibling agent. Honor the destination’s federation policy and report denied input.
- Publish child-owned pane numbers in host relay discovery and resolve them without an open sidebar.

## 0.30.6

- Tighten and align spacing between rows in the Project and Host sidebar views while preserving touch target heights.

## 0.30.5

- Show the running server’s TmuxWeb release number in Settings. List the node connector as WebSocket Transport and remove the bundled demo plugin.

## 0.30.4

- Confirm Kimi cache-expiry choices directly in Chat after rechecking the live menu. Show MCP relay questions and matching replies with route and receipt cards.

## 0.30.3

- Use one import button for shared chats. Check the link at its owner and request the share password when required before adding the chat to the sidebar.

## 0.30.2

- Give server and child-node details the full card width on phones. Keep SSH fingerprints in an expandable disclosure and let users unlock password-protected shared chats at the owner before importing them.

## 0.30.1

- Rename the host management page to 服务器管理 and group servers, federation nodes and imported chats into independently collapsible sections with item counts.

## 0.30.0

- Distinguish connected servers, federation nodes and imported share links in the sidebar. Import a share for browser access, or use its scoped HTTPS Relay link to read and send chat messages over MCP.

## 0.29.0

- Show project members in horizontally scrollable single rows and open single-pane windows directly. Create a detached window and pane inside an existing session from its sidebar button. Chat aliases are shared by the sidebar and the tmux pane title.

## 0.28.4

- Choose a session before opening Chat from a project’s running or waiting count when multiple sessions match. A single match still opens directly.

## 0.28.3

- Recognize Kimi Code's idle-session cache expiry dialog in Chat and the Needs You inbox. Show its four choices, the idle duration and context size when visible, and preserve new drafts while Kimi waits for a decision.

## 0.28.2

- Open newly created panes directly from the creation result, even with a warm sidebar cache. Chat keeps the first outgoing message visible while waiting for a harness transcript, and updates the startup notice in place during retries.

## 0.28.1

- Open the Chat console on first visit and keep the Home sidebar’s Chat link usable without recent panes. Open the shared Settings dialog directly from the Home sidebar.

## 0.28.0

- Preview conversation history and a new request in Chat’s model menu, then continue in another existing harness session. Structured local Claude Code and Kimi sessions can accept directly. Ordinary terminal sessions open with a draft for manual sending. Confirmed target transcript entries provide the cursor for incremental handoffs.

## 0.27.0

- Select a destination or edit checkboxes in Chat for manually started terminal sessions. Kimi questions, approvals, model and trust menus, Codex questions, model, reasoning and command approval pickers, Hermes clarify questions and Claude Code model and question menus support verified positioning. Press Enter in the live terminal to confirm. Matched native forms keep their existing Chat submission flow.
- Recognize documented arrow and Space menus next to an editor when the foreground process, caret and highlighted option agree. Read-only viewers can inspect checkmarks and descriptions. Synchronized panes, ambiguous repeated menus and processes without a verifiable foreground identity stay read-only. Chat viewers share a short-lived sample for the same terminal output. Every write rechecks the pane identity and the selected row on its owning host. Direct SSH and WS execute the complete move on the owning host. Federation enforces the child’s input grant and avoids retrying an uncertain write.
- Restore verified Hermes choices when closing an embedded terminal temporarily clips the prompt on a phone. Add isolated tests with real terminal clients, loopback federation and seven browser widths.

## 0.26.0

- Match Codex command and file approvals to the pane hook and the outstanding request. File cards show affected paths and the patch.
- Offer structured Claude Code sessions with pane-owned permission callbacks, multi-select questions, plan review and cancellation.
- Show simultaneous requests in Chat and the inbox. Hermes polls the gateway with an incremental replay cursor and shares fresh snapshots between readers.

## 0.25.0

- New local Linux Kimi sessions can use structured Chat over ACP. The owning process maps live permission and multi-question requests to explicit Chat submissions. Federation uses the owning node's existing input grant.

## 0.24.0

- Register Codex and Hermes native form adapters independently. Verified requests retain their existing local and federated submission paths.
- Track delegated relay work through execution and delivery, with an incremental results feed and links back to the originating chat.
- Collect Git diff comments by hunk or line, verify the displayed patch revision, and submit the batch to a selected chat.
- Surface metadata-only file read/write requests on the destination server. Its signed-in browser user can decline or take the request for manual processing.
- Split the activity drawer into pending items and results on desktop and mobile.

## 0.23.4

- Show the WebSocket transport as WS in host management and sidebar search. Installation prompts identify the remote program as the WS client.

## 0.23.3

- Label the host connection program 节点连接器 in host management and sidebar search progress.

## 0.23.2

- Read remote Skill metadata over the same host’s pinned SSH connection when the agent cannot finish a scan.

## 0.23.1

- Reuse the fresh sidebar pane listing for remote Skill discovery. When a first slash-menu request encounters a busy node, retry once while the menu is still open.

## 0.23.0

- Sync a private MCPHub Skill group to opted-in host agents. Chat discovers verified local copies, and the hosts page shows the installed revision and synchronization status.

## 0.22.2

- Reuse verified relay locations and recent live Chat transcripts on return visits, then validate the session and transcript signature in the background.
- Report the installed TmuxWeb release in the HTTP and stdio MCP handshake.

## 0.22.1

- Follow relay links inside the live Chat timeline. The composer, live terminal, and incoming messages stay available while reading from the matched turn. Older turns load inline as you scroll.

## 0.22.0

- Open either side of a relay message at its verified incoming turn or exact outgoing receipt. Read subsequent Chat messages in bounded pages on local and federated panes.

## 0.21.0

- Confirm relay messages against user turns in the recipient transcript and persist the receipt. The sender can see delivery even if nobody opens the recipient Chat.
- Render matched incoming messages in their original Chat position with the relay route and a link back to the sender.

## 0.20.1

- Distinguish outgoing relay receipts in Chat with a green dashed frame, a color-coded sender and destination, and delivery status at the lower left.

## 0.20.0

- Double-click the chat title in the console to name that conversation. The name lives in a tmux pane option (`@tmuxweb_name`), so it neither fights the pane title the running program keeps rewriting nor the window name the sidebar shares; an empty name restores the default.
- Ask for one relay answer and wait for complete JSON before returning it. Fast replies use a short initial screen capture.
- Bound file resume conflicts, verify upload receipts and report whether the target's file notification was submitted. Default notifications include the path and size once.
- In structured Chat forms, submitting an incomplete answer focuses the first missing question. Choices stay fixed while the submitted answers are in flight.

## 0.19.0

- Issue revocable native MCP credentials limited to silent file delivery to a pinned pane and working directory. Existing filenames are preserved.

## 0.18.1

- Remove a pane directly from the current project with the member-row trash button. Ungrouped panes show an add button.

## 0.18.0

- Group host and project navigation under labeled icons and keep project creation inside the project view.
- Render Codex command approvals in Chat when the pane and its unique pending app-server request match. Review the command and explicitly submit a one-time decision.

## 0.17.0

- Manage members from each project heading and move a pane or share it across projects from its row. The sidebar editor supports touch and keyboard, and searches local host, session, pane and recent-name metadata together.

## 0.16.0

- Create named projects from the sidebar, including empty projects. One pane can belong to several projects; existing assignments are preserved.
- Expose list_projects, create_project, join_project, leave_project and remove_project_member through the stdio relay and HTTP MCP. Membership changes affect only the named project.

## 0.15.1

- Give screen-detected Codex command approvals one terminal action and show the waiting state in Chat. Read the pane owner’s hook over SSH or its connected agent. A matching live request upgrades the same card to an approval form.

## 0.15.0

- Show outgoing relay receipts in the sender’s Chat, including unconfirmed Enter, target activity, pending input and reply timeout. Link each receipt to its target. Relay observers share recorded progress and ask workers use short captures between full-history checks.
- Group panes across hosts into named projects in the console sidebar. Choose 项目, open a pane, enter a project name and save. Clear the name to remove it. Project membership follows the console account.
- Scripts can report working, blocked, done or idle with `python3 scripts/report_status.py STATE` from their own tmux pane. A report expires after one hour; long jobs may refresh it. Hooks may pipe a single OSC 7501 root record to `--osc`. Use `clear` to withdraw a report. Blocked, error and done appear in the inbox. Reports contain status only and never grant permission.

## 0.14.2

- Render Codex MCP tool permissions in Chat from the app server’s pending request. Show tool arguments and the available permission scopes. Changing a choice keeps it local until the user submits. An unmatched screen opens the terminal for manual review.

## 0.14.1

- Host reachability and pane inventory refresh independently. A connected agent, an SSH port (SSH command via a jump host), or a federation handshake can keep a host online while its pane list is slow. A failed refresh shows the previous list as cached, or an unverified count if no list has arrived.
- Concurrent sidebar requests share probes. Refreshing one host preserves other hosts' updates and does not postpone their next fleet refresh.
- Raise the remote agent's file-descriptor limit on startup when the operating system permits.

## 0.14.0

- Group the console inbox by pending requests, unread completed turns and working agents. Reading a completed turn acknowledges that specific result.
- Show linked parent and child sessions for relay assignments with their task, status and latest result.

## 0.13.2

- Fit recent sessions and their actions inside the left sidebar on landscape phones with display cutouts.
- Show radio choices for verified Codex command approvals as soon as the local terminal poll sees the matching hook. Screen-only approvals explain how to confirm in the terminal.

## 0.13.1

- Show queued Codex questions once in the Chat form. Remove the repeated read-only question and choices below the live terminal.

## 0.13.0

- Answer a verified Codex async follow-up in Chat using the same editable form as Hermes. Submission delivers a user message to the active Codex turn through its local daemon. Federated children verify and deliver their own forms.

## 0.12.3

- Surface queued Codex follow-up questions in Chat. Show the current turn’s latest delivered question as a read-only record, and expose the native Shift+Left shortcut for answering in the inline terminal.

## 0.12.2

- Show the choices and current selection of a recognized Codex command approval in Chat. A screen-only approval opens the inline terminal keyboard for the user to answer.

## 0.12.1

- The Hermes Chat card now opens the live terminal and its inline keyboard together, including after an answer has been submitted.

## 0.12.0

- Relay cursor-confirmed option lists from shared panes on compatible federation children. Show the question, choices and current selection as a read-only message in Chat.

## 0.11.0

- Surface a read-only Chat and inbox notice for a terminal option list when a visible cursor is on its selected row outside a recognizable editor. The check reads the physical viewport without sending a probe key.

## 0.10.3

- Keep each console tab on its own pane and Chat or Terminal view when refreshing after an update, including while a remote host list is still loading.

## 0.10.2

- Show live Codex command approval notices in the needs-you inbox immediately. Opening the inbox keeps pending requests counted until the dialog clears.

## 0.10.1

- Bound Chat search highlighting and scan long transcripts in slices without rewriting message text. Open chat images in a centered, zoomable dialog with the conversation visible around it.

## 0.10.0

- Use a physical keyboard in the focused desktop Chat terminal preview. Surface a complete live Codex command approval as a read-only notice when its native hook is unavailable.

## 0.9.2

- Select or revise Chat choices before confirming. Keep historical input outside the framed Hermes composer from triggering an extra Enter.

## 0.9.1

- Show verified Hermes requests as assistant messages in the active conversation. Chat checks the selected pane independently of the fleet status scan and folds the duplicate terminal preview while a form is open.

## 0.9.0

- Answer a native Hermes clarify batch or one-time command approval in Chat. The gateway validates the live request, and each browser tab restores its unfinished selections on refresh.

## 0.8.0

- Show cached skills immediately and refresh the catalog in the background. Mention numbered panes in the current conversation, with local and federated relay handles.
- Apply a shared iOS-inspired system palette, navigation materials and press feedback across the web UI, respecting transparency, contrast and motion preferences.

## 0.7.1

- Unify the Chat, Home and Grid sidebar headers and active pane styling. Distinguish conversation turns, theme the chat header, and keep keyboard focus visible in the composer and navigation.

## 0.7.0

- Browse installed skill manifests with `/` in Chat. The current pane supplies the skill catalog, including across agent, SSH and federation transports. Choosing a skill inserts its harness-specific invocation into the draft.

## 0.6.6

- Keep the selected pane or prompt visible when navigating composer suggestions with the arrow keys. Label slash suggestions as prompt templates.

## 0.6.5

- Keep server icons, status dots and actions aligned at the minimum console sidebar width. Long host names truncate in the remaining space.

## 0.6.4

- Keep the sub-agent and operation lists separate when switching tabs or panes. Make long lists scroll with readable rows on phones.

## 0.6.3

- Use the Primer Octicons git-branch-24 icon for the Git panel and share-24 for share controls in the console, home and grid.

## 0.6.2

- Fold the Chat terminal keyboard into a bottom-left button and reveal its keys to the right on demand. Round the left scroll shadow in the Chat header.
- Show the interaction card placement selector only when manual interaction inspection is enabled in experimental settings.

## 0.6.1

- Place four arrows, Tab, Enter and Esc in the first view of the live Chat keyboard and both terminal keyboards. The single Chat row scrolls to Shift+Tab, Space, Ctrl+C and Ctrl+D. Each tap sends its native key to the selected pane.

## 0.6.0

- Show a collapsible interaction keyboard directly below live terminal output. Verified menus share the card's selection and submission checks. Screen-only arrow keys move the terminal cursor after a fresh screen check, with confirmation in the native terminal, and the native keyboard can also be opened manually.

## 0.5.1

- Make manual interaction inspection an opt-in account preference under experimental settings. Verified choices and navigation remain available in Chat by default.

## 0.5.0

- Compact the mobile update prompt and move the Chat composer closer to the bottom safe area. Sending a Chat message submits it directly.
- Bring interaction inspection into the live terminal header. Verified native menus show touch navigation and confirmation, using the same revision checks as option clicks.

## 0.4.0

- Package tested changes with a versioned manifest, verify both running nodes, and retain per-release rollback files and deployment receipts.

- Limit the mobile web terminal keyboard to two rows. Expand navigation, control or symbol keys and swipe within each group. The letter keyboard pages sideways and the inline reply terminal keeps one row.
- Retire completed Codex approval cards. Verify the live command and native request before submitting a one-time choice from Chat.
- Expand the color terminal preview by default, keep the sidebar collapse control pinned, and compact the mobile composer toolbar.
- Expose the semantic release in the browser update marker so a deployment from the same Git revision still prompts open clients to refresh.

- Use bracketed paste for multiline messages and verify Enter against Kimi’s framed input. A queue item whose text was pasted but not submitted records the failure without pasting it again.

- Search browser and server caches before reading hosts. Sidebar progress shows completed sessions, elapsed time and the transports used, preferring a connected host agent before SSH.

- Share local and federated panes with separate controls for model selection, terminal view and guest input. Owners can update an existing link. Child nodes still enforce their own permissions.

- Search recent conversation text from the sidebar across local and remote panes. Results include a matching excerpt.

- Merge manual inspection and native interaction notices in one Chat card. Require an outstanding Hermes clarify hook and matching live questions for direct answers. Retire the experimental screen poll and automatic responses.

- Choose whether live interaction cards appear above the composer or after the latest Chat message. Each browser remembers its selection.

## 0.3.1

- Answer multi-question Hermes clarify dialogs in Chat with the mouse or keyboard. Switching questions refreshes the available choices. Reopening inspection dismisses the inline terminal and restores focus to the options.

## 0.3.0

- Answer a live Hermes single-choice question in Chat using its numbered shortcuts. Recheck the visible question before sending.
- Open the native interactive pane inside Chat for typed answers, approvals and multi-step forms.

## 0.2.0

- Show native interaction notices and recorded Codex and Claude questions in Chat. Track synchronous Codex questions until their matching result or turn end. Manual screen previews are read-only.
- Populate Codex model suggestions from the session host's visible catalog. Show the native picker when no catalog is available.
- Host agent 1.2.1 adds batched reads of native interaction notices.

## 0.1.0

- Track a release version independently of the deployed build ID.
- Inspect live TUI interactions in chat. Show option descriptions, boxed menus and supported checklists, with a terminal fallback and a fresh screen check before sending choices.
- Share in-flight transcript reads, waits and prompt captures. Render up to 500 chat messages with keyed DOM updates.
