import Foundation

// Chatroom （聊天室） API surface, mirroring
// APIClient+Projects.swift: ext* plumbing for reads that
// also feed OfflineCache, tw* for writes. Models and the
// pure merge/mention logic live in RoomLogic.swift.
//
//   GET    /api/rooms -> {rooms:[Room]}
//   POST   /api/rooms {name,topic?,members?,project_name?}
//          -> {room,members}
//   GET    /api/rooms/{id} -> {room,members}
//   PATCH  /api/rooms/{id} {name?,topic?,settings?}
//   DELETE /api/rooms/{id}
//   POST   /api/rooms/{id}/members {target}
//   POST   /api/rooms/{id}/members/remove {target}
//   POST   /api/rooms/{id}/messages
//          {text,mentions?,reply_to?,client_msg_id?}
//          -> {message}
//   GET    /api/rooms/{id}/messages?after_seq=&limit=
//          -> {messages,last_seq}
//   POST   /api/rooms/{id}/create-harness
//          {agent,name?,path?,host?,bot_name?} -> {member,pane}
//   POST   /api/rooms/{id}/pause {paused} -> {room}
//   POST   /api/rooms/{id}/deliveries/{seq}/{member_ref}/resolve
//          {action: retry|skip}
//   POST   /api/rooms/{id}/grants {member_ref}
//          -> {grant:{id,member_ref,token,…}} (token once)
//   GET    /api/rooms/{id}/grants -> {grants:[RoomGrant]}
//   DELETE /api/rooms/{id}/grants/{grant_id}

struct RoomListResponse: Decodable {
    var rooms: [Room] = []

    enum CodingKeys: String, CodingKey { case rooms }
    init() {}
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        rooms = (try? c.decode([Room].self, forKey: .rooms)) ?? []
    }
}

struct RoomDetailResponse: Decodable {
    var room: Room?
    var members: [RoomMember] = []

    enum CodingKeys: String, CodingKey { case room, members }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        room = try? c.decode(Room.self, forKey: .room)
        members = (try? c.decode([RoomMember].self,
                                 forKey: .members)) ?? []
    }
}

struct RoomMessagesResponse: Decodable {
    var messages: [RoomMessage] = []
    var lastSeq: Int?

    enum CodingKeys: String, CodingKey {
        case messages
        case lastSeq = "last_seq"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        messages = (try? c.decode([RoomMessage].self,
                                  forKey: .messages)) ?? []
        lastSeq = c.flexibleInt(forKey: .lastSeq)
    }
}

struct RoomSendResponse: Decodable {
    var message: RoomMessage?

    enum CodingKeys: String, CodingKey { case message }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        message = try? c.decode(RoomMessage.self, forKey: .message)
    }
}

/// POST create-harness -> {member,pane}. The pane payload
/// shape is the server's pane object when it sends one; a
/// bare id string (or no pane) decodes to nil and the caller
/// just refreshes the roster.
struct RoomHarnessResponse: Decodable {
    var member: RoomMember?
    var pane: Pane?

    enum CodingKeys: String, CodingKey { case member, pane }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        member = try? c.decode(RoomMember.self, forKey: .member)
        pane = try? c.decode(Pane.self, forKey: .pane)
    }
}

/// POST /grants -> {grant:{…,token}}; a flat {token,…}
/// answer decodes too. The token is shown once, never
/// persisted.
struct RoomGrantIssueResponse: Decodable {
    var grant: RoomGrant?

    enum CodingKeys: String, CodingKey { case grant }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        grant = (try? c.decode(RoomGrant.self, forKey: .grant))
            ?? (try? RoomGrant(from: decoder))
    }
}

struct RoomGrantsResponse: Decodable {
    var grants: [RoomGrant] = []

    enum CodingKeys: String, CodingKey { case grants }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        grants = (try? c.decode([RoomGrant].self,
                                 forKey: .grants)) ?? []
    }
}

extension APIClient {
    /// Room ids as one percent-encoded path segment.
    private func roomSegment(_ roomId: String) -> String {
        roomId.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? roomId
    }

    func rooms() async throws -> [Room] {
        let data = try await extSendData(try extRequest("/api/rooms"))
        OfflineCache.saveRoomsData(data)
        return try JSONDecoder()
            .decode(RoomListResponse.self, from: data).rooms
    }

    func createRoom(name: String, topic: String? = nil,
                    members: [String] = [],
                    projectName: String? = nil)
        async throws -> RoomDetailResponse {
        var body: [String: Any] = ["name": name]
        if let topic, !topic.isEmpty { body["topic"] = topic }
        if !members.isEmpty { body["members"] = members }
        if let projectName, !projectName.isEmpty {
            body["project_name"] = projectName
        }
        return try await twSend(try twRequest(
            "/api/rooms", method: "POST", jsonBody: body))
    }

    func roomDetail(id: String) async throws -> RoomDetailResponse {
        try await twSend(try twRequest(
            "/api/rooms/\(roomSegment(id))"))
    }

