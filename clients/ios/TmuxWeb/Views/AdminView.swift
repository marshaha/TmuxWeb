import SwiftUI
import UIKit

/// System administration parity with the web settings pages:
/// remote hosts, federation (nodes/policy/tokens), plugins,
/// public tunnel, external bots, harness versions.
/// One-time secrets are shown in a sheet with copy buttons the
/// moment they are issued — the server never returns them again.
struct AdminView: View {
    let api: APIClient

    enum Section: String, CaseIterable, Identifiable {
        case hosts = "主机"
        case federation = "联邦"
        case plugins = "插件"
        case tunnel = "隧道"
        case extBots = "外部机器人"
        case harness = "版本"
        var id: String { rawValue }
    }

    @State private var section: Section = .hosts

    var body: some View {
        VStack(spacing: 0) {
            Picker("", selection: $section) {
                ForEach(Section.allCases) { s in
                    Text(s.rawValue).tag(s)
                }
            }
            .pickerStyle(.segmented)
            .padding(.horizontal)
            .padding(.vertical, 8)

            switch section {
            case .hosts: RemoteHostsAdminView(api: api)
            case .federation: FederationAdminView(api: api)
            case .plugins: PluginsAdminView(api: api)
            case .tunnel: TunnelAdminView(api: api)
            case .extBots: ExtBotsAdminView(api: api)
            case .harness: HarnessAdminView(api: api)
            }
        }
    }
}

// MARK: - Shared bits

/// One-time secret display: label + monospaced value + copy.
struct SecretRevealView: View {
    let title: String
    let items: [(label: String, value: String)]
    @Environment(\.dismiss) private var dismiss
    @State private var copied: String?

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Text("以下明文只显示这一次，服务端不保存原文。离开此页后无法再查看，请立即复制保存。")
                        .font(.footnote)
                        .foregroundStyle(.orange)
                }
                ForEach(items, id: \.label) { item in
                    Section(item.label) {
                        Text(item.value)
                            .font(.footnote.monospaced())
                            .textSelection(.enabled)
                        Button {
                            UIPasteboard.general.string = item.value
                            copied = item.label
                        } label: {
                            Label(copied == item.label ? "已复制" : "复制",
                                  systemImage: "doc.on.doc")
                        }
                    }
                }
            }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                }
            }
        }
    }
}

private struct AdminErrorRow: View {
    let message: String
    var body: some View {
        Text(message).foregroundStyle(.red).font(.footnote)
    }
}

// MARK: - Remote hosts

private struct RemoteHostsAdminView: View {
    let api: APIClient
    @State private var hosts: [RemoteHostRow] = []
    @State private var error: String?
    @State private var editing: RemoteHostRow?
    @State private var creating = false
    @State private var deleting: RemoteHostRow?

    var body: some View {
        List {
            if let error { AdminErrorRow(message: error) }
            ForEach(hosts) { host in
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(host.agentOnline == true ? Color.green
                                  : (host.enabled == false ? Color.gray : Color.blue))
                            .frame(width: 8, height: 8)
                        Text(host.name ?? host.id).fontWeight(.medium)
                        if host.enabled == false {
                            Text("已停用").font(.caption2).foregroundStyle(.secondary)
                        }
                        if let t = host.transport {
                            Text(t).font(.caption2)
                                .padding(.horizontal, 5).padding(.vertical, 1)
                                .background(.quaternary, in: Capsule())
                        }
                    }
                    Text("\(host.username ?? "")@\(host.hostname ?? ""):\(host.port ?? 22) · \(host.authType ?? "")")
                        .font(.caption).foregroundStyle(.secondary)
                    if let fp = host.fingerprint, !fp.isEmpty {
                        Text(fp).font(.caption2.monospaced())
                            .foregroundStyle(.secondary).lineLimit(1)
                    }
                    if let path = host.jumpPath, !path.isEmpty {
                        Text("跳板：\(path)").font(.caption2).foregroundStyle(.secondary)
                    }
                }
                .swipeActions(edge: .trailing) {
                    Button(role: .destructive) { deleting = host } label: {
                        Label("删除", systemImage: "trash")
                    }
                    Button { editing = host } label: {
                        Label("编辑", systemImage: "pencil")
                    }
                }
            }
            Section {
                Button { creating = true } label: {
                    Label("添加远程主机", systemImage: "plus")
                }
            }
        }
        .refreshable { await load() }
        .task { await load() }
        .sheet(isPresented: $creating) {
            RemoteHostFormView(api: api, existing: nil) {
                creating = false
                Task { await load() }
            }
        }
        .sheet(item: $editing) { host in
            RemoteHostFormView(api: api, existing: host) {
                editing = nil
                Task { await load() }
            }
        }
        .confirmationDialog("删除主机 \(deleting?.name ?? "")？",
                            isPresented: Binding(
                                get: { deleting != nil },
                                set: { if !$0 { deleting = nil } }),
                            titleVisibility: .visible) {
            Button("删除", role: .destructive) {
                if let host = deleting {
                    Task {
                        do { try await api.deleteRemoteHost(id: host.id) }
                        catch { self.error = error.localizedDescription }
                        deleting = nil
                        await load()
                    }
                }
            }
            Button("取消", role: .cancel) { deleting = nil }
        }
    }

    private func load() async {
        do { hosts = try await api.remoteHosts(); error = nil }
        catch { self.error = error.localizedDescription }
    }
}

