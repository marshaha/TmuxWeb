import Foundation

// Batch B (files / models / skills) plumbing.
//
// APIClient's own url/request/send/check are private, so extensions in
// other files rebuild the same requests from `config` (internal):
// token mode sends the Bearer header, password mode relies on the
// login cookie in HTTPCookieStorage.shared — URLSession.shared reads
// that same storage, so both auth modes work here unchanged.

extension APIClient {
    var extSession: URLSession { .shared }

    func extURL(_ path: String, query: [URLQueryItem] = []) throws -> URL {
        guard var comps = URLComponents(url: config.baseURL, resolvingAgainstBaseURL: false) else {
            throw APIError.badURL
        }
        comps.percentEncodedPath = path.preservingEscapesEncodedPath
        comps.percentEncodedQuery = query.encodedQueryString
        guard let url = comps.url else { throw APIError.badURL }
        return url
    }

    func extRequest(_ path: String, method: String = "GET",
                    query: [URLQueryItem] = [], jsonBody: [String: Any]? = nil,
                    rawBody: Data? = nil) throws -> URLRequest {
        var req = URLRequest(url: try extURL(path, query: query))
        req.httpMethod = method
        req.timeoutInterval = 120
        if config.usesToken {
            req.setValue("Bearer \(config.credential)", forHTTPHeaderField: "Authorization")
        }
        if let jsonBody {
            req.httpBody = try JSONSerialization.data(withJSONObject: jsonBody)
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        if let rawBody {
            req.httpBody = rawBody
            req.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        }
        return req
    }

    func extCheck(_ response: URLResponse, data: Data) throws {
        guard let http = response as? HTTPURLResponse else { return }
        if http.statusCode == 401 { throw APIError.unauthorized }
        guard (200..<300).contains(http.statusCode) else {
            let object = try? JSONSerialization.jsonObject(with: data)
            let detail = (object as? [String: Any])?["detail"] as? String
            throw APIError.http(http.statusCode, detail ?? "")
        }
    }

    func extSend<T: Decodable>(_ req: URLRequest) async throws -> T {
        let (data, response) = try await extSession.data(for: req)
        try extCheck(response, data: data)
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch let error as DecodingError {
            let path = req.url?.path ?? "?"
            switch error {
            case .typeMismatch(_, let ctx), .valueNotFound(_, let ctx),
                 .keyNotFound(_, let ctx), .dataCorrupted(let ctx):
                let keys = ctx.codingPath.map(\.stringValue).joined(separator: ".")
                throw APIError.http(0, "\(path) 解码失败 \(keys): \(ctx.debugDescription)")
            @unknown default:
                throw APIError.http(0, "\(path) 解码失败: \(error.localizedDescription)")
            }
        }
    }

    func extSendVoid(_ req: URLRequest) async throws {
        let (data, response) = try await extSession.data(for: req)
        try extCheck(response, data: data)
    }

    func extSendData(_ req: URLRequest) async throws -> Data {
        let (data, response) = try await extSession.data(for: req)
        try extCheck(response, data: data)
        return data
    }
}

// MARK: - File models

struct FileEntry: Decodable, Identifiable, Hashable {
    var name: String
    var path: String
    var type: String          // "dir" | "file" | "link" | "other"
    var size: Int64?
    var mtime: Double?
    var mode: String?

    var id: String { path }
    var isDirectory: Bool { type == "dir" }

    enum CodingKeys: String, CodingKey { case name, path, type, size, mtime, mode }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name) ?? ""
        path = c.flexibleString(forKey: .path) ?? name
        type = c.flexibleString(forKey: .type) ?? "other"
        size = c.flexibleInt(forKey: .size).map(Int64.init)
        if let d = try? c.decode(Double.self, forKey: .mtime) {
            mtime = d
        } else if let s = try? c.decode(String.self, forKey: .mtime) {
            mtime = Double(s)
        } else {
            mtime = nil
        }
        mode = c.flexibleString(forKey: .mode)
    }

    var fileExtension: String {
        (name as NSString).pathExtension.lowercased()
    }

    private static let imageExts: Set<String> = [
        "png", "jpg", "jpeg", "gif", "webp", "bmp", "heic", "heif", "tiff"]
    private static let textExts: Set<String> = [
        "txt", "md", "markdown", "log", "json", "yaml", "yml", "toml", "ini", "cfg",
        "conf", "sh", "bash", "zsh", "py", "swift", "js", "ts", "tsx", "jsx", "html",
        "css", "xml", "csv", "tsv", "c", "h", "cpp", "hpp", "rs", "go", "java", "kt",
        "rb", "php", "sql", "diff", "patch", "gitignore", "env", "plist", "svg"]
    private static let textNames: Set<String> = [
        "readme", "license", "makefile", "dockerfile", "changelog"]

    var isImage: Bool { Self.imageExts.contains(fileExtension) }

    var isTextLike: Bool {
        Self.textExts.contains(fileExtension)
            || Self.textNames.contains(name.lowercased())
    }

    var sizeText: String {
        guard let size else { return "" }
        return SharedFormat.byteCount.string(fromByteCount: size)
    }

    var mtimeText: String {
        guard let mtime, mtime > 0 else { return "" }
        return SharedFormat.shortDateTime.string(
            from: Date(timeIntervalSince1970: mtime))
    }
}

