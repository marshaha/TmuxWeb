import Foundation

// Tolerant models for the contract in clients/CONTRACT.md.
// The server adds fields freely; every field here is optional unless
// the contract guarantees it, and unknown fields are ignored.
// Several server fields are stringly-typed (tmux format output) or
// mixed across providers (timestamps), so decoding accepts both
// string and number forms — a single type mismatch must not take
// down the whole payload.

extension KeyedDecodingContainer {
    func flexibleString(forKey key: Key) -> String? {
        if let s = try? decode(String.self, forKey: key) { return s }
        if let n = try? decode(Int.self, forKey: key) { return String(n) }
        if let d = try? decode(Double.self, forKey: key) { return String(d) }
        return nil
    }

    func flexibleInt(forKey key: Key) -> Int? {
        if let n = try? decode(Int.self, forKey: key) { return n }
        if let s = try? decode(String.self, forKey: key) { return Int(s) }
        return nil
    }

    func flexibleBool(forKey key: Key) -> Bool? {
        if let b = try? decode(Bool.self, forKey: key) { return b }
        if let n = try? decode(Int.self, forKey: key) { return n != 0 }
        if let s = try? decode(String.self, forKey: key) {
            return ["true", "1", "yes"].contains(s.lowercased())
        }
        return nil
    }

    func flexibleDouble(forKey key: Key) -> Double? {
        if let d = try? decode(Double.self, forKey: key) { return d }
        if let s = try? decode(String.self, forKey: key) { return Double(s) }
        return nil
    }
}

struct Host: Decodable, Identifiable, Hashable {
    let id: String
    var name: String?
    var kind: String?
    /// Chat-host glyph hint ("muse" on Muse account rows,
    /// "workbuddy" on WorkBuddy account rows).
    var icon: String?
    /// Chat provider on chat-host rows ("workbuddy" on
    /// WorkBuddy account rows); nil on tmux hosts.
    var provider: String?
    /// Account id on account chat-host rows
    /// (id "muse-account:<account_id>" /
    /// "workbuddy-account:<account_id>"); nil elsewhere.
    var accountId: String?
    /// Reachability only; pane-list freshness is listingState.
    /// An SSH host with no WS client still reports online here.
    var status: String?
    var listingState: String?   // fresh | cached | unavailable
    var stale: Bool?
    var error: String?
    var panes: [Pane]?
    /// Structured harness chats (dsh on its owner host row,
    /// Muse on its own chat host row).
    var chatSessions: [DSHSession]?
    /// dsh workspaces in the harness's own order; empty ones stay
    /// listed in the sidebar tree (web dshGroups).
    var dshWorkspaces: [DSHWorkspace]?

    var displayName: String { name ?? id }
    var isOnline: Bool { status == nil || status == "online" }
    /// A Muse host row is id "muse" (legacy single) or
    /// "muse:<muse_id>" (multi-Muse); each row is its own
    /// sidebar group with its own online dot.
    var isMuseHost: Bool { id == "muse" || id.hasPrefix("muse:") }
    var museId: String? {
        id.hasPrefix("muse:") ? String(id.dropFirst(5)) : nil
    }
    /// Account chat-host row: one sidebar group per Muse
    /// account, holding its native side chats. The id prefix
    /// is authoritative; account_id / icon are the tolerant
    /// fallback for a row shape that renames the id.
    var isMuseAccountHost: Bool {
        id.hasPrefix("muse-account:")
            || (icon == "muse" && !(accountId ?? "").isEmpty)
    }
    /// Any Muse chat group (plugin Muse or account): + creates
    /// a Muse chat, never a tmux session on this row.
    var isMuseChatHost: Bool { isMuseHost || isMuseAccountHost }
    var museAccountId: String? {
        if let accountId, !accountId.isEmpty { return accountId }
        return id.hasPrefix("muse-account:")
            ? String(id.dropFirst("muse-account:".count)) : nil
    }
    /// WorkBuddy account chat-host row: one sidebar group per
    /// account, holding its task sessions. The id prefix is
    /// authoritative; provider/icon + account_id are the
    /// tolerant fallback, mirroring the Muse account row.
    var isWorkBuddyAccountHost: Bool {
        id.hasPrefix("workbuddy-account:")
            || ((provider == "workbuddy" || icon == "workbuddy")
                && !(accountId ?? "").isEmpty)
    }
    var workBuddyAccountId: String? {
        if let accountId, !accountId.isEmpty { return accountId }
        return id.hasPrefix("workbuddy-account:")
            ? String(id.dropFirst("workbuddy-account:".count))
            : nil
    }
    /// Sidebar badge separating connectivity from listing state:
    /// nil when online with a fresh list (the quiet common case).
    var statusBadge: String? {
        if isMuseChatHost { return isOnline ? nil : "离线" }
        // WorkBuddy status is login state, not reachability.
        if isWorkBuddyAccountHost {
            return isOnline ? nil : "未登录"
        }
        switch (isOnline, listingState) {
        case (true, "cached"): return "列表缓存"
        case (true, "unavailable"): return "列表不可用"
        case (false, "cached"): return "不可达 · 列表缓存"
        case (false, _): return "不可达"
        default: return nil
        }
    }

