import Foundation

// Batch E API surface: remote hosts, federation, plugins, tunnel,
// external bots, harness versions. Endpoints verified against
// tmux_web.py / plugin_api.py:
//   /api/remote-hosts[/identities|/scan-key|/test|/{id}[/history]|/reorder]
//   /api/fed/nodes[/{id}/probe], /api/fed/policy, /api/fed/tokens[/{id}]
//   /api/plugins[/{name}/enable|disable]   (plugin_api.py)
//   /api/tunnel[/start|/stop]
//   /api/ext-bots[/{name}[/notify-test|/renotify|/relay|/rotate-token]]
//   /api/hosts/{host}/harnesses
// One-time secrets (fed token plaintext, ext-bot token/secret) only
// ever appear in the create / rotate-token response; callers must
// show them at once and never persist them.
// Decoding is fully tolerant: every field optional, flexible types.

private func adminEncode(_ segment: String) -> String {
    var allowed = CharacterSet.alphanumerics
    allowed.insert(charactersIn: "-._~")
    return segment.addingPercentEncoding(withAllowedCharacters: allowed) ?? segment
}

// MARK: - Remote hosts

/// One host-directory observation (tmuxweb/host_history.py). The
/// list endpoint embeds the newest as `connection`; the history
/// endpoint returns up to 48, newest first, consecutive identical
/// results coalesced (`since`/`count`). Connectivity (`status`),
/// pane-list state (`listing`) and the WS client (`agent_online`
/// on the row) are three separate signals since 0.94.0 — an SSH
/// host without a WS client is not offline.
struct HostConnection: Decodable, Identifiable {
    var at: Double?
    var status: String?          // online | offline (reachability)
    var listing: String?         // fresh | cached | unavailable
    var route: String?           // ssh | ws
    var auth: String?            // agent | key | password (ssh route)
    var stage: String?           // ok | setup | ws | jump | tcp | ssh | list
    var reason: String?
    var totalMs: Int?
    var panes: Int?
    var since: Double?
    var count: Int?
    var lastSuccess: Double?
    var tcpMs: Int?
    var jumpMs: Int?
    var wsMs: Int?
    var sshMs: Int?
    var listMs: Int?

    var id: Double { at ?? 0 }
    var isOk: Bool { stage == "ok" }
    var isStale: Bool {
        guard let at else { return true }
        return Date().timeIntervalSince1970 - at > 90
    }

    /// Mirrors web/hosts.html observationLabel().
    var observationLabel: String {
        if stage == "ok" { return "在线 · \(panes ?? 0) 个 pane" }
        let phase = ["setup": "连接准备", "ws": "WS", "jump": "跳板机",
                     "tcp": "TCP", "ssh": "SSH 会话", "list": "读取列表"][stage ?? ""]
            ?? "连接"
        let state = status == "offline" ? "不可达"
            : (listing == "cached" ? "列表缓存" : "列表不可用")
        let why = (reason?.isEmpty == false) ? " · \(reason!)" : ""
        return "\(state) · \(phase)\(why)"
    }

    var routeLabel: String {
        if route == "ws" { return "WS" }
        let authLabel = ["agent": "本机密钥", "key": "私钥",
                         "password": "密码"][auth ?? ""]
        return "SSH" + (authLabel.map { " · \($0)" } ?? "")
    }

    enum CodingKeys: String, CodingKey {
        case at, status, listing, route, auth, stage, reason, panes
        case since, count
        case totalMs = "total_ms"
        case lastSuccess = "last_success"
        case tcpMs = "tcp_ms"
        case jumpMs = "jump_ms"
        case wsMs = "ws_ms"
        case sshMs = "ssh_ms"
        case listMs = "list_ms"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        at = c.flexibleDouble(forKey: .at)
        status = c.flexibleString(forKey: .status)
        listing = c.flexibleString(forKey: .listing)
        route = c.flexibleString(forKey: .route)
        auth = c.flexibleString(forKey: .auth)
        stage = c.flexibleString(forKey: .stage)
        reason = c.flexibleString(forKey: .reason)
        totalMs = c.flexibleInt(forKey: .totalMs)
        panes = c.flexibleInt(forKey: .panes)
        since = c.flexibleDouble(forKey: .since)
        count = c.flexibleInt(forKey: .count)
        lastSuccess = c.flexibleDouble(forKey: .lastSuccess)
        tcpMs = c.flexibleInt(forKey: .tcpMs)
        jumpMs = c.flexibleInt(forKey: .jumpMs)
        wsMs = c.flexibleInt(forKey: .wsMs)
        sshMs = c.flexibleInt(forKey: .sshMs)
        listMs = c.flexibleInt(forKey: .listMs)
    }
}

