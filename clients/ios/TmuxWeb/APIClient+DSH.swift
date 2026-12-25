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

/// Delivery-file preview (GET .../deliveries/{seq}/{index}):
/// kind text (<=128KiB prefix), media (image/pdf <=2MiB, base64
/// in `data`), large, or binary (download only).
struct DSHDeliveryPreview: Decodable {
    var name: String?
    var size: Int64?
    var kind: String?
    var mime: String?
    var text: String?
    var data: String?
    var truncated: Bool?

    enum CodingKeys: String, CodingKey {
        case name, size, kind, mime, text, data, truncated
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name)
        size = c.flexibleInt(forKey: .size).map(Int64.init)
        kind = c.flexibleString(forKey: .kind)
        mime = c.flexibleString(forKey: .mime)
        text = c.flexibleString(forKey: .text)
        data = c.flexibleString(forKey: .data)
        truncated = c.flexibleBool(forKey: .truncated)
    }
}

extension APIClient {

    func dshDirectory() async throws -> DSHDirectory {
        try await twSend(try twRequest("/api/hosts"))
    }

    /// All dsh calls funnel plugin 404s through the shared
    /// judgement: 未启用 only when /api/plugins agrees, load
    /// errors keep their diagnostic, real 404s pass through.
    private func dshMapped<T>(_ body: () async throws -> T) async throws -> T {
        do {
            return try await body()
        } catch {
            throw await mapPluginError(name: "dsh", displayName: "dsh", error)
        }
    }

    private func dshWrite(_ path: String, method: String,
                          jsonBody: [String: Any]? = nil) async throws {
        try await dshMapped {
            var req = try twRequest(path, method: method, jsonBody: jsonBody)
            req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Dsh")
            try await twSendVoid(req)
        }
    }

    /// GET /api/dsh/sessions — the catalog list (items carry
    /// id "dsh:{sid}"). Complements the hosts-embedded directory.
    func dshSessions() async throws -> [DSHSession] {
        struct Response: Decodable {
            var items: [DSHSession]?
            enum CodingKeys: String, CodingKey { case items }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                items = try? c.decode([DSHSession].self, forKey: .items)
            }
        }
        let response: Response = try await dshMapped {
            try await twSend(try twRequest("/api/dsh/sessions"))
        }
        return response.items ?? []
    }

    /// GET .../commands -> {provider, commands, skills}; same
    /// shape the pane composer already consumes.
    func dshCommands(sid: String) async throws -> PaneSkills {
        try await dshMapped {
            try await twSend(try twRequest(
                "/api/dsh/sessions/\(sid)/commands"))
        }
    }

    /// GET .../models -> ModelCatalog shape (groups/current/
    /// current_provider), same picker as panes.
    func dshModels(sid: String) async throws -> ModelCatalog {
        try await dshMapped {
            try await twSend(try twRequest(
                "/api/dsh/sessions/\(sid)/models"))
        }
    }

    /// POST .../model {provider, model}; returns the refreshed
    /// catalog. Applies from the chat's next step (web parity).
    func dshChooseModel(sid: String, provider: String, model: String)
        async throws -> ModelCatalog {
        try await dshMapped {
            var req = try twRequest("/api/dsh/sessions/\(sid)/model",
                                    method: "POST",
                                    jsonBody: ["provider": provider,
                                               "model": model])
            req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Dsh")
            return try await twSend(req)
        }
    }

    func dshDeliveryPreview(sid: String, seq: Int, index: Int)
        async throws -> DSHDeliveryPreview {
        try await dshMapped {
            try await twSend(try twRequest(
                "/api/dsh/sessions/\(sid)/deliveries/\(seq)/\(index)"))
        }
    }

    /// GET .../deliveries/{seq}/{index}?download=true — raw bytes.
    func dshDeliveryDownload(sid: String, seq: Int, index: Int)
        async throws -> Data {
        try await dshMapped {
            try await extSendData(try extRequest(
                "/api/dsh/sessions/\(sid)/deliveries/\(seq)/\(index)",
                query: [URLQueryItem(name: "download", value: "true")]))
        }
    }

    /// PUT .../uploads/{token}?name&total&offset, chunked at the
    /// server's 4MiB cap; returns the receipt id to attach to a
    /// prompt. 409 carries the server's offset for resume.
    func dshUpload(sid: String, name: String, data: Data)
        async throws -> String {
        struct Chunk: Decodable {
            var offset: Int?
            var receipt: String?
            enum CodingKeys: String, CodingKey { case offset, receipt }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                offset = c.flexibleInt(forKey: .offset)
                receipt = c.flexibleString(forKey: .receipt)
            }
        }
        let token = UUID().uuidString.lowercased()
        let chunkSize = 4 * 1024 * 1024
        var offset = 0
        while true {
            let end = min(offset + chunkSize, data.count)
            let slice = data.subdata(in: offset..<end)
            var req = try extRequest(
                "/api/dsh/sessions/\(sid)/uploads/\(token)",
                method: "PUT",
                query: [URLQueryItem(name: "name", value: name),
                        URLQueryItem(name: "total", value: String(data.count)),
                        URLQueryItem(name: "offset", value: String(offset))],
                rawBody: slice)
            req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Dsh")
            do {
                let result: Chunk = try await dshMapped {
                    try await extSend(req)
                }
                if let receipt = result.receipt, !receipt.isEmpty {
                    return receipt
                }
                offset = result.offset ?? end
                if offset >= data.count && data.count > 0 {
                    // Final chunk answered without a receipt: ask
                    // once more at EOF (server replays the receipt).
                    if end == data.count && slice.isEmpty {
                        throw APIError.http(502, "附件传输未确认，请重试")
                    }
                }
            } catch let APIError.http(409, _) {
                // Offset drift: the 409 body is not surfaced by
                // extSend; restart from the server's last ack by
                // re-probing with an empty final chunk is unsafe,
                // so surface for a fresh retry with a new token.
                throw APIError.http(409, "附件上传进度不一致，请重试")
            }
            if data.isEmpty { break }
        }
        throw APIError.http(502, "附件传输未确认，请重试")
    }

    func dshSend(sid: String, text: String,
                 receipts: [String] = []) async throws {
        try await dshWrite("/api/dsh/sessions/\(sid)/messages", method: "POST",
                           jsonBody: ["id": UUID().uuidString, "text": text,
                                      "receipts": receipts])
    }

    func dshRenameSession(sid: String, title: String) async throws {
        try await dshWrite("/api/dsh/sessions/\(sid)", method: "PATCH",
                           jsonBody: ["title": title])
    }

    func dshArchiveSession(sid: String, stop: Bool = false) async throws {
        try await dshMapped {
            var req = try twRequest("/api/dsh/sessions/\(sid)", method: "DELETE",
                                    query: stop ? [URLQueryItem(name: "stop", value: "true")] : [])
            req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Dsh")
            try await twSendVoid(req)
        }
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
        let made: Made = try await dshMapped {
            var req = try twRequest("/api/dsh/workspaces/\(workspaceId)/sessions",
                                    method: "POST")
            req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Dsh")
            return try await twSend(req)
        }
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
