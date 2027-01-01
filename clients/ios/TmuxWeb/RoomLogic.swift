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
//   POST   /api/rooms/{id}/members
//          {target,expected_bot_id?,full_access?,child_once?,
//           role_prompt?} -> {member,dedicated_chat?,setup?,
//           setup_error?} (Bot target = profile; server makes
//           the room-dedicated Chat, never wakes a private chat)
//   POST   /api/rooms/{id}/members/brief
//          {member_ref,prompt,client_msg_id,authorize}
//          -> {message} (setup turn + roster, 0.235)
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
//           full_access?,child_once?,role_prompt?,
//           idempotency_key} -> {member,pane,dedicated_chat?,
//           setup?,setup_error?}
//   POST   /api/rooms/{id}/pause {paused} -> {room}
//   POST   /api/rooms/{id}/deliveries/{seq}/{member_ref}/resolve
//          {action: retry|skip}
//   POST   /api/rooms/{id}/grants {member_ref,ops}
//          -> {grant:{…,ops,state,managed}}
//   GET    /api/rooms/{id}/grants -> {grants:[RoomGrant]}
//   DELETE /api/rooms/{id}/grants/{grant_id}
//
// Managed access is server-bound: a grant credential is
// never decoded, stored, logged, or shown by this client.
// Legacy/manual grants are listed only so the owner can
// replace or revoke them.
//
// Members are live harness panes; a Bot pane identifies the
// profile only — joining allocates the room-dedicated Chat
// (0.236). External bots and muse/dsh chats are deferred. Waking is explicit by default: no @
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
        if let d = try? decode(Double.self, forKey: key), d.isFinite {
            // Int(Double) traps outside Int's range; a
            // drifted/huge numeric id must degrade to its
            // decimal spelling, never crash the room list.
            if d == d.rounded(),
               d >= Double(Int.min), d < Double(Int.max) {
                return String(Int(d))
            }
            return String(d)
        }
        return nil
    }

    func roomBool(forKey key: Key) -> Bool? {
        if let b = try? decode(Bool.self, forKey: key) { return b }
        if let n = try? decode(Double.self, forKey: key), n.isFinite {
            return n != 0
        }
        if let s = try? decode(String.self, forKey: key) {
            return ["true", "1", "yes"].contains(
                s.trimmingCharacters(in: .whitespacesAndNewlines)
                    .lowercased())
        }
        return nil
    }

    func roomInt(forKey key: Key) -> Int? {
        if let n = try? decode(Int.self, forKey: key) { return n }
        if let d = try? decode(Double.self, forKey: key) {
            return Self.roomInt(from: d)
        }
        if let s = try? decode(String.self, forKey: key) {
            if let n = Int(s) { return n }
            if let d = Double(s) { return Self.roomInt(from: d) }
        }
        return nil
    }

    func roomInt64(forKey key: Key) -> Int64? {
        if let n = try? decode(Int64.self, forKey: key) { return n }
        if let d = try? decode(Double.self, forKey: key) {
            return Self.roomInt64(from: d)
        }
        if let s = try? decode(String.self, forKey: key) {
            if let n = Int64(s) { return n }
            if let d = Double(s) { return Self.roomInt64(from: d) }
        }
        return nil
    }

    func roomDouble(forKey key: Key) -> Double? {
        if let d = try? decode(Double.self, forKey: key) {
            return d.isFinite ? d : nil
        }
        if let s = try? decode(String.self, forKey: key),
           let d = Double(s), d.isFinite {
            return d
        }
        return nil
    }

    private static func roomInt(from value: Double) -> Int? {
        guard value.isFinite,
              value >= Double(Int.min),
              value < Double(Int.max) else { return nil }
        return Int(value)
    }

    private static func roomInt64(from value: Double) -> Int64? {
        guard value.isFinite,
              value >= Double(Int64.min),
              value < Double(Int64.max) else { return nil }
        return Int64(value)
    }
}

fileprivate func roomNonEmpty(_ value: String?) -> String? {
    guard let value else { return nil }
    let trimmed = value.trimmingCharacters(
        in: .whitespacesAndNewlines)
    return trimmed.isEmpty ? nil : trimmed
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
    /// Working directory bound to the room, when the
    /// server exposes one (directory picker / harness
    /// creation default). Nil on older payloads.
    var directory: String?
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
        case id, name, topic, settings, directory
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
         directory: String? = nil,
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
        self.directory = roomNonEmpty(directory)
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
        directory = roomNonEmpty(c.roomString(forKey: .directory))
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
    var role: String?          // owner | coordinator | member | observer
    var state: String?         // joined | invited | online | busy | …
    var joinedAt: String?
    /// Harness/provider identity (codex, kimi-code, …),
    /// when the server knows it. Display via
    /// RoomLogic.harnessName, never raw in member meta.
    var provider: String?
    /// Avatar preset id (RoomLogic.avatarPresets); nil or
    /// empty means reset to the initial-letter fallback.
    var avatar: String?
    /// Server says this member already holds a read grant.
    /// Nil on older payloads (unknown, not "no grant").
    var hasReadGrant: Bool?
    /// Explicit observer flag when sent; role == "observer"
    /// means the same thing (see isObserver).
    var observer: Bool?
    /// Bot profile identity (0.236 owner detail): botHost +
    /// botId name the profile, dedicatedChat says this
    /// member's chat is the room-dedicated one (false with a
    /// botId = legacy/private-chat binding, 旧会话). Nil on
    /// non-Bot members and older payloads.
    var botHost: String?
    var botId: String?
    var dedicatedChat: Bool?
    /// Last roster seq the member has seen / read cursor,
    /// retained so polls compare the full server state.
    var lastReadSeq: Int?
    var rosterSeen: Int?
    var muted: Bool?

    var id: String { memberRef }
    var isOnline: Bool {
        guard let state else { return false }
        // "joined" is the Web roster state for a member who
        // accepted; it earns the same green dot as the
        // older online/busy spellings. "invited" does not.
        return ["joined", "online", "busy", "idle", "running",
                "active"].contains(state.lowercased())
    }
    var isObserver: Bool {
        observer == true || role?.lowercased() == "observer"
    }
    var isInvited: Bool { state?.lowercased() == "invited" }
    /// Departed members (0.231.5): the server roster only
    /// carries joined/invited now, and history stays. A
    /// left/removed row from an older payload must vanish
    /// from the roster and mention list alike, and the pane
    /// becomes addable again.
    var isDeparted: Bool {
        ["left", "removed"].contains(state?.lowercased() ?? "")
    }
    var isOwnerOrCoordinator: Bool {
        ["owner", "coordinator"].contains(role?.lowercased() ?? "")
    }

    enum CodingKeys: String, CodingKey {
        case kind, role, state, provider, avatar, observer
        case memberRef = "member_ref"
        case displayName = "display_name"
        case joinedAt = "joined_at"
        case hasReadGrant = "has_read_grant"
        case botHost = "bot_host"
        case botId = "bot_id"
        case dedicatedChat = "dedicated_chat"
        case lastReadSeq = "last_read_seq"
        case rosterSeen = "roster_seen"
        case muted
    }

    init(memberRef: String, kind: String? = nil,
         displayName: String = "", role: String? = nil,
         state: String? = nil, joinedAt: String? = nil,
         provider: String? = nil, avatar: String? = nil,
         hasReadGrant: Bool? = nil, observer: Bool? = nil,
         botHost: String? = nil, botId: String? = nil,
         dedicatedChat: Bool? = nil,
         lastReadSeq: Int? = nil, rosterSeen: Int? = nil,
         muted: Bool? = nil) {
        self.memberRef = memberRef
        self.kind = kind
        self.displayName = displayName.isEmpty
            ? memberRef : displayName
        self.role = role
        self.state = state
        self.joinedAt = joinedAt
        self.provider = roomNonEmpty(provider)
        self.avatar = roomNonEmpty(avatar)
        self.hasReadGrant = hasReadGrant
        self.observer = observer
        self.botHost = roomNonEmpty(botHost)
        self.botId = roomNonEmpty(botId)
        self.dedicatedChat = dedicatedChat
        self.lastReadSeq = lastReadSeq
        self.rosterSeen = rosterSeen
        self.muted = muted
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
        provider = roomNonEmpty(c.roomString(forKey: .provider))
        avatar = roomNonEmpty(c.roomString(forKey: .avatar))
        hasReadGrant = c.roomBool(forKey: .hasReadGrant)
        observer = c.roomBool(forKey: .observer)
        botHost = roomNonEmpty(c.roomString(forKey: .botHost))
        botId = roomNonEmpty(c.roomString(forKey: .botId))
        dedicatedChat = c.roomBool(forKey: .dedicatedChat)
        lastReadSeq = c.roomInt(forKey: .lastReadSeq)
        rosterSeen = c.roomInt(forKey: .rosterSeen)
        muted = c.roomBool(forKey: .muted)
    }
}

