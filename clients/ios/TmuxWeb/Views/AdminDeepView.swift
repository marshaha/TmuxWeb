import SwiftUI
import UIKit

// Deep administration parity for the endpoints AdminView does not
// cover: remote-host ordering, agent install / token lifecycle,
// federation node routing + bot-creation policy, ext-bot mail
// config, harness upgrades and pane restart-resume.
// All decoding is tolerant (optional fields, flexible types).
// One-time secrets (agent token) are shown in place with copy
// buttons the moment they are issued — never persisted here.

private func deepEncode(_ segment: String) -> String {
    var allowed = CharacterSet.alphanumerics
    allowed.insert(charactersIn: "-._~")
    return segment.addingPercentEncoding(withAllowedCharacters: allowed) ?? segment
}

// MARK: - models

struct AgentInstallResult: Decodable {
    var status: String?
    var transport: String?
    enum CodingKeys: String, CodingKey { case status, transport }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = c.flexibleString(forKey: .status)
        transport = c.flexibleString(forKey: .transport)
    }
}

/// Plaintext token — returned exactly once by POST agent-token.
struct AgentTokenIssue: Decodable {
    var hostId: String?
    var token: String?
    var server: String?
    var programUrl: String?

    enum CodingKeys: String, CodingKey {
        case token, server
        case hostId = "host_id"
        case programUrl = "program_url"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        hostId = c.flexibleString(forKey: .hostId)
        token = c.flexibleString(forKey: .token)
        server = c.flexibleString(forKey: .server)
        programUrl = c.flexibleString(forKey: .programUrl)
    }

    /// Same shape as web/hosts.html manualInstallCommand.
    var manualCommand: String? {
        guard let token, let server, let programUrl else { return nil }
        return "curl -fsSL \(programUrl) -o ~/.tmuxweb-agent/agent.py"
            + " && python3 ~/.tmuxweb-agent/agent.py install"
            + " --server \(server) --token \(token)"
    }
}

struct AgentTokenRevoke: Decodable {
    var hostId: String?
    var status: String?
    var hadToken: Bool?
    enum CodingKeys: String, CodingKey {
        case status
        case hostId = "host_id"
        case hadToken = "had_token"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        hostId = c.flexibleString(forKey: .hostId)
        status = c.flexibleString(forKey: .status)
        hadToken = c.flexibleBool(forKey: .hadToken)
    }
}

struct HarnessRelease: Decodable {
    var version: String?
    var unavailable: Bool?
    var checkedAt: Double?
    enum CodingKeys: String, CodingKey {
        case version, unavailable
        case checkedAt = "checked_at"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        version = c.flexibleString(forKey: .version)
        unavailable = c.flexibleBool(forKey: .unavailable)
        checkedAt = c.flexibleDouble(forKey: .checkedAt)
    }
}

/// POST harnesses returns the queued job snapshot, not completion.
struct HarnessUpgradeJob: Decodable {
    var name: String?
    var running: Bool?
    var phase: String?
    var error: String?
    var current: String?
    var output: String?
    enum CodingKeys: String, CodingKey {
        case name, running, phase, error, current, output
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name)
        running = c.flexibleBool(forKey: .running)
        phase = c.flexibleString(forKey: .phase)
        error = c.flexibleString(forKey: .error)
        current = c.flexibleString(forKey: .current)
        output = c.flexibleString(forKey: .output)
    }
}

struct RestartResumeResult: Decodable {
    var status: String?
    var pane: String?
    var provider: String?
    var sessionId: String?
    /// Server sends an argv array; tolerate a plain string too.
    var command: String?
    var verified: Bool?
    var detail: String?
    var roomWarning: String?

    enum CodingKeys: String, CodingKey {
        case status, pane, provider, command, verified, detail
        case sessionId = "session_id"
        case roomWarning = "room_warning"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = c.flexibleString(forKey: .status)
        pane = c.flexibleString(forKey: .pane)
        provider = c.flexibleString(forKey: .provider)
        sessionId = c.flexibleString(forKey: .sessionId)
        if let argv = try? c.decode([String].self, forKey: .command) {
            command = argv.joined(separator: " ")
        } else {
            command = c.flexibleString(forKey: .command)
        }
        verified = c.flexibleBool(forKey: .verified)
        detail = c.flexibleString(forKey: .detail)
        roomWarning = c.flexibleString(forKey: .roomWarning)
    }
}

private struct DeepHostsResponse: Decodable { var hosts: [RemoteHostRow]? }

// MARK: - API

