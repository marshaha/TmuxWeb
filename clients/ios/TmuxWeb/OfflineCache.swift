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
            memoOrder.removeAll()
            memoBytes = 0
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

    /// Hard serialized-envelope cap for generic entries
    /// (hosts/skills/models/sidebar). Transcript entries
    /// are stricter (256 KiB) and isolated below.
    static let genericEnvelopeByteLimit = 2 * 1024 * 1024
    static let memoMaxEntries = 32
    static let memoMaxBytes = 4 * 1024 * 1024

    /// Store `data` under `key`, replacing any previous entry.
    static func save(_ data: Data, key: String) {
        saveFull(data, fullKey: scoped(key))
    }

    /// Store under an already-namespaced key, bypassing the
    /// global serverScope: callers that carry their own
    /// profile scope (workspace tabs) must never write
    /// through whichever profile happens to be current when
    /// an async completion lands.
    private static func saveFull(
        _ data: Data, fullKey: String,
        maxEnvelopeBytes: Int = genericEnvelopeByteLimit) {
        // Envelope overhead (base64 + JSON) counts: an
        // entry that cannot be read back under the cap
        // is never written.
        guard TranscriptCacheLogic.envelopeBytes(
                payloadBytes: data.count) <= maxEnvelopeBytes
        else { return }
        // Write throttle: identical payload (the common poll
        // outcome) skips the disk write entirely.
        if readEnvelope(fullKey: fullKey,
                        maxEnvelopeBytes: maxEnvelopeBytes)?
            .payload == data { return }
        guard let url = fileURL(forKey: fullKey) else { return }
        let envelope = Envelope(savedAt: Date().timeIntervalSince1970,
                                payload: data)
        guard let encoded = try? JSONEncoder().encode(envelope),
              encoded.count <= maxEnvelopeBytes else { return }
        try? FileManager.default.createDirectory(
            at: url.deletingLastPathComponent(),
            withIntermediateDirectories: true)
        try? encoded.write(to: url, options: [.atomic])
        memoStore(fullKey: fullKey, envelope: envelope)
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
        memoRemove(fullKey: fullKey)
        guard let url = fileURL(forKey: fullKey) else { return }
        try? FileManager.default.removeItem(at: url)
    }

    /// Drop every cached entry (logout / server switch).
    /// Transcript files live in a subdir of the same root,
    /// so one removal clears both; drafts/pending live
    /// outside OfflineCache and are untouched.
    ///
    /// Ordering (#227 review): bump the logout epoch
    /// first so queued saves minted before this call
    /// drop themselves, delete synchronously for the
    /// common case, then enqueue a transcript purge on
    /// the same serial writer queue — a save already
    /// past its generation check and still encoding
    /// finishes before that purge runs, so it cannot
    /// rebuild logged-out data behind the deletion.
    /// Nothing waits on the queue: main never blocks on
    /// an in-flight encode. Saves minted after this
    /// call enqueue behind the purge and survive.
    static func clearAll() {
        // Epoch bump + purge enqueue are atomic against
        // mint/save-enqueue (same lock): a save is either
        // minted before the epoch (stale, purge behind
        // it) or enqueued behind the purge (survives).
        generationLock.lock()
        transcriptGate.invalidateAll()
        transcriptQueue.async {
            if let dir = transcriptDirectory() {
                try? FileManager.default.removeItem(at: dir)
            }
        }
        generationLock.unlock()
        memoLock.lock()
        memo.removeAll()
        memoOrder.removeAll()
        memoBytes = 0
        memoLock.unlock()
        if let dir = cacheDirectory() {
            try? FileManager.default.removeItem(at: dir)
        }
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

    // MARK: - transcript (isolated, tail only, bounded)

    /// Explicit write identity: profile + server scope the
    /// file, host/pane/native-session validate the seed
    /// and gate the writer generation. Nothing reads the
    /// ambient serverScope on the write path.
    struct TranscriptIdentity: Equatable {
        var profileId: String
        var server: String
        var hostId: String
        var paneId: String
        var sessionId: String?
        /// Pane-reuse fingerprint (panePid discriminates a
        /// recycled pane id; host/session/window/command
        /// corroborate when pid is absent).
        var fingerprint: [String: String]

        var fileKey: String {
            OfflineCache.scopeHash(profileId + "|" + server)
                + ":transcript:" + paneId
        }
    }

    static func transcriptKey(paneId: String) -> String {
        "transcript:\(paneId)"
    }

    // Single serialized writer: every transcript save and
    // purge runs on this queue in enqueue order, and each
    // save carries the generation minted at adoption time.
    // A stale save executing after a newer save or a purge
    // sees a moved generation and drops itself.
    private static let transcriptQueue = DispatchQueue(
        label: "tmuxweb.transcript-cache", qos: .utility)
    /// Generations + logout epoch (clearAll invalidates
    /// every mint so far; see TranscriptCacheLogic).
    private static var transcriptGate =
        TranscriptCacheLogic.WriteGate()
    private static let generationLock = NSLock()

    /// Mint the write generation for an adopted response.
    /// Call synchronously when the response is adopted.
    static func nextTranscriptGeneration(
        identity: TranscriptIdentity) -> Int {
        generationLock.lock()
        defer { generationLock.unlock() }
        return transcriptGate.mint(key: identity.fileKey)
    }

    private static func isCurrentGeneration(
        identity: TranscriptIdentity, generation: Int) -> Bool {
        generationLock.lock()
        defer { generationLock.unlock() }
        return transcriptGate.isCurrent(
            key: identity.fileKey, generation: generation)
    }

    /// Persist the adopted tail (caller passes at most the
    /// last 40 rows plus the total count). Only ever
    /// called after validation/merge — unchanged or
    /// ignored responses never reach here.
    static func saveTranscriptTail(
        identity: TranscriptIdentity,
        tail: [ChatMessage],
        totalCount: Int,
        provider: String?,
        model: String?,
        hasMore: Bool,
        beforeCursor: String?,
        generation: Int) {
        let rows = Array(tail.suffix(transcriptMessageLimit))
        // Enqueue under the generation lock so clearAll's
        // epoch+purge cannot interleave between a mint
        // and its save landing on the writer queue.
        generationLock.lock()
        transcriptQueue.async {
            guard isCurrentGeneration(identity: identity,
                                      generation: generation)
            else { return }
            guard let url = transcriptFileURL(
                    fullKey: identity.fileKey) else { return }
            guard let payload = boundedTranscriptPayload(
                    identity: identity, rows: rows,
                    totalCount: totalCount, provider: provider,
                    model: model, hasMore: hasMore,
                    beforeCursor: beforeCursor) else {
                // Nothing cacheable (oversize/binary tail):
                // drop any older seed for this pane.
                try? FileManager.default.removeItem(at: url)
                pruneTranscripts(keeping: nil)
                return
            }
            let envelope = Envelope(
                savedAt: Date().timeIntervalSince1970,
                payload: payload)
            guard let encoded = try? JSONEncoder().encode(envelope),
                  encoded.count
                    <= TranscriptCacheLogic.maxEnvelopeBytes
            else { return }
            // Re-check after encoding: a logout epoch bump
            // during the encode drops the write here; the
            // ordered purge in clearAll covers the rest.
            guard isCurrentGeneration(identity: identity,
                                      generation: generation)
            else { return }
            try? FileManager.default.createDirectory(
                at: url.deletingLastPathComponent(),
                withIntermediateDirectories: true)
            try? encoded.write(to: url, options: [.atomic])
            pruneTranscripts(keeping: url.lastPathComponent)
        }
        generationLock.unlock()
    }

    /// Authoritative-empty / logout purge: bump the
    /// generation synchronously (queued older saves drop
    /// themselves) and remove on the same serial queue.
    static func purgeTranscript(identity: TranscriptIdentity) {
        _ = nextTranscriptGeneration(identity: identity)
        transcriptQueue.async {
            if let url = transcriptFileURL(
                fullKey: identity.fileKey) {
                try? FileManager.default.removeItem(at: url)
            }
        }
    }

    /// Seed read: size-preflighted, TTL-checked, identity-
    /// validated. A recycled pane (pid/host/session moved)
    /// never paints the previous occupant's tail.
    static func cachedTranscript(
        identity: TranscriptIdentity) -> TranscriptResponse? {
        pruneLegacyTranscripts()
        guard let url = transcriptFileURL(
                fullKey: identity.fileKey),
              let envelope = readEnvelope(
                  url: url,
                  maxEnvelopeBytes:
                    TranscriptCacheLogic.maxEnvelopeBytes)
        else { return nil }
        let age = Date().timeIntervalSince1970 - envelope.savedAt
        guard age <= transcriptTTL,
              envelope.payload.count <= transcriptByteLimit,
              let object = (try? JSONSerialization.jsonObject(
                  with: envelope.payload)) as? [String: Any],
              let resp = try? JSONDecoder().decode(
                  TranscriptResponse.self, from: envelope.payload),
              (resp.messages?.count ?? 0)
                <= transcriptMessageLimit
        else {
            try? FileManager.default.removeItem(at: url)
            return nil
        }
        let cachedIdentity =
            (object["_identity"] as? [String: Any])?
                .compactMapValues { $0 as? String } ?? [:]
        guard TranscriptCacheLogic.identityMatches(
                cached: cachedIdentity,
                current: identity.fingerprint)
        else {
            try? FileManager.default.removeItem(at: url)
            return nil
        }
        return resp
    }

    /// Assemble the payload incrementally: each row is
    /// serialized exactly once and byte-accounted from
    /// the newest end; oldest rows drop whole, inline
    /// binary stops the walk, and before_cursor survives
    /// only when its anchor row is kept.
    private static func boundedTranscriptPayload(
        identity: TranscriptIdentity,
        rows: [ChatMessage],
        totalCount: Int,
        provider: String?,
        model: String?,
        hasMore: Bool,
        beforeCursor: String?) -> Data? {
        var head: [String: Any] = [
            "_identity": identity.fingerprint]
        if let provider { head["provider"] = provider }
        if let model { head["model"] = model }
        if let sessionId = identity.sessionId {
            head["session_id"] = sessionId
        }
        guard let headData = try? JSONSerialization.data(
                withJSONObject: head),
              headData.count > 1 else { return nil }
        // {"_identity":...,"messages":[
        var prefix = Data(headData.dropLast())
        prefix.append(Data(",\"messages\":[".utf8))
        let suffixReserve = 48  // ],"has_more":true} + cursor
        var fragments: [Data] = []
        var bytes = prefix.count + suffixReserve
        var kept = 0
        for message in rows.reversed() {
            if let text = message.text,
               TranscriptCacheLogic.containsInlineBinary(text) {
                break
            }
            var row: [String: Any] = ["id": message.id]
            if let v = message.role { row["role"] = v }
            if let v = message.text { row["text"] = v }
            if let v = message.timestamp { row["timestamp"] = v }
            if let v = message.kind { row["kind"] = v }
            if let v = message.turnFinal { row["turn_final"] = v }
            if let v = message.failed { row["failed"] = v }
            guard let fragment = try? JSONSerialization.data(
                    withJSONObject: row) else { break }
            let added = fragment.count + (kept > 0 ? 1 : 0)
            if bytes + added > transcriptByteLimit { break }
            bytes += added
            fragments.append(fragment)
            kept += 1
        }
        guard kept > 0 else { return nil }
        var payload = Data(prefix)
        for (index, fragment) in fragments.reversed().enumerated() {
            if index > 0 { payload.append(Data(",".utf8)) }
            payload.append(fragment)
        }
        let seedHasMore = TailSwitchLogic.seedHasMore(
            serverHasMore: hasMore, total: totalCount,
            kept: kept)
        var tail = "],\"has_more\":\(seedHasMore)"
        // Cursor anchors at the first loaded row; valid
        // only when nothing in front of it was dropped.
        if let beforeCursor, kept == rows.count,
           totalCount <= rows.count {
            let cursorJSON = (try? JSONSerialization.data(
                withJSONObject: [beforeCursor]))
                .flatMap { String(data: $0, encoding: .utf8) }
            if let cursorJSON, cursorJSON.count > 2 {
                tail += ",\"before_cursor\":"
                    + String(cursorJSON.dropFirst().dropLast())
            }
        }
        tail += "}"
        payload.append(Data(tail.utf8))
        guard payload.count <= transcriptByteLimit,
              TranscriptCacheLogic.envelopeFits(
                  payloadBytes: payload.count) else { return nil }
        return payload
    }

    private static func transcriptDirectory() -> URL? {
        cacheDirectory()?.appendingPathComponent(
            "transcripts", isDirectory: true)
    }

    private static func transcriptFileURL(
        fullKey: String) -> URL? {
        guard !fullKey.isEmpty,
              let dir = transcriptDirectory() else { return nil }
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-_")
        let name = fullKey.addingPercentEncoding(
            withAllowedCharacters: allowed) ?? fullKey
        return dir.appendingPathComponent(name + ".json")
    }

    /// Aggregate bound across every profile: at most 64
    /// files / 8 MiB in the transcript dir, expired and
    /// oversize deleted unread, then oldest-first LRU.
    /// Runs on the writer queue after each write and is
    /// attribute-only (no file contents are read).
    private static func pruneTranscripts(keeping: String?) {
        pruneLegacyTranscripts()
        guard let dir = transcriptDirectory(),
              let names = try? FileManager.default
                .contentsOfDirectory(atPath: dir.path)
        else { return }
        let now = Date().timeIntervalSince1970
        var entries: [TranscriptCacheLogic.Entry] = []
        for name in names where name.hasSuffix(".json") {
            let url = dir.appendingPathComponent(name)
            let attrs = try? FileManager.default
                .attributesOfItem(atPath: url.path)
            let size = (attrs?[.size] as? NSNumber)?.intValue ?? 0
            let modified = (attrs?[.modificationDate] as? Date)?
                .timeIntervalSince1970 ?? 0
            entries.append(.init(name: name, bytes: size,
                                 modifiedAt: modified))
        }
        for name in TranscriptCacheLogic.evictionPlan(
            entries: entries, now: now, keeping: keeping) {
            try? FileManager.default.removeItem(
                at: dir.appendingPathComponent(name))
        }
    }

    /// Pre-isolation transcript files sat in the cache
    /// root with `transcript` in the encoded name. They
    /// are deleted by name/attributes only — contents
    /// are never loaded.
    private static func pruneLegacyTranscripts() {
        guard let dir = cacheDirectory(),
              let names = try? FileManager.default
                .contentsOfDirectory(atPath: dir.path)
        else { return }
        for name in names
        where name.contains("transcript") && name.hasSuffix(".json") {
            try? FileManager.default.removeItem(
                at: dir.appendingPathComponent(name))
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
    // Hard caps: 32 entries / 4 MiB of payload, LRU eviction.
    // Transcript entries never enter the memo.
    private static var memo: [String: Envelope] = [:]
    private static var memoOrder: [String] = []
    private static var memoBytes = 0
    private static let memoLock = NSLock()

    private static func memoStore(fullKey: String,
                                  envelope: Envelope) {
        memoLock.lock()
        if let old = memo[fullKey] {
            memoBytes -= old.payload.count
            memoOrder.removeAll { $0 == fullKey }
        }
        memo[fullKey] = envelope
        memoOrder.append(fullKey)
        memoBytes += envelope.payload.count
        while memo.count > memoMaxEntries
                || memoBytes > memoMaxBytes {
            guard let oldest = memoOrder.first,
                  oldest != fullKey else { break }
            memoOrder.removeFirst()
            if let evicted = memo.removeValue(forKey: oldest) {
                memoBytes -= evicted.payload.count
            }
        }
        memoLock.unlock()
    }

    private static func memoRemove(fullKey: String) {
        memoLock.lock()
        if let old = memo.removeValue(forKey: fullKey) {
            memoBytes -= old.payload.count
        }
        memoOrder.removeAll { $0 == fullKey }
        memoLock.unlock()
    }

    private static func readEnvelope(
        fullKey: String,
        maxEnvelopeBytes: Int = genericEnvelopeByteLimit
    ) -> Envelope? {
        memoLock.lock()
        let hit = memo[fullKey]
        if hit != nil {
            memoOrder.removeAll { $0 == fullKey }
            memoOrder.append(fullKey)
        }
        memoLock.unlock()
        if let hit {
            guard TranscriptCacheLogic.envelopeBytes(
                    payloadBytes: hit.payload.count)
                    <= maxEnvelopeBytes else {
                removeFull(fullKey: fullKey)
                return nil
            }
            return hit
        }
        guard let url = fileURL(forKey: fullKey),
              let envelope = readEnvelope(
                  url: url, maxEnvelopeBytes: maxEnvelopeBytes)
        else { return nil }
        memoStore(fullKey: fullKey, envelope: envelope)
        return envelope
    }

    /// Size preflight before any read: an oversized file
    /// is deleted from its attributes alone, never loaded
    /// into memory.
    private static func readEnvelope(
        url: URL, maxEnvelopeBytes: Int) -> Envelope? {
        let attrs = try? FileManager.default
            .attributesOfItem(atPath: url.path)
        guard let size = (attrs?[.size] as? NSNumber)?.intValue
        else { return nil }
        guard size <= maxEnvelopeBytes else {
            try? FileManager.default.removeItem(at: url)
            return nil
        }
        guard let data = try? Data(contentsOf: url),
              data.count <= maxEnvelopeBytes,
              let envelope = try? JSONDecoder().decode(
                Envelope.self, from: data) else { return nil }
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
