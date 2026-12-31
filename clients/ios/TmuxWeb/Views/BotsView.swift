import SwiftUI
import UIKit

/// Bots across hosts: list per host, new bot / new chat, documents
/// (soul/user/memory), tool inheritance, share link, delete.
struct BotsView: View {
    let api: APIClient
    let hosts: [Host]
    var onOpenPane: (String) -> Void

    @State private var catalogs: [String: HostAgents] = [:]
    @State private var loadedHosts: [Host] = []
    private var effectiveHosts: [Host] {
        hosts.isEmpty ? loadedHosts : hosts
    }
    @State private var loading = false
    @State private var loadGeneration = 0
    @State private var error: String?
    @State private var creatingOnHost: Host?
    @State private var selectedBot: BotSelection?
    /// External bots (mailbox / relay), distinct from the
    /// per-host bots above: relay grants key on these names.
    @State private var extBots: [ExtBotRow] = []
    @State private var extBotsLoaded = false
    @State private var detailBot: ExtBotRow?
    @State private var detailBusy = false
    @State private var extExpanded = true
    @State private var botsExpanded = true
    @State private var creatingExtBot = false
    @State private var extSecret: [(label: String, value: String)]?

    /// Only bots that actually exist, flattened across hosts —
    /// no per-server sections full of blanks.
    private var existingBots: [BotSelection] {
        effectiveHosts.flatMap { host in
            (catalogs[host.id]?.bots ?? []).map {
                BotSelection(host: host, bot: $0)
            }
        }
    }
    private var creatableHosts: [Host] {
        effectiveHosts.filter { catalogs[$0.id]?.allowBotCreate ?? true }
    }

    private struct BotSelection: Identifiable {
        let host: Host
        let bot: BotInfo
        var id: String { "\(host.id)/\(bot.id)" }
    }

