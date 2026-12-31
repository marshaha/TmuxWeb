import Foundation

// Needs-you inbox (full shape) + relay tasks/results/file-reviews +
// agent calls/events. Shapes verified against tmux_web.py and
// tmuxweb/{needs_you_inbox,agent_calls,event_log}.py. All decoding
// is tolerant: synthetic inbox rows (id == 0, from a fresh native
// form) omit most fields, and Call fields appear only when set.

// MARK: - inbox

struct InboxOption: Decodable, Hashable {
    var label: String?
    var meta: String?
    /// Server stores the menu number as string, sometimes int.
    var number: String?

    enum CodingKeys: String, CodingKey { case label, meta, number }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        label = c.flexibleString(forKey: .label)
        meta = c.flexibleString(forKey: .meta)
        number = c.flexibleString(forKey: .number)
    }
}

/// One pending structured request attached to an inbox row
/// (native-form forms waiting on that pane).
struct InboxRequest: Decodable, Hashable {
    var revision: String?
    var requestId: String?
    var title: String?

    enum CodingKeys: String, CodingKey {
        case revision, title
        case requestId = "request_id"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        revision = c.flexibleString(forKey: .revision)
        requestId = c.flexibleString(forKey: .requestId)
        title = c.flexibleString(forKey: .title)
    }
}

struct InboxItem: Decodable, Identifiable, Hashable {
    /// 0 for synthetic rows the server appends for fresh forms.
    var id: Int
    var paneId: String
    var hostId: String?
    var title: String?
    var kind: String?
    var summary: String?
    var options: [InboxOption]
    var createdAt: Double?
    var readAt: Double?
    var resolvedAt: Double?
    var resolvedReason: String?
    var paneAlive: Bool?
    var requests: [InboxRequest]
    /// Synthetic rows carry revision/request_id at top level.
    var revision: String?
    var requestId: String?

    var isUnread: Bool { readAt == nil && id != 0 }
    var isResolved: Bool { resolvedAt != nil }
    /// Revision to locate the exact question when opening the pane.
    var locateRevision: String? { revision ?? requests.first?.revision }

    enum CodingKeys: String, CodingKey {
        case id, title, kind, summary, options, requests, revision
        case paneId = "pane_id"
        case hostId = "host_id"
        case createdAt = "created_at"
        case readAt = "read_at"
        case resolvedAt = "resolved_at"
        case resolvedReason = "resolved_reason"
        case paneAlive = "pane_alive"
        case requestId = "request_id"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleInt(forKey: .id) ?? 0
        paneId = c.flexibleString(forKey: .paneId) ?? ""
        hostId = c.flexibleString(forKey: .hostId)
        title = c.flexibleString(forKey: .title)
        kind = c.flexibleString(forKey: .kind)
        summary = c.flexibleString(forKey: .summary)
        options = (try? c.decode([InboxOption].self, forKey: .options)) ?? []
        createdAt = c.flexibleDouble(forKey: .createdAt)
        readAt = c.flexibleDouble(forKey: .readAt)
        resolvedAt = c.flexibleDouble(forKey: .resolvedAt)
        resolvedReason = c.flexibleString(forKey: .resolvedReason)
        paneAlive = c.flexibleBool(forKey: .paneAlive)
        requests = (try? c.decode([InboxRequest].self, forKey: .requests)) ?? []
        revision = c.flexibleString(forKey: .revision)
        requestId = c.flexibleString(forKey: .requestId)
    }
}

struct InboxPage: Decodable {
    var items: [InboxItem]
    var nextCursor: Int?
    /// Server could not attach fresh requests in time; re-read soon.
    var refreshRequests: Bool?

    enum CodingKeys: String, CodingKey {
        case items
        case nextCursor = "next_cursor"
        case refreshRequests = "refresh_requests"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = (try? c.decode([InboxItem].self, forKey: .items)) ?? []
        nextCursor = c.flexibleInt(forKey: .nextCursor)
        refreshRequests = c.flexibleBool(forKey: .refreshRequests)
    }
}

// MARK: - relay calls / tasks

/// agent_calls.Call.as_dict. List rows carry question/reply_preview
/// truncated to 280 chars; detail (full) carries reply in full.
struct RelayCall: Decodable, Identifiable, Hashable {
    var id: String
    var parent: String?
    var child: String?
    var status: String?
    var source: String?
    var created: Double?
    var finished: Double?
    var duration: Double?
    var error: String?
    var progress: String?
    var question: String?
    var reply: String?
    var replyPreview: String?
    var returnResult: Bool?
    var returnState: String?
    var relayAsk: Bool?
    var taskStage: String?
    var taskResult: String?
    var receivedAt: Double?
    /// relationships rows only.
    var peer: String?
    var relation: String?
    /// relay results stream only.
    var seq: Int?

    var isFileReview: Bool {
        source == "file_read" || source == "file_write"
    }
    var isPendingReview: Bool { isFileReview && taskStage == "review" }
    var displayReply: String? {
        if let reply, !reply.isEmpty { return reply }
        if let replyPreview, !replyPreview.isEmpty { return replyPreview }
        if let taskResult, !taskResult.isEmpty { return taskResult }
        return nil
    }

