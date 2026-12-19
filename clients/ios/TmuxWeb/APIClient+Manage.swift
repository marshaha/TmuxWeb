import Foundation

// Batch C API surface: session management, shares, settings.
// Requests go through the tw* plumbing in APIClient+Home.swift
// (same credentials: Bearer token or shared login cookie).

extension APIClient {

    // MARK: - sessions

    func agents(host: String) async throws -> AgentsResponse {
        let encoded = host.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? host
        return try await twSend(try twRequest("/api/hosts/\(encoded)/agents"))
    }

    /// POST /api/sessions → 201. Returns the raw response decoded
    /// tolerantly; `session`/`panes` shapes vary by host kind.
    func createSession(host: String, name: String, path: String,
                       agent: String, fullAccess: Bool) async throws -> CreateSessionResponse {
        try await twSend(try twRequest("/api/sessions", method: "POST", jsonBody: [
            "host": host,
            "name": name,
            "path": path,
            "agent": agent,
            "full_access": fullAccess,
            "create_dir": true,
            "keep_open": true,
        ]))
    }

    func closePane(paneId: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))", method: "DELETE"))
    }

    /// Rename the conversation (custom name shown in the sidebar).
    func renameConversation(paneId: String, name: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/name", method: "POST",
            jsonBody: ["name": name]))
    }

    /// Rename the tmux window.
    func renameWindow(paneId: String, name: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/rename", method: "POST",
            jsonBody: ["name": name]))
    }

    // MARK: - shares

    func shares() async throws -> [ShareItem] {
        let resp: SharesResponse = try await twSend(try twRequest("/api/shares"))
        return resp.shares ?? []
    }

    func createShare(paneId: String, slug: String, password: String,
                     expiresIn: String, allowInput: Bool,
                     allowModelSwitch: Bool, allowTerminal: Bool) async throws {
        var body: [String: Any] = [
            "pane_id": paneId,
            "allow_input": allowInput,
            "allow_model_switch": allowModelSwitch,
            "allow_terminal": allowTerminal,
        ]
        if !slug.isEmpty { body["slug"] = slug }
        if !password.isEmpty { body["password"] = password }
        if !expiresIn.isEmpty { body["expires_in"] = expiresIn }
        try await twSendVoid(try twRequest("/api/shares", method: "POST",
                                           jsonBody: body))
    }

    func stopShare(id: String) async throws {
        let encoded = id.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? id
        try await twSendVoid(try twRequest(
            "/api/shares/\(encoded)/stop", method: "POST"))
    }

    func deleteShare(id: String) async throws {
        let encoded = id.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? id
        try await twSendVoid(try twRequest(
            "/api/shares/\(encoded)", method: "DELETE"))
    }

    // MARK: - settings / logout

    func settings() async throws -> ServerSettings {
        try await twSend(try twRequest("/api/settings"))
    }

    /// POST /logout. Best-effort: local credential clearing is the
    /// caller's job and must happen even if this fails.
    func logout() async throws {
        try await twSendVoid(try twRequest("/logout", method: "POST"))
    }
}

// MARK: - models (all fields tolerant / optional)

struct AgentsResponse: Decodable {
    var host: String?
    var agents: [AgentInfo]?
    var launchPermissions: [String]?

    enum CodingKeys: String, CodingKey {
        case host, agents
        case launchPermissions = "launch_permissions"
    }
}

struct AgentInfo: Decodable, Identifiable, Hashable {
    var name: String
    var label: String?
    var path: String?

    var id: String { name }
    var displayName: String {
        if let label, !label.isEmpty { return label }
        return name
    }

    enum CodingKeys: String, CodingKey { case name, label, path }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name) ?? ""
        label = c.flexibleString(forKey: .label)
        path = c.flexibleString(forKey: .path)
    }
}

struct CreateSessionResponse: Decodable {
    var host: String?
    var panes: [Pane]?
    /// Created-session summary; shape varies, keep the name only.
    var sessionName: String?

    enum CodingKeys: String, CodingKey { case host, panes, session }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        host = c.flexibleString(forKey: .host)
        panes = try? c.decode([Pane].self, forKey: .panes)
        if let s = c.flexibleString(forKey: .session) {
            sessionName = s
        } else if let nested = try? c.nestedContainer(
            keyedBy: SessionKeys.self, forKey: .session) {
            sessionName = nested.flexibleString(forKey: .session)
                ?? nested.flexibleString(forKey: .name)
        }
    }

    private enum SessionKeys: String, CodingKey { case session, name }
}

struct SharesResponse: Decodable {
    var shares: [ShareItem]?
}

struct ShareItem: Decodable, Identifiable, Hashable {
    var id: String
    var slug: String?
    var url: String?
    var paneId: String?
    var provider: String?
    var title: String?
    var createdAt: String?
    var expiresAt: String?
    var revoked: Bool?
    var passwordProtected: Bool?
    var allowInput: Bool?
    var allowModelSwitch: Bool?
    var allowTerminal: Bool?
    var status: String?

    enum CodingKeys: String, CodingKey {
        case id, slug, url, provider, title, revoked, status
        case paneId = "pane_id"
        case createdAt = "created_at"
        case expiresAt = "expires_at"
        case passwordProtected = "password_protected"
        case allowInput = "allow_input"
        case allowModelSwitch = "allow_model_switch"
        case allowTerminal = "allow_terminal"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        slug = c.flexibleString(forKey: .slug)
        url = c.flexibleString(forKey: .url)
        paneId = c.flexibleString(forKey: .paneId)
        provider = c.flexibleString(forKey: .provider)
        title = c.flexibleString(forKey: .title)
        createdAt = c.flexibleString(forKey: .createdAt)
        expiresAt = c.flexibleString(forKey: .expiresAt)
        revoked = c.flexibleBool(forKey: .revoked)
        passwordProtected = c.flexibleBool(forKey: .passwordProtected)
        allowInput = c.flexibleBool(forKey: .allowInput)
        allowModelSwitch = c.flexibleBool(forKey: .allowModelSwitch)
        allowTerminal = c.flexibleBool(forKey: .allowTerminal)
        status = c.flexibleString(forKey: .status)
    }

    var isActive: Bool {
        if revoked == true { return false }
        if let status { return status == "active" || status == "online" }
        return true
    }

    var displayTitle: String {
        if let title, !title.isEmpty { return title }
        return slug ?? paneId ?? id
    }
}

struct ServerSettings: Decodable {
    var release: String?
    var passwordSource: String?
    var hosts: Int?
    var apiToken: Bool?

    enum CodingKeys: String, CodingKey {
        case release, hosts
        case passwordSource = "password_source"
        case apiToken = "api_token"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        release = c.flexibleString(forKey: .release)
        passwordSource = c.flexibleString(forKey: .passwordSource)
        hosts = c.flexibleInt(forKey: .hosts)
        apiToken = c.flexibleBool(forKey: .apiToken)
    }
}
