import Foundation

// Batch C API surface: home (favorites / recent / cards) and search.
// APIClient's plumbing is private to APIClient.swift, so this file
// builds its own requests from the same credentials: Bearer token
// when configured, otherwise the login cookie in shared storage
// (the same storage APIClient uses, so WebSocket auth is shared).

// flexibleBool / flexibleDouble live in Models.swift alongside
// flexibleString / flexibleInt.

/// Shared session for batch-C requests; cookie storage is the
/// shared one so the login / minted session cookie applies.
/// (A holder type because extensions cannot hold stored statics.)
private enum BatchCSession {
    static let shared: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.httpCookieStorage = .shared
        cfg.httpShouldSetCookies = true
        cfg.timeoutIntervalForRequest = 40
        return URLSession(configuration: cfg)
    }()
}

extension APIClient {

    func twRequest(_ path: String, method: String = "GET",
                   query: [URLQueryItem] = [],
                   jsonBody: [String: Any]? = nil) throws -> URLRequest {
        guard var comps = URLComponents(url: config.baseURL,
                                        resolvingAgainstBaseURL: false) else {
            throw APIError.badURL
        }
        comps.percentEncodedPath = path.preservingEscapesEncodedPath
        comps.percentEncodedQuery = query.encodedQueryString
        guard let url = comps.url else { throw APIError.badURL }
        var req = URLRequest(url: url)
        req.httpMethod = method
        if config.usesToken {
            req.setValue("Bearer \(config.credential)",
                         forHTTPHeaderField: "Authorization")
        }
        if let jsonBody {
            req.httpBody = try JSONSerialization.data(withJSONObject: jsonBody)
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return req
    }

    private func twCheck(_ response: URLResponse, data: Data) throws {
        guard let http = response as? HTTPURLResponse else { return }
        if http.statusCode == 401 { throw APIError.unauthorized }
        guard (200..<300).contains(http.statusCode) else {
            let object = try? JSONSerialization.jsonObject(with: data)
            let detail = (object as? [String: Any])?["detail"] as? String
            throw APIError.http(http.statusCode, detail ?? "")
        }
    }

    func twSend<T: Decodable>(_ req: URLRequest) async throws -> T {
        let (data, response) = try await APIClient.loggedData(BatchCSession.shared, req)
        try twCheck(response, data: data)
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch let error as DecodingError {
            let path = req.url?.path ?? "?"
            switch error {
            case .typeMismatch(_, let ctx), .valueNotFound(_, let ctx),
                 .keyNotFound(_, let ctx), .dataCorrupted(let ctx):
                let keys = ctx.codingPath.map(\.stringValue).joined(separator: ".")
                throw APIError.http(0, "\(path) 解码失败 \(keys): \(ctx.debugDescription)")
            @unknown default:
                throw APIError.http(0, "\(path) 解码失败: \(error.localizedDescription)")
            }
        }
    }

    func twSendVoid(_ req: URLRequest) async throws {
        let (data, response) = try await APIClient.loggedData(BatchCSession.shared, req)
        try twCheck(response, data: data)
    }

    /// Pane ids (`%12`, `host~%12`) as one percent-encoded segment.
    static func encodePaneId(_ paneId: String) -> String {
        paneId.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? paneId
    }

    // MARK: - home

    func home() async throws -> HomeResponse {
        try await twSend(try twRequest("/api/home", query: [URLQueryItem(name: "activity", value: "true")]))
    }

    func readHomeCard(id: String) async throws -> HomeCard {
        try await twSend(try twRequest("/api/home/cards/\(Self.encodePaneId(id))"))
    }

    func changeHomeCards(ids: [String], undo: String?, project: String?) async throws -> HomeCardChange {
        if let undo {
            return try await twSend(try twRequest("/api/home/cards/undo", method: "POST", jsonBody: ["undo": undo]))
        }
        var payload: [String: Any] = ["ids": ids]
        if let project { payload["project"] = project }
        return try await twSend(try twRequest("/api/home/cards/clear", method: "POST", jsonBody: payload))
    }

    func addFavorite(pane: String, note: String = "", title: String = "") async throws {
        try await twSendVoid(try twRequest(
            "/api/home/favorites", method: "POST",
            jsonBody: ["pane": pane, "note": note, "title": title]))
    }

    func removeFavorite(pane: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/home/favorites/\(Self.encodePaneId(pane))", method: "DELETE"))
    }

    func reportRecent(pane: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/home/recent", method: "POST", jsonBody: ["pane": pane]))
    }

    func pinRecent(pane: String, label: String, pinned: Bool) async throws {
        try await twSendVoid(try twRequest(
            "/api/home/recent/pin", method: "POST",
            jsonBody: ["pane": pane, "label": label, "pinned": pinned]))
    }

    func createCard(title: String, body: String, pane: String?,
                    kind: String = "note") async throws {
        var payload: [String: Any] = ["title": title, "body": body, "kind": kind]
        if let pane { payload["pane"] = pane }
        try await twSendVoid(try twRequest(
            "/api/home/cards", method: "POST", jsonBody: payload))
    }

    func deleteCard(id: String) async throws {
        let encoded = id.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? id
        try await twSendVoid(try twRequest(
            "/api/home/cards/\(encoded)", method: "DELETE"))
    }

    // MARK: - search

    func search(query: String, limit: Int = 20,
                includeMessages: Bool) async throws -> SearchResponse {
        try await twSend(try twRequest("/api/home/search", query: [
            URLQueryItem(name: "q", value: query),
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "messages", value: includeMessages ? "1" : "0"),
            // 0.96 shared syntax; also enables Home `re:` regex.
            URLQueryItem(name: "syntax", value: "shared"),
        ]))
    }
}

