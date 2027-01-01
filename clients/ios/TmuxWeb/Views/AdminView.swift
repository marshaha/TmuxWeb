import SwiftUI
import UIKit

/// System administration parity with the web settings pages:
/// remote hosts, federation (nodes/policy/tokens), plugins,
/// public tunnel, external bots, harness versions.
/// One-time secrets are shown in a sheet with copy buttons the
/// moment they are issued — the server never returns them again.
struct AdminView: View {
    let api: APIClient
    var group: Group = .hosts
    var initialSection: Section = .hosts

    /// Settings hierarchy groups (2026-12-27 定版): each feature
    /// has exactly one entry; 系统深度 is拆解 into these groups
    /// and the per-server detail page.
    enum Group {
        case hosts       // 主机与连接: 主机/子节点/隧道 (+导入分享 in settings)
        case plugins     // 插件与 Bot: 插件/外部机器人/委派
        case sessions    // 会话: 休眠/快照

        var sections: [Section] {
            switch self {
            case .hosts: return [.hosts, .federation, .tunnel]
            case .plugins: return [.plugins, .extBots, .relay]
            case .sessions: return [.sleep, .snapshots]
            }
        }
        var title: String {
            switch self {
            case .hosts: return "主机与连接"
            case .plugins: return "插件与 Bot"
            case .sessions: return "会话"
            }
        }
    }

    enum Section: String, CaseIterable, Identifiable {
        case hosts = "主机"
        case federation = "子节点"
        case plugins = "插件"
        case tunnel = "隧道"
        case extBots = "外部机器人"
        case sleep = "休眠"
        case snapshots = "快照"
        case relay = "委派"
        var id: String { rawValue }
    }

    @State private var section: Section

    init(api: APIClient, group: Group = .hosts,
         initialSection: Section? = nil) {
        self.api = api
        self.group = group
        let initial = initialSection ?? group.sections[0]
        self.initialSection = initial
        _section = State(initialValue: initial)
    }

