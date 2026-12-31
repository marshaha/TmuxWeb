import SwiftUI

// Guest view for a shared pane (/share/{slug}), for someone who
// has the link but no account. Deliberately isolated from the
// main API: its own URLSession, never sends the main API token,
// and relies on the share cookie (path=/share/{slug}, httponly)
// in shared cookie storage — the path scoping keeps it from
// touching the main login cookie.
//
// Flow: GET meta; on 401 try login (empty password covers
// no-password shares, which also answer 303 + cookie), then meta
// again; still 401 means a real password is needed.

struct ShareGuestView: View {
    let serverURL: URL
    /// Deep-link entry (tmuxweb://share/<slug>): prefill and
    /// connect immediately instead of showing the entry form.
    var initialSlug: String? = nil

    @State private var slugInput: String = ""
    @State private var password: String = ""
    @State private var activeSlug: String?
    @State private var activeBase: URL?
    @State private var meta: ShareGuestMeta?
    @State private var transcript: ShareGuestTranscript?
    @State private var needsPassword = false
    @State private var loading = false
    @State private var sending = false
    @State private var error: String?
    @State private var draft: String = ""
    /// Last guest revision (`sig`): polls echo it so an
    /// unchanged share answers a stub, not 40 rows.
    @State private var signature: String?
    @State private var sessionId: String?
    @State private var gate = GenerationGate()
    /// Per-request refresh tickets: overlapping poll /
    /// manual / post-send refreshes of the same slug
    /// land only in ticket order — a late older response
    /// (or revocation) never overwrites newer state.
    @State private var refreshGate = GenerationGate()

    private var client: ShareGuestClient? {
        guard let activeSlug else { return nil }
        return ShareGuestClient(baseURL: activeBase ?? serverURL,
                                slug: activeSlug)
    }

    private var mode: String {
        transcript?.mode ?? meta?.mode ?? "transcript"
    }

    private var allowInput: Bool {
        transcript?.permissions?.allowInput ?? meta?.allowInput ?? false
    }

