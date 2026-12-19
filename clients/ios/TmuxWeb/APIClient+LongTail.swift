import Foundation

// Long-tail API surface: imported share chats and chat handoff.
// Reuses twRequest / twSend / twSendVoid from APIClient+Home.swift.

// MARK: - imported chats models

struct ImportedChat: Decodable, Identifiable, Hashable {
    var id: String
    var name: String?
    var url: String?
    /// First character of the stored credential: "w" may speak,
    /// "r" is read-only relay, "" / nil is a plain browser import.
    var scope: String?

    enum CodingKeys: String, CodingKey { case id, name, url, scope }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        name = c.flexibleString(forKey: .name)
        url = c.flexibleString(forKey: .url)
        scope = c.flexibleString(forKey: .scope)
    }

    var isWritable: Bool { scope == "w" }

    var displayName: String {
        if let name, !name.isEmpty { return name }
        return url ?? id
    }
}

struct ImportedChatsResponse: Decodable {
    var chats: [ImportedChat]?

    enum CodingKeys: String, CodingKey { case chats }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        chats = try? c.decode([ImportedChat].self, forKey: .chats)
    }
}

/// 202 body of POST /api/imported-chats. `verify` is the share
/// owner's "<shareurl>/import" endpoint; it accepts a browser
/// form POST (state + relay_proof), not a GET — see
/// ImportedChatsView for how the verification page is opened.
/// `draft` is the sealed token handed back to finishImport.
struct ImportDraft: Decodable, Hashable {
    var verify: String?
    var state: String?
    var draft: String?
    var relayProof: String?

    enum CodingKeys: String, CodingKey {
        case verify, state, draft
        case relayProof = "relay_proof"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        verify = c.flexibleString(forKey: .verify)
        state = c.flexibleString(forKey: .state)
        draft = c.flexibleString(forKey: .draft)
        relayProof = c.flexibleString(forKey: .relayProof)
    }
}

struct ImportedMessage: Decodable, Identifiable, Hashable {
    var role: String?
    var text: String?

    enum CodingKeys: String, CodingKey { case role, text }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        role = c.flexibleString(forKey: .role)
        text = c.flexibleString(forKey: .text)
    }

    var id: String { "\(role ?? "")|\(text ?? "")" }
    var isUser: Bool { role == "user" }
}

/// GET /api/imported-chats/{id}/messages — last 20 messages.
struct ImportedMessages: Decodable {
    var messages: [ImportedMessage]?

    enum CodingKeys: String, CodingKey { case messages }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        messages = try? c.decode([ImportedMessage].self, forKey: .messages)
    }
}

/// POST /api/imported-chats/{id}/messages — "submitted" or
/// "unconfirmed" (sent, but the far side did not confirm).
struct ImportedSendResponse: Decodable {
    var status: String?

    enum CodingKeys: String, CodingKey { case status }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = c.flexibleString(forKey: .status)
    }
}

// MARK: - handoff model

/// POST /api/chat/handoff result. A preview carries the history
/// excerpt that would be carried over plus the `revision` the
/// follow-up direct / draft call must echo; `direct` says which
/// of the two the server will accept (true → direct only,
/// false → draft only). For draft, `text` is the payload the
/// client drops into the target composer itself.
struct HandoffPlan: Decodable {
    var text: String?
    var history: String?
    var revision: String?
    var targetSession: String?
    var count: Int?
    var omitted: Int?
    var incremental: Bool?
    var limited: Bool?
    var direct: Bool?
    var submitted: Bool?

    enum CodingKeys: String, CodingKey {
        case text, history, revision, count, omitted
        case incremental, limited, direct, submitted
        case targetSession = "target_session"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        text = c.flexibleString(forKey: .text)
        history = c.flexibleString(forKey: .history)
        revision = c.flexibleString(forKey: .revision)
        targetSession = c.flexibleString(forKey: .targetSession)
        count = c.flexibleInt(forKey: .count)
        omitted = c.flexibleInt(forKey: .omitted)
        incremental = c.flexibleBool(forKey: .incremental)
        limited = c.flexibleBool(forKey: .limited)
        direct = c.flexibleBool(forKey: .direct)
        submitted = c.flexibleBool(forKey: .submitted)
    }
}

// MARK: - endpoints

extension APIClient {

    /// scheme://host[:port] of the configured server, no path.
    /// The share-import verification form must be submitted from
    /// this origin: the owner page bounces the confirmation back
    /// to "<origin>/api/imported-chats/confirm".
    var twOrigin: URL? {
        guard let scheme = config.baseURL.scheme,
              let host = config.baseURL.host else { return nil }
        var comps = URLComponents()
        comps.scheme = scheme
        comps.host = host
        comps.port = config.baseURL.port
        return comps.url
    }

    private func encodeImportedId(_ id: String) -> String {
        id.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? id
    }

    func importedChats() async throws -> ImportedChatsResponse {
        try await twSend(try twRequest("/api/imported-chats"))
    }

    /// Starts an import; the returned draft still needs the
    /// browser verification step before finishImport succeeds.
    func startImport(url: String, name: String) async throws -> ImportDraft {
        try await twSend(try twRequest(
            "/api/imported-chats", method: "POST",
            jsonBody: ["url": url, "name": name]))
    }

    /// 409 until the owner page has confirmed the import (or the
    /// draft has expired); the caller may retry after verifying.
    func finishImport(draft: String) async throws -> ImportedChatsResponse {
        try await twSend(try twRequest(
            "/api/imported-chats/finish", method: "POST",
            jsonBody: ["draft": draft]))
    }

    func deleteImportedChat(id: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/imported-chats/\(encodeImportedId(id))", method: "DELETE"))
    }

    func importedMessages(id: String) async throws -> ImportedMessages {
        try await twSend(try twRequest(
            "/api/imported-chats/\(encodeImportedId(id))/messages"))
    }

    /// Read-only credentials get a 403 from the server.
    func sendImportedMessage(id: String, text: String) async throws -> ImportedSendResponse {
        try await twSend(try twRequest(
            "/api/imported-chats/\(encodeImportedId(id))/messages",
            method: "POST", jsonBody: ["text": text]))
    }

    /// delivery: "preview" (no revision needed), "direct" or
    /// "draft" (both must echo the preview revision, and the
    /// preview's direct flag must match, else 409 re-preview).
    /// request is 1–4000 characters server-side.
    func handoff(source: String, target: String, request: String,
                 revision: String = "", delivery: String = "preview") async throws -> HandoffPlan {
        try await twSend(try twRequest(
            "/api/chat/handoff", method: "POST",
            jsonBody: ["source": source, "target": target,
                       "request": request, "revision": revision,
                       "delivery": delivery]))
    }
}
