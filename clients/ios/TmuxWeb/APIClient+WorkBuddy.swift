import Foundation

// WorkBuddy plugin settings surface (plugins/workbuddy/plugin.py):
//   GET  /api/workbuddy/status
//   POST /api/workbuddy/login/headless/start
//   GET  /api/workbuddy/login/headless/status?id=
//   POST /api/workbuddy/login/headless/cancel {id}
//   POST /api/workbuddy/login/cookies {cookies: [...]}
// No credential values ever come back: status reports shape
// only (counts, expiry), login reports id + auth_url + state.
// Writes need the X-Tmuxweb-Workbuddy: page marker (the
// server's CSRF write_guard, same as the plugin page);
// without it every settings write 403s.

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

    enum CodingKeys: String, CodingKey {
        case model, note
        case loggedIn = "logged_in"
        case authMode = "auth_mode"
        case cookieCount = "cookie_count"
        case hasSession = "has_session"
        case sessionExpiresAt = "session_expires_at"
        case hasToken = "has_token"
        case tokenExpiresAt = "token_expires_at"
    }
}

struct WorkBuddyLoginSession: Decodable {
    var id: String?
    var state: String?             // waiting | done | error | cancelled
    var detail: String?
    var authURL: String?
    var expiresAt: Int?

    enum CodingKeys: String, CodingKey {
        case id, state, detail
        case authURL = "auth_url"
        case expiresAt = "expires_at"
    }

    var isWaiting: Bool { state == "waiting" }
}

struct WorkBuddyCookieImport: Decodable {
    var imported: Int?
    var loggedIn: Bool?
    var note: String?

    enum CodingKeys: String, CodingKey {
        case imported, note
        case loggedIn = "logged_in"
    }
}

extension APIClient {

    /// Settings writes carry the page marker the server's
    /// write_guard requires (403 without it).
    private func wbWriteRequest(
        _ path: String, jsonBody: [String: Any]) throws -> URLRequest {
        var req = try twRequest(path, method: "POST", jsonBody: jsonBody)
        req.setValue("page", forHTTPHeaderField: "X-Tmuxweb-Workbuddy")
        return req
    }

    func workBuddyStatus() async throws -> WorkBuddyStatus {
        try await twSend(twRequest("/api/workbuddy/status"))
    }

    func workBuddyLoginStart() async throws -> WorkBuddyLoginSession {
        try await twSend(wbWriteRequest(
            "/api/workbuddy/login/headless/start", jsonBody: [:]))
    }

    func workBuddyLoginStatus(
        id: String) async throws -> WorkBuddyLoginSession {
        try await twSend(twRequest(
            "/api/workbuddy/login/headless/status",
            query: [URLQueryItem(name: "id", value: id)]))
    }

    func workBuddyLoginCancel(
        id: String) async throws -> WorkBuddyLoginSession {
        try await twSend(wbWriteRequest(
            "/api/workbuddy/login/headless/cancel",
            jsonBody: ["id": id]))
    }

    /// Cookie-Editor export (a JSON array) pasted by the user;
    /// forwarded verbatim, stored server-side only.
    func workBuddyImportCookies(
        _ cookies: [[String: Any]]) async throws
        -> WorkBuddyCookieImport {
        try await twSend(wbWriteRequest(
            "/api/workbuddy/login/cookies",
            jsonBody: ["cookies": cookies]))
    }
}