    enum CodingKeys: String, CodingKey {
        case id, name, kind, icon, provider, status, stale, error
        case panes
        case accountId = "account_id"
        case listingState = "listing_state"
        case chatSessions = "chat_sessions"
        case dshWorkspaces = "dsh_workspaces"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        name = c.flexibleString(forKey: .name)
        kind = c.flexibleString(forKey: .kind)
        icon = c.flexibleString(forKey: .icon)
        provider = c.flexibleString(forKey: .provider)
        accountId = c.flexibleString(forKey: .accountId)
        status = c.flexibleString(forKey: .status)
        listingState = c.flexibleString(forKey: .listingState)
        stale = c.flexibleBool(forKey: .stale)
        error = c.flexibleString(forKey: .error)
        panes = try? c.decode([Pane].self, forKey: .panes)
        chatSessions = try? c.decode([DSHSession].self, forKey: .chatSessions)
        // Fill Muse attribution from the owning row when the
        // session row itself does not carry it yet.
        if isMuseHost {
            chatSessions = chatSessions?.map { session in
                var session = session
                if session.museId == nil { session.museId = museId }
                if session.museName == nil { session.museName = name }
                return session
            }
        } else if isMuseAccountHost {
            // Account attribution rides the owning row when the
            // session row omits it, so rows never look the
            // account up in a second list while rendering.
            chatSessions = chatSessions?.map { session in
                var session = session
                if session.mode == nil { session.mode = "account" }
                if session.accountId == nil {
                    session.accountId = museAccountId
                }
                if session.accountName == nil {
                    session.accountName = name
                }
                if session.provider == nil { session.provider = "muse" }
                return session
            }
        } else if isWorkBuddyAccountHost {
            // Task rows carry provider/account_id/account_name;
            // fill attribution from the owning account row when
            // a row omits it (same rule as Muse accounts).
            chatSessions = chatSessions?.map { session in
                var session = session
                if session.accountId == nil {
                    session.accountId = workBuddyAccountId
                }
                if session.accountName == nil {
                    session.accountName = name
                }
                if session.provider == nil {
                    session.provider = "workbuddy"
                }
                return session
            }
        }
        dshWorkspaces = try? c.decode([DSHWorkspace].self, forKey: .dshWorkspaces)
    }
}

struct HostsResponse: Decodable {
    /// hosts + chat_hosts merged: chat-only rows (each Muse,
    /// a dsh gateway with no owner host) are sidebar hosts too.
    var hosts: [Host]

    enum CodingKeys: String, CodingKey {
        case hosts, chatHosts = "chat_hosts"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        hosts = ((try? c.decode([Host].self, forKey: .hosts)) ?? [])
            + ((try? c.decode([Host].self, forKey: .chatHosts)) ?? [])
    }
}

struct Pane: Decodable, Identifiable, Hashable {
    let id: String
    var number: Int?
    var hostId: String?
    var hostName: String?
    var session: String?
    var window: String?
    var windowName: String?
    var index: String?
    var title: String?
    var customName: String?
    var command: String?
    var path: String?
    var provider: String?
    /// Federation prefix ("" / nil for local + direct hosts);
    /// relay candidates exclude prefixed panes, like web.
    var prefix: String?
    var searchAliases: [String] = []
    /// tmux target string (session:window.pane), for search.
    var target: String?
    var botChat: String?
    /// Bot profile display name when the server sends it
    /// (room candidate rows merge panes by profile).
    var botName: String?
    /// tmux pane_pid (stringly-typed); harness restart-batch
    /// identity check needs it, like web harness-maintenance.
    var panePid: String?
    /// Sleep-supervisor owner provider (claude/kimi/…) when the
    /// pane runs under tmuxweb/sleep_owner.py; gates the
    /// interface-mode switch in the model picker.
    var sleepOwner: String?
    /// Parked conversation id while asleep; non-empty means
    /// the pane is hibernating, not switchable.
    var sleepSession: String?
    /// Top-level interface_revision when the server reports it
    /// there; the capabilities copy is the usual home. A change
    /// means another face switched this pane's interface mode,
    /// so an open model sheet refreshes its mode display off
    /// the existing hosts poll — no extra polling.
    var interfaceRevision: Int?
    var active: Bool?
    var capabilities: Capabilities?

    struct Capabilities: Decodable, Hashable {
        var transcript: Bool?
        var terminal: Bool?
        var relay: Bool?
        /// "owner" | "terminal" | "view" — only the owner may answer
        /// a native form in-app; the others must use the terminal.
        var nativeForm: String?
        var share: Bool?
        /// Shared Codex (0.124): delivery "codex_queue",
        /// steer "turn" = send into current turn without
        /// interrupting; background terminals summary present.
        var delivery: String?
        var steer: String?
        var backgroundTerminals: Bool?
        // Unified Chat capabilities (0.130.0), same field names as
        // the dsh/muse session rows (ChatCapabilities).
        var translate: Bool?
        var handoffSource: Bool?
        var handoffTarget: Bool?
        var modelLabel: Bool?
        var modelSwitch: Bool?
        var attachments: Bool?
        var files: Bool?
        var queue: Bool?
        var interrupt: Bool?
        var promptCard: Bool?
        var interfaceRevision: Int?
        var rename: Bool?
        var archive: Bool?
        /// Multifaced ACP (0.139): same session on web/iOS/terminal.
        var multiface: Multifaced?
        struct Multifaced: Decodable, Hashable {
            var faces: [String]?
            var terminal: String?
            /// "fifo" | "codex_queue" when queued, nil when queue=false.
            var queue: String?
            var steer: Bool?
            var approval: String?
            var events: String?
            /// "owner_mirror" | "app_server" | "gateway" | "hook" | "tui_only".
            var attach: String?
            enum CodingKeys: String, CodingKey { case faces, terminal, queue, steer, approval, events, attach }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                faces = try? c.decode([String].self, forKey: .faces)
                terminal = c.flexibleString(forKey: .terminal)
                queue = c.flexibleString(forKey: .queue)
                steer = c.flexibleBool(forKey: .steer) ?? (c.flexibleString(forKey: .steer) != nil)
                approval = c.flexibleString(forKey: .approval)
                events = c.flexibleString(forKey: .events)
                attach = c.flexibleString(forKey: .attach)
            }
        }

