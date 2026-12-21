import Foundation

// Batch G: dsh structured chats (plugins/dsh/plugin.py).
// Sessions ride along on GET /api/hosts as chat_sessions on the
// owner host row (or chat_hosts[0] when no host matches), plus
// dsh_workspaces / dsh_new / dsh_pending. Live rows stream over
// SSE: snapshot{messages}, message{message}, state{running,label},
// offline. Writes require header X-Tmuxweb-Dsh: chat.

struct DSHSession: Decodable, Identifiable, Hashable {
    var id: String            // "dsh:{sid}"
    var title: String?
    var provider: String?
    var workspace: String?
    var workspaceId: String?
    var active: Bool?
    var managed: Bool?
    var number: Int?

    init(id: String, title: String? = nil, workspaceId: String? = nil,
         managed: Bool? = nil) {
        self.id = id
        self.title = title
        self.workspaceId = workspaceId
        self.managed = managed
    }

    var sid: String { id.hasPrefix("dsh:") ? String(id.dropFirst(4)) : id }
    var displayTitle: String {
        if let title, !title.isEmpty { return title }
        return "dsh 对话"
    }

    enum CodingKeys: String, CodingKey {
        case id, title, provider, workspace, active, managed, number
        case workspaceId = "workspace_id"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        title = c.flexibleString(forKey: .title)
        provider = c.flexibleString(forKey: .provider)
        workspace = c.flexibleString(forKey: .workspace)
        workspaceId = c.flexibleString(forKey: .workspaceId)
        active = c.flexibleBool(forKey: .active)
        managed = c.flexibleBool(forKey: .managed)
        number = c.flexibleInt(forKey: .number)
    }
}

struct DSHWorkspace: Decodable, Identifiable, Hashable {
    var id: String
    var title: String?
    var path: String?

    init(id: String, title: String? = nil, path: String? = nil) {
        self.id = id
        self.title = title
        self.path = path
    }

    enum CodingKeys: String, CodingKey { case id, title, path }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        title = c.flexibleString(forKey: .title)
        path = c.flexibleString(forKey: .path)
    }
}

struct DSHDirectory: Decodable {
    init() {}
    var sessions: [DSHSession] = []
    var workspaces: [DSHWorkspace] = []
    var pending: Bool = false

    private struct HostRow: Decodable {
        var chatSessions: [DSHSession]?
        var workspaces: [DSHWorkspace]?
        enum CodingKeys: String, CodingKey {
            case chatSessions = "chat_sessions"
            case workspaces = "dsh_workspaces"
        }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            chatSessions = try? c.decode([DSHSession].self, forKey: .chatSessions)
            workspaces = try? c.decode([DSHWorkspace].self, forKey: .workspaces)
        }
    }

    enum CodingKeys: String, CodingKey {
        case hosts, chatHosts = "chat_hosts", pending = "dsh_pending"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rows = (try? c.decode([HostRow].self, forKey: .hosts)) ?? []
        let chatRows = (try? c.decode([HostRow].self, forKey: .chatHosts)) ?? []
        sessions = (rows + chatRows).flatMap { $0.chatSessions ?? [] }
        workspaces = (rows + chatRows).flatMap { $0.workspaces ?? [] }
        pending = c.flexibleBool(forKey: .pending) ?? false
    }
}

struct DSHFile: Decodable, Hashable {
    var index: Int?
    var name: String?
    var description: String?
    enum CodingKeys: String, CodingKey { case index, name, description }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        index = c.flexibleInt(forKey: .index)
        name = c.flexibleString(forKey: .name)
        description = c.flexibleString(forKey: .description)
    }
}

struct DSHRow: Decodable, Identifiable, Hashable {
    var seq: Int
    var role: String?
    var text: String?
    var files: [DSHFile]?
    var failed: Bool?
    var id: Int { seq }

    enum CodingKeys: String, CodingKey { case seq, role, text, files, failed, time }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        seq = c.flexibleInt(forKey: .seq) ?? 0
        role = c.flexibleString(forKey: .role)
        text = c.flexibleString(forKey: .text)
        files = try? c.decode([DSHFile].self, forKey: .files)
        failed = c.flexibleBool(forKey: .failed)
    }
}

enum DSHEvent {
    case snapshot([DSHRow])
    case message(DSHRow)
    case state(running: Bool, label: String)
    case offline
}