// MARK: - home models (all fields tolerant / optional)

struct HomeCall: Decodable, Identifiable {
    let id, sender, target, tool, status, pane: String
    let created: Double
    var label: String {
        ["queued":"排队中", "running":"执行中", "submitted":"已提交", "received":"已接收",
         "pasted":"已粘贴", "target_changed":"目标已切换", "ok":"完成", "succeeded":"完成", "failed":"失败", "error":"出错", "cancelled":"已取消",
         "stale":"待核实", "timeout":"超时", "revoked":"已撤权", "waiting":"等待回复",
         "ready":"已回复", "uncertain":"待核实", "dispatching":"发送中"][status] ?? "未知"
    }
}

struct HomeResponse: Decodable {
    var mcp_calls: [HomeCall]?
    var favorites: [HomeFavorite]?
    var recent: [HomeRecent]?
    var cards: [HomeCard]?
    var activity: [HomeActivity]?
    var stats: HomeStats?
}

struct HomeFavorite: Decodable, Identifiable, Hashable {
    var pane: String
    var note: String?
    var status: String?
    var provider: String?
    var title: String?
    var path: String?
    var session: String?
    var host: String?
    var waiting: Bool?
    var preview: Preview?

    var id: String { pane }

    struct Preview: Decodable, Hashable {
        var role: String?
        var text: String?
        var timestamp: String?

        enum CodingKeys: String, CodingKey { case role, text, timestamp }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            role = c.flexibleString(forKey: .role)
            text = c.flexibleString(forKey: .text)
            timestamp = c.flexibleString(forKey: .timestamp)
        }
    }

    enum CodingKeys: String, CodingKey {
        case pane, note, status, provider, title, path, session, host, waiting, preview
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pane = c.flexibleString(forKey: .pane) ?? ""
        note = c.flexibleString(forKey: .note)
        status = c.flexibleString(forKey: .status)
        provider = c.flexibleString(forKey: .provider)
        title = c.flexibleString(forKey: .title)
        path = c.flexibleString(forKey: .path)
        session = c.flexibleString(forKey: .session)
        host = c.flexibleString(forKey: .host)
        waiting = c.flexibleBool(forKey: .waiting)
        preview = try? c.decode(Preview.self, forKey: .preview)
    }

    var displayTitle: String {
        // Server sends empty strings (not null) for a favorite
        // whose pane is gone; falling through to an empty
        // session rendered a blank row with only a red dot
        // (2026-12-21 ui12-home screenshot).
        for candidate in [title, note, session] {
            let trimmed = candidate?
                .trimmingCharacters(in: .whitespaces) ?? ""
            if !trimmed.isEmpty { return trimmed }
        }
        return pane.isEmpty ? "离线收藏" : "离线收藏 · \(pane)"
    }
}

struct HomeRecent: Decodable, Identifiable, Hashable {
    var pane: String
    var label: String?
    var pinned: Bool?
    var favorite: Bool?
    var title: String?
    var visitedAt: Double?
    var number: Int?

    var id: String { pane }

    enum CodingKeys: String, CodingKey {
        case pane, label, pinned, favorite, title, number
        case visitedAt = "visited_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pane = c.flexibleString(forKey: .pane) ?? ""
        label = c.flexibleString(forKey: .label)
        pinned = c.flexibleBool(forKey: .pinned)
        favorite = c.flexibleBool(forKey: .favorite)
        title = c.flexibleString(forKey: .title)
        visitedAt = c.flexibleDouble(forKey: .visitedAt)
        number = c.flexibleInt(forKey: .number)
    }

    var displayTitle: String {
        if let label, !label.isEmpty { return label }
        if let title, !title.isEmpty { return title }
        return pane
    }
}

struct HomeCardChange: Decodable {
    let undo: String?
}

struct HomeActivity: Decodable, Identifiable {
    struct Member: Decodable, Identifiable {
        let id, ref, status, title, host: String
    }
    let id: String
    let name: String?
    let ids: [String]
    let members: [Member]?
    let busy, needs, alerts: Int?

