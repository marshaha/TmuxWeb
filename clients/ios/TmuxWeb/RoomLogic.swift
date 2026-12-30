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
//   GET    /api/rooms/{id}/messages?after_seq=&limit=
//          -> {messages,last_seq}
//   POST   /api/rooms/{id}/create-harness
//          {agent,name?,path?,host?,bot_name?} -> {member,pane}

/// One settings value, kept verbatim so a PATCH that flips
/// `mention_only` round-trips unknown keys instead of
/// dropping settings this client does not know about.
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

    func roomInt(forKey key: Key) -> Int? {
        if let n = try? decode(Int.self, forKey: key) { return n }
        if let d = try? decode(Double.self, forKey: key) { return Int(d) }
        if let s = try? decode(String.self, forKey: key) { return Int(s) }
        return nil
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
    var settings: [String: RoomJSONValue]

    var displayName: String { name.isEmpty ? "聊天室" : name }
    var mentionOnly: Bool {
        settings["mention_only"]?.boolValue ?? false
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
    }

    init(id: String, name: String, topic: String? = nil,
         ownerRef: String? = nil, projectName: String? = nil,
         rosterVersion: Int? = nil, createdAt: String? = nil,
         memberCount: Int? = nil, lastSeq: Int? = nil,
         lastMessageAt: String? = nil,
         settings: [String: RoomJSONValue] = [:]) {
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
        self.settings = settings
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
    }

    init(seq: Int, roomId: String? = nil,
         senderRef: String? = nil, senderName: String? = nil,
         kind: String? = nil, body: String = "",
         mentions: [String] = [], replyTo: Int? = nil,
         hop: Int? = nil, createdAt: String? = nil) {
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
    }
}

enum RoomLogic {
    /// Rendered-row budget for one open room. The poll only
    /// ever appends after `lastSeq`, so without a cap a busy
    /// room grows the row list (and every body pass) without
    /// bound; the tail is what a group chat reads anyway.
    static let messageRowCap = 300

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

    /// Highest seq rendered; the next after_seq cursor.
    /// Never regresses below the server's last_seq hint when
    /// the caller folds that in (see RoomChatView poll).
    static func lastSeq(of messages: [RoomMessage]) -> Int {
        messages.map(\.seq).max() ?? 0
    }

    /// Member refs @-mentioned in `text`: "@<display_name>"
    /// or "@<member_ref>" occurrences, in roster order,
    /// deduped. Longest names first so "@Annie Lee" is not
    /// shadowed by a member named "Annie".
    static func mentions(in text: String,
                         members: [RoomMember]) -> [String] {
        guard text.contains("@") else { return [] }
        let ordered = members.sorted {
            $0.displayName.count > $1.displayName.count
        }
        var found: [String] = []
        for member in ordered {
            let byName = !member.displayName.isEmpty
                && text.contains("@" + member.displayName)
            let byRef = !member.memberRef.isEmpty
                && text.contains("@" + member.memberRef)
            if (byName || byRef), !found.contains(member.memberRef) {
                found.append(member.memberRef)
            }
        }
        // Roster order, not match order: stable payloads.
        return members.map(\.memberRef).filter(found.contains)
    }

    /// POST /members {target} spellings this client sends.
    /// Removal never builds a target — it echoes the server's
    /// own member_ref verbatim.
    static func paneTarget(paneId: String) -> String { paneId }
    static func botTarget(host: String, botId: String) -> String {
        "bot:\(host)/\(botId)"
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
