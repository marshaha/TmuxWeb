import Foundation

// Disk cache for cold start / offline: raw server response bodies
// under Application Support/TmuxWebCache/, one JSON envelope per
// key: {savedAt: <epoch seconds>, payload: <base64 Data>}.
//
// Why raw Data: Host / Pane / TranscriptResponse / PaneSkills /
// ModelCatalog are Decodable-only, so the cache stores the exact
// response bytes and decodes on read. Callers that already hold a
// decoded value cannot re-encode it — save at the fetch site where
// the Data is still in hand (or add a Data-returning fetch beside
// the typed one).
//
// All IO is synchronous small-file work and every failure is
// silent: a cache miss is always a valid outcome.

enum OfflineCache {
    /// TTLs applied by the typed readers below.
    static let hostsTTL: TimeInterval = 6 * 60 * 60
    static let transcriptTTL: TimeInterval = 7 * 24 * 60 * 60
    static let skillsTTL: TimeInterval = 7 * 24 * 60 * 60
    static let modelsTTL: TimeInterval = 7 * 24 * 60 * 60
    /// Sidebar aux data (projects / recents / favorites / tabs /
    /// bot catalog): stale paint only, refreshed in background.
    static let sidebarTTL: TimeInterval = 7 * 24 * 60 * 60

    /// Per-server namespace, set by APIClient init from the
    /// configured baseURL. Every key is prefixed with it, so
    /// switching servers never paints another server's sidebar
    /// (clearAll on logout/switch stays as a second guard).
    private static var serverScope = ""

    /// FNV-1a over the scope string: stable across launches,
    /// no CryptoKit dependency for a filename namespace.
    static func scopeHash(_ scope: String) -> String {
        var hash: UInt64 = 0xcbf29ce484222325
        for byte in scope.utf8 {
            hash ^= UInt64(byte)
            hash = hash &* 0x100000001b3
        }
        return String(hash, radix: 16)
    }

    static func setScope(baseURL: URL, profileId: String = "") {
        let next = scopeHash(profileId + "|"
                             + baseURL.absoluteString)
        if next != serverScope {
            serverScope = next
            memoLock.lock()
            memo.removeAll()
            memoLock.unlock()
        }
    }

    private static func scoped(_ key: String) -> String {
        serverScope.isEmpty ? key : serverScope + ":" + key
    }

    /// Transcript messages kept per pane (tail only).
    static let transcriptMessageLimit = TailSwitchLogic.initialLimit
    /// Per-pane transcript cache byte budget (Web
    /// PER_TX_CHARS parity): oldest whole rows drop
    /// first; a single row over budget is not cached.
    static let transcriptByteLimit = 128 * 1024

    private struct Envelope: Codable {
        var savedAt: Double
        var payload: Data
    }

    // MARK: - generic store

    /// Store `data` under `key`, replacing any previous entry.
    static func save(_ data: Data, key: String) {
        saveFull(data, fullKey: scoped(key))
    }

    /// Store under an already-namespaced key, bypassing the
    /// global serverScope: callers that carry their own
    /// profile scope (workspace tabs) must never write
    /// through whichever profile happens to be current when
    /// an async completion lands.
    private static func saveFull(_ data: Data, fullKey: String) {
        // Write throttle: identical payload (the common poll
        // outcome) skips the disk write entirely.
        if readEnvelope(fullKey: fullKey)?.payload == data { return }
        guard let url = fileURL(forKey: fullKey) else { return }
        let envelope = Envelope(savedAt: Date().timeIntervalSince1970,
                                payload: data)
        guard let encoded = try? JSONEncoder().encode(envelope) else { return }
        try? FileManager.default.createDirectory(
            at: url.deletingLastPathComponent(),
            withIntermediateDirectories: true)
        try? encoded.write(to: url, options: [.atomic])
        memoLock.lock()
        memo[fullKey] = envelope
        memoLock.unlock()
    }

    /// Payload for `key`, or nil when absent / unreadable / older
    /// than `maxAge` seconds (expired entries are deleted).
    static func load(key: String, maxAge: TimeInterval) -> Data? {
        loadFull(fullKey: scoped(key), maxAge: maxAge)
    }

    private static func loadFull(fullKey: String,
                                 maxAge: TimeInterval) -> Data? {
        guard let envelope = readEnvelope(fullKey: fullKey)
        else { return nil }
        let age = Date().timeIntervalSince1970 - envelope.savedAt
        guard age <= maxAge else {
            removeFull(fullKey: fullKey)
            return nil
        }
        return envelope.payload
    }