    var caption: String {
        guard let members else { return "\(ids.count) 次提醒" }
        var parts = ["\(members.count) 个会话"]
        if let needs, needs > 0 { parts.append("\(needs) 待回答") }
        if let busy, busy > 0 { parts.append("\(busy) 运行中") }
        if !ids.isEmpty { parts.append("\(ids.count) 条动态") }
        if let alerts, alerts > 0 { parts.append("\(alerts) 提醒") }
        return parts.joined(separator: " · ")
    }
}

struct HomeCard: Decodable, Identifiable, Hashable {
    struct Checklist: Decodable, Hashable {
        let done, total: Int
        let next: String?
    }
    var progress: Checklist?
    var truncated: Bool?
    var kindLabel: String {
        ["result": "成果", "alert": "提醒", "link": "链接"][kind ?? ""] ?? "笔记"
    }
    var id: String
    var title: String?
    var body: String?
    var paneId: String?
    var kind: String?
    var createdAt: String?
    var updatedAt: String?

    enum CodingKeys: String, CodingKey {
        case id, title, body, kind, truncated, progress
        case paneId = "pane_id"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        title = c.flexibleString(forKey: .title)
        truncated = try c.decodeIfPresent(Bool.self, forKey: .truncated)
        progress = try c.decodeIfPresent(Checklist.self, forKey: .progress)
        body = c.flexibleString(forKey: .body)
        paneId = c.flexibleString(forKey: .paneId)
        kind = c.flexibleString(forKey: .kind)
        createdAt = c.flexibleString(forKey: .createdAt)
        updatedAt = c.flexibleString(forKey: .updatedAt)
    }
}

struct HomeStats: Decodable, Hashable {
    var panes: Int?
    var busy: Int?
    var idle: Int?
    var favorites: Int?
    var cards: Int?

    enum CodingKeys: String, CodingKey {
        case panes, busy, idle, favorites, cards
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        panes = c.flexibleInt(forKey: .panes)
        busy = c.flexibleInt(forKey: .busy)
        idle = c.flexibleInt(forKey: .idle)
        favorites = c.flexibleInt(forKey: .favorites)
        cards = c.flexibleInt(forKey: .cards)
    }
}

// MARK: - search models

struct SearchResponse: Decodable {
    var query: String?
    var mode: String?
    var hosts: [SearchHostHit]?
    var sessions: [SearchSessionHit]?
    var panes: [SearchPaneHit]?
    var messages: [SearchMessageHit]?
}

struct SearchHostHit: Decodable, Identifiable, Hashable {
    var id: String
    var name: String?
    var panes: Int?

    enum CodingKeys: String, CodingKey { case id, name, panes }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        name = c.flexibleString(forKey: .name)
        panes = c.flexibleInt(forKey: .panes)
    }
}

struct SearchSessionHit: Decodable, Identifiable, Hashable {
    var host: String?
    var session: String?
    var panes: Int?

    var id: String { "\(host ?? "")/\(session ?? "")" }

    enum CodingKeys: String, CodingKey { case host, session, panes }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        host = c.flexibleString(forKey: .host)
        session = c.flexibleString(forKey: .session)
        panes = c.flexibleInt(forKey: .panes)
    }
}

struct SearchPaneHit: Decodable, Identifiable, Hashable {
    var id: String
    var hostId: String?
    var hostName: String?
    var target: String?
    var session: String?
    var provider: String?
    var status: String?
    var title: String?
    var path: String?
    var number: Int?
    var match: String?

    enum CodingKeys: String, CodingKey {
        case id, target, session, provider, status, title, path, number, match
        case hostId = "host_id"
        case hostName = "host_name"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        hostId = c.flexibleString(forKey: .hostId)
        hostName = c.flexibleString(forKey: .hostName)
        target = c.flexibleString(forKey: .target)
        session = c.flexibleString(forKey: .session)
        provider = c.flexibleString(forKey: .provider)
        status = c.flexibleString(forKey: .status)
        title = c.flexibleString(forKey: .title)
        path = c.flexibleString(forKey: .path)
        number = c.flexibleInt(forKey: .number)
        match = c.flexibleString(forKey: .match)
    }

    var displayTitle: String {
        if let title, !title.isEmpty { return title }
        return target ?? session ?? id
    }
}

struct SearchMessageHit: Decodable, Identifiable, Hashable {
    var pane: String
    var title: String?
    var session: String?
    var host: String?
    var role: String?
    var snippet: String?

    var id: String { "\(pane)|\(snippet ?? "")" }

    enum CodingKeys: String, CodingKey {
        case pane, title, session, host, role, snippet
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pane = c.flexibleString(forKey: .pane) ?? ""
        title = c.flexibleString(forKey: .title)
        session = c.flexibleString(forKey: .session)
        host = c.flexibleString(forKey: .host)
        role = c.flexibleString(forKey: .role)
        snippet = c.flexibleString(forKey: .snippet)
    }
}
