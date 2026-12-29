import Foundation

// WorkBuddy plugin surface (plugins/workbuddy/plugin.py),
// multi-account: every account is independent (credentials,
// model, tasks), the settings page lists them all.
//   GET    /api/workbuddy/accounts
//            -> {accounts: [WorkBuddyAccount], default_account_id}
//   POST   /api/workbuddy/accounts {name}          -> account
//   PATCH  /api/workbuddy/accounts/{id} {name?, enabled?}
//                                                  -> account
//   POST   /api/workbuddy/accounts/{id}/probe
//            -> {ok, state, detail, probe, account}
//   DELETE /api/workbuddy/accounts/{id}            -> accounts
//   GET    /api/workbuddy/accounts/{id}/status
//            (legacy status shape + account_id/account_name/accounts)
//   POST   /api/workbuddy/accounts/{id}/login/headless/start
//   GET    /api/workbuddy/accounts/{id}/login/headless/status?id=
//   POST   /api/workbuddy/accounts/{id}/login/headless/cancel {id}
//   POST   /api/workbuddy/accounts/{id}/login/cookies {cookies: [...]}
//   POST   /api/workbuddy/tasks (multipart prompt + account_id)
// No credential values ever come back: account/status report
// shape only (counts, expiry), login reports id + auth_url +
// state. Settings writes need the X-Tmuxweb-Workbuddy: page
// marker (the server's CSRF write_guard, same as the plugin
// page); chat writes carry the chat marker instead. Without
// either every write 403s.

/// One WorkBuddy account summary row. Equatable so the
/// settings list can skip state writes when a reload returns
/// the same accounts (no re-render churn).
struct WorkBuddyAccount: Decodable, Identifiable, Equatable,
                         Hashable {
    var id: String
    var name: String
    var enabled: Bool              // row Toggle, like Muse
    var isDefault: Bool
    var loggedIn: Bool
    var authMode: String?          // token | cookie | nil
    var model: String?
    var taskCount: Int
    var hasToken: Bool
    var hasSession: Bool
    var tokenExpiresAt: Int?
    var sessionExpiresAt: Int?
    var lastProbeState: String?    // 连接状态, from probe
    var lastProbeDetail: String?

    enum CodingKeys: String, CodingKey {
        case id, name, model, enabled
        case isDefault = "is_default"
        case lastProbe = "last_probe"
        case loggedIn = "logged_in"
        case authMode = "auth_mode"
        case taskCount = "task_count"
        case hasToken = "has_token"
        case hasSession = "has_session"
        case tokenExpiresAt = "token_expires_at"
        case sessionExpiresAt = "session_expires_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        name = c.flexibleString(forKey: .name) ?? id
        // Old servers omit enabled: default on, like the
        // registry's own compat rule.
        enabled = c.flexibleBool(forKey: .enabled) ?? true
        isDefault = c.flexibleBool(forKey: .isDefault) ?? false
        loggedIn = c.flexibleBool(forKey: .loggedIn) ?? false
        authMode = c.flexibleString(forKey: .authMode)
        model = c.flexibleString(forKey: .model)
        taskCount = c.flexibleInt(forKey: .taskCount) ?? 0
        hasToken = c.flexibleBool(forKey: .hasToken) ?? false
        hasSession = c.flexibleBool(forKey: .hasSession) ?? false
        tokenExpiresAt = c.flexibleInt(forKey: .tokenExpiresAt)
        sessionExpiresAt = c.flexibleInt(forKey: .sessionExpiresAt)
        struct Probe: Decodable {
            var state: String?
            var detail: String?
        }
        let probe = try? c.decode(Probe.self, forKey: .lastProbe)
        lastProbeState = probe?.state
        lastProbeDetail = probe?.detail
    }
}

struct WorkBuddyAccounts: Decodable, Equatable {
    var accounts: [WorkBuddyAccount]
    var defaultAccountId: String?

