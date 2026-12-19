import Foundation

// Batch E API surface: remote hosts, federation, plugins, tunnel,
// external bots, harness versions. Endpoints verified against
// tmux_web.py / plugin_api.py:
//   /api/remote-hosts[/scan-key|/test|/{id}|/reorder]
//   /api/fed/nodes[/{id}/probe], /api/fed/policy, /api/fed/tokens[/{id}]
//   /api/plugins[/{name}/enable|disable]   (plugin_api.py)
//   /api/tunnel[/start|/stop]
//   /api/ext-bots[/{name}[/notify-test]]
//   /api/hosts/{host}/harnesses
// One-time secrets (fed token plaintext, ext-bot token/secret) only
// ever appear in the create response; callers must show them at once.
// Decoding is fully tolerant: every field optional, flexible types.

private func adminEncode(_ segment: String) -> String {
    var allowed = CharacterSet.alphanumerics
    allowed.insert(charactersIn: "-._~")
    return segment.addingPercentEncoding(withAllowedCharacters: allowed) ?? segment
}

// MARK: - Remote hosts

struct RemoteHostRow: Decodable, Identifiable {
    var id: String
    var name: String?
    var hostname: String?
    var port: Int?
    var username: String?
    var authType: String?
    var fingerprint: String?
    var createdAt: Double?
    var enabled: Bool?
    var position: Int?
    var jumpHostId: String?
    var jumpSpec: String?
    var tmuxPath: String?
    var transport: String?
    var agentOnline: Bool?
    var agentLastSeen: Double?
    var jumpPath: String?

    enum CodingKeys: String, CodingKey {
        case id, name, hostname, port, username, fingerprint, enabled
        case position, transport
        case authType = "auth_type"
        case createdAt = "created_at"
        case jumpHostId = "jump_host_id"
        case jumpSpec = "jump_spec"
        case tmuxPath = "tmux_path"
        case agentOnline = "agent_online"
        case agentLastSeen = "agent_last_seen"
        case jumpPath = "jump_path"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        name = c.flexibleString(forKey: .name)
        hostname = c.flexibleString(forKey: .hostname)
        port = c.flexibleInt(forKey: .port)
        username = c.flexibleString(forKey: .username)
        authType = c.flexibleString(forKey: .authType)
        fingerprint = c.flexibleString(forKey: .fingerprint)
        createdAt = c.flexibleDouble(forKey: .createdAt)
        enabled = c.flexibleBool(forKey: .enabled)
        position = c.flexibleInt(forKey: .position)
        jumpHostId = c.flexibleString(forKey: .jumpHostId)
        jumpSpec = c.flexibleString(forKey: .jumpSpec)
        tmuxPath = c.flexibleString(forKey: .tmuxPath)
        transport = c.flexibleString(forKey: .transport)
        agentOnline = c.flexibleBool(forKey: .agentOnline)
        agentLastSeen = c.flexibleDouble(forKey: .agentLastSeen)
        jumpPath = c.flexibleString(forKey: .jumpPath)
    }
}

private struct RemoteHostsResponse: Decodable { var hosts: [RemoteHostRow]? }

struct HostKeyScan: Decodable {
    var hostKey: String?
    var fingerprint: String?
    var algorithm: String?
    enum CodingKeys: String, CodingKey {
        case fingerprint, algorithm
        case hostKey = "host_key"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        hostKey = c.flexibleString(forKey: .hostKey)
        fingerprint = c.flexibleString(forKey: .fingerprint)
        algorithm = c.flexibleString(forKey: .algorithm)
    }
}

struct RemoteHostTestResult: Decodable {
    var sshOk: Bool?
    var tmuxOk: Bool?
    var paneCount: Int?
    var sessions: [String]?
    enum CodingKeys: String, CodingKey {
        case sessions
        case sshOk = "ssh_ok"
        case tmuxOk = "tmux_ok"
        case paneCount = "pane_count"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        sshOk = c.flexibleBool(forKey: .sshOk)
        tmuxOk = c.flexibleBool(forKey: .tmuxOk)
        paneCount = c.flexibleInt(forKey: .paneCount)
        sessions = try? c.decode([String].self, forKey: .sessions)
    }
}

/// Form payload shared by create / test / update. On update an empty
/// credential is omitted (server: omitted = keep stored value).
struct RemoteHostForm {
    var name = ""
    var hostname = ""
    var port = 22
    var username = ""
    var authType = "password"          // password | key | agent
    var credential = ""
    var hostKey = ""
    var fingerprint = ""
    var confirmFingerprint = ""
    var transport = "ssh"              // ssh | agent

