import SwiftUI
import WebKit

/// Muse headless accounts: list / probe / delete, per-account and
/// global headless switches, pure headless identifier+OTP login
/// (the default), WKWebView login-export bridge, and the
/// optional server browser (noVNC) login as fallbacks.
/// Credentials never touch local storage: the bridge hands
/// cookies+storage straight to the
/// plugin's encrypted account store.
struct MuseAccountsView: View {
    let api: APIClient

    @State private var accounts: [MuseAccount] = []
    @State private var settings: MuseHeadlessSettings?
    @State private var error: String?
    @State private var notice: String?
    @State private var name = ""
    @State private var museId = ""
    @State private var showingLogin = false
    @State private var showingHeadlessLogin = false
    @State private var browserSession: BrowserLoginSession?
    @State private var busy = false
    @State private var pendingDelete: MuseAccount?
    @State private var editing: MuseAccount?

    var body: some View {
        Form {
            MuseLinksSection(api: api)
            Section {
                Toggle("启用 Noise 直连（headless worker）", isOn: Binding(
                    get: { settings?.headlessEnabled ?? false },
                    set: { value in Task { await patch(headless: value) } }))
                Toggle("启用服务器浏览器登录", isOn: Binding(
                    get: { settings?.browserLoginEnabled ?? false },
                    set: { value in
                        Task { await patch(browserLogin: value) }
                    }))
                if let settings, !settings.browserAvailable {
                    Text("服务器缺少组件：\(settings.browserMissing.joined(separator: "、"))")
                        .font(.footnote).foregroundStyle(.secondary)
                }
            } header: {
                Text("Noise 直连（默认关闭）")
            } footer: {
                Text("只有 Noise 才能直连 side chat 并产生原生轮次；headless 只是 worker 无浏览器运行的方式，不是另一条直连通道。默认关闭，启用后还需为下方账号单独开启 Noise 直连；关闭时账号 side chat 不能直连。发送前失败回退 hook，发送后不回退，避免重复发送。服务器浏览器登录是一次性容器（headful Chromium + noVNC，经宿主机 7890 代理），仅 tailnet，导出后销毁容器/profile 不持久化；默认关闭。")
            }
            Section("账号") {
                if accounts.isEmpty {
                    Text("还没有账号。用下方验证码登录添加，或在 Web 设置里导入。")
                        .foregroundStyle(.secondary)
                }
                ForEach(accounts) { account in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Text(account.name).font(.headline)
                            Spacer()
                            Toggle("Noise 直连", isOn: Binding(
                                get: { account.headlessEnabled },
                                set: { value in
                                    Task {
                                        await patchAccount(account, value)
                                    }
                                }))
                                .labelsHidden()
                        }
                        if let email = account.email {
                            Text("邮箱 \(email)")
                                .font(.footnote).foregroundStyle(.secondary)
                        }
                        Text("\(account.id) · Muse \(account.museId ?? "未绑定") · cookie \(account.cookieCount) · \(account.source) · 指纹 \(account.fingerprint)\(account.lastProbeState.map { " · 连接状态 \($0)" } ?? "")")
                            .font(.footnote).foregroundStyle(.secondary)
                        HStack {
                            Button("编辑") { editing = account }
                            Button("检测连接状态") {
                                Task { await probe(account) }
                            }
                            Button("删除", role: .destructive) {
                                pendingDelete = account
                            }
                        }
                        .font(.footnote)
                    }
                }
            }
            Section {
                TextField("账号名字", text: $name)
                TextField("绑定 muse_id（可选）", text: $museId)
                    .autocapitalization(.none).autocorrectionDisabled()
                Button("验证码登录（推荐）") {
                    showingHeadlessLogin = true
                }
                .buttonStyle(.borderedProminent)
                Text("备选方式")
                    .font(.footnote).foregroundStyle(.secondary)
                Button("在本机浏览器登录并导出") { showingLogin = true }
                Button("在服务器浏览器登录（noVNC）") {
                    Task { await startBrowserLogin() }
                }
                .disabled(!(settings?.browserLoginEnabled ?? false)
                          || !(settings?.browserAvailable ?? false)
                          || busy)
                if browserSession != nil {
                    Button("完成登录，导出会话到账号库") {
                        Task { await exportBrowserLogin() }
                    }
                    Button("停止服务器浏览器", role: .destructive) {
                        Task { await stopBrowserLogin() }
                    }
                }
            } header: {
                Text("添加账号")
            } footer: {
                Text("首选验证码登录：纯 headless，填邮箱/手机号收验证码即可，不开浏览器。备选的本机登录：WKWebView 打开 Muse 登录页，你亲自登录后点导出，cookie 与 storage 经 bridge 直达服务器加密存储，不落本机。服务器登录同理，密码只进 Muse 登录页。")
            }
            if let browserSession,
               let url = api.browserLoginVNCURL(session: browserSession) {
                Section("服务器浏览器") {
                    ServerBrowserView(api: api, url: url)
                        .frame(height: 520)
                }
            }
            if let notice {
                Section { Text(notice).foregroundStyle(.green) }
            }
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
        }
        .navigationTitle("Muse 账号")
        .navigationBarTitleDisplayMode(.inline)
        .confirmationDialog(
            "删除账号 \(pendingDelete?.name ?? "") 及其加密凭据？",
            isPresented: Binding(
                get: { pendingDelete != nil },
                set: { if !$0 { pendingDelete = nil } }),
            titleVisibility: .visible
        ) {
            Button("删除", role: .destructive) {
                if let account = pendingDelete {
                    pendingDelete = nil
                    Task { await delete(account) }
                }
            }
            Button("取消", role: .cancel) { pendingDelete = nil }
        }
        .sheet(item: $editing) { account in
            MuseAccountEditView(api: api, account: account) {
                Task { await reload() }
            }
        }
        .task { await reload() }
        .refreshable { await reload() }
        .sheet(isPresented: $showingHeadlessLogin) {
            MuseHeadlessLoginView(api: api, initialName: name) {
                account in
                Task { await headlessLoginDone(account) }
            }
        }
        .sheet(isPresented: $showingLogin) {
            MuseLoginExportView { credential in
                showingLogin = false
                Task { await importCredential(credential) }
            }
        }
        .onDisappear {
            // Leaving stops the server browser: no unattended
            // logged-in container behind a live VNC session.
            if let browserSession {
                Task { try? await api.stopBrowserLogin(
                    session: browserSession) }
                self.browserSession = nil
            }
        }
    }

    private func reload() async {
        do {
            accounts = try await api.museAccounts()
            settings = try await api.museHeadlessSettings()
            error = nil
        } catch {
            self.error = await api.mapPluginError(
                name: "muse", displayName: "Muse", error)
                .localizedDescription
        }
    }

    private func patch(headless: Bool? = nil,
                       browserLogin: Bool? = nil) async {
        do {
            try await api.patchMuseHeadlessSettings(
                headless: headless, browserLogin: browserLogin)
            notice = "设置已保存"
            await reload()
        } catch { self.error = error.localizedDescription }
    }

    private func patchAccount(_ account: MuseAccount,
                              _ value: Bool) async {
        do {
            try await api.patchMuseAccount(id: account.id,
                                           headlessEnabled: value)
            await reload()
        } catch { self.error = error.localizedDescription }
    }

    private func probe(_ account: MuseAccount) async {
        do {
            notice = try await api.probeMuseAccount(id: account.id)
            await reload()
        } catch { self.error = error.localizedDescription }
    }

    private func delete(_ account: MuseAccount) async {
        do {
            try await api.deleteMuseAccount(id: account.id)
            notice = "账号已删除"
            await reload()
        } catch { self.error = error.localizedDescription }
    }

    private func headlessLoginDone(_ account: MuseAccount?) async {
        notice = "账号已登录（凭据加密存储，不回显）"
        // The muse_id field above applies to every add path; the
        // headless start call itself takes no muse_id, so bind it
        // right after, keeping the account's other fields as-is.
        let bound = museId.trimmingCharacters(in: .whitespaces)
        var bindError: String?
        if let account, !bound.isEmpty {
            do {
                try await api.patchMuseAccount(
                    id: account.id, name: account.name,
                    museId: bound, enabled: account.enabled,
                    headlessEnabled: account.headlessEnabled,
                    proxy: account.proxy ?? "")
            } catch {
                bindError = "账号已登录，但绑定 muse_id 失败：\(error.localizedDescription)"
            }
        }
        await reload()
        if let bindError { error = bindError }
    }

    private func importCredential(_ credential: [String: Any]) async {
        do {
            _ = try await api.importMuseAccount(
                credential: credential, name: name,
                museId: museId.isEmpty ? nil : museId,
                source: "ios_wkwebview")
            notice = "账号已导入（凭据加密存储，不回显）"
            await reload()
        } catch { self.error = error.localizedDescription }
    }

    private func startBrowserLogin() async {
        busy = true
        defer { busy = false }
        do {
            browserSession = try await api.startBrowserLogin(
                name: name, museId: museId.isEmpty ? nil : museId)
            notice = "服务器浏览器已启动，在下方画面里登录"
        } catch { self.error = error.localizedDescription }
    }

    private func exportBrowserLogin() async {
        guard let browserSession else { return }
        do {
            _ = try await api.exportBrowserLogin(
                session: browserSession, name: name,
                museId: museId.isEmpty ? nil : museId)
            self.browserSession = nil
            notice = "会话已导出到加密账号库"
            await reload()
        } catch { self.error = error.localizedDescription }
    }

    private func stopBrowserLogin() async {
        guard let browserSession else { return }
        try? await api.stopBrowserLogin(session: browserSession)
        self.browserSession = nil
        notice = "服务器浏览器已停止"
    }
}

