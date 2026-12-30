import Foundation

// Chatroom (聊天室) models + pure logic. No UIKit/SwiftUI
// imports — the merge/dedupe/mention decisions are exercised
// standalone in clients/ios/Tests/main.swift, and the models
// are tolerant Decodables like the rest of the client: the
// server adds fields freely, ids/timestamps may arrive as
// numbers or strings, and one drifted field must not take
// down the whole payload.
//
// Contract (server lands in parallel):
//   GET    /api/rooms -> {rooms:[Room]}
//   POST   /api/rooms {name,topic?,members?,project_name?}
//          -> {room,members}
//   GET    /api/rooms/{id} -> {room,members:[RoomMember]}
//   PATCH  /api/rooms/{id} {name?,topic?,settings?}
//   DELETE /api/rooms/{id}
//   POST   /api/rooms/{id}/members {target}
//   POST   /api/rooms/{id}/members/remove {target}
//   POST   /api/rooms/{id}/messages
//          {text,mentions?,reply_to?,client_msg_id?}
//          -> {message:RoomMessage}
//   GET    /api/rooms/{id}/messages?latest=1&limit=
//          ?after_seq=&limit= ?before_seq= ?seqs=1,2
//          -> {messages,last_seq,has_more,next_before}
//   POST   /api/rooms/{id}/members/role {target,role}
//   POST   /api/rooms/{id}/create-harness
//          {agent,name?,path?,host?,bot_id?,bot_name?,role?,
//           idempotency_key} -> {member,pane}
//   POST   /api/rooms/{id}/pause {paused} -> {room}
//   POST   /api/rooms/{id}/deliveries/{seq}/{member_ref}/resolve
//          {action: retry|skip}
//   POST   /api/rooms/{id}/grants {member_ref,ops}
//          -> {grant:{…,ops,state,token}}
//   GET    /api/rooms/{id}/grants -> {grants:[RoomGrant]}
//   DELETE /api/rooms/{id}/grants/{grant_id}
//
// Phase 1 members are live harness panes only (Bot chats
// included, target = pane id); external bots and muse/dsh
// chats are deferred. Waking is explicit by default: no @
// is a silent note, @member wakes it, @all (owner) wakes
// everyone. Room.agent_paused suspends waking; each message
// may carry deliveries:[{member_ref,state}].

/// One settings value, kept verbatim so a settings PATCH
/// round-trips unknown keys instead of dropping settings
/// this client does not know about. Mention-only wake is
/// server-enforced; there is no client switch for it.
enum RoomJSONValue: Decodable, Equatable, Hashable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case array([RoomJSONValue])
    case object([String: RoomJSONValue])
    case null

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let v = try? c.decode(Bool.self) { self = .bool(v) }
        else if let v = try? c.decode(Double.self) { self = .number(v) }
        else if let v = try? c.decode(String.self) { self = .string(v) }
        else if let v = try? c.decode([RoomJSONValue].self) {
            self = .array(v)
        } else if let v = try? c.decode([String: RoomJSONValue].self) {
            self = .object(v)
        } else {
            throw DecodingError.dataCorruptedError(
                in: c, debugDescription: "unsupported JSON value")
        }
    }

    /// Foundation object for JSONSerialization request bodies.
    var foundationObject: Any {
        switch self {
        case .string(let v): return v
        case .number(let v): return v
        case .bool(let v): return v
        case .array(let v): return v.map(\.foundationObject)
        case .object(let v):
            return v.mapValues(\.foundationObject)
        case .null: return NSNull()
        }
    }

    var boolValue: Bool? {
        switch self {
        case .bool(let v): return v
        case .number(let v): return v != 0
        case .string(let v):
            return ["true", "1", "yes"].contains(v.lowercased())
        default: return nil
        }
    }
}

