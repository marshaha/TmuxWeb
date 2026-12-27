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
    /// `interfaceMode`: "" follows the per-harness default
    /// preference (interface_defaults), "native"/"structured"
    /// is a one-off override for this create only.
    func createSession(host: String, name: String, path: String,
                       agent: String, fullAccess: Bool,
                       agentArgs: String = "",
                       structuredChat: Bool = false,
                       interfaceMode: String = "",
                       trustWorkspace: Bool = false) async throws -> CreateSessionResponse {
        try await twSend(try twRequest("/api/sessions", method: "POST", jsonBody: [
            "host": host,
            "name": name,
            "path": path,
            "agent": agent,
            "agent_args": agentArgs,
            "full_access": fullAccess,
            "structured_chat": structuredChat,
            "interface_mode": interfaceMode,
            "trust_workspace": trustWorkspace,
            "create_dir": true,
            "keep_open": true,
        ]))
    }

    // MARK: - interface mode (native terminal ⇄ structured Chat)

    /// GET /api/panes/{id}/{provider}-mode — provider is one of
    /// claude/kimi/agy/hermes. Always reports the current mode
    /// plus {eligible, reason, revision, blockers}: an
    /// ineligible session (old managed process, non-local,
    /// busy, draft) is a 200 with eligible=false and the
    /// concrete reason, never a silent hide. Older servers
    /// 409 instead; callers surface that detail as the reason.
    func interfaceMode(paneId: String, provider: String) async throws -> InterfaceModeInfo {
        try await twSend(try twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/\(provider)-mode"))
    }

    /// POST the same route. `session`/`child`/`revision` echo
    /// the GET result: the server 409s if another face already
    /// switched (stale revision) or the conversation moved on,
    /// rather than restarting a different one. `onBusy` is the
    /// user's explicit choice when blockers exist: "wait" lets
    /// the queue/turn finish first, "cancel" drops queued
    /// messages, "reject" (default) 409s listing the blockers.
    /// Returns {mode, session, revision}.
    @discardableResult
    func switchInterfaceMode(paneId: String, provider: String,
                             mode: String, session: String,
                             child: Int, revision: Int? = nil,
                             onBusy: String = "reject") async throws -> InterfaceModeInfo {
        var body: [String: Any] = [
            "mode": mode, "session": session, "child": child,
            "on_busy": onBusy,
        ]
        if let revision { body["revision"] = revision }
        return try await twSend(try twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/\(provider)-mode",
            method: "POST", jsonBody: body))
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

    /// POST /api/shares → 201. Server requires slug (3–48 chars,
    /// ^[a-z0-9][a-z0-9-]{2,47}$) and expires_in seconds
    /// (300 … 90 days); the returned url is relative (/share/<slug>)
    /// and is absolutized against the server base URL here.
    @discardableResult
    func createShare(paneId: String, slug: String, password: String,
                     expiresInSeconds: Int, allowInput: Bool,
                     allowModelSwitch: Bool,
                     allowTerminal: Bool) async throws -> CreatedShare {
        var body: [String: Any] = [
            "pane_id": paneId,
            "slug": slug,
            "expires_in": expiresInSeconds,
            "allow_input": allowInput,
            "allow_model_switch": allowModelSwitch,
            "allow_terminal": allowTerminal,
        ]
        if !password.isEmpty { body["password"] = password }
        var created: CreatedShare = try await twSend(
            try twRequest("/api/shares", method: "POST", jsonBody: body))
        created.absoluteURL = absoluteShareURL(created.url, slug: created.slug)
        return created
    }

    /// Share urls come back relative; make them openable/copyable.
    func absoluteShareURL(_ url: String?, slug: String?) -> String? {
        let path = url ?? slug.map { "/share/\($0)" }
        guard let path, !path.isEmpty else { return nil }
        if path.hasPrefix("http://") || path.hasPrefix("https://") {
            return path
        }
        var base = config.baseURL.absoluteString
        while base.hasSuffix("/") { base.removeLast() }
        return base + (path.hasPrefix("/") ? path : "/" + path)
    }

    /// PUT /api/shares/{id}/permissions — all three flags required.
    func updateSharePermissions(id: String, allowInput: Bool,
                                allowModelSwitch: Bool,
                                allowTerminal: Bool) async throws {
        let encoded = id.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? id
        try await twSendVoid(try twRequest(
            "/api/shares/\(encoded)/permissions", method: "PUT",
            jsonBody: [
                "allow_input": allowInput,
                "allow_model_switch": allowModelSwitch,
                "allow_terminal": allowTerminal,
            ]))
    }

    /// POST /api/shares/{id}/extend {seconds} (300 … 90 days).
    /// Extends from max(now, expires_at); stopped shares 409.
    func extendShare(id: String, seconds: Int) async throws {
        let encoded = id.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? id
        try await twSendVoid(try twRequest(
            "/api/shares/\(encoded)/extend", method: "POST",
            jsonBody: ["seconds": seconds]))
    }

    /// PUT /api/shares/{id}/password — empty password removes it.
    func setSharePassword(id: String, password: String) async throws {
        let encoded = id.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? id
        try await twSendVoid(try twRequest(
            "/api/shares/\(encoded)/password", method: "PUT",
            jsonBody: ["password": password]))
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

    /// GET /api/prefs → {prefs:{theme,layout,sidebar,preview,
    /// prompt_card,transfer,manual_inspect,interface_defaults}}
    /// (all string values; interface_defaults is a JSON string,
    /// see InterfaceDefaults).
    func prefs() async throws -> [String: String] {
        let resp: PrefsResponse = try await twSend(try twRequest("/api/prefs"))
        return resp.prefs ?? [:]
    }

    /// Prefs plus the dynamic harness catalog (plugin harnesses
    /// included) for the default-interface rows.
    func prefsWithCatalog() async throws
        -> (prefs: [String: String],
            catalog: [InterfaceDefaults.Harness]) {
        let resp: PrefsResponse = try await twSend(try twRequest("/api/prefs"))
        return (resp.prefs ?? [:],
                (resp.harnessCatalog ?? []).map(\.harness))
    }

    /// PUT /api/prefs — partial update; server validates keys and
    /// enum values (layout/sidebar/preview/transfer/manual_inspect).
    /// Returns the full saved prefs.
    @discardableResult
    func updatePrefs(_ changes: [String: String]) async throws -> [String: String] {
        let resp: PrefsResponse = try await twSend(try twRequest(
            "/api/prefs", method: "PUT", jsonBody: changes))
        return resp.prefs ?? [:]
    }

    /// POST /api/settings/password {current, next}. New password
    /// must be ≥6 chars and differ; other devices' sessions die,
    /// this one is re-cookied by the response.
    func changePassword(current: String, next: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/settings/password", method: "POST",
            jsonBody: ["current": current, "next": next]))
    }

    /// GET /api/settings/export — raw JSON (hosts incl. credentials
    /// + favorites board). The web console encrypts before saving;
    /// here we only hand the text to the share sheet with a warning.
    /// Encrypted import is intentionally not implemented on iOS.
    func exportSettingsJSON() async throws -> String {
        let req = try twRequest("/api/settings/export")
        // URLSession.shared shares HTTPCookieStorage.shared, and the
        // Bearer header (token mode) is already on the request.
        let (data, response) = try await URLSession.shared.data(for: req)
        if let http = response as? HTTPURLResponse {
            if http.statusCode == 401 { throw APIError.unauthorized }
            guard (200..<300).contains(http.statusCode) else {
                let object = try? JSONSerialization.jsonObject(with: data)
                let detail = (object as? [String: Any])?["detail"] as? String
                throw APIError.http(http.statusCode, detail ?? "")
            }
        }
        // Pretty-print for readability; fall back to raw text.
        if let object = try? JSONSerialization.jsonObject(with: data),
           let pretty = try? JSONSerialization.data(
               withJSONObject: object,
               options: [.prettyPrinted, .sortedKeys]),
           let text = String(data: pretty, encoding: .utf8) {
            return text
        }
        return String(data: data, encoding: .utf8) ?? ""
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
    /// Agents that accept the full-access / trust-workspace
    /// launch options on this host (server FULL_ACCESS_FLAGS).
    var launchPermissions: [String]?
    /// Agents that can start as a structured Chat on this host
    /// (localhost Linux only; empty elsewhere).
    var structuredChat: [String]?

    enum CodingKeys: String, CodingKey {
        case host, agents
        case launchPermissions = "launch_permissions"
        case structuredChat = "structured_chat"
    }
}

