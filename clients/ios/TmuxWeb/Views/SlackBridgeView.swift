import SwiftUI
import UIKit
import WebKit

/// Slack Bridge for one external bot (0.238-0.240, Web
/// settings.js openSlack parity): status checks, background
/// creation wizard (config token -> Slack OAuth in an
/// in-app web view -> message-link lookup -> confirm target
/// -> forwarding enabled), manual manifest/connect fallback,
/// synthetic thread test, disconnect. Credentials live only
/// in this view's state until the one request that sends
/// them, and are cleared on every status revision change,
/// completion, and disappearance — never stored or logged.
struct SlackBridgeView: View {
    let api: APIClient
    let botName: String
    var webhookUrl: String?

    @State private var status: SlackStatus?
    @State private var loaded = false
    @State private var busy = false
    @State private var error: String?
    @State private var notice: String?
    @State private var kind = "private"
    @State private var configToken = ""
    @State private var messageLink = ""
    @State private var channel = ""
    @State private var peer = ""
    @State private var botToken = ""
    @State private var signingSecret = ""
    @State private var showInstall = false
    @State private var confirmTest = false
    @State private var confirmRemove = false
    @State private var confirmReplace = false
    @State private var generation = 0
    @State private var pollTask: Task<Void, Never>?

    private var origin: String? {
        SlackLogic.httpsOrigin(api.config.baseURL)
    }

    private var callback: String? {
        origin.map {
            SlackLogic.callbackURL(origin: $0, botName: botName)
        }
    }

    private var scopeKey: String {
        api.config.profileId + "|"
            + RoomLogic.canonicalServer(api.config.baseURL)
            + "|slack|" + botName
    }