extension APIClient {

    /// ids must contain every remote host exactly once (server 422
    /// otherwise); returns the hosts in their new order.
    func reorderRemoteHosts(ids: [String]) async throws -> [RemoteHostRow] {
        let r: DeepHostsResponse = try await twSend(twRequest(
            "/api/remote-hosts/reorder", method: "POST",
            jsonBody: ["ids": ids]))
        return r.hosts ?? []
    }

    /// One-click install over SSH. Rotates the host token even on
    /// failure, so a previously installed agent stops working.
    func installAgent(hostId: String) async throws -> AgentInstallResult {
        try await twSend(twRequest(
            "/api/hosts/\(deepEncode(hostId))/agent-install",
            method: "POST", jsonBody: [:]))
    }

    /// Issue/rotate the token; plaintext comes back this once only.
    func issueAgentToken(hostId: String) async throws -> AgentTokenIssue {
        try await twSend(twRequest(
            "/api/hosts/\(deepEncode(hostId))/agent-token",
            method: "POST", jsonBody: [:]))
    }

    func revokeAgentToken(hostId: String) async throws -> AgentTokenRevoke {
        try await twSend(twRequest(
            "/api/hosts/\(deepEncode(hostId))/agent-token",
            method: "DELETE"))
    }

    func setFedBotCreation(id: String, allow: Bool) async throws {
        try await twSendVoid(twRequest(
            "/api/fed/nodes/\(deepEncode(id))/bot-creation",
            method: "PUT", jsonBody: ["allow_bot_create": allow]))
    }

    /// prefer: "direct" (tailnet/LAN first) or "public".
    func setFedPrefer(id: String, prefer: String) async throws -> FedNodeRow {
        try await twSend(twRequest(
            "/api/fed/nodes/\(deepEncode(id))/prefer",
            method: "POST", jsonBody: ["prefer": prefer]))
    }

    /// kind: "tailnet" | "lan" | "public"; 422 if the node has no
    /// address of that kind.
    func setFedRoute(id: String, kind: String) async throws -> FedNodeRow {
        try await twSend(twRequest(
            "/api/fed/nodes/\(deepEncode(id))/route",
            method: "POST", jsonBody: ["kind": kind]))
    }

    /// Empty password keeps the stored one. Returns the mail view.
    func updateExtBotMail(host: String, port: Int, user: String,
                          password: String) async throws
        -> ExtBotsResponse.Mail {
        try await twSend(twRequest(
            "/api/ext-bots/mail", method: "PUT",
            jsonBody: ["host": host, "port": port, "user": user,
                       "password": password]))
    }

    /// Latest known version per channel (name, plus "kimi-python").
    func harnessReleases(channels: [String]) async throws
        -> [String: HarnessRelease] {
        try await twSend(twRequest(
            "/api/harness-releases",
            query: [URLQueryItem(name: "channels",
                                 value: channels.joined(separator: ","))]))
    }

    /// version must be a concrete release (v?\d+\.\d+\.\d+...);
    /// empty or "latest" is rejected with 422 by the server.
    func upgradeHarness(host: String, name: String,
                        version: String) async throws -> HarnessUpgradeJob {
        try await twSend(twRequest(
            "/api/hosts/\(deepEncode(host))/harnesses",
            method: "POST",
            jsonBody: ["name": name, "version": version]))
    }

    /// `fullAccess` nil = default resume; true = YOLO
    /// flags, false = restart without them (0.237).
    func restartResume(paneId: String,
                       fullAccess: Bool? = nil)
        async throws -> RestartResumeResult {
        var body: [String: Any] = [:]
        if let fullAccess { body["full_access"] = fullAccess }
        return try await twSend(twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/restart-resume",
            method: "POST", jsonBody: body))
    }
}

// MARK: - view

/// Scoped deep-management pages. The old flat 系统深度 page is
///拆解 (2026-12-27 定版): host ordering lives in the host list,
/// federation in 主机与连接， agent/harness/restart in each
/// server's detail page, mail in 系统. No feature removed.
struct AdminDeepView: View {
    let api: APIClient
    var scope: Scope = .mail

    enum Scope: Equatable {
        case agent(String)     // host id
        case harness(String)   // host id
        case restart(String)   // host id
        case mail

        var title: String {
            switch self {
            case .agent: return "Agent 安装 / Token"
            case .harness: return "Harness 版本升级"
            case .restart: return "重启恢复"
            case .mail: return "邮件配置"
            }
        }
        var hostId: String? {
            switch self {
            case .agent(let id), .harness(let id),
                 .restart(let id): return id
            case .mail: return nil
            }
        }
    }