    enum CodingKeys: String, CodingKey {
        case accounts
        case defaultAccountId = "default_account_id"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        accounts = (try? c.decode([WorkBuddyAccount].self,
                                   forKey: .accounts)) ?? []
        defaultAccountId = c.flexibleString(
            forKey: .defaultAccountId)
    }
}

struct WorkBuddyStatus: Decodable {
    var loggedIn: Bool?
    var authMode: String?          // token | cookie | nil
    var model: String?
    var note: String?
    var cookieCount: Int?
    var hasSession: Bool?
    var sessionExpiresAt: Int?
    var hasToken: Bool?
    var tokenExpiresAt: Int?
    var accountId: String?
    var accountName: String?
    var accounts: [WorkBuddyAccount]?
    var defaultAccountId: String?

    enum CodingKeys: String, CodingKey {
        case model, note, accounts
        case loggedIn = "logged_in"
        case authMode = "auth_mode"
        case cookieCount = "cookie_count"
        case hasSession = "has_session"
        case sessionExpiresAt = "session_expires_at"
        case hasToken = "has_token"
        case tokenExpiresAt = "token_expires_at"
        case accountId = "account_id"
        case accountName = "account_name"
        case defaultAccountId = "default_account_id"
    }
}

struct WorkBuddyLoginSession: Decodable, Equatable {
    var id: String?
    var state: String?             // waiting | done | error | cancelled
    var detail: String?
    var authURL: String?
    var expiresAt: Int?
    var accountId: String?

    enum CodingKeys: String, CodingKey {
        case id, state, detail
        case authURL = "auth_url"
        case expiresAt = "expires_at"
        case accountId = "account_id"
    }

    var isWaiting: Bool { state == "waiting" }
}

struct WorkBuddyCookieImport: Decodable {
    var imported: Int?
    var loggedIn: Bool?
    var note: String?
    var accountId: String?
    var accountName: String?

    enum CodingKeys: String, CodingKey {
        case imported, note
        case loggedIn = "logged_in"
        case accountId = "account_id"
        case accountName = "account_name"
    }
}

extension APIClient {

    /// Account ids are server-minted (hex / "default"), but a
    /// path segment is still percent-encoded like every other
    /// id that rides a URL.
    private func wbAccountPath(_ accountId: String) -> String {
        let segment = accountId.addingPercentEncoding(
            withAllowedCharacters: CharacterSet(
                charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                    + "abcdefghijklmnopqrstuvwxyz0123456789-._~"))
            ?? accountId
        return "/api/workbuddy/accounts/\(segment)"
    }

    /// Settings writes carry the page marker the server's
    /// write_guard requires (403 without it).
    private func wbWriteRequest(
        _ path: String, method: String = "POST",
        jsonBody: [String: Any]? = nil) throws -> URLRequest {
        var req = try twRequest(path, method: method,
                                jsonBody: jsonBody)
        req.setValue("page", forHTTPHeaderField: "X-Tmuxweb-Workbuddy")
        return req
    }

    func workBuddyAccounts() async throws -> WorkBuddyAccounts {
        try await twSend(twRequest("/api/workbuddy/accounts"))
    }

    /// POST /accounts {name}; an empty name gets the server's
    /// default label. Returns the new account summary.
    func workBuddyAddAccount(name: String) async throws
        -> WorkBuddyAccount {
        try await twSend(wbWriteRequest(
            "/api/workbuddy/accounts", jsonBody: ["name": name]))
    }

    func workBuddyRenameAccount(id: String, name: String)
        async throws -> WorkBuddyAccount {
        try await twSend(wbWriteRequest(
            wbAccountPath(id), method: "PATCH",
            jsonBody: ["name": name]))
    }

    /// Row Toggle: PATCH {enabled}. A disabled account
    /// leaves the host list and cannot create tasks
    /// server-side; credentials/tasks stay.
    func workBuddySetAccountEnabled(id: String, enabled: Bool)
        async throws -> WorkBuddyAccount {
        try await twSend(wbWriteRequest(
            wbAccountPath(id), method: "PATCH",
            jsonBody: ["enabled": enabled]))
    }