    var body: some View {
        VStack(spacing: 0) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(group.sections) { s in
                        Button(s.rawValue) { section = s }
                            .font(.subheadline.weight(
                                section == s ? .semibold : .regular))
                            .foregroundStyle(section == s
                                             ? Color.white : Color.primary)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 6)
                            .background(section == s
                                        ? Color.accentColor
                                        : Color.secondary.opacity(0.12),
                                        in: Capsule())
                    }
                }
                .padding(.horizontal)
                .padding(.vertical, 8)
            }
            // Tab strip horizontal scroll owns its touches:
            // never slide/dismiss the settings page cover.
            .canvasGestureExcluded("adminTabs", scope: .page)

            switch section {
            case .hosts: RemoteHostsAdminView(api: api)
            case .federation: FederationAdminView(api: api)
            case .plugins: PluginsAdminView(api: api)
            case .tunnel: TunnelAdminView(api: api)
            case .extBots: ExtBotsAdminView(api: api)
            case .sleep: SleepAdminView(api: api)
            case .snapshots: SnapshotsAdminView(api: api)
            case .relay: RelayAdminView(api: api)
            }
        }
        .navigationTitle(group.title)
        .navigationBarTitleDisplayMode(.inline)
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
            Section {
                NavigationLink {
                    HostDetailView(api: api, host: nil)
                } label: {
                    Label("localhost（本机）", systemImage: "desktopcomputer")
                }
            } footer: {
                Text("点开一台服务器进下一级：agent 安装/token、WS 切换、harness 升级、重启恢复都在里面。长按拖动或点「排序」调整主机顺序。")
            }
            Section("远程主机") {
            ForEach(hosts) { host in
                NavigationLink {
                    HostDetailView(api: api, host: host)
                } label: {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        // Dot = directory observation, not WS client:
                        // an SSH host without a WS client is not offline.
                        Circle()
                            .fill(connectionDotColor(host))
                            .frame(width: 8, height: 8)
                        Text(host.name ?? host.id).fontWeight(.medium)
                        if host.enabled == false {
                            Text("已停用").font(.caption2).foregroundStyle(.secondary)
                        }
                        if let t = host.transport {
                            Text(t == "agent" ? "WS" : "SSH").font(.caption2)
                                .padding(.horizontal, 5).padding(.vertical, 1)
                                .background(.quaternary, in: Capsule())
                        }
                    }
                    Text("\(host.username ?? "")@\(host.hostname ?? ""):\(host.port ?? 22) · \(authLabel(host))")
                        .font(.caption).foregroundStyle(.secondary)
                    connectionLine(host)
                    if host.transport == "agent" {
                        AgentStatusLine(api: api, hostId: host.id)
                        Text("WS 客户端 \(agentStatusText(host))")
                            .font(.caption2)
                            .foregroundStyle(host.agentOnline == true
                                             ? Color.green : Color.secondary)
                    }
                    HostHistoryDisclosure(api: api, host: host) { fresh in
                        if let i = hosts.firstIndex(where: { $0.id == host.id }),
                           let newest = fresh.first,
                           (hosts[i].connection?.at ?? 0) <= (newest.at ?? 0) {
                            hosts[i].connection = newest
                        }
                    }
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
            .onMove { source, destination in
                var reordered = hosts
                reordered.move(fromOffsets: source,
                               toOffset: destination)
                hosts = reordered
                Task {
                    do {
                        hosts = try await api.reorderRemoteHosts(
                            ids: reordered.map(\.id))
                    } catch {
                        self.error = error.localizedDescription
                        await load()
                    }
                }
            }
            }
            Section {
                Button { creating = true } label: {
                    Label("添加远程主机", systemImage: "plus")
                }
            }
        }
        .toolbar { EditButton() }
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
        do { hosts = try await api.remoteHosts(observe: true); error = nil }
        catch { self.error = error.localizedDescription }
    }

    private func connectionDotColor(_ host: RemoteHostRow) -> Color {
        if host.enabled == false { return .gray }
        guard let row = host.connection else { return .gray }
        if row.isStale { return .gray }
        return row.isOk ? .green : .red
    }

    private func authLabel(_ host: RemoteHostRow) -> String {
        switch host.authType {
        case "key": return "私钥"
        case "agent":
            if let f = host.identityFile, !f.isEmpty {
                return "本机密钥 · \(f)"
            }
            return "本机密钥"
        default: return "密码"
        }
    }

    /// Connectivity + listing state, mirroring web connectionStatus().
    @ViewBuilder
    private func connectionLine(_ host: RemoteHostRow) -> some View {
        if let row = host.connection {
            let fallback = host.transport == "agent" && row.route == "ssh"
                ? " · SSH 回退" : ""
            let stale = row.isStale ? "上次检测 · " : ""
            Text("\(stale)\(row.observationLabel)\(fallback) · \(row.totalMs ?? 0) ms · \(checkedTime(row.at))")
                .font(.caption)
                .foregroundStyle(row.isStale ? Color.secondary
                                 : (row.isOk ? Color.green : Color.red))
        } else {
            Text(host.agentOnline == true ? "WS 已连接 · 列表待检测" : "待检测")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private func agentStatusText(_ host: RemoteHostRow) -> String {
        if host.agentOnline == true { return "●在线" }
        if let seen = host.agentLastSeen, seen > 0 {
            return "○离线 · 最后见到 \(checkedTime(seen))"
        }
        return "○离线 · 未连接过"
    }
}

/// "M/d HH:mm" like web checkedTime(); 暂无 when unknown.
private func checkedTime(_ ts: Double?) -> String {
    guard let ts, ts > 0 else { return "暂无" }
    let date = Date(timeIntervalSince1970: ts)
    return SharedFormat.monthDayTime.string(from: date)
}

/// 连接详情与历史: fingerprint/jump/tmux, recheck button, and the
/// coalesced observation history (lazy-loaded on first expand).
private struct HostHistoryDisclosure: View {
    let api: APIClient
    let host: RemoteHostRow
    var onHistory: ([HostConnection]) -> Void
    @State private var expanded = false
    @State private var rows: [HostConnection] = []
    @State private var info: String?
    @State private var busy = false

    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
            VStack(alignment: .leading, spacing: 4) {
                Text(detailLine)
                    .font(.caption2.monospaced())
                    .foregroundStyle(.secondary)
                HStack(spacing: 8) {
                    if let info {
                        Text(info).font(.caption2).foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("重新检测") { Task { await load(refresh: true) } }
                        .font(.caption)
                        .disabled(busy)
                }
                ForEach(rows) { row in
                    VStack(alignment: .leading, spacing: 1) {
                        Text(rangeLabel(row))
                            .font(.caption2).foregroundStyle(.secondary)
                        Text("\(row.observationLabel) · \(row.routeLabel)")
                            .font(.caption)
                            .foregroundStyle(row.isOk ? Color.primary : Color.red)
                        Text(timingsLabel(row))
                            .font(.caption2).foregroundStyle(.secondary)
                    }
                    .padding(.vertical, 2)
                    Divider()
                }
                Text("连续相同结果合并，耗时为最近一次。SSH 就绪含登录或连接复用。")
                    .font(.caption2).foregroundStyle(.secondary)
            }
            .padding(.top, 4)
        } label: {
            Text("连接详情与历史").font(.caption)
        }
        .onChange(of: expanded) { _, open in
            if open && rows.isEmpty && !busy {
                Task { await load(refresh: false) }
            }
        }
    }

    private var detailLine: String {
        var parts: [String] = []
        if let fp = host.fingerprint, !fp.isEmpty {
            parts.append(fp)
        } else {
            parts.append("指纹待首次连通时记录")
        }
        if let path = host.jumpPath, !path.isEmpty {
            parts.append("经由 \(path)")
        }
        if let tmux = host.tmuxPath, !tmux.isEmpty {
            parts.append("tmux: \(tmux)")
        } else {
            parts.append("tmux 路径待首次连通时记录")
        }
        return parts.joined(separator: " · ")
    }

    private func rangeLabel(_ row: HostConnection) -> String {
        if let count = row.count, count > 1 {
            return "\(checkedTime(row.since)) – \(checkedTime(row.at)) · \(count) 次"
        }
        return checkedTime(row.at)
    }

    private func timingsLabel(_ row: HostConnection) -> String {
        var parts: [String] = []
        if let v = row.tcpMs { parts.append("TCP \(v) ms") }
        if let v = row.jumpMs { parts.append("跳板 \(v) ms") }
        if let v = row.wsMs { parts.append("WS \(v) ms") }
        if let v = row.sshMs { parts.append("SSH 就绪 \(v) ms") }
        if let v = row.listMs { parts.append("列表 \(v) ms") }
        parts.append("合计 \(row.totalMs ?? 0) ms")
        return parts.joined(separator: " · ")
    }

    private func load(refresh: Bool) async {
        if busy { return }
        busy = true
        info = refresh ? "正在检测…" : "正在读取…"
        do {
            rows = try await api.remoteHostHistory(id: host.id,
                                                   refresh: refresh)
            onHistory(rows)
            info = rows.isEmpty
                ? "尚无检测记录"
                : "最近成功 \(checkedTime(rows.first?.lastSuccess))"
        } catch {
            info = error.localizedDescription
        }
        busy = false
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
    // Login-key picker (authType == "agent"): server ~/.ssh filenames
    // plus a custom-name escape hatch, mirroring web identityPicker().
    @State private var identityFiles: [String] = []
    @State private var identityChoice = ""       // "" auto | filename | ":custom"
    @State private var identityCustom = ""
    // Host-key picker: scanned choices by fingerprint; "" means
    // auto-select (create) or keep the pinned key (edit, same address).
    @State private var keyChoices: [HostKeyChoice] = []
    @State private var keyChoice = ""
    @State private var scannedAddress = ""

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
                        Text("本机密钥（SSH Agent）").tag("agent")
                    }
                    if form.authType == "agent" {
                        Picker("本机登录密钥", selection: $identityChoice) {
                            Text("自动选择").tag("")
                            ForEach(identityOptions, id: \.self) { name in
                                Text(name).tag(name)
                            }
                            Text("其他文件名…").tag(":custom")
                        }
                        if identityChoice == ":custom" {
                            TextField("密钥文件名，如 id_work",
                                      text: $identityCustom)
                                .autocorrectionDisabled()
                                .textInputAutocapitalization(.never)
                        }
                        Text("服务端账号 ~/.ssh 下的密钥；自动选择时由 SSH 按默认顺序尝试。")
                            .font(.caption2).foregroundStyle(.secondary)
                    } else if form.authType == "key" {
                        TextEditor(text: $form.credential)
                            .font(.footnote.monospaced())
                            .frame(minHeight: 90)
                    } else {
                        SecureField(existing == nil ? "密码" : "密码（留空不改）",
                                    text: $form.credential)
                    }
                    Picker("传输", selection: $form.transport) {
                        Text("SSH").tag("ssh")
                        Text("WS").tag("agent")
                    }
                }
                Section("主机密钥") {
                    Picker("服务器密钥", selection: $keyChoice) {
                        Text(pinned ? "保留已保存的密钥" : "自动选择").tag("")
                        ForEach(keyChoices) { key in
                            Text(key.label).tag(key.fingerprint ?? "")
                        }
                    }
                    .onChange(of: keyChoice) { _, _ in applyKeyChoice() }
                    Button("读取密钥") { Task { await scan(explicit: true) } }
                        .disabled(busy || form.hostname.isEmpty)
                    Text(keyNote)
                        .font(.caption.monospaced())
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                    Toggle("跳过连接校验保存", isOn: Binding(
                        get: { !form.verify },
                        set: { form.verify = !$0 }))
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
                    form.identityFile = h.identityFile ?? ""
                    identityChoice = form.identityFile
                }
            }
            .task { await loadIdentities() }
            .onChange(of: form.hostname) { _, _ in addressChanged() }
            .onChange(of: portText) { _, _ in addressChanged() }
        }
    }

    private var valid: Bool {
        !form.name.isEmpty && !form.hostname.isEmpty && !form.username.isEmpty
            && Int(portText) != nil
    }

    /// Editing the same address with a stored fingerprint: saving
    /// without a fresh scan keeps the pinned key (name/auth-only
    /// edits included), exactly like web serverKeyPicker.pinned().
    private var pinned: Bool {
        guard let h = existing, let fp = h.fingerprint, !fp.isEmpty
        else { return false }
        return (h.hostname ?? "") == form.hostname.trimmingCharacters(in: .whitespaces)
            && (h.port ?? 22) == (Int(portText) ?? 22)
    }

    private var keyNote: String {
        if !form.fingerprint.isEmpty { return form.fingerprint }
        if pinned { return existing?.fingerprint ?? "" }
        return "可先读取并核对指纹。自动选择优先使用 Ed25519。"
    }

    private var identityOptions: [String] {
        var names = identityFiles
        let current = existing?.identityFile ?? ""
        if !current.isEmpty && !names.contains(current) {
            names.append(current)
        }
        return names
    }

    private func syncPort() { form.port = Int(portText) ?? 22 }

    private func addressChanged() {
        // Scanned keys belong to the old address; drop them. A pinned
        // key only survives while the address is unchanged.
        if scannedAddress != addressKey {
            keyChoices = []
            keyChoice = ""
            form.hostKey = ""
            form.fingerprint = ""
            form.confirmFingerprint = ""
        }
    }

    private var addressKey: String {
        "\(form.hostname.trimmingCharacters(in: .whitespaces)):\(Int(portText) ?? 22)"
    }

    private func loadIdentities() async {
        if let files = try? await api.remoteIdentities() {
            identityFiles = files
        }
    }

    /// Resolve the identity picker into form.identityFile.
    /// Returns false (with status set) on an empty custom name.
    private func syncIdentity() -> Bool {
        if form.authType != "agent" {
            form.identityFile = ""
            return true
        }
        if identityChoice == ":custom" {
            let name = identityCustom.trimmingCharacters(in: .whitespaces)
            if name.isEmpty {
                status = "请填写密钥文件名，或改用自动选择"
                return false
            }
            form.identityFile = name
        } else {
            form.identityFile = identityChoice
        }
        return true
    }

    private func applyKeyChoice() {
        if let key = keyChoices.first(where: { $0.fingerprint == keyChoice }) {
            form.hostKey = key.hostKey ?? ""
            form.fingerprint = key.fingerprint ?? ""
            form.confirmFingerprint = key.fingerprint ?? ""
        } else {
            form.hostKey = ""
            form.fingerprint = ""
            form.confirmFingerprint = ""
        }
    }

    /// Scan and populate the picker. Explicit scans always re-read;
    /// implicit (test/save) scans keep an existing choice and skip
    /// entirely when a pinned key covers this address.
    @discardableResult
    private func scan(explicit: Bool) async -> Bool {
        syncPort()
        if !explicit && !keyChoice.isEmpty { return true }
        if !explicit && pinned { return true }
        if form.hostname.isEmpty {
            status = "请先填写主机名或 IP"
            return false
        }
        busy = true
        defer { busy = false }
        do {
            let r = try await api.scanHostKey(
                hostname: form.hostname.trimmingCharacters(in: .whitespaces),
                port: form.port)
            let previous = keyChoice
            let priorKey = keyChoices.first(where: { $0.fingerprint == previous })
            keyChoices = r.keys
            scannedAddress = addressKey
            if !previous.isEmpty
                && !keyChoices.contains(where: { $0.fingerprint == previous }) {
                if let priorKey { keyChoices.append(priorKey) }
                keyChoice = previous
                applyKeyChoice()
                status = "服务器密钥已变化，仍保留原选择。请核对指纹后再切换。"
                return false
            }
            if keyChoice.isEmpty && !pinned {
                // Auto-select = server-preferred (ed25519 first).
                keyChoice = r.fingerprint ?? keyChoices.first?.fingerprint ?? ""
            }
            applyKeyChoice()
            if explicit { status = nil }
            return true
        } catch {
            if !form.verify && (existing?.fingerprint ?? "").isEmpty {
                // Skip-verify save without a reachable scan: the key
                // is pinned on first successful connection (TOFU).
                form.hostKey = ""
                form.fingerprint = ""
                form.confirmFingerprint = ""
                return true
            }
            status = error.localizedDescription
            return false
        }
    }

    private func test() {
        syncPort()
        guard syncIdentity() else { return }
        Task {
            guard await scan(explicit: false) else { return }
            busy = true
            do {
                let r = try await api.testRemoteHost(form)
                status = "联通成功：SSH 正常，发现 \(r.paneCount ?? 0) 个窗格"
                    + ((r.sessions?.isEmpty == false)
                       ? "，session：" + (r.sessions ?? []).joined(separator: ", ")
                       : "")
            } catch { status = "联通失败：" + error.localizedDescription }
            busy = false
        }
    }

    private func save() {
        syncPort()
        guard syncIdentity() else { return }
        Task {
            guard await scan(explicit: false) else { return }
            busy = true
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
                    secret = [(label: "子节点令牌（\(issued.label ?? "")）", value: plain)]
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
            // Web: 扩展中心 button above the plugin list, with
            // the enabled count under it.
            Section {
                NavigationLink {
                    ExtensionsCenterView(api: api)
                } label: {
                    Text("扩展中心")
                }
            } footer: {
                if !plugins.isEmpty {
                    Text("\(plugins.filter { $0.enabled == true }.count) / \(plugins.count) 已启用")
                }
            }
            ForEach(plugins) { plugin in
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        // One line, never mid-word wrap: with
                        // version + 官方 + gear + toggle on the
                        // row, "WorkBuddy" used to break its
                        // trailing "y" onto a second line.
                        Text(plugin.displayName ?? plugin.name)
                            .fontWeight(.medium)
                            .lineLimit(1)
                            .minimumScaleFactor(0.85)
                            .layoutPriority(1)
                        if let v = plugin.version {
                            Text(v).font(.caption2).foregroundStyle(.secondary)
                                .fixedSize()
                        }
                        if plugin.firstParty == true {
                            Text("官方").font(.caption2)
                                .padding(.horizontal, 5).padding(.vertical, 1)
                                .background(.quaternary, in: Capsule())
                                .fixedSize()
                        }
                        Spacer(minLength: 4)
                        // Embedded native settings: the plugin
                        // declares [settings] native in its
                        // manifest; the gear pushes that page.
                        if plugin.settings?.native != nil {
                            NavigationLink {
                                PluginSettingsView(api: api,
                                                   plugin: plugin)
                            } label: { Image(systemName: "gearshape") }
                            .disabled(plugin.enabled != true)
                            // The gear is the affordance; the
                            // list chevron only steals width
                            // from the plugin name.
                            .navigationLinkIndicatorVisibility(.hidden)
                            .accessibilityLabel(
                                "\(plugin.settings?.title ?? plugin.displayName ?? plugin.name)设置")
                        }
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
            do {
                try await api.setPlugin(name: plugin.name, enabled: on)
                AppLog.log("plugins",
                           "\(plugin.name) \(on ? "enabled" : "disabled")")
                // The sidebar host list must reflect the
                // switch at once (a disabled chat plugin's
                // account rows vanish, an enabled one's
                // appear) — not at the next 20s poll, and
                // never only after an app restart.
                NotificationCenter.default.post(
                    name: .hostsChanged, object: nil)
            } catch { self.error = error.localizedDescription }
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
    @State private var renotifying: String?
    @State private var detailBot: ExtBotRow?
    @State private var detailBusy = false
    @State private var deletingBot: ExtBotRow?

    var body: some View {
        List {
            if let error { AdminErrorRow(message: error) }
            if let notice {
                Text(notice).font(.footnote).foregroundStyle(.secondary)
            }
            Section("机器人") {
                ForEach(data?.bots ?? []) { bot in
                    Button { detailBot = bot } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            if let n = bot.number {
                                Text("#\(n)").font(.caption.monospaced())
                                    .foregroundStyle(.secondary)
                            }
                            Text(bot.label).fontWeight(.medium)
                            if let w = bot.waiting, w > 0 {
                                Text("\(w) 待处理").font(.caption2)
                                    .foregroundStyle(.orange)
                            }
                        }
                        if let email = bot.notifyEmail, !email.isEmpty {
                            Text("邮件通知：\(email)")
                                .font(.caption).foregroundStyle(.secondary)
                            if let notifyError = bot.notifyError, !notifyError.isEmpty {
                                Text(notifyError).font(.caption2).foregroundStyle(.red)
                            } else if let notified = bot.notified, notified > 0 {
                                Text("上次发出：\(Date(timeIntervalSince1970: notified).formatted())")
                                    .font(.caption2).foregroundStyle(.secondary)
                            }
                        }
                        if let seen = bot.seen, seen > 0 {
                            Text("最近活跃 \(Date(timeIntervalSince1970: seen).formatted())")
                                .font(.caption2).foregroundStyle(.secondary)
                        }
                        if let hook = bot.webhookUrl, !hook.isEmpty {
                            Text("Webhook：\(hook)")
                                .font(.caption2).foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                        Text("Relay 权限 / 管理 ›")
                            .font(.caption2).foregroundStyle(Color.accentColor)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .swipeActions(edge: .trailing) {
                        Button(role: .destructive) {
                            deletingBot = bot
                        } label: { Label("删除", systemImage: "trash") }
                        if bot.notifyEmail?.isEmpty == false {
                            Button {
                                Task {
                                    do {
                                        try await api.notifyTestExtBot(name: bot.name)
                                        notice = "已向 \(bot.name) 发送测试通知邮件。"
                                    } catch { notice = "测试失败：\(error.localizedDescription)" }
                                }
                            } label: { Label("测试通知", systemImage: "envelope") }
                        }
                        if bot.notifyEmail?.isEmpty == false,
                           (bot.notified ?? 0) > 0 {
                            Button {
                                renotify(bot)
                            } label: {
                                Label(renotifying == bot.name ? "重发中…" : "重发上次通知",
                                      systemImage: "arrow.uturn.backward")
                            }
                            .disabled(renotifying != nil)
                            .tint(.orange)
                        }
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
                    NavigationLink {
                        ExtBotMailConfigView(api: api)
                    } label: {
                        Label("编辑发信邮箱配置", systemImage: "envelope")
                    }
                }
            }
            if let server = data?.server, !server.isEmpty {
                Section("服务器") { Text(server).font(.caption.monospaced()) }
            }
        }
        .refreshable { await load() }
        .task { await load() }
        .sheet(isPresented: $creating) {
            ExtBotFormView(api: api) { made in
                creating = false
                if let made {
                    secret = ExtBotSecretItems.make(api: api, made: made)
                }
                Task { await load() }
            }
        }
        .sheet(isPresented: Binding(get: { secret != nil },
                                     set: { if !$0 { secret = nil } })) {
            SecretRevealView(title: "机器人凭据", items: secret ?? [])
        }
        .sheet(item: $detailBot, onDismiss: { detailBusy = false }) { bot in
            NavigationStack {
                ExtBotDetailView(api: api, bot: bot,
                                 onChanged: { Task { await load() } },
                                 onDeleted: {
                                     detailBot = nil
                                     Task { await load() }
                                 },
                                 onBusyChanged: { detailBusy = $0 })
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            // Mid-rotate dismissal would lose
                            // the one-time new key.
                            Button("关闭") { detailBot = nil }
                                .disabled(detailBusy)
                        }
                    }
            }
        }
        .confirmationDialog(
            "移除外部机器人 \(deletingBot?.name ?? "")？",
            isPresented: Binding(get: { deletingBot != nil },
                                 set: { if !$0 { deletingBot = nil } }),
            titleVisibility: .visible) {
            Button("移除", role: .destructive) {
                if let bot = deletingBot {
                    deletingBot = nil
                    Task {
                        do { try await api.deleteExtBot(name: bot.name) }
                        catch { self.error = error.localizedDescription }
                        await load()
                    }
                }
            }
            Button("取消", role: .cancel) { deletingBot = nil }
        } message: {
            Text("它的凭证会立刻失效，Relay 授权与信箱里未处理的请求也会删除。")
        }
    }

    private func load() async {
        do { data = try await api.extBots(); error = nil }
        catch { self.error = error.localizedDescription }
    }

    private func renotify(_ bot: ExtBotRow) {
        renotifying = bot.name
        Task {
            do {
                let sent = try await api.renotifyExtBot(name: bot.name)
                if let id = sent.id, let accepted = sent.accepted {
                    notice = "已重发请求 \(id) 的通知（\(accepted) UTC 被发信服务器接受）"
                } else if let id = sent.id {
                    notice = "已重发请求 \(id) 的通知。"
                } else {
                    notice = "已重发 \(bot.name) 的上次通知。"
                }
                await load()
            } catch {
                notice = "重发失败：\(error.localizedDescription)"
            }
            renotifying = nil
        }
    }
}

struct ExtBotFormView: View {
    let api: APIClient
    let onDone: (ExtBotRow?) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var webhookUrl = ""
    @State private var notifyEmail = ""
    @State private var useEmail = false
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
                    Toggle("邮件通知", isOn: $useEmail)
                    if useEmail {
                        TextField("通知邮箱", text: $notifyEmail)
                            .keyboardType(.emailAddress)
                            .autocorrectionDisabled()
                            .textInputAutocapitalization(.never)
                        Text("仅发送请求编号，需先配置发信邮箱。").font(.caption).foregroundStyle(.secondary)
                    }
                }
                .disabled(busy)
                if let status {
                    Section { Text(status).font(.footnote).foregroundStyle(.red) }
                }
                Section {
                    Text("接入 ID 由 2–24 个小写字母、数字或连字符组成，首位必须是字母。创建后可编辑显示名称，接入 ID 和 Webhook 固定。Bearer 密钥只在创建时显示一次，遗失可在机器人详情里重置。")
                        .font(.caption).foregroundStyle(.secondary)
                    Button(busy ? "创建中…" : "创建") { save() }
                        .disabled(busy || !nameValid || !emailValid)
                }
            }
            .navigationTitle("添加外部机器人")
            .navigationBarTitleDisplayMode(.inline)
            // No cancel / swipe-dismiss while the create is in
            // flight: the response carries the one-time key,
            // and dismissing first would lose it (the bot
            // would exist with a key nobody saw).
            .interactiveDismissDisabled(busy)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") { dismiss() }
                        .disabled(busy)
                }
            }
        }
    }

    private var nameValid: Bool {
        name.trimmingCharacters(in: .whitespaces).lowercased()
            .range(of: #"^[a-z][a-z0-9-]{1,23}$"#,
                   options: .regularExpression) != nil
    }
    private var emailValid: Bool {
        let v = notifyEmail.trimmingCharacters(in: .whitespaces)
        return !useEmail || v.range(
            of: #"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$"#,
            options: .regularExpression) != nil
    }

    private func save() {
        guard !busy else { return }
        busy = true
        Task {
            do {
                let made = try await api.createExtBot(
                    name: name.trimmingCharacters(in: .whitespaces).lowercased(),
                    webhookUrl: webhookUrl.trimmingCharacters(in: .whitespaces),
                    notifyEmail: useEmail ? notifyEmail.trimmingCharacters(in: .whitespaces) : "")
                onDone(made)
            } catch { status = error.localizedDescription }
            busy = false
        }
    }
}