// Tolerant field reads, local to this file (Models.swift has
// the same idea; this file must also compile standalone in
// the swiftc regression list, without Models.swift).
fileprivate extension KeyedDecodingContainer {
    func roomString(forKey key: Key) -> String? {
        if let s = try? decode(String.self, forKey: key) { return s }
        if let n = try? decode(Int.self, forKey: key) { return String(n) }
        if let d = try? decode(Double.self, forKey: key) {
            return d == d.rounded() ? String(Int(d)) : String(d)
        }
        return nil
    }

    func roomBool(forKey key: Key) -> Bool? {
        if let b = try? decode(Bool.self, forKey: key) { return b }
        if let n = try? decode(Double.self, forKey: key) {
            return n != 0
        }
        if let s = try? decode(String.self, forKey: key) {
            return ["true", "1", "yes"].contains(s.lowercased())
        }
        return nil
    }

    func roomInt(forKey key: Key) -> Int? {
        if let n = try? decode(Int.self, forKey: key) { return n }
        if let d = try? decode(Double.self, forKey: key) { return Int(d) }
        if let s = try? decode(String.self, forKey: key) { return Int(s) }
        return nil
    }
}

/// Server capabilities for the human owner: owner controls
/// (pause/grants/roles/create-harness) gate on these, never
/// on guessing owner_ref — in an agent-created room the
/// human is still the owner for those actions.
struct RoomCapabilities: Decodable, Equatable, Hashable {
    var humanOwner: Bool
    var role: String?
    var canPause: Bool
    var canIssueGrants: Bool
    var canRevokeGrants: Bool
    var canSetRoles: Bool
    var canCreateHarness: Bool
    var canInvite: Bool
    var mentionOnlyEnforced: Bool
    var grantOps: [String]
    var roles: [String]

    static let humanFallback = RoomCapabilities(
        humanOwner: true, role: nil, canPause: true,
        canIssueGrants: true, canRevokeGrants: true,
        canSetRoles: true, canCreateHarness: true,
        canInvite: true, mentionOnlyEnforced: true,
        grantOps: ["create_harness", "create_room", "invite",
                   "join", "leave", "read", "remove",
                   "resolve", "send"],
        roles: ["coordinator", "member", "observer"])

    enum CodingKeys: String, CodingKey {
        case role, roles
        case humanOwner = "human_owner"
        case canPause = "can_pause"
        case canIssueGrants = "can_issue_grants"
        case canRevokeGrants = "can_revoke_grants"
        case canSetRoles = "can_set_roles"
        case canCreateHarness = "can_create_harness"
        case canInvite = "can_invite"
        case mentionOnlyEnforced = "mention_only_enforced"
        case grantOps = "grant_ops"
    }

    init(humanOwner: Bool, role: String?, canPause: Bool,
         canIssueGrants: Bool, canRevokeGrants: Bool,
         canSetRoles: Bool, canCreateHarness: Bool,
         canInvite: Bool, mentionOnlyEnforced: Bool,
         grantOps: [String], roles: [String]) {
        self.humanOwner = humanOwner
        self.role = role
        self.canPause = canPause
        self.canIssueGrants = canIssueGrants
        self.canRevokeGrants = canRevokeGrants
        self.canSetRoles = canSetRoles
        self.canCreateHarness = canCreateHarness
        self.canInvite = canInvite
        self.mentionOnlyEnforced = mentionOnlyEnforced
        self.grantOps = grantOps
        self.roles = roles
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        humanOwner = c.roomBool(forKey: .humanOwner) ?? false
        role = c.roomString(forKey: .role)
        canPause = c.roomBool(forKey: .canPause) ?? false
        canIssueGrants = c.roomBool(forKey: .canIssueGrants) ?? false
        canRevokeGrants = c.roomBool(forKey: .canRevokeGrants) ?? false
        canSetRoles = c.roomBool(forKey: .canSetRoles) ?? false
        canCreateHarness = c.roomBool(forKey: .canCreateHarness) ?? false
        canInvite = c.roomBool(forKey: .canInvite) ?? false
        mentionOnlyEnforced =
            c.roomBool(forKey: .mentionOnlyEnforced) ?? true
        grantOps = (try? c.decode([String].self,
                                  forKey: .grantOps)) ?? []
        roles = (try? c.decode([String].self, forKey: .roles))
            ?? ["coordinator", "member", "observer"]
    }
}

struct Room: Decodable, Identifiable, Equatable, Hashable {
    var id: String
    var name: String
    var topic: String?
    var ownerRef: String?
    var projectName: String?
    var rosterVersion: Int?
    /// Epoch seconds or ISO-8601, as sent; RoomLogic.epoch
    /// normalizes for display. Kept raw so Equatable compares
    /// exactly what the server sent (no-change poll guard).
    var createdAt: String?
    var memberCount: Int?
    var lastSeq: Int?
    var lastMessageAt: String?
    /// Member waking suspended (room.agent_paused); messages
    /// still record. Nil/absent = not paused.
    var agentPaused: Bool
    var settings: [String: RoomJSONValue]
    var capabilities: RoomCapabilities?