struct FileListing: Decodable {
    var path: String
    var parent: String?
    var entries: [FileEntry]
    var truncated: Bool
    var pane: String?

    enum CodingKeys: String, CodingKey { case path, parent, entries, truncated, pane }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        path = c.flexibleString(forKey: .path) ?? ""
        parent = c.flexibleString(forKey: .parent)
        // Sort once at decode (off main): body must never re-sort
        // up to 5000 entries with locale compares per keystroke.
        entries = ((try? c.decode([FileEntry].self, forKey: .entries)) ?? [])
            .sorted { a, b in
                if a.isDirectory != b.isDirectory { return a.isDirectory }
                return a.name.localizedCaseInsensitiveCompare(b.name)
                    == .orderedAscending
            }
        truncated = (try? c.decode(Bool.self, forKey: .truncated)) ?? false
        pane = c.flexibleString(forKey: .pane)
    }

    /// Already sorted at decode; kept as a name for call sites.
    var sortedEntries: [FileEntry] { entries }
}

struct UploadResult: Decodable {
    var status: String?
    var path: String?
    var size: Int64?
    var offset: Int64?

    enum CodingKeys: String, CodingKey { case status, path, size, offset }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = c.flexibleString(forKey: .status)
        path = c.flexibleString(forKey: .path)
        size = c.flexibleInt(forKey: .size).map(Int64.init)
        offset = c.flexibleInt(forKey: .offset).map(Int64.init)
    }
}

// MARK: - File APIs

extension APIClient {
    /// Directory listing. `path` nil/empty lists the pane's cwd.
    func listFiles(pane: Pane, path: String? = nil, hidden: Bool = false) async throws -> FileListing {
        var q = [URLQueryItem(name: "hidden", value: hidden ? "1" : "0")]
        if let path, !path.isEmpty { q.append(URLQueryItem(name: "path", value: path)) }
        return try await extSend(try extRequest("/api/panes/\(pane.encodedId)/files", query: q))
    }

    /// Raw bytes for inline preview (text / image). The whole file is
    /// downloaded; callers truncate text for display.
    func rawFileData(pane: Pane, path: String) async throws -> Data {
        // Unified direct-first for every chip/preview caller.
        try await rawFileDataRouted(pane: pane, path: path).0
    }