private struct RemoteHostFormView: View {
    let api: APIClient
    let existing: RemoteHostRow?
    let onDone: () -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var form = RemoteHostForm()
    @State private var portText = "22"
    @State private var status: String?
    @State private var busy = false

    var body: some View {
        NavigationStack {
            Form {
                Section("主机") {
                    TextField("名称", text: $form.name)
                    TextField("hostname / IP", text: $form.hostname)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    TextField("端口", text: $portText).keyboardType(.numberPad)
                    TextField("用户名", text: $form.username)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                }
                Section("认证") {
                    Picker("方式", selection: $form.authType) {
                        Text("密码").tag("password")
                        Text("私钥").tag("key")
                        Text("SSH agent").tag("agent")
                    }
                    if form.authType != "agent" {
                        if form.authType == "key" {
                            TextEditor(text: $form.credential)
                                .font(.footnote.monospaced())
                                .frame(minHeight: 90)
                        } else {
                            SecureField(existing == nil ? "密码" : "密码（留空不改）",
                                        text: $form.credential)
                        }
                    }
                    Picker("传输", selection: $form.transport) {
                        Text("SSH").tag("ssh")
                        Text("Agent").tag("agent")
                    }
                }
                Section("主机密钥") {
                    Button("扫描主机密钥") { scan() }
                        .disabled(busy || form.hostname.isEmpty)
                    if !form.fingerprint.isEmpty {
                        Text(form.fingerprint)
                            .font(.caption.monospaced())
                            .textSelection(.enabled)
                        TextField("再次输入指纹确认", text: $form.confirmFingerprint)
                            .font(.caption.monospaced())
                            .autocorrectionDisabled()
                            .textInputAutocapitalization(.never)
                    }
                }
                if let status {
                    Section { Text(status).font(.footnote) }
                }
                Section {
                    Button("测试连接") { test() }
                        .disabled(busy || !valid)
                    Button(existing == nil ? "添加" : "保存") { save() }
                        .disabled(busy || !valid)
                }
            }
            .navigationTitle(existing == nil ? "添加主机" : "编辑主机")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") { dismiss() }
                }
            }
            .onAppear {
                if let h = existing {
                    form.name = h.name ?? ""
                    form.hostname = h.hostname ?? ""
                    form.port = h.port ?? 22
                    portText = String(form.port)
                    form.username = h.username ?? ""
                    form.authType = h.authType ?? "password"
                    form.transport = h.transport ?? "ssh"
                }
            }
        }
    }

    private var valid: Bool {
        !form.name.isEmpty && !form.hostname.isEmpty && !form.username.isEmpty
            && Int(portText) != nil
    }

    private func syncPort() { form.port = Int(portText) ?? 22 }

    private func scan() {
        syncPort()
        busy = true
        Task {
            do {
                let r = try await api.scanHostKey(hostname: form.hostname,
                                                  port: form.port)
                form.hostKey = r.hostKey ?? ""
                form.fingerprint = r.fingerprint ?? ""
                status = "已扫描（\(r.algorithm ?? "")），请核对指纹后再次输入确认。"
            } catch { status = error.localizedDescription }
            busy = false
        }
    }

    private func test() {
        syncPort()
        busy = true
        Task {
            do {
                let r = try await api.testRemoteHost(form)
                status = "SSH \(r.sshOk == true ? "通" : "不通") · tmux \(r.tmuxOk == true ? "通" : "不通") · \(r.paneCount ?? 0) 个窗格"
                    + ((r.sessions?.isEmpty == false)
                       ? " · 会话：" + (r.sessions ?? []).joined(separator: ", ") : "")
            } catch { status = error.localizedDescription }
            busy = false
        }
    }

    private func save() {
        syncPort()
        busy = true
        Task {
            do {
                if let h = existing {
                    try await api.updateRemoteHost(id: h.id, form)
                } else {
                    try await api.createRemoteHost(form)
                }
                onDone()
            } catch { status = error.localizedDescription }
            busy = false
        }
    }
}

