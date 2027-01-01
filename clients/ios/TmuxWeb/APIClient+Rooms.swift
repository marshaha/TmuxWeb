import CryptoKit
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
//   POST   /api/rooms/{id}/members
//          {target,expected_bot_id?,full_access?,child_once?,
//           role_prompt?} -> {member,dedicated_chat?,setup?,
//           setup_error?}
//   POST   /api/rooms/{id}/members/brief
//          {member_ref,prompt,client_msg_id,authorize}
//          -> {message}
//   POST   /api/rooms/{id}/members/remove {target}
//   POST   /api/rooms/{id}/messages
//          {text,mentions?,reply_to?,client_msg_id?,
//           file_ids?} -> {message}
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
//   POST   /api/rooms/{id}/access {member_ref,ops,replace}
//          -> {grant:{grant_id,member_ref,ops,managed,active}}
//             Managed access only: grants are server-held and
//             no token is ever issued to (or shown by) the
//             client. There is no manual POST /grants.
//   GET    /api/rooms/{id}/grants[?active_only=true]
//          -> {grants:[RoomGrant]}
//   DELETE /api/rooms/{id}/grants/{grant_id}
//   POST   /api/rooms/{id}/avatar {member_ref,avatar}
//          (empty avatar resets to the default)
//   PUT    /api/rooms/{id}/uploads/{token}
//          ?name=&offset=&total=  (raw chunk, <= 4 MiB,
//          total <= 32 MiB; token 24-32 lowercase hex)
//          -> {offset} intermediate, 409 {offset} resume,
//             {receipt:{id,name,size,sha256}} when complete
//   GET    /api/rooms/{id}/files/{file_id}[?download=1]
//          -> raw bytes (preview inline; download=1 for the
//             save/share copy). File ids only — the client
//             never sees or sends a host filesystem path.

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
    var hasMore: Bool = false
    var nextBefore: Int?

    enum CodingKeys: String, CodingKey {
        case messages
        case lastSeq = "last_seq"
        case hasMore = "has_more"
        case nextBefore = "next_before"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        messages = (try? c.decode([RoomMessage].self,
                                  forKey: .messages)) ?? []
        lastSeq = c.flexibleInt(forKey: .lastSeq)
        hasMore = (try? c.decode(Bool.self, forKey: .hasMore))
            ?? false
        nextBefore = c.flexibleInt(forKey: .nextBefore)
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
    /// 0.236: joined through a Bot profile's room-dedicated
    /// Chat. 0.235: setup = role brief queued, setupError =
    /// membership landed but the brief did not (retry from
    /// the member row, never re-create).
    var dedicatedChat: Bool?
    var setup: Bool?
    var setupError: String?

    enum CodingKeys: String, CodingKey {
        case member, pane, setup
        case dedicatedChat = "dedicated_chat"
        case setupError = "setup_error"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        member = try? c.decode(RoomMember.self, forKey: .member)
        pane = try? c.decode(Pane.self, forKey: .pane)
        dedicatedChat = c.flexibleBool(forKey: .dedicatedChat)
        // setup is {message} on the brief route and a bool
        // flag on join/create; accept either spelling.
        setup = c.flexibleBool(forKey: .setup)
            ?? ((try? c.decode(RoomSendResponse.self,
                               forKey: .setup)) != nil
                ? true : nil)
        setupError = c.flexibleString(forKey: .setupError)
    }
}

/// POST /members answer: same join fields, no pane.
typealias RoomJoinResponse = RoomHarnessResponse

/// POST /access -> {grant:{grant_id,member_ref,ops,managed,
/// active}}. Managed grants carry no token, ever.
struct RoomAccessResponse: Decodable {
    var grant: RoomGrant?

    enum CodingKeys: String, CodingKey { case grant }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        grant = try? c.decode(RoomGrant.self, forKey: .grant)
    }
}

/// PUT /uploads/{token} answer: {offset} while bytes are
/// still missing (also the 409 resume body), and the final
/// {receipt:{id,name,size,sha256}} — receipt wrapped, never
/// a bare attachment.
struct RoomUploadResponse: Decodable {
    var receipt: RoomAttachment?
    var offset: Int?