    /// Download to a temporary file (for ShareLink / document handoff).
    func downloadFile(pane: Pane, entry: FileEntry) async throws -> URL {
        let data = try await extSendData(try extRequest(
            "/api/panes/\(pane.encodedId)/files/download",
            query: [URLQueryItem(name: "path", value: entry.path)]))
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("tmuxweb-downloads", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let name = entry.name.isEmpty ? "file" : entry.name
        let dest = dir.appendingPathComponent(name)
        try data.write(to: dest, options: .atomic)
        return dest
    }

    func renameFile(pane: Pane, path: String, name: String) async throws {
        try await extSendVoid(try extRequest(
            "/api/panes/\(pane.encodedId)/files/rename", method: "POST",
            jsonBody: ["path": path, "name": name]))
    }

    func deleteFiles(pane: Pane, paths: [String], recursive: Bool) async throws {
        try await extSendVoid(try extRequest(
            "/api/panes/\(pane.encodedId)/files/delete", method: "POST",
            jsonBody: ["paths": paths, "recursive": recursive]))
    }

    /// Upload raw bytes into `directory` (absolute server path; empty
    /// means the pane's cwd). Files up to the server's single-shot cap
    /// (16 MiB by default) go in one PUT; larger files use the chunked
    /// .part protocol with resume-on-409.
    @discardableResult
    func uploadData(pane: Pane, data: Data, name: String, directory: String) async throws -> UploadResult {
        let singleShotMax = 16 * 1024 * 1024
        if data.count <= singleShotMax {
            return try await extSend(try extRequest(
                "/api/panes/\(pane.encodedId)/files/upload", method: "PUT",
                query: [URLQueryItem(name: "name", value: name),
                        URLQueryItem(name: "dir", value: directory),
                        URLQueryItem(name: "offset", value: "0"),
                        URLQueryItem(name: "total", value: "0")],
                rawBody: data))
        }
        let token = UUID().uuidString.replacingOccurrences(of: "-", with: "")
        let chunkSize = 8 * 1024 * 1024
        var offset = 0
        while offset < data.count {
            let end = min(offset + chunkSize, data.count)
            let chunk = data.subdata(in: offset..<end)
            let req = try extRequest(
                "/api/panes/\(pane.encodedId)/files/upload", method: "PUT",
                query: [URLQueryItem(name: "name", value: name),
                        URLQueryItem(name: "dir", value: directory),
                        URLQueryItem(name: "offset", value: String(offset)),
                        URLQueryItem(name: "total", value: String(data.count)),
                        URLQueryItem(name: "token", value: token)],
                rawBody: chunk)
            let (respData, response) = try await extSession.data(for: req)
            if let http = response as? HTTPURLResponse, http.statusCode == 409 {
                // Server reports how much of the .part file it actually
                // has; resume from there.
                let object = try? JSONSerialization.jsonObject(with: respData)
                if let serverOffset = (object as? [String: Any])?["offset"] as? Int,
                   serverOffset >= 0, serverOffset < data.count {
                    offset = serverOffset
                    continue
                }
            }
            try extCheck(response, data: respData)
            let result = try JSONDecoder().decode(UploadResult.self, from: respData)
            if result.status == "uploaded" { return result }
            offset = result.offset.map(Int.init) ?? end
        }
        return UploadResult(status: "uploaded", path: nil, size: Int64(data.count), offset: nil)
    }

    /// Upload a local file (e.g. from fileImporter) into `directory`.
    @discardableResult
    func uploadFile(pane: Pane, fileURL: URL, directory: String) async throws -> UploadResult {
        let scoped = fileURL.startAccessingSecurityScopedResource()
        defer { if scoped { fileURL.stopAccessingSecurityScopedResource() } }
        let data = try Data(contentsOf: fileURL)
        return try await uploadData(pane: pane, data: data,
                                    name: fileURL.lastPathComponent, directory: directory)
    }

    // MARK: - Chat attachments

    /// Upload an attachment into `<pane cwd>/upload_files/` and return
    /// the file name to reference in the composer.
    ///
    /// Server semantics (tmux_web.py upload_response): `dir` is used
    /// verbatim — `os.path.join(dir, name)` — so a relative dir would
    /// land relative to the server process cwd, NOT the pane cwd.
    /// Always pass the absolute pane path. The parent directory is
    /// created server-side (local mkdir -p / remote mkdir -p).
    func uploadAttachment(pane: Pane, fileURL: URL) async throws -> String {
        var cwd = pane.path ?? ""
        if cwd.isEmpty {
            // Pane snapshot had no cwd; ask the server (empty path =
            // pane cwd) rather than guessing.
            cwd = try await listFiles(pane: pane).path
        }
        let directory = cwd.hasSuffix("/") ? cwd + "upload_files" : cwd + "/upload_files"
        _ = try await uploadFile(pane: pane, fileURL: fileURL, directory: directory)
        return fileURL.lastPathComponent
    }

    /// First composer line announcing an uploaded attachment, matching
    /// the web client's format.
    static func attachmentLine(fileName: String) -> String {
        "user uploaded file \u{201C}\(fileName)\u{201D}"
    }

    /// Full composer text: attachment line first, then the message.
    static func composerText(fileName: String, message: String) -> String {
        let line = attachmentLine(fileName: fileName)
        let trimmed = message.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? line : line + "\n" + trimmed
    }
}

extension UploadResult {
    init(status: String?, path: String?, size: Int64?, offset: Int64?) {
        self.status = status
        self.path = path
        self.size = size
        self.offset = offset
    }
}