// MARK: - Harness versions

struct HarnessAdminView: View {
    let api: APIClient
    /// Fixed server when opened from a host detail page.
    var fixedHost: String?
    @State private var host = "localhost"
    @State private var hostOptions: [Host] = []
    @State private var rows: [HarnessRow] = []
    @State private var error: String?
    @State private var busy = false
    @State private var panes: [Pane] = []
    /// Host the rows/panes on screen belong to; controls
    /// stay disabled until it matches the picked host, so
    /// a failed load never enables the prior host's rows.
    @State private var loadedHost: String?
    /// Permission choices keyed by exact host/provider/
    /// pane id+pid (HarnessRestartLogic.choiceKey) — a
    /// choice never survives a host switch, a pane
    /// identity change, or an implicit pane fallback.
    @State private var accessChoices: [String: String] = [:]
    @State private var paneByProvider: [String: String] = [:]
    @State private var singleTarget:
        HarnessRestartLogic.Choice?
    @State private var batchTarget:
        HarnessRestartLogic.Batch?
    @State private var loadGeneration = 0
    @State private var actionGeneration = 0
    @State private var notice: String?

    /// Web harness-maintenance resumable set.
    private static let resumable: Set<String> =
        ["codex", "claude", "hermes", "kimi"]

    private func batchPanes(_ provider: String) -> [Pane] {
        panes.filter { ($0.provider ?? "") == provider }
    }

