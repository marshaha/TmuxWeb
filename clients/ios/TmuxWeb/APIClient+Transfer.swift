import Foundation

// Tail batch K1: offline-cache-aware fetches + transfer direct
// tickets.
//
// Cache: the typed models are Decodable-only, so cache saves happen
// here where the raw response Data is still in hand (ext plumbing),
// and views seed their first paint from OfflineCache before the
// network refresh lands.
//
// Transfer: file bytes can bypass the public (Cloudflare) entry and
// go straight to a LAN / tailnet origin. The direct origin cannot
// read the session cookie, so auth becomes a short-lived ticket
// minted on the main origin (POST /api/transfer/ticket, bound to
// pane/path/direction/size, 10 min). Mirrors web/assets/transfer.js:
// probe /t/ping (unauthenticated, answers {"tmuxweb":true}), remember
// the origin briefly, cache misses for 5 minutes, and silently fall
// back to the normal route on any failure.
//
// Native difference from the web client: the browser only accepts
// https origins (mixed content), but the app has
// NSAllowsLocalNetworking, so http LAN / tailnet origins are usable
// candidates too — the server's `transfer` flag (https && !public)
// is therefore not the only gate here.

extension APIClient {
    // MARK: - cache-aware fetches

    /// GET /api/hosts with the raw body saved for cold start.
    func hostsRefreshingCache(refresh: Bool = false) async throws -> [Host] {
        var q: [URLQueryItem] = []
        if refresh { q.append(URLQueryItem(name: "refresh", value: "1")) }
        let data = try await extSendData(try extRequest("/api/hosts", query: q))
        OfflineCache.saveHostsData(data)
        return try JSONDecoder().decode(HostsResponse.self, from: data).hosts
    }

    /// Transcript long-poll that saves full responses for cold start.
    /// Unchanged stubs and incremental appends are not saved: they
    /// would overwrite the cached tail with a fragment.
    func transcriptCaching(pane: Pane, signature: String?, since: String?,
                           wait: Int = 20,
                           limit: Int = TailSwitchLogic.initialLimit,
                           before: String? = nil,
                           cachedSession: String? = nil) async throws -> TranscriptResponse {
        // Same windowed contract as APIClient.transcript:
        // a cursor page carries before/cached_session only.
        var q = [URLQueryItem(name: "limit", value: String(limit)),
                 URLQueryItem(name: "windowed", value: "1")]
        if let before {
            q.append(URLQueryItem(name: "before", value: before))
            if let cachedSession {
                q.append(URLQueryItem(name: "cached_session",
                                      value: cachedSession))
            }
        } else {
            q.append(URLQueryItem(name: "wait", value: String(wait)))
            if let signature { q.append(URLQueryItem(name: "sig", value: signature)) }
            if let since { q.append(URLQueryItem(name: "since", value: since)) }
        }
        let data = try await extSendData(try extRequest(
            "/api/panes/\(pane.encodedId)/transcript", query: q))
        let resp = try JSONDecoder().decode(TranscriptResponse.self, from: data)
        // Never cache an empty page over a good tail: a 200
        // with messages=[] + has_more=true (or a transient
        // empty read) poisoned the seed, so the next entry
        // painted 加载更早消息 over a blank chat and a
        // following 500 left nothing to fall back to (ui37).
        if before == nil, !Task.isCancelled,
           let messages = resp.messages, !messages.isEmpty,
           resp.incremental != true, resp.unchanged != true {
            OfflineCache.saveTranscriptData(
                paneId: pane.id, data: data,
                scope: config.profileId + "|"
                    + config.baseURL.absoluteString)
        }
        return resp
    }

    /// Skills suggestions, refreshing (and caching) the raw body.
    /// Throws like paneSkills; callers keep the cached list on error.
    func skillSuggestionsRefreshingCache(pane: Pane) async throws -> [String] {
        let data = try await extSendData(try extRequest(
            "/api/panes/\(pane.encodedId)/skills"))
        OfflineCache.saveSkillsData(paneId: pane.id, data: data)
        return try JSONDecoder().decode(PaneSkills.self, from: data).allSuggestions
    }