private struct HostHistoryResponse: Decodable { var history: [HostConnection]? }
private struct IdentitiesResponse: Decodable { var files: [String]? }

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
    var identityFile: String?
    var agentOnline: Bool?
    var agentLastSeen: Double?
    var jumpPath: String?
    /// Newest directory observation; nil until first probe.
    var connection: HostConnection?

    enum CodingKeys: String, CodingKey {
        case id, name, hostname, port, username, fingerprint, enabled
        case position, transport, connection
        case authType = "auth_type"
        case identityFile = "identity_file"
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
        identityFile = c.flexibleString(forKey: .identityFile)
        agentOnline = c.flexibleBool(forKey: .agentOnline)
        agentLastSeen = c.flexibleDouble(forKey: .agentLastSeen)
        jumpPath = c.flexibleString(forKey: .jumpPath)
        connection = try? c.decode(HostConnection.self, forKey: .connection)
    }
}

private struct RemoteHostsResponse: Decodable { var hosts: [RemoteHostRow]? }

/// One scanned SSH host key. scan-key returns every algorithm the
/// server offers in `keys` (ed25519 first) plus the preferred one
/// flattened at top level for old clients.
struct HostKeyChoice: Decodable, Identifiable, Hashable {
    var hostKey: String?
    var fingerprint: String?
    var algorithm: String?
    var id: String { fingerprint ?? hostKey ?? UUID().uuidString }
    /// "ssh-ed25519 · SHA256:abc123…" picker label, as on web.
    var label: String {
        let fp = fingerprint ?? ""
        let short = fp.hasPrefix("SHA256:")
            ? String(fp.dropFirst(7).prefix(10)) + "…" : fp
        return "\(algorithm ?? "密钥") · \(short)"
    }
    enum CodingKeys: String, CodingKey {
        case fingerprint, algorithm
        case hostKey = "host_key"
    }
    init(hostKey: String? = nil, fingerprint: String? = nil,
         algorithm: String? = nil) {
        self.hostKey = hostKey
        self.fingerprint = fingerprint
        self.algorithm = algorithm
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        hostKey = c.flexibleString(forKey: .hostKey)
        fingerprint = c.flexibleString(forKey: .fingerprint)
        algorithm = c.flexibleString(forKey: .algorithm)
    }
}

struct HostKeyScan: Decodable {
    var hostKey: String?
    var fingerprint: String?
    var algorithm: String?
    var keys: [HostKeyChoice]
    enum CodingKeys: String, CodingKey {
        case fingerprint, algorithm, keys
        case hostKey = "host_key"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        hostKey = c.flexibleString(forKey: .hostKey)
        fingerprint = c.flexibleString(forKey: .fingerprint)
        algorithm = c.flexibleString(forKey: .algorithm)
        keys = (try? c.decode([HostKeyChoice].self, forKey: .keys)) ?? []
        if keys.isEmpty, hostKey != nil || fingerprint != nil {
            // Pre-0.93 server: only the single flattened key.
            keys = [HostKeyChoice(hostKey: hostKey,
                                  fingerprint: fingerprint,
                                  algorithm: algorithm)]
        }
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
    /// ~/.ssh filename on the server, only for authType "agent"
    /// (本机密钥); "" = auto-select. Sent on create/test/update.
    var identityFile = ""
    var credential = ""
    var hostKey = ""
    var fingerprint = ""
    var confirmFingerprint = ""
    var transport = "ssh"              // ssh | agent
    var verify = true