    enum CodingKeys: String, CodingKey {
        case id, parent, child, status, source, created, finished
        case duration, error, progress, question, reply, peer, relation, seq
        case replyPreview = "reply_preview"
        case returnResult = "return_result"
        case returnState = "return_state"
        case relayAsk = "relay_ask"
        case taskStage = "task_stage"
        case taskResult = "task_result"
        case receivedAt = "received_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        parent = c.flexibleString(forKey: .parent)
        child = c.flexibleString(forKey: .child)
        status = c.flexibleString(forKey: .status)
        source = c.flexibleString(forKey: .source)
        created = c.flexibleDouble(forKey: .created)
        finished = c.flexibleDouble(forKey: .finished)
        duration = c.flexibleDouble(forKey: .duration)
        error = c.flexibleString(forKey: .error)
        progress = c.flexibleString(forKey: .progress)
        question = c.flexibleString(forKey: .question)
        reply = c.flexibleString(forKey: .reply)
        replyPreview = c.flexibleString(forKey: .replyPreview)
        returnResult = c.flexibleBool(forKey: .returnResult)
        returnState = c.flexibleString(forKey: .returnState)
        relayAsk = c.flexibleBool(forKey: .relayAsk)
        taskStage = c.flexibleString(forKey: .taskStage)
        taskResult = c.flexibleString(forKey: .taskResult)
        receivedAt = c.flexibleDouble(forKey: .receivedAt)
        peer = c.flexibleString(forKey: .peer)
        relation = c.flexibleString(forKey: .relation)
        seq = c.flexibleInt(forKey: .seq)
    }
}

struct RelayTasksResponse: Decodable {
    var items: [RelayCall]

    enum CodingKeys: String, CodingKey { case items }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = (try? c.decode([RelayCall].self, forKey: .items)) ?? []
    }
}

struct RelayResultsResponse: Decodable {
    var items: [RelayCall]
    var cursor: Int

    enum CodingKeys: String, CodingKey { case items, cursor }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = (try? c.decode([RelayCall].self, forKey: .items)) ?? []
        cursor = c.flexibleInt(forKey: .cursor) ?? 0
    }
}

struct AgentCallsResponse: Decodable {
    var pane: String?
    var calls: [RelayCall]

    enum CodingKeys: String, CodingKey { case pane, calls }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pane = c.flexibleString(forKey: .pane)
        calls = (try? c.decode([RelayCall].self, forKey: .calls)) ?? []
    }
}

// MARK: - events

struct AgentEvent: Decodable, Identifiable, Hashable {
    var id: String
    var at: Double?
    var kind: String?
    var pane: String?
    var actor: String?
    var status: String?
    var error: String?
    var duration: Double?
    var summary: String?

    enum CodingKeys: String, CodingKey {
        case id, at, kind, pane, actor, status, error, duration, summary
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        at = c.flexibleDouble(forKey: .at)
        kind = c.flexibleString(forKey: .kind)
        pane = c.flexibleString(forKey: .pane)
        actor = c.flexibleString(forKey: .actor)
        status = c.flexibleString(forKey: .status)
        error = c.flexibleString(forKey: .error)
        duration = c.flexibleDouble(forKey: .duration)
        summary = c.flexibleString(forKey: .summary)
    }
}

/// Arbitrary JSON rendered as pretty text for the operation
/// log detail (request/result payloads have no fixed schema).
struct RawJSONText: Decodable, Hashable {
    var text: String

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            text = ""
        } else if let value = try? container.decode(String.self) {
            text = value
        } else if let value = try? container.decode(Double.self) {
            text = value == value.rounded()
                ? String(Int(value)) : String(value)
        } else if let value = try? container.decode(Bool.self) {
            text = value ? "true" : "false"
        } else if let value = try? container.decode([RawJSONText].self) {
            text = "[" + value.map(\.text).joined(separator: ", ") + "]"
        } else if let value = try? container.decode([String: RawJSONText].self) {
            text = value.keys.sorted()
                .map { "\($0): \(value[$0]?.text ?? "")" }
                .joined(separator: "\n")
        } else {
            text = ""
        }
    }
}

struct AgentEventDetail: Decodable {
    var request: RawJSONText?
    var result: RawJSONText?
    var error: String?

    enum CodingKeys: String, CodingKey { case request, result, error }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        request = try? c.decode(RawJSONText.self, forKey: .request)
        result = try? c.decode(RawJSONText.self, forKey: .result)
        error = c.flexibleString(forKey: .error)
    }
}

struct AgentEventsResponse: Decodable {
    var pane: String?
    var events: [AgentEvent]

    enum CodingKeys: String, CodingKey { case pane, events }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pane = c.flexibleString(forKey: .pane)
        events = (try? c.decode([AgentEvent].self, forKey: .events)) ?? []
    }
}

// MARK: - API

extension APIClient {

    // MARK: needs-you inbox

