import Foundation

// Muse headless accounts (plugins/muse accounts API). Credentials
// are write-only: every response shape here is the redacted public
// account row, and the import payload is built by the login-export
// bridge and sent straight to the server (never persisted locally).

struct MuseAccount: Decodable, Identifiable, Hashable {
    var id: String
    var name: String
    var email: String?
    var museId: String?
    var enabled: Bool
    var headlessEnabled: Bool
    var source: String
    var fingerprint: String
    var cookieCount: Int
    var proxy: String?
    var lastProbeState: String?

    enum CodingKeys: String, CodingKey {
        case id, name, email, source, fingerprint
        case museId = "muse_id"
        case enabled
        case headlessEnabled = "headless_enabled"
        case cookieCount = "cookie_count"
        case proxy
        case lastProbe = "last_probe"
    }
    private struct Probe: Decodable { var state: String? }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        name = c.flexibleString(forKey: .name) ?? id
        email = c.flexibleString(forKey: .email)
        museId = c.flexibleString(forKey: .museId)
        enabled = c.flexibleBool(forKey: .enabled) ?? true
        headlessEnabled = c.flexibleBool(forKey: .headlessEnabled) ?? false
        source = c.flexibleString(forKey: .source) ?? "import"
        fingerprint = c.flexibleString(forKey: .fingerprint) ?? ""
        cookieCount = (try? c.decode(Int.self, forKey: .cookieCount)) ?? 0
        proxy = c.flexibleString(forKey: .proxy)
        lastProbeState = (try? c.decode(Probe.self, forKey: .lastProbe))?.state
    }
}

struct MuseHeadlessSettings: Decodable {
    var headlessEnabled: Bool
    var browserLoginEnabled: Bool
    var browserAvailable: Bool
    var browserMissing: [String]

    enum CodingKeys: String, CodingKey {
        case settings, browserLogin = "browser_login"
    }
    private struct Inner: Decodable {
        var headless_enabled: Bool?
        var browser_login_enabled: Bool?
    }
    private struct Browser: Decodable {
        var available: Bool?
        var missing: [String]?
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let inner = try c.decode(Inner.self, forKey: .settings)
        headlessEnabled = inner.headless_enabled ?? false
        browserLoginEnabled = inner.browser_login_enabled ?? false
        let browser = try? c.decode(Browser.self, forKey: .browserLogin)
        browserAvailable = browser?.available ?? false
        browserMissing = browser?.missing ?? []
    }
}

/// Pure headless login (identifier + one-time code, no browser):
/// the server drives the Muse sign-in flow itself and only ever
/// asks the client for the identifier and the code the user
/// received. States: starting -> need_otp -> verifying ->
/// done | error (a wrong code returns to need_otp with detail).
struct HeadlessLoginSession: Decodable {
    var id: String
    var state: String
    var detail: String?
    var account: MuseAccount?

    enum CodingKeys: String, CodingKey {
        case id, state, detail, account
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        state = c.flexibleString(forKey: .state) ?? "starting"
        detail = c.flexibleString(forKey: .detail)
        account = try? c.decode(MuseAccount.self, forKey: .account)
    }

    var isTerminal: Bool { state == "done" || state == "error" }
}

struct BrowserLoginSession: Decodable {
    var id: String
    var token: String
    var vncPath: String
    enum CodingKeys: String, CodingKey {
        case id, token
        case vncPath = "vnc_path"
    }
}

private func museEncode(_ segment: String) -> String {
    var allowed = CharacterSet.alphanumerics
    allowed.insert(charactersIn: "-._~")
    return segment.addingPercentEncoding(
        withAllowedCharacters: allowed) ?? segment
}

/// Muse egress approval (CLI egress.approvals, 0.173.0): pending
/// authorization request for the account; buttons are exactly the
/// server decision_options.
struct MuseApproval: Decodable, Identifiable, Hashable {
    var approvalId: String
    var status: String?
    var decisionOptions: [String]?
    var host: String?
    var method: String?
    var path: String?
    var purpose: String?
    var isActionable: Bool?
    var id: String { approvalId }
    enum CodingKeys: String, CodingKey {
        case status, host, method, path, purpose
        case approvalId = "approval_id"
        case decisionOptions = "decision_options"
        case isActionable = "is_actionable"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        approvalId = c.flexibleString(forKey: .approvalId) ?? ""
        status = c.flexibleString(forKey: .status)
        decisionOptions = try? c.decode([String].self,
                                        forKey: .decisionOptions)
        host = c.flexibleString(forKey: .host)
        method = c.flexibleString(forKey: .method)
        path = c.flexibleString(forKey: .path)
        purpose = c.flexibleString(forKey: .purpose)
        isActionable = c.flexibleBool(forKey: .isActionable)
    }
    var label: (String) -> String {
        { decision in
            switch decision {
            case "allow": return "允许"
            case "allow_once": return "允许一次"
            case "allow_always": return "始终允许"
            case "deny": return "拒绝"
            case "deny_once": return "拒绝一次"
            case "deny_always": return "始终拒绝"
            case "approve": return "批准"
            case "reject": return "拒绝"
            default: return decision
            }
        }
    }
}