    func body(includeCredential: Bool) -> [String: Any] {
        var b: [String: Any] = [
            "name": name, "hostname": hostname, "port": port,
            "username": username, "auth_type": authType,
            "transport": transport,
            "identity_file": authType == "agent" ? identityFile : "",
            "verify": verify,
        ]
        if includeCredential || !credential.isEmpty {
            b["credential"] = credential
        }
        // Empty host_key/fingerprint on update means "keep the
        // pinned key" server-side; only send a fresh scan choice.
        if !hostKey.isEmpty || !fingerprint.isEmpty {
            b["host_key"] = hostKey
            b["fingerprint"] = fingerprint
            b["confirm_fingerprint"] = confirmFingerprint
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

/// A plugin's embedded native-settings declaration
/// (plugin.toml `[settings] native = "…"`), surfaced by
/// /api/plugins. The id names a settings page this app
/// knows how to render natively; unknown ids get an
/// upgrade placeholder instead of a dead button.
struct PluginNativeSettings: Decodable {
    var native: String?
    var title: String?
}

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
    var settings: PluginNativeSettings?
    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name, version, description, enabled, loaded, error
        case permissions, tools, settings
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
        settings = try? c.decode(PluginNativeSettings.self,
                                 forKey: .settings)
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
    var displayName: String?
    var label: String {
        guard let displayName, !displayName.isEmpty else { return name }
        return displayName
    }
    var name: String
    var webhookUrl: String?
    var created: Double?
    var seen: Double?
    var notifyEmail: String?
    var pausedEmail: String?
    var notifyError: String?
    var notified: Double?
    var waiting: Int?
    var number: Int?
    /// Optimistic-concurrency marker for the current Bearer
    /// key (list + rotate-token responses; not a secret).
    /// Rotate must echo it back; a mismatch answers 409.
    var revision: String?
    /// One-time secrets — only in the create / rotate response.
    var token: String?
    var webhookSecret: String?
    var base: String?
    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case displayName = "display_name"
        case name, created, seen, waiting, number, token, base, notified
        case revision
        case webhookUrl = "webhook_url"
        case notifyEmail = "notify_email"
        case pausedEmail = "paused_email"
        case notifyError = "notify_error"
        case webhookSecret = "webhook_secret"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        displayName = c.flexibleString(forKey: .displayName)
        name = c.flexibleString(forKey: .name) ?? UUID().uuidString
        webhookUrl = c.flexibleString(forKey: .webhookUrl)
        created = c.flexibleDouble(forKey: .created)
        seen = c.flexibleDouble(forKey: .seen)
        notifyEmail = c.flexibleString(forKey: .notifyEmail)
        pausedEmail = c.flexibleString(forKey: .pausedEmail)
        notifyError = c.flexibleString(forKey: .notifyError)
        notified = c.flexibleDouble(forKey: .notified)
        waiting = c.flexibleInt(forKey: .waiting)
        number = c.flexibleInt(forKey: .number)
        revision = c.flexibleString(forKey: .revision)
        token = c.flexibleString(forKey: .token)
        webhookSecret = c.flexibleString(forKey: .webhookSecret)
        base = c.flexibleString(forKey: .base)
    }
}

/// notify-test / renotify success body:
/// `{sent, to, id, notification_id?, accepted}` (accepted is a UTC stamp).
struct ExtBotNoticeResult: Decodable {
    var sent: Bool?
    var to: String?
    var id: String?
    var notificationId: String?
    var accepted: String?