    var displayName: String { name.isEmpty ? "聊天室" : name }
    /// Mention-only wake is server-enforced true; the
    /// settings value is kept only for round-tripping.
    var mentionOnly: Bool { true }
    var caps: RoomCapabilities {
        capabilities ?? .humanFallback
    }

    enum CodingKeys: String, CodingKey {
        case id, name, topic, settings
        case ownerRef = "owner_ref"
        case projectName = "project_name"
        case rosterVersion = "roster_version"
        case createdAt = "created_at"
        case memberCount = "member_count"
        case lastSeq = "last_seq"
        case lastMessageAt = "last_message_at"
        case agentPaused = "agent_paused"
        case capabilities
    }

    init(id: String, name: String, topic: String? = nil,
         ownerRef: String? = nil, projectName: String? = nil,
         rosterVersion: Int? = nil, createdAt: String? = nil,
         memberCount: Int? = nil, lastSeq: Int? = nil,
         lastMessageAt: String? = nil,
         agentPaused: Bool = false,
         settings: [String: RoomJSONValue] = [:],
         capabilities: RoomCapabilities? = nil) {
        self.id = id
        self.name = name
        self.topic = topic
        self.ownerRef = ownerRef
        self.projectName = projectName
        self.rosterVersion = rosterVersion
        self.createdAt = createdAt
        self.memberCount = memberCount
        self.lastSeq = lastSeq
        self.lastMessageAt = lastMessageAt
        self.agentPaused = agentPaused
        self.settings = settings
        self.capabilities = capabilities
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.roomString(forKey: .id) ?? ""
        name = c.roomString(forKey: .name) ?? ""
        topic = c.roomString(forKey: .topic)
        ownerRef = c.roomString(forKey: .ownerRef)
        projectName = c.roomString(forKey: .projectName)
        rosterVersion = c.roomInt(forKey: .rosterVersion)
        createdAt = c.roomString(forKey: .createdAt)
        memberCount = c.roomInt(forKey: .memberCount)
        lastSeq = c.roomInt(forKey: .lastSeq)
        lastMessageAt = c.roomString(forKey: .lastMessageAt)
        settings = (try? c.decode([String: RoomJSONValue].self,
                                  forKey: .settings)) ?? [:]
        agentPaused = c.roomBool(forKey: .agentPaused)
            ?? settings["agent_paused"]?.boolValue ?? false
        capabilities = try? c.decode(RoomCapabilities.self,
                                     forKey: .capabilities)
    }
}

struct RoomMember: Decodable, Identifiable, Equatable, Hashable {
    var memberRef: String
    var kind: String?          // pane | bot | harness | user | …
    var displayName: String
    var role: String?
    var state: String?         // online | busy | offline | …
    var joinedAt: String?

    var id: String { memberRef }
    var isOnline: Bool {
        guard let state else { return false }
        return ["online", "busy", "idle", "running", "active"]
            .contains(state.lowercased())
    }

    enum CodingKeys: String, CodingKey {
        case kind, role, state
        case memberRef = "member_ref"
        case displayName = "display_name"
        case joinedAt = "joined_at"
    }

    init(memberRef: String, kind: String? = nil,
         displayName: String = "", role: String? = nil,
         state: String? = nil, joinedAt: String? = nil) {
        self.memberRef = memberRef
        self.kind = kind
        self.displayName = displayName.isEmpty
            ? memberRef : displayName
        self.role = role
        self.state = state
        self.joinedAt = joinedAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        memberRef = c.roomString(forKey: .memberRef) ?? ""
        kind = c.roomString(forKey: .kind)
        let name = c.roomString(forKey: .displayName) ?? ""
        displayName = name.isEmpty ? memberRef : name
        role = c.roomString(forKey: .role)
        state = c.roomString(forKey: .state)
        joinedAt = c.roomString(forKey: .joinedAt)
    }
}

/// One member's delivery state for a message. States are
/// server-owned strings; RoomLogic classifies them and
/// unknown states read as waiting, never crash.
struct RoomDelivery: Decodable, Equatable, Hashable {
    var memberRef: String
    var state: String?