    var body: some View {
        List {
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            if meta == nil {
                entrySection
            } else {
                headerSection
                if mode == "screen" {
                    screenSection
                } else {
                    messagesSection
                }
            }
        }
        .navigationTitle(meta?.title ?? "分享")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            if let initialSlug, meta == nil, activeSlug == nil {
                slugInput = initialSlug
                await connect()
            }
        }
        .toolbar {
            if meta != nil {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        Task { await refresh() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .disabled(loading)
                }
            }
        }
        .safeAreaInset(edge: .bottom) {
            if meta != nil, allowInput {
                composer
            }
        }
        .task(id: activeSlug) {
            // 10s poll while a share is open; .task cancels the
            // loop when the view leaves or the slug changes.
            guard activeSlug != nil else { return }
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 10_000_000_000)
                if Task.isCancelled { break }
                await refresh(silent: true)
            }
        }
    }

    // MARK: sections

    private var entrySection: some View {
        Section {
            TextField("分享 slug 或完整分享链接", text: $slugInput)
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
                .font(.body.monospaced())
            SecureField(needsPassword ? "请输入分享密码" : "密码（无密码可留空）",
                        text: $password)
            Button {
                Task { await connect() }
            } label: {
                if loading {
                    HStack { ProgressView(); Text("打开中…") }
                } else {
                    Label(needsPassword ? "用密码打开" : "打开分享",
                          systemImage: "link")
                }
            }
            .disabled(loading
                      || slugInput.trimmingCharacters(
                            in: .whitespacesAndNewlines).isEmpty)
            if needsPassword {
                Text("该分享受密码保护，输入密码后重试。")
                    .font(.callout)
                    .foregroundStyle(.orange)
            }
        } header: {
            Text("以访客身份查看分享")
        } footer: {
            Text("链接形如 \(serverURL.absoluteString)/share/<slug>，也可以只粘贴 slug。")
        }
    }

    private var headerSection: some View {
        Section {
            if let title = meta?.title, !title.isEmpty {
                LabeledContent("标题", value: title)
            }
            if let provider = meta?.provider, !provider.isEmpty {
                LabeledContent("来源", value: provider)
            }
            LabeledContent("模式", value: mode == "screen" ? "终端画面" : "对话记录")
            if let expires = meta?.expiresAt, !expires.isEmpty {
                LabeledContent("有效期至", value: expires)
            }
            HStack(spacing: 12) {
                if allowInput {
                    Label("可发送", systemImage: "paperplane")
                }
                if meta?.allowModelSwitch == true {
                    Label("可切换模型", systemImage: "cpu")
                }
                if meta?.allowTerminal == true {
                    Label("可打开终端", systemImage: "terminal")
                }
            }
            .font(.caption)
            .foregroundStyle(.secondary)
            Button("换一个分享", role: .destructive) { reset() }
        }
    }

    private var messagesSection: some View {
        Section {
            let messages = transcript?.messages ?? []
            if messages.isEmpty {
                Text(loading ? "加载中…" : "暂无消息")
                    .foregroundStyle(.secondary)
            }
            ForEach(messages) { message in
                VStack(alignment: .leading, spacing: 4) {
                    Text(roleLabel(message.role))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    if message.isSystemNotice {
                        Text(message.text ?? "")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                            .textSelection(.enabled)
                    } else {
                        MarkdownView(text: message.text ?? "")
                    }
                }
                .padding(.vertical, 2)
            }
        }
    }

    private var screenSection: some View {
        Section {
            ScrollView([.horizontal, .vertical]) {
                Text(transcript?.content ?? "")
                    .font(.caption.monospaced())
                    .textSelection(.enabled)
                    .fixedSize(horizontal: true, vertical: false)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private var composer: some View {
        HStack(alignment: .bottom, spacing: 8) {
            TextField("发送给分享的会话…", text: $draft, axis: .vertical)
                .lineLimit(1...5)
                .textFieldStyle(.roundedBorder)
            Button {
                Task { await send() }
            } label: {
                Image(systemName: "arrow.up.circle.fill")
                    .font(.title2)
            }
            .disabled(sending
                      || draft.trimmingCharacters(
                            in: .whitespacesAndNewlines).isEmpty)
        }
        .padding(.horizontal)
        .padding(.vertical, 8)
        .background(.bar)
    }

    private func roleLabel(_ role: String?) -> String {
        switch role {
        case "user": return "用户"
        case "assistant": return "助手"
        case "system": return "系统"
        case "status", "interaction": return "状态"
        default: return role ?? ""
        }
    }

    // MARK: actions

    /// Accept a bare slug or a full …/share/{slug} link. A link's
    /// own origin wins over `serverURL` (guests paste links from
    /// wherever the share was created).
    static func parseSlug(_ input: String) -> (slug: String, origin: URL?)? {
        let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        if let marker = trimmed.range(of: "/share/") {
            let rest = String(trimmed[marker.upperBound...])
            let slug = rest.split(whereSeparator: { "/?#".contains($0) })
                .first.map(String.init) ?? ""
            guard !slug.isEmpty else { return nil }
            var origin: URL? = nil
            if let url = URL(string: trimmed),
               let scheme = url.scheme, let host = url.host {
                var comps = URLComponents()
                comps.scheme = scheme
                comps.host = host
                comps.port = url.port
                origin = comps.url
            }
            return (slug.removingPercentEncoding ?? slug, origin)
        }
        let slug = trimmed.split(whereSeparator: { "/?#".contains($0) })
            .first.map(String.init) ?? trimmed
        return slug.isEmpty ? nil : (slug, nil)
    }

    private func connect() async {
        guard let parsed = Self.parseSlug(slugInput) else {
            error = "无法识别分享链接或 slug"
            return
        }
        // Source change: drop the previous share's rows,
        // revision and permissions before any await, and
        // invalidate in-flight completions from it.
        let generation = gate.begin()
        meta = nil
        transcript = nil
        signature = nil
        sessionId = nil
        activeSlug = parsed.slug
        activeBase = parsed.origin
        loading = true
        defer { if gate.isCurrent(generation) { loading = false } }
        let guest = ShareGuestClient(baseURL: parsed.origin ?? serverURL,
                                     slug: parsed.slug)
        do {
            let freshMeta = try await guest.meta()
            guard gate.isCurrent(generation) else { return }
            meta = freshMeta
            needsPassword = false
            error = nil
            await refresh()
        } catch let guestError as ShareGuestError where guestError.status == 401 {
            guard gate.isCurrent(generation) else { return }
            // No cookie yet (or password required): login — with
            // the typed password, empty for open shares — then
            // retry meta once.
            do {
                try await guest.login(password: password)
                guard gate.isCurrent(generation) else { return }
                let freshMeta = try await guest.meta()
                guard gate.isCurrent(generation) else { return }
                meta = freshMeta
                needsPassword = false
                error = nil
                await refresh()
            } catch let retryError as ShareGuestError
                where retryError.status == 401 {
                guard gate.isCurrent(generation) else { return }
                meta = nil
                needsPassword = true
                error = password.isEmpty
                    ? nil
                    : "密码不正确，或分享已过期：\(retryError.message)"
            } catch {
                guard gate.isCurrent(generation) else { return }
                meta = nil
                needsPassword = true
                self.error = error.localizedDescription
            }
        } catch {
            guard gate.isCurrent(generation) else { return }
            meta = nil
            self.error = error.localizedDescription
        }
    }

    private func refresh(silent: Bool = false) async {
        guard let client, meta != nil else { return }
        let generation = gate.current
        let ticket = refreshGate.begin()
        let slug = activeSlug
        if !silent { loading = true }
        defer {
            if !silent, gate.isCurrent(generation),
               refreshGate.isCurrent(ticket) {
                loading = false
            }
        }
        do {
            // Legacy guest route: limit 40 + sig only,
            // distinct from the owner cursor API.
            let resp = try await client.transcript(
                signature: signature)
            guard gate.isCurrent(generation),
                  refreshGate.isCurrent(ticket),
                  activeSlug == slug else { return }
            switch ShareGuestLogic.applyDecision(
                currentSession: sessionId,
                responseSession: resp.sessionId,
                unchanged: resp.unchanged == true) {
            case .preserveRows:
                // Stub: keep rows/screen, apply the fresh
                // permissions it carries.
                if let permissions = resp.permissions,
                   var current = transcript {
                    current.permissions = permissions
                    transcript = current
                }
            case .replace:
                transcript = resp
                signature = resp.signature
                if let sid = resp.sessionId { sessionId = sid }
            case .clearSourceChanged:
                clearShareState()
                error = "共享会话已改变，请重新打开分享"
                return
            }
            if !silent { error = nil }
        } catch let guestError as ShareGuestError
            where ShareGuestLogic.isRevocation(
                status: guestError.status) {
            guard gate.isCurrent(generation),
                  refreshGate.isCurrent(ticket),
                  activeSlug == slug else { return }
            // Revoked/expired/source gone: clear rows,
            // revision and permissions back to entry.
            let wasAuth = guestError.status == 401
            clearShareState()
            needsPassword = wasAuth
            error = wasAuth
                ? "分享登录已失效，请重新输入密码"
                : "分享已失效或已被撤销"
        } catch {
            guard gate.isCurrent(generation),
                  refreshGate.isCurrent(ticket),
                  activeSlug == slug else { return }
            if !silent { self.error = error.localizedDescription }
        }
    }

    private func clearShareState() {
        gate.invalidate()
        refreshGate.invalidate()
        meta = nil
        transcript = nil
        signature = nil
        sessionId = nil
        activeSlug = nil
        activeBase = nil
        draft = ""
    }

    private func send() async {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let client, !text.isEmpty, !sending else { return }
        let generation = gate.current
        let slug = activeSlug
        sending = true
        defer { sending = false }
        do {
            try await client.sendInput(text: text)
            guard gate.isCurrent(generation),
                  activeSlug == slug else { return }
            draft = ""
            error = nil
            // Post-send refresh echoes sig like a poll:
            // the new row moves the revision, so this
            // still returns the fresh 40-row tail.
            await refresh(silent: true)
        } catch let guestError as ShareGuestError
            where ShareGuestLogic.isRevocation(
                status: guestError.status) {
            guard gate.isCurrent(generation),
                  activeSlug == slug else { return }
            // Send-side revocation clears exactly like a
            // refresh-side one: no stale rows/permissions
            // survive a revoked share.
            let wasAuth = guestError.status == 401
            clearShareState()
            needsPassword = wasAuth
            error = wasAuth
                ? "分享登录已失效，请重新输入密码"
                : "分享已失效或已被撤销"
        } catch {
            guard gate.isCurrent(generation),
                  activeSlug == slug else { return }
            self.error = error.localizedDescription
        }
    }

    private func reset() {
        clearShareState()
        needsPassword = false
        password = ""
        draft = ""
        error = nil
    }
}

// MARK: - guest client (no main token, share cookie only)

struct ShareGuestError: LocalizedError {
    var status: Int?
    var message: String
    var errorDescription: String? {
        if let status {
            let trimmed = message.trimmingCharacters(
                in: .whitespacesAndNewlines)
            return trimmed.isEmpty
                ? "服务器返回 \(status)（无详情），请稍后重试"
                : "服务器返回 \(status)：\(trimmed)"
        }
        return message
    }
}

private enum ShareGuestSession {
    static let shared: URLSession = {
        let cfg = URLSessionConfiguration.default
        // Shared storage: the share cookie is path-scoped to
        // /share/{slug}, so it cannot leak into /api requests
        // or overwrite the main login cookie.
        cfg.httpCookieStorage = .shared
        cfg.httpShouldSetCookies = true
        cfg.timeoutIntervalForRequest = 40
        return URLSession(configuration: cfg)
    }()
}

struct ShareGuestClient {
    let baseURL: URL
    let slug: String

    private var encodedSlug: String {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-_.")
        return slug.addingPercentEncoding(withAllowedCharacters: allowed)
            ?? slug
    }

    private func url(_ suffix: String,
                     query: [URLQueryItem] = []) throws -> URL {
        guard var comps = URLComponents(url: baseURL,
                                        resolvingAgainstBaseURL: false) else {
            throw ShareGuestError(status: nil, message: "服务器地址无效")
        }
        comps.percentEncodedPath = "/share/\(encodedSlug)\(suffix)".preservingEscapesEncodedPath
        comps.percentEncodedQuery = query.encodedQueryString
        guard let url = comps.url else {
            throw ShareGuestError(status: nil, message: "服务器地址无效")
        }
        return url
    }

    private func send(_ req: URLRequest) async throws -> Data {
        let (data, response) = try await ShareGuestSession.shared.data(for: req)
        guard let http = response as? HTTPURLResponse else { return data }
        guard (200..<300).contains(http.statusCode) else {
            throw ShareGuestError(status: http.statusCode,
                                  message: Self.detail(from: data))
        }
        return data
    }

    private static func detail(from data: Data) -> String {
        let object = try? JSONSerialization.jsonObject(with: data)
        if let dict = object as? [String: Any] {
            if let detail = dict["detail"] as? String { return detail }
            if let message = dict["message"] as? String { return message }
        }
        let text = String(data: data, encoding: .utf8) ?? ""
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "请求失败" : String(trimmed.prefix(200))
    }

    private func get<T: Decodable>(_ suffix: String,
                                   query: [URLQueryItem] = []) async throws -> T {
        var req = URLRequest(url: try url(suffix, query: query))
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        let data = try await send(req)
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch {
            throw ShareGuestError(
                status: nil,
                message: "响应解码失败：\(error.localizedDescription)")
        }
    }

    func meta() async throws -> ShareGuestMeta {
        try await get("/api/meta")
    }

    /// POST /share/{slug}/login, form-urlencoded. Answers 303 +
    /// Set-Cookie; URLSession follows the redirect and stores the
    /// cookie, so success is simply "no error" — meta() after is
    /// the real check. Empty password = open share.
    func login(password: String) async throws {
        var req = URLRequest(url: try url("/login"))
        req.httpMethod = "POST"
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-_.~")
        let encoded = password.addingPercentEncoding(
            withAllowedCharacters: allowed) ?? password
        req.httpBody = Data("password=\(encoded)".utf8)
        req.setValue("application/x-www-form-urlencoded",
                     forHTTPHeaderField: "Content-Type")
        _ = try await send(req)
    }

    func transcript(signature: String? = nil) async throws -> ShareGuestTranscript {
        try await get(
            "/api/transcript",
            query: ShareGuestLogic.transcriptQuery(
                signature: signature).map {
                    URLQueryItem(name: $0.name, value: $0.value)
                })
    }

    /// POST /share/{slug}/api/input {text, submit:true} → {status}.
    @discardableResult
    func sendInput(text: String) async throws -> String? {
        struct InputResult: Decodable {
            var status: String?
            enum CodingKeys: String, CodingKey { case status }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                status = c.flexibleString(forKey: .status)
            }
        }
        var req = URLRequest(url: try url("/api/input"))
        req.httpMethod = "POST"
        req.httpBody = try JSONSerialization.data(
            withJSONObject: ["text": text, "submit": true])
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let data = try await send(req)
        return (try? JSONDecoder().decode(InputResult.self, from: data))?.status
    }
}

// MARK: - guest models (tolerant decoding)

struct ShareGuestMeta: Decodable {
    var slug: String?
    var title: String?
    var provider: String?
    /// "transcript" | "screen"
    var mode: String?
    var allowInput: Bool?
    var allowModelSwitch: Bool?
    var allowTerminal: Bool?
    var passwordProtected: Bool?
    var expiresAt: String?

    enum CodingKeys: String, CodingKey {
        case slug, title, provider, mode
        case allowInput = "allow_input"
        case allowModelSwitch = "allow_model_switch"
        case allowTerminal = "allow_terminal"
        case passwordProtected = "password_protected"
        case expiresAt = "expires_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        slug = c.flexibleString(forKey: .slug)
        title = c.flexibleString(forKey: .title)
        provider = c.flexibleString(forKey: .provider)
        mode = c.flexibleString(forKey: .mode)
        allowInput = c.flexibleBool(forKey: .allowInput)
        allowModelSwitch = c.flexibleBool(forKey: .allowModelSwitch)
        allowTerminal = c.flexibleBool(forKey: .allowTerminal)
        passwordProtected = c.flexibleBool(forKey: .passwordProtected)
        expiresAt = c.flexibleString(forKey: .expiresAt)
    }
}

struct ShareGuestPermissions: Decodable {
    var allowInput: Bool?
    var allowModelSwitch: Bool?
    var allowTerminal: Bool?

    enum CodingKeys: String, CodingKey {
        case allowInput = "allow_input"
        case allowModelSwitch = "allow_model_switch"
        case allowTerminal = "allow_terminal"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        allowInput = c.flexibleBool(forKey: .allowInput)
        allowModelSwitch = c.flexibleBool(forKey: .allowModelSwitch)
        allowTerminal = c.flexibleBool(forKey: .allowTerminal)
    }
}

struct ShareGuestTranscript: Decodable {
    var messages: [ChatMessage]?
    var permissions: ShareGuestPermissions?
    var mode: String?
    /// Terminal screen text in screen mode.
    var content: String?
    var signature: String?
    var unchanged: Bool?
    var sessionId: String?

    enum CodingKeys: String, CodingKey {
        case messages, permissions, mode, content, signature
        case unchanged
        case sessionId = "session_id"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        messages = try? c.decode([ChatMessage].self, forKey: .messages)
        permissions = try? c.decode(ShareGuestPermissions.self,
                                    forKey: .permissions)
        mode = c.flexibleString(forKey: .mode)
        content = c.flexibleString(forKey: .content)
        signature = c.flexibleString(forKey: .signature)
        unchanged = c.flexibleBool(forKey: .unchanged)
        sessionId = c.flexibleString(forKey: .sessionId)
    }
}