/// What currently blocks an interface switch. The server
/// sends a dict {queue: Int, pending_calls/resend/
/// hook_approval: Bool}; a plain string list is also accepted
/// so a shape change degrades to labels, not a decode failure.
struct InterfaceBlockers: Decodable, Equatable {
    var queue = 0
    var pendingCalls = false
    var resend = false
    var hookApproval = false
    /// Free-form blocker labels (list-shaped payloads).
    var labels: [String] = []

    var isEmpty: Bool {
        queue == 0 && !pendingCalls && !resend
            && !hookApproval && labels.isEmpty
    }

    /// Human-readable blockers, in the order the user must
    /// clear them. Empty when nothing blocks the switch.
    var descriptions: [String] {
        var out: [String] = []
        if queue > 0 { out.append("排队消息 \(queue) 条") }
        if pendingCalls { out.append("待答请求/委派任务未结") }
        if resend { out.append("消息重发重试中") }
        if hookApproval { out.append("终端有待确认的授权请求") }
        out.append(contentsOf: labels)
        return out
    }

    enum CodingKeys: String, CodingKey {
        case queue, resend
        case pendingCalls = "pending_calls"
        case hookApproval = "hook_approval"
    }

    init() {}

    init(from decoder: Decoder) throws {
        if let list = try? decoder.singleValueContainer()
            .decode([String].self) {
            labels = list
            return
        }
        let c = try decoder.container(keyedBy: CodingKeys.self)
        queue = c.flexibleInt(forKey: .queue) ?? 0
        pendingCalls = c.flexibleBool(forKey: .pendingCalls) ?? false
        resend = c.flexibleBool(forKey: .resend) ?? false
        hookApproval = c.flexibleBool(forKey: .hookApproval) ?? false
    }
}