    enum CodingKeys: String, CodingKey {
        case sent, to, id, accepted
        case notificationId = "notification_id"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        sent = c.flexibleBool(forKey: .sent)
        to = c.flexibleString(forKey: .to)
        id = c.flexibleString(forKey: .id)
        notificationId = c.flexibleString(forKey: .notificationId)
        accepted = c.flexibleString(forKey: .accepted)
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

/// One relay grant: external bot may contact agent session
/// `target` ("#618") with `tools` (send_agent / ask_agent /
/// send_file). GET/PUT /api/ext-bots/{name}/relay both answer
/// `{agents: [...]}`; PUT with tools=[] revokes.
struct BotRelayGrant: Decodable, Identifiable {
    var target: String
    var provider: String?
    var tools: [String]
    var id: String { target }
    enum CodingKeys: String, CodingKey { case target, provider, tools }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        target = c.flexibleString(forKey: .target) ?? ""
        provider = c.flexibleString(forKey: .provider)
        tools = (try? c.decode([String].self, forKey: .tools)) ?? []
    }
}

/// Owner timeline row (GET /api/ext-bots/{name}/requests):
/// timestamps only, never task text. Stamp strings are UTC.
struct ExtBotRequestRow: Decodable, Identifiable {
    var id: String
    var needsReply: Bool?
    var status: String?
    var created: String?
    var notificationId: String?
    var mailAccepted: String?
    var mailAttemptsFailed: Int?
    var mailError: String?
    var mailRetryAt: String?
    var claimed: String?
    var claimExpires: String?
    var replied: String?
    var replyHandoff: String?
    enum CodingKeys: String, CodingKey {
        case id, status, created, claimed, replied
        case needsReply = "needs_reply"
        case notificationId = "notification_id"
        case mailAccepted = "mail_accepted"
        case mailAttemptsFailed = "mail_attempts_failed"
        case mailError = "mail_error"
        case mailRetryAt = "mail_retry_at"
        case claimExpires = "claim_expires"
        case replyHandoff = "reply_handoff"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        needsReply = c.flexibleBool(forKey: .needsReply)
        status = c.flexibleString(forKey: .status)
        created = c.flexibleString(forKey: .created)
        notificationId = c.flexibleString(forKey: .notificationId)
        mailAccepted = c.flexibleString(forKey: .mailAccepted)
        mailAttemptsFailed = c.flexibleInt(forKey: .mailAttemptsFailed)
        mailError = c.flexibleString(forKey: .mailError)
        mailRetryAt = c.flexibleString(forKey: .mailRetryAt)
        claimed = c.flexibleString(forKey: .claimed)
        claimExpires = c.flexibleString(forKey: .claimExpires)
        replied = c.flexibleString(forKey: .replied)
        replyHandoff = c.flexibleString(forKey: .replyHandoff)
    }
}

private struct ExtBotRequestsResponse: Decodable {
    var requests: [ExtBotRequestRow]?
}
private struct ExtBotNotifyResponse: Decodable {
    var name: String?
    var notifyEmail: String?
    enum CodingKeys: String, CodingKey {
        case name
        case notifyEmail = "notify_email"
    }
}
private struct ExtBotReleaseResponse: Decodable { var released: Bool? }

struct BotRelayResponse: Decodable {
    var agents: [BotRelayGrant]
    enum CodingKeys: String, CodingKey { case agents }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        agents = (try? c.decode([BotRelayGrant].self,
                                 forKey: .agents)) ?? []
    }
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
    func remoteHosts(observe: Bool = false) async throws -> [RemoteHostRow] {
        let r: RemoteHostsResponse = try await twSend(twRequest(
            "/api/remote-hosts",
            query: observe ? [URLQueryItem(name: "observe", value: "1")] : []))
        return r.hosts ?? []
    }

    /// Login-key filenames under the service account's ~/.ssh
    /// (suggestions only; a custom filename is also accepted).
    func remoteIdentities() async throws -> [String] {
        let r: IdentitiesResponse = try await twSend(
            twRequest("/api/remote-hosts/identities"))
        return r.files ?? []
    }