// MARK: - Federation

private struct FederationAdminView: View {
    let api: APIClient
    @State private var nodes: [FedNodeRow] = []
    @State private var tokens: [FedTokenRow] = []
    @State private var policy: FedPolicy?
    @State private var error: String?
    @State private var creatingNode = false
    @State private var creatingToken = false
    @State private var secret: [(label: String, value: String)]?
    @State private var probeResult: String?

    var body: some View {
        List {
            if let error { AdminErrorRow(message: error) }

            Section("子节点") {
                ForEach(nodes) { node in
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(node.label ?? node.id).fontWeight(.medium)
                            if let p = node.prefix, !p.isEmpty {
                                Text(p).font(.caption2.monospaced())
                                    .padding(.horizontal, 5).padding(.vertical, 1)
                                    .background(.quaternary, in: Capsule())
                            }
                            if node.enabled == false {
                                Text("已停用").font(.caption2).foregroundStyle(.secondary)
                            }
                        }
                        if let url = node.baseUrl, !url.isEmpty {
                            Text(url).font(.caption).foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                        if let routes = node.routes, !routes.isEmpty {
                            Text(routes.joined(separator: " · "))
                                .font(.caption2).foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                    }
                    .swipeActions(edge: .trailing) {
                        Button(role: .destructive) {
                            Task {
                                do { try await api.deleteFedNode(id: node.id) }
                                catch { self.error = error.localizedDescription }
                                await load()
                            }
                        } label: { Label("删除", systemImage: "trash") }
                        Button {
                            Task {
                                do {
                                    let r = try await api.probeFedNode(id: node.id)
                                    probeResult = "\(node.label ?? node.id)：\(r.ok == true ? "通" : "不通")"
                                        + (r.panes.map { " · \($0) 个窗格" } ?? "")
                                        + (r.host.map { " · \($0)" } ?? "")
                                } catch { probeResult = error.localizedDescription }
                                await load()
                            }
                        } label: { Label("探测", systemImage: "antenna.radiowaves.left.and.right") }
                    }
                }
                Button { creatingNode = true } label: {
                    Label("添加子节点", systemImage: "plus")
                }
                if let probeResult {
                    Text(probeResult).font(.footnote).foregroundStyle(.secondary)
                }
            }

            Section("本机开放政策") {
                if let policy {
                    ForEach(policy.allow.keys.sorted(), id: \.self) { flag in
                        Toggle(policy.labels[flag] ?? flag,
                               isOn: Binding(
                                   get: { policy.allow[flag] == true },
                                   set: { on in setPolicy(flag, on) }))
                    }
                } else {
                    Text("加载中…").foregroundStyle(.secondary)
                }
            }

            Section("签发的令牌") {
                ForEach(tokens) { token in
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(token.label?.isEmpty == false ? token.label! : token.id)
                            if token.revoked == true {
                                Text("已吊销").font(.caption2).foregroundStyle(.red)
                            }
                        }
                        Text((token.scopes ?? []).joined(separator: ", "))
                            .font(.caption).foregroundStyle(.secondary)
                        if let exp = token.expiresAt, exp > 0 {
                            Text("到期 \(Date(timeIntervalSince1970: exp).formatted())")
                                .font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                    .swipeActions(edge: .trailing) {
                        Button(role: .destructive) {
                            Task {
                                do { try await api.deleteFedToken(id: token.id) }
                                catch { self.error = error.localizedDescription }
                                await load()
                            }
                        } label: { Label("吊销", systemImage: "xmark.circle") }
                    }
                }
                Button { creatingToken = true } label: {
                    Label("签发令牌", systemImage: "key")
                }
            }
        }
        .refreshable { await load() }
        .task { await load() }
        .sheet(isPresented: $creatingNode) {
            FedNodeFormView(api: api) {
                creatingNode = false
                Task { await load() }
            }
        }
        .sheet(isPresented: $creatingToken) {
            FedTokenFormView(api: api) { issued in
                creatingToken = false
                if let issued, let plain = issued.token {
                    secret = [(label: "联邦令牌（\(issued.label ?? "")）", value: plain)]
                }
                Task { await load() }
            }
        }
        .sheet(isPresented: Binding(get: { secret != nil },
                                     set: { if !$0 { secret = nil } })) {
            SecretRevealView(title: "令牌明文", items: secret ?? [])
        }
    }