    /// One page of the inbox. Default (history == false) lists only
    /// still-open rows; `before` is the id cursor from next_cursor.
    func inboxPage(limit: Int = 20, before: Int? = nil,
                   history: Bool = false) async throws -> InboxPage {
        var query = [URLQueryItem(name: "limit", value: String(limit))]
        if let before {
            query.append(URLQueryItem(name: "before", value: String(before)))
        }
        if history {
            query.append(URLQueryItem(name: "history", value: "1"))
        }
        return try await twSend(try twRequest("/api/needs-you/inbox", query: query))
    }

    /// Drawer opened: mark everything read. Returns the still-open
    /// count (rows genuinely waiting + pending file reviews).
    @discardableResult
    func openInbox() async throws -> Int {
        struct Resp: Decodable {
            var acknowledgedCount: Int?
            var count: Int?
            enum CodingKeys: String, CodingKey {
                case count
                case acknowledgedCount = "acknowledged_count"
            }
        }
        let resp: Resp = try await twSend(
            try twRequest("/api/needs-you/inbox/open", method: "POST"))
        return resp.count ?? 0
    }

    /// Mark one row read; returns the updated row.
    @discardableResult
    func markInboxRead(id: Int) async throws -> InboxItem {
        try await twSend(try twRequest("/api/needs-you/inbox/\(id)", method: "PATCH"))
    }

    /// Dismiss an unread turn-completion (id from pane status sweep).
    func readCompletion(id: Int) async throws {
        try await twSendVoid(try twRequest(
            "/api/needs-you/completions/\(id)/read", method: "POST"))
    }

    // MARK: relay tasks / results / file reviews

    /// Pending relay work across panes (assigned/working/review),
    /// or every task touching one pane when `pane` is given.
    func relayTasks(pane: String? = nil) async throws -> [RelayCall] {
        var query: [URLQueryItem] = []
        if let pane, !pane.isEmpty {
            query.append(URLQueryItem(name: "pane", value: pane))
        }
        let resp: RelayTasksResponse = try await twSend(
            try twRequest("/api/relay/tasks", query: query))
        return resp.items
    }

    /// Report task progress as the receiving pane. stage is
    /// "working" (take over, no result) or "delivered"/"failed"
    /// (result required). Server enforces the state machine.
    @discardableResult
    func updateRelayTask(id: String, pane: String, stage: String,
                         result: String = "") async throws -> RelayCall {
        try await twSend(try twRequest(
            "/api/relay/tasks/\(Self.encodePaneId(id))", method: "POST",
            jsonBody: ["pane": pane, "stage": stage, "result": result]))
    }

    /// Delivered-result stream. No cursor: latest 50, oldest first.
    /// With `after`: rows past the cursor, for polling.
    func relayResults(after: Int? = nil) async throws -> RelayResultsResponse {
        var query: [URLQueryItem] = []
        if let after {
            query.append(URLQueryItem(name: "after", value: String(after)))
        }
        return try await twSend(try twRequest("/api/relay/results", query: query))
    }

    /// Approve/decline a file read/write request. The server demands
    /// the browser session cookie (minted via POST /api/session on
    /// the token path, or the login cookie) plus a JSON body — both
    /// hold here because twRequest shares cookie storage and the
    /// empty jsonBody sets the content type. Bearer alone gets 403.
    @discardableResult
    func decideFileReview(id: String, acknowledged: Bool) async throws -> RelayCall {
        let stage = acknowledged ? "acknowledged" : "declined"
        return try await twSend(try twRequest(
            "/api/relay/file-reviews/\(Self.encodePaneId(id))/\(stage)",
            method: "POST", jsonBody: [:]))
    }

    // MARK: agent calls / events

    func agentCalls(pane: String? = nil, limit: Int = 40,
                    relations: Bool = true) async throws -> [RelayCall] {
        var query = [URLQueryItem(name: "limit", value: String(limit))]
        if let pane, !pane.isEmpty {
            query.append(URLQueryItem(name: "pane", value: pane))
            if relations {
                query.append(URLQueryItem(name: "relations", value: "true"))
            }
        }
        let resp: AgentCallsResponse = try await twSend(
            try twRequest("/api/agents/calls", query: query))
        return resp.calls
    }

    func agentCall(id: String) async throws -> RelayCall {
        try await twSend(try twRequest(
            "/api/agents/calls/\(Self.encodePaneId(id))"))
    }

    /// Full operation-log row (request/result JSON), Web
    /// toggleEvent parity: GET /api/events/{id}.
    func agentEvent(id: String) async throws -> AgentEventDetail {
        try await twSend(try twRequest(
            "/api/events/\(Self.encodePaneId(id))"))
    }

    func agentEvents(pane: String? = nil, limit: Int = 60) async throws -> [AgentEvent] {
        var query = [URLQueryItem(name: "limit", value: String(limit))]
        if let pane, !pane.isEmpty {
            query.append(URLQueryItem(name: "pane", value: pane))
        }
        let resp: AgentEventsResponse = try await twSend(
            try twRequest("/api/events", query: query))
        return resp.events
    }
}