    /// Connection history, newest first. refresh=true re-probes
    /// this one host before answering (单独重新检测).
    func remoteHostHistory(id: String,
                           refresh: Bool = false) async throws -> [HostConnection] {
        let r: HostHistoryResponse = try await twSend(twRequest(
            "/api/remote-hosts/\(adminEncode(id))/history",
            query: refresh ? [URLQueryItem(name: "refresh", value: "1")] : []))
        return r.history ?? []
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

    /// Reset the Bearer key: POST .../rotate-token with the
    /// revision from the list row. Answers `{name, token,
    /// revision}` — token shown this once only, old key dead
    /// immediately; number/mailbox/relay grants/webhook secret
    /// unchanged. 409 = revision stale (key already changed
    /// elsewhere): refresh, never auto-retry — a blind retry
    /// would kill a key nobody has saved. Single request, no
    /// retry in twSend; a transport failure is ambiguous (the
    /// server may have rotated), so callers must say so.
    func rotateExtBotToken(name: String,
                           revision: String) async throws -> ExtBotRow {
        try await twSend(twRequest(
            "/api/ext-bots/\(adminEncode(name))/rotate-token",
            method: "POST", jsonBody: ["revision": revision]))
    }

    func renameExtBot(name: String, displayName: String) async throws -> ExtBotRow {
        try await twSend(twRequest("/api/ext-bots/\(adminEncode(name))/display-name",
                                  method: "PATCH", jsonBody: ["display_name": displayName]))
    }

    func deleteExtBot(name: String) async throws {
        try await twSendVoid(twRequest("/api/ext-bots/\(adminEncode(name))",
                                       method: "DELETE"))
    }

    /// Edit (or clear, with "") the notice address. PATCH is
    /// for the notice address only; name/webhook are
    /// fixed at creation (web parity).
    @discardableResult
    func setExtBotNotifyEmail(name: String,
                              email: String, pause: Bool = false) async throws -> String {
        let r: ExtBotNotifyResponse = try await twSend(twRequest(
            "/api/ext-bots/\(adminEncode(name))", method: "PATCH",
            jsonBody: ["notify_email": email, "pause": pause]))
        return r.notifyEmail ?? email
    }

    @discardableResult
    func notifyTestExtBot(name: String) async throws -> ExtBotNoticeResult {
        try await twSend(twRequest(
            "/api/ext-bots/\(adminEncode(name))/notify-test",
            method: "POST", jsonBody: [:]))
    }

    /// Resend the latest request notice unchanged (same request and
    /// notification id), to check a bot woken twice works on it once.
    func renotifyExtBot(name: String,
                        requestId: String = "") async throws -> ExtBotNoticeResult {
        try await twSend(twRequest(
            "/api/ext-bots/\(adminEncode(name))/renotify",
            method: "POST",
            query: requestId.isEmpty ? []
                : [URLQueryItem(name: "id", value: requestId)],
            jsonBody: [:]))
    }

    func extBotRequests(name: String,
                        limit: Int = 20) async throws -> [ExtBotRequestRow] {
        let r: ExtBotRequestsResponse = try await twSend(twRequest(
            "/api/ext-bots/\(adminEncode(name))/requests",
            query: [URLQueryItem(name: "limit", value: String(limit))]))
        return r.requests ?? []
    }

    /// Hand a claimed, unanswered request back to pending.
    @discardableResult
    func releaseExtBotRequest(name: String,
                              id: String) async throws -> Bool {
        let r: ExtBotReleaseResponse = try await twSend(twRequest(
            "/api/ext-bots/\(adminEncode(name))/requests/\(adminEncode(id))/release",
            method: "POST", jsonBody: [:]))
        return r.released ?? false
    }

    func botRelay(name: String) async throws -> [BotRelayGrant] {
        let r: BotRelayResponse = try await twSend(twRequest(
            "/api/ext-bots/\(adminEncode(name))/relay"))
        return r.agents
    }

    /// Grant (or, with tools=[], revoke) one target session;
    /// replaces that session's previous tools only. Answers
    /// the full grant list after the change.
    func setBotRelay(name: String, target: String,
                     tools: [String]) async throws -> [BotRelayGrant] {
        let r: BotRelayResponse = try await twSend(twRequest(
            "/api/ext-bots/\(adminEncode(name))/relay",
            method: "PUT",
            jsonBody: ["target": target, "tools": tools]))
        return r.agents
    }

    func harnesses(host: String) async throws -> [HarnessRow] {
        let r: HarnessesResponse = try await twSend(
            twRequest("/api/hosts/\(adminEncode(host))/harnesses"))
        return r.items ?? []
    }
}
