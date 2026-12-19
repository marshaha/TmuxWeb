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
        var nativeForm: Bool?
        var share: Bool?

        enum CodingKeys: String, CodingKey {
            case transcript, terminal, relay, share
            case nativeForm = "native_form"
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

    enum CodingKeys: String, CodingKey { case id, role, text, timestamp }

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

struct PromptResponse: Decodable {
    var pane: String?
    // The menu payload shape varies by provider; the raw JSON is kept
    // for the answer UI, `screen` is the fallback rendering.
    var screen: [String]?
}