    var body: some View {
        let bots = existingBots
        let creatable = creatableHosts
        return List {
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }

            // External bots first, collapsible.
            Section {
                DisclosureGroup(isExpanded: $extExpanded) {
                    ForEach(extBots) { bot in
                        Button {
                            detailBot = bot
                        } label: {
                            HStack {
                                Image(systemName: "arrow.left.arrow.right")
                                    .foregroundStyle(.secondary)
                                VStack(alignment: .leading, spacing: 2) {
                                    HStack(spacing: 6) {
                                        Text(bot.label)
                                            .foregroundStyle(.primary)
                                        if let n = bot.number {
                                            Text("#\(n)")
                                                .font(.caption.monospaced())
                                                .foregroundStyle(.secondary)
                                        }
                                    }
                                    Text(extBotSubtitle(bot))
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                }
                                Spacer()
                                Image(systemName: "chevron.right")
                                    .font(.caption).foregroundStyle(.tertiary)
                            }
                        }
                    }
                    if extBots.isEmpty {
                        Text(extBotsLoaded ? "暂无外部机器人" : "加载中…")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    Button {
                        creatingExtBot = true
                    } label: {
                        Label("创建新外部机器人", systemImage: "plus")
                            .font(.subheadline)
                    }
                } label: {
                    Label("外部机器人（\(extBots.count)）",
                          systemImage: "arrow.left.arrow.right")
                        .font(.headline)
                }
            } footer: {
                Text("给外部机器人授权可联系的 Agent 会话"
                     + "（发送与委派 / 提问 / 上传文件）。")
            }

            // Created bots: only existing ones, flat, collapsible.
            Section {
                DisclosureGroup(isExpanded: $botsExpanded) {
                    ForEach(bots) { entry in
                        Button {
                            selectedBot = entry
                        } label: {
                            HStack {
                                BotAvatarCircle(
                                    seed: entry.host.id + "/" + entry.bot.id,
                                    avatar: entry.bot.avatar,
                                    fallback: entry.bot.displayName)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(entry.bot.displayName)
                                        .foregroundStyle(.primary)
                                    Text([entry.bot.agent, entry.host.displayName]
                                            .compactMap { $0 }
                                            .joined(separator: " · "))
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                Image(systemName: "chevron.right")
                                    .font(.caption).foregroundStyle(.tertiary)
                            }
                        }
                    }
                    if bots.isEmpty {
                        Text(loading ? "加载中…" : "暂无机器人")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    if creatable.count == 1, let host = creatable.first {
                        Button {
                            creatingOnHost = host
                        } label: {
                            Label("创建新机器人", systemImage: "plus")
                                .font(.subheadline)
                        }
                    } else if creatable.count > 1 {
                        Menu {
                            ForEach(creatable) { host in
                                Button(host.displayName) {
                                    creatingOnHost = host
                                }
                            }
                        } label: {
                            Label("创建新机器人", systemImage: "plus")
                                .font(.subheadline)
                        }
                    }
                } label: {
                    Label("已创建机器人（\(bots.count)）",
                          systemImage: "cpu")
                        .font(.headline)
                }
            }
        }
        .overlay {
            if effectiveHosts.isEmpty && extBots.isEmpty && !loading && error == nil {
                VStack(spacing: 8) {
                    Image(systemName: "person.2.slash")
                        .font(.largeTitle).foregroundStyle(.tertiary)
                    Text("暂无主机").foregroundStyle(.secondary)
                }
            } else if effectiveHosts.isEmpty && extBots.isEmpty && loading {
                QuoteView(label: "加载主机…")
            }
        }
        .navigationTitle("Bots")
        .refreshable { await load() }
        .task { await load() }
        .sheet(item: $creatingOnHost) { host in
            NavigationStack {
                NewBotView(api: api, host: host,
                           agents: catalogs[host.id]?.botAgents ?? [],
                           agentInfos: catalogs[host.id]?.agents ?? []) { paneId in
                    creatingOnHost = nil
                    Task { await load() }
                    if let paneId { onOpenPane(paneId) }
                }
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) {
                        Button("取消") { creatingOnHost = nil }
                    }
                }
            }
        }
        .sheet(item: $selectedBot) { selection in
            NavigationStack {
                BotDetailView(api: api, host: selection.host, bot: selection.bot,
                              onOpenPane: { paneId in
                                  selectedBot = nil
                                  onOpenPane(paneId)
                              },
                              onDeleted: {
                                  // Retire locally first so the
                                  // row (and any room roster
                                  // bound to it) cannot linger
                                  // behind a slow reload; the
                                  // reload then confirms.
                                  if var catalog = catalogs[selection.host.id] {
                                      catalog.bots.removeAll {
                                          $0.id == selection.bot.id
                                      }
                                      catalogs[selection.host.id] = catalog
                                  }
                                  loadGeneration += 1
                                  selectedBot = nil
                                  Task { await load() }
                              },
                              onAvatarChanged: { avatar in
                                  // Keep the list row in sync
                                  // without a reload; only the
                                  // exact host/bot this sheet
                                  // was opened for.
                                  guard var catalog = catalogs[selection.host.id],
                                        let idx = catalog.bots.firstIndex(
                                            where: { $0.id == selection.bot.id })
                                  else { return }
                                  catalog.bots[idx].avatar = avatar
                                  catalogs[selection.host.id] = catalog
                              })
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) {
                        Button("关闭") { selectedBot = nil }
                    }
                }
            }
        }

        .sheet(isPresented: $creatingExtBot) {
            ExtBotFormView(api: api) { made in
                creatingExtBot = false
                if let made {
                    extSecret = ExtBotSecretItems.make(api: api, made: made)
                }
                Task { await load() }
            }
        }
        .sheet(isPresented: Binding(get: { extSecret != nil },
                                     set: { if !$0 { extSecret = nil } })) {
            SecretRevealView(title: "机器人凭据", items: extSecret ?? [])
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
    }

    private func extBotSubtitle(_ bot: ExtBotRow) -> String {
        var parts = [(bot.waiting ?? 0) > 0
                     ? "\(bot.waiting ?? 0) 条待处理" : "信箱空"]
        if let email = bot.notifyEmail, !email.isEmpty {
            parts.append(email)
        }
        parts.append("Relay / 管理")
        return parts.joined(separator: " · ")
    }

    private func load() async {
        // Generation guard (Web 0.231.5 bot-deleted): a GET
        // begun before a deletion must not repopulate the
        // catalog with the deleted Bot.
        loadGeneration += 1
        let generation = loadGeneration
        loading = true
        defer { if generation == loadGeneration { loading = false } }
        // External bots load independently: a failure here
        // must not blank the per-host bot list (and the
        // settings entry, hosts: [], must not go white).
        if let response = try? await api.extBots(),
           generation == loadGeneration {
            extBots = response.bots ?? []
        }
        guard generation == loadGeneration else { return }
        extBotsLoaded = true
        // Settings passes hosts: [] — fetch them here instead
        // of rendering an empty (white) list.
        if hosts.isEmpty && loadedHosts.isEmpty {
            do {
                loadedHosts = try await api.hosts()
            } catch {
                self.error = error.localizedDescription
                return
            }
        }
        var failures: [String] = []
        for host in effectiveHosts {
            do {
                let catalog = try await api.hostAgents(host: host.id)
                guard generation == loadGeneration else { return }
                catalogs[host.id] = catalog
            } catch {
                failures.append("\(host.displayName)：\(error.localizedDescription)")
            }
        }
        error = failures.isEmpty ? nil : failures.joined(separator: "\n")
    }
}