/// Pure headless login sheet -- the default way to add or
/// re-login an account: identifier, then the one-time code sent
/// to it. No browser anywhere; the server runs the sign-in flow
/// and stores the resulting session in its encrypted account
/// store. Shared by the settings page, the sidebar account
/// editor (re-login, `account` set) and the sidebar new-chat
/// dialog (first account). Polling lives and dies with this
/// sheet: 1.5s status checks only while presented, unchanged
/// states never touch @State, and leaving cancels the server
/// session -- the sidebar/settings lists see nothing but the
/// final onDone reload.
struct MuseHeadlessLoginView: View {
    let api: APIClient
    var account: MuseAccount?
    var initialName: String = ""
    var onDone: (MuseAccount?) -> Void = { _ in }

    @Environment(\.dismiss) private var dismiss
    @State private var name: String
    @State private var identifier = ""
    @State private var code = ""
    @State private var session: HeadlessLoginSession?
    @State private var busy = false
    @State private var error: String?
    @State private var pollTask: Task<Void, Never>?
    @State private var finished = false

    init(api: APIClient, account: MuseAccount? = nil,
         initialName: String = "",
         onDone: @escaping (MuseAccount?) -> Void = { _ in }) {
        self.api = api
        self.account = account
        self.initialName = initialName
        self.onDone = onDone
        _name = State(initialValue: account?.name ?? initialName)
    }