    enum CodingKeys: String, CodingKey { case receipt, offset }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        receipt = try? c.decode(RoomAttachment.self,
                                forKey: .receipt)
        offset = c.flexibleInt(forKey: .offset)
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
    /// Mention-only wake is server-enforced; settings are
    /// not sent by the settings UI at all.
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

    /// Join a pane, or a Bot profile (target pane carries
    /// bot_chat; expectedBotId pins the profile so a pane
    /// reused by another Bot 409s instead of misjoining).
    /// An ordinary pane sends expected_bot_id="" exactly
    /// like Web, so a plain→Bot rebind between listing and
    /// joining also 409s instead of silently joining the
    /// Bot. fullAccess/childOnce only ride a Bot join (the
    /// server 422s them for a plain pane); rolePrompt is
    /// the join-time brief + roster setup turn.
    @discardableResult
    func addRoomMember(id: String, target: String,
                       expectedBotId: String? = nil,
                       fullAccess: Bool = false,
                       childOnce: Bool = false,
                       rolePrompt: String? = nil)
        async throws -> RoomJoinResponse {
        var body: [String: Any] = [
            "target": target,
            "expected_bot_id": expectedBotId ?? "",
        ]
        if let expectedBotId, !expectedBotId.isEmpty {
            body["full_access"] = fullAccess
            if childOnce { body["child_once"] = true }
        }
        if let rolePrompt, !rolePrompt.isEmpty {
            body["role_prompt"] = rolePrompt
        }
        return try await twSend(try twRequest(
            "/api/rooms/\(roomSegment(id))/members",
            method: "POST", jsonBody: body))
    }

    /// Assign a role brief (+ current roster) to an existing
    /// joined member. authorize installs basic read/send
    /// (observer: read only) when no grant exists yet;
    /// existing grants are never replaced. clientMsgId is
    /// minted once per prompt intent and reused on retry.
    @discardableResult
    func assignRoomBrief(id: String, memberRef: String,
                         prompt: String, clientMsgId: String,
                         authorize: Bool = true)
        async throws -> RoomMessage? {
        let resp: RoomSendResponse = try await twSend(
            try twRequest(
                "/api/rooms/\(roomSegment(id))/members/brief",
                method: "POST",
                jsonBody: ["member_ref": memberRef,
                           "prompt": prompt,
                           "client_msg_id": clientMsgId,
                           "authorize": authorize]))
        return resp.message
    }