/// Bot avatar circle: preset emoji when one is set, else the
/// display-name initial, on the hue derived from the
/// host/botId seed (same hash as the sidebar bot avatar).
private struct BotAvatarCircle: View {
    let seed: String
    let avatar: String?
    let fallback: String
    var size: CGFloat = 36

    var body: some View {
        let hue = seed.unicodeScalars.reduce(0) {
            ($0 * 31 + Int($1.value)) % 360
        }
        let isPreset = RoomLogic.avatarPresets.contains {
            $0.id == avatar
        }
        return Text(RoomLogic.avatarIcon(avatar, fallbackName: fallback))
            .font(isPreset
                  ? .system(size: size * 0.55)
                  : .subheadline.weight(.medium))
            .foregroundStyle(.white)
            .frame(width: size, height: size)
            .background(Color(hue: Double(hue) / 360,
                              saturation: 0.26, brightness: 0.78),
                        in: Circle())
    }
}

/// Shared avatar preset picker (bot detail, chatroom member
/// settings): a sheet with the 16 RoomLogic presets plus
/// 默认 (empty id = reset to the initial). onPick performs
/// the save; throwing keeps the sheet up with the error,
/// success dismisses. Present it directly in a .sheet — it
/// carries its own NavigationStack, cancel button and
/// detents.
///
///     AvatarPickerView(title: "选择头像", current: bot.avatar) { picked in
///         try await api.setBotAvatar(host: hostId, botId: botId,
///                                    avatar: picked)
///     }
struct AvatarPickerView: View {
    let title: String
    let current: String?
    var onPick: (String) async throws -> Void

    @Environment(\.dismiss) private var dismiss
    /// Id being saved ("" is the default/reset cell); nil
    /// when idle. All cells disable while a save runs.
    @State private var busyId: String?
    @State private var error: String?