    /// When `key` was saved, regardless of TTL (for "cached N min
    /// ago" labels). Nil when absent / unreadable.
    static func savedAt(key: String) -> Date? {
        readEnvelope(fullKey: scoped(key)).map {
            Date(timeIntervalSince1970: $0.savedAt)
        }
    }

    static func remove(key: String) {
        removeFull(fullKey: scoped(key))
    }

    private static func removeFull(fullKey: String) {
        memoLock.lock()
        memo[fullKey] = nil
        memoLock.unlock()
        guard let url = fileURL(forKey: fullKey) else { return }
        try? FileManager.default.removeItem(at: url)
    }

    /// Drop every cached entry (logout / server switch).
    static func clearAll() {
        memoLock.lock()
        memo.removeAll()
        memoLock.unlock()
        guard let dir = cacheDirectory() else { return }
        try? FileManager.default.removeItem(at: dir)
    }

    // MARK: - hosts

    static let hostsKey = "hosts"

    /// Cache the raw GET /api/hosts body.
    static func saveHostsData(_ data: Data) {
        save(data, key: hostsKey)
    }

    /// Last hosts list within `hostsTTL`, for first paint before
    /// the network refresh lands.
    static func cachedHosts() -> [Host]? {
        guard let data = load(key: hostsKey, maxAge: hostsTTL) else {
            return nil
        }
        return (try? JSONDecoder().decode(HostsResponse.self, from: data))?.hosts
    }

    // MARK: - transcript (per pane, tail only)

    static func transcriptKey(paneId: String) -> String {
        "transcript:\(paneId)"
    }

    /// Cache a raw transcript body, keeping only the last
    /// `transcriptMessageLimit` messages. Truncation happens on
    /// the parsed JSON (the model is Decodable-only); `signature`
    /// / `unchanged` are stripped so a later poll cannot be told
    /// "unchanged" against this shortened copy.
    /// Explicit scope (profile|baseURL): a late response for
    /// profile A landing after a switch to B must write A's
    /// entry, never B's (same rule as workspace tabs).
    static func saveTranscriptData(paneId: String, data: Data,
                                   scope: String) {
        let key = scopeHash(scope) + ":"
            + transcriptKey(paneId: paneId)
        if let bounded = truncatedTranscript(data) {
            saveFull(bounded, fullKey: key)
        } else {
            removeFull(fullKey: key)
        }
    }

    /// Persist the merged in-memory tail after an incremental
    /// append. Without this the cache only ever held the last
    /// full response, so re-entering a chat seeded yesterday's
    /// tail every time and today's messages had to reload.
    static func saveTranscriptMessages(paneId: String,
                                       messages: [ChatMessage],
                                       provider: String?,
                                       model: String?,
                                       hasMore: Bool,
                                       scope: String,
                                       sessionId: String? = nil,
                                       beforeCursor: String? = nil) {
        let tail = messages.suffix(transcriptMessageLimit)
        let rows: [[String: Any]] = tail.map { m in
            var row: [String: Any] = ["id": m.id]
            if let v = m.role { row["role"] = v }
            if let v = m.text { row["text"] = v }
            if let v = m.timestamp { row["timestamp"] = v }
            if let v = m.kind { row["kind"] = v }
            if let v = m.turnFinal { row["turn_final"] = v }
            if let v = m.failed { row["failed"] = v }
            return row
        }
        var object: [String: Any] = [
            "messages": rows,
            "has_more": TailSwitchLogic.seedHasMore(
                serverHasMore: hasMore, total: messages.count,
                kept: tail.count)]
        if let provider { object["provider"] = provider }
        if let model { object["model"] = model }
        if let sessionId { object["session_id"] = sessionId }
        // The cursor anchors at the first loaded row; it
        // stays valid only when the cache holds that row,
        // i.e. nothing was truncated away in front of it.
        if let beforeCursor, messages.count <= tail.count {
            object["before_cursor"] = beforeCursor
        }
        let key = scopeHash(scope) + ":"
            + transcriptKey(paneId: paneId)
        if let data = boundedTranscriptData(object) {
            saveFull(data, fullKey: key)
        } else {
            removeFull(fullKey: key)
        }
    }

    static func cachedTranscript(paneId: String) -> TranscriptResponse? {
        guard let data = load(key: transcriptKey(paneId: paneId),
                              maxAge: transcriptTTL) else { return nil }
        // Entries written before the byte budget (or by a
        // wider legacy read) must not seed an unbounded
        // first paint.
        guard data.count <= transcriptByteLimit,
              let resp = try? JSONDecoder().decode(
                TranscriptResponse.self, from: data),
              (resp.messages?.count ?? 0) <= transcriptMessageLimit
        else {
            remove(key: transcriptKey(paneId: paneId))
            return nil
        }
        return resp
    }

