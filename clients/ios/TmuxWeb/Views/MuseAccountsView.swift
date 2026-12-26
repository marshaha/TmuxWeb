import SwiftUI
import WebKit

/// Muse headless accounts: list / probe / delete, per-account and
/// global headless switches, WKWebView login-export bridge, and the
/// optional server browser (noVNC) login. Credentials never touch
/// local storage: the bridge hands cookies+storage straight to the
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
    @State private var browserSession: BrowserLoginSession?
    @State private var busy = false
    @State private var pendingDelete: MuseAccount?
    @State private var editing: MuseAccount?

    var body: some View {
        Form {
            Section {
                Toggle("启用 headless 后端", isOn: Binding(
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
                Text("Headless（默认关闭）")
            } footer: {
                Text("daemon 用 Noise 直连 side chat，发送前失败回退 hook，发送后不回退。服务器浏览器登录是一次性容器（headful Chromium + noVNC，经宿主机 7890 代理），仅 tailnet，导出后销毁容器/profile 不持久化；默认关闭。")
            }
            Section("账号") {
                if accounts.isEmpty {
                    Text("还没有账号。用下方登录导出，或在 Web 设置里导入。")
                        .foregroundStyle(.secondary)
                }
                ForEach(accounts) { account in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Text(account.name).font(.headline)
                            Spacer()
                            Toggle("headless", isOn: Binding(
                                get: { account.headlessEnabled },
                                set: { value in
                                    Task {
                                        await patchAccount(account, value)
                                    }
                                }))
                                .labelsHidden()
                        }
                        Text("\(account.id) · Muse \(account.museId ?? "未绑定") · cookie \(account.cookieCount) · \(account.source) · 指纹 \(account.fingerprint)\(account.lastProbeState.map { " · probe \($0)" } ?? "")")
                            .font(.footnote).foregroundStyle(.secondary)
                        HStack {
                            Button("编辑") { editing = account }
                            Button("Probe") {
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
                Text("本机登录：WKWebView 打开 Muse 登录页，你亲自登录后点导出，cookie 与 storage 经 bridge 直达服务器加密存储，不落本机。服务器登录同理，密码只进 Muse 登录页。")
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
                    Toggle("headless 后端", isOn: $headlessEnabled)
                    Text("\(account.id) · cookie \(account.cookieCount) · \(account.source) · 指纹 \(account.fingerprint)\(account.lastProbeState.map { " · probe \($0)" } ?? "")")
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
                    Button("重新登录（替换凭据）") {
                        showingRelogin = true
                    }
                    Button("Probe") { Task { await probe() } }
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