    func body(includeCredential: Bool) -> [String: Any] {
        var b: [String: Any] = [
            "name": name, "hostname": hostname, "port": port,
            "username": username, "auth_type": authType,
            "transport": transport,
        ]
        if includeCredential || !credential.isEmpty {
            b["credential"] = credential
        }
        if !hostKey.isEmpty || !fingerprint.isEmpty {
            b["host_key"] = hostKey
            b["fingerprint"] = fingerprint
            b["confirm_fingerprint"] = confirmFingerprint
            b["verify"] = true
        }
        return b
    }
}

// MARK: - Federation

struct FedNodeRow: Decodable, Identifiable {
    var id: String
    var label: String?
    var prefix: String?
    var baseUrl: String?
    var fallbackUrl: String?
    var enabled: Bool?
    var allowBotCreate: Bool?
    var prefer: String?
    var routes: [String]?
    var createdAt: Double?

    enum CodingKeys: String, CodingKey {
        case id, label, prefix, enabled, prefer, routes
        case baseUrl = "base_url"
        case fallbackUrl = "fallback_url"
        case allowBotCreate = "allow_bot_create"
        case createdAt = "created_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        label = c.flexibleString(forKey: .label)
        prefix = c.flexibleString(forKey: .prefix)
        baseUrl = c.flexibleString(forKey: .baseUrl)
        fallbackUrl = c.flexibleString(forKey: .fallbackUrl)
        enabled = c.flexibleBool(forKey: .enabled)
        allowBotCreate = c.flexibleBool(forKey: .allowBotCreate)
        prefer = c.flexibleString(forKey: .prefer)
        routes = try? c.decode([String].self, forKey: .routes)
        createdAt = c.flexibleDouble(forKey: .createdAt)
    }
}

private struct FedNodesResponse: Decodable { var nodes: [FedNodeRow]? }

struct FedProbeResult: Decodable {
    var ok: Bool?
    var host: String?
    var panes: Int?
    var prefix: String?
    var learned: Bool?
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = c.flexibleBool(forKey: .ok)
        host = c.flexibleString(forKey: .host)
        panes = c.flexibleInt(forKey: .panes)
        prefix = c.flexibleString(forKey: .prefix)
        learned = c.flexibleBool(forKey: .learned)
    }
    enum CodingKeys: String, CodingKey { case ok, host, panes, prefix, learned }
}

struct FedPolicy: Decodable {
    var allow: [String: Bool]
    var labels: [String: String]
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        allow = (try? c.decode([String: Bool].self, forKey: .allow)) ?? [:]
        labels = (try? c.decode([String: String].self, forKey: .labels)) ?? [:]
    }
    enum CodingKeys: String, CodingKey { case allow, labels }
}

struct FedTokenRow: Decodable, Identifiable {
    var id: String
    var label: String?
    var scopes: [String]?
    var createdAt: Double?
    var expiresAt: Double?
    var revoked: Bool?
    /// Plaintext — only present in the create response, shown once.
    var token: String?

    enum CodingKeys: String, CodingKey {
        case id, label, scopes, revoked, token
        case createdAt = "created_at"
        case expiresAt = "expires_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        label = c.flexibleString(forKey: .label)
        scopes = try? c.decode([String].self, forKey: .scopes)
        createdAt = c.flexibleDouble(forKey: .createdAt)
        expiresAt = c.flexibleDouble(forKey: .expiresAt)
        revoked = c.flexibleBool(forKey: .revoked)
        token = c.flexibleString(forKey: .token)
    }
}

private struct FedTokensResponse: Decodable { var tokens: [FedTokenRow]? }

// MARK: - Plugins / tunnel / ext-bots / harness

struct PluginRow: Decodable, Identifiable {
    var name: String
    var displayName: String?
    var version: String?
    var description: String?
    var enabled: Bool?
    var loaded: Bool?
    var firstParty: Bool?
    var error: String?
    var permissions: [String]?
    var tools: [String]?
    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name, version, description, enabled, loaded, error
        case permissions, tools
        case displayName = "display_name"
        case firstParty = "first_party"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name) ?? UUID().uuidString
        displayName = c.flexibleString(forKey: .displayName)
        version = c.flexibleString(forKey: .version)
        description = c.flexibleString(forKey: .description)
        enabled = c.flexibleBool(forKey: .enabled)
        loaded = c.flexibleBool(forKey: .loaded)
        firstParty = c.flexibleBool(forKey: .firstParty)
        error = c.flexibleString(forKey: .error)
        permissions = try? c.decode([String].self, forKey: .permissions)
        tools = try? c.decode([String].self, forKey: .tools)
    }
}