        enum CodingKeys: String, CodingKey {
            case transcript, terminal, relay, share, delivery, steer
            case translate, attachments, files, queue, interrupt
            case rename, archive
            case nativeForm = "native_form"
            case backgroundTerminals = "background_terminals"
            case handoffSource = "handoff_source"
            case handoffTarget = "handoff_target"
            case modelLabel = "model_label"
            case modelSwitch = "model_switch"
            case promptCard = "prompt_card"
            case interfaceRevision = "interface_revision"
            case multiface
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            transcript = c.flexibleBool(forKey: .transcript)
            terminal = c.flexibleBool(forKey: .terminal)
            relay = c.flexibleBool(forKey: .relay)
            nativeForm = c.flexibleString(forKey: .nativeForm)
            share = c.flexibleBool(forKey: .share)
            delivery = c.flexibleString(forKey: .delivery)
            steer = c.flexibleString(forKey: .steer)
            backgroundTerminals = c.flexibleBool(forKey: .backgroundTerminals)
            translate = c.flexibleBool(forKey: .translate)
            handoffSource = c.flexibleBool(forKey: .handoffSource)
            handoffTarget = c.flexibleBool(forKey: .handoffTarget)
            modelLabel = c.flexibleBool(forKey: .modelLabel)
            modelSwitch = c.flexibleBool(forKey: .modelSwitch)
            attachments = c.flexibleBool(forKey: .attachments)
            files = c.flexibleBool(forKey: .files)
            queue = c.flexibleBool(forKey: .queue)
            interrupt = c.flexibleBool(forKey: .interrupt)
            promptCard = c.flexibleBool(forKey: .promptCard)
            interfaceRevision = c.flexibleInt(forKey: .interfaceRevision)
            rename = c.flexibleBool(forKey: .rename)
            archive = c.flexibleBool(forKey: .archive)
            multiface = try? c.decode(Multifaced.self, forKey: .multiface)
        }
    }

    enum CodingKeys: String, CodingKey {
        case id, number, session, window, index, title, command, path, provider, prefix, target, capabilities, active
        case searchAliases = "search_aliases"
        case hostId = "host_id"
        case hostName = "host_name"
        case windowName = "window_name"
        case customName = "custom_name"
        case botChat = "bot_chat"
        case botName = "bot_name"
        case panePid = "pane_pid"
        case sleepOwner = "sleep_owner"
        case sleepSession = "sleep_session"
        case interfaceRevision = "interface_revision"
    }

    init(id: String) { self.id = id }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        number = c.flexibleInt(forKey: .number)
        hostId = c.flexibleString(forKey: .hostId)
        hostName = c.flexibleString(forKey: .hostName)
        session = c.flexibleString(forKey: .session)
        window = c.flexibleString(forKey: .window)
        windowName = c.flexibleString(forKey: .windowName)
        index = c.flexibleString(forKey: .index)
        title = c.flexibleString(forKey: .title)
        customName = c.flexibleString(forKey: .customName)
        command = c.flexibleString(forKey: .command)
        path = c.flexibleString(forKey: .path)
        provider = c.flexibleString(forKey: .provider)
        prefix = c.flexibleString(forKey: .prefix)
        searchAliases = (try? c.decode([String].self, forKey: .searchAliases)) ?? []
        target = c.flexibleString(forKey: .target)
        botChat = c.flexibleString(forKey: .botChat)
        botName = c.flexibleString(forKey: .botName)
        panePid = c.flexibleString(forKey: .panePid)
        sleepOwner = c.flexibleString(forKey: .sleepOwner)
        sleepSession = c.flexibleString(forKey: .sleepSession)
        interfaceRevision = c.flexibleInt(forKey: .interfaceRevision)
        active = c.flexibleBool(forKey: .active)
        capabilities = try? c.decode(Capabilities.self, forKey: .capabilities)
    }

    var displayTitle: String {
        if let customName, !customName.isEmpty { return customName }
        // Kimi's placeholder title (web 0.104.0): manual/window
        // name wins over "Greeting".
        if let title, !title.isEmpty,
           title.trimmingCharacters(in: .whitespaces) != "Greeting" {
            return title
        }
        return windowName ?? session ?? title ?? id
    }

    /// Authoritative mode revision wherever the server put it.
    var effectiveInterfaceRevision: Int? {
        interfaceRevision ?? capabilities?.interfaceRevision
    }

    var isBot: Bool { botChat != nil && !(botChat ?? "").isEmpty }

    /// Web isAgentPane / handoff target filter: a provider or
    /// an agent command. Bot chats count even before their
    /// provider is reported — they are explicit handoff
    /// targets/compressors in 0.119.
    var isHandoffAgent: Bool {
        if isBot { return true }
        if let provider, !provider.isEmpty { return true }
        let command = (command ?? "").lowercased()
        return ["claude", "codex", "kimi", "python", "hermes",
                "gemini", "opencode"]
            .contains { command.hasPrefix($0) }
    }

    var hasChat: Bool { capabilities?.transcript ?? (provider != nil) }

    /// Chat can be opened manually even without a transcript:
    /// shell/foreground panes render the capture conversation
    /// (Web defaultPaneMode still defaults those to terminal).
    var canOpenChat: Bool {
        hasChat || isBot || ShellChat.isCaptureCommand(command)
    }

    /// Web live-tail availability: shown unless the pane
    /// explicitly reports no terminal capability.
    var hasTerminal: Bool { capabilities?.terminal != false }

    /// Pane ids carry host scope (`%12`, `host~%12`) and must be
    /// percent-encoded as a single path segment.
    var encodedId: String {
        id.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? id
    }
}