    @State private var hosts: [RemoteHostRow] = []
    @State private var nodes: [FedNodeRow] = []
    @State private var error: String?
    @State private var notice: String?
    @State private var busyLabel: String?
    @State private var loaded = false

    // Agent section
    @State private var agentHostId = ""
    @State private var agentAction: AgentAction?
    @State private var issuedToken: AgentTokenIssue?
    @State private var copiedLabel: String?

    // Mail section
    @State private var mailHost = ""
    @State private var mailPortText = "465"
    @State private var mailUser = ""
    @State private var mailPassword = ""
    @State private var mailPasswordSet = false
    @State private var mailReady = false

    // Harness section
    @State private var harnessHost = "localhost"
    @State private var harnessRows: [HarnessRow] = []
    @State private var releases: [String: HarnessRelease] = [:]
    @State private var versionOverride = ""
    @State private var pendingUpgrade: HarnessRow?
    @State private var upgradeJob: HarnessUpgradeJob?

    // Restart-resume section
    @State private var restartPaneId = ""
    @State private var restartResult: RestartResumeResult?
    @State private var restartAccess = ""
    @State private var confirmRestart = false

    private enum AgentAction: String, Identifiable {
        case install, token, revoke
        var id: String { rawValue }
    }

    private var busy: Bool { busyLabel != nil }