/// GET/POST /api/panes/{id}/{provider}-mode. GET carries the
/// `child` identity and `revision` the POST must echo, plus
/// {eligible, reason, blockers} so ineligibility is shown,
/// not hidden; POST returns {mode, session, revision}.
/// mode is "native" | "structured". Equatable so the model
/// sheet's interface section only re-renders on real change.
struct InterfaceModeInfo: Decodable, Equatable {
    var session: String?
    var mode: String?
    var child: Int?
    var revision: Int?
    var eligible: Bool?
    var reason: String?
    var switching: Bool?
    var blockers: InterfaceBlockers?

    enum CodingKeys: String, CodingKey {
        case session, mode, child, revision, eligible, reason
        case switching, blockers
    }

    init(session: String?, mode: String?, child: Int?,
         revision: Int? = nil, eligible: Bool? = nil,
         reason: String? = nil, switching: Bool? = nil,
         blockers: InterfaceBlockers? = nil) {
        self.session = session
        self.mode = mode
        self.child = child
        self.revision = revision
        self.eligible = eligible
        self.reason = reason
        self.switching = switching
        self.blockers = blockers
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        session = c.flexibleString(forKey: .session)
        mode = c.flexibleString(forKey: .mode)
        child = c.flexibleInt(forKey: .child)
        revision = c.flexibleInt(forKey: .revision)
        eligible = c.flexibleBool(forKey: .eligible)
        reason = c.flexibleString(forKey: .reason)
        switching = c.flexibleBool(forKey: .switching)
        blockers = try? c.decode(InterfaceBlockers.self,
                                 forKey: .blockers)
    }

    /// Old servers omit `eligible`: a session/child identity
    /// was the eligibility signal then.
    var isEligible: Bool {
        if let eligible { return eligible }
        return !(session ?? "").isEmpty && child != nil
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

/// POST /api/shares 201 body. `absoluteURL` is filled in by
/// APIClient.createShare (server returns a relative url).
struct CreatedShare: Decodable {
    var id: String?
    var slug: String?
    var url: String?
    var expiresAt: String?
    var passwordProtected: Bool?
    var absoluteURL: String?

    enum CodingKeys: String, CodingKey {
        case id, slug, url
        case expiresAt = "expires_at"
        case passwordProtected = "password_protected"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id)
        slug = c.flexibleString(forKey: .slug)
        url = c.flexibleString(forKey: .url)
        expiresAt = c.flexibleString(forKey: .expiresAt)
        passwordProtected = c.flexibleBool(forKey: .passwordProtected)
        absoluteURL = nil
    }
}

struct PrefsResponse: Decodable {
    var prefs: [String: String]?
    var harnessCatalog: [HarnessCatalogRow]?
    enum CodingKeys: String, CodingKey {
        case prefs
        case harnessCatalog = "harness_catalog"
    }
}

/// One row of the server harness_catalog (built-ins + plugin
/// [harness] declarations) for the default-interface setting.
struct HarnessCatalogRow: Decodable {
    var id: String
    var label: String?
    var nativeLabel: String?
    var structuredLabel: String?
    enum CodingKeys: String, CodingKey {
        case id, label
        case nativeLabel = "native_label"
        case structuredLabel = "structured_label"
    }
    var harness: InterfaceDefaults.Harness {
        InterfaceDefaults.Harness(
            id: id, label: label ?? id,
            nativeLabel: nativeLabel ?? "原生 TUI",
            structuredLabel: structuredLabel ?? "结构化 Chat")
    }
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

    /// Server status: active | expired | stopped.
    var statusKind: String {
        if revoked == true { return "stopped" }
        return status ?? "active"
    }

    var statusLabel: String {
        switch statusKind {
        case "active", "online": return "有效"
        case "expired": return "已过期"
        case "stopped": return "已停用"
        default: return statusKind
        }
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
