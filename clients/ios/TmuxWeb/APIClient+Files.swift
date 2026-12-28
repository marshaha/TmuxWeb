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
                    rawBody: Data? = nil,
                    headers: [String: String] = [:]) throws -> URLRequest {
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
        for (key, value) in headers {
            req.setValue(value, forHTTPHeaderField: key)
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
        let (data, response) = try await APIClient.loggedData(extSession, req)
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
        let (data, response) = try await APIClient.loggedData(extSession, req)
        try extCheck(response, data: data)
    }

    func extSendData(_ req: URLRequest) async throws -> Data {
        let (data, response) = try await APIClient.loggedData(extSession, req)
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

    init(name: String, path: String) {
        self.name = name
        self.path = path
        self.type = "file"
    }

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
    /// Account-session listings are read-only (worker fs.* ops);
    /// views hide every write affordance when this is true and
    /// the server answers writes 501 regardless.
    var readonly: Bool = false

    enum CodingKeys: String, CodingKey {
        case path, parent, entries, truncated, pane, readonly
    }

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
        readonly = (try? c.decode(Bool.self, forKey: .readonly)) ?? false
    }

    /// Already sorted at decode; kept as a name for call sites.
    var sortedEntries: [FileEntry] { entries }
}

struct UploadResult: Decodable {
    var status: String?
    var path: String?
    var name: String?
    var size: Int64?
    var offset: Int64?

