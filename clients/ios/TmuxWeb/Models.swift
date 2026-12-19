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
    var status: String?
    var error: String?
    var panes: [Pane]?

    var displayName: String { name ?? id }
    var isOnline: Bool { status == nil || status == "online" }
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
        case id, number, session, window, index, title, command, path, provider, capabilities
        case hostId = "host_id"
        case hostName = "host_name"
        case windowName = "window_name"
        case customName = "custom_name"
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
        capabilities = try? c.decode(Capabilities.self, forKey: .capabilities)
    }

    var displayTitle: String {
        if let customName, !customName.isEmpty { return customName }
        if let title, !title.isEmpty { return title }
        return windowName ?? session ?? id
    }

    var hasChat: Bool { capabilities?.transcript ?? (provider != nil) }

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

struct TranscriptResponse: Decodable {
    var messages: [ChatMessage]?
    var signature: String?
    var unchanged: Bool?
    var incremental: Bool?
    var waiting: Bool?
    var hasMore: Bool?
    var sessionId: String?
    var longPoll: Bool?

    enum CodingKeys: String, CodingKey {
        case messages, signature, unchanged, incremental, waiting
        case hasMore = "has_more"
        case sessionId = "session_id"
        case longPoll = "long_poll"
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

    enum CodingKeys: String, CodingKey {
        case label, index, selected, description, checked, recommended
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        label = c.flexibleString(forKey: .label)
        index = c.flexibleInt(forKey: .index)
        selected = c.flexibleBool(forKey: .selected)
        description = c.flexibleString(forKey: .description)
        checked = c.flexibleBool(forKey: .checked)
        recommended = c.flexibleBool(forKey: .recommended)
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

    enum CodingKeys: String, CodingKey {
        case kind, title, hint, options, selected, revision, source, verified, descriptions
        case readOnly = "read_only"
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

struct QueueItem: Decodable, Identifiable {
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

struct QueueResponse: Decodable {
    var pane: String?
    var items: [QueueItem]?
}