/// Muse structured widget on an assistant message (0.172.0):
/// kind "option" renders tappable choices; anything else is an
/// unknown placeholder (the raw embed token never renders).
struct MuseWidget: Decodable, Hashable, Identifiable {
    var kind: String
    var widgetId: String
    var options: [String]?
    var status: String?
    var selectedText: String?
    var selectedIndex: Int?
    var unknown: Bool?
    var id: String { kind + "|" + widgetId }
    var isOption: Bool {
        kind == "option" && !(options ?? []).isEmpty
            && !widgetId.isEmpty
    }
    var isSelected: Bool { status == "selected" }
    enum CodingKeys: String, CodingKey {
        case kind, options, status, unknown
        case widgetId = "widget_id"
        case selectedText = "selected_text"
        case selectedIndex = "selected_index"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = c.flexibleString(forKey: .kind) ?? "unknown"
        widgetId = c.flexibleString(forKey: .widgetId) ?? ""
        options = try? c.decode([String].self, forKey: .options)
        status = c.flexibleString(forKey: .status)
        selectedText = c.flexibleString(forKey: .selectedText)
        selectedIndex = c.flexibleInt(forKey: .selectedIndex)
        unknown = c.flexibleBool(forKey: .unknown)
    }
}

struct ChatMessage: Decodable, Identifiable, Hashable {
    var id: String
    var role: String?
    var text: String?
    var timestamp: String?
    var kind: String?
    var turnFinal: Bool?
    var failed: Bool?
    var remoteId: String?
    var widgets: [MuseWidget]?

    enum CodingKeys: String, CodingKey {
        case id, role, text, timestamp, kind, failed, widgets
        case turnFinal = "turn_final"
        case remoteId = "remote_id"
    }

    /// status / interaction rows are system notices, not speech.
    var isSystemNotice: Bool {
        role == "status" || role == "interaction"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // Message ids are strings in current payloads but have been
        // numbers in some adapters; accept both.
        if let s = try? c.decode(String.self, forKey: .id) {
            id = s
        } else if let n = try? c.decode(Int.self, forKey: .id) {
            id = String(n)
        } else {
            id = UUID().uuidString
        }
        role = c.flexibleString(forKey: .role)
        text = c.flexibleString(forKey: .text)
        timestamp = c.flexibleString(forKey: .timestamp)
        kind = c.flexibleString(forKey: .kind)
        turnFinal = c.flexibleBool(forKey: .turnFinal)
        failed = c.flexibleBool(forKey: .failed)
        remoteId = c.flexibleString(forKey: .remoteId)
        widgets = try? c.decode([MuseWidget].self, forKey: .widgets)
    }
}

/// Background Enter-retry state for a pasted-but-not-submitted
/// message (tmux_web.py BackgroundResend.status).
struct ResendState: Decodable {
    /// "retrying" | "submitted" | "failed" | "superseded"
    var status: String?
    var presses: Int?
    var reason: String?

    enum CodingKeys: String, CodingKey { case status, presses, reason }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = c.flexibleString(forKey: .status)
        presses = c.flexibleInt(forKey: .presses)
        reason = c.flexibleString(forKey: .reason)
    }
}

struct OpenQuestion: Decodable, Identifiable, Equatable {
    var id: String
    var text: String?

    enum CodingKeys: String, CodingKey { case id, text }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        text = c.flexibleString(forKey: .text)
    }
}

/// Native tool steps for the latest turn (0.101.0, mirrors Web):
/// names/status/time only, never arguments or output.
struct ToolStep: Decodable, Identifiable, Equatable {
    var name: String
    var status: String?
    var timestamp: String?
    var returnedAt: String?
    var program: String?
    var action: String?
    var batch: Int?
    var agents: Int?
    var preview: String?
    var id: String { name + "|" + (timestamp ?? "") + "|" + (status ?? "") }
    enum CodingKeys: String, CodingKey {
        case name, status, timestamp, program, action, batch, agents, preview
        case returnedAt = "returned_at"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name) ?? ""
        status = c.flexibleString(forKey: .status)
        timestamp = c.flexibleString(forKey: .timestamp)
        returnedAt = c.flexibleString(forKey: .returnedAt)
        program = c.flexibleString(forKey: .program)
        action = c.flexibleString(forKey: .action)
        batch = c.flexibleInt(forKey: .batch)
        agents = c.flexibleInt(forKey: .agents)
        preview = c.flexibleString(forKey: .preview)
    }
}

struct ToolSteps: Decodable, Equatable {
    var anchor: String?
    var items: [ToolStep]?
    var truncated: Bool?
    enum CodingKeys: String, CodingKey { case anchor, items, truncated }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        anchor = c.flexibleString(forKey: .anchor)
        items = try? c.decode([ToolStep].self, forKey: .items)
        truncated = c.flexibleBool(forKey: .truncated)
    }
}

struct TranscriptResponse: Decodable {
    var messages: [ChatMessage]?
    var signature: String?
    var unchanged: Bool?
    var incremental: Bool?
    var waiting: Bool?
    var hasMore: Bool?
    var beforeCursor: String?
    var sessionId: String?
    var longPoll: Bool?
    var provider: String?
    var model: String?
    /// Turn start; ISO string or epoch depending on provider.
    var waitingSince: String?
    var resend: ResendState?
    var openQuestions: [OpenQuestion]?
    var toolSteps: ToolSteps?