    enum CodingKeys: String, CodingKey {
        case state
        case memberRef = "member_ref"
    }

    init(memberRef: String, state: String? = nil) {
        self.memberRef = memberRef
        self.state = state
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        memberRef = c.roomString(forKey: .memberRef) ?? ""
        state = c.roomString(forKey: .state)
    }
}

/// A member grant. `token` is present only in the issue
/// response, shown once and never persisted by the client.
struct RoomGrant: Decodable, Identifiable, Equatable, Hashable {
    var id: String
    var memberRef: String?
    var token: String?
    var state: String?
    var ops: [String]
    var active: Bool
    var createdAt: String?

    var isRevoked: Bool { state == "revoked" || !active }

    enum CodingKeys: String, CodingKey {
        case id, token, state, ops, active
        case grantId = "grant_id"
        case memberRef = "member_ref"
        case createdAt = "created_at"
    }

    init(id: String, memberRef: String? = nil,
         token: String? = nil, state: String? = nil,
         ops: [String] = [], active: Bool = true,
         createdAt: String? = nil) {
        self.id = id
        self.memberRef = memberRef
        self.token = token
        self.state = state
        self.ops = ops
        self.active = active
        self.createdAt = createdAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.roomString(forKey: .id)
            ?? c.roomString(forKey: .grantId) ?? ""
        memberRef = c.roomString(forKey: .memberRef)
        token = c.roomString(forKey: .token)
        state = c.roomString(forKey: .state)
        ops = (try? c.decode([String].self, forKey: .ops)) ?? []
        active = c.roomBool(forKey: .active) ?? (state != "revoked")
        createdAt = c.roomString(forKey: .createdAt)
    }
}

struct RoomMessage: Decodable, Identifiable, Equatable, Hashable {
    var seq: Int
    var roomId: String?
    var senderRef: String?
    var senderName: String?
    var kind: String?          // user | agent | system | …
    var body: String
    var mentions: [String]
    var replyTo: Int?
    var hop: Int?
    var createdAt: String?
    var clientMsgId: String?
    var deliveries: [RoomDelivery]

    var id: Int { seq }
    var isSystem: Bool { kind?.lowercased() == "system" }
    var displaySender: String {
        if let senderName, !senderName.isEmpty { return senderName }
        if let senderRef, !senderRef.isEmpty { return senderRef }
        return isSystem ? "系统" : "成员"
    }

    enum CodingKeys: String, CodingKey {
        case seq, kind, body, mentions, hop
        case roomId = "room_id"
        case senderRef = "sender_ref"
        case senderName = "sender_name"
        case replyTo = "reply_to"
        case createdAt = "created_at"
        case clientMsgId = "client_msg_id"
        case deliveries
    }

    init(seq: Int, roomId: String? = nil,
         senderRef: String? = nil, senderName: String? = nil,
         kind: String? = nil, body: String = "",
         mentions: [String] = [], replyTo: Int? = nil,
         hop: Int? = nil, createdAt: String? = nil,
         clientMsgId: String? = nil,
         deliveries: [RoomDelivery] = []) {
        self.seq = seq
        self.roomId = roomId
        self.senderRef = senderRef
        self.senderName = senderName
        self.kind = kind
        self.body = body
        self.mentions = mentions
        self.replyTo = replyTo
        self.hop = hop
        self.createdAt = createdAt
        self.clientMsgId = clientMsgId
        self.deliveries = deliveries
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        seq = c.roomInt(forKey: .seq) ?? 0
        roomId = c.roomString(forKey: .roomId)
        senderRef = c.roomString(forKey: .senderRef)
        senderName = c.roomString(forKey: .senderName)
        kind = c.roomString(forKey: .kind)
        body = c.roomString(forKey: .body) ?? ""
        mentions = (try? c.decode([String].self,
                                  forKey: .mentions)) ?? []
        replyTo = c.roomInt(forKey: .replyTo)
        hop = c.roomInt(forKey: .hop)
        createdAt = c.roomString(forKey: .createdAt)
        clientMsgId = c.roomString(forKey: .clientMsgId)
        deliveries = (try? c.decode([RoomDelivery].self,
                                     forKey: .deliveries)) ?? []
    }
}

enum RoomLogic {
    /// Rendered-row budget for one open room. The poll only
    /// ever appends after `lastSeq`, so without a cap a busy
    /// room grows the row list (and every body pass) without
    /// bound; the tail is what a group chat reads anyway.
    static let messageRowCap = 500