private struct DSHFrame: Decodable {
    var type: String?
    var messages: [DSHRow]?
    var message: DSHRow?
    var running: Bool?
    var label: String?
    enum CodingKeys: String, CodingKey { case type, messages, message, running, label }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        type = c.flexibleString(forKey: .type)
        messages = try? c.decode([DSHRow].self, forKey: .messages)
        message = try? c.decode(DSHRow.self, forKey: .message)
        running = c.flexibleBool(forKey: .running)
        label = c.flexibleString(forKey: .label)
    }
}

/// Long-lived SSE session (no request timeout; server keepalives).
private enum DSHStreamSession {
    static let shared: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.httpCookieStorage = .shared
        cfg.httpShouldSetCookies = true
        cfg.timeoutIntervalForRequest = 3600
        cfg.timeoutIntervalForResource = 3600
        return URLSession(configuration: cfg)
    }()
}

extension APIClient {

    func dshDirectory() async throws -> DSHDirectory {
        try await twSend(try twRequest("/api/hosts"))
    }

    private func dshWrite(_ path: String, method: String,
                          jsonBody: [String: Any]? = nil) async throws {
        var req = try twRequest(path, method: method, jsonBody: jsonBody)
        req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Dsh")
        try await twSendVoid(req)
    }

    func dshSend(sid: String, text: String) async throws {
        try await dshWrite("/api/dsh/sessions/\(sid)/messages", method: "POST",
                           jsonBody: ["id": UUID().uuidString, "text": text,
                                      "receipts": [String]()])
    }

    func dshRenameSession(sid: String, title: String) async throws {
        try await dshWrite("/api/dsh/sessions/\(sid)", method: "PATCH",
                           jsonBody: ["title": title])
    }

    func dshArchiveSession(sid: String, stop: Bool = false) async throws {
        var req = try twRequest("/api/dsh/sessions/\(sid)", method: "DELETE",
                                query: stop ? [URLQueryItem(name: "stop", value: "true")] : [])
        req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Dsh")
        try await twSendVoid(req)
    }

    /// Returns the new session id (server: {session, pane:"dsh:<sid>"}),
    /// so callers can open the chat immediately like web does.
    func dshCreateSession(workspaceId: String) async throws -> String? {
        struct Made: Decodable {
            var session: String?
            var pane: String?
            enum CodingKeys: String, CodingKey { case session, pane }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                session = c.flexibleString(forKey: .session)
                pane = c.flexibleString(forKey: .pane)
            }
        }
        var req = try twRequest("/api/dsh/workspaces/\(workspaceId)/sessions",
                                method: "POST")
        req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Dsh")
        let made: Made = try await twSend(req)
        if let session = made.session, !session.isEmpty { return session }
        if let pane = made.pane, pane.hasPrefix("dsh:") {
            return String(pane.dropFirst(4))
        }
        return nil
    }

    func dshCreateWorkspace(path: String) async throws {
        try await dshWrite("/api/dsh/workspaces", method: "POST",
                           jsonBody: ["path": path, "create": true])
    }

    func dshRenameWorkspace(id: String, title: String) async throws {
        try await dshWrite("/api/dsh/workspaces/\(id)", method: "PATCH",
                           jsonBody: ["title": title])
    }

    func dshDeleteWorkspace(id: String) async throws {
        try await dshWrite("/api/dsh/workspaces/\(id)", method: "DELETE")
    }

    /// SSE event stream. Ends on offline frame or task cancellation;
    /// caller reconnects (server suggests retry: 5000).
    func dshEvents(sid: String) -> AsyncThrowingStream<DSHEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let req = try twRequest("/api/dsh/sessions/\(sid)/events")
                    let (bytes, response) = try await DSHStreamSession.shared.bytes(for: req)
                    if let http = response as? HTTPURLResponse,
                       !(200..<300).contains(http.statusCode) {
                        throw APIError.http(http.statusCode, "dsh 事件流连接失败")
                    }
                    for try await line in bytes.lines {
                        if Task.isCancelled { break }
                        guard line.hasPrefix("data:") else { continue }
                        let payload = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                        guard let data = payload.data(using: .utf8),
                              let frame = try? JSONDecoder().decode(DSHFrame.self, from: data)
                        else { continue }
                        switch frame.type {
                        case "snapshot":
                            continuation.yield(.snapshot(frame.messages ?? []))
                        case "message":
                            if let row = frame.message { continuation.yield(.message(row)) }
                        case "state":
                            continuation.yield(.state(running: frame.running ?? false,
                                                      label: frame.label ?? ""))
                        case "offline":
                            continuation.yield(.offline)
                            continuation.finish()
                            return
                        default:
                            break
                        }
                    }
                    continuation.finish()
                } catch {
                    if Task.isCancelled {
                        continuation.finish()
                    } else {
                        continuation.finish(throwing: error)
                    }
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}