    enum CodingKeys: String, CodingKey {
        case messages, signature, unchanged, incremental, waiting, provider, model, resend
        case hasMore = "has_more"
        case beforeCursor = "before_cursor"
        case sessionId = "session_id"
        case longPoll = "long_poll"
        case waitingSince = "waiting_since"
        case openQuestions = "open_questions"
        case toolSteps = "tool_steps"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        messages = try? c.decode([ChatMessage].self, forKey: .messages)
        signature = c.flexibleString(forKey: .signature)
        unchanged = c.flexibleBool(forKey: .unchanged)
        incremental = c.flexibleBool(forKey: .incremental)
        waiting = c.flexibleBool(forKey: .waiting)
        hasMore = c.flexibleBool(forKey: .hasMore)
        beforeCursor = c.flexibleString(forKey: .beforeCursor)
        sessionId = c.flexibleString(forKey: .sessionId)
        longPoll = c.flexibleBool(forKey: .longPoll)
        provider = c.flexibleString(forKey: .provider)
        model = c.flexibleString(forKey: .model)
        waitingSince = c.flexibleString(forKey: .waitingSince)
        resend = try? c.decode(ResendState.self, forKey: .resend)
        openQuestions = try? c.decode([OpenQuestion].self, forKey: .openQuestions)
        toolSteps = try? c.decode(ToolSteps.self, forKey: .toolSteps)
    }
}

struct InputResponse: Decodable {
    var status: String?
    var submitted: Bool?
    var retrying: Bool?
}

struct NeedsYouItem: Decodable, Identifiable, Hashable {
    var id: Int
    var paneId: String
    var title: String?
    var createdAt: Double?
    var paneAlive: Bool?

    enum CodingKeys: String, CodingKey {
        case id, title
        case paneId = "pane_id"
        case createdAt = "created_at"
        case paneAlive = "pane_alive"
    }
}

struct NeedsYouResponse: Decodable {
    var items: [NeedsYouItem]
}

struct NeedsYouCount: Decodable {
    var count: Int
    var unread: Int?
}

// MARK: - pane status sweep

struct PaneStatus: Decodable {
    var id: String
    var provider: String?
    /// "busy" | "idle" | "unknown"
    var status: String?
    var statusSource: String?
    var needsInput: Bool?
    var prompt: Prompt?
    var title: String?
    var completionId: Int?
    var finishedAt: Double?

    enum CodingKeys: String, CodingKey {
        case id, provider, status, prompt, title
        case statusSource = "status_source"
        case needsInput = "needs_input"
        case completionId = "completion_id"
        case finishedAt = "finished_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        provider = c.flexibleString(forKey: .provider)
        status = c.flexibleString(forKey: .status)
        statusSource = c.flexibleString(forKey: .statusSource)
        needsInput = c.flexibleBool(forKey: .needsInput)
        prompt = try? c.decode(Prompt.self, forKey: .prompt)
        title = c.flexibleString(forKey: .title)
        completionId = c.flexibleInt(forKey: .completionId)
        finishedAt = c.flexibleDouble(forKey: .finishedAt)
    }

    var isBusy: Bool { status == "busy" }
    var wantsAnswer: Bool { needsInput == true || prompt != nil }

    /// The one status judgement shared by sidebar, Chat and
    /// needs-you (Web paneState + agentWorking). Views only
    /// map activity to colour/label; they never re-derive it.
    var activity: PaneActivity {
        if wantsAnswer { return .needsAnswer }
        if isBusy { return .busy }
        if status == "idle" { return .idle }
        return .unknown
    }

    /// Chat enriches the sweep with transcript state: a turn
    /// the transcript calls waiting is busy even before the
    /// sweep flips; approval waits are never "working".
    func activity(transcriptWaiting: Bool,
                  provider: String?) -> PaneActivity {
        if wantsAnswer { return .needsAnswer }
        if transcriptWaiting { return .busy }
        if !(provider ?? "").isEmpty && isBusy { return .busy }
        return activity == .busy ? .unknown : activity
    }
}

/// Shared pane activity: single source of truth for every
/// surface showing busy / idle / needs-answer.
enum PaneActivity: Equatable {
    case needsAnswer, busy, idle, unknown

    var isWorking: Bool { self == .busy }
    var label: String {
        switch self {
        case .needsAnswer: return "待作答"
        case .busy: return "忙碌"
        case .idle: return "空闲"
        case .unknown: return "未知"
        }
    }

    /// No sweep row yet: transcript waiting still means busy.
    static func unresolved(transcriptWaiting: Bool) -> PaneActivity {
        transcriptWaiting ? .busy : .unknown
    }
}

struct PaneStatusResponse: Decodable {
    var observedAt: Double?
    var panes: [PaneStatus]?
    /// Status-only outbound relay calls for ?sender= (Web
    /// showOutbound): includes calls that never enter
    /// relay-history, e.g. plugin asks.
    var outbound: [RelayCall]?

    enum CodingKeys: String, CodingKey {
        case panes, outbound
        case observedAt = "observed_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        observedAt = c.flexibleDouble(forKey: .observedAt)
        panes = try? c.decode([PaneStatus].self, forKey: .panes)
        outbound = try? c.decode([RelayCall].self, forKey: .outbound)
    }
}

// MARK: - prompt menu (screen-scraped)