struct PluginsResponse: Decodable {
    var api: Int?
    var plugins: [PluginRow]?
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        api = c.flexibleInt(forKey: .api)
        plugins = try? c.decode([PluginRow].self, forKey: .plugins)
    }
    enum CodingKeys: String, CodingKey { case api, plugins }
}

struct TunnelStatus: Decodable {
    struct Tailscale: Decodable {
        var installed: Bool?
        var running: Bool?
        var addresses: [String]?
        var hostname: String?
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            installed = c.flexibleBool(forKey: .installed)
            running = c.flexibleBool(forKey: .running)
            addresses = try? c.decode([String].self, forKey: .addresses)
            hostname = c.flexibleString(forKey: .hostname)
        }
        enum CodingKeys: String, CodingKey {
            case installed, running, addresses, hostname
        }
    }
    var enabled: Bool?
    var running: Bool?
    var url: String?
    var error: String?
    var binary: String?
    var tailscale: Tailscale?

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        enabled = c.flexibleBool(forKey: .enabled)
        running = c.flexibleBool(forKey: .running)
        url = c.flexibleString(forKey: .url)
        error = c.flexibleString(forKey: .error)
        binary = c.flexibleString(forKey: .binary)
        tailscale = try? c.decode(Tailscale.self, forKey: .tailscale)
    }
    enum CodingKeys: String, CodingKey {
        case enabled, running, url, error, binary, tailscale
    }
}

struct ExtBotRow: Decodable, Identifiable {
    var name: String
    var webhookUrl: String?
    var created: Double?
    var seen: Double?
    var notifyEmail: String?
    var waiting: Int?
    var number: Int?
    /// One-time secrets — only in the create response.
    var token: String?
    var webhookSecret: String?
    var base: String?
    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name, created, seen, waiting, number, token, base
        case webhookUrl = "webhook_url"
        case notifyEmail = "notify_email"
        case webhookSecret = "webhook_secret"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name) ?? UUID().uuidString
        webhookUrl = c.flexibleString(forKey: .webhookUrl)
        created = c.flexibleDouble(forKey: .created)
        seen = c.flexibleDouble(forKey: .seen)
        notifyEmail = c.flexibleString(forKey: .notifyEmail)
        waiting = c.flexibleInt(forKey: .waiting)
        number = c.flexibleInt(forKey: .number)
        token = c.flexibleString(forKey: .token)
        webhookSecret = c.flexibleString(forKey: .webhookSecret)
        base = c.flexibleString(forKey: .base)
    }
}

struct ExtBotsResponse: Decodable {
    struct Mail: Decodable {
        var host: String?
        var port: Int?
        var user: String?
        var passwordSet: Bool?
        var ready: Bool?
        enum CodingKeys: String, CodingKey {
            case host, port, user, ready
            case passwordSet = "password_set"
        }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            host = c.flexibleString(forKey: .host)
            port = c.flexibleInt(forKey: .port)
            user = c.flexibleString(forKey: .user)
            passwordSet = c.flexibleBool(forKey: .passwordSet)
            ready = c.flexibleBool(forKey: .ready)
        }
    }
    var bots: [ExtBotRow]?
    var mail: Mail?
    var server: String?

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        bots = try? c.decode([ExtBotRow].self, forKey: .bots)
        mail = try? c.decode(Mail.self, forKey: .mail)
        server = c.flexibleString(forKey: .server)
    }
    enum CodingKeys: String, CodingKey { case bots, mail, server }
}

struct HarnessRow: Decodable, Identifiable {
    var name: String
    var installed: Bool?
    var version: String?
    var upgrade: Bool?
    var probeError: String?
    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name, installed, version, upgrade
        case probeError = "probe_error"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name) ?? UUID().uuidString
        installed = c.flexibleBool(forKey: .installed)
        version = c.flexibleString(forKey: .version)
        upgrade = c.flexibleBool(forKey: .upgrade)
        probeError = c.flexibleString(forKey: .probeError)
    }
}

private struct HarnessesResponse: Decodable { var items: [HarnessRow]? }

// MARK: - API

extension APIClient {

    // Remote hosts
    func remoteHosts() async throws -> [RemoteHostRow] {
        let r: RemoteHostsResponse = try await twSend(twRequest("/api/remote-hosts"))
        return r.hosts ?? []
    }

    func scanHostKey(hostname: String, port: Int) async throws -> HostKeyScan {
        try await twSend(twRequest("/api/remote-hosts/scan-key", method: "POST",
                                   jsonBody: ["hostname": hostname, "port": port]))
    }

    func testRemoteHost(_ form: RemoteHostForm) async throws -> RemoteHostTestResult {
        try await twSend(twRequest("/api/remote-hosts/test", method: "POST",
                                   jsonBody: form.body(includeCredential: true)))
    }

