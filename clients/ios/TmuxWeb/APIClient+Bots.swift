import Foundation

// Batch D (bots). Reuses ext* plumbing from APIClient+Files.swift.
// SessionCreateRequest fields verified in tmux_web.py (~1946):
// bot_id/bot_name/chat_id (≤24), host, name (required), agent,
// inherit_skills/inherit_mcp, create_dir, keep_open.
//
// Bot avatar: BotInfo.avatar carries the preset id (nil on
// older hosts / unset), set via
//   PUT /api/hosts/{host}/bots/{bot_id}/avatar {avatar}
// (empty avatar resets to the default).

struct BotInfo: Decodable, Identifiable, Hashable {
    var id: String
    var name: String?
    var agent: String?
    var home: String?
    var inheritSkills: Bool?
    var inheritMcp: Bool?
    var avatar: String?

    var displayName: String { name ?? id }

    enum CodingKeys: String, CodingKey {
        case id, name, agent, home, avatar
        case inheritSkills = "inherit_skills"
        case inheritMcp = "inherit_mcp"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        name = c.flexibleString(forKey: .name)
        agent = c.flexibleString(forKey: .agent)
        home = c.flexibleString(forKey: .home)
        avatar = c.flexibleString(forKey: .avatar)
        inheritSkills = c.flexibleBool(forKey: .inheritSkills)
        inheritMcp = c.flexibleBool(forKey: .inheritMcp)
    }
}

struct BotAgentInfo: Decodable, Identifiable, Hashable {
    var name: String
    var label: String?
    var path: String?
    var id: String { name }
    var displayName: String { label ?? name }
    enum CodingKeys: String, CodingKey { case name, label, path }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name) ?? ""
        label = c.flexibleString(forKey: .label)
        path = c.flexibleString(forKey: .path)
    }
}

struct HostAgents: Decodable {
    var host: String?
    var agents: [BotAgentInfo]
    var bots: [BotInfo]
    var botAgents: [String]
    var allowBotCreate: Bool?

    enum CodingKeys: String, CodingKey {
        case host, agents, bots
        case botAgents = "bot_agents"
        case allowBotCreate = "allow_bot_create"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        host = c.flexibleString(forKey: .host)
        agents = (try? c.decode([BotAgentInfo].self, forKey: .agents)) ?? []
        bots = (try? c.decode([BotInfo].self, forKey: .bots)) ?? []
        botAgents = (try? c.decode([String].self, forKey: .botAgents)) ?? []
        allowBotCreate = c.flexibleBool(forKey: .allowBotCreate)
    }
}

struct BotDocument: Decodable {
    var content: String
    var revision: String
    enum CodingKeys: String, CodingKey { case content, revision }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        content = c.flexibleString(forKey: .content) ?? ""
        revision = c.flexibleString(forKey: .revision) ?? ""
    }
}

struct BotShareLink: Decodable {
    var url: String
    enum CodingKeys: String, CodingKey { case url }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        url = c.flexibleString(forKey: .url) ?? ""
    }
}

/// POST /api/sessions response: {session:{session,pane_id?,path?},host,panes:[Pane]}
struct BotSessionResult: Decodable {
    var host: String?
    var panes: [Pane]
    var sessionName: String?
    var paneId: String?

    enum CodingKeys: String, CodingKey { case session, host, panes }
    private enum SessionKeys: String, CodingKey { case session, pane_id, path }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        host = c.flexibleString(forKey: .host)
        panes = (try? c.decode([Pane].self, forKey: .panes)) ?? []
        if let nested = try? c.nestedContainer(keyedBy: SessionKeys.self, forKey: .session) {
            sessionName = nested.flexibleString(forKey: .session)
            paneId = nested.flexibleString(forKey: .pane_id)
        } else {
            sessionName = c.flexibleString(forKey: .session)
            paneId = nil
        }
        if paneId == nil { paneId = panes.first?.id }
    }
}

extension APIClient {
    private func segment(_ value: String) -> String {
        value.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? value
    }