extension APIClient {
    private var museWriteHeaders: [String: String] {
        ["X-Tmuxweb-Muse": "chat"]
    }

    /// Option-widget click: server runs the upstream two-step
    /// protocol; the chosen text lands as a native user turn and
    /// the reply arrives via history sync.
    func respondMuseWidget(pane: Pane, widgetId: String,
                           optionIndex: Int,
                           assistantMessageId: String?) async throws {
        guard pane.id.hasPrefix("muse:") else {
            throw APIError.http(422, "只有 Muse 会话支持选项按钮")
        }
        try await respondMuseWidget(
            sid: String(pane.id.dropFirst(5)), widgetId: widgetId,
            optionIndex: optionIndex,
            assistantMessageId: assistantMessageId)
    }

    func respondMuseWidget(sid: String, widgetId: String,
                           optionIndex: Int,
                           assistantMessageId: String?) async throws {
        var body: [String: Any] = ["widget_id": widgetId,
                                   "option_index": optionIndex]
        if let assistantMessageId {
            body["assistant_message_id"] = assistantMessageId
        }
        try await extSendVoid(extRequest(
            "/api/muse/chats/\(sid)/widget/respond",
            method: "POST", jsonBody: body,
            headers: museWriteHeaders))
    }

    func museApprovals(pane: Pane) async throws -> [MuseApproval] {
        guard pane.id.hasPrefix("muse:") else { return [] }
        return try await museApprovals(
            sid: String(pane.id.dropFirst(5)))
    }

    func museApprovals(sid: String) async throws -> [MuseApproval] {
        struct R: Decodable { var pending: [MuseApproval]? }
        let result: R = try await extSend(extRequest(
            "/api/muse/chats/\(sid)/approvals"))
        return (result.pending ?? []).filter {
            $0.isActionable != false && !$0.approvalId.isEmpty
        }
    }

    func decideMuseApproval(pane: Pane, approvalId: String,
                            decision: String) async throws {
        guard pane.id.hasPrefix("muse:") else {
            throw APIError.http(422, "只有 Muse 会话支持授权请求")
        }
        try await decideMuseApproval(
            sid: String(pane.id.dropFirst(5)),
            approvalId: approvalId, decision: decision)
    }

    func decideMuseApproval(sid: String, approvalId: String,
                            decision: String) async throws {
        let encoded = approvalId.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? approvalId
        try await extSendVoid(extRequest(
            "/api/muse/chats/\(sid)/approvals/\(encoded)/decide",
            method: "POST", jsonBody: ["decision": decision],
            headers: museWriteHeaders))
    }

    func museAccounts() async throws -> [MuseAccount] {
        struct R: Decodable { var items: [MuseAccount] }
        let result: R = try await extSend(extRequest("/api/muse/accounts"))
        return result.items
    }

    func museHeadlessSettings() async throws -> MuseHeadlessSettings {
        try await extSend(extRequest("/api/muse/headless/settings"))
    }

    func patchMuseHeadlessSettings(headless: Bool? = nil,
                                   browserLogin: Bool? = nil) async throws {
        var body: [String: Any] = [:]
        if let headless { body["headless_enabled"] = headless }
        if let browserLogin { body["browser_login_enabled"] = browserLogin }
        try await extSendVoid(extRequest(
            "/api/muse/headless/settings", method: "PATCH",
            jsonBody: body, headers: museWriteHeaders))
    }

    /// Import an exported session bundle. The credential dictionary
    /// comes from the WKWebView bridge and is not stored on device.
    func importMuseAccount(credential: [String: Any], name: String,
                           museId: String?, source: String) async throws
        -> MuseAccount {
        var body: [String: Any] = ["credential": credential,
                                   "name": name, "source": source]
        if let museId, !museId.isEmpty { body["muse_id"] = museId }
        return try await extSend(extRequest(
            "/api/muse/accounts", method: "POST", jsonBody: body,
            headers: museWriteHeaders))
    }

    func patchMuseAccount(id: String, headlessEnabled: Bool) async throws {
        try await extSendVoid(extRequest(
            "/api/muse/accounts/\(id)", method: "PATCH",
            jsonBody: ["headless_enabled": headlessEnabled],
            headers: museWriteHeaders))
    }

    /// Full account edit (settings + sidebar share this): alias,
    /// bound muse, both switches, per-account proxy (empty clears
    /// to the server default).
    func patchMuseAccount(id: String, name: String, museId: String?,
                          enabled: Bool, headlessEnabled: Bool,
                          proxy: String) async throws {
        var body: [String: Any] = [
            "name": name, "enabled": enabled,
            "headless_enabled": headlessEnabled]
        if let museId, !museId.isEmpty {
            body["muse_id"] = museId
        } else {
            body["clear_muse_id"] = true
        }
        let trimmed = proxy.trimmingCharacters(in: .whitespaces)
        if trimmed.isEmpty {
            body["clear_proxy"] = true
        } else {
            body["proxy"] = trimmed
        }
        try await extSendVoid(extRequest(
            "/api/muse/accounts/\(id)", method: "PATCH",
            jsonBody: body, headers: museWriteHeaders))
    }