    func createRemoteHost(_ form: RemoteHostForm) async throws {
        try await twSendVoid(twRequest("/api/remote-hosts", method: "POST",
                                       jsonBody: form.body(includeCredential: true)))
    }

    func updateRemoteHost(id: String, _ form: RemoteHostForm) async throws {
        try await twSendVoid(twRequest("/api/remote-hosts/\(adminEncode(id))",
                                       method: "PUT",
                                       jsonBody: form.body(includeCredential: false)))
    }

    func deleteRemoteHost(id: String) async throws {
        try await twSendVoid(twRequest("/api/remote-hosts/\(adminEncode(id))",
                                       method: "DELETE"))
    }

    // Federation nodes / policy / tokens
    func fedNodes() async throws -> [FedNodeRow] {
        let r: FedNodesResponse = try await twSend(twRequest("/api/fed/nodes"))
        return r.nodes ?? []
    }

    func createFedNode(label: String, token: String, baseUrl: String,
                       fallbackUrl: String, prefix: String,
                       allowBotCreate: Bool) async throws {
        try await twSendVoid(twRequest("/api/fed/nodes", method: "POST", jsonBody: [
            "label": label, "token": token, "base_url": baseUrl,
            "fallback_url": fallbackUrl, "prefix": prefix,
            "allow_bot_create": allowBotCreate,
        ]))
    }

    func deleteFedNode(id: String) async throws {
        try await twSendVoid(twRequest("/api/fed/nodes/\(adminEncode(id))",
                                       method: "DELETE"))
    }

    func probeFedNode(id: String) async throws -> FedProbeResult {
        try await twSend(twRequest("/api/fed/nodes/\(adminEncode(id))/probe",
                                   method: "POST", jsonBody: [:]))
    }

    func fedPolicy() async throws -> FedPolicy {
        try await twSend(twRequest("/api/fed/policy"))
    }

    func setFedPolicy(_ allow: [String: Bool]) async throws -> FedPolicy {
        let body = allow.mapValues { $0 as Any }
        return try await twSend(twRequest("/api/fed/policy", method: "POST",
                                          jsonBody: body))
    }

    func fedTokens() async throws -> [FedTokenRow] {
        let r: FedTokensResponse = try await twSend(twRequest("/api/fed/tokens"))
        return r.tokens ?? []
    }

    /// Returns the row with plaintext `token` — shown this once only.
    func createFedToken(label: String, scopes: [String],
                        ttl: Int) async throws -> FedTokenRow {
        try await twSend(twRequest("/api/fed/tokens", method: "POST", jsonBody: [
            "label": label, "scopes": scopes, "panes": "all", "ttl": ttl,
        ]))
    }

    func deleteFedToken(id: String) async throws {
        try await twSendVoid(twRequest("/api/fed/tokens/\(adminEncode(id))",
                                       method: "DELETE"))
    }

    // Plugins / tunnel / ext-bots / harness
    func plugins() async throws -> PluginsResponse {
        try await twSend(twRequest("/api/plugins"))
    }

    func setPlugin(name: String, enabled: Bool) async throws {
        try await twSendVoid(twRequest(
            "/api/plugins/\(adminEncode(name))/\(enabled ? "enable" : "disable")",
            method: "POST", jsonBody: [:]))
    }

    func tunnelStatus() async throws -> TunnelStatus {
        try await twSend(twRequest("/api/tunnel"))
    }

    func setTunnel(running: Bool) async throws -> TunnelStatus {
        try await twSend(twRequest("/api/tunnel/\(running ? "start" : "stop")",
                                   method: "POST", jsonBody: [:]))
    }

    func extBots() async throws -> ExtBotsResponse {
        try await twSend(twRequest("/api/ext-bots"))
    }

    /// Returns the row with one-time `token` / `webhookSecret`.
    func createExtBot(name: String, webhookUrl: String,
                      notifyEmail: String) async throws -> ExtBotRow {
        try await twSend(twRequest("/api/ext-bots", method: "POST", jsonBody: [
            "name": name, "webhook_url": webhookUrl,
            "notify_email": notifyEmail,
        ]))
    }

    func deleteExtBot(name: String) async throws {
        try await twSendVoid(twRequest("/api/ext-bots/\(adminEncode(name))",
                                       method: "DELETE"))
    }

    func notifyTestExtBot(name: String) async throws {
        try await twSendVoid(twRequest(
            "/api/ext-bots/\(adminEncode(name))/notify-test",
            method: "POST", jsonBody: [:]))
    }

    func harnesses(host: String) async throws -> [HarnessRow] {
        let r: HarnessesResponse = try await twSend(
            twRequest("/api/hosts/\(adminEncode(host))/harnesses"))
        return r.items ?? []
    }
}