    private func setPolicy(_ flag: String, _ on: Bool) {
        Task {
            do {
                policy = try await api.setFedPolicy([flag: on])
            } catch {
                self.error = error.localizedDescription
                await load()
            }
        }
    }

    private func load() async {
        do {
            nodes = try await api.fedNodes()
            tokens = try await api.fedTokens()
            policy = try await api.fedPolicy()
            error = nil
        } catch { self.error = error.localizedDescription }
    }
}

private struct FedNodeFormView: View {
    let api: APIClient
    let onDone: () -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var label = ""
    @State private var token = ""
    @State private var baseUrl = ""
    @State private var fallbackUrl = ""
    @State private var prefix = ""
    @State private var allowBotCreate = false
    @State private var status: String?
    @State private var busy = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("名称", text: $label)
                    SecureField("子节点 auth key", text: $token)
                    TextField("地址（key 自带可留空）", text: $baseUrl)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    TextField("备用地址", text: $fallbackUrl)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    TextField("前缀（留空自动派生）", text: $prefix)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    Toggle("允许创建 Bot", isOn: $allowBotCreate)
                }
                if let status {
                    Section { Text(status).font(.footnote).foregroundStyle(.red) }
                }
                Section {
                    Button("添加") { save() }
                        .disabled(busy || token.isEmpty)
                }
            }
            .navigationTitle("添加子节点")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") { dismiss() }
                }
            }
        }
    }

    private func save() {
        busy = true
        Task {
            do {
                try await api.createFedNode(
                    label: label, token: token, baseUrl: baseUrl,
                    fallbackUrl: fallbackUrl, prefix: prefix,
                    allowBotCreate: allowBotCreate)
                onDone()
            } catch { status = error.localizedDescription }
            busy = false
        }
    }
}

private struct FedTokenFormView: View {
    let api: APIClient
    let onDone: (FedTokenRow?) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var label = ""
    @State private var scopes: Set<String> = ["view"]
    @State private var ttlDays = 1
    @State private var status: String?
    @State private var busy = false

    private let allScopes = ["view", "input", "files", "admin"]

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("标签", text: $label)
                    Picker("有效期", selection: $ttlDays) {
                        Text("1 天").tag(1)
                        Text("7 天").tag(7)
                        Text("30 天").tag(30)
                        Text("永久").tag(0)
                    }
                }
                Section {
                    ForEach(allScopes, id: \.self) { scope in
                        Toggle(scope, isOn: Binding(
                            get: { scopes.contains(scope) },
                            set: { on in
                                if on { scopes.insert(scope) }
                                else { scopes.remove(scope) }
                            }))
                    }
                } header: {
                    Text("权限范围")
                } footer: {
                    Text("超出本机开放政策的范围会被服务端拒绝，先在政策区打开对应开关。")
                }
                if let status {
                    Section { Text(status).font(.footnote).foregroundStyle(.red) }
                }
                Section {
                    Button("签发") { save() }
                        .disabled(busy || scopes.isEmpty)
                }
            }
            .navigationTitle("签发令牌")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") { dismiss() }
                }
            }
        }
    }

    private func save() {
        busy = true
        Task {
            do {
                let issued = try await api.createFedToken(
                    label: label, scopes: Array(scopes).sorted(),
                    ttl: ttlDays * 86400)
                onDone(issued)
            } catch { status = error.localizedDescription }
            busy = false
        }
    }
}

// MARK: - Plugins

private struct PluginsAdminView: View {
    let api: APIClient
    @State private var plugins: [PluginRow] = []
    @State private var error: String?