    var body: some View {
        List {
            if let error {
                Section { Text(error).font(.footnote).foregroundStyle(.red) }
            }
            if let notice {
                Section { Text(notice).font(.footnote).foregroundStyle(.green) }
            }
            if let busyLabel {
                Section {
                    HStack(spacing: 8) {
                        ProgressView()
                        Text(busyLabel).font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            switch scope {
            case .agent: agentSection
            case .harness: harnessSection
            case .restart: restartSection
            case .mail: mailSection
            }
        }
        .navigationTitle(scope.title)
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await loadAll() }
        .task {
            if let hostId = scope.hostId {
                agentHostId = hostId
                harnessHost = hostId
            }
            if !loaded {
                loaded = true
                await loadAll()
            }
        }
        .confirmationDialog(agentDialogTitle,
                            isPresented: Binding(
                                get: { agentAction != nil },
                                set: { if !$0 { agentAction = nil } }),
                            titleVisibility: .visible) {
            Button(agentDialogButton,
                   role: agentAction == .revoke ? .destructive : nil) {
                if let action = agentAction { runAgentAction(action) }
                agentAction = nil
            }
            Button("取消", role: .cancel) { agentAction = nil }
        } message: {
            Text(agentDialogMessage)
        }
        .confirmationDialog(upgradeDialogTitle,
                            isPresented: Binding(
                                get: { pendingUpgrade != nil },
                                set: { if !$0 { pendingUpgrade = nil } }),
                            titleVisibility: .visible) {
            Button("升级") {
                if let row = pendingUpgrade { runUpgrade(row) }
                pendingUpgrade = nil
            }
            Button("取消", role: .cancel) { pendingUpgrade = nil }
        }
        .confirmationDialog("重启并恢复窗格 \(restartPaneId)？",
                            isPresented: $confirmRestart,
                            titleVisibility: .visible) {
            Button("重启恢复", role: .destructive) { runRestart() }
            Button("取消", role: .cancel) { }
        } message: {
            Text("会结束窗格里当前的 CLI 进程，再以原会话恢复。"
                 + (restartAccess == "yolo"
                    ? "将开启 YOLO 完整授权，工具可直接执行命令。"
                    : restartAccess == "normal"
                    ? "启动时不附加 YOLO 参数。" : "")
                 + "终端滚动记录会清空。")
        }
    }

    // MARK: agent install / token

    private var agentSection: some View {
        Section {
            if hosts.isEmpty {
                Text("暂无远程主机").font(.footnote).foregroundStyle(.secondary)
            } else {
                LabeledContent("服务器", value: agentHostName)
                Button {
                    agentAction = .install
                } label: {
                    Label("一键安装 Agent（经 SSH）",
                          systemImage: "arrow.down.circle")
                }
                .disabled(busy || agentHostId.isEmpty)
                Button {
                    agentAction = .token
                } label: {
                    Label("生成 Token 与手动安装命令",
                          systemImage: "key")
                }
                .disabled(busy || agentHostId.isEmpty)
                Button(role: .destructive) {
                    agentAction = .revoke
                } label: {
                    Label("吊销 Token", systemImage: "key.slash")
                }
                .disabled(busy || agentHostId.isEmpty)
            }
            if let issuedToken {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Token 明文只显示这一次，离开或刷新后无法再查看，请立即复制保存。")
                        .font(.footnote).foregroundStyle(.orange)
                    if let token = issuedToken.token {
                        secretRow(label: "Token", value: token)
                    }
                    if let command = issuedToken.manualCommand {
                        secretRow(label: "手动安装命令", value: command)
                    }
                    Button("隐藏") { self.issuedToken = nil }
                        .font(.footnote)
                }
                .padding(.vertical, 4)
            }
        } header: {
            Text("Agent 安装")
        } footer: {
            Text("一键安装与生成 Token 都会轮换该主机的 token，旧 agent 将立即失效。")
        }
    }

    private func secretRow(label: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label).font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            Text(value).font(.footnote.monospaced())
                .textSelection(.enabled)
            Button {
                UIPasteboard.general.string = value
                copiedLabel = label
            } label: {
                Label(copiedLabel == label ? "已复制" : "复制\(label)",
                      systemImage: "doc.on.doc")
                    .font(.footnote)
            }
        }
    }

    private var agentHostName: String {
        hosts.first { $0.id == agentHostId }?.name ?? agentHostId
    }

    private var agentDialogTitle: String {
        switch agentAction {
        case .install: return "在 \(agentHostName) 一键安装 Agent？"
        case .token: return "为 \(agentHostName) 生成新 Token？"
        case .revoke: return "吊销 \(agentHostName) 的 Token？"
        case nil: return ""
        }
    }

    private var agentDialogButton: String {
        switch agentAction {
        case .install: return "安装"
        case .token: return "生成"
        case .revoke: return "吊销"
        case nil: return "确定"
        }
    }

    private var agentDialogMessage: String {
        switch agentAction {
        case .install:
            return "经 SSH 推送 agent 并注册为系统服务。会轮换 token，即使安装失败，旧 agent 也会失效。"
        case .token:
            return "会轮换 token，旧 agent 立即失效。新 token 明文只显示一次。"
        case .revoke:
            return "在线 agent 会立即断开，之后需重新安装或生成 token 才能恢复。"
        case nil:
            return ""
        }
    }

    private func runAgentAction(_ action: AgentAction) {
        let hostId = agentHostId
        switch action {
        case .install:
            perform("正在安装 Agent（可能需要一两分钟）…") {
                let result = try await api.installAgent(hostId: hostId)
                issuedToken = nil
                notice = "Agent 安装完成：\(result.status ?? "installed")"
                hosts = (try? await api.remoteHosts()) ?? hosts
            }
        case .token:
            perform("生成 Token…") {
                issuedToken = try await api.issueAgentToken(hostId: hostId)
                copiedLabel = nil
                notice = "新 Token 已生成（旧 token 已失效）"
            }
        case .revoke:
            perform("吊销 Token…") {
                let result = try await api.revokeAgentToken(hostId: hostId)
                issuedToken = nil
                notice = result.hadToken == true
                    ? "Token 已吊销" : "该主机原本没有 Token"
                hosts = (try? await api.remoteHosts()) ?? hosts
            }
        }
    }

    // MARK: ext-bot mail

    private var mailSection: some View {
        Section {
            TextField("SMTP 主机", text: $mailHost)
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
            TextField("端口", text: $mailPortText)
                .keyboardType(.numberPad)
            TextField("发信账号", text: $mailUser)
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
                .keyboardType(.emailAddress)
            SecureField(mailPasswordSet ? "密码（留空不改）" : "密码",
                        text: $mailPassword)
            HStack(spacing: 6) {
                Image(systemName: mailReady
                      ? "checkmark.circle.fill" : "exclamationmark.circle")
                    .foregroundStyle(mailReady ? Color.green : Color.orange)
                Text(mailReady ? "发信邮箱已就绪" : "发信邮箱未就绪")
                    .font(.footnote).foregroundStyle(.secondary)
                if mailPasswordSet {
                    Text("· 密码已保存").font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
            Button {
                saveMail()
            } label: {
                Label("保存邮件配置", systemImage: "envelope")
            }
            .disabled(busy || mailHost.trimmingCharacters(
                in: .whitespaces).isEmpty
                      || mailUser.trimmingCharacters(
                        in: .whitespaces).isEmpty
                      || Int(mailPortText) == nil)
        } header: {
            Text("邮件配置")
        } footer: {
            Text("外部机器人通知邮件的发信账号；密码加密保存且从不回显，留空表示不修改。")
        }
    }

    private func saveMail() {
        guard let port = Int(mailPortText) else { return }
        let host = mailHost.trimmingCharacters(in: .whitespaces)
        let user = mailUser.trimmingCharacters(in: .whitespaces)
        let password = mailPassword
        perform("保存邮件配置…") {
            let mail = try await api.updateExtBotMail(
                host: host, port: port, user: user, password: password)
            applyMail(mail)
            mailPassword = ""
            notice = "邮件配置已保存"
        }
    }

    private func applyMail(_ mail: ExtBotsResponse.Mail) {
        mailHost = mail.host ?? ""
        mailPortText = String(mail.port ?? 465)
        mailUser = mail.user ?? ""
        mailPasswordSet = mail.passwordSet ?? false
        mailReady = mail.ready ?? false
    }

    // MARK: harness upgrade

    private var harnessSection: some View {
        Section {
            HStack(spacing: 8) {
                LabeledContent("服务器", value: harnessHost)
                Spacer()
                Button("加载") { loadHarnesses() }
                    .disabled(busy || harnessHost.trimmingCharacters(
                        in: .whitespaces).isEmpty)
            }
            TextField("目标版本（留空用最新版，如 1.2.3）",
                      text: $versionOverride)
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
                .font(.footnote.monospaced())
            if harnessRows.isEmpty {
                Text("点「加载」读取该主机上各 CLI 的版本。")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            ForEach(harnessRows) { row in
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(row.name).fontWeight(.medium)
                        Text(harnessDetail(row)).font(.caption)
                            .foregroundStyle(.secondary)
                        if let probeError = row.probeError,
                           !probeError.isEmpty {
                            Text(probeError).font(.caption2)
                                .foregroundStyle(.red).lineLimit(2)
                        }
                    }
                    Spacer()
                    Button("升级") { pendingUpgrade = row }
                        .buttonStyle(.bordered)
                        .disabled(busy || row.installed == false
                                  || targetVersion(row) == nil)
                }
            }
            if let upgradeJob {
                VStack(alignment: .leading, spacing: 4) {
                    Text("升级任务：\(upgradeJob.name ?? "")"
                         + " · \(upgradeJob.phase ?? "")"
                         + (upgradeJob.running == true ? "（进行中）" : ""))
                        .font(.footnote)
                    if let current = upgradeJob.current, !current.isEmpty {
                        Text("已验证版本：\(current)").font(.footnote)
                    }
                    if let jobError = upgradeJob.error, !jobError.isEmpty {
                        Text(jobError).font(.footnote).foregroundStyle(.red)
                    }
                    Text("升级在主机后台执行，稍后点「加载」刷新版本确认结果。")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
        } header: {
            Text("Harness 升级")
        } footer: {
            Text("服务端要求具体版本号（空或 latest 会被拒绝），留空时使用上方查到的最新版。")
        }
    }

    private func harnessDetail(_ row: HarnessRow) -> String {
        if row.installed == false { return "未安装" }
        let current = row.version ?? "未知"
        if let latest = latestVersion(row) {
            return current == latest
                ? "当前 \(current) · 已是最新"
                : "当前 \(current) · 最新 \(latest)"
        }
        return "当前 \(current) · 最新版查询中或不可用"
    }

    private func latestVersion(_ row: HarnessRow) -> String? {
        if let version = releases[row.name]?.version { return version }
        if row.name == "kimi" {
            return releases["kimi-python"]?.version
        }
        return nil
    }

    /// Override field wins; otherwise the latest known release.
    /// Nil when neither yields a concrete version.
    private func targetVersion(_ row: HarnessRow) -> String? {
        let override = versionOverride.trimmingCharacters(in: .whitespaces)
        if !override.isEmpty { return override }
        return latestVersion(row)
    }

    private var upgradeDialogTitle: String {
        guard let row = pendingUpgrade else { return "" }
        let version = targetVersion(row) ?? ""
        return "在 \(harnessHost) 升级 \(row.name) 到 \(version)？"
    }

    private func loadHarnesses() {
        let host = harnessHost.trimmingCharacters(in: .whitespaces)
        perform("读取版本…") {
            harnessRows = try await api.harnesses(host: host)
            var channels = harnessRows.map(\.name)
            if channels.contains("kimi") { channels.append("kimi-python") }
            releases = (try? await api.harnessReleases(
                channels: channels)) ?? [:]
        }
    }

    private func runUpgrade(_ row: HarnessRow) {
        guard let version = targetVersion(row) else {
            error = "没有可用的目标版本：请填写具体版本号，或先加载最新版。"
            return
        }
        guard AdminDeepView.isConcreteVersion(version) else {
            error = "版本号须为具体版本（如 1.2.3），空或 latest 会被服务端拒绝。"
            return
        }
        let host = harnessHost.trimmingCharacters(in: .whitespaces)
        perform("提交升级任务…") {
            upgradeJob = try await api.upgradeHarness(
                host: host, name: row.name, version: version)
            notice = "升级任务已提交：\(row.name) \(version)"
        }
    }

    /// Mirrors the server rule v?\d+\.\d+\.\d+([-+][\w.-]+)?
    private static func isConcreteVersion(_ version: String) -> Bool {
        var text = version
        if text.hasPrefix("v") { text = String(text.dropFirst()) }
        let core = text.split(whereSeparator: { $0 == "-" || $0 == "+" })
            .first.map(String.init) ?? ""
        let parts = core.split(separator: ".")
        guard parts.count == 3 else { return false }
        return parts.allSatisfy { part in
            !part.isEmpty && part.allSatisfy { $0.isNumber }
        }
    }

    // MARK: restart-resume

    private var restartSection: some View {
        Section {
            TextField("窗格 id（如 %12 或 host~%12）", text: $restartPaneId)
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
                .font(.footnote.monospaced())
                .onChange(of: restartPaneId) { _, _ in
                    restartAccess = ""
                }
            Picker("启动权限", selection: $restartAccess) {
                Text("默认续聊").tag("")
                Text("YOLO 完整授权").tag("yolo")
                Text("不加 YOLO 参数").tag("normal")
            }
            Button {
                confirmRestart = true
            } label: {
                Label("重启并恢复会话", systemImage: "arrow.counterclockwise")
            }
            .disabled(busy || restartPaneId.trimmingCharacters(
                in: .whitespaces).isEmpty)
            if let result = restartResult {
                VStack(alignment: .leading, spacing: 4) {
                    resultRow("状态", result.status)
                    resultRow("窗格", result.pane)
                    resultRow("Provider", result.provider)
                    resultRow("会话", result.sessionId)
                    resultRow("命令", result.command)
                    if let verified = result.verified {
                        resultRow("已验证", verified ? "是" : "否")
                    }
                    resultRow("详情", result.detail)
                    resultRow("聊天室提示", result.roomWarning)
                }
                .padding(.vertical, 4)
            }
        } header: {
            Text("Restart-Resume")
        } footer: {
            Text("结束窗格中的 CLI 进程并以原会话恢复；仅支持可恢复会话的 provider。")
        }
    }

    @ViewBuilder
    private func resultRow(_ label: String, _ value: String?) -> some View {
        if let value, !value.isEmpty {
            HStack(alignment: .top, spacing: 8) {
                Text(label).font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .frame(width: 64, alignment: .leading)
                Text(value).font(.footnote.monospaced())
                    .textSelection(.enabled)
            }
        }
    }

    private func runRestart() {
        let paneId = restartPaneId.trimmingCharacters(in: .whitespaces)
        let fullAccess: Bool? = restartAccess == "yolo"
            ? true : restartAccess == "normal" ? false : nil
        perform("重启恢复中…") {
            restartResult = try await api.restartResume(
                paneId: paneId, fullAccess: fullAccess)
            notice = "窗格已重启并恢复"
        }
    }

    // MARK: loading / performing

    private func loadAll() async {
        var firstError: String?
        do {
            hosts = try await api.remoteHosts()
            if agentHostId.isEmpty { agentHostId = hosts.first?.id ?? "" }
        } catch {
            firstError = error.localizedDescription
        }
        do {
            nodes = try await api.fedNodes()
        } catch {
            if firstError == nil { firstError = error.localizedDescription }
        }
        do {
            let ext = try await api.extBots()
            if let mail = ext.mail { applyMail(mail) }
        } catch {
            if firstError == nil { firstError = error.localizedDescription }
        }
        error = firstError
    }

    private func perform(_ label: String,
                         work: @escaping () async throws -> Void,
                         onFailure: (() async -> Void)? = nil) {
        Task {
            busyLabel = label
            error = nil
            notice = nil
            do {
                try await work()
            } catch {
                self.error = error.localizedDescription
                if let onFailure { await onFailure() }
            }
            busyLabel = nil
        }
    }
}