    private var state: String? { session?.state }
    private var inFlight: Bool {
        state == "starting" || state == "need_otp"
            || state == "verifying"
    }

    var body: some View {
        NavigationStack {
            Form {
                if state == "done" {
                    Section {
                        Label("登录成功", systemImage: "checkmark.circle.fill")
                            .foregroundStyle(.green)
                        if let done = session?.account {
                            Text("\(done.name) · cookie \(done.cookieCount) · 指纹 \(done.fingerprint)")
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        }
                        Button("完成") { dismiss() }
                            .buttonStyle(.borderedProminent)
                    }
                } else if inFlight {
                    Section {
                        HStack(spacing: 10) {
                            ProgressView()
                            Text(statusText)
                        }
                        Text("验证码已发送到 \(identifier.trimmingCharacters(in: .whitespaces))")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                        if let detail = session?.detail, !detail.isEmpty {
                            Text(detail)
                                .font(.footnote)
                                .foregroundStyle(.orange)
                        }
                    }
                    if state == "need_otp" {
                        Section {
                            TextField("验证码", text: $code)
                                .keyboardType(.numberPad)
                                .textContentType(.oneTimeCode)
                                .autocapitalization(.none)
                                .autocorrectionDisabled()
                            Button(busy ? "验证中…" : "提交验证码") {
                                Task { await submitOTP() }
                            }
                            .buttonStyle(.borderedProminent)
                            .disabled(busy || trimmedCode.count < 4)
                            Button("重新发送验证码") {
                                Task { await resend() }
                            }
                            .disabled(busy)
                        } footer: {
                            Text("没收到或已过期就重新发送；多次输错会终止本次登录。")
                        }
                    }
                } else {
                    Section {
                        TextField("账号名字", text: $name)
                        TextField("邮箱或手机号", text: $identifier)
                            .keyboardType(.emailAddress)
                            .textContentType(.username)
                            .autocapitalization(.none)
                            .autocorrectionDisabled()
                        Button(busy ? "发送中…" : "发送验证码") {
                            Task { await start() }
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(busy || identifier
                            .trimmingCharacters(in: .whitespaces)
                            .isEmpty)
                    } header: {
                        Text(account == nil ? "验证码登录" : "验证码重新登录")
                    } footer: {
                        Text("纯 headless：服务器向该邮箱/手机号发送 Muse 登录验证码，你把收到的验证码填回来即可，不打开浏览器，凭据加密存服务器、不落本机。")
                    }
                    if state == "error" {
                        Section {
                            Text(session?.detail ?? "登录失败，请重试")
                                .foregroundStyle(.red)
                        }
                    }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle(account == nil ? "添加 Muse 账号" : "重新登录")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if state != "done" {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("取消") {
                            Task { await cancelSession() }
                            dismiss()
                        }
                    }
                }
            }
            .onDisappear {
                // Swipe-dismiss must not leave a live server
                // session waiting for a code nobody will type.
                pollTask?.cancel()
                pollTask = nil
                if let current = session, !current.isTerminal,
                   !finished {
                    Task {
                        try? await api.cancelHeadlessLogin(
                            id: current.id)
                    }
                }
            }
        }
    }

    private var statusText: String {
        switch state {
        case "starting": return "正在发送验证码…"
        case "need_otp": return "等待输入验证码"
        case "verifying": return "正在验证…"
        default: return ""
        }
    }

    private var trimmedCode: String {
        code.filter { !$0.isWhitespace }
    }

    private func start() async {
        let trimmedIdentifier = identifier
            .trimmingCharacters(in: .whitespaces)
        let trimmedName = name.trimmingCharacters(in: .whitespaces)
        busy = true
        error = nil
        session = nil   // drop a previous error session on retry
        defer { busy = false }
        do {
            let fresh = try await api.startHeadlessLogin(
                name: trimmedName.isEmpty
                    ? trimmedIdentifier : trimmedName,
                identifier: trimmedIdentifier,
                accountId: account?.id)
            session = fresh
            code = ""
            if fresh.isTerminal {
                apply(fresh)
            } else {
                startPolling(id: fresh.id)
            }
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func submitOTP() async {
        guard let current = session else { return }
        busy = true
        error = nil
        defer { busy = false }
        do {
            let fresh = try await api.submitHeadlessLoginOTP(
                id: current.id, code: trimmedCode)
            // A bare ack (no id echoed) is fine: the poll loop
            // already running picks up verifying/done/error.
            if fresh.id == current.id { apply(fresh) }
            if session?.state == "need_otp" { code = "" }
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func resend() async {
        await cancelSession()
        code = ""
        await start()
    }

    private func cancelSession() async {
        pollTask?.cancel()
        pollTask = nil
        guard let current = session, !current.isTerminal else {
            session = nil
            return
        }
        session = nil
        try? await api.cancelHeadlessLogin(id: current.id)
    }

    /// Fold one status payload in. Stale polls (previous session
    /// after a resend) and unchanged states are dropped so the
    /// form -- and the code field being typed in -- is not
    /// re-rendered every poll tick.
    private func apply(_ fresh: HeadlessLoginSession) {
        if let current = session, current.id != fresh.id { return }
        if let current = session, !fresh.isTerminal,
           current.state == fresh.state,
           current.detail == fresh.detail {
            return
        }
        if session?.state == "verifying", fresh.state == "need_otp" {
            code = ""   // wrong code: fresh entry, detail explains
        }
        session = fresh
        error = nil
        if fresh.state == "done", !finished {
            finished = true
            onDone(fresh.account)
        }
    }

    private func startPolling(id: String) {
        pollTask?.cancel()
        pollTask = Task {
            var failures = 0
            let deadline = Date().addingTimeInterval(300)
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                if Task.isCancelled { return }
                if Date() > deadline {
                    await cancelSession()
                    error = "等待超时，登录已取消，请重试"
                    return
                }
                do {
                    let fresh = try await api.headlessLoginStatus(
                        id: id)
                    failures = 0
                    apply(fresh)
                    if fresh.isTerminal { return }
                } catch {
                    failures += 1
                    if failures >= 5 {
                        self.error = "状态查询失败：\(error.localizedDescription)（仍在重试，可取消后重来）"
                    }
                }
            }
        }
    }
}

/// WKWebView login + export bridge. The page loads the real Muse
/// login; the user signs in personally. Export collects cookies
/// (including httpOnly, via WKHTTPCookieStore) plus local/session
/// storage (via a script-message bridge) and hands the bundle to
/// the caller exactly once.
struct MuseLoginExportView: View {
    var onExport: ([String: Any]) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var exporting = false
    @State private var error: String?
    private let bridge = MuseExportBridge()

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                MuseLoginWebView(bridge: bridge)
                if let error {
                    Text(error).foregroundStyle(.red)
                        .font(.footnote).padding(8)
                }
                Button(exporting ? "导出中…" : "已登录，导出会话") {
                    exporting = true
                    bridge.export { result in
                        exporting = false
                        switch result {
                        case .success(let credential):
                            onExport(credential)
                        case .failure(let failure):
                            error = failure.localizedDescription
                        }
                    }
                }
                .buttonStyle(.borderedProminent)
                .disabled(exporting)
                .padding()
            }
            .navigationTitle("登录 Muse")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
            }
        }
    }
}