    private func identity(_ pane: Pane)
        -> HarnessRestartLogic.PaneIdentity {
        HarnessRestartLogic.PaneIdentity(
            id: pane.id, pid: pane.panePid ?? "",
            provider: pane.provider ?? "")
    }

    private var identities: [HarnessRestartLogic.PaneIdentity] {
        panes.map(identity)
    }

    /// Drop every choice/confirmation tied to the old
    /// host or pane identities, and invalidate in-flight
    /// action writes.
    private func clearChoices() {
        accessChoices = [:]
        paneByProvider = [:]
        singleTarget = nil
        batchTarget = nil
        actionGeneration += 1
        busy = false
    }

    var body: some View {
        List {
            Section("主机") {
                if let fixedHost {
                    LabeledContent("服务器", value: fixedHost)
                } else {
                    // List picker like Web's harness-host select
                    // (user 2026-12-29: 列表选择，不是手动输入).
                    Picker("服务器", selection: $host) {
                        ForEach(hostOptions) { option in
                            Text(option.displayName)
                                .tag(option.id)
                        }
                        if hostOptions.isEmpty {
                            Text("localhost（本机）")
                                .tag("localhost")
                        }
                    }
                    .disabled(busy)
                    .onChange(of: host) { _, newHost in
                        // Host identity changed: prior rows
                        // and choices are not this host's.
                        if loadedHost != newHost {
                            rows = []
                            panes = []
                            loadedHost = nil
                            notice = nil
                            clearChoices()
                        }
                        if !busy { Task { await load() } }
                    }
                }
            }
            if let error { AdminErrorRow(message: error) }
            if let notice {
                Section { Text(notice).font(.footnote).foregroundStyle(.green) }
            }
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
                    // Web harness maintenance: pick one
                    // session or all of this CLI, choose the
                    // restart permission mode, resume the
                    // same conversation(s) (0.237).
                    if Self.resumable.contains(row.name.lowercased()),
                       loadedHost == host,
                       !batchPanes(row.name.lowercased()).isEmpty {
                        harnessRestartControls(
                            provider: row.name.lowercased())
                    }
                }
                if rows.isEmpty && error == nil {
                    Text(busy ? "查询中…" : "暂无数据").foregroundStyle(.secondary)
                }
            }
        }
        .refreshable { await load() }
        .task {
            if let fixedHost { host = fixedHost }
            await load()
        }
        .confirmationDialog(
            batchConfirmTitle,
            isPresented: Binding(
                get: { batchTarget != nil },
                set: { if !$0 { batchTarget = nil } }),
            titleVisibility: .visible) {
            if let batch = batchTarget,
               batch.host == host {
                Button("全部重启续聊", role: .destructive) {
                    batchTarget = nil
                    Task { await restartBatch(batch) }
                }
            }
            Button("取消", role: .cancel) { batchTarget = nil }
        }
        .confirmationDialog(
            singleConfirmTitle,
            isPresented: Binding(
                get: { singleTarget != nil },
                set: { if !$0 { singleTarget = nil } }),
            titleVisibility: .visible) {
            if let target = singleTarget,
               HarnessRestartLogic.isCurrent(
                target, host: host, panes: identities) {
                Button("重启续聊", role: .destructive) {
                    singleTarget = nil
                    Task { await restartSingle(target) }
                }
            }
            Button("取消", role: .cancel) {
                singleTarget = nil
            }
        }
    }

    private static func accessWarning(_ access: String)
        -> String {
        access == "yolo"
            ? "将开启 YOLO 完整授权，工具可直接执行命令。"
            : access == "normal" ? "启动时不附加 YOLO 参数。" : ""
    }

    private var batchConfirmTitle: String {
        guard let batch = batchTarget else { return "" }
        return "在 \(batch.host) 重启 \(batch.targets.count) 个 "
            + "\(batch.provider) 会话并接回原对话？"
            + Self.accessWarning(batch.access)
            + "终端滚动记录会清空。忙碌或无法核对身份的窗格将跳过。"
    }

    private var singleConfirmTitle: String {
        guard let target = singleTarget else { return "" }
        guard HarnessRestartLogic.isCurrent(
            target, host: host, panes: identities) else {
            return "会话已变化，请重新选择。"
        }
        let pane = panes.first { $0.id == target.paneId }
        let label = pane.map(paneLabel) ?? target.paneId
        return "重启 " + label + " 并接回原对话？"
            + Self.accessWarning(target.access)
            + "终端滚动记录会清空。"
    }

    private func paneLabel(_ pane: Pane) -> String {
        (pane.number.map { "#\($0) · " } ?? "")
            + pane.displayTitle
    }

    @ViewBuilder
    private func harnessRestartControls(provider: String)
        -> some View {
        let candidates = batchPanes(provider)
        let selectedPane = candidates.first {
            $0.id == (paneByProvider[provider] ?? "")
        } ?? candidates.first
        let selected = Binding(
            get: { selectedPane?.id ?? "" },
            set: { paneByProvider[provider] = $0 })
        let access = Binding(
            get: {
                HarnessRestartLogic.access(
                    choices: accessChoices, host: host,
                    provider: provider,
                    pane: selectedPane.map(identity))
            },
            set: { value in
                guard let pane = selectedPane else { return }
                let key = HarnessRestartLogic.choiceKey(
                    host: host, provider: provider,
                    paneId: pane.id,
                    panePid: pane.panePid ?? "")
                accessChoices[key] = value
            })
        VStack(alignment: .leading, spacing: 6) {
            Picker("对话", selection: selected) {
                ForEach(candidates) { pane in
                    Text(paneLabel(pane)).tag(pane.id)
                }
            }
            .font(.caption)
            .disabled(busy)
            Picker("重启权限", selection: access) {
                Text("默认续聊").tag("")
                Text("YOLO 完整授权").tag("yolo")
                Text("不加 YOLO 参数").tag("normal")
            }
            .font(.caption)
            .disabled(busy)
            HStack(spacing: 8) {
                Button {
                    guard let pane = selectedPane else { return }
                    singleTarget = HarnessRestartLogic.Choice(
                        host: host, provider: provider,
                        paneId: pane.id,
                        panePid: pane.panePid ?? "",
                        access: access.wrappedValue)
                } label: {
                    Label("重启续聊",
                          systemImage: "arrow.counterclockwise")
                        .font(.caption)
                }
                .disabled(busy || selectedPane == nil)
                Button {
                    batchTarget = HarnessRestartLogic.batch(
                        host: host, provider: provider,
                        access: access.wrappedValue,
                        panes: identities)
                } label: {
                    Label("全部重启续聊（\(candidates.count) 个会话）",
                          systemImage: "arrow.counterclockwise")
                        .font(.caption)
                }
                .disabled(busy)
            }
        }
    }

    private func restartSingle(
        _ target: HarnessRestartLogic.Choice
    ) async {
        guard HarnessRestartLogic.isCurrent(
            target, host: host, panes: identities)
        else { return }
        busy = true
        actionGeneration += 1
        let generation = actionGeneration
        func current() -> Bool {
            generation == actionGeneration
                && target.host == host
        }
        do {
            let result = try await api.restartResume(
                paneId: target.paneId,
                fullAccess: HarnessRestartLogic.fullAccess(
                    target.access))
            guard current() else { return }
            notice = "已接回会话 "
                + (result.sessionId ?? target.paneId)
                + ((result.roomWarning ?? "").isEmpty
                   ? "" : " · " + (result.roomWarning ?? ""))
            error = nil
        } catch {
            guard current() else { return }
            self.error = error.localizedDescription
        }
        guard current() else { return }
        busy = false
        await load()
    }

    private func load() async {
        loadGeneration += 1
        let generation = loadGeneration
        busy = true
        func current(_ requested: String) -> Bool {
            generation == loadGeneration && requested == host
        }
        // Host list for the picker: tmux hosts only (chat
        // account rows have no harness to manage), same
        // filter as the new-session host picker.
        let hosts: [Host]
        do {
            hosts = try await api.hosts(refresh: false)
        } catch {
            guard generation == loadGeneration else { return }
            // Load failure: prior host rows must not stay
            // enabled under this host.
            rows = []
            panes = []
            loadedHost = nil
            clearChoices()
            self.error = error.localizedDescription
            busy = false
            return
        }
        guard generation == loadGeneration else { return }
        hostOptions = hosts.filter {
            !$0.isMuseChatHost
                && !$0.isWorkBuddyAccountHost
                && $0.id != "dsh-gateway"
        }
        if fixedHost == nil,
           !hostOptions.contains(where: { $0.id == host }),
           let first = hostOptions.first(where: {
               $0.id == "localhost"
           }) ?? hostOptions.first {
            // Programmatic fix-up: identity changed, so
            // choices/rows from the old host are void.
            host = first.id
            rows = []
            panes = []
            loadedHost = nil
            clearChoices()
            busy = true
        }
        let requestedHost = host
        let freshPanes =
            hosts.first(where: { $0.id == requestedHost })?
                .panes ?? []
        if HarnessRestartLogic.identitiesChanged(
            old: identities, new: freshPanes.map(identity)) {
            clearChoices()
            busy = true
        }
        panes = freshPanes
        do {
            let fresh = try await api.harnesses(
                host: requestedHost)
            guard current(requestedHost) else { return }
            rows = fresh
            loadedHost = requestedHost
            error = nil
        } catch {
            guard current(requestedHost) else { return }
            rows = []
            loadedHost = nil
            self.error = error.localizedDescription
        }
        if generation == loadGeneration { busy = false }
    }

    private func restartBatch(
        _ batch: HarnessRestartLogic.Batch
    ) async {
        guard batch.host == host, !batch.targets.isEmpty
        else { return }
        busy = true
        actionGeneration += 1
        let generation = actionGeneration
        func current() -> Bool {
            generation == actionGeneration
                && batch.host == host
        }
        do {
            let result = try await api.harnessRestartBatch(
                host: batch.host,
                panes: batch.targets.map {
                    (pane: $0.pane, provider: $0.provider,
                     pid: $0.pid)
                },
                fullAccess: HarnessRestartLogic.fullAccess(
                    batch.access))
            guard current() else { return }
            notice = "已提交批量重启：\(result.total ?? batch.targets.count) 个会话，后台逐个接回"
            error = nil
        } catch {
            guard current() else { return }
            self.error = error.localizedDescription
        }
        if current() { busy = false }
    }
}

