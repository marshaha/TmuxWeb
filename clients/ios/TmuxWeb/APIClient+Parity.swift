import Foundation

// Parity batch (2026-12-20 audit): approvals, relay peers/grants,
// task enable-return, host agent-status, harness restart-batch.
// Shapes verified against tmux_web.py, tmuxweb/approvals.py,
// plugins/{relay,agent} and federation.py. Web frontend calls none
// of approvals / relay grants / peers (server + MCP surface only),
// so these get native management UI instead of a web port.
//
// Federation note: /api/fed/* (bot-chats, bot-workspaces,
// harness-sessions, harnesses/restart-batch, cursor-menu,
// terminal-input/key/screen) are child-node endpoints guarded by
// full_fed_grant — the owner client must NOT call them directly.
// The user-facing equivalents are the /api/hosts/{host}/… wrappers
// (bots documents/tools/share-link, harnesses + restart-batch) and
// session creation with host=, all already wired; restart-batch
// below completes the last wrapper. Fed terminal helpers are the
// server-to-server leg of the shared terminal; the iOS WS terminal
// + prompt card already cover the visible behaviour.

// MARK: - approvals

/// tmuxweb.approvals.Grant.as_dict. `action` is a JSON string
/// ({"index":2} / {"key":"enter"} / {"toggle":[0,1]}).
struct ApprovalGrant: Decodable, Identifiable, Hashable {
    var id: String
    var pane: String?
    var signature: String?
    var action: String?
    var scope: String?          // turn | always
    var turn: String?
    var label: String?
    var created: Double?
    var expires: Double?
    var uses: Int?

    var scopeText: String { scope == "always" ? "一直有效" : "本轮有效" }
    var actionText: String {
        guard let action,
              let data = action.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data)
                as? [String: Any] else { return action ?? "" }
        if let index = obj["index"] { return "选第 \(index) 项" }
        if let key = obj["key"] { return "按键 \(key)" }
        if let toggle = obj["toggle"] { return "切换 \(toggle)" }
        return action
    }

    enum CodingKeys: String, CodingKey {
        case id, pane, signature, action, scope, turn, label
        case created, expires, uses
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        pane = c.flexibleString(forKey: .pane)
        signature = c.flexibleString(forKey: .signature)
        action = c.flexibleString(forKey: .action)
        scope = c.flexibleString(forKey: .scope)
        turn = c.flexibleString(forKey: .turn)
        label = c.flexibleString(forKey: .label)
        created = c.flexibleDouble(forKey: .created)
        expires = c.flexibleDouble(forKey: .expires)
        uses = c.flexibleInt(forKey: .uses)
    }
}

private struct ApprovalsResponse: Decodable {
    var items: [ApprovalGrant]?
}

// MARK: - relay peers / grants

/// collect_pane_states row (+ dsh peers). Fields vary by host kind;
/// everything optional.
struct RelayPeer: Decodable, Identifiable, Hashable {
    var id: String
    var number: Int?
    var handle: String?
    var hostId: String?
    var hostName: String?
    var provider: String?
    var status: String?
    var title: String?
    var path: String?

    var displayHandle: String {
        if let handle, !handle.isEmpty { return handle }
        if let number { return "#\(number)" }
        return id
    }

    enum CodingKeys: String, CodingKey {
        case id, number, handle, provider, status, title, path
        case hostId = "host_id"
        case hostName = "host_name"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? UUID().uuidString
        number = c.flexibleInt(forKey: .number)
        handle = c.flexibleString(forKey: .handle)
        hostId = c.flexibleString(forKey: .hostId)
        hostName = c.flexibleString(forKey: .hostName)
        provider = c.flexibleString(forKey: .provider)
        status = c.flexibleString(forKey: .status)
        title = c.flexibleString(forKey: .title)
        path = c.flexibleString(forKey: .path)
    }
}

private struct RelayPeersResponse: Decodable { var peers: [RelayPeer]? }

/// POST /api/relay/grants 201 body. Token shown once, never stored.
struct RelayGrantIssued: Decodable {
    var id: String?
    var token: String?
    var expiresAt: Double?

    enum CodingKeys: String, CodingKey {
        case id, token
        case expiresAt = "expires_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id)
        token = c.flexibleString(forKey: .token)
        expiresAt = c.flexibleDouble(forKey: .expiresAt)
    }
}

// MARK: - agent status

/// GET /api/hosts/{id}/agent-status: transport + registry.status().
struct AgentStatus: Decodable {
    var transport: String?
    var online: Bool?
    var lastSeen: Double?
    var lastTransport: String?
    var lastTransportAt: Double?
    var version: String?
    var seqGap: Bool?