    var body: some View {
        List {
            if let error { AdminErrorRow(message: error) }
            ForEach(plugins) { plugin in
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(plugin.displayName ?? plugin.name)
                            .fontWeight(.medium)
                        if let v = plugin.version {
                            Text(v).font(.caption2).foregroundStyle(.secondary)
                        }
                        if plugin.firstParty == true {
                            Text("官方").font(.caption2)
                                .padding(.horizontal, 5).padding(.vertical, 1)
                                .background(.quaternary, in: Capsule())
                        }
                        Spacer()
                        Toggle("", isOn: Binding(
                            get: { plugin.enabled == true },
                            set: { on in toggle(plugin, on) }))
                            .labelsHidden()
                    }
                    if let d = plugin.description, !d.isEmpty {
                        Text(d).font(.caption).foregroundStyle(.secondary)
                    }
                    if let e = plugin.error, !e.isEmpty {
                        Text(e).font(.caption).foregroundStyle(.red)
                    }
                    if let tools = plugin.tools, !tools.isEmpty {
                        Text("工具：" + tools.joined(separator: ", "))
                            .font(.caption2).foregroundStyle(.secondary)
                            .lineLimit(2)
                    }
                }
            }
            if plugins.isEmpty && error == nil {
                Text("暂无插件").foregroundStyle(.secondary)
            }
        }
        .refreshable { await load() }
        .task { await load() }
    }

    private func toggle(_ plugin: PluginRow, _ on: Bool) {
        Task {
            do { try await api.setPlugin(name: plugin.name, enabled: on) }
            catch { self.error = error.localizedDescription }
            await load()
        }
    }

    private func load() async {
        do { plugins = try await api.plugins().plugins ?? []; error = nil }
        catch { self.error = error.localizedDescription }
    }
}

// MARK: - Tunnel

private struct TunnelAdminView: View {
    let api: APIClient
    @State private var status: TunnelStatus?
    @State private var error: String?
    @State private var busy = false

    var body: some View {
        List {
            if let error { AdminErrorRow(message: error) }
            Section("公网隧道（cloudflared）") {
                LabeledContent("状态",
                               value: status?.running == true ? "运行中" : "已停止")
                if let url = status?.url, !url.isEmpty {
                    Text(url).font(.footnote.monospaced()).textSelection(.enabled)
                    Button {
                        UIPasteboard.general.string = url
                    } label: { Label("复制地址", systemImage: "doc.on.doc") }
                }
                if let e = status?.error, !e.isEmpty {
                    Text(e).font(.footnote).foregroundStyle(.red)
                }
                Button(status?.running == true ? "停止隧道" : "开启隧道") {
                    toggle()
                }
                .disabled(busy)
            }
            if let ts = status?.tailscale {
                Section("Tailscale") {
                    LabeledContent("已安装", value: ts.installed == true ? "是" : "否")
                    LabeledContent("运行中", value: ts.running == true ? "是" : "否")
                    if let host = ts.hostname, !host.isEmpty {
                        LabeledContent("主机名", value: host)
                    }
                    ForEach(ts.addresses ?? [], id: \.self) { addr in
                        Text(addr).font(.footnote.monospaced())
                            .textSelection(.enabled)
                    }
                }
            }
        }
        .refreshable { await load() }
        .task { await load() }
    }

    private func toggle() {
        busy = true
        Task {
            do {
                status = try await api.setTunnel(running: status?.running != true)
                error = nil
            } catch { self.error = error.localizedDescription }
            busy = false
        }
    }

    private func load() async {
        do { status = try await api.tunnelStatus(); error = nil }
        catch { self.error = error.localizedDescription }
    }
}

// MARK: - External bots

private struct ExtBotsAdminView: View {
    let api: APIClient
    @State private var data: ExtBotsResponse?
    @State private var error: String?
    @State private var creating = false
    @State private var secret: [(label: String, value: String)]?
    @State private var notice: String?