    var body: some View {
        List {
            Section {
                Text("每个机器人使用独立的 Slack 应用。选专用频道，频道成员可见主聊新消息。分聊和文件保持原通路。")
                    .font(.callout).foregroundStyle(.secondary)
                if let status {
                    checksGrid(status)
                    Text(statusLine(status))
                        .font(.callout)
                } else if !loaded {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("读取 Slack 状态…")
                            .foregroundStyle(.secondary)
                    }
                }
                Button("刷新状态") {
                    Task { await refresh() }
                }
                .disabled(busy)
            }
            if let error {
                Section {
                    Text(error).foregroundStyle(.red)
                        .font(.callout)
                }
            }
            if let notice {
                Section {
                    Text(notice).foregroundStyle(.green)
                        .font(.callout)
                }
            }
            if webhookConflict {
                Section {
                    Text(SlackLogic.webhookWarning)
                        .foregroundStyle(.orange)
                }
            } else if origin == nil {
                Section {
                    Text("请从 Slack 可访问的 HTTPS 地址打开 TmuxWeb。当前服务器地址无法生成有效回调。")
                        .foregroundStyle(.orange)
                }
            } else if let status {
                if let setup = status.setup {
                    setupSection(setup)
                } else if !status.enabled {
                    createSection
                    manualSection(status)
                } else {
                    connectedSection(status)
                    manualSection(status)
                }
            }
        }
        .navigationTitle(botName + " · Slack")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await refresh() }
        .task { await refresh() }
        .onDisappear {
            generation += 1
            pollTask?.cancel()
            clearSecrets()
        }
        .sheet(isPresented: $showInstall) {
            if let url = api.slackInstallURL(botName: botName) {
                SlackInstallWebView(url: url,
                                    baseURL: api.config.baseURL)
                    .ignoresSafeArea()
            }
        }
        .onChange(of: showInstall) { _, shown in
            if !shown {
                Task { await refresh() }
            }
        }
        .confirmationDialog(
            "向已保存的频道 \(status?.channel ?? "") 发送一条固定测试消息？",
            isPresented: $confirmTest,
            titleVisibility: .visible) {
            Button("发送测试") {
                Task { await runTest() }
            }
            Button("取消", role: .cancel) {}
        }
        .confirmationDialog(
            "更改连接会让待答问题回到信箱。原 Slack 线程将停止接收回复。继续？",
            isPresented: $confirmRemove,
            titleVisibility: .visible) {
            Button("断开 Slack", role: .destructive) {
                Task { await disconnect() }
            }
            Button("取消", role: .cancel) {}
        }
        .confirmationDialog(
            "更改连接会让待答问题回到信箱。原 Slack 线程将停止接收回复。继续？",
            isPresented: $confirmReplace,
            titleVisibility: .visible) {
            Button("验证并保存") {
                Task { await saveManual() }
            }
            Button("取消", role: .cancel) {}
        }
    }

    private var webhookConflict: Bool {
        status?.webhookConflict == true
            || !(webhookUrl ?? "").isEmpty
    }

    private func checksGrid(_ status: SlackStatus) -> some View {
        let checks = SlackLogic.checks(status)
        return Grid(horizontalSpacing: 12, verticalSpacing: 6) {
            GridRow {
                checkCell("Slack 授权", checks.auth)
                checkCell("回调验证", checks.callback)
            }
            GridRow {
                checkCell("测试发布", checks.post)
                checkCell("原线程答复", checks.reply)
            }
        }
    }

    private func checkCell(_ label: String,
                           _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(.caption2)
                .foregroundStyle(.secondary)
            Text(value).font(.caption.weight(.semibold))
                .foregroundStyle(
                    ["已验证", "已授权", "已响应验证",
                     "已发布", "已答复"].contains(value)
                    ? Color.green : Color.primary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(8)
        .background(Color.twTertiaryFill,
                    in: RoundedRectangle(cornerRadius: 10))
    }

    private func statusLine(_ status: SlackStatus) -> String {
        if let setup = status.setup {
            return SlackLogic.phaseHint(botName: botName,
                                        setup: setup)
        }
        if status.enabled {
            return "已配置 · \(status.team ?? "") · "
                + "\(status.channel ?? "")"
        }
        return "尚未连接 Slack"
    }

    // MARK: - background creation wizard

    private var createSection: some View {
        Section("创建并安装应用") {
            Picker("频道类型", selection: $kind) {
                Text("私密频道（推荐）").tag("private")
                Text("公开频道").tag("public")
            }
            .disabled(busy)
            Text("只申请 \(SlackLogic.scopes(kind: kind).joined(separator: "、"))。更改选择仅更新清单，已安装应用需在 Slack 同步修改。")
                .font(.caption).foregroundStyle(.secondary)
            Text("从 Slack 应用页底部为目标工作区生成短期 App Configuration Access Token。仅本次创建使用。")
                .font(.caption).foregroundStyle(.secondary)
            Link("Slack 应用页 ↗",
                 destination: URL(
                    string: "https://api.slack.com/apps")!)
            SecureField("应用配置访问令牌", text: $configToken)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
            Button(busy ? "处理中…" : "后台创建 Slack Bridge") {
                Task { await startSetup() }
            }
            .disabled(busy
                      || !SlackLogic.isValidConfigToken(
                        configToken.trimmingCharacters(
                            in: .whitespaces)))
            DisclosureGroup("手动创建应用") {
                if let url = SlackLogic.createAppURL(
                    botName: botName, kind: kind) {
                    Link("创建 Slack Bridge ↗", destination: url)
                }
                copyButton("复制初始 Manifest",
                           SlackLogic.manifestJSON(
                            botName: botName, kind: kind,
                            callback: callback, complete: false))
                Text("在 Slack 选择工作区，检查权限并创建。若未预填，选 From a manifest 并粘贴初始配置。点 Install to Workspace，完成授权后邀请桥接应用和目标成员加入频道。")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func setupSection(_ setup: SlackSetup) -> some View {
        Section("创建并安装应用") {
            Picker("频道类型", selection: $kind) {
                Text("私密频道（推荐）").tag("private")
                Text("公开频道").tag("public")
            }
            .disabled(true)
            Text(SlackLogic.phaseHint(botName: botName,
                                      setup: setup))
                .font(.callout)
            if setup.phase == "install" {
                Button("前往 Slack 授权 ↗") {
                    showInstall = true
                }
                .disabled(busy)
            }
            if setup.phase == "channel"
                || setup.phase == "confirm" {
                TextField("目标成员的频道消息链接",
                          text: $messageLink)
                    .keyboardType(.URL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Button(busy ? "识别中…" : "识别频道和成员") {
                    Task { await lookup(setup) }
                }
                .disabled(busy || messageLink
                    .trimmingCharacters(in: .whitespaces)
                    .isEmpty)
            }
            if setup.phase == "confirm",
               messageLink.trimmingCharacters(
                in: .whitespaces).isEmpty,
               let target = SlackLogic.targetLine(
                botName: botName, setup: setup) {
                Text(target).font(.callout)
                Button(busy ? "启用中…" : "确认并启用转发") {
                    Task { await confirm(setup) }
                }
                .disabled(busy)
            }
            Text("请在 15 分钟内完成。可离开本页再返回。取消不会删除 Slack 中已创建的应用。")
                .font(.caption).foregroundStyle(.secondary)
            if SlackLogic.canCancel(phase: setup.phase) {
                Button("取消设置", role: .destructive) {
                    Task { await cancel(setup) }
                }
                .disabled(busy)
            }
        }
    }

    // MARK: - manual connect / callback / test

    private func manualSection(_ status: SlackStatus)
        -> some View {
        Section(status.enabled ? "手动填写连接（更换）"
                               : "手动填写连接") {
            TextField("频道 ID · 频道详情底部", text: $channel)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
            Text("在目标成员或 Bot 的 Slack 资料中选「复制成员 ID」。桥接应用自己的用户 ID、App ID（A…）、Bot ID（B…）和 TmuxWeb 编号（#…）均不可用。")
                .font(.caption).foregroundStyle(.secondary)
            TextField("目标成员 ID", text: $peer)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
            SecureField("Bot Token · OAuth & Permissions",
                        text: $botToken)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
            SecureField("Signing Secret · Basic Information",
                        text: $signingSecret)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
            Text("先保存密钥，服务器才能验证回调签名。保存后新主聊会转到此频道。")
                .font(.caption).foregroundStyle(.secondary)
            Button(busy ? "处理中…" : "验证并保存") {
                if status.enabled {
                    confirmReplace = true
                } else {
                    Task { await saveManual() }
                }
            }
            .disabled(busy || !manualValid)
        }
    }

    private var manualValid: Bool {
        SlackLogic.isValidChannelId(
            channel.trimmingCharacters(in: .whitespaces))
            && SlackLogic.isValidPeerId(
                peer.trimmingCharacters(in: .whitespaces))
            && SlackLogic.isValidBotToken(
                botToken.trimmingCharacters(in: .whitespaces))
            && SlackLogic.isValidSigningSecret(
                signingSecret.trimmingCharacters(
                    in: .whitespaces))
    }

    private func connectedSection(_ status: SlackStatus)
        -> some View {
        Group {
            Section("验证回调") {
                Text("在 Slack 的 Event Subscriptions 开启事件，粘贴回调地址，等待 Verified。订阅下方 Bot 事件并保存。也可以在 App Manifest 中粘贴完整配置。授权变更后按提示重新安装。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                if let callback {
                    Text(callback).font(.caption.monospaced())
                        .textSelection(.enabled)
                    copyButton("复制回调", callback)
                    copyButton(
                        "复制 "
                        + SlackLogic.eventName(
                            kind: status.channelType ?? kind),
                        SlackLogic.eventName(
                            kind: status.channelType ?? kind))
                    copyButton("复制完整 Manifest",
                               SlackLogic.manifestJSON(
                                botName: botName,
                                kind: status.channelType ?? kind,
                                callback: callback,
                                complete: true))
                }
                Text("没收到验证？检查 HTTPS 公网可达性、代理和 Signing Secret，在 Slack 重试 URL 验证。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Button("检查回调") {
                    Task { await refresh() }
                }
                .disabled(busy)
            }
            Section("测试原线程回复") {
                Text("仅发送固定测试，不读取聊天，不关联窗格。请让目标成员在原线程回复 OK。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Text(SlackLogic.probeLine(status))
                    .font(.callout)
                Button(status.probe == nil ? "发送测试"
                       : "重新测试") {
                    confirmTest = true
                }
                .disabled(busy
                          || ["queued", "sending"].contains(
                            status.probe?.state ?? ""))
                Button("查看答复") {
                    Task { await refresh() }
                }
                .disabled(busy)
                ForEach(status.recent) { row in
                    Text(SlackLogic.recentLine(row))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            Section {
                Button("断开 Slack", role: .destructive) {
                    confirmRemove = true
                }
                .disabled(busy)
            }
        }
    }

    private func copyButton(_ label: String,
                            _ value: String) -> some View {
        Button(label) {
            UIPasteboard.general.string = value
            notice = "已复制"
            error = nil
        }
    }

    // MARK: - actions

    private func clearSecrets() {
        configToken = ""
        botToken = ""
        signingSecret = ""
    }

    private func apply(_ fresh: SlackStatus,
                       action: String? = nil) {
        let previous = status
        status = fresh
        loaded = true
        if previous?.revision != fresh.revision
            || previous?.setup?.id != fresh.setup?.id {
            clearSecrets()
            messageLink = ""
        }
        if let setup = fresh.setup {
            kind = setup.kind ?? kind
            if setup.phase == "confirm" {
                messageLink = ""
            }
        } else if fresh.enabled || previous == nil {
            channel = fresh.channel ?? channel
            peer = fresh.peer ?? peer
            kind = fresh.channelType == "public"
                ? "public" : "private"
        }
        if previous?.setup != nil, fresh.setup == nil,
           !fresh.enabled, action != "cancel" {
            error = "后台任务已结束或过期，请先检查 Slack "
                + "应用列表，避免重复创建。"
        }
        schedulePoll()
    }

    private func schedulePoll() {
        pollTask?.cancel()
        guard let delay = SlackLogic.pollDelay(
            phase: status?.setup?.phase) else { return }
        let scope = scopeKey
        let gen = generation
        pollTask = Task {
            try? await Task.sleep(for: .seconds(delay))
            guard !Task.isCancelled, gen == generation,
                  scope == scopeKey else { return }
            await refresh()
        }
    }

    private func refresh() async {
        let scope = scopeKey
        let gen = generation
        do {
            let fresh = try await api.slackStatus(
                botName: botName)
            guard gen == generation, scope == scopeKey
            else { return }
            apply(fresh)
        } catch {
            guard gen == generation, scope == scopeKey
            else { return }
            loaded = true
            self.error = "读取 Slack 状态失败："
                + error.localizedDescription
        }
    }

    private func perform(
        _ work: @escaping () async throws -> SlackStatus,
        action: String? = nil,
        failureHint: String? = nil
    ) async {
        guard !busy else { return }
        busy = true
        error = nil
        notice = nil
        let scope = scopeKey
        let gen = generation
        defer { busy = false }
        do {
            let fresh = try await work()
            guard gen == generation, scope == scopeKey
            else { return }
            apply(fresh, action: action)
        } catch {
            guard gen == generation, scope == scopeKey
            else { return }
            let message = error.localizedDescription
            if message.contains("已有 Webhook") {
                self.error = SlackLogic.webhookWarning
            } else if let failureHint {
                self.error = failureHint
            } else {
                self.error = message
            }
        }
    }

    private func startSetup() async {
        let token = configToken.trimmingCharacters(
            in: .whitespaces)
        let selectedKind = kind
        clearSecrets()
        await perform({
            try await api.startSlackSetup(
                botName: botName, kind: selectedKind,
                configToken: token)
        }, failureHint: "请刷新查看创建状态，核对配置访问令牌。"
            + "重试前请先检查 Slack 应用列表。")
    }

    private func lookup(_ setup: SlackSetup) async {
        let link = messageLink.trimmingCharacters(
            in: .whitespaces)
        await perform({
            try await api.lookupSlackTarget(
                botName: botName, setupId: setup.id,
                link: link)
        })
    }

    private func confirm(_ setup: SlackSetup) async {
        guard let channel = setup.channel,
              let peer = setup.peer else { return }
        await perform({
            try await api.confirmSlackSetup(
                botName: botName, setupId: setup.id,
                channel: channel, peer: peer)
        })
        if status?.enabled == true {
            notice = "Slack 转发已启用"
        }
    }

    private func cancel(_ setup: SlackSetup) async {
        await perform({
            try await api.cancelSlackSetup(
                botName: botName, setupId: setup.id)
        }, action: "cancel")
    }

    private func saveManual() async {
        let revision = status?.revision ?? ""
        let selectedKind = kind
        let channelValue = channel.trimmingCharacters(
            in: .whitespaces)
        let peerValue = peer.trimmingCharacters(
            in: .whitespaces)
        let token = botToken.trimmingCharacters(
            in: .whitespaces)
        let secret = signingSecret.trimmingCharacters(
            in: .whitespaces)
        clearSecrets()
        await perform({
            try await api.connectSlack(
                botName: botName, revision: revision,
                channelType: selectedKind,
                channel: channelValue, peer: peerValue,
                token: token, secret: secret)
        }, failureHint: "验证失败，请检查工作区、频道、"
            + "成员 ID 和密钥后重试")
    }

    private func disconnect() async {
        let revision = status?.revision ?? ""
        await perform({
            try await api.disconnectSlack(
                botName: botName, revision: revision)
        })
    }

    private func runTest() async {
        guard !busy else { return }
        busy = true
        error = nil
        let scope = scopeKey
        let gen = generation
        let revision = status?.revision ?? ""
        defer { busy = false }
        do {
            try await api.testSlack(botName: botName,
                                    revision: revision)
            guard gen == generation, scope == scopeKey
            else { return }
            notice = "测试已入队，请刷新状态"
            await refresh()
        } catch {
            guard gen == generation, scope == scopeKey
            else { return }
            self.error = error.localizedDescription
        }
    }
}

/// Slack OAuth install in an in-app web view: the owner
/// session cookie from shared storage is seeded for this
/// server's origin only, so /install can redirect to Slack
/// and the callback's narrow install cookie lands in the
/// same web view. Navigation stays on this server and
/// Slack hosts; nothing is logged or persisted.
private struct SlackInstallWebView: UIViewRepresentable {
    let url: URL
    let baseURL: URL

    func makeCoordinator() -> Coordinator {
        Coordinator(baseURL: baseURL)
    }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        let view = WKWebView(frame: .zero,
                             configuration: config)
        view.navigationDelegate = context.coordinator
        let store = config.websiteDataStore.httpCookieStore
        let cookies = HTTPCookieStorage.shared.cookies(
            for: baseURL) ?? []
        let group = DispatchGroup()
        for cookie in cookies {
            group.enter()
            store.setCookie(cookie) { group.leave() }
        }
        group.notify(queue: .main) {
            view.load(URLRequest(url: url))
        }
        return view
    }

    func updateUIView(_ uiView: WKWebView,
                      context: Context) {}

    final class Coordinator: NSObject, WKNavigationDelegate {
        let baseURL: URL

        init(baseURL: URL) {
            self.baseURL = baseURL
        }

        func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping (WKNavigationActionPolicy)
                -> Void
        ) {
            guard let target = navigationAction.request.url,
                  let host = target.host?.lowercased()
            else {
                decisionHandler(.cancel)
                return
            }
            let own = baseURL.host?.lowercased()
            let allowed = host == own
                || host == "slack.com"
                || host.hasSuffix(".slack.com")
            decisionHandler(allowed ? .allow : .cancel)
        }
    }
}