    /// 检测连接状态: real server-side probe (fresh model
    /// list), same notice shape as probeMuseAccount.
    func workBuddyProbeAccount(id: String) async throws
        -> String {
        struct Probe: Decodable {
            var ok: Bool?
            var state: String
            var detail: String?
        }
        struct R: Decodable { var probe: Probe }
        let result: R = try await twSend(wbWriteRequest(
            wbAccountPath(id) + "/probe", jsonBody: [:]))
        return "\(result.probe.state) — \(result.probe.detail ?? "")"
    }

    /// DELETE /accounts/{id}: drops the account's credentials
    /// and its task rows server-side; returns the remaining
    /// account list (the server always keeps at least one).
    func workBuddyDeleteAccount(id: String) async throws
        -> WorkBuddyAccounts {
        try await twSend(wbWriteRequest(
            wbAccountPath(id), method: "DELETE"))
    }

    func workBuddyAccountStatus(id: String) async throws
        -> WorkBuddyStatus {
        try await twSend(twRequest(wbAccountPath(id) + "/status"))
    }

    func workBuddyLoginStart(accountId: String) async throws
        -> WorkBuddyLoginSession {
        try await twSend(wbWriteRequest(
            wbAccountPath(accountId) + "/login/headless/start",
            jsonBody: [:]))
    }

    func workBuddyLoginStatus(accountId: String, id: String)
        async throws -> WorkBuddyLoginSession {
        try await twSend(twRequest(
            wbAccountPath(accountId) + "/login/headless/status",
            query: [URLQueryItem(name: "id", value: id)]))
    }

    func workBuddyLoginCancel(accountId: String, id: String)
        async throws -> WorkBuddyLoginSession {
        try await twSend(wbWriteRequest(
            wbAccountPath(accountId) + "/login/headless/cancel",
            jsonBody: ["id": id]))
    }

    /// Cookie-Editor export (a JSON array) pasted by the user;
    /// forwarded verbatim, stored server-side only.
    func workBuddyImportCookies(accountId: String,
                                _ cookies: [[String: Any]])
        async throws -> WorkBuddyCookieImport {
        try await twSend(wbWriteRequest(
            wbAccountPath(accountId) + "/login/cookies",
            jsonBody: ["cookies": cookies]))
    }

    /// New task under one account: POST /api/workbuddy/tasks
    /// is multipart (prompt + account_id, the plugin page's
    /// form); there is no empty-task create, the first prompt
    /// is the create. Returns the task id (bare, no
    /// "workbuddy:" prefix) so the caller opens the chat at
    /// once through the shared provider path.
    func workBuddyCreateTask(accountId: String?, prompt: String)
        async throws -> String? {
        struct Made: Decodable {
            var id: String?
            enum CodingKeys: String, CodingKey { case id }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                id = c.flexibleString(forKey: .id)
            }
        }
        let boundary = "tmuxweb-" + UUID().uuidString
        var body = Data()
        func field(_ name: String, _ value: String) {
            body.append(Data(
                ("--\(boundary)\r\n"
                 + "Content-Disposition: form-data; "
                 + "name=\"\(name)\"\r\n\r\n"
                 + "\(value)\r\n").utf8))
        }
        field("prompt", prompt)
        if let accountId, !accountId.isEmpty {
            field("account_id", accountId)
        }
        body.append(Data("--\(boundary)--\r\n".utf8))
        var req = try twRequest("/api/workbuddy/tasks",
                                method: "POST")
        req.httpBody = body
        req.setValue("multipart/form-data; boundary=\(boundary)",
                     forHTTPHeaderField: "Content-Type")
        req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Workbuddy")
        let made: Made = try await twSend(req)
        guard let raw = made.id, !raw.isEmpty else { return nil }
        return raw.hasPrefix("workbuddy:")
            ? String(raw.dropFirst("workbuddy:".count)) : raw
    }
}