    private static func truncatedTranscript(_ data: Data) -> Data? {
        guard var object = (try? JSONSerialization.jsonObject(with: data))
                as? [String: Any] else { return nil }
        if let messages = object["messages"] as? [Any],
           messages.count > transcriptMessageLimit {
            object["messages"] = Array(messages.suffix(transcriptMessageLimit))
            object["has_more"] = true
            // The cursor anchored at a row we just dropped.
            object.removeValue(forKey: "before_cursor")
        }
        object.removeValue(forKey: "signature")
        object.removeValue(forKey: "unchanged")
        object.removeValue(forKey: "incremental")
        return boundedTranscriptData(object)
    }

    /// Serialize a transcript cache object within the
    /// byte budget, dropping oldest whole rows first
    /// (dropping rows also invalidates before_cursor).
    /// Nil when even the newest row alone is over budget.
    private static func boundedTranscriptData(
        _ object: [String: Any]) -> Data? {
        var object = object
        while true {
            guard let data = try? JSONSerialization.data(
                withJSONObject: object) else { return nil }
            if data.count <= transcriptByteLimit { return data }
            guard var messages = object["messages"] as? [Any],
                  messages.count > 1 else { return nil }
            messages.removeFirst()
            object["messages"] = messages
            object["has_more"] = true
            object.removeValue(forKey: "before_cursor")
        }
    }

    // MARK: - skills / models (per pane)

    static func skillsKey(paneId: String) -> String { "skills:\(paneId)" }
    static func modelsKey(paneId: String) -> String { "models:\(paneId)" }

    /// Cache the raw GET /api/panes/{id}/skills body.
    static func saveSkillsData(paneId: String, data: Data) {
        save(data, key: skillsKey(paneId: paneId))
    }

    static func cachedSkills(paneId: String) -> PaneSkills? {
        guard let data = load(key: skillsKey(paneId: paneId),
                              maxAge: skillsTTL) else { return nil }
        return try? JSONDecoder().decode(PaneSkills.self, from: data)
    }

    /// Cache the raw GET /api/panes/{id}/models body.
    static func saveModelsData(paneId: String, data: Data) {
        save(data, key: modelsKey(paneId: paneId))
    }

    static func cachedModels(paneId: String) -> ModelCatalog? {
        guard let data = load(key: modelsKey(paneId: paneId),
                              maxAge: modelsTTL) else { return nil }
        return try? JSONDecoder().decode(ModelCatalog.self, from: data)
    }


    // MARK: - sidebar aux (projects / recents / favorites / tabs)

    static let projectsKey = "paneProjects"
    static let roomsKey = "rooms"
    static let recentsKey = "recents"
    static let favoritesKey = "favorites"
    static let tabsKey = "workspaceTabs"
    static let botCatalogKey = "botCatalog"

    static func saveProjectsData(_ data: Data) {
        save(data, key: projectsKey)
    }

    static func cachedProjects() -> PaneProjects? {
        guard let data = load(key: projectsKey, maxAge: sidebarTTL) else {
            return nil
        }
        return try? JSONDecoder().decode(PaneProjects.self, from: data)
    }

    static func saveRoomsData(_ data: Data) {
        save(data, key: roomsKey)
    }

    /// Last room list for first paint of the 聊天室 segment;
    /// refreshed by loadAux, never trusted for the roster.
    static func cachedRooms() -> [Room]? {
        guard let data = load(key: roomsKey, maxAge: sidebarTTL) else {
            return nil
        }
        return (try? JSONDecoder()
            .decode(RoomListResponse.self, from: data))?.rooms
    }

    static func saveRecentsData(_ data: Data) {
        save(data, key: recentsKey)
    }

    static func cachedRecents() -> [HomeRecent]? {
        struct Resp: Decodable { var recent: [HomeRecent]? }
        guard let data = load(key: recentsKey, maxAge: sidebarTTL) else {
            return nil
        }
        return (try? JSONDecoder().decode(Resp.self, from: data))?.recent
    }

    static func saveFavoritesData(_ data: Data) {
        save(data, key: favoritesKey)
    }

    /// Local favorite toggle: persist without a server round-trip.
    static func saveFavorites(_ ids: Set<String>) {
        guard let data = try? JSONSerialization.data(
            withJSONObject: ["favorites": Array(ids).sorted()]) else { return }
        save(data, key: favoritesKey)
    }

    static func cachedFavorites() -> Set<String>? {
        struct Resp: Decodable { var favorites: [String]? }
        guard let data = load(key: favoritesKey, maxAge: sidebarTTL) else {
            return nil
        }
        return (try? JSONDecoder().decode(Resp.self, from: data))?
            .favorites.map { Set($0) }
    }