    enum CodingKeys: String, CodingKey { case status, path, name, size, offset }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = c.flexibleString(forKey: .status)
        path = c.flexibleString(forKey: .path)
        name = c.flexibleString(forKey: .name)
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
        return try saveTempDownload(data, name: entry.name)
    }

    func saveTempDownload(_ data: Data, name: String) throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("tmuxweb-downloads", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let dest = dir.appendingPathComponent(name.isEmpty ? "file" : name)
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
            let (respData, response) = try await APIClient.loggedData(extSession, req)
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


// MARK: - Muse session files

/// Where a file browser reads from: a tmux pane (absolute paths,
/// zip / direct transfer) or a Muse session (paths relative to the
/// session root, root is "", parent nil at the root; no zip or
/// direct transfer). Views parameterize on this instead of forking.
enum FileBrowserSource: Hashable {
    case pane(Pane)
    case museSession(sid: String)

    var isMuse: Bool {
        if case .museSession = self { return true }
        return false
    }
}

extension APIClient {
    private var museFilesHeaders: [String: String] {
        ["X-Tmuxweb-Muse": "chat"]
    }

    private func museFilesPath(_ sid: String) -> String {
        ChatProvider.muse.sessionPath(sid) + "/files"
    }

    /// GET /api/muse/sessions/{sid}/files?path=&hidden=
    /// (only offered when caps.files; old daemons never render the
    /// entry). Offline 503 / timeout 504 surface the server detail
    /// through extCheck like every other call.
    func museListFiles(sid: String, path: String? = nil,
                       hidden: Bool = false) async throws -> FileListing {
        try await extSend(try extRequest(
            museFilesPath(sid),
            query: [URLQueryItem(name: "path", value: path ?? ""),
                    URLQueryItem(name: "hidden", value: hidden ? "1" : "0")],
            headers: museFilesHeaders))
    }

    func museFileStat(sid: String, path: String) async throws -> FileStat {
        try await extSend(try extRequest(
            museFilesPath(sid) + "/stat",
            query: [URLQueryItem(name: "path", value: path)],
            headers: museFilesHeaders))
    }

    /// GET .../files/raw?path= — inline preview bytes.
    func museRawFileData(sid: String, path: String) async throws -> Data {
        try await extSendData(try extRequest(
            museFilesPath(sid) + "/raw",
            query: [URLQueryItem(name: "path", value: path)],
            headers: museFilesHeaders))
    }

    /// First `limit` bytes via HTTP Range (same contract as the
    /// pane prefix read; a Range-ignoring transport is truncated
    /// client-side).
    func museRawFilePrefix(sid: String, path: String,
                           limit: Int) async throws -> (data: Data, truncated: Bool) {
        var req = try extRequest(
            museFilesPath(sid) + "/raw",
            query: [URLQueryItem(name: "path", value: path)],
            headers: museFilesHeaders)
        req.setValue("bytes=0-\(limit - 1)", forHTTPHeaderField: "Range")
        let (data, response) = try await APIClient.loggedData(extSession, req)
        try extCheck(response, data: data)
        if let http = response as? HTTPURLResponse, http.statusCode == 206 {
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

    /// GET .../files/download?path= saved to a temp file for share.
    func museDownloadFile(sid: String, entry: FileEntry) async throws -> URL {
        let data = try await extSendData(try extRequest(
            museFilesPath(sid) + "/download",
            query: [URLQueryItem(name: "path", value: entry.path)],
            headers: museFilesHeaders))
        return try saveTempDownload(data, name: entry.name)
    }

    /// PUT .../files/upload?name=&dir=&offset=&total= in <=4MiB
    /// chunks (header X-Tmuxweb-Muse: chat); completion answers
    /// {path,name,size}. 409 carries the server offset for resume.
    @discardableResult
    func museUploadData(sid: String, data: Data, name: String,
                        directory: String) async throws -> UploadResult {
        guard data.count <= 32 * 1024 * 1024 else {
            throw APIError.http(413, "单个文件不能超过 32 MiB")
        }
        let chunkSize = 4 * 1024 * 1024
        var offset = 0
        var guardCount = 0
        var result = UploadResult(status: nil, path: nil,
                                  size: Int64(data.count), offset: nil)
        repeat {
            guardCount += 1
            guard guardCount <= data.count / chunkSize + 9 else {
                throw APIError.http(409, "上传进度不一致，请重试")
            }
            let end = min(offset + chunkSize, data.count)
            let req = try extRequest(
                museFilesPath(sid) + "/upload", method: "PUT",
                query: [URLQueryItem(name: "name", value: name),
                        URLQueryItem(name: "dir", value: directory),
                        URLQueryItem(name: "offset", value: String(offset)),
                        URLQueryItem(name: "total", value: String(data.count))],
                rawBody: data.subdata(in: offset..<end),
                headers: museFilesHeaders)
            let (respData, response) = try await APIClient.loggedData(extSession, req)
            if let http = response as? HTTPURLResponse, http.statusCode == 409 {
                let object = try? JSONSerialization.jsonObject(with: respData)
                let bodyOffset = (object as? [String: Any])?["offset"] as? Int
                let headerOffset = http.value(
                    forHTTPHeaderField: "X-Upload-Offset").flatMap(Int.init)
                if let serverOffset = bodyOffset ?? headerOffset,
                   serverOffset >= 0, serverOffset <= data.count {
                    offset = serverOffset
                    continue
                }
            }
            try extCheck(response, data: respData)
            result = try JSONDecoder().decode(UploadResult.self, from: respData)
            if let acked = result.offset.map(Int.init),
               end < data.count, acked > offset {
                offset = acked
            } else {
                offset = end
            }
        } while offset < data.count
        return result
    }

    @discardableResult
    func museUploadFile(sid: String, fileURL: URL,
                        directory: String) async throws -> UploadResult {
        let scoped = fileURL.startAccessingSecurityScopedResource()
        defer { if scoped { fileURL.stopAccessingSecurityScopedResource() } }
        let data = try Data(contentsOf: fileURL)
        return try await museUploadData(sid: sid, data: data,
                                        name: fileURL.lastPathComponent,
                                        directory: directory)
    }

    func museRenameFile(sid: String, path: String, name: String) async throws {
        try await extSendVoid(try extRequest(
            museFilesPath(sid) + "/rename", method: "POST",
            jsonBody: ["path": path, "name": name],
            headers: museFilesHeaders))
    }

    func museDeleteFiles(sid: String, paths: [String],
                         recursive: Bool) async throws {
        // 200 can still carry per-path failures in `failed`.
        struct Result: Decodable {
            struct Failure: Decodable {
                var path: String?
                var error: String?
                enum CodingKeys: String, CodingKey { case path, error }
                init(from decoder: Decoder) throws {
                    let c = try decoder.container(keyedBy: CodingKeys.self)
                    path = c.flexibleString(forKey: .path)
                    error = c.flexibleString(forKey: .error)
                }
            }
            var deleted: [String]?
            var failed: [Failure]?
            enum CodingKeys: String, CodingKey { case deleted, failed }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                deleted = try? c.decode([String].self, forKey: .deleted)
                failed = try? c.decode([Failure].self, forKey: .failed)
            }
        }
        let result: Result = try await extSend(try extRequest(
            museFilesPath(sid) + "/delete", method: "POST",
            jsonBody: ["paths": paths, "recursive": recursive],
            headers: museFilesHeaders))
        if let failed = result.failed, !failed.isEmpty {
            let first = failed[0]
            throw APIError.http(0, "已删除 \(result.deleted?.count ?? 0) 项，"
                + "\(failed.count) 项失败：\(first.error ?? first.path ?? "")")
        }
    }

    func museMkdir(sid: String, path: String) async throws {
        try await extSendVoid(try extRequest(
            museFilesPath(sid) + "/mkdir", method: "POST",
            jsonBody: ["path": path], headers: museFilesHeaders))
    }

    // MARK: - Source dispatch (shared file-browser views)

    func listFiles(source: FileBrowserSource, path: String? = nil,
                   hidden: Bool = false) async throws -> FileListing {
        switch source {
        case .pane(let pane):
            return try await listFiles(pane: pane, path: path, hidden: hidden)
        case .museSession(let sid):
            return try await museListFiles(sid: sid, path: path, hidden: hidden)
        }
    }

    func renameFile(source: FileBrowserSource, path: String,
                    name: String) async throws {
        switch source {
        case .pane(let pane):
            try await renameFile(pane: pane, path: path, name: name)
        case .museSession(let sid):
            try await museRenameFile(sid: sid, path: path, name: name)
        }
    }

    func deleteFiles(source: FileBrowserSource, paths: [String],
                     recursive: Bool) async throws {
        switch source {
        case .pane(let pane):
            try await deleteFiles(pane: pane, paths: paths, recursive: recursive)
        case .museSession(let sid):
            try await museDeleteFiles(sid: sid, paths: paths, recursive: recursive)
        }
    }

    func downloadFile(source: FileBrowserSource,
                      entry: FileEntry) async throws -> URL {
        switch source {
        case .pane(let pane):
            return try await downloadFileTransferFirst(pane: pane, entry: entry)
        case .museSession(let sid):
            return try await museDownloadFile(sid: sid, entry: entry)
        }
    }

    @discardableResult
    func uploadFile(source: FileBrowserSource, fileURL: URL,
                    directory: String) async throws -> UploadResult {
        switch source {
        case .pane(let pane):
            return try await uploadFileTransferFirst(
                pane: pane, fileURL: fileURL, directory: directory)
        case .museSession(let sid):
            return try await museUploadFile(
                sid: sid, fileURL: fileURL, directory: directory)
        }
    }

    func rawFileData(source: FileBrowserSource, path: String) async throws -> Data {
        switch source {
        case .pane(let pane):
            return try await rawFileData(pane: pane, path: path)
        case .museSession(let sid):
            return try await museRawFileData(sid: sid, path: path)
        }
    }

    func rawFilePrefix(source: FileBrowserSource, path: String,
                       limit: Int) async throws -> (data: Data, truncated: Bool) {
        switch source {
        case .pane(let pane):
            return try await rawFilePrefix(pane: pane, path: path, limit: limit)
        case .museSession(let sid):
            return try await museRawFilePrefix(sid: sid, path: path, limit: limit)
        }
    }
}

extension UploadResult {
    init(status: String?, path: String?, size: Int64?, offset: Int64?) {
        self.status = status
        self.path = path
        self.name = nil
        self.size = size
        self.offset = offset
    }
}