final class MuseExportBridge: NSObject, WKScriptMessageHandler {
    weak var webView: WKWebView?
    private var completion: ((Result<[String: Any], Error>) -> Void)?
    private var storage: [String: Any] = [:]

    func userContentController(
            _ controller: WKUserContentController,
            didReceive message: WKScriptMessage) {
        guard message.name == "museExport",
              let body = message.body as? [String: Any] else { return }
        storage = body
        finish()
    }

    func export(_ completion: @escaping (Result<[String: Any], Error>) -> Void) {
        guard let webView else {
            completion(.failure(APIError.http(0, "登录页未就绪")))
            return
        }
        self.completion = completion
        webView.evaluateJavaScript("""
            window.webkit.messageHandlers.museExport.postMessage({
              href: location.href, ua: navigator.userAgent,
              local: Object.fromEntries(Object.entries(localStorage)),
              session: Object.fromEntries(Object.entries(sessionStorage))
            })
            """) { [weak self] _, error in
            if let error {
                self?.completion?(.failure(error))
                self?.completion = nil
            }
        }
    }

    private func finish() {
        guard let completion, let webView else { return }
        self.completion = nil
        let storage = self.storage
        webView.configuration.websiteDataStore.httpCookieStore
            .getAllCookies { cookies in
                let relevant = cookies.filter { cookie in
                    let domain = cookie.domain
                        .trimmingCharacters(in: CharacterSet(charactersIn: "."))
                    return ["metaaivm.com", "muse.ai", "meta.ai"]
                        .contains { domain == $0 || domain.hasSuffix("." + $0) }
                }
                guard !relevant.isEmpty else {
                    completion(.failure(APIError.http(
                        0, "还没有可导出的登录会话：请先完成登录")))
                    return
                }
                completion(.success([
                    "version": 1,
                    "source": "ios_wkwebview",
                    "origin": storage["href"] as? String ?? "",
                    "user_agent": storage["ua"] as? String ?? "",
                    "cookies": relevant.map { cookie in
                        ["name": cookie.name, "value": cookie.value,
                         "domain": cookie.domain, "path": cookie.path,
                         "expires": cookie.expiresDate?
                            .timeIntervalSince1970 as Any,
                         "secure": cookie.isSecure,
                         "httpOnly": cookie.isHTTPOnly] as [String: Any]
                    },
                    "storage": [
                        "local": storage["local"] as? [String: Any] ?? [:],
                        "session": storage["session"] as? [String: Any] ?? [:],
                    ],
                ]))
            }
    }
}