    var body: some View {
        List {
            if let error { AdminErrorRow(message: error) }
            if let notice {
                Text(notice).font(.footnote).foregroundStyle(.secondary)
            }
            Section("机器人") {
                ForEach(data?.bots ?? []) { bot in
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            if let n = bot.number {
                                Text("#\(n)").font(.caption.monospaced())
                                    .foregroundStyle(.secondary)
                            }
                            Text(bot.name).fontWeight(.medium)
                            if let w = bot.waiting, w > 0 {
                                Text("\(w) 待处理").font(.caption2)
                                    .foregroundStyle(.orange)
                            }
                        }
                        if let email = bot.notifyEmail, !email.isEmpty {
                            Text(email).font(.caption).foregroundStyle(.secondary)
                        }
                        if let seen = bot.seen, seen > 0 {
                            Text("最近活跃 \(Date(timeIntervalSince1970: seen).formatted())")
                                .font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                    .swipeActions(edge: .trailing) {
                        Button(role: .destructive) {
                            Task {
                                do { try await api.deleteExtBot(name: bot.name) }
                                catch { self.error = error.localizedDescription }
                                await load()
                            }
                        } label: { Label("删除", systemImage: "trash") }
                        Button {
                            Task {
                                do {
                                    try await api.notifyTestExtBot(name: bot.name)
                                    notice = "已向 \(bot.name) 发送测试通知邮件。"
                                } catch { notice = error.localizedDescription }
                            }
                        } label: { Label("测试通知", systemImage: "envelope") }
                    }
                }
                Button { creating = true } label: {
                    Label("添加外部机器人", systemImage: "plus")
                }
            }
            if let mail = data?.mail {
                Section("通知邮箱") {
                    LabeledContent("服务器", value: mail.host ?? "—")
                    LabeledContent("账号", value: mail.user ?? "—")
                    LabeledContent("就绪", value: mail.ready == true ? "是" : "否")
                }
            }
        }
        .refreshable { await load() }
        .task { await load() }
        .sheet(isPresented: $creating) {
            ExtBotFormView(api: api) { made in
                creating = false
                if let made {
                    var items: [(label: String, value: String)] = []
                    if let t = made.token {
                        items.append((label: "Token（\(made.name)）", value: t))
                    }
                    if let s = made.webhookSecret {
                        items.append((label: "Webhook 签名密钥", value: s))
                    }
                    if let b = made.base {
                        items.append((label: "API 基址", value: b))
                    }
                    if !items.isEmpty { secret = items }
                }
                Task { await load() }
            }
        }
        .sheet(isPresented: Binding(get: { secret != nil },
                                     set: { if !$0 { secret = nil } })) {
            SecretRevealView(title: "机器人凭据", items: secret ?? [])
        }
    }

    private func load() async {
        do { data = try await api.extBots(); error = nil }
        catch { self.error = error.localizedDescription }
    }
}

private struct ExtBotFormView: View {
    let api: APIClient
    let onDone: (ExtBotRow?) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var webhookUrl = ""
    @State private var notifyEmail = ""
    @State private var status: String?
    @State private var busy = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("名称", text: $name)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    TextField("Webhook URL（可空）", text: $webhookUrl)
                        .keyboardType(.URL)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    TextField("通知邮箱（可空）", text: $notifyEmail)
                        .keyboardType(.emailAddress)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                }
                if let status {
                    Section { Text(status).font(.footnote).foregroundStyle(.red) }
                }
                Section {
                    Button("创建") { save() }
                        .disabled(busy || name.isEmpty)
                }
            }
            .navigationTitle("添加外部机器人")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") { dismiss() }
                }
            }
        }
    }

    private func save() {
        busy = true
        Task {
            do {
                let made = try await api.createExtBot(
                    name: name, webhookUrl: webhookUrl,
                    notifyEmail: notifyEmail)
                onDone(made)
            } catch { status = error.localizedDescription }
            busy = false
        }
    }
}

// MARK: - Harness versions

private struct HarnessAdminView: View {
    let api: APIClient
    @State private var host = "localhost"
    @State private var rows: [HarnessRow] = []
    @State private var error: String?
    @State private var busy = false

    var body: some View {
        List {
            Section("主机") {
                HStack {
                    TextField("主机 id", text: $host)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    Button("查询") { Task { await load() } }
                        .disabled(busy || host.isEmpty)
                }
            }
            if let error { AdminErrorRow(message: error) }
            Section("Harness 版本") {
                ForEach(rows) { row in
                    HStack(spacing: 6) {
                        Circle()
                            .fill(row.installed == true ? Color.green : Color.gray)
                            .frame(width: 8, height: 8)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(row.name)
                            if let e = row.probeError, !e.isEmpty {
                                Text(e).font(.caption2).foregroundStyle(.red)
                            }
                        }
                        Spacer()
                        if row.upgrade == true {
                            Text("可升级").font(.caption2).foregroundStyle(.orange)
                        }
                        Text(row.version ?? (row.installed == true ? "已安装" : "未安装"))
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                    }
                }
                if rows.isEmpty && error == nil {
                    Text(busy ? "查询中…" : "暂无数据").foregroundStyle(.secondary)
                }
            }
        }
        .refreshable { await load() }
        .task { await load() }
    }

    private func load() async {
        busy = true
        do { rows = try await api.harnesses(host: host); error = nil }
        catch { self.error = error.localizedDescription }
        busy = false
    }
}
