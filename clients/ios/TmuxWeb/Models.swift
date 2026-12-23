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
    /// Reachability only; pane-list freshness is listingState.
    /// An SSH host with no WS client still reports online here.
    var status: String?
    var listingState: String?   // fresh | cached | unavailable
    var stale: Bool?
    var error: String?
    var panes: [Pane]?
    /// dsh structured chats ride on the owner host row.
    var chatSessions: [DSHSession]?
    /// dsh workspaces in the harness's own order; empty ones stay
    /// listed in the sidebar tree (web dshGroups).
    var dshWorkspaces: [DSHWorkspace]?

    var displayName: String { name ?? id }
    var isOnline: Bool { status == nil || status == "online" }
    /// Sidebar badge separating connectivity from listing state:
    /// nil when online with a fresh list (the quiet common case).
    var statusBadge: String? {
        switch (isOnline, listingState) {
        case (true, "cached"): return "列表缓存"
        case (true, "unavailable"): return "列表不可用"
        case (false, "cached"): return "不可达 · 列表缓存"
        case (false, _): return "不可达"
        default: return nil
        }
    }

    enum CodingKeys: String, CodingKey {
        case id, name, kind, status, stale, error, panes
        case listingState = "listing_state"
        case chatSessions = "chat_sessions"
        case dshWorkspaces = "dsh_workspaces"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        name = c.flexibleString(forKey: .name)
        kind = c.flexibleString(forKey: .kind)
        status = c.flexibleString(forKey: .status)
        listingState = c.flexibleString(forKey: .listingState)
        stale = c.flexibleBool(forKey: .stale)
        error = c.flexibleString(forKey: .error)
        panes = try? c.decode([Pane].self, forKey: .panes)
        chatSessions = try? c.decode([DSHSession].self, forKey: .chatSessions)
        dshWorkspaces = try? c.decode([DSHWorkspace].self, forKey: .dshWorkspaces)
    }
}

struct HostsResponse: Decodable {
    var hosts: [Host]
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
    /// tmux target string (session:window.pane), for search.
    var target: String?
    var botChat: String?
    /// tmux pane_pid (stringly-typed); harness restart-batch
    /// identity check needs it, like web harness-maintenance.
    var panePid: String?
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

        enum CodingKeys: String, CodingKey {
            case transcript, terminal, relay, share
            case nativeForm = "native_form"
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            transcript = c.flexibleBool(forKey: .transcript)
            terminal = c.flexibleBool(forKey: .terminal)
            relay = c.flexibleBool(forKey: .relay)
            nativeForm = c.flexibleString(forKey: .nativeForm)
            share = c.flexibleBool(forKey: .share)
        }
    }

    enum CodingKeys: String, CodingKey {
        case id, number, session, window, index, title, command, path, provider, prefix, target, capabilities, active
        case hostId = "host_id"
        case hostName = "host_name"
        case windowName = "window_name"
        case customName = "custom_name"
        case botChat = "bot_chat"
        case panePid = "pane_pid"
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
        target = c.flexibleString(forKey: .target)
        botChat = c.flexibleString(forKey: .botChat)
        panePid = c.flexibleString(forKey: .panePid)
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

    var isBot: Bool { botChat != nil && !(botChat ?? "").isEmpty }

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

struct ChatMessage: Decodable, Identifiable, Hashable {
    var id: String
    var role: String?
    var text: String?
    var timestamp: String?
    var kind: String?
    var turnFinal: Bool?
    var failed: Bool?

    enum CodingKeys: String, CodingKey {
        case id, role, text, timestamp, kind, failed
        case turnFinal = "turn_final"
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
}

struct PaneStatusResponse: Decodable {
    var observedAt: Double?
    var panes: [PaneStatus]?

    enum CodingKeys: String, CodingKey {
        case panes
        case observedAt = "observed_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        observedAt = c.flexibleDouble(forKey: .observedAt)
        panes = try? c.decode([PaneStatus].self, forKey: .panes)
    }
}

// MARK: - prompt menu (screen-scraped)

struct PromptOption: Decodable {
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
struct PromptNavigation: Decodable {
    var identity: String?
    var snapshot: String?
    var state: String?
    var checked: [Bool]?
    var locked: [Int]?
    var submit: Int?
    var confirmCache: Bool?

    enum CodingKeys: String, CodingKey {
        case identity, snapshot, state, checked, locked, submit
        case confirmCache = "confirm_cache"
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
    }
}

struct Prompt: Decodable {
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

    enum CodingKeys: String, CodingKey {
        case kind, title, hint, options, selected, revision, source, verified
        case descriptions, checked, choices, cursor, more, summary, navigation
        case readOnly = "read_only"
        case questionCount = "question_count"
        case blockingReason = "blocking_reason"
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
    }

    /// Only verified menus from known structured sources may be
    /// answered by tapping; everything else is terminal-only, the
    /// screen scrape is not trusted enough to send keys blind.
    var isAnswerable: Bool {
        verified == true && readOnly == false
            && (source == "hermes_clarify" || source == "codex_command_approval")
    }
}

struct PromptResponse: Decodable {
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

    enum CodingKeys: String, CodingKey {
        case provider, kind, revision, questions
        case approvalType = "approval_type"
        case requestId = "request_id"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        provider = c.flexibleString(forKey: .provider)
        kind = c.flexibleString(forKey: .kind)
        revision = c.flexibleString(forKey: .revision)
        questions = (try? c.decode([NativeFormQuestion].self, forKey: .questions)) ?? []
        approvalType = c.flexibleString(forKey: .approvalType)
        requestId = c.flexibleString(forKey: .requestId)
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

    enum CodingKeys: String, CodingKey {
        case id, pane, text, submit, mode, state, attempts, created, updated, error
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
    }

    var encodedId: String {
        id.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? id
    }
}

/// Kimi's own screen queue (providers/kimi_screen.native_queue).
struct NativeQueue: Decodable, Equatable {
    var items: [String]
    var steer: Bool

    enum CodingKeys: String, CodingKey { case items, steer }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = (try? c.decode([String].self, forKey: .items)) ?? []
        steer = c.flexibleBool(forKey: .steer) ?? false
    }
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