    /// Unknown/empty current renders as the default initial,
    /// so 默认 carries the check in that case too.
    private var effectiveCurrent: String {
        guard let current,
              RoomLogic.avatarPresets.contains(
                where: { $0.id == current })
        else { return "" }
        return current
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 12) {
                    if let error {
                        Text(error)
                            .font(.callout)
                            .foregroundStyle(.red)
                            .frame(maxWidth: .infinity,
                                   alignment: .leading)
                    }
                    LazyVGrid(
                        columns: Array(
                            repeating: GridItem(.flexible(),
                                                spacing: 10),
                            count: 4),
                        spacing: 10) {
                        defaultCell
                        ForEach(RoomLogic.avatarPresets.indices,
                                id: \.self) { idx in
                            presetCell(RoomLogic.avatarPresets[idx])
                        }
                    }
                }
                .padding(16)
            }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") { dismiss() }
                        .disabled(busyId != nil)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
        .interactiveDismissDisabled(busyId != nil)
    }

    private var defaultCell: some View {
        cell(id: "") {
            VStack(spacing: 4) {
                Image(systemName: "person.crop.circle")
                    .font(.system(size: 30))
                    .foregroundStyle(.secondary)
                Text("默认")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .accessibilityLabel("默认头像")
    }

    private func presetCell(
        _ preset: (id: String, icon: String)
    ) -> some View {
        cell(id: preset.id) {
            Text(preset.icon)
                .font(.system(size: 32))
        }
        .accessibilityLabel("头像 \(preset.id)")
    }

    private func cell<Content: View>(
        id: String, @ViewBuilder content: () -> Content
    ) -> some View {
        let selected = effectiveCurrent == id
        return Button {
            pick(id)
        } label: {
            content()
                .frame(maxWidth: .infinity)
                .frame(height: 68)
                .background(
                    selected
                        ? Color.accentColor.opacity(0.15)
                        : Color(.secondarySystemGroupedBackground),
                    in: RoundedRectangle(cornerRadius: 12))
                .overlay {
                    RoundedRectangle(cornerRadius: 12)
                        .strokeBorder(
                            selected ? Color.accentColor
                                     : Color(.separator),
                            lineWidth: selected ? 2 : 0.5)
                }
                .overlay(alignment: .topTrailing) {
                    if busyId == id {
                        ProgressView()
                            .padding(6)
                    } else if selected {
                        Image(systemName: "checkmark.circle.fill")
                            .foregroundStyle(Color.accentColor)
                            .padding(6)
                    }
                }
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(busyId != nil)
    }

    private func pick(_ id: String) {
        guard busyId == nil else { return }
        busyId = id
        error = nil
        Task {
            do {
                try await onPick(id)
                dismiss()
            } catch {
                self.error = error.localizedDescription
                busyId = nil
            }
        }
    }
}

private struct NewBotView: View {
    let api: APIClient
    let host: Host
    let agents: [String]
    let agentInfos: [BotAgentInfo]
    var onCreated: (String?) -> Void

    @State private var botName = ""
    @State private var chatName = ""
    @State private var agent = ""
    @State private var inheritSkills = true
    @State private var inheritMcp = true
    @State private var busy = false
    @State private var error: String?

    private var agentChoices: [String] {
        if !agents.isEmpty { return agents }
        return agentInfos.map(\.name)
    }

    var body: some View {
        Form {
            Section("Bot") {
                TextField("Bot 名称", text: $botName)
                TextField("首个 Chat 名称", text: $chatName)
                if agentChoices.isEmpty {
                    TextField("Agent（如 claude / codex）", text: $agent)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                } else {
                    Picker("Agent", selection: $agent) {
                        ForEach(agentChoices, id: \.self) { name in
                            Text(name).tag(name)
                        }
                    }
                }
            }
            Section("工具继承") {
                Toggle("继承 skills", isOn: $inheritSkills)
                Toggle("继承 MCP", isOn: $inheritMcp)
            }
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            Section {
                Button(busy ? "创建中…" : "创建 Bot 并打开 Chat") {
                    Task { await create() }
                }
                .disabled(busy
                          || botName.trimmingCharacters(in: .whitespaces).isEmpty
                          || agent.isEmpty)
            }
        }
        .navigationTitle("新建 Bot · \(host.displayName)")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear {
            if agent.isEmpty { agent = agentChoices.first ?? "" }
        }
    }

    private func create() async {
        busy = true
        defer { busy = false }
        let name = chatName.trimmingCharacters(in: .whitespaces)
        do {
            let result = try await api.createBotChat(
                host: host.id,
                botName: botName.trimmingCharacters(in: .whitespaces),
                agent: agent,
                name: name.isEmpty ? botName.trimmingCharacters(in: .whitespaces) : name,
                inheritSkills: inheritSkills, inheritMcp: inheritMcp)
            onCreated(result.paneId)
        } catch {
            self.error = error.localizedDescription
        }
    }
}

private struct BotDetailView: View {
    let api: APIClient
    let host: Host
    let bot: BotInfo
    var onOpenPane: (String) -> Void
    var onDeleted: () -> Void
    var onAvatarChanged: (String?) -> Void = { _ in }

    /// BotInfo is a let snapshot; the avatar edits land here
    /// (and in the parent's catalog via onAvatarChanged).
    @State private var avatar: String?
    @State private var showAvatarPicker = false
    @State private var inheritSkills: Bool
    @State private var inheritMcp: Bool
    @State private var chatName = ""
    @State private var busy = false
    @State private var error: String?
    @State private var notice: String?
    @State private var shareURL: URL?
    @State private var sharePassword = ""
    @State private var shareWritable = true
    @State private var showDeleteConfirm = false

    init(api: APIClient, host: Host, bot: BotInfo,
         onOpenPane: @escaping (String) -> Void,
         onDeleted: @escaping () -> Void,
         onAvatarChanged: @escaping (String?) -> Void = { _ in }) {
        self.api = api
        self.host = host
        self.bot = bot
        self.onOpenPane = onOpenPane
        self.onDeleted = onDeleted
        self.onAvatarChanged = onAvatarChanged
        _avatar = State(initialValue: bot.avatar)
        _inheritSkills = State(initialValue: bot.inheritSkills ?? true)
        _inheritMcp = State(initialValue: bot.inheritMcp ?? true)
    }

    var body: some View {
        List {
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            if let notice {
                Section { Text(notice).font(.callout) }
            }
            Section("信息") {
                Button {
                    showAvatarPicker = true
                } label: {
                    HStack(spacing: 10) {
                        BotAvatarCircle(
                            seed: host.id + "/" + bot.id,
                            avatar: avatar,
                            fallback: bot.displayName)
                        VStack(alignment: .leading, spacing: 2) {
                            Text("头像").foregroundStyle(.primary)
                            Text(RoomLogic.avatarPresets.contains(
                                    where: { $0.id == avatar })
                                 ? "已选预设头像" : "默认（名称首字）")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Text("更换")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                        Image(systemName: "chevron.right")
                            .font(.caption).foregroundStyle(.tertiary)
                    }
                    .contentShape(Rectangle())
                }
                .disabled(busy)
                LabeledContent("名称", value: bot.displayName)
                if let agent = bot.agent {
                    LabeledContent("Agent", value: agent)
                }
                LabeledContent("主机", value: host.displayName)
                if let home = bot.home {
                    LabeledContent("目录") {
                        Text(home).font(.caption).lineLimit(2)
                    }
                }
            }
            Section("新 Chat") {
                TextField("Chat 名称", text: $chatName)
                Button(busy ? "创建中…" : "新建 Chat 并打开") {
                    Task { await newChat() }
                }
                .disabled(busy)
            }
            Section("文档") {
                ForEach(["soul", "user", "memory"], id: \.self) { kind in
                    NavigationLink {
                        BotDocumentView(api: api, host: host, bot: bot, kind: kind)
                    } label: {
                        Label(kind, systemImage: "doc.text")
                    }
                }
            }
            Section("工具继承") {
                Toggle("继承 skills", isOn: $inheritSkills)
                Toggle("继承 MCP", isOn: $inheritMcp)
                Button("保存工具设置") { Task { await saveTools() } }
                    .disabled(busy)
            }
            Section("分享") {
                SecureField("密码（可空）", text: $sharePassword)
                Toggle("可写", isOn: $shareWritable)
                Button(busy ? "生成中…" : "生成分享链接") {
                    Task { await makeShareLink() }
                }
                .disabled(busy)
                if let shareURL {
                    Text(shareURL.absoluteString)
                        .font(.caption).lineLimit(3)
                    HStack {
                        ShareLink(item: shareURL) {
                            Label("分享", systemImage: "square.and.arrow.up")
                        }
                        Button {
                            UIPasteboard.general.url = shareURL
                            notice = "链接已复制"
                        } label: {
                            Label("复制", systemImage: "doc.on.doc")
                        }
                    }
                }
            }
            Section {
                Button("删除 Bot", role: .destructive) {
                    showDeleteConfirm = true
                }
                .disabled(busy)
            }
        }
        .navigationTitle(bot.displayName)
        .navigationBarTitleDisplayMode(.inline)
        .sheet(isPresented: $showAvatarPicker) {
            AvatarPickerView(title: "选择头像", current: avatar) { picked in
                try await saveAvatar(picked)
            }
        }
        .confirmationDialog("删除 Bot「\(bot.displayName)」？",
                            isPresented: $showDeleteConfirm,
                            titleVisibility: .visible) {
            Button("删除", role: .destructive) { Task { await deleteBot() } }
            Button("取消", role: .cancel) {}
        } message: {
            Text("仍有 Chat 的 Bot 服务端会拒绝删除。")
        }
    }

    private func newChat() async {
        busy = true
        defer { busy = false }
        let name = chatName.trimmingCharacters(in: .whitespaces)
        do {
            let result = try await api.createBotChat(
                host: host.id, botId: bot.id,
                agent: bot.agent ?? "",
                name: name.isEmpty ? bot.displayName : name,
                inheritSkills: inheritSkills, inheritMcp: inheritMcp)
            if let paneId = result.paneId {
                onOpenPane(paneId)
            } else {
                notice = "Chat 已创建"
            }
        } catch {
            self.error = error.localizedDescription
        }
    }

    /// Avatar save for the picker: throws so the picker keeps
    /// the sheet up with the error; local state + parent
    /// catalog + notice update only on success, and only if
    /// this detail still shows the same host/bot the save
    /// was started for.
    private func saveAvatar(_ picked: String) async throws {
        let hostId = host.id
        let botId = bot.id
        try await api.setBotAvatar(host: hostId, botId: botId,
                                   avatar: picked)
        guard host.id == hostId, bot.id == botId else { return }
        avatar = picked.isEmpty ? nil : picked
        onAvatarChanged(avatar)
        notice = "头像已更新"
        error = nil
    }

    private func saveTools() async {
        busy = true
        defer { busy = false }
        do {
            try await api.setBotTools(host: host.id, ident: bot.id,
                                      inheritSkills: inheritSkills,
                                      inheritMcp: inheritMcp)
            notice = "工具设置已保存"
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func makeShareLink() async {
        busy = true
        defer { busy = false }
        do {
            shareURL = try await api.botShareLink(
                host: host.id, ident: bot.id,
                password: sharePassword, writable: shareWritable)
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func deleteBot() async {
        busy = true
        defer { busy = false }
        do {
            try await api.deleteBot(host: host.id, ident: bot.id)
            onDeleted()
        } catch {
            // 409 (still has chats) surfaces the server detail here.
            self.error = error.localizedDescription
        }
    }
}

private struct BotDocumentView: View {
    let api: APIClient
    let host: Host
    let bot: BotInfo
    let kind: String

    @State private var content = ""
    @State private var revision = ""
    @State private var loaded = false
    @State private var busy = false
    @State private var error: String?
    @State private var notice: String?

    var body: some View {
        VStack(spacing: 0) {
            if let error {
                Text(error).foregroundStyle(.red)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal).padding(.top, 8)
            }
            if let notice {
                Text(notice).font(.callout)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal).padding(.top, 8)
            }
            if loaded {
                TextEditor(text: $content)
                    .font(.body.monospaced())
                    .padding(8)
            } else {
                Spacer()
                ProgressView()
                Spacer()
            }
        }
        .navigationTitle("\(bot.displayName) · \(kind)")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button {
                    Task { await load() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .disabled(busy)
                Button(busy ? "保存中…" : "保存") {
                    Task { await save() }
                }
                .disabled(busy || !loaded)
            }
        }
        .task { await load() }
    }

    private func extBotSubtitle(_ bot: ExtBotRow) -> String {
        var parts = [(bot.waiting ?? 0) > 0
                     ? "\(bot.waiting ?? 0) 条待处理" : "信箱空"]
        if let email = bot.notifyEmail, !email.isEmpty {
            parts.append(email)
        }
        parts.append("Relay / 管理")
        return parts.joined(separator: " · ")
    }

    private func load() async {
        busy = true
        defer { busy = false }
        do {
            let doc = try await api.botDocument(host: host.id, ident: bot.id, kind: kind)
            content = doc.content
            revision = doc.revision
            loaded = true
            error = nil
            notice = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func save() async {
        busy = true
        defer { busy = false }
        do {
            let doc = try await api.saveBotDocument(
                host: host.id, ident: bot.id, kind: kind,
                content: content, revision: revision)
            revision = doc.revision
            content = doc.content
            notice = "已保存"
            error = nil
        } catch APIError.http(409, let detail) {
            self.error = "文档已被他人修改（409）\(detail.isEmpty ? "" : "：\(detail)")。请刷新后重新编辑。"
        } catch {
            self.error = error.localizedDescription
        }
    }
}