    /// Model catalog with the raw body saved for first paint.
    func modelCatalogCaching(pane: Pane) async throws -> ModelCatalog {
        let data = try await extSendData(try extRequest(
            "/api/panes/\(pane.encodedId)/models"))
        OfflineCache.saveModelsData(paneId: pane.id, data: data)
        return try JSONDecoder().decode(ModelCatalog.self, from: data)
    }

    // MARK: - transfer direct

    /// UserDefaults switch, default on (FilesView menu toggles it).
    static var transferEnabled: Bool {
        get {
            UserDefaults.standard.object(forKey: "transferEnabled") as? Bool ?? true
        }
        set {
            UserDefaults.standard.set(newValue, forKey: "transferEnabled")
            if !newValue { TransferOriginCache.shared.forget() }
        }
    }

    /// Route preference: auto (tailnet>lan>relay>CF), lan,
    /// tailnet, transfer (relay), cf (main/Cloudflare).
    static var transferRoutePref: String {
        get { UserDefaults.standard.string(forKey: "transferRoutePref") ?? "auto" }
        set {
            UserDefaults.standard.set(newValue, forKey: "transferRoutePref")
            TransferOriginCache.shared.forget()
        }
    }

    struct RouteCandidate: Identifiable, Hashable {
        var kind: String   // lan | tailnet | transfer | public
        var label: String
        var url: String
        var id: String { kind + "|" + url }
        var routeLabel: String {
            switch kind {
            case "lan": return "局域网"
            case "tailnet": return "Tailscale"
            case "transfer": return "中转"
            default: return "CF"
            }
        }
    }

    /// Available route candidates from /api/system/addresses.
    func routeCandidates() async -> [RouteCandidate] {
        guard let resp: SystemAddresses = try? await extSend(
            try extRequest("/api/system/addresses")) else { return [] }
        return (resp.addresses ?? []).compactMap { e in
            guard let url = e.url, !url.isEmpty, let kind = e.kind else { return nil }
            return RouteCandidate(kind: kind, label: e.label ?? url, url: url)
        }
    }