struct MuseLoginWebView: UIViewRepresentable {
    let bridge: MuseExportBridge

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        config.userContentController.add(bridge, name: "museExport")
        let view = WKWebView(frame: .zero, configuration: config)
        bridge.webView = view
        view.load(URLRequest(url: URL(string: "https://muse.ai/")!))
        return view
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}
}

/// Embedded noVNC for the server browser. The owner's session
/// cookie is copied into the web view's store so the plugin's
/// owner+tailnet gate passes; the per-session token rides the URL.
struct ServerBrowserView: UIViewRepresentable {
    let api: APIClient
    let url: URL

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        let view = WKWebView(frame: .zero, configuration: config)
        Task {
            try? await api.establishSession()
            let cookies = HTTPCookieStorage.shared.cookies(
                for: api.config.baseURL) ?? []
            for cookie in cookies {
                await config.websiteDataStore.httpCookieStore
                    .setCookie(cookie)
            }
            view.load(URLRequest(url: url))
        }
        return view
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}
}


/// Shared account editor: settings page and sidebar account group
/// both present this sheet. Alias / bound muse / switches / proxy,
/// re-login (WKWebView export replaces the credential in place),
/// probe, delete with confirmation.
struct MuseAccountEditView: View {
    let api: APIClient
    let account: MuseAccount
    var onChange: () -> Void = {}

