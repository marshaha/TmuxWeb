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
    /// any pane of that session (POST /api/panes/{id}/windows,
    /// the Web session-row +). `path` is the working directory
    /// (prefilled with the session's current path, editable;
    /// empty keeps tmux's default). Returns the created panes.
    @discardableResult
    func newPaneInSession(anchor: Pane, name: String, agent: String,
                          path: String = "",
                          fullAccess: Bool = false,
                          agentArgs: String = "",
                          structuredChat: Bool = false,
                          interfaceMode: String = "",
                          trustWorkspace: Bool = false) async throws -> CreateSessionResponse {
        var body: [String: Any] = [
            "name": name.isEmpty ? (anchor.session ?? "pane") : name,
            "path": path,
            "agent_args": agentArgs,
            "full_access": fullAccess,
            "structured_chat": structuredChat,
            // "" = per-harness default preference; native /
            // structured = one-off override (see createSession).
            "interface_mode": interfaceMode,
            "trust_workspace": trustWorkspace,
            "create_dir": true,
            "keep_open": true,
        ]
        if !agent.isEmpty { body["agent"] = agent }
        return try await twSend(try twRequest(
            "/api/panes/\(Self.encodePaneId(anchor.id))/windows",
            method: "POST", jsonBody: body))
    }


    func recentList(limit: Int = 20) async throws -> [HomeRecent] {
        struct Resp: Decodable { var recent: [HomeRecent]? }
        let data = try await extSendData(try extRequest(
            "/api/home/recent", query: [URLQueryItem(name: "limit", value: "\(limit)")]))
        // Only the full-size list is the sidebar cache; small
        // limit probes (widget) must not shrink it.
        if limit >= 20 { OfflineCache.saveRecentsData(data) }
        return (try JSONDecoder().decode(Resp.self, from: data)).recent ?? []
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