    /// Workspace tabs are profile-scoped explicitly, never
    /// through the global serverScope: an async completion
    /// for profile A landing after a switch to B must write
    /// A's entry (or be rejected upstream), never B's. The
    /// file key is the same hash setScope derives from
    /// "profileId|baseURL", so existing entries stay valid.
    private static func tabsFullKey(scope: String) -> String {
        scopeHash(scope) + ":" + tabsKey
    }

    /// Local tab open/close: persist without a server round-trip.
    static func saveTabs(_ tabs: [String], scope: String) {
        guard let data = try? JSONSerialization.data(
            withJSONObject: ["tabs": tabs]) else { return }
        saveFull(data, fullKey: tabsFullKey(scope: scope))
    }

    static func cachedTabs(scope: String) -> [String]? {
        struct Resp: Decodable { var tabs: [String]? }
        guard let data = loadFull(
            fullKey: tabsFullKey(scope: scope),
            maxAge: sidebarTTL) else {
            return nil
        }
        return (try? JSONDecoder().decode(Resp.self, from: data))?.tabs
    }

    static func removeTabs(scope: String) {
        removeFull(fullKey: tabsFullKey(scope: scope))
    }

    /// Bot catalog is fetched per host; entries merge into one
    /// combined {hostId: <agents response>} object so first paint
    /// needs a single read. Hosts absent from the latest sweep
    /// keep their last entry (stale paint, refreshed on poll).
    static func saveBotCatalogData(host: String, data: Data) {
        guard let fresh = (try? JSONSerialization.jsonObject(with: data))
                as? [String: Any] else { return }
        var combined: [String: Any] = [:]
        if let existing = load(key: botCatalogKey, maxAge: sidebarTTL),
           let parsed = (try? JSONSerialization.jsonObject(with: existing))
               as? [String: Any] {
            combined = parsed
        }
        combined[host] = fresh
        guard let merged = try? JSONSerialization.data(
            withJSONObject: combined) else { return }
        save(merged, key: botCatalogKey)
    }

    /// "hostId/botId" -> BotInfo, the shape PaneListView keeps.
    static func cachedBotCatalog() -> [String: BotInfo] {
        guard let data = load(key: botCatalogKey, maxAge: sidebarTTL),
              let combined = (try? JSONSerialization.jsonObject(with: data))
                  as? [String: Any] else { return [:] }
        var catalog: [String: BotInfo] = [:]
        for (host, value) in combined {
            guard let hostData = try? JSONSerialization.data(
                    withJSONObject: value),
                  let agents = try? JSONDecoder().decode(
                    HostAgents.self, from: hostData) else { continue }
            for bot in agents.bots {
                catalog[host + "/" + bot.id] = bot
            }
        }
        return catalog
    }

    /// Newest sidebar cache stamp, for the 离线缓存 label.
    static func sidebarSavedAt() -> Date? {
        [hostsKey, projectsKey, roomsKey, recentsKey, favoritesKey,
         tabsKey, botCatalogKey].compactMap { savedAt(key: $0) }.max()
    }

    // MARK: - files

    // In-memory memo: SwiftUI re-evaluates @State default
    // expressions on every View construction (sidebar drag =
    // 60-120/s), each previously re-reading + re-decoding up to
    // 12 cache files on the main thread. Envelope hits are now
    // dictionary lookups; save/remove keep the memo coherent.
    private static var memo: [String: Envelope] = [:]
    private static let memoLock = NSLock()

    private static func readEnvelope(fullKey: String) -> Envelope? {
        memoLock.lock()
        let hit = memo[fullKey]
        memoLock.unlock()
        if let hit { return hit }
        guard let url = fileURL(forKey: fullKey),
              let data = try? Data(contentsOf: url),
              let envelope = try? JSONDecoder().decode(
                Envelope.self, from: data) else { return nil }
        memoLock.lock()
        if memo.count > 64 { memo.removeAll() }
        memo[fullKey] = envelope
        memoLock.unlock()
        return envelope
    }

    private static func cacheDirectory() -> URL? {
        FileManager.default.urls(for: .applicationSupportDirectory,
                                 in: .userDomainMask).first?
            .appendingPathComponent("TmuxWebCache", isDirectory: true)
    }

    /// Key as a safe filename: pane ids carry `%` and `~`
    /// (`host~%12`), so everything outside [A-Za-z0-9-_] is
    /// percent-encoded.
    private static func fileURL(forKey key: String) -> URL? {
        guard !key.isEmpty, let dir = cacheDirectory() else { return nil }
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-_")
        let name = key.addingPercentEncoding(withAllowedCharacters: allowed)
            ?? key
        return dir.appendingPathComponent(name + ".json")
    }
}