/// One member's delivery state for a message. States are
/// server-owned strings; RoomLogic classifies them and
/// unknown states read as waiting, never crash. Timestamps
/// are epoch seconds (number or string on the wire);
/// startedAt is the member's explicit acceptance receipt
/// and only counts when finite and > 0.
struct RoomDelivery: Decodable, Equatable, Hashable {
    var memberRef: String
    var state: String?
    var error: String?
    var attempts: Int?
    /// 0.233: a pending row blocked behind an earlier
    /// uncertain delivery to the same member names that
    /// seq; the owner expands it and retry/skips the old
    /// row in place. Nil/absent = not blocked.
    var blockedBySeq: Int?
    /// Direct-delivery mode ("direct" | "setup", 0.234/235):
    /// retained for state comparison; no client entry point.
    var mode: String?
    var nextAt: Double?
    var updatedAt: Double?
    var startedAt: Double?

    /// Explicit acceptance (已接单): a missing, zero,
    /// negative, or non-finite started_at is no receipt.
    var hasStarted: Bool {
        guard let startedAt else { return false }
        return startedAt.isFinite && startedAt > 0
    }

    enum CodingKeys: String, CodingKey {
        case state, error, attempts, mode
        case blockedBySeq = "blocked_by_seq"
        case memberRef = "member_ref"
        case nextAt = "next_at"
        case updatedAt = "updated_at"
        case startedAt = "started_at"
    }

    init(memberRef: String, state: String? = nil,
         error: String? = nil, attempts: Int? = nil,
         blockedBySeq: Int? = nil, mode: String? = nil,
         nextAt: Double? = nil, updatedAt: Double? = nil,
         startedAt: Double? = nil) {
        self.memberRef = memberRef
        self.state = state
        self.error = error
        self.attempts = attempts
        self.blockedBySeq = blockedBySeq.flatMap {
            $0 > 0 ? $0 : nil
        }
        self.mode = roomNonEmpty(mode)
        self.nextAt = nextAt.flatMap { $0.isFinite ? $0 : nil }
        self.updatedAt = updatedAt.flatMap { $0.isFinite ? $0 : nil }
        self.startedAt = startedAt.flatMap { $0.isFinite ? $0 : nil }
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        memberRef = c.roomString(forKey: .memberRef) ?? ""
        state = c.roomString(forKey: .state)
        error = c.roomString(forKey: .error)
        attempts = c.roomInt(forKey: .attempts)
        let blocked = c.roomInt(forKey: .blockedBySeq)
        blockedBySeq = blocked.flatMap { $0 > 0 ? $0 : nil }
        mode = roomNonEmpty(c.roomString(forKey: .mode))
        nextAt = c.roomDouble(forKey: .nextAt)
        updatedAt = c.roomDouble(forKey: .updatedAt)
        startedAt = c.roomDouble(forKey: .startedAt)
    }
}

/// A member grant. Managed grants are bound server-side to
/// the member's harness: there is deliberately no token
/// field here, so a credential can never enter UI state,
/// storage, or logs through this model — a token key in a
/// legacy payload is ignored by the decoder. Manual
/// (legacy) grants are listed only, for replace/revoke.
struct RoomGrant: Decodable, Identifiable, Equatable, Hashable {
    var id: String
    var memberRef: String?
    var state: String?
    var ops: [String]
    var active: Bool
    var managed: Bool
    var createdAt: String?

    var isRevoked: Bool {
        state?.lowercased() == "revoked" || !active
    }
    var isActive: Bool { !isRevoked }

    enum CodingKeys: String, CodingKey {
        case id, state, ops, active, managed
        case grantId = "grant_id"
        case memberRef = "member_ref"
        case createdAt = "created_at"
    }