    private struct SystemAddresses: Decodable {
        struct Entry: Decodable {
            var url: String?
            var kind: String?
            var label: String?
            var transfer: Bool?
            enum CodingKeys: String, CodingKey { case url, kind, label, transfer }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                url = c.flexibleString(forKey: .url)
                kind = c.flexibleString(forKey: .kind)
                label = c.flexibleString(forKey: .label)
                transfer = c.flexibleBool(forKey: .transfer)
            }
        }
        var host: String?
        var currentKind: String?
        var addresses: [Entry]?
        enum CodingKeys: String, CodingKey {
            case host, addresses
            case currentKind = "current_kind"
        }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            host = c.flexibleString(forKey: .host)
            currentKind = c.flexibleString(forKey: .currentKind)
            addresses = try? c.decode([Entry].self, forKey: .addresses)
        }
    }

    private struct TransferTicket: Decodable {
        var token: String?
        var expires: Int?
        var direction: String?
        var pane: String?
        var path: String?
        enum CodingKeys: String, CodingKey { case token, expires, direction, pane, path }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            token = c.flexibleString(forKey: .token)
            expires = c.flexibleInt(forKey: .expires)
            direction = c.flexibleString(forKey: .direction)
            pane = c.flexibleString(forKey: .pane)
            path = c.flexibleString(forKey: .path)
        }
    }

    /// Pick a reachable direct origin, or nil to stay on the main
    /// route. Candidates: server-flagged transfer origins plus
    /// LAN/tailnet entries (http is fine natively), excluding the
    /// origin we are already talking to. Ranked tailnet-https,
    /// tailnet, LAN, other — same order as the web client.
    func transferOrigin(kind wantedKind: String? = nil) async -> (URL, String)? {
        guard Self.transferEnabled else { return nil }
        let cache = TransferOriginCache.shared
        if let cached = cache.trustedOrigin(for: config.baseURL),
           wantedKind == nil || cache.originKind == wantedKind {
            return (cached, cache.originKind ?? "tailnet")
        }
        if cache.recentlyMissed(for: config.baseURL) { return nil }
        if let remembered = cache.rememberedOrigin(for: config.baseURL),
           wantedKind == nil || cache.originKind == wantedKind {
            if await Self.probeTransferOrigin(remembered) {
                cache.markVerified(remembered, for: config.baseURL)
                return (remembered, cache.originKind ?? "tailnet")
            }
            cache.forget()
        }
        let entries: [SystemAddresses.Entry]
        do {
            let resp: SystemAddresses = try await extSend(
                try extRequest("/api/system/addresses"))
            entries = resp.addresses ?? []
        } catch {
            cache.markMiss(for: config.baseURL)
            return nil
        }
        let mine = Self.originString(config.baseURL)
        let candidates = entries
            .filter { entry in
                guard let raw = entry.url, !raw.isEmpty else { return false }
                if Self.originString(URL(string: raw)) == mine { return false }
                if let wantedKind { return entry.kind == wantedKind }
                return entry.transfer == true
                    || entry.kind == "lan" || entry.kind == "tailnet"
                    || entry.kind == "transfer"
            }
            .sorted { Self.transferRank($0) < Self.transferRank($1) }
        for entry in candidates {
            guard let raw = entry.url, let url = URL(string: raw) else { continue }
            if await Self.probeTransferOrigin(url) {
                cache.markVerified(url, for: config.baseURL, kind: entry.kind)
                return (url, entry.kind ?? "tailnet")
            }
        }
        cache.markMiss(for: config.baseURL)
        return nil
    }

    private static func transferRank(_ entry: SystemAddresses.Entry) -> Int {
        let isTailnet = entry.kind == "tailnet"
        let isHTTPS = (entry.url ?? "").hasPrefix("https://")
        if isTailnet && isHTTPS { return 0 }
        if isTailnet { return 1 }
        if entry.kind == "lan" { return 2 }
        return 3
    }

    private static func originString(_ url: URL?) -> String? {
        guard let url, let scheme = url.scheme, let host = url.host else { return nil }
        if let port = url.port { return "\(scheme)://\(host):\(port)" }
        return "\(scheme)://\(host)"
    }

    /// GET {origin}/t/ping — no auth headers and an ephemeral
    /// session: the ticket is the credential on the direct origin,
    /// and our Bearer token / cookies must not leak to it.
    private static func probeTransferOrigin(_ origin: URL) async -> Bool {
        var req = URLRequest(url: origin.appendingPathComponent("t/ping"))
        req.timeoutInterval = 2.5
        req.cachePolicy = .reloadIgnoringLocalCacheData
        let session = URLSession(configuration: .ephemeral)
        guard let (data, response) = try? await session.data(for: req),
              let http = response as? HTTPURLResponse,
              http.statusCode == 200,
              let object = try? JSONSerialization.jsonObject(with: data),
              let dict = object as? [String: Any] else { return false }
        return (dict["tmuxweb"] as? Bool) == true
    }

    private func mintTransferTicket(body: [String: Any]) async throws -> String {
        let ticket: TransferTicket = try await extSend(try extRequest(
            "/api/transfer/ticket", method: "POST", jsonBody: body))
        guard let token = ticket.token, !token.isEmpty else {
            throw APIError.http(0, "transfer ticket 缺少 token")
        }
        return token
    }

    /// Bytes from the direct origin. Ephemeral session, no auth
    /// headers — the ticket in the query is the credential.
    private func transferData(origin: URL, path: String, token: String,
                              method: String = "GET",
                              extraQuery: [URLQueryItem] = [],
                              rawBody: Data? = nil) async throws -> Data {
        guard var comps = URLComponents(url: origin, resolvingAgainstBaseURL: false) else {
            throw APIError.badURL
        }
        comps.percentEncodedPath = path.preservingEscapesEncodedPath
        comps.percentEncodedQuery = ([URLQueryItem(name: "t", value: token)] + extraQuery).encodedQueryString
        guard let url = comps.url else { throw APIError.badURL }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.timeoutInterval = 300
        if let rawBody {
            req.httpBody = rawBody
            req.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        }
        let session = URLSession(configuration: .ephemeral)
        let (data, response) = try await session.data(for: req)
        try extCheck(response, data: data)
        return data
    }

    private func saveDownload(_ data: Data, name: String) throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("tmuxweb-downloads", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let dest = dir.appendingPathComponent(name.isEmpty ? "file" : name)
        try data.write(to: dest, options: .atomic)
        return dest
    }

    enum FileRoute: String {
        case lan, tailnet, transfer, cf, main
        var label: String {
            switch self {
            case .lan: return "局域网"
            case .tailnet: return "Tailscale"
            case .transfer: return "中转"
            case .cf: return "CF"
            case .main: return "主站"
            }
        }
        static func from(kind: String) -> FileRoute {
            FileRoute(rawValue: kind) ?? .tailnet
        }
    }

    private func preferredOrigin(forceMain: Bool) async -> (URL, String)? {
        if forceMain { return nil }
        let pref = Self.transferRoutePref
        if pref == "cf" { return nil }
        return await transferOrigin(kind: pref == "auto" ? nil : pref)
    }

    /// Raw bytes preferring direct origin (unified for Chat file
    /// chips / preview / markdown images); forceMain skips direct.
    /// Returns the route actually used.
    func rawFileDataRouted(pane: Pane, path: String,
                           forceMain: Bool = false) async throws -> (Data, FileRoute) {
        if let (origin, kind) = await preferredOrigin(forceMain: forceMain) {
            do {
                let token = try await mintTransferTicket(body: [
                    "pane": pane.id, "path": path, "direction": "down",
                ])
                let data = try await transferData(
                    origin: origin, path: "/t/download", token: token)
                return (data, .from(kind: kind))
            } catch {
                TransferOriginCache.shared.forget()
            }
        }
        let data = try await extSendData(try extRequest(
            "/api/panes/\(pane.encodedId)/files/raw",
            query: [URLQueryItem(name: "path", value: path)]))
        return (data, Self.transferRoutePref == "cf" || forceMain ? .cf : .main)
    }

    /// Download preferring the direct origin; any transfer failure
    /// falls back to the normal authenticated route.
    func downloadFileTransferFirst(pane: Pane, entry: FileEntry) async throws -> URL {
        try await downloadFileRouted(pane: pane, entry: entry).0
    }

    func downloadFileRouted(pane: Pane, entry: FileEntry,
                            forceMain: Bool = false) async throws -> (URL, FileRoute) {
        if let (origin, kind) = await preferredOrigin(forceMain: forceMain) {
            do {
                let token = try await mintTransferTicket(body: [
                    "pane": pane.id, "path": entry.path, "direction": "down",
                ])
                let data = try await transferData(
                    origin: origin, path: "/t/download", token: token)
                return (try saveDownload(data, name: entry.name), .from(kind: kind))
            } catch {
                TransferOriginCache.shared.forget()
            }
        }
        return (try await downloadFile(pane: pane, entry: entry),
                Self.transferRoutePref == "cf" || forceMain ? .cf : .main)
    }

    /// Zip download preferring the direct origin, else POST zip.
    func zipFilesTransferFirst(pane: Pane, paths: [String], base: String) async throws -> URL {
        if let (origin, _) = await transferOrigin() {
            do {
                let token = try await mintTransferTicket(body: [
                    "pane": pane.id, "path": base, "direction": "zip",
                    "paths": paths,
                ])
                let data = try await transferData(
                    origin: origin, path: "/t/zip", token: token)
                let stamp = Int(Date().timeIntervalSince1970)
                return try saveDownload(data, name: "tmuxweb-\(stamp).zip")
            } catch {
                TransferOriginCache.shared.forget()
            }
        }
        return try await zipFiles(pane: pane, paths: paths, base: base)
    }

    /// Upload preferring the direct origin (same chunked .part
    /// protocol, ticket instead of auth), else the normal route.
    /// Ticket path is "/<name>" per the web client: mint requires a
    /// path, and the real directory rides in the `dir` query item.
    @discardableResult
    func uploadFileTransferFirst(pane: Pane, fileURL: URL,
                                 directory: String) async throws -> UploadResult {
        let scoped = fileURL.startAccessingSecurityScopedResource()
        defer { if scoped { fileURL.stopAccessingSecurityScopedResource() } }
        let data = try Data(contentsOf: fileURL)
        let name = fileURL.lastPathComponent
        if let (origin, _) = await transferOrigin() {
            do {
                let token = try await mintTransferTicket(body: [
                    "pane": pane.id, "path": "/" + name, "direction": "up",
                    "size": data.count, "name": name,
                ])
                return try await uploadViaTransfer(
                    origin: origin, token: token, data: data,
                    name: name, directory: directory)
            } catch {
                TransferOriginCache.shared.forget()
            }
        }
        return try await uploadData(pane: pane, data: data,
                                    name: name, directory: directory)
    }

    private func uploadViaTransfer(origin: URL, token: String, data: Data,
                                   name: String, directory: String) async throws -> UploadResult {
        let singleShotMax = 16 * 1024 * 1024
        if data.count <= singleShotMax {
            let resp = try await transferData(
                origin: origin, path: "/t/upload", token: token, method: "PUT",
                extraQuery: [URLQueryItem(name: "name", value: name),
                             URLQueryItem(name: "dir", value: directory),
                             URLQueryItem(name: "offset", value: "0"),
                             URLQueryItem(name: "total", value: "0")],
                rawBody: data)
            return try JSONDecoder().decode(UploadResult.self, from: resp)
        }
        let partToken = UUID().uuidString.replacingOccurrences(of: "-", with: "")
        let chunkSize = 8 * 1024 * 1024
        var offset = 0
        while offset < data.count {
            let end = min(offset + chunkSize, data.count)
            let chunk = data.subdata(in: offset..<end)
            do {
                let resp = try await transferData(
                    origin: origin, path: "/t/upload", token: token, method: "PUT",
                    extraQuery: [URLQueryItem(name: "name", value: name),
                                 URLQueryItem(name: "dir", value: directory),
                                 URLQueryItem(name: "offset", value: String(offset)),
                                 URLQueryItem(name: "total", value: String(data.count)),
                                 URLQueryItem(name: "token", value: partToken)],
                    rawBody: chunk)
                let result = try JSONDecoder().decode(UploadResult.self, from: resp)
                if result.status == "uploaded" { return result }
                offset = result.offset.map(Int.init) ?? end
            } catch APIError.http(409, _) {
                // Offset mismatch: the detail string lost the server
                // offset (extCheck keeps only detail), so restart the
                // chunk sequence once from the server's .part size is
                // not knowable here — surface the failure and let the
                // caller fall back to the normal route, which resumes
                // properly. Chunked direct upload is best-effort.
                throw APIError.http(409, "直连分块偏移不一致，回落普通上传")
            }
        }
        return UploadResult(status: "uploaded", path: nil,
                            size: Int64(data.count), offset: nil)
    }
}