    /// Re-login: replace the credential bundle in place.
    func reloginMuseAccount(id: String,
                            credential: [String: Any]) async throws {
        try await extSendVoid(extRequest(
            "/api/muse/accounts/\(id)", method: "PATCH",
            jsonBody: ["credential": credential,
                       "source": "ios_wkwebview_relogin"],
            headers: museWriteHeaders))
    }

    func deleteMuseAccount(id: String) async throws {
        try await extSendVoid(extRequest(
            "/api/muse/accounts/\(id)", method: "DELETE",
            headers: museWriteHeaders))
    }

    /// Force list-sync one account (bypasses the 60s background
    /// throttle; history=0 keeps the sidebar refresh fast, history
    /// imports on open / next background sync).
    func syncMuseAccount(id: String) async throws -> Int {
        struct R: Decodable { var created: Int? }
        let r: R = try await extSend(extRequest(
            "/api/muse/accounts/\(museEncode(id))/sync?history=0",
            method: "POST", jsonBody: [:], headers: museWriteHeaders))
        return r.created ?? 0
    }

    func probeMuseAccount(id: String) async throws -> String {
        struct Probe: Decodable { var state: String; var detail: String? }
        struct R: Decodable { var probe: Probe }
        let result: R = try await extSend(extRequest(
            "/api/muse/accounts/\(id)/probe", method: "POST",
            jsonBody: [:], headers: museWriteHeaders))
        return "\(result.probe.state) — \(result.probe.detail ?? "")"
    }

    /// Start a headless login. `identifier` is the email/phone the
    /// code is sent to; `accountId` re-logins that account in
    /// place instead of creating a new one. The identifier and
    /// code go only to our server, never persisted on device.
    func startHeadlessLogin(name: String, identifier: String,
                            accountId: String? = nil) async throws
        -> HeadlessLoginSession {
        var body: [String: Any] = ["name": name,
                                   "identifier": identifier]
        if let accountId { body["account_id"] = accountId }
        return try await extSend(extRequest(
            "/api/muse/headless-login/start", method: "POST",
            jsonBody: body, headers: museWriteHeaders))
    }

    func headlessLoginStatus(id: String) async throws
        -> HeadlessLoginSession {
        try await extSend(extRequest(
            "/api/muse/headless-login/\(museEncode(id))"))
    }

    func submitHeadlessLoginOTP(id: String, code: String) async throws
        -> HeadlessLoginSession {
        try await extSend(extRequest(
            "/api/muse/headless-login/\(museEncode(id))/otp",
            method: "POST", jsonBody: ["code": code],
            headers: museWriteHeaders))
    }

    func cancelHeadlessLogin(id: String) async throws {
        try await extSendVoid(extRequest(
            "/api/muse/headless-login/\(museEncode(id))/cancel",
            method: "POST", jsonBody: [:], headers: museWriteHeaders))
    }

    func startBrowserLogin(name: String, museId: String?) async throws
        -> BrowserLoginSession {
        var body: [String: Any] = ["name": name]
        if let museId, !museId.isEmpty { body["muse_id"] = museId }
        return try await extSend(extRequest(
            "/api/muse/browser-login/start", method: "POST",
            jsonBody: body, headers: museWriteHeaders))
    }

    func exportBrowserLogin(session: BrowserLoginSession, name: String,
                            museId: String?,
                            accountId: String? = nil) async throws
        -> MuseAccount {
        var body: [String: Any] = ["token": session.token, "name": name]
        if let museId, !museId.isEmpty { body["muse_id"] = museId }
        if let accountId { body["account_id"] = accountId }
        return try await extSend(extRequest(
            "/api/muse/browser-login/\(session.id)/export",
            method: "POST", jsonBody: body, headers: museWriteHeaders))
    }

    func stopBrowserLogin(session: BrowserLoginSession) async throws {
        try await extSendVoid(extRequest(
            "/api/muse/browser-login/\(session.id)/stop", method: "POST",
            jsonBody: ["token": session.token],
            headers: museWriteHeaders))
    }

    /// Absolute noVNC URL for the embedded server-browser view.
    func browserLoginVNCURL(session: BrowserLoginSession) -> URL? {
        var comps = URLComponents(url: config.baseURL,
                                  resolvingAgainstBaseURL: false)
        let path = session.vncPath
        if let queryStart = path.firstIndex(of: "?") {
            comps?.percentEncodedPath = String(path[..<queryStart])
            comps?.percentEncodedQuery =
                String(path[path.index(after: queryStart)...])
                + "&token=\(session.token)"
        } else {
            comps?.percentEncodedPath = path
            comps?.queryItems = [URLQueryItem(name: "token",
                                              value: session.token)]
        }
        return comps?.url
    }
}
