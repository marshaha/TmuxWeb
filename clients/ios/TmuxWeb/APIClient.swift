import Foundation

enum APIError: LocalizedError {
    case unauthorized
    case http(Int, String)
    case badURL

    var statusCode: Int? {
        if case .http(let code, _) = self { return code }
        return nil
    }

    var errorDescription: String? {
        switch self {
        case .unauthorized: return "凭据失效，请重新配置服务器"
        case .http(let code, let detail):
            // Empty body (bare 500 from a proxy / crashed
            // handler) must not render as the truncated
            // "服务器返回 500：" seen in ui37.
            let trimmed = detail.trimmingCharacters(
                in: .whitespacesAndNewlines)
            if trimmed.isEmpty {
                return code == 0
                    ? "请求失败（服务器无详情），请稍后重试"
                    : "服务器返回 \(code)（无详情），请稍后重试"
            }
            return "服务器返回 \(code)：\(trimmed)"
        case .badURL: return "服务器地址无效"
        }
    }
}

/// REST + WebSocket client for one TmuxWeb server.
/// See clients/CONTRACT.md. Token auth for REST; a minted session
/// cookie (POST /api/session) or the login cookie for WebSockets.
final class APIClient {
    let config: ServerConfig
    private let session: URLSession

    init(config: ServerConfig) {
        self.config = config
        OfflineCache.setScope(baseURL: config.baseURL,
                              profileId: config.profileId)
        let cfg = URLSessionConfiguration.default
        cfg.httpCookieStorage = .shared
        cfg.httpShouldSetCookies = true
        // Long-poll transcript holds up to 25s server-side.
        cfg.timeoutIntervalForRequest = 40
        session = URLSession(configuration: cfg)
    }

    // MARK: - plumbing

    private func url(_ path: String, query: [URLQueryItem] = []) throws -> URL {
        guard var comps = URLComponents(url: config.baseURL, resolvingAgainstBaseURL: false) else {
            throw APIError.badURL
        }
        comps.percentEncodedPath = path.preservingEscapesEncodedPath
        comps.percentEncodedQuery = query.encodedQueryString
        guard let url = comps.url else { throw APIError.badURL }
        return url
    }

