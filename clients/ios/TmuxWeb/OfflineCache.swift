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

    /// Transcript messages kept per pane (tail only).
    static let transcriptMessageLimit = 40

    private struct Envelope: Codable {
        var savedAt: Double
        var payload: Data
    }

    // MARK: - generic store

    /// Store `data` under `key`, replacing any previous entry.
    static func save(_ data: Data, key: String) {
        guard let url = fileURL(forKey: key) else { return }
        let envelope = Envelope(savedAt: Date().timeIntervalSince1970,
                                payload: data)
        guard let encoded = try? JSONEncoder().encode(envelope) else { return }
        try? FileManager.default.createDirectory(
            at: url.deletingLastPathComponent(),
            withIntermediateDirectories: true)
        try? encoded.write(to: url, options: [.atomic])
    }

    /// Payload for `key`, or nil when absent / unreadable / older
    /// than `maxAge` seconds (expired entries are deleted).
    static func load(key: String, maxAge: TimeInterval) -> Data? {
        guard let envelope = readEnvelope(key: key) else { return nil }
        let age = Date().timeIntervalSince1970 - envelope.savedAt
        guard age <= maxAge else {
            remove(key: key)
            return nil
        }
        return envelope.payload
    }

    /// When `key` was saved, regardless of TTL (for "cached N min
    /// ago" labels). Nil when absent / unreadable.
    static func savedAt(key: String) -> Date? {
        readEnvelope(key: key).map {
            Date(timeIntervalSince1970: $0.savedAt)
        }
    }

    static func remove(key: String) {
        guard let url = fileURL(forKey: key) else { return }
        try? FileManager.default.removeItem(at: url)
    }

    /// Drop every cached entry (logout / server switch).
    static func clearAll() {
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
    static func saveTranscriptData(paneId: String, data: Data) {
        save(truncatedTranscript(data),
             key: transcriptKey(paneId: paneId))
    }

    static func cachedTranscript(paneId: String) -> TranscriptResponse? {
        guard let data = load(key: transcriptKey(paneId: paneId),
                              maxAge: transcriptTTL) else { return nil }
        return try? JSONDecoder().decode(TranscriptResponse.self, from: data)
    }

    private static func truncatedTranscript(_ data: Data) -> Data {
        guard var object = (try? JSONSerialization.jsonObject(with: data))
                as? [String: Any] else { return data }
        if let messages = object["messages"] as? [Any],
           messages.count > transcriptMessageLimit {
            object["messages"] = Array(messages.suffix(transcriptMessageLimit))
        }
        object.removeValue(forKey: "signature")
        object.removeValue(forKey: "unchanged")
        object.removeValue(forKey: "incremental")
        return (try? JSONSerialization.data(withJSONObject: object)) ?? data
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

    // MARK: - files

    private static func readEnvelope(key: String) -> Envelope? {
        guard let url = fileURL(forKey: key),
              let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(Envelope.self, from: data)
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