    enum CodingKeys: String, CodingKey {
        case transport
        case online = "agent_online"
        case lastSeen = "agent_last_seen"
        case lastTransport = "last_transport"
        case lastTransportAt = "last_transport_at"
        case version = "agent_version"
        case seqGap = "agent_seq_gap"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        transport = c.flexibleString(forKey: .transport)
        online = c.flexibleBool(forKey: .online)
        lastSeen = c.flexibleDouble(forKey: .lastSeen)
        lastTransport = c.flexibleString(forKey: .lastTransport)
        lastTransportAt = c.flexibleDouble(forKey: .lastTransportAt)
        version = c.flexibleString(forKey: .version)
        // seq_gap is null or {completed_through, sent_through, at}.
        seqGap = (try? c.decode([String: Double].self, forKey: .seqGap)) != nil
    }
}

// MARK: - harness restart batch

struct HarnessBatchResult: Decodable {
    var provider: String?
    var running: Bool?
    var total: Int?
    var done: Int?

    enum CodingKeys: String, CodingKey {
        case provider, running, total, done
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        provider = c.flexibleString(forKey: .provider)
        running = c.flexibleBool(forKey: .running)
        total = c.flexibleInt(forKey: .total)
        done = c.flexibleInt(forKey: .done)
    }
}

// MARK: - API

extension APIClient {

    // Approvals (pane id encoded exactly once, like transcript).
    func approvals(paneId: String) async throws -> [ApprovalGrant] {
        let r: ApprovalsResponse = try await twSend(twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/approvals"))
        return r.items ?? []
    }

    func revokeApproval(paneId: String, grantId: String) async throws {
        try await twSendVoid(twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/approvals/\(Self.encodePaneId(grantId))",
            method: "DELETE"))
    }

    /// Record one auto-answer use (server counter; normally the
    /// answering client posts this — exposed for parity/testing).
    func markApprovalUsed(paneId: String, grantId: String) async throws {
        try await twSendVoid(twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/approvals/\(Self.encodePaneId(grantId))/used",
            method: "POST", jsonBody: [:]))
    }

    // Relay peers + host relay grants. Caller/target are child
    // handles like "windows#2"; target may be a local "#12".
    func relayPeers() async throws -> [RelayPeer] {
        let r: RelayPeersResponse = try await twSend(
            twRequest("/api/relay/peers"))
        return r.peers ?? []
    }

    func issueRelayGrant(caller: String, target: String,
                         ttl: Int = 86400) async throws -> RelayGrantIssued {
        try await twSend(twRequest(
            "/api/relay/grants", method: "POST",
            jsonBody: ["caller": caller, "target": target, "ttl": ttl]))
    }

    func revokeRelayGrant(id: String) async throws {
        try await twSendVoid(twRequest(
            "/api/relay/grants/\(Self.encodePaneId(id))", method: "DELETE"))
    }

    /// POST /api/relay/tasks/{id}/enable-return?caller=<parent pane>
    /// (JSON content-type required by the server, empty body ok).
    func enableTaskReturn(id: String, caller: String) async throws -> RelayCall {
        try await twSend(twRequest(
            "/api/relay/tasks/\(Self.encodePaneId(id))/enable-return",
            method: "POST",
            query: [URLQueryItem(name: "caller", value: caller)],
            jsonBody: [:]))
    }

    func agentStatus(hostId: String) async throws -> AgentStatus {
        try await twSend(twRequest(
            "/api/hosts/\(Self.encodePaneId(hostId))/agent-status"))
    }

    /// POST /api/hosts/{host}/harnesses/restart-batch — same payload
    /// web harness-maintenance.js sends: local pane id (host prefix
    /// stripped), provider, pane_pid as string. One provider only.
    /// `fullAccess` nil = default resume (no flag change);
    /// true = YOLO, false = restart without YOLO flags
    /// (0.237 Web restartOptions). The key rides only when
    /// the owner picked a mode.
    func harnessRestartBatch(host: String,
                             panes: [(pane: String, provider: String, pid: String)],
                             fullAccess: Bool? = nil)
        async throws -> HarnessBatchResult {
        var body: [String: Any] = ["panes": panes.map {
            ["pane": $0.pane, "provider": $0.provider, "pid": $0.pid]
        }]
        if let fullAccess { body["full_access"] = fullAccess }
        return try await twSend(twRequest(
            "/api/hosts/\(Self.encodePaneId(host))/harnesses/restart-batch",
            method: "POST", jsonBody: body))
    }
}