    init(id: String, memberRef: String? = nil,
         state: String? = nil, ops: [String] = [],
         active: Bool = true, managed: Bool = false,
         createdAt: String? = nil) {
        self.id = id
        self.memberRef = memberRef
        self.state = state
        self.ops = ops
        self.active = active
        self.managed = managed
        self.createdAt = createdAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // grant_id is the server's canonical spelling; id
        // is the fallback some payloads use.
        id = c.roomString(forKey: .grantId)
            ?? c.roomString(forKey: .id) ?? ""
        memberRef = c.roomString(forKey: .memberRef)
        state = c.roomString(forKey: .state)
        ops = (try? c.decode([String].self, forKey: .ops)) ?? []
        active = c.roomBool(forKey: .active)
            ?? (state?.lowercased() != "revoked")
        managed = c.roomBool(forKey: .managed) ?? false
        createdAt = c.roomString(forKey: .createdAt)
    }
}

/// One file attached to a room message. Size is bytes;
/// sha256 is the server's content digest when present.
struct RoomAttachment: Decodable, Identifiable, Equatable, Hashable {
    var id: String
    var name: String
    var size: Int64?
    var sha256: String?

    enum CodingKeys: String, CodingKey {
        case id, name, size, sha256
        case sha256Snake = "sha_256"
    }

    init(id: String, name: String = "", size: Int64? = nil,
         sha256: String? = nil) {
        self.id = id
        self.name = name
        self.size = size
        self.sha256 = roomNonEmpty(sha256)
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.roomString(forKey: .id) ?? ""
        name = c.roomString(forKey: .name) ?? ""
        size = c.roomInt64(forKey: .size)
        sha256 = roomNonEmpty(c.roomString(forKey: .sha256)
                              ?? c.roomString(forKey: .sha256Snake))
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
    var attachments: [RoomAttachment]
    /// Whether this message was sent as a wake (mentions
    /// present) when the server says so; nil = unknown.
    var wake: Bool?
    /// Owner role-setup turn (0.235): a system message whose
    /// deliveries still render (blocked/uncertain included).
    var setup: Bool?
    /// Silent note spelling of wake == false, retained.
    var note: Bool?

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
        case deliveries, attachments, wake, setup, note
    }

    init(seq: Int, roomId: String? = nil,
         senderRef: String? = nil, senderName: String? = nil,
         kind: String? = nil, body: String = "",
         mentions: [String] = [], replyTo: Int? = nil,
         hop: Int? = nil, createdAt: String? = nil,
         clientMsgId: String? = nil,
         deliveries: [RoomDelivery] = [],
         attachments: [RoomAttachment] = [],
         wake: Bool? = nil, setup: Bool? = nil,
         note: Bool? = nil) {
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
        self.attachments = attachments
        self.wake = wake
        self.setup = setup
        self.note = note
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
        attachments = (try? c.decode([RoomAttachment].self,
                                      forKey: .attachments)) ?? []
        wake = c.roomBool(forKey: .wake)
        setup = c.roomBool(forKey: .setup)
        note = c.roomBool(forKey: .note)
    }
}

enum RoomLogic {
    /// Rendered-row budget for one open room. The poll only
    /// ever appends after `lastSeq`, so without a cap a busy
    /// room grows the row list (and every body pass) without
    /// bound; the tail is what a group chat reads anyway.
    static let messageRowCap = 500

    // MARK: - Managed access / grant ops (Web parity)

    /// Owner-facing access state for one member. Managed
    /// (server-bound) access wins over any legacy manual
    /// grant; a manual-only member can be upgraded by
    /// replacing the grant; no active grant needs issuing.
    enum AccessState: Equatable {
        case managed, manual, none
    }

    /// Ops every member grant starts from, in Web order.
    /// Observers never get send.
    static func basicOps(for member: RoomMember) -> [String] {
        var ops = ["read", "join", "leave"]
        if !member.isObserver { ops.append("send") }
        return ops
    }

    /// Active (not revoked) grants bound to one member.
    static func activeGrants(_ grants: [RoomGrant],
                             memberRef: String) -> [RoomGrant] {
        guard !memberRef.isEmpty else { return [] }
        return grants.filter {
            $0.memberRef == memberRef && $0.isActive
        }
    }

    static func accessState(grants: [RoomGrant],
                            memberRef: String) -> AccessState {
        let active = activeGrants(grants, memberRef: memberRef)
        if active.contains(where: \.managed) { return .managed }
        return active.isEmpty ? .none : .manual
    }

    /// Button label for the access state (busy/disabled is
    /// the view's concern).
    static func accessLabel(_ state: AccessState) -> String {
        switch state {
        case .managed: return "已授权"
        case .manual: return "替换授权"
        case .none: return "授权"
        }
    }

    static func accessLabel(grants: [RoomGrant],
                            memberRef: String) -> String {
        accessLabel(accessState(grants: grants,
                                memberRef: memberRef))
    }

    /// Ops the advanced sheet may offer this member, in
    /// server-capabilities order: privileged ops
    /// (invite/remove/resolve/create_harness) only for
    /// owner/coordinator, no send for observers, no
    /// create_room while still invited.
    static func grantOpsChoices(capsOps: [String],
                                member: RoomMember) -> [String] {
        let privileged: Set<String> = ["invite", "remove",
                                       "resolve", "create_harness"]
        var seen: Set<String> = []
        return capsOps.filter { op in
            guard seen.insert(op).inserted else { return false }
            if privileged.contains(op),
               !member.isOwnerOrCoordinator { return false }
            if op == "send", member.isObserver { return false }
            if op == "create_room", member.isInvited { return false }
            return true
        }
    }

    /// Advanced-sheet defaults, Web-exact: the union of the
    /// member's active grants' ops when any exist, else
    /// basicOps only (no privileged ops are added for
    /// owner/coordinator). Ops the member is no longer
    /// eligible for (send as observer, privileged after a
    /// role downgrade, create_room while invited) drop out
    /// of the union so a stale grant cannot re-issue them.
    static func defaultGrantOps(active: [RoomGrant],
                                member: RoomMember) -> [String] {
        let live = active.filter(\.isActive)
        guard !live.isEmpty else { return basicOps(for: member) }
        let eligible = Set(grantOpsChoices(
            capsOps: live.flatMap(\.ops), member: member))
        var seen: Set<String> = []
        return live.flatMap(\.ops).filter {
            eligible.contains($0) && seen.insert($0).inserted
        }
    }

    /// Ops shown checked and disabled in the advanced
    /// sheet: read always, join while invited.
    static func lockedGrantOps(for member: RoomMember) -> [String] {
        member.isInvited ? ["read", "join"] : ["read"]
    }