    private func request(_ path: String, method: String = "GET",
                         query: [URLQueryItem] = [], jsonBody: [String: Any]? = nil) throws -> URLRequest {
        var req = URLRequest(url: try url(path, query: query))
        req.httpMethod = method
        if config.usesToken {
            req.setValue("Bearer \(config.credential)", forHTTPHeaderField: "Authorization")
        }
        if let jsonBody {
            req.httpBody = try JSONSerialization.data(withJSONObject: jsonBody)
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return req
    }


    /// Network decision chain for diagnostics: method/path/status/ms
    /// plus the request id, no query, other headers, or body.
    /// Mutations and failures always log; successful GETs only when
    /// slow, to avoid flooding the ring.
    func dataLogged(_ req: URLRequest) async throws -> (Data, URLResponse) {
        try await Self.loggedData(session, req)
    }

    static func loggedData(_ session: URLSession, _ req: URLRequest) async throws -> (Data, URLResponse) {
        // One id per request, echoed back as the response's
        // X-Request-Id and printed in the server log, so a net-log
        // line here greps straight to the server-side lines (and the
        // 500 detail quotes the same id). Minted here, at the single
        // choke point, so every caller is covered; a caller-supplied
        // id is kept. On a transport error there is no response id,
        // but the request id still correlates if the server saw it.
        var req = req
        let sentId = req.value(forHTTPHeaderField: "X-Request-Id")
            ?? UUID().uuidString
        req.setValue(sentId, forHTTPHeaderField: "X-Request-Id")
        let start = Date()
        let method = req.httpMethod ?? "GET"
        let path = req.url?.path ?? "?"
        do {
            let (data, response) = try await session.data(for: req)
            let ms = Int(Date().timeIntervalSince(start) * 1000)
            let http = response as? HTTPURLResponse
            let status = http?.statusCode ?? 0
            let rid = http?.value(forHTTPHeaderField: "X-Request-Id")
                ?? sentId
            DebugNetworkRing.record(method: method, path: path,
                                    status: status, ms: ms,
                                    rid: rid)
            if method != "GET" || status >= 400 || ms > 2000 {
                var line = "\(method) \(path) -> \(status) \(ms)ms rid=\(rid)"
                if status >= 400 {
                    let object = try? JSONSerialization.jsonObject(with: data)
                    if let detail = (object as? [String: Any])?["detail"] as? String {
                        line += " detail=\(String(detail.prefix(160)))"
                    }
                }
                AppLog.log("net", line)
            }
            return (data, response)
        } catch {
            let ms = Int(Date().timeIntervalSince(start) * 1000)
            DebugNetworkRing.record(
                method: method, path: path, status: 0, ms: ms,
                rid: sentId,
                error: String(error.localizedDescription.prefix(160)))
            AppLog.log("net", "\(method) \(path) -> error \(ms)ms rid=\(sentId) \(error.localizedDescription.prefix(160))")
            throw error
        }
    }

    private func send<T: Decodable>(_ req: URLRequest) async throws -> T {
        let (data, response) = try await dataLogged(req)
        try check(response, data: data)
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch let error as DecodingError {
            // Surface the failing key path instead of the generic
            // "data couldn't be read" — field drift is expected.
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

    private func sendVoid(_ req: URLRequest) async throws {
        let (data, response) = try await dataLogged(req)
        try check(response, data: data)
    }

    private func check(_ response: URLResponse, data: Data) throws {
        guard let http = response as? HTTPURLResponse else { return }
        if http.statusCode == 401 { throw APIError.unauthorized }
        guard (200..<300).contains(http.statusCode) else {
            let object = try? JSONSerialization.jsonObject(with: data)
            let detail = (object as? [String: Any])?["detail"] as? String
            throw APIError.http(http.statusCode, detail ?? "")
        }
    }

    // MARK: - auth

    /// Password path: POST /login (form), cookie lands in shared storage.
    /// Token path: POST /api/session mints the WS cookie. Either way,
    /// after this call WebSockets can connect.
    func establishSession() async throws {
        if config.usesToken {
            try await sendVoid(try request("/api/session", method: "POST"))
        } else {
            var req = URLRequest(url: try url("/login"))
            req.httpMethod = "POST"
            req.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
            let password = config.credential.addingPercentEncoding(
                withAllowedCharacters: .alphanumerics) ?? config.credential
            req.httpBody = Data("password=\(password)&next=/".utf8)
            let (data, response) = try await dataLogged(req)
            // Success is a 303 to / which URLSession follows to the
            // console page (200 HTML). Wrong password is 401.
            try check(response, data: data)
        }
    }

    func version() async throws -> String {
        struct V: Decodable { var version: String? }
        let resp: V = try await send(try request("/api/version"))
        return resp.version ?? "?"
    }

    /// One-tap diagnostic log upload (Settings → 日志反馈).
    /// Log is sanitized client-side and again server-side;
    /// returns the server-side log id to quote in feedback.
    func uploadClientLog(_ report: String) async throws -> String {
        struct R: Decodable { var id: String? }
        let version = Bundle.main.infoDictionary?[
            "CFBundleShortVersionString"] as? String ?? "?"
        let resp: R = try await send(try request(
            "/api/client-logs", method: "POST",
            jsonBody: ["app_version": version, "platform": "ios",
                       "log": report]))
        return resp.id ?? "?"
    }

    // MARK: - panes & chat

    func hosts(refresh: Bool = false, host: String? = nil) async throws -> [Host] {
        var q: [URLQueryItem] = []
        if refresh { q.append(URLQueryItem(name: "refresh", value: "1")) }
        if let host, !host.isEmpty { q.append(URLQueryItem(name: "host", value: host)) }
        let resp: HostsResponse = try await send(try request("/api/hosts", query: q))
        return resp.hosts
    }

    /// 0.231.2 windowed contract: live reads are always
    /// `windowed=1` (server caps the page at 40 and only
    /// honours sig/since carrying the `page-` tag). An
    /// earlier page (`before` + `cachedSession`) must
    /// carry nothing else — the server 422s a cursor
    /// combined with sig/since/wait/refresh.
    func transcript(pane: Pane, signature: String?, since: String?,
                    wait: Int = 20,
                    limit: Int = TailSwitchLogic.initialLimit,
                    before: String? = nil,
                    cachedSession: String? = nil) async throws -> TranscriptResponse {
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
        return try await send(try request("/api/panes/\(pane.encodedId)/transcript", query: q))
    }

    func sendInput(pane: Pane, text: String) async throws -> InputResponse {
        try await send(try request("/api/panes/\(pane.encodedId)/input", method: "POST",
                                   jsonBody: ["text": text, "submit": true, "source": "ios",
                                              "client_id": UUID().uuidString]))
    }

    func interrupt(pane: Pane) async throws {
        try await sendVoid(try request("/api/panes/\(pane.encodedId)/interrupt", method: "POST"))
    }

    func sendKey(pane: Pane, key: String) async throws {
        try await sendVoid(try request("/api/panes/\(pane.encodedId)/key", method: "POST",
                                       jsonBody: ["key": key]))
    }

    /// Cheap status sweep for the whole sidebar (busy / needs-input /
    /// pending prompt per pane); the server answers from its cache.
    func paneStatuses() async throws -> [PaneStatus] {
        let resp: PaneStatusResponse = try await send(try request("/api/panes/status"))
        return resp.panes ?? []
    }

    /// Same sweep with ?sender= so the response also carries
    /// that pane's outbound relay snapshot (Web refreshPaneStates).
    func paneStatusSweep(sender: String) async throws -> PaneStatusResponse {
        try await send(try request(
            "/api/panes/status",
            query: [URLQueryItem(name: "sender", value: sender)]))
    }

    func prompt(pane: Pane) async throws -> PromptResponse {
        try await send(try request("/api/panes/\(pane.encodedId)/prompt",
                                   query: [URLQueryItem(name: "inspect", value: "true")]))
    }

    func choose(pane: Pane, index: Int?, key: String?, revision: String) async throws {
        var body: [String: Any] = ["revision": revision]
        if let index { body["index"] = index }
        if let key { body["key"] = key }
        try await sendVoid(try request("/api/panes/\(pane.encodedId)/prompt/choose",
                                       method: "POST", jsonBody: body))
    }

    // MARK: - native form

    func nativeForm(pane: Pane) async throws -> NativeFormResponse {
        try await send(try request("/api/panes/\(pane.encodedId)/native-form"))
    }

    /// answers: question id -> (chosen choice indices, free-text "other")
    func submitNativeForm(pane: Pane, revision: String,
                          answers: [String: (indices: [Int], other: String?)]) async throws -> String? {
        var encoded: [String: Any] = [:]
        for (qid, answer) in answers {
            var entry: [String: Any] = ["indices": answer.indices]
            if let other = answer.other, !other.isEmpty { entry["other"] = other }
            encoded[qid] = entry
        }
        let resp: StatusResponse = try await send(try request(
            "/api/panes/\(pane.encodedId)/native-form", method: "POST",
            jsonBody: ["revision": revision, "answers": encoded]))
        return resp.status
    }

    // MARK: - queue

    func queue(pane: Pane) async throws -> [QueueItem] {
        try await queueFull(pane: pane).items ?? []
    }

    /// Queue plus Kimi's native screen queue when present.
    func queueFull(pane: Pane) async throws -> QueueResponse {
        try await send(try request("/api/panes/\(pane.encodedId)/queue"))
    }

    /// Kimi Ctrl+S: send its native queue into the running turn.
    func steerNativeQueue(pane: Pane) async throws {
        try await sendVoid(try request(
            "/api/panes/\(pane.encodedId)/queue/native/steer", method: "POST"))
    }

    /// Live terminal tail with ANSI colour (busy progress view).
    func tail(pane: Pane, lines: Int = 12) async throws -> String {
        struct Tail: Decodable { var text: String?; var ansi: String? }
        let resp: Tail = try await send(try request(
            "/api/panes/\(pane.encodedId)/tail",
            query: [URLQueryItem(name: "lines", value: String(lines)),
                    URLQueryItem(name: "color", value: "1")]))
        return resp.ansi ?? resp.text ?? ""
    }

    func enqueue(pane: Pane, text: String) async throws {
        try await sendVoid(try request("/api/panes/\(pane.encodedId)/queue", method: "POST",
                                       jsonBody: ["text": text, "submit": true, "mode": "queue"]))
    }

    func deleteQueueItem(pane: Pane, item: QueueItem) async throws {
        try await sendVoid(try request(
            "/api/panes/\(pane.encodedId)/queue/\(item.encodedId)", method: "DELETE"))
    }

    /// Flip a queued message to "interrupt and send now".
    func steerQueueItem(pane: Pane, item: QueueItem) async throws {
        try await sendVoid(try request(
            "/api/panes/\(pane.encodedId)/queue/\(item.encodedId)/mode", method: "POST",
            jsonBody: ["text": "", "mode": "steer"]))
    }

    // MARK: - needs-you

    func needsYou() async throws -> [NeedsYouItem] {
        let resp: NeedsYouResponse = try await send(try request("/api/needs-you/inbox"))
        return resp.items
    }

    func needsYouCount() async throws -> Int {
        let resp: NeedsYouCount = try await send(try request("/api/needs-you/inbox/count"))
        return resp.count
    }

    // MARK: - terminal

    /// Capture stream (Web /ws/panes): server digest + backoff,
    /// frames carry content + cursor/question. Replaces 1.5s
    /// REST tail polling for shell-chat panes.
    func captureSocket(pane: Pane) throws -> URLSessionWebSocketTask {
        var comps = URLComponents(url: config.baseURL, resolvingAgainstBaseURL: false)
        comps?.scheme = (config.baseURL.scheme == "https") ? "wss" : "ws"
        comps?.percentEncodedPath = "/ws/panes/\(pane.encodedId)".preservingEscapesEncodedPath
        guard let url = comps?.url else { throw APIError.badURL }
        return session.webSocketTask(with: url)
    }

    /// Answer a server-verified shell prompt (explicit submit).
    func shellAnswer(pane: Pane, observed: String, answer: String) async throws {
        try await sendVoid(try request(
            "/api/panes/\(pane.encodedId)/shell-answer", method: "POST",
            jsonBody: ["observed": observed, "answer": answer]))
    }

    func terminalSocket(pane: Pane, cols: Int, rows: Int) throws -> URLSessionWebSocketTask {
        var comps = URLComponents(url: config.baseURL, resolvingAgainstBaseURL: false)
        comps?.scheme = (config.baseURL.scheme == "https") ? "wss" : "ws"
        comps?.percentEncodedPath = "/ws/terminal/\(pane.encodedId)".preservingEscapesEncodedPath
        comps?.queryItems = [URLQueryItem(name: "cols", value: String(cols)),
                            URLQueryItem(name: "rows", value: String(rows))]
        guard let url = comps?.url else { throw APIError.badURL }
        return session.webSocketTask(with: url)
    }
}

extension Array where Element == URLQueryItem {
    /// percentEncodedQuery value with `+` escaped: URLComponents
    /// leaves `+` raw in query values, and servers decode it as a
    /// space — file paths containing `+` would 404.
    var encodedQueryString: String? {
        guard !isEmpty else { return nil }
        var comps = URLComponents()
        comps.queryItems = self
        return comps.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
    }
}

extension String {
    /// Encode a URL path that already contains percent-escapes
    /// (encoded pane ids) without double-encoding them, while still
    /// encoding raw spaces / non-ASCII in other segments (file paths).
    var preservingEscapesEncodedPath: String {
        var allowed = CharacterSet.urlPathAllowed
        allowed.insert(charactersIn: "%")
        return addingPercentEncoding(withAllowedCharacters: allowed) ?? self
    }
}
