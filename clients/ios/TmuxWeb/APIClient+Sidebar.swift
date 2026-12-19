import Foundation

// Sidebar-depth batch: session/window ops, recents block, bot
// topics, completion read-sync, tail preview. Reuses the tw*
// plumbing from APIClient+Home.swift.

extension APIClient {
    func renameSession(host: String, session: String, name: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/sessions/rename", method: "POST",
            jsonBody: ["host": host, "session": session, "name": name]))
    }

    /// New pane (window) inside an existing session, anchored on
    /// any pane of that session.
    func newPaneInSession(anchor: Pane, name: String, agent: String) async throws {
        var body: [String: Any] = [
            "name": name.isEmpty ? (anchor.session ?? "pane") : name,
            "create_dir": true,
            "keep_open": true,
        ]
        if !agent.isEmpty { body["agent"] = agent }
        try await twSendVoid(try twRequest(
            "/api/panes/\(Self.encodePaneId(anchor.id))/windows",
            method: "POST", jsonBody: body))
    }

    func renameWindow(paneId: String, name: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/rename",
            method: "POST", jsonBody: ["name": name]))
    }

    func recentList(limit: Int = 20) async throws -> [HomeRecent] {
        struct Resp: Decodable { var recent: [HomeRecent]? }
        let resp: Resp = try await twSend(try twRequest(
            "/api/home/recent", query: [URLQueryItem(name: "limit", value: "\(limit)")]))
        return resp.recent ?? []
    }

    func deleteRecent(paneId: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/home/recent/\(Self.encodePaneId(paneId))", method: "DELETE"))
    }

    func renamePin(paneId: String, label: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/home/recent/pin/\(Self.encodePaneId(paneId))",
            method: "PATCH", jsonBody: ["label": label]))
    }

    func botTopic(paneId: String) async throws -> String {
        struct Resp: Decodable { var title: String? }
        let resp: Resp = try await twSend(try twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/bot-topic"))
        return resp.title ?? ""
    }

    func markCompletionRead(_ completionId: Int) async {
        _ = try? await twSendVoid(try twRequest(
            "/api/needs-you/completions/\(completionId)/read", method: "POST"))
    }

    func tailPreview(paneId: String, lines: Int = 24) async throws -> String {
        struct Resp: Decodable { var text: String? }
        let resp: Resp = try await twSend(try twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/tail",
            query: [URLQueryItem(name: "lines", value: "\(lines)")]))
        return resp.text ?? ""
    }
}
