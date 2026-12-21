import Foundation

// Media batch APIs: zip download, path stat, ranged raw reads and
// the media proxy URL. Reuses the ext* plumbing from
// APIClient+Files.swift (token Bearer / shared login cookie).

/// Result of GET /api/panes/{id}/files/stat — always HTTP 200,
/// `exists` carries the verdict. Relative paths are probed against
/// several bases server-side; `path` is the absolute hit.
struct FileStat: Decodable {
    var path: String?
    var name: String?
    var exists: Bool
    var kind: String?          // "dir" | "file" | ...
    var size: Int64?
    var parent: String?
    var offset: Int?
    var via: String?
    var relative: String?

    var isDirectory: Bool { kind == "dir" }

    enum CodingKeys: String, CodingKey {
        case path, name, exists, kind, size, parent, offset, via, relative
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        path = c.flexibleString(forKey: .path)
        name = c.flexibleString(forKey: .name)
        exists = c.flexibleBool(forKey: .exists) ?? false
        kind = c.flexibleString(forKey: .kind)
        size = c.flexibleInt(forKey: .size).map(Int64.init)
        parent = c.flexibleString(forKey: .parent)
        offset = c.flexibleInt(forKey: .offset)
        via = c.flexibleString(forKey: .via)
        relative = c.flexibleString(forKey: .relative)
    }
}

extension APIClient {
    /// POST /api/panes/{id}/files/zip {paths, base} → zip bytes saved
    /// to a temp file for ShareLink. Server caps: 1000 files / 128 MB.
    func zipFiles(pane: Pane, paths: [String], base: String) async throws -> URL {
        let req = try extRequest(
            "/api/panes/\(pane.encodedId)/files/zip", method: "POST",
            jsonBody: ["paths": paths, "base": base])
        let data = try await extSendData(req)
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("tmuxweb-downloads", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let stamp = Int(Date().timeIntervalSince1970)
        let dest = dir.appendingPathComponent("tmuxweb-\(stamp).zip")
        try data.write(to: dest, options: .atomic)
        return dest
    }

    /// GET /api/panes/{id}/files/stat?path= — path-link dispatch.
    func fileStat(pane: Pane, path: String) async throws -> FileStat {
        try await extSend(try extRequest(
            "/api/panes/\(pane.encodedId)/files/stat",
            query: [URLQueryItem(name: "path", value: path)]))
    }

    /// First `limit` bytes of a file via HTTP Range, so previewing a
    /// huge log does not download it whole. Returns the bytes and
    /// whether the server says more exist (206 + Content-Range, or a
    /// full 200 body longer than the limit from a Range-ignoring
    /// transport, truncated client-side).
    func rawFilePrefix(pane: Pane, path: String, limit: Int) async throws -> (data: Data, truncated: Bool) {
        var req = try extRequest(
            "/api/panes/\(pane.encodedId)/files/raw",
            query: [URLQueryItem(name: "path", value: path)])
        req.setValue("bytes=0-\(limit - 1)", forHTTPHeaderField: "Range")
        let (data, response) = try await extSession.data(for: req)
        try extCheck(response, data: data)
        if let http = response as? HTTPURLResponse, http.statusCode == 206 {
            // Content-Range: bytes 0-131071/987654
            if let range = http.value(forHTTPHeaderField: "Content-Range"),
               let total = range.split(separator: "/").last.flatMap({ Int($0) }) {
                return (data, total > data.count)
            }
            return (data, data.count >= limit)
        }
        if data.count > limit {
            return (Data(data.prefix(limit)), true)
        }
        return (data, false)
    }

    /// Authenticated URL for the server media proxy, used as an
    /// AVPlayer fallback when a direct video URL will not play
    /// (wrong content-type / attachment disposition upstream).
    /// Token mode appends nothing — AVPlayer cannot send our Bearer
    /// header, so password/cookie mode is the reliable path; token
    /// mode still tries and the caller surfaces failure.
    func mediaProxyURL(for remote: URL) -> URL? {
        var comps = URLComponents(url: config.baseURL, resolvingAgainstBaseURL: false)
        comps?.path = "/api/media/proxy"
        comps?.percentEncodedQuery = [URLQueryItem(name: "url", value: remote.absoluteString)].encodedQueryString
        return comps?.url
    }
}