    func hostAgents(host: String) async throws -> HostAgents {
        let data = try await extSendData(
            try extRequest("/api/hosts/\(segment(host))/agents"))
        OfflineCache.saveBotCatalogData(host: host, data: data)
        return try JSONDecoder().decode(HostAgents.self, from: data)
    }

    /// 24-hex client-generated chat id (bot_home.ID shape).
    static func newChatId() -> String {
        (0..<3).map { _ in String(format: "%08x", UInt32.random(in: .min ... .max)) }.joined()
    }

    /// Create a bot (botName set, botId empty) or a new chat on an
    /// existing bot (botId set). Returns the created session/panes.
    /// Pass chatId to reuse an id from a failed attempt (web
    /// sidebar-bots keeps it on the button): the server treats a
    /// repeated chat_id as the same chat, so a retry after a lost
    /// response does not create a duplicate. Nil mints a fresh id.
    func createBotChat(host: String, botId: String = "", botName: String = "",
                       agent: String, name: String,
                       chatId: String? = nil,
                       inheritSkills: Bool = true,
                       inheritMcp: Bool = true) async throws -> BotSessionResult {
        var body: [String: Any] = [
            "host": host,
            "name": name,
            "agent": agent,
            "chat_id": chatId ?? Self.newChatId(),
            "inherit_skills": inheritSkills,
            "inherit_mcp": inheritMcp,
            "create_dir": true,
            "keep_open": true,
        ]
        if !botId.isEmpty { body["bot_id"] = botId }
        if !botName.isEmpty { body["bot_name"] = botName }
        return try await extSend(try extRequest(
            "/api/sessions", method: "POST", jsonBody: body))
    }

    func botDocument(host: String, ident: String, kind: String) async throws -> BotDocument {
        try await extSend(try extRequest(
            "/api/hosts/\(segment(host))/bots/\(segment(ident))/\(segment(kind))"))
    }

    func saveBotDocument(host: String, ident: String, kind: String,
                         content: String, revision: String) async throws -> BotDocument {
        try await extSend(try extRequest(
            "/api/hosts/\(segment(host))/bots/\(segment(ident))/\(segment(kind))",
            method: "POST",
            jsonBody: ["content": content, "revision": revision]))
    }

    func setBotTools(host: String, ident: String,
                     inheritSkills: Bool, inheritMcp: Bool) async throws {
        try await extSendVoid(try extRequest(
            "/api/hosts/\(segment(host))/bots/\(segment(ident))/tools",
            method: "POST",
            jsonBody: ["inherit_skills": inheritSkills, "inherit_mcp": inheritMcp]))
    }

    /// Set the bot's avatar preset; empty resets to the
    /// default. Host/bot ride as percent-encoded segments
    /// (the existing segment() behaviour: alphanumerics
    /// only, so -._ etc. encode too).
    func setBotAvatar(host: String, botId: String,
                      avatar: String) async throws {
        try await extSendVoid(try extRequest(
            "/api/hosts/\(segment(host))/bots/\(segment(botId))/avatar",
            method: "PUT", jsonBody: ["avatar": avatar]))
    }

    func deleteBot(host: String, ident: String) async throws {
        try await extSendVoid(try extRequest(
            "/api/hosts/\(segment(host))/bots/\(segment(ident))", method: "DELETE"))
    }

    /// Server returns a relative /share/<slug>; absolutize for sharing.
    func botShareLink(host: String, ident: String, password: String = "",
                      expiresIn: Int = 86400, writable: Bool = true) async throws -> URL {
        let link: BotShareLink = try await extSend(try extRequest(
            "/api/hosts/\(segment(host))/bots/\(segment(ident))/share-link",
            method: "POST",
            jsonBody: ["password": password, "expires_in": expiresIn,
                       "writable": writable]))
        if let absolute = URL(string: link.url), absolute.scheme != nil {
            return absolute
        }
        return config.baseURL.appendingPathComponent(
            link.url.trimmingCharacters(in: CharacterSet(charactersIn: "/")))
    }
}