    /// Display name for a harness/provider id. Unknown ids
    /// fall back to the raw spelling; empty is 未知工具.
    static func harnessName(provider: String?) -> String {
        let raw = roomNonEmpty(provider) ?? ""
        switch raw.lowercased() {
        case "": return "未知工具"
        case "codex": return "Codex"
        case "kimi", "kimi-code": return "Kimi"
        case "claude", "claude-code": return "Claude Code"
        case "hermes": return "Hermes"
        case "agy", "antigravity": return "Antigravity"
        default: return raw
        }
    }

    /// One-line member meta: harness · role · state, with
    /// unknown parts omitted. Nil when nothing is known.
    static func memberMeta(_ member: RoomMember) -> String? {
        var parts: [String] = []
        if member.provider != nil {
            parts.append(harnessName(provider: member.provider))
        }
        if let role = roomNonEmpty(member.role) { parts.append(role) }
        if let state = roomNonEmpty(member.state) {
            parts.append(state)
        }
        if member.dedicatedChat == true {
            parts.append("房间专属")
        } else if member.botId != nil {
            parts.append("旧会话")
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    // MARK: - Avatars

    struct AvatarPreset: Identifiable, Equatable, Hashable {
        var id: String
        var emoji: String
    }

    /// Preset avatars in Web order.
    static let avatarPresets: [AvatarPreset] = [
        AvatarPreset(id: "fox", emoji: "🦊"),
        AvatarPreset(id: "owl", emoji: "🦉"),
        AvatarPreset(id: "panda", emoji: "🐼"),
        AvatarPreset(id: "orca", emoji: "🐳"),
        AvatarPreset(id: "cat", emoji: "🐱"),
        AvatarPreset(id: "dog", emoji: "🐶"),
        AvatarPreset(id: "frog", emoji: "🐸"),
        AvatarPreset(id: "bee", emoji: "🐝"),
        AvatarPreset(id: "octopus", emoji: "🐙"),
        AvatarPreset(id: "lion", emoji: "🦁"),
        AvatarPreset(id: "robot", emoji: "🤖"),
        AvatarPreset(id: "alien", emoji: "👽"),
        AvatarPreset(id: "rocket", emoji: "🚀"),
        AvatarPreset(id: "moon", emoji: "🌙"),
        AvatarPreset(id: "sun", emoji: "☀️"),
        AvatarPreset(id: "tree", emoji: "🌲"),
    ]

    /// Emoji for a preset id, nil for empty/unknown (reset).
    static func avatarEmoji(for id: String?) -> String? {
        guard let id = roomNonEmpty(id)?.lowercased() else {
            return nil
        }
        return avatarPresets.first { $0.id == id }?.emoji
    }

    /// Avatar glyph for a member: preset emoji when set,
    /// else the first character of the fallback name
    /// (reset/empty avatar included), else "?".
    static func avatarIcon(_ id: String?,
                           fallbackName: String) -> String {
        if let emoji = avatarEmoji(for: id) { return emoji }
        let name = fallbackName.trimmingCharacters(
            in: .whitespacesAndNewlines)
        return name.first.map(String.init) ?? "?"
    }

    // MARK: - Attachment uploads

    /// Upload limits, Web-exact.
    static let maxUploadFiles = 8
    static let maxUploadBytes: Int64 = 32 * 1024 * 1024
    static let uploadChunkBytes: Int64 = 4 * 1024 * 1024

    /// Upload tokens are 24–32 lowercase hex characters.
    static func isValidUploadToken(_ token: String) -> Bool {
        (24...32).contains(token.count) && token.allSatisfy {
            ("0"..."9").contains($0) || ("a"..."f").contains($0)
        }
    }

    /// Fresh 24-hex upload token.
    static func newUploadToken() -> String {
        (0..<3).map { _ in
            String(format: "%08x",
                   UInt32.random(in: UInt32.min...UInt32.max))
        }.joined()
    }

    // MARK: - Account scope (#413 review item 2)

    /// Canonical server spelling for scope keys: scheme and
    /// host lowercased, default port dropped, trailing path
    /// slashes trimmed, credentials/query/fragment ignored.
    /// The same server spelled two ways is one scope; a
    /// different host/port/path is another.
    static func canonicalServer(_ url: URL) -> String {
        guard let comps = URLComponents(
                url: url, resolvingAgainstBaseURL: false),
              let host = comps.host, !host.isEmpty else {
            var raw = url.absoluteString
            while raw.count > 1, raw.hasSuffix("/") {
                raw.removeLast()
            }
            return raw
        }
        let scheme = (comps.scheme ?? "").lowercased()
        var port = ""
        if let value = comps.port,
           !(scheme == "https" && value == 443),
           !(scheme == "http" && value == 80) {
            port = ":\(value)"
        }
        var path = comps.path
        while path.count > 1, path.hasSuffix("/") {
            path.removeLast()
        }
        if path == "/" { path = "" }
        let bareHost = host.lowercased()
        let shownHost = bareHost.contains(":")
            ? "[" + bareHost + "]" : bareHost
        return scheme + "://" + shownHost + port + path
    }

    /// Drafts, attachments, send intents and view identity
    /// are scoped by profile + canonical server + room:
    /// profile B opening a room with the same id as profile
    /// A's room must never see A's draft, files or intent.
    static func roomScope(profileId: String, baseURL: URL,
                          roomId: String) -> String {
        profileId + "|" + canonicalServer(baseURL)
            + "|" + roomId
    }

    // MARK: - Attachment integrity (#413 review item 4)

    /// Uploads run at most this many at once; imports are
    /// sequential. Bounded concurrency keeps 8 x 32 MiB
    /// attachments from saturating memory/network together.
    static let maxConcurrentUploads = 2

    /// Server file ids are exactly 32 hex characters.
    static func isValidRoomFileId(_ id: String) -> Bool {
        id.count == 32 && id.allSatisfy {
            ("0"..."9").contains($0) || ("a"..."f").contains($0)
                || ("A"..."F").contains($0)
        }
    }

    enum ReceiptVerdict: Equatable {
        case ok, invalidId, sizeMismatch
        case missingDigest, digestMismatch
    }

    /// An upload receipt is ready only when the id is a
    /// valid 32-hex file id, the byte count matches the
    /// local file exactly, and the server digest matches
    /// the locally computed SHA-256. Anything missing or
    /// mismatched is rejected and its id is never sent.
    static func validateReceipt(
        _ receipt: RoomAttachment, expectedSize: Int64,
        expectedSHA256: String
    ) -> ReceiptVerdict {
        guard isValidRoomFileId(receipt.id) else {
            return .invalidId
        }
        guard receipt.size == expectedSize else {
            return .sizeMismatch
        }
        guard let digest = receipt.sha256, !digest.isEmpty
        else { return .missingDigest }
        guard digest.lowercased()
                == expectedSHA256.lowercased() else {
            return .digestMismatch
        }
        return .ok
    }

    /// Download check against whatever metadata the message
    /// carried: size and/or SHA-256 must match when present.
    static func downloadMatchesMetadata(
        size: Int64?, sha256: String?, byteCount: Int64,
        digest: String?
    ) -> Bool {
        if let size, size != byteCount { return false }
        if let sha256, !sha256.isEmpty {
            guard let digest,
                  digest.lowercased() == sha256.lowercased()
            else { return false }
        }
        return true
    }

    /// File ids safe to put in a send: nil when any id is
    /// invalid (the send must not silently drop or ship a
    /// bad id), otherwise deduped in order.
    static func sendableFileIds(_ ids: [String]) -> [String]? {
        var seen: [String] = []
        for id in ids {
            guard isValidRoomFileId(id) else { return nil }
            if !seen.contains(id) { seen.append(id) }
        }
        return seen
    }

    enum ImportDecision: Equatable {
        case ok, tooMany, oversized
    }

    /// Pre-copy import gate, decided from file metadata
    /// before any bytes are read: at most maxUploadFiles
    /// rows, each at most maxUploadBytes. Empty files are
    /// allowed (the upload probe completes them).
    static func importDecision(
        size: Int64, existingCount: Int
    ) -> ImportDecision {
        if existingCount >= maxUploadFiles { return .tooMany }
        if size > maxUploadBytes { return .oversized }
        return .ok
    }

    // MARK: - Send intent (#413 review item 2)

    /// One outstanding send: minted once, retained across
    /// navigation and ambiguous (response-lost) failures so
    /// a retry reuses the same client_msg_id and cannot
    /// double-post. `originalDraft`/`replyRevision` are the
    /// composer state at send time; completion may clear
    /// the composer only while it still matches them, so
    /// text or a reply selected during the flight survives
    /// (an attachment-only send whose user then types
    /// 附件 keeps that draft).
    struct SendIntent: Equatable {
        var text: String
        var clientMsgId: String
        var replyToSeq: Int?
        var mentions: [String]
        var fileIds: [String]
        var attachmentIds: [UUID]
        let originalDraft: String
        let replyRevision: Int

        /// Same intent fields: a retry/re-send of exactly
        /// this content reuses clientMsgId; any change is a
        /// new intent and must mint a fresh id.
        func matches(text: String, mentions: [String],
                     replyToSeq: Int?,
                     fileIds: [String]) -> Bool {
            self.text == text && self.mentions == mentions
                && self.replyToSeq == replyToSeq
                && self.fileIds == fileIds
        }

        func shouldClearDraft(currentDraft: String) -> Bool {
            currentDraft == originalDraft
        }

        func shouldClearReply(currentSeq: Int?,
                              currentRevision: Int) -> Bool {
            currentRevision == replyRevision
                && currentSeq == replyToSeq
        }
    }

    /// Upload attempt ownership: a stale (cancelled or
    /// superseded) attempt finishing late must not clear
    /// the newer attempt's registration or land its result.
    struct UploadAttemptGate: Equatable {
        private(set) var attempts: [UUID: UUID] = [:]
        var activeCount: Int { attempts.count }

        mutating func begin(_ id: UUID) -> UUID? {
            guard attempts[id] == nil else { return nil }
            let attempt = UUID()
            attempts[id] = attempt
            return attempt
        }

        func isCurrent(_ id: UUID, _ attempt: UUID) -> Bool {
            attempts[id] == attempt
        }

        @discardableResult
        mutating func finish(_ id: UUID,
                             _ attempt: UUID) -> Bool {
            guard isCurrent(id, attempt) else { return false }
            attempts.removeValue(forKey: id)
            return true
        }

        mutating func cancel(_ id: UUID) {
            attempts.removeValue(forKey: id)
        }

        mutating func cancelAll() { attempts.removeAll() }
    }

    /// Overlapping polls (timer tick vs send completion)
    /// coalesce into at most one extra run instead of
    /// stacking requests.
    struct PollCoalescer: Equatable {
        private(set) var running = false
        private(set) var queued = false

        /// True when the caller should run now.
        mutating func begin() -> Bool {
            if running {
                queued = true
                return false
            }
            running = true
            return true
        }

        /// True when a coalesced rerun is owed (still
        /// running); false when fully idle.
        mutating func finish() -> Bool {
            if queued {
                queued = false
                return true
            }
            running = false
            return false
        }

        mutating func reset() {
            running = false
            queued = false
        }
    }

    /// Foreground retry backoff for a failed initial load:
    /// 3, 6, 12, 24, then capped at 30 seconds.
    static func initialLoadBackoff(attempt: Int) -> Double {
        Double(min(30, 3 << min(max(attempt, 0), 4)))
    }

    /// Translation must not change who is woken: mention
    /// lists compare exactly, order included (both sides
    /// are roster-ordered by mentions(in:members:)).
    static func mentionsPreserved(before: [String],
                                  after: [String]) -> Bool {
        before == after
    }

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
    /// of the read cursor. Submitted rows are refreshed
    /// separately by SubmittedReceiptTracker until their
    /// started_at acceptance lands.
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

    /// Bounded tracking of recent submitted rows that have
    /// no valid started_at receipt yet (#413 review item
    /// 3): the server sets started_at later on the same
    /// submitted row, so an open room must keep refreshing
    /// those seqs (existing seqs= refresh, never a full
    /// pull) until acceptance lands, then stop. Old rows
    /// expire by age, the set is capacity-bounded, and the
    /// refresh interval backs off as a row ages, so an idle
    /// room issues no seq refreshes at all.
    struct SubmittedReceiptTracker: Equatable {
        struct Entry: Equatable {
            var firstSeen: Double
            var createdAt: Double?
            var nextDue: Double
            var polls: Int = 0
            var origin: Double { createdAt ?? firstSeen }
        }

        static let capacity = 50
        static let maxAge: Double = 2 * 60 * 60

        private(set) var entries: [Int: Entry] = [:]
        var isEmpty: Bool { entries.isEmpty }
        var trackedSeqs: [Int] { entries.keys.sorted() }

        static func backoff(age: Double) -> Double {
            if age < 60 { return 3 }
            if age < 300 { return 15 }
            if age < 1800 { return 60 }
            return 300
        }

        /// A row needs tracking while any delivery is
        /// submitted without a valid started_at.
        static func needsReceipt(_ message: RoomMessage)
            -> Bool {
            message.deliveries.contains {
                deliveryKind($0.state) == .submitted
                    && !$0.hasStarted
            }
        }

        /// Fold one fetched page in: newly seen submitted
        /// rows start tracking, rows that gained started_at
        /// (or left submitted) stop, expired/over-capacity
        /// rows drop. Rows absent from the page are kept.
        mutating func observe(_ messages: [RoomMessage],
                              now: Double) {
            for message in messages {
                guard Self.needsReceipt(message) else {
                    entries.removeValue(forKey: message.seq)
                    continue
                }
                let created = RoomLogic.epoch(message.createdAt)
                if let created, now - created > Self.maxAge {
                    entries.removeValue(forKey: message.seq)
                    continue
                }
                if var entry = entries[message.seq] {
                    if entry.createdAt == nil {
                        entry.createdAt = created
                        entries[message.seq] = entry
                    }
                } else {
                    let origin = created ?? now
                    entries[message.seq] = Entry(
                        firstSeen: now, createdAt: created,
                        nextDue: now + Self.backoff(
                            age: max(0, now - origin)))
                }
            }
            entries = entries.filter {
                now - $0.value.origin <= Self.maxAge
            }
            while entries.count > Self.capacity {
                guard let oldest = entries.min(by: {
                    ($0.value.origin, $0.key)
                        < ($1.value.origin, $1.key)
                }) else { break }
                entries.removeValue(forKey: oldest.key)
            }
        }

        /// Seqs due a refresh now (expired rows excluded).
        func dueSeqs(now: Double) -> [Int] {
            entries.filter {
                $0.value.nextDue <= now
                    && now - $0.value.origin <= Self.maxAge
            }.map(\.key).sorted()
        }

        mutating func markPolled(_ seqs: [Int],
                                 now: Double) {
            for seq in seqs {
                guard var entry = entries[seq] else { continue }
                entry.polls += 1
                entry.nextDue = now + Self.backoff(
                    age: max(0, now - entry.origin))
                entries[seq] = entry
            }
        }
    }

    /// Member refs @-mentioned in `text`, exact tokens
    /// only: "@%40" must not wake "%4". A hit needs a
    /// non-token char before '@' (or start) and a
    /// non-continuation char after the full token (or
    /// end); the longest token at a position wins and hits
    /// never overlap. Roster order, deduped, "all" first.
    /// Mention token for one member (Web uniqueToken):
    /// the display name, unless it is empty, "all", or
    /// duplicated as another member's display name or
    /// member_ref — then the member_ref, so an @ can never
    /// wake the wrong member through an ambiguous name.
    static func uniqueMentionToken(
        _ member: RoomMember, members: [RoomMember]
    ) -> String {
        let name = member.displayName
        guard !name.isEmpty, name != "all" else {
            return member.memberRef
        }
        let duplicated = members.contains { other in
            other.memberRef != member.memberRef
                && (other.displayName == name
                    || other.memberRef == name)
        }
        return duplicated ? member.memberRef : name
    }

    /// The live roster: departed (left/removed) members are
    /// retired from every surface; historical messages keep
    /// their sender. Re-adding the same pane is allowed.
    static func roster(_ members: [RoomMember]) -> [RoomMember] {
        members.filter { !$0.isDeparted }
    }

    static func mentions(in text: String,
                         members: [RoomMember]) -> [String] {
        guard text.contains("@") else { return [] }
        let members = roster(members)
        var candidates: [(token: String, ref: String)] =
            [(token: "all", ref: "all")]
        for member in members {
            // Display-name candidate goes through
            // uniqueMentionToken: a duplicated/ambiguous
            // name is not a wake token at all, only the
            // member_ref below can wake that member.
            let token = uniqueMentionToken(member,
                                           members: members)
            if !token.isEmpty, token != member.memberRef {
                candidates.append((token: token,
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
        case "pending", "queued", "dispatching", "waiting":
            // Not yet submitted: refresh by seq until it
            // settles (unsettledSeqs).
            return .waiting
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
        // Explicit acceptance receipts only: started_at
        // must be finite and > 0 (RoomDelivery.hasStarted).
        let started = deliveries.filter(\.hasStarted).count
        if started > 0 {
            parts.append("已接单 \(started)")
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

    /// Human explanation for a delivery error, Web
    /// wording. Nil/empty error explains nothing (nil);
    /// unknown errors get the generic line, never the raw
    /// server string. Matching is substring-based because
    /// the server appends detail (e.g. "; busy retry
    /// exhausted") — order matters, exhausted before busy.
    static func deliveryExplanation(_ error: String?) -> String? {
        guard let raw = roomNonEmpty(error) else { return nil }
        let text = raw.lowercased()
        if text.contains("empty harness input") {
            return "等待成员输入框清空"
        }
        if text.contains("busy retry exhausted") {
            return "等待超时，请检查后重试"
        }
        if text.contains("waiting") && text.contains("read grant") {
            return "等待聊天室读取授权"
        }
        if text.contains("waiting")
            && text.contains("native conversation") {
            return "正在连接成员会话，自动重试中"
        }
        if text.contains("cannot verify bound")
            || text.contains("can't verify bound") {
            return "无法核对会话，请检查成员 Chat"
        }
        if text.contains("busy") {
            return "成员忙碌"
        }
        if text.contains("permission") || text.contains("decision") {
            return "成员等待确认"
        }
        if text.contains("ambiguous") {
            return "无法确认成员是否空闲"
        }
        if text.contains("changed") {
            return "会话已变更，请核对成员"
        }
        return "暂未送达，请检查成员 Chat"
    }


    // MARK: - Role briefs, Bot candidates, launch options
    // (0.235-0.237, Web sidebar-rooms.js parity)

    struct BriefPreset: Equatable, Identifiable {
        var name: String
        var prompt: String
        var id: String { name }
    }

    /// Role templates in Web order.
    static let briefPresets: [BriefPreset] = [
        BriefPreset(
            name: "协作成员",
            prompt: "先在群里简要说明自己的能力和可以承担的工作，等待明确分工。"),
        BriefPreset(
            name: "项目统筹",
            prompt: "阅读成员名册，梳理团队能力和当前目标，提出分工建议并发到群里。"),
        BriefPreset(
            name: "开发工程师",
            prompt: "负责技术方案、实现和验证。在群里同步进展、结果与阻塞。"),
        BriefPreset(
            name: "评审员",
            prompt: "检查方案和交付物，在群里给出风险、复现步骤和优先级。"),
    ]

    static let observerBriefPrompt =
        "仅阅读群内进展，在本会话整理摘要，不在群里发言。"

    /// Default editor prompt for a room role (Web briefEditor).
    static func defaultBriefPrompt(role: String?) -> String {
        switch role?.lowercased() {
        case "coordinator": return briefPresets[1].prompt
        case "observer": return observerBriefPrompt
        default: return briefPresets[0].prompt
        }
    }

    /// Join-time role_prompt wire value, or nil when the
    /// auto-brief toggle is off. Empty prompt with the
    /// toggle on is an error the caller surfaces (Web
    /// joinPrompt throws); observer prompts get the
    /// read-only prefix inside the 800-char server cap.
    enum JoinPrompt: Equatable {
        case none
        case prompt(String)
        case empty
    }

    static func joinPrompt(autoBrief: Bool, prompt: String,
                           role: String? = nil) -> JoinPrompt {
        guard autoBrief else { return .none }
        let value = prompt.trimmingCharacters(
            in: .whitespacesAndNewlines)
        guard !value.isEmpty else { return .empty }
        if role?.lowercased() == "observer" {
            return .prompt("仅观察，不在群里发言。"
                           + String(value.prefix(780)))
        }
        return .prompt(String(value.prefix(800)))
    }

    /// Joined-status suffix (Web joinedStatus).
    static func setupStatus(setup: Bool?,
                            setupError: String?) -> String {
        if let setupError = roomNonEmpty(setupError) {
            return "，角色未发送，请在成员行重试：" + setupError
        }
        return setup == true ? "，角色已排队" : ""
    }

    /// Chinese room-role label (Web member/harness pickers).
    static func roleLabel(_ role: String?) -> String {
        switch role?.lowercased() {
        case "owner": return "房主"
        case "coordinator": return "协调员"
        case "observer": return "观察员"
        case "member": return "成员"
        default: return roomNonEmpty(role) ?? "成员"
        }
    }

    /// Agents that accept a full-access launch flag
    /// (server FULL_ACCESS_FLAGS / Web launchOptions list).
    static let fullAccessAgents: Set<String> =
        ["claude", "codex", "hermes", "kimi"]

    /// YOLO wire value: the toggle only counts for an
    /// agent that has a full-access flag; anything else
    /// launches with default permissions (never a 422).
    static func fullAccess(toggle: Bool, agent: String?) -> Bool {
        toggle && fullAccessAgents.contains(
            (agent ?? "").lowercased())
    }

    /// Hosts the room's persistent harness_limits allow
    /// (settings.harness_limits.hosts, default localhost).
    static func harnessLimitHosts(_ room: Room) -> [String] {
        guard case .object(let limits)? =
                room.settings["harness_limits"],
              case .array(let hosts)? = limits["hosts"]
        else { return ["localhost"] }
        let names = hosts.compactMap { value -> String? in
            if case .string(let name) = value { return name }
            return nil
        }
        return names.isEmpty ? ["localhost"] : names
    }

    /// One-time child-node approval needed (Web
    /// launchOptions): a federation child outside the
    /// room's persistent host list. The approval is for
    /// this launch only; coordinator limits never widen.
    static func childOnceNeeded(hostKind: String?,
                                hostId: String,
                                hostName: String?,
                                limitHosts: [String]) -> Bool {
        guard hostKind == "fed" else { return false }
        if limitHosts.contains(hostId) { return false }
        if let hostName, limitHosts.contains(hostName) {
            return false
        }
        return true
    }

    /// One add-member candidate before merging. `botChat`
    /// is the pane's "botId/chatId" token; only the botId
    /// half identifies the profile (0.236).
    struct CandidateInput: Equatable {
        var target: String
        var hostId: String
        var hostName: String
        var hostKind: String?
        var paneNumber: Int?
        var name: String
        var botChat: String?
        var botName: String?
        var provider: String?
        var agent: String?
        var searchText: String

        init(target: String, hostId: String, hostName: String,
             hostKind: String? = nil, paneNumber: Int? = nil,
             name: String, botChat: String? = nil,
             botName: String? = nil, provider: String? = nil,
             agent: String? = nil,
             searchText: String = "") {
            self.target = target
            self.hostId = hostId
            self.hostName = hostName
            self.hostKind = hostKind
            self.paneNumber = paneNumber
            self.name = name
            self.botChat = botChat
            self.botName = botName
            self.provider = provider
            self.agent = agent ?? provider
            self.searchText = searchText
        }

        var botId: String {
            let token = botChat ?? ""
            guard let slash = token.firstIndex(of: "/")
            else { return "" }
            return String(token[..<slash])
        }
    }

    struct Candidate: Equatable, Identifiable {
        var target: String
        var hostId: String
        var hostName: String
        var hostKind: String?
        var botId: String
        var agent: String?
        var name: String
        var meta: String
        var haystack: String
        var id: String { target }
        var isBot: Bool { !botId.isEmpty }
    }

    /// Web candidates(): one row per Bot profile (its many
    /// panes merge, search text accumulates), Bots already
    /// in the room disappear, plain panes stay individual.
    /// `joinedBotKeys` are "host/botId" of current members.
    static func mergeCandidates(
        _ inputs: [CandidateInput],
        joinedBotKeys: Set<String>
    ) -> [Candidate] {
        var rows: [Candidate] = []
        var profileIndex: [String: Int] = [:]
        var seenTargets: Set<String> = []
        for input in inputs {
            guard seenTargets.insert(input.target).inserted
            else { continue }
            let botId = input.botId
            let key = input.hostId + "/" + botId
            if !botId.isEmpty, joinedBotKeys.contains(key) {
                continue
            }
            var metaParts = [input.hostName]
            if let number = input.paneNumber {
                metaParts.append("#\(number)")
            }
            if !botId.isEmpty {
                metaParts.append("Bot · 房间专属")
            }
            if let provider = roomNonEmpty(input.provider) {
                metaParts.append(harnessName(provider: provider))
            }
            // A Bot row is the profile, not whichever chat
            // pane surfaced first: without a profile name
            // show the stable Bot ID, never an arbitrary
            // chat title. A later pane carrying bot_name
            // upgrades the merged row in place (no per-pane
            // lookups).
            let profileName = roomNonEmpty(input.botName)
            let name = profileName
                ?? (botId.isEmpty ? input.name : botId)
            let hay = [name, metaParts.joined(separator: " · "),
                       harnessName(provider: input.provider),
                       input.target, input.botChat ?? "",
                       input.botName ?? "", input.searchText]
                .joined(separator: " ").lowercased()
            if !botId.isEmpty, let index = profileIndex[key] {
                rows[index].haystack += " " + hay
                if let profileName,
                   rows[index].name == botId {
                    rows[index].name = profileName
                }
                if rows[index].agent == nil {
                    rows[index].agent =
                        roomNonEmpty(input.agent)
                }
                continue
            }
            if !botId.isEmpty {
                profileIndex[key] = rows.count
            }
            rows.append(Candidate(
                target: input.target, hostId: input.hostId,
                hostName: input.hostName,
                hostKind: input.hostKind, botId: botId,
                agent: roomNonEmpty(input.agent),
                name: name,
                meta: metaParts.joined(separator: " · "),
                haystack: hay))
        }
        return rows
    }

    /// "host/botId" keys of Bot members already in the room.
    static func joinedBotKeys(
        _ members: [RoomMember]
    ) -> Set<String> {
        Set(roster(members).compactMap { member in
            guard let botId = member.botId else { return nil }
            return (member.botHost ?? "localhost") + "/" + botId
        })
    }

    // MARK: - Blocked deliveries (0.233)

    /// The old seq a pending row waits on, when valid.
    static func blockedSeq(_ delivery: RoomDelivery) -> Int? {
        guard delivery.state == "pending",
              let seq = delivery.blockedBySeq, seq > 0
        else { return nil }
        return seq
    }

    /// Expandable preview of the blocking message: first
    /// 160 characters, ellipsis when truncated (Web).
    static func blockedPreview(_ body: String) -> String {
        let head = String(body.prefix(160))
        return body.count > 160 ? head + "…" : head
    }

    /// The blocking row is still resolvable only while its
    /// delivery to this member is uncertain (Web re-checks
    /// on expand; a settled row just refreshes).
    static func blockedStillUncertain(
        _ message: RoomMessage?, memberRef: String
    ) -> Bool {
        guard let message else { return false }
        return message.deliveries.contains {
            $0.memberRef == memberRef
                && deliveryKind($0.state) == .uncertain
        }
    }

    /// Identity of one blocked-delivery row: profile/room
    /// scope + member + the blocked seq. When the blocker
    /// moves N→M the key changes and the row state resets —
    /// the old preview/busy must never ride onto M.
    static func blockedRowKey(scope: String, memberRef: String,
                              blockedSeq: Int) -> String {
        scope + "|" + memberRef + "|" + String(blockedSeq)
    }

    /// Blocked-row UI state machine (deterministic):
    /// retargeting to a new key resets everything, late
    /// load/resolve completions for an old key are
    /// rejected, disappearance clears loading (a cancelled
    /// fetch must not wedge the row), and resolve stays
    /// busy until the server acknowledgement lands —
    /// failure recovers the buttons with the preview kept.
    struct BlockedRowState: Equatable {
        var key: String = ""
        var expanded = false
        var loading = false
        var preview: String?
        var note: String?
        var busy = false

        mutating func retarget(key: String) {
            if key != self.key {
                self = BlockedRowState(key: key)
            }
        }

        mutating func disappear() {
            loading = false
        }

        mutating func toggleExpanded() -> Bool {
            expanded.toggle()
            return expanded
        }

        mutating func beginLoad() -> Bool {
            guard expanded, preview == nil, !loading
            else { return false }
            loading = true
            note = nil
            return true
        }

        mutating func finishLoad(key: String,
                                 preview: String?) -> Bool {
            guard key == self.key else { return false }
            loading = false
            if let preview {
                self.preview = preview
            } else {
                note = "投递状态已变化，正在刷新"
            }
            return true
        }

        mutating func failLoad(key: String) -> Bool {
            guard key == self.key else { return false }
            loading = false
            expanded = false
            note = "读取失败，请重新展开"
            return true
        }

        mutating func beginResolve() -> Bool {
            guard !busy, preview != nil else { return false }
            busy = true
            note = nil
            return true
        }

        mutating func finishResolve(key: String,
                                    action: String,
                                    success: Bool) -> Bool {
            guard key == self.key else { return false }
            busy = false
            note = success
                ? (action == "retry"
                   ? "已提交重试，队列将继续"
                   : "已跳过，队列将继续")
                : "处理失败，请重试"
            return true
        }
    }

    /// A create-harness setup_error preserved by the
    /// parent members surface: the member already exists,
    /// only the role brief failed. Retry goes through
    /// /members/brief for that exact member — never a
    /// second create. One client_msg_id per retry intent,
    /// reused across failed attempts.
    struct BriefRetryState: Equatable {
        var memberRef: String
        var memberName: String
        var prompt: String
        var clientMsgId: String
        var error: String
        var busy = false

        static func make(memberRef: String?,
                         memberName: String,
                         prompt: String?,
                         setupError: String?,
                         clientMsgId: String)
            -> BriefRetryState? {
            guard let ref = roomNonEmpty(memberRef),
                  let prompt = roomNonEmpty(prompt),
                  let error = roomNonEmpty(setupError)
            else { return nil }
            return BriefRetryState(
                memberRef: ref, memberName: memberName,
                prompt: prompt, clientMsgId: clientMsgId,
                error: error)
        }

        mutating func beginRetry() -> Bool {
            guard !busy else { return false }
            busy = true
            return true
        }

        /// Returns true when the notice may be cleared
        /// (brief queued); failure keeps the state with
        /// the fresh error for another retry.
        mutating func finishRetry(success: Bool,
                                  error: String?) -> Bool {
            busy = false
            if success { return true }
            if let error = roomNonEmpty(error) {
                self.error = error
            }
            return false
        }
    }

    /// Kimi first-conversation hint (0.233 Web): a Kimi
    /// member with no native conversation yet can be
    /// started by assigning a role instead of chatting first.
    static func isKimiFirstConversation(
        member: RoomMember?, delivery: RoomDelivery
    ) -> Bool {
        member?.provider?.lowercased() == "kimi"
            && (delivery.error ?? "").contains(
                "waiting for native conversation id")
    }

    static func waitingForNativeConversation(
        _ delivery: RoomDelivery
    ) -> Bool {
        (delivery.error ?? "").contains(
            "waiting for native conversation id")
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