    @Environment(\.dismiss) private var dismiss
    @State private var name: String
    @State private var museId: String
    @State private var enabled: Bool
    @State private var headlessEnabled: Bool
    @State private var proxy: String
    @State private var error: String?
    @State private var notice: String?
    @State private var busy = false
    @State private var showingRelogin = false
    @State private var showingHeadlessRelogin = false
    @State private var confirmingDelete = false

    init(api: APIClient, account: MuseAccount,
         onChange: @escaping () -> Void = {}) {
        self.api = api
        self.account = account
        self.onChange = onChange
        _name = State(initialValue: account.name)
        _museId = State(initialValue: account.museId ?? "")
        _enabled = State(initialValue: account.enabled)
        _headlessEnabled = State(initialValue: account.headlessEnabled)
        _proxy = State(initialValue: account.proxy ?? "")
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("账号") {
                    TextField("别名", text: $name)
                    TextField("绑定 muse_id（可选）", text: $museId)
                        .autocapitalization(.none)
                        .autocorrectionDisabled()
                    Toggle("启用账号", isOn: $enabled)
                    Toggle("Noise 直连（headless worker）", isOn: $headlessEnabled)
                    if let email = account.email {
                        LabeledContent("邮箱", value: email)
                    }
                    Text("\(account.id) · cookie \(account.cookieCount) · \(account.source) · 指纹 \(account.fingerprint)\(account.lastProbeState.map { " · 连接状态 \($0)" } ?? "")")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                Section {
                    TextField("http://127.0.0.1:7890", text: $proxy)
                        .autocapitalization(.none)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                } header: {
                    Text("代理（可选）")
                } footer: {
                    Text("留空用服务器默认代理。支持 http/https/socks5，不接受内嵌账号密码。")
                }
                Section {
                    Button("重新登录（验证码，推荐）") {
                        showingHeadlessRelogin = true
                    }
                    .buttonStyle(.borderedProminent)
                    Button("备选：本机浏览器重新登录") {
                        showingRelogin = true
                    }
                    Button("检测连接状态") { Task { await probe() } }
                    Button("删除账号", role: .destructive) {
                        confirmingDelete = true
                    }
                }
                if let notice {
                    Section { Text(notice).foregroundStyle(.green) }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("编辑账号")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("保存") { Task { await save() } }
                        .disabled(busy
                            || name.trimmingCharacters(
                                in: .whitespaces).isEmpty)
                }
            }
            .confirmationDialog(
                "删除账号 \(account.name) 及其加密凭据？",
                isPresented: $confirmingDelete,
                titleVisibility: .visible
            ) {
                Button("删除", role: .destructive) {
                    Task { await delete() }
                }
                Button("取消", role: .cancel) {}
            }
            .sheet(isPresented: $showingHeadlessRelogin) {
                MuseHeadlessLoginView(api: api, account: account) { _ in
                    notice = "已重新登录，凭据已替换"
                    onChange()
                }
            }
            .sheet(isPresented: $showingRelogin) {
                MuseLoginExportView { credential in
                    showingRelogin = false
                    Task { await relogin(credential) }
                }
            }
        }
    }

    private func save() async {
        busy = true
        defer { busy = false }
        do {
            try await api.patchMuseAccount(
                id: account.id,
                name: name.trimmingCharacters(in: .whitespaces),
                museId: museId.isEmpty ? nil : museId,
                enabled: enabled,
                headlessEnabled: headlessEnabled,
                proxy: proxy)
            onChange()
            dismiss()
        } catch { self.error = error.localizedDescription }
    }

    private func relogin(_ credential: [String: Any]) async {
        do {
            try await api.reloginMuseAccount(
                id: account.id, credential: credential)
            notice = "已重新登录，凭据已替换"
            onChange()
        } catch { self.error = error.localizedDescription }
    }

    private func probe() async {
        do {
            notice = try await api.probeMuseAccount(id: account.id)
            onChange()
        } catch { self.error = error.localizedDescription }
    }

    private func delete() async {
        do {
            try await api.deleteMuseAccount(id: account.id)
            onChange()
            dismiss()
        } catch { self.error = error.localizedDescription }
    }
}