    /// Merge an incremental page into the rendered list:
    /// dedupe by seq (a re-polled overlap or the POST echo
    /// arriving again via after_seq must not double-render),
    /// incoming wins for a known seq (server edits/state),
    /// result sorted by seq ascending, tail-capped.
    /// Returns nil when nothing changed, so the caller can
    /// skip the @State write entirely (no re-render on an
    /// idle poll — performance first).
    static func mergeMessages(
        current: [RoomMessage],
        incoming: [RoomMessage],
        cap: Int = messageRowCap
    ) -> [RoomMessage]? {
        if incoming.isEmpty { return nil }
        var bySeq: [Int: RoomMessage] = [:]
        bySeq.reserveCapacity(current.count + incoming.count)
        for message in current { bySeq[message.seq] = message }
        var changed = false
        for message in incoming {
            if bySeq[message.seq] != message {
                bySeq[message.seq] = message
                changed = true
            }
        }
        guard changed else { return nil }
        var merged = bySeq.values.sorted { $0.seq < $1.seq }
        if cap > 0, merged.count > cap {
            merged = Array(merged.suffix(cap))
        }
        return merged == current ? nil : merged
    }

    /// Highest seq rendered (display/diagnostics only; the
    /// read cursor is advanceCursor, never this).
    static func lastSeq(of messages: [RoomMessage]) -> Int {
        messages.map(\.seq).max() ?? 0
    }

    /// Advance the contiguous read cursor: it only moves
    /// across seqs actually present, so a POST response or
    /// a delivery-refresh row can never jump it over a gap
    /// (concurrent senders fill in via the tail poll).
    static func advanceCursor(
        _ cursor: Int, messages: [RoomMessage]
    ) -> Int {
        let known = Set(messages.map(\.seq))
        var next = cursor
        while known.contains(next + 1) { next += 1 }
        return next
    }

    /// Seqs whose deliveries are still unsettled (waiting/
    /// uncertain/failed): refreshed by seqs, independently
    /// of the read cursor. Submitted is terminal here.
    static func unsettledSeqs(
        _ messages: [RoomMessage]
    ) -> [Int] {
        messages.filter { message in
            message.deliveries.contains {
                [.waiting, .uncertain, .failed]
                    .contains(deliveryKind($0.state))
            }
        }.map(\.seq).sorted()
    }

    /// Member refs @-mentioned in `text`, exact tokens
    /// only: "@%40" must not wake "%4". A hit needs a
    /// non-token char before '@' (or start) and a
    /// non-continuation char after the full token (or
    /// end); the longest token at a position wins and hits
    /// never overlap. Roster order, deduped, "all" first.
    static func mentions(in text: String,
                         members: [RoomMember]) -> [String] {
        guard text.contains("@") else { return [] }
        var candidates: [(token: String, ref: String)] =
            [(token: "all", ref: "all")]
        for member in members {
            if !member.displayName.isEmpty {
                candidates.append((token: member.displayName,
                                   ref: member.memberRef))
            }
            if !member.memberRef.isEmpty {
                candidates.append((token: member.memberRef,
                                   ref: member.memberRef))
            }
        }
        candidates.sort { $0.token.count > $1.token.count }
        func isContinuation(_ ch: Character) -> Bool {
            ch.isLetter || ch.isNumber
                || ch == "_" || ch == "%" || ch == "#"
                || ch == "-"
        }
        var found: [String] = []
        var index = text.startIndex
        while index < text.endIndex {
            guard text[index] == "@" else {
                index = text.index(after: index)
                continue
            }
            let beforeOK = index == text.startIndex || {
                let before = text[text.index(before: index)]
                return !before.isLetter && !before.isNumber
                    && before != "_" && before != "@"
                    && before != "%" && before != "#"
                    && before != "-"
            }()
            var consumed = false
            if beforeOK {
                let rest = text[text.index(after: index)...]
                for candidate in candidates
                where rest.hasPrefix(candidate.token) {
                    let afterIndex = rest.index(
                        rest.startIndex,
                        offsetBy: candidate.token.count)
                    if afterIndex < rest.endIndex,
                       isContinuation(rest[afterIndex]) {
                        continue
                    }
                    if !found.contains(candidate.ref) {
                        found.append(candidate.ref)
                    }
                    index = text.index(
                        index, offsetBy: candidate.token.count + 1)
                    consumed = true
                    break
                }
            }
            if !consumed {
                index = text.index(after: index)
            }
        }
        let orderedRefs = members.map(\.memberRef)
            .filter(found.contains)
        return found.contains("all")
            ? ["all"] + orderedRefs : orderedRefs
    }

