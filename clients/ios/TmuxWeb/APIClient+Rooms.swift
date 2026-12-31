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
//          {text,mentions?,reply_to?,client_msg_id?,
//           file_ids?} -> {message}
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

    enum CodingKeys: String, CodingKey { case member, pane }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        member = try? c.decode(RoomMember.self, forKey: .member)
        pane = try? c.decode(Pane.self, forKey: .pane)
    }
}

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
        let attached = fileIds.filter { !$0.isEmpty }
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
    /// granted operations, `replace` the ops being replaced.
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

    /// Chunked attachment upload. Chunks are at most 4 MiB
    /// and the file at most 32 MiB (validated before any
    /// request). `token` names the server-side upload entry:
    /// pass the same token to resume an interrupted upload,
    /// nil mints one via RoomLogic.newUploadToken. A 409
    /// carries the server's offset and the upload resumes
    /// from there; the final answer is the wrapped receipt.
    /// `progress` is called from this async context with
    /// 0...1 — hop to the main actor in the callback if the
    /// UI needs it.
    func uploadRoomFile(id: String, name: String, data: Data,
                        token: String? = nil,
                        progress: ((Double) -> Void)? = nil)
        async throws -> RoomAttachment {
        let chunkSize = Int(RoomLogic.uploadChunkBytes)
        let maxTotal = Int(RoomLogic.maxUploadBytes)
        let total = data.count
        guard total <= maxTotal else {
            throw APIError.http(0, "附件超过 32 MiB 上限")
        }
        guard !name.isEmpty else {
            throw APIError.http(0, "附件文件名为空")
        }
        let uploadToken = token ?? RoomLogic.newUploadToken()
        guard RoomLogic.isValidUploadToken(uploadToken) else {
            throw APIError.http(0, "上传 token 无效")
        }
        // subdata(in:) is 0-based; a caller slice may not be.
        let payload = data.startIndex == 0 ? data : Data(data)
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
            // offset == total sends an empty probe: a final
            // {offset: total} answer (or a 409 at total) still
            // owes us the receipt, and an empty file (total
            // 0) finishes on this same first PUT.
            let end = min(offset + chunkSize, total)
            let chunk = payload.subdata(in: offset..<end)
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
                guard !receipt.id.isEmpty else {
                    throw APIError.http(0, "上传回执缺少文件 id")
                }
                progress?(1)
                return receipt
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
    /// download=1. Never a host path.
    func roomFileData(id: String, fileId: String,
                      download: Bool = false)
        async throws -> Data {
        try await extSendData(try extRequest(
            "/api/rooms/\(roomSegment(id))/files"
                + "/\(roomSegment(fileId))",
            query: download
                ? [URLQueryItem(name: "download", value: "1")]
                : []))
    }

    /// Download (download=1) into a fresh temp directory
    /// under the sanitized basename, written atomically, for
    /// ShareLink / document handoff. The unique directory
    /// keeps a same-named earlier download intact while a
    /// share sheet still holds its URL.
    func downloadRoomFile(id: String, fileId: String,
                          name: String) async throws -> URL {
        let data = try await roomFileData(id: id, fileId: fileId,
                                          download: true)
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("tmuxweb-room-downloads",
                                    isDirectory: true)
            .appendingPathComponent(UUID().uuidString,
                                    isDirectory: true)
        try FileManager.default.createDirectory(
            at: dir, withIntermediateDirectories: true)
        let dest = dir.appendingPathComponent(
            Self.roomDownloadName(name))
        try data.write(to: dest, options: .atomic)
        return dest
    }

    func downloadRoomFile(id: String,
                          attachment: RoomAttachment)
        async throws -> URL {
        try await downloadRoomFile(id: id, fileId: attachment.id,
                                   name: attachment.name)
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