struct PromptOption: Decodable, Equatable, Hashable {
    var label: String?
    var index: Int?
    var selected: Bool?
    var description: String?
    var checked: Bool?
    var recommended: Bool?
    var opensInput: Bool?
    var nativeOnly: Bool?
    var meta: String?
    var key: String?
    var number: String?

    enum CodingKeys: String, CodingKey {
        case label, index, selected, description, checked, recommended, meta, key, number
        case opensInput = "opens_input"
        case nativeOnly = "native_only"
    }

    init(label: String? = nil, index: Int? = nil, selected: Bool? = nil,
         description: String? = nil, checked: Bool? = nil,
         recommended: Bool? = nil, opensInput: Bool? = nil,
         nativeOnly: Bool? = nil, meta: String? = nil,
         key: String? = nil, number: String? = nil) {
        self.label = label
        self.index = index
        self.selected = selected
        self.description = description
        self.checked = checked
        self.recommended = recommended
        self.opensInput = opensInput
        self.nativeOnly = nativeOnly
        self.meta = meta
        self.key = key
        self.number = number
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        label = c.flexibleString(forKey: .label)
        index = c.flexibleInt(forKey: .index)
        selected = c.flexibleBool(forKey: .selected)
        description = c.flexibleString(forKey: .description)
        checked = c.flexibleBool(forKey: .checked)
        recommended = c.flexibleBool(forKey: .recommended)
        opensInput = c.flexibleBool(forKey: .opensInput)
        nativeOnly = c.flexibleBool(forKey: .nativeOnly)
        meta = c.flexibleString(forKey: .meta)
        key = c.flexibleString(forKey: .key)
        number = c.flexibleString(forKey: .number)
    }
}

/// Cursor-menu navigation ticket (terminal-selection). Present when
/// the menu can be positioned precisely instead of key-stepped.
/// `confirmCache` (wire `confirm_cache`) is the server's proof that
/// confirming from Chat is safe: the owner re-verifies every step
/// and checks the dialog disappeared. Without it the ticket only
/// *syncs* the selection into the terminal; the final confirm
/// stays in the terminal. `commandRevision` binds a Codex command
/// approval ticket to the exact command menu (`screen_revision`).
struct PromptNavigation: Decodable, Equatable, Hashable {
    var identity: String?
    var snapshot: String?
    var state: String?
    var checked: [Bool]?
    var locked: [Int]?
    var submit: Int?
    var confirmCache: Bool?
    var commandRevision: String?
    var nextQuestion: Bool?

    enum CodingKeys: String, CodingKey {
        case identity, snapshot, state, checked, locked, submit
        case confirmCache = "confirm_cache"
        case commandRevision = "command_revision"
        case nextQuestion = "next_question"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        identity = c.flexibleString(forKey: .identity)
        snapshot = c.flexibleString(forKey: .snapshot)
        state = c.flexibleString(forKey: .state)
        checked = try? c.decode([Bool].self, forKey: .checked)
        locked = try? c.decode([Int].self, forKey: .locked)
        submit = c.flexibleInt(forKey: .submit)
        confirmCache = c.flexibleBool(forKey: .confirmCache)
        commandRevision = c.flexibleString(forKey: .commandRevision)
        nextQuestion = c.flexibleBool(forKey: .nextQuestion)
    }

    /// A usable /position ticket needs both hashes; the server
    /// rejects anything else, so don't offer the button.
    var hasTicket: Bool {
        !(snapshot ?? "").isEmpty && !(state ?? "").isEmpty
    }
}

struct Prompt: Decodable, Equatable, Hashable {
    var kind: String?
    var title: String?
    var hint: String?
    var options: [PromptOption]?
    var selected: Int?
    var revision: String?
    var source: String?
    var readOnly: Bool?
    var verified: Bool?
    var descriptions: [String]?
    var questionCount: Int?
    var checked: [Bool]?
    var choices: [String]?
    var cursor: Bool?
    var more: Bool?
    var summary: String?
    var blockingReason: String?
    var navigation: PromptNavigation?
    /// Codex command menu revision as scraped from the screen;
    /// `position.commandRevision` must equal it (web `actionable`).
    var screenRevision: String?
    /// Verified terminal-position ticket for a Codex command
    /// approval (0.114 `command_card`), same shape as `navigation`.
    var position: PromptNavigation?
    /// Why a cursor menu has no navigation ticket
    /// (input_mode / overlapping_menu / unverified_process).
    var navigationNote: String?

    enum CodingKeys: String, CodingKey {
        case kind, title, hint, options, selected, revision, source, verified
        case descriptions, checked, choices, cursor, more, summary, navigation
        case position
        case readOnly = "read_only"
        case questionCount = "question_count"
        case blockingReason = "blocking_reason"
        case screenRevision = "screen_revision"
        case navigationNote = "navigation_note"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = c.flexibleString(forKey: .kind)
        title = c.flexibleString(forKey: .title)
        hint = c.flexibleString(forKey: .hint)
        options = try? c.decode([PromptOption].self, forKey: .options)
        selected = c.flexibleInt(forKey: .selected)
        revision = c.flexibleString(forKey: .revision)
        source = c.flexibleString(forKey: .source)
        readOnly = c.flexibleBool(forKey: .readOnly)
        verified = c.flexibleBool(forKey: .verified)
        descriptions = try? c.decode([String].self, forKey: .descriptions)
        questionCount = c.flexibleInt(forKey: .questionCount)
        checked = try? c.decode([Bool].self, forKey: .checked)
        choices = try? c.decode([String].self, forKey: .choices)
        cursor = c.flexibleBool(forKey: .cursor)
        more = c.flexibleBool(forKey: .more)
        summary = c.flexibleString(forKey: .summary)
        blockingReason = c.flexibleString(forKey: .blockingReason)
        navigation = try? c.decode(PromptNavigation.self, forKey: .navigation)
        screenRevision = c.flexibleString(forKey: .screenRevision)
        position = try? c.decode(PromptNavigation.self, forKey: .position)
        navigationNote = c.flexibleString(forKey: .navigationNote)
    }