/// Remembered direct origin, keyed by the main server URL so a
/// server switch cannot reuse another install's origin. Verified
/// origins are trusted for 60s, misses suppress probing for 5
/// minutes — same cadence as web/assets/transfer.js.
final class TransferOriginCache: @unchecked Sendable {
    static let shared = TransferOriginCache()

    private let lock = NSLock()
    private var origin: URL?
    private var serverKey: String?
    private var verifiedAt: Date?
    private var missAt: Date?
    private var missServerKey: String?
    private(set) var originKind: String?

    private func key(for baseURL: URL) -> String { baseURL.absoluteString }

    /// Origin verified within the trust window: use without probing.
    func trustedOrigin(for baseURL: URL) -> URL? {
        lock.lock()
        defer { lock.unlock() }
        guard serverKey == key(for: baseURL), let origin,
              let verifiedAt, Date().timeIntervalSince(verifiedAt) < 60 else {
            return nil
        }
        return origin
    }

    /// Origin remembered but past the trust window: re-probe first.
    func rememberedOrigin(for baseURL: URL) -> URL? {
        lock.lock()
        defer { lock.unlock() }
        guard serverKey == key(for: baseURL) else { return nil }
        return origin
    }

    func recentlyMissed(for baseURL: URL) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard missServerKey == key(for: baseURL), let missAt else { return false }
        return Date().timeIntervalSince(missAt) < 5 * 60
    }

    func markVerified(_ origin: URL, for baseURL: URL, kind: String? = nil) {
        lock.lock()
        defer { lock.unlock() }
        self.origin = origin
        if let kind { originKind = kind }
        serverKey = key(for: baseURL)
        verifiedAt = Date()
        missAt = nil
        missServerKey = nil
    }

    func markMiss(for baseURL: URL) {
        lock.lock()
        defer { lock.unlock() }
        missAt = Date()
        missServerKey = key(for: baseURL)
    }

    func forget() {
        lock.lock()
        defer { lock.unlock() }
        origin = nil
        originKind = nil
        serverKey = nil
        verifiedAt = nil
        missAt = nil
        missServerKey = nil
    }
}