    /// `target` is the server's own member_ref, echoed
    /// verbatim (add-side target is the pane id, Bot chats
    /// included — see RoomLogic.paneTarget).
    func removeRoomMember(id: String, target: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/rooms/\(roomSegment(id))/members/remove",
            method: "POST", jsonBody: ["target": target]))
    }

    /// Owner role appointment (coordinator/member/observer).
    func setRoomMemberRole(id: String, target: String,
                           role: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/rooms/\(roomSegment(id))/members/role",
            method: "POST",
            jsonBody: ["target": target, "role": role]))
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

    /// Bounded newest page: the initial load, never a walk
    /// from seq 0.
    func roomLatestMessages(id: String, limit: Int = 100)
        async throws -> RoomMessagesResponse {
        try await twSend(try twRequest(
            "/api/rooms/\(roomSegment(id))/messages",
            query: [URLQueryItem(name: "latest", value: "1"),
                    URLQueryItem(name: "limit",
                                 value: String(limit))]))
    }

    /// Page before a seq (history beyond the latest page).
    func roomMessagesBefore(id: String, beforeSeq: Int,
                            limit: Int = 100)
        async throws -> RoomMessagesResponse {
        try await twSend(try twRequest(
            "/api/rooms/\(roomSegment(id))/messages",
            query: [URLQueryItem(name: "before_seq",
                                 value: String(beforeSeq)),
                    URLQueryItem(name: "limit",
                                 value: String(limit))]))
    }

    /// Re-read specific seqs: delivery-state refresh,
    /// independent of the contiguous read cursor.
    func roomMessagesBySeqs(id: String, seqs: [Int])
        async throws -> RoomMessagesResponse {
        try await twSend(try twRequest(
            "/api/rooms/\(roomSegment(id))/messages",
            query: [URLQueryItem(
                name: "seqs",
                value: seqs.map(String.init)
                    .joined(separator: ","))]))
    }

    /// `clientMsgId` is minted once per send attempt and
    /// reused on retry, so a lost response cannot double-post
    /// (same discipline as the bot-chat chat_id). `fileIds`
    /// are upload receipt ids; the key rides only when at
    /// least one non-empty id is attached.
    func sendRoomMessage(id: String, text: String,
                         mentions: [String] = [],
                         replyTo: Int? = nil,
                         clientMsgId: String,
                         fileIds: [String] = [])
        async throws -> RoomMessage? {
        var body: [String: Any] = [
            "text": text,
            "client_msg_id": clientMsgId,
        ]
        if !mentions.isEmpty { body["mentions"] = mentions }
        if let replyTo { body["reply_to"] = replyTo }
        // Only validated 32-hex receipt ids may ride a send;
        // an invalid id fails the send instead of shipping
        // (or silently dropping) a bad attachment reference.
        guard let attached = RoomLogic.sendableFileIds(fileIds)
        else {
            throw APIError.http(0, "附件回执无效，已阻止发送")
        }
        if !attached.isEmpty { body["file_ids"] = attached }
        let resp: RoomSendResponse = try await twSend(try twRequest(
            "/api/rooms/\(roomSegment(id))/messages",
            method: "POST", jsonBody: body))
        return resp.message
    }

    /// `idempotencyKey` is minted once per create intent
    /// and reused on retry with the same fields, so a lost
    /// response cannot create a second harness.
    func createRoomHarness(id: String, agent: String,
                           name: String? = nil,
                           path: String? = nil,
                           host: String? = nil,
                           botId: String? = nil,
                           botName: String? = nil,
                           role: String? = nil,
                           fullAccess: Bool = false,
                           childOnce: Bool = false,
                           rolePrompt: String? = nil,
                           idempotencyKey: String)
        async throws -> RoomHarnessResponse {
        var body: [String: Any] = [
            "agent": agent,
            "idempotency_key": idempotencyKey,
        ]
        if let name, !name.isEmpty { body["name"] = name }
        if let path, !path.isEmpty { body["path"] = path }
        if let host, !host.isEmpty { body["host"] = host }
        if let botId, !botId.isEmpty { body["bot_id"] = botId }
        if let botName, !botName.isEmpty {
            body["bot_name"] = botName
        }
        if let role, !role.isEmpty { body["role"] = role }
        body["full_access"] = fullAccess
        if childOnce { body["child_once"] = true }
        if let rolePrompt, !rolePrompt.isEmpty {
            body["role_prompt"] = rolePrompt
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

    /// Set a member's managed access (owner): `ops` are the
    /// granted operations, `replace` is the set of active
    /// grant IDs being replaced (not ops).
    /// The server holds the credential — the answer is the
    /// managed grant row only, with no token to show, copy,
    /// or persist. No legacy POST /grants fallback: a host
    /// without /access fails the call.
    func updateRoomAccess(id: String, memberRef: String,
                          ops: [String] = [],
                          replace: [String] = [])
        async throws -> RoomGrant {
        let resp: RoomAccessResponse = try await twSend(
            try twRequest(
                "/api/rooms/\(roomSegment(id))/access",
                method: "POST",
                jsonBody: ["member_ref": memberRef,
                           "ops": ops,
                           "replace": replace]))
        guard let grant = resp.grant else {
            throw APIError.http(0, "房间权限响应缺少 grant")
        }
        return grant
    }

    /// Grants for the room; active only unless the caller
    /// asks for the full (revoked-included) list.
    func roomGrants(id: String, activeOnly: Bool = true)
        async throws -> [RoomGrant] {
        let query = activeOnly
            ? [URLQueryItem(name: "active_only", value: "true")]
            : []
        let resp: RoomGrantsResponse = try await twSend(
            try twRequest(
                "/api/rooms/\(roomSegment(id))/grants",
                query: query))
        return resp.grants
    }

    func revokeRoomGrant(id: String,
                         grantId: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/rooms/\(roomSegment(id))/grants"
                + "/\(roomSegment(grantId))",
            method: "DELETE"))
    }

    /// Set a member's room avatar (preset id from
    /// RoomLogic's presets); empty resets to the default.
    func setRoomAvatar(id: String, memberRef: String,
                       avatar: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/rooms/\(roomSegment(id))/avatar",
            method: "POST",
            jsonBody: ["member_ref": memberRef,
                       "avatar": avatar]))
    }

    /// Streaming SHA-256 of a local file in bounded reads
    /// (never the whole file in memory), cancellation-aware.
    /// Nonisolated async: runs off the main actor.
    static func roomFileSHA256(_ url: URL) async throws
        -> String {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        var hasher = SHA256()
        while true {
            try Task.checkCancellation()
            let chunk = try handle.read(
                upToCount: 1024 * 1024) ?? Data()
            if chunk.isEmpty { break }
            hasher.update(data: chunk)
        }
        return hasher.finalize()
            .map { String(format: "%02x", $0) }.joined()
    }

    static func roomDataSHA256(_ data: Data) -> String {
        SHA256.hash(data: data)
            .map { String(format: "%02x", $0) }.joined()
    }

    /// Chunked, file-based attachment upload. The file is
    /// hashed by streaming bounded reads, then sent in
    /// chunks read from disk on demand — the whole file is
    /// never loaded into memory, and this nonisolated async
    /// work runs off the main actor. Chunks are at most
    /// 4 MiB and the file at most 32 MiB (validated from
    /// file metadata before any request; an empty file
    /// completes on the offset-zero probe). `token` names
    /// the server-side upload entry: pass the same token to
    /// resume an interrupted upload, nil mints one via
    /// RoomLogic.newUploadToken. A 409 carries the server's
    /// offset and the upload resumes from there. The final
    /// wrapped receipt is accepted only with a valid 32-hex
    /// id, the exact byte count and a SHA-256 matching the
    /// local file; a missing/mismatched receipt throws and
    /// its id is never returned for sending. `progress` is
    /// called from this async context with 0...1 — hop to
    /// the main actor in the callback if the UI needs it.
    func uploadRoomFile(id: String, name: String,
                        fileURL: URL,
                        token: String? = nil,
                        progress: ((Double) -> Void)? = nil)
        async throws -> RoomAttachment {
        let chunkSize = Int(RoomLogic.uploadChunkBytes)
        let attrs = try FileManager.default
            .attributesOfItem(atPath: fileURL.path)
        let total64 = (attrs[.size] as? NSNumber)?.int64Value
            ?? -1
        guard total64 >= 0,
              total64 <= RoomLogic.maxUploadBytes else {
            throw APIError.http(0, "附件超过 32 MiB 上限")
        }
        let total = Int(total64)
        guard !name.isEmpty else {
            throw APIError.http(0, "附件文件名为空")
        }
        let uploadToken = token ?? RoomLogic.newUploadToken()
        guard RoomLogic.isValidUploadToken(uploadToken) else {
            throw APIError.http(0, "上传 token 无效")
        }
        let expectedDigest = try await Self.roomFileSHA256(
            fileURL)
        let handle = try FileHandle(forReadingFrom: fileURL)
        defer { try? handle.close() }
        var offset = 0
        var conflictOffset: Int?
        var conflictRepeats = 0
        // 8 full chunks at the cap, plus resume/probe slack;
        // a server that keeps moving the offset cannot loop
        // this forever.
        let maxIterations = 32
            + (total + chunkSize - 1) / chunkSize * 4
        progress?(0)
        for _ in 0..<maxIterations {
            try Task.checkCancellation()
            // offset == total sends an empty probe: a final
            // {offset: total} answer (or a 409 at total) still
            // owes us the receipt, and an empty file (total
            // 0) finishes on this same first PUT.
            let end = min(offset + chunkSize, total)
            try handle.seek(toOffset: UInt64(offset))
            let chunk = end > offset
                ? try handle.read(upToCount: end - offset)
                    ?? Data()
                : Data()
            guard chunk.count == end - offset else {
                throw APIError.http(0, "附件文件读取不完整")
            }
            let req = try extRequest(
                "/api/rooms/\(roomSegment(id))/uploads/\(uploadToken)",
                method: "PUT",
                query: [URLQueryItem(name: "name", value: name),
                        URLQueryItem(name: "offset",
                                     value: String(offset)),
                        URLQueryItem(name: "total",
                                     value: String(total))],
                rawBody: chunk)
            // Raw response, not extSend: a 409's body carries
            // the resume offset extSend would throw away.
            let (respData, response) = try await APIClient
                .loggedData(extSession, req)
            let status = (response as? HTTPURLResponse)?
                .statusCode ?? 0
            if status == 409 {
                let serverOffset = (try? JSONDecoder().decode(
                    RoomUploadResponse.self, from: respData))?
                    .offset
                guard let serverOffset,
                      (0...total).contains(serverOffset) else {
                    try extCheck(response, data: respData)
                    throw APIError.http(409, "上传偏移冲突")
                }
                if serverOffset == conflictOffset {
                    conflictRepeats += 1
                } else {
                    conflictOffset = serverOffset
                    conflictRepeats = 1
                }
                // Same conflict offset again after resending
                // from it: no progress, stop instead of
                // hammering the same chunk.
                guard conflictRepeats < 3 else {
                    throw APIError.http(
                        409,
                        "上传偏移反复冲突（\(serverOffset)），已停止重试")
                }
                offset = serverOffset
                if total > 0 {
                    progress?(Double(offset) / Double(total))
                }
                continue
            }
            try extCheck(response, data: respData)
            guard let answer = try? JSONDecoder().decode(
                RoomUploadResponse.self, from: respData) else {
                throw APIError.http(0, "上传响应无法解析")
            }
            if let receipt = answer.receipt {
                switch RoomLogic.validateReceipt(
                    receipt, expectedSize: total64,
                    expectedSHA256: expectedDigest) {
                case .ok:
                    progress?(1)
                    return receipt
                case .invalidId:
                    throw APIError.http(
                        0, "上传回执文件 id 无效，已拒绝")
                case .sizeMismatch:
                    throw APIError.http(
                        0, "上传回执大小与本地文件不一致，已拒绝")
                case .missingDigest:
                    throw APIError.http(
                        0, "上传回执缺少 SHA-256，已拒绝")
                case .digestMismatch:
                    throw APIError.http(
                        0, "上传回执 SHA-256 与本地文件不一致，已拒绝")
                }
            }
            guard let next = answer.offset else {
                throw APIError.http(0, "上传响应缺少 receipt/offset")
            }
            // Monotonic and in bounds: a partial accept
            // resumes inside the chunk, an ack past it
            // resumes where the server actually is, and
            // next == total loops once more as the empty
            // receipt probe above.
            guard next > offset, next <= total else {
                throw APIError.http(
                    0,
                    "上传响应偏移无效（\(offset) -> \(next)/\(total)）")
            }
            offset = next
            conflictOffset = nil
            conflictRepeats = 0
            if total > 0 {
                progress?(Double(offset) / Double(total))
            }
        }
        throw APIError.http(0, "上传多次重试仍未完成")
    }

    /// Raw attachment bytes by file id. Preview loads inline
    /// (download false); the save/share copy asks for
    /// download=1. Never a host path. The id must be a valid
    /// 32-hex file id before any request, and when the
    /// caller passes the message's attachment metadata the
    /// bytes are verified against its size/SHA-256.
    func roomFileData(id: String, fileId: String,
                      expected: RoomAttachment? = nil,
                      download: Bool = false)
        async throws -> Data {
        guard RoomLogic.isValidRoomFileId(fileId) else {
            throw APIError.http(0, "附件文件 id 无效")
        }
        let data = try await extSendData(try extRequest(
            "/api/rooms/\(roomSegment(id))/files"
                + "/\(roomSegment(fileId))",
            query: download
                ? [URLQueryItem(name: "download", value: "1")]
                : []))
        if let expected {
            let digest = expected.sha256 == nil
                ? nil : Self.roomDataSHA256(data)
            guard RoomLogic.downloadMatchesMetadata(
                size: expected.size, sha256: expected.sha256,
                byteCount: Int64(data.count), digest: digest)
            else {
                throw APIError.http(
                    0, "附件下载与消息记录的大小/SHA-256 不一致")
            }
        }
        return data
    }

    /// Download (download=1) streamed to a fresh temp
    /// directory under the sanitized basename, for ShareLink
    /// / document handoff — bytes land on disk via URLSession
    /// download, never as one in-memory Data. When metadata
    /// is known the file is verified (exact size, streaming
    /// SHA-256) before it is handed out; a mismatch deletes
    /// the download and throws. The unique directory keeps a
    /// same-named earlier download intact while a share
    /// sheet still holds its URL.
    func downloadRoomFile(id: String, fileId: String,
                          name: String,
                          expected: RoomAttachment? = nil)
        async throws -> URL {
        guard RoomLogic.isValidRoomFileId(fileId) else {
            throw APIError.http(0, "附件文件 id 无效")
        }
        let req = try extRequest(
            "/api/rooms/\(roomSegment(id))/files"
                + "/\(roomSegment(fileId))",
            query: [URLQueryItem(name: "download", value: "1")])
        let (tempURL, response) = try await extSession
            .download(for: req)
        let status = (response as? HTTPURLResponse)?
            .statusCode ?? 0
        guard (200..<300).contains(status) else {
            try? FileManager.default.removeItem(at: tempURL)
            if status == 401 { throw APIError.unauthorized }
            throw APIError.http(status, "附件下载失败")
        }
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("tmuxweb-room-downloads",
                                    isDirectory: true)
            .appendingPathComponent(UUID().uuidString,
                                    isDirectory: true)
        do {
            try FileManager.default.createDirectory(
                at: dir, withIntermediateDirectories: true)
            let dest = dir.appendingPathComponent(
                Self.roomDownloadName(name))
            try FileManager.default.moveItem(
                at: tempURL, to: dest)
            if let expected,
               expected.size != nil || expected.sha256 != nil {
                let attrs = try FileManager.default
                    .attributesOfItem(atPath: dest.path)
                let byteCount = (attrs[.size] as? NSNumber)?
                    .int64Value ?? -1
                let digest = expected.sha256 == nil
                    ? nil
                    : try await Self.roomFileSHA256(dest)
                guard RoomLogic.downloadMatchesMetadata(
                    size: expected.size,
                    sha256: expected.sha256,
                    byteCount: byteCount, digest: digest)
                else {
                    throw APIError.http(
                        0,
                        "附件下载与消息记录的大小/SHA-256 不一致")
                }
            }
            return dest
        } catch {
            try? FileManager.default.removeItem(at: tempURL)
            try? FileManager.default.removeItem(at: dir)
            throw error
        }
    }

    func downloadRoomFile(id: String,
                          attachment: RoomAttachment)
        async throws -> URL {
        try await downloadRoomFile(id: id, fileId: attachment.id,
                                   name: attachment.name,
                                   expected: attachment)
    }

    /// Basename only, no separators/control characters, and
    /// short enough for the filesystem; anything unusable
    /// falls back to "file".
    private static func roomDownloadName(_ name: String) -> String {
        var base = (name as NSString).lastPathComponent
            .replacingOccurrences(of: "\\", with: "_")
        var scalars = String.UnicodeScalarView()
        scalars.append(contentsOf: base.unicodeScalars.filter {
            !CharacterSet.controlCharacters.contains($0)
                && $0 != ":" && $0 != "/"
        })
        base = String(scalars)
        base = base.trimmingCharacters(in: .whitespaces)
        if base.isEmpty || base == "." || base == ".." {
            return "file"
        }
        if base.utf8.count > 200 {
            let ext = (base as NSString).pathExtension
            let suffix = ext.isEmpty || ext.utf8.count > 32
                ? "" : "." + ext
            var stem = suffix.isEmpty
                ? base
                : (base as NSString).deletingPathExtension
            while stem.utf8.count + suffix.utf8.count > 200,
                  !stem.isEmpty {
                stem.removeLast()
            }
            base = stem + suffix
            if base.isEmpty || base == "." || base == ".." {
                return "file"
            }
        }
        return base
    }
}