    // MARK: operability grading (mirrors web prompt-card.js)

    var isCodexCommandApproval: Bool {
        source == "codex_command_approval" && !(revision ?? "").isEmpty
    }

    /// Screen-only Codex approval notice (no hook match). Web
    /// `directCard` upgrades it to a shortcut card when the live
    /// screen still matches; the card re-inspects before sending.
    var isCodexScreenNotice: Bool {
        source == "codex_screen_notice" && !(revision ?? "").isEmpty
    }

    var isCursorMenu: Bool { source == "cursor_menu_notice" }

    /// Verified position ticket for this exact command menu
    /// (web `actionable`, first clause). Confirming goes through
    /// POST /position, never /prompt/choose, and covers the
    /// native-only "remember prefix" row too.
    var hasVerifiedPosition: Bool {
        guard isCodexCommandApproval, readOnly == false,
              let position, position.confirmCache == true,
              position.hasTicket,
              let commandRevision = position.commandRevision,
              !commandRevision.isEmpty else { return false }
        return commandRevision == screenRevision
    }

    /// Hook-verified menu answerable via POST /prompt/choose
    /// (web `actionable`, second clause). The choose route still
    /// re-captures and rejects a stale revision with 409; its
    /// payload is unchanged in 0.113.1–0.117
    /// ({index|key: Tab/BTab, revision}; toggle/value are 422).
    var isVerifiedChoose: Bool {
        verified == true && readOnly == false
            && !(revision ?? "").isEmpty
            && (source == "hermes_clarify" || source == "codex_command_approval")
    }

    /// Harness cursor menu the owner can confirm end-to-end
    /// (0.115: Hermes/Kimi/Claude/Codex/Gemini/OpenCode menus).
    /// `read_only` flips to false only with `confirm_cache`.
    var hasConfirmableNavigation: Bool {
        guard let navigation, navigation.confirmCache == true,
              navigation.hasTicket else { return false }
        return readOnly == false
    }

    /// Navigation ticket without confirm proof: the selection can
    /// be synced into the terminal, final confirm stays there.
    var hasSyncableNavigation: Bool {
        guard let navigation, navigation.hasTicket else { return false }
        return navigation.confirmCache != true
    }

    /// Answerable in-card by a verified path (choose or position).
    /// Unverified Codex approvals are *also* operable, but only
    /// via the explicit shortcut key below — not via choose.
    var isAnswerable: Bool {
        isVerifiedChoose || hasVerifiedPosition || hasConfirmableNavigation
    }

    /// Rows may be tapped to select locally. Codex cards stay
    /// selectable even unverified (the shortcut needs a choice);
    /// cursor menus need a navigation ticket; everything else
    /// (generic notices, follow-ups, tool permission) is display.
    var canSelectLocally: Bool {
        isAnswerable || isCodexCommandApproval || isCodexScreenNotice
            || navigation?.hasTicket == true
    }

    /// Explicit one-key Codex shortcut (web `directCard` +
    /// `directKey`, 0.117): unverified approvals send y/p/Escape
    /// directly; on a verified card only the native-only
    /// "remember prefix" row shortcuts (p), the rest use choose.
    /// A verified position ticket supersedes shortcuts entirely.
    /// Returns nil when the pane cannot take terminal keys.
    func codexShortcutKey(index: Int, canUseTerminal: Bool) -> String? {
        guard canUseTerminal, position == nil else { return nil }
        let rows = displayOptions
        guard (isCodexCommandApproval || isCodexScreenNotice),
              [2, 3].contains(rows.count),
              rows.indices.contains(index) else { return nil }
        if isCodexCommandApproval {
            if verified == true && !rows.contains(where: { $0.nativeOnly == true }) {
                return nil
            }
            if verified == true && rows[index].nativeOnly != true {
                return nil
            }
        }
        return Self.codexKey(index: index, count: rows.count)
    }

    /// Secondary "direct key" fallback web offers beside a
    /// verified confirm (paintCursor's alternate button).
    func codexManualKey(index: Int, canUseTerminal: Bool) -> String? {
        guard canUseTerminal, isCodexCommandApproval, isAnswerable,
              [2, 3].contains(displayOptions.count),
              displayOptions.indices.contains(index) else { return nil }
        return Self.codexKey(index: index, count: displayOptions.count)
    }

    private static func codexKey(index: Int, count: Int) -> String {
        // Not y/n: Codex is y (once) / p (remember prefix) / Esc.
        if index == 0 { return "y" }
        if index == count - 1 { return "Escape" }
        return "p"
    }

    /// Rows to render: structured `options`, or synthesized from
    /// the cursor-menu `choices` (+ descriptions/checked/selected).
    var displayOptions: [PromptOption] {
        if let options, !options.isEmpty { return options }
        guard let choices else { return [] }
        return choices.enumerated().map { offset, label in
            PromptOption(
                label: label,
                index: offset,
                selected: selected == offset,
                description: descriptions.flatMap {
                    $0.indices.contains(offset) ? $0[offset] : nil
                },
                checked: checked.flatMap {
                    $0.indices.contains(offset) ? $0[offset] : nil
                })
        }
    }
}