    /// Partial update: only the fields passed ride along.
    /// `settings` is sent whole (unknown keys preserved by
    /// the caller through Room.settings), so flipping
    /// mention_only cannot drop settings this client has
    /// never heard of.
    func updateRoom(id: String, name: String? = nil,
                    topic: String? = nil,
                    settings: [String: RoomJSONValue]? = nil)
        async throws {
        var body: [String: Any] = [:]
        if let name { body["name"] = name }
        if let topic { body["topic"] = topic }
        if let settings {
            body["settings"] = settings.mapValues(\.foundationObject)
        }
        try await twSendVoid(try twRequest(
            "/api/rooms/\(roomSegment(id))", method: "PATCH",
            jsonBody: body))
    }

    func deleteRoom(id: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/rooms/\(roomSegment(id))", method: "DELETE"))
    }

    func addRoomMember(id: String, target: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/rooms/\(roomSegment(id))/members",
            method: "POST", jsonBody: ["target": target]))
    }

    /// `target` is the server's own member_ref, echoed
    /// verbatim (add-side target is the pane id, Bot chats
    /// included — see RoomLogic.paneTarget).
    func removeRoomMember(id: String, target: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/rooms/\(roomSegment(id))/members/remove",
            method: "POST", jsonBody: ["target": target]))
    }

    func roomMessages(id: String, afterSeq: Int,
                      limit: Int = 100)
        async throws -> RoomMessagesResponse {
        try await twSend(try twRequest(
            "/api/rooms/\(roomSegment(id))/messages",
            query: [URLQueryItem(name: "after_seq",
                                 value: String(afterSeq)),
                    URLQueryItem(name: "limit",
                                 value: String(limit))]))
    }

    /// `clientMsgId` is minted once per send attempt and
    /// reused on retry, so a lost response cannot double-post
    /// (same discipline as the bot-chat chat_id).
    func sendRoomMessage(id: String, text: String,
                         mentions: [String] = [],
                         replyTo: Int? = nil,
                         clientMsgId: String)
        async throws -> RoomMessage? {
        var body: [String: Any] = [
            "text": text,
            "client_msg_id": clientMsgId,
        ]
        if !mentions.isEmpty { body["mentions"] = mentions }
        if let replyTo { body["reply_to"] = replyTo }
        let resp: RoomSendResponse = try await twSend(try twRequest(
            "/api/rooms/\(roomSegment(id))/messages",
            method: "POST", jsonBody: body))
        return resp.message
    }

    func createRoomHarness(id: String, agent: String,
                           name: String? = nil,
                           path: String? = nil,
                           host: String? = nil,
                           botName: String? = nil)
        async throws -> RoomHarnessResponse {
        var body: [String: Any] = ["agent": agent]
        if let name, !name.isEmpty { body["name"] = name }
        if let path, !path.isEmpty { body["path"] = path }
        if let host, !host.isEmpty { body["host"] = host }
        if let botName, !botName.isEmpty {
            body["bot_name"] = botName
        }
        return try await twSend(try twRequest(
            "/api/rooms/\(roomSegment(id))/create-harness",
            method: "POST", jsonBody: body))
    }

    /// Pause/resume member waking (owner). Returns the
    /// server's room copy when it sends one.
    func pauseRoom(id: String, paused: Bool)
        async throws -> Room? {
        let resp: RoomDetailResponse = try await twSend(
            try twRequest(
                "/api/rooms/\(roomSegment(id))/pause",
                method: "POST", jsonBody: ["paused": paused]))
        return resp.room
    }

    /// Owner resolution for an uncertain/failed delivery.
    /// member_ref rides as one percent-encoded segment
    /// (%N / host~%N / #N all encode safely).
    func resolveRoomDelivery(id: String, seq: Int,
                             memberRef: String,
                             action: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/rooms/\(roomSegment(id))/deliveries/\(seq)"
                + "/\(roomSegment(memberRef))/resolve",
            method: "POST", jsonBody: ["action": action]))
    }

    /// Issue a grant for a member (owner). The returned
    /// grant carries the one-time token.
    func issueRoomGrant(id: String, memberRef: String)
        async throws -> RoomGrant? {
        let resp: RoomGrantIssueResponse = try await twSend(
            try twRequest(
                "/api/rooms/\(roomSegment(id))/grants",
                method: "POST",
                jsonBody: ["member_ref": memberRef]))
        return resp.grant
    }

    func roomGrants(id: String) async throws -> [RoomGrant] {
        let resp: RoomGrantsResponse = try await twSend(
            try twRequest(
                "/api/rooms/\(roomSegment(id))/grants"))
        return resp.grants
    }

    func revokeRoomGrant(id: String,
                         grantId: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/rooms/\(roomSegment(id))/grants"
                + "/\(roomSegment(grantId))",
            method: "DELETE"))
    }
}