    /// POST /members {target} spelling this client sends:
    /// Phase 1 members are live harness panes (Bot chats
    /// included), so the target is always the pane id
    /// (%N / host~%N / #N as the server spells it) — never a
    /// synthesized bot:<host>/<id>. Removal echoes the
    /// server's own member_ref verbatim.
    static func paneTarget(paneId: String) -> String { paneId }

    /// Owner controls come from server capabilities, never
    /// from guessing owner_ref: in an agent-created room
    /// the human is still the owner for pause/grants/
    /// roles. The fallback only covers older payloads.
    static func humanIsOwner(room: Room,
                             members: [RoomMember]) -> Bool {
        room.caps.humanOwner
    }

    enum DeliveryKind {
        case submitted, delivered, waiting, failed,
             uncertain, skipped
    }

    static func deliveryKind(_ state: String?) -> DeliveryKind {
        switch (state ?? "").lowercased() {
        case "submitted":
            // Pasted and submitted to the harness; not an
            // acknowledgement, never renders as waiting.
            return .submitted
        case "delivered", "done", "sent", "acked", "ok",
             "success":
            return .delivered
        case "failed", "error":
            return .failed
        case "uncertain", "unknown":
            return .uncertain
        case "skipped", "skip":
            return .skipped
        default:
            return .waiting
        }
    }

    /// Aggregate label for a message row: 已投递 x/y plus
    /// nonzero 等待/不确定/失败/已跳过 counts. Nil when the
    /// message carries no deliveries (notes, old servers).
    static func deliveryLabel(
        _ deliveries: [RoomDelivery]
    ) -> String? {
        guard !deliveries.isEmpty else { return nil }
        var counts: [DeliveryKind: Int] = [:]
        for delivery in deliveries {
            counts[deliveryKind(delivery.state), default: 0] += 1
        }
        var parts: [String] = []
        if let n = counts[.submitted], n > 0 {
            parts.append("已提交 \(n)/\(deliveries.count)")
        }
        if (counts[.delivered] ?? 0) > 0
            || (counts[.submitted] ?? 0) == 0 {
            parts.append(
                "已投递 \(counts[.delivered] ?? 0)/\(deliveries.count)")
        }
        if let n = counts[.waiting], n > 0 {
            parts.append("等待 \(n)")
        }
        if let n = counts[.uncertain], n > 0 {
            parts.append("不确定 \(n)")
        }
        if let n = counts[.failed], n > 0 {
            parts.append("失败 \(n)")
        }
        if let n = counts[.skipped], n > 0 {
            parts.append("已跳过 \(n)")
        }
        return parts.joined(separator: " · ")
    }

    /// Normalize a contract timestamp (epoch seconds as a
    /// number/string, or ISO-8601) to epoch seconds.
    static func epoch(_ raw: String?) -> Double? {
        guard let raw, !raw.isEmpty else { return nil }
        if let value = Double(raw) {
            // Milliseconds since epoch would read as year
            // 50000+; fold them back to seconds.
            return value > 10_000_000_000 ? value / 1000 : value
        }
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime,
                             .withFractionalSeconds]
        if let date = iso.date(from: raw) {
            return date.timeIntervalSince1970
        }
        iso.formatOptions = [.withInternetDateTime]
        return iso.date(from: raw)?.timeIntervalSince1970
    }

    /// Sidebar meta label: 刚刚 / N 分钟 / N 小时 / N 天
    /// (same wording as the recents rows). Nil hides it.
    static func relativeLabel(_ raw: String?,
                              now: Double) -> String? {
        guard let stamp = epoch(raw), stamp > 0 else { return nil }
        let seconds = Int(max(0, now - stamp).rounded())
        if seconds < 60 { return "刚刚" }
        if seconds < 3600 { return "\(seconds / 60) 分钟" }
        if seconds < 86400 { return "\(seconds / 3600) 小时" }
        return "\(seconds / 86400) 天"
    }
}