struct PromptResponse: Decodable, Equatable {
    var pane: String?
    var prompt: Prompt?
    /// Screen tail, the fallback rendering when no menu is parsed.
    var screen: [String]?
}

// MARK: - native form (structured questions)

struct NativeFormQuestion: Decodable, Identifiable {
    var id: String
    var title: String?
    var description: String?
    var choices: [String]
    var multi: Bool
    var other: Bool

    enum CodingKeys: String, CodingKey {
        case id, title, description, choices, multi, other
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        title = c.flexibleString(forKey: .title)
        description = c.flexibleString(forKey: .description)
        choices = (try? c.decode([String].self, forKey: .choices)) ?? []
        multi = c.flexibleBool(forKey: .multi) ?? false
        other = c.flexibleBool(forKey: .other) ?? false
    }
}

struct NativeForm: Decodable {
    var provider: String?
    var kind: String?
    var revision: String?
    var questions: [NativeFormQuestion]
    var approvalType: String?
    var requestId: String?
    var prefixChoice: PromptPrefixChoice?

    enum CodingKeys: String, CodingKey {
        case provider, kind, revision, questions
        case approvalType = "approval_type"
        case requestId = "request_id"
        case prefixChoice = "prefix_choice"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        provider = c.flexibleString(forKey: .provider)
        kind = c.flexibleString(forKey: .kind)
        revision = c.flexibleString(forKey: .revision)
        questions = (try? c.decode([NativeFormQuestion].self, forKey: .questions)) ?? []
        approvalType = c.flexibleString(forKey: .approvalType)
        requestId = c.flexibleString(forKey: .requestId)
        prefixChoice = try? c.decode(PromptPrefixChoice.self,
                                     forKey: .prefixChoice)
    }
}

struct NativeFormResponse: Decodable {
    /// "open" while a form waits; "closed" / "unavailable" otherwise.
    var status: String?
    var form: NativeForm?
    var forms: [NativeForm]?

    var allForms: [NativeForm] {
        if let forms, !forms.isEmpty { return forms }
        if let form { return [form] }
        return []
    }
}

struct StatusResponse: Decodable {
    var status: String?
}

// MARK: - message queue

struct QueueItem: Decodable, Identifiable, Equatable {
    var id: String
    var pane: String?
    var text: String?
    var submit: Bool?
    /// "queue" (wait for turn end) | "steer" (interrupt + send now)
    var mode: String?
    var state: String?
    var attempts: Int?
    var created: Double?
    var updated: Double?
    var error: String?
    /// Failed after dispatch began (message_queue.as_dict): the
    /// text may already have reached the pane, so it must never
    /// be replayed — web labels it 发送未确认, not 发送失败.
    var uncertain: Bool?

    enum CodingKeys: String, CodingKey {
        case id, pane, text, submit, mode, state, attempts, created, updated, error
        case uncertain
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        pane = c.flexibleString(forKey: .pane)
        text = c.flexibleString(forKey: .text)
        submit = c.flexibleBool(forKey: .submit)
        mode = c.flexibleString(forKey: .mode)
        state = c.flexibleString(forKey: .state)
        attempts = c.flexibleInt(forKey: .attempts)
        created = c.flexibleDouble(forKey: .created)
        updated = c.flexibleDouble(forKey: .updated)
        error = c.flexibleString(forKey: .error)
        uncertain = c.flexibleBool(forKey: .uncertain)
    }

    var encodedId: String {
        id.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? id
    }
}

/// One background terminal of a shared Codex session
/// (codex_shared.runtime jobs; command already server-truncated).
struct NativeQueueJob: Decodable, Equatable {
    var pid: Int?
    var command: String

    enum CodingKeys: String, CodingKey { case pid, command }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pid = c.flexibleInt(forKey: .pid)
        command = c.flexibleString(forKey: .command) ?? ""
    }
}

/// The harness's own queue: Kimi's screen queue
/// (providers/kimi_screen.native_queue, no provider/jobs) or a
/// shared Codex session's native queue + background terminals
/// (codex_shared.runtime: provider "codex", steer always false,
/// jobs nil when the owner predates backgroundTerminals).
struct NativeQueue: Decodable, Equatable {
    var provider: String?
    var items: [String]
    var steer: Bool
    /// More native items exist beyond the returned page.
    var more: Bool
    var jobs: [NativeQueueJob]?
    /// More background terminals exist beyond the returned page.
    var moreJobs: Bool

    enum CodingKeys: String, CodingKey {
        case provider, items, steer, more, jobs
        case moreJobs = "more_jobs"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        provider = c.flexibleString(forKey: .provider)
        items = (try? c.decode([String].self, forKey: .items)) ?? []
        steer = c.flexibleBool(forKey: .steer) ?? false
        more = c.flexibleBool(forKey: .more) ?? false
        jobs = try? c.decode([NativeQueueJob].self, forKey: .jobs)
        moreJobs = c.flexibleBool(forKey: .moreJobs) ?? false
    }

    /// Web renderQueueStrip gating: a native block with only
    /// background jobs (no queued texts) still shows.
    var hasContent: Bool { !items.isEmpty || !(jobs?.isEmpty ?? true) }
}

struct QueueResponse: Decodable {
    var pane: String?
    var items: [QueueItem]?
    var native: NativeQueue?

    enum CodingKeys: String, CodingKey { case pane, items, native }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pane = c.flexibleString(forKey: .pane)
        items = try? c.decode([QueueItem].self, forKey: .items)
        native = try? c.decode(NativeQueue.self, forKey: .native)
    }
}