/// One server's next-level menu (2026-12-27 定版): agent
/// install/token, WS switch (in the edit form's 传输 picker,
/// like Web), harness upgrade and restart-resume all live
/// here instead of a flat 系统深度 page. `host == nil` is
/// localhost: no agent install / edit, harness + restart only.
struct HostDetailView: View {
    let api: APIClient
    let host: RemoteHostRow?
    @State private var editing = false
    @State private var deleting = false
    @Environment(\.dismiss) private var dismiss

    private var hostId: String { host?.id ?? "localhost" }
    private var title: String {
        host?.name ?? host?.id ?? "localhost（本机）"
    }

    var body: some View {
        List {
            if let host {
                Section("连接") {
                    LabeledContent(
                        "地址",
                        value: "\(host.username ?? "")@\(host.hostname ?? ""):\(host.port ?? 22)")
                    LabeledContent(
                        "传输",
                        value: host.transport == "agent"
                            ? "WS（agent）" : "SSH")
                    Button { editing = true } label: {
                        Label("编辑主机（WS 切换）",
                              systemImage: "pencil")
                    }
                }
                Section("服务器 Agent") {
                    NavigationLink {
                        AdminDeepView(api: api, scope: .agent(hostId))
                    } label: {
                        Label("Agent 安装 / Token",
                              systemImage: "arrow.down.circle")
                    }
                }
            }
            Section("Harness") {
                NavigationLink {
                    AdminDeepView(api: api, scope: .harness(hostId))
                } label: {
                    Label("Harness 版本升级",
                          systemImage: "arrow.up.circle")
                }
                NavigationLink {
                    HarnessAdminView(api: api, fixedHost: hostId)
                } label: {
                    Label("Harness 版本与全部重启续聊",
                          systemImage: "list.bullet.rectangle")
                }
                NavigationLink {
                    AdminDeepView(api: api, scope: .restart(hostId))
                } label: {
                    Label("重启恢复（单窗格）",
                          systemImage: "arrow.counterclockwise")
                }
            }
            if host != nil {
                Section {
                    Button(role: .destructive) {
                        deleting = true
                    } label: {
                        Label("删除主机", systemImage: "trash")
                    }
                }
            }
        }
        .navigationTitle(title)
        .navigationBarTitleDisplayMode(.inline)
        .sheet(isPresented: $editing) {
            RemoteHostFormView(api: api, existing: host) {
                editing = false
            }
        }
        .confirmationDialog("删除主机 \(title)？",
                            isPresented: $deleting) {
            Button("删除", role: .destructive) {
                Task {
                    try? await api.deleteRemoteHost(id: hostId)
                    dismiss()
                }
            }
            Button("取消", role: .cancel) {}
        }
    }
}
