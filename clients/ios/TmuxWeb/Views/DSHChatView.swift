import SwiftUI
import UniformTypeIdentifiers

/// Structured harness chats: dsh list (grouped by workspace)
/// + provider-parameterized chat (dsh / Muse) over SSE.
struct DSHListView: View {
    let api: APIClient
    @State private var directory = DSHDirectory()
    @State private var error: String?
    @State private var loaded = false
    @State private var newWorkspacePath = ""
    @State private var showNewWorkspace = false
    @State private var renameWorkspace: DSHWorkspace?
    @State private var renameChat: DSHSession?
    @State private var renameText = ""
    @State private var removeWorkspace: Group?
    @State private var archiveChat: DSHSession?
    @State private var stopArchiveChat: DSHSession?
    @State private var openedChat: DSHSession?
    @State private var availability: PluginAvailability = .unknown
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red)
            }
            if availability == .unavailable {
                ContentUnavailableView("dsh 插件未启用",
                                       systemImage: "puzzlepiece.extension",
                                       description: Text("服务端未启用或未加载 dsh 插件。启用后回到本页或下拉刷新即可恢复。"))
            } else if case .failed(let diagnostic) = availability {
                ContentUnavailableView("dsh 插件加载失败",
                                       systemImage: "exclamationmark.triangle",
                                       description: Text(diagnostic))
            } else if loaded && directory.sessions.isEmpty && directory.workspaces.isEmpty {
                ContentUnavailableView("没有 dsh 对话", systemImage: "bubble.left.and.bubble.right",
                                       description: Text(directory.pending
                                           ? "dsh 目录加载中，稍后下拉刷新"
                                           : "暂无会话"))
            }
            ForEach(grouped, id: \.id) { group in
                groupSection(group)
            }
        }
        .navigationTitle("dsh 对话")
        .navigationDestination(item: $openedChat) { session in
            DSHChatView(api: api, session: session)
        }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button { showNewWorkspace = true } label: {
                    Label("新建工作区", systemImage: "folder.badge.plus")
                }
                .disabled(availability != .available && availability != .unknown)
            }
        }
        .onChange(of: scenePhase) { _, phase in
            // Re-enabled while backgrounded: re-check on return.
            if phase == .active { Task { await load() } }
        }
        .alert("新建工作区", isPresented: $showNewWorkspace) {
            TextField("服务器上的文件夹路径", text: $newWorkspacePath)
            Button("创建") { createWorkspace() }
            Button("取消", role: .cancel) {}
        }
        .alert("改工作区名", isPresented: Binding(
            get: { renameWorkspace != nil },
            set: { if !$0 { renameWorkspace = nil } })) {
            TextField("新名称（最长 120 字）", text: $renameText)
            Button("取消", role: .cancel) { renameWorkspace = nil }
            Button("改名") {
                if let ws = renameWorkspace {
                    let title = renameText.trimmingCharacters(in: .whitespaces)
                    renameWorkspace = nil
                    if !title.isEmpty {
                        Task {
                            do {
                                try await api.dshRenameWorkspace(id: ws.id,
                                                                 title: title)
                                await load()
                            } catch {
                                self.error = error.localizedDescription
                            }
                        }
                    }
                }
            }
        }
        .alert("改对话名", isPresented: Binding(
            get: { renameChat != nil },
            set: { if !$0 { renameChat = nil } })) {
            TextField("新名称（最长 120 字）", text: $renameText)
            Button("取消", role: .cancel) { renameChat = nil }
            Button("改名") {
                if let chat = renameChat {
                    let title = renameText.trimmingCharacters(in: .whitespaces)
                    renameChat = nil
                    if !title.isEmpty {
                        Task {
                            do {
                                try await api.dshRenameSession(sid: chat.sid,
                                                               title: title)
                                await load()
                            } catch {
                                self.error = error.localizedDescription
                            }
                        }
                    }
                }
            }
        }
        .confirmationDialog("移除 dsh 工作区",
                            isPresented: Binding(
                                get: { removeWorkspace != nil },
                                set: { if !$0 { removeWorkspace = nil } }),
                            titleVisibility: .visible) {
            Button("移除", role: .destructive) {
                if let group = removeWorkspace {
                    removeWorkspace = nil
                    Task {
                        do {
                            try await api.dshDeleteWorkspace(id: group.id)
                            await load()
                        } catch {
                            self.error = error.localizedDescription
                        }
                    }
                }
            }
            Button("取消", role: .cancel) { removeWorkspace = nil }
        } message: {
            let count = removeWorkspace?.sessions.count ?? 0
            Text("只从列表移除：文件夹、文件和对话记录都会保留。"
                 + (count > 0 ? "其中 \(count) 个对话会回到「未指定工作区」。" : ""))
        }
        .confirmationDialog("归档 dsh 对话",
                            isPresented: Binding(
                                get: { archiveChat != nil },
                                set: { if !$0 { archiveChat = nil } }),
                            titleVisibility: .visible) {
            Button("归档", role: .destructive) {
                if let chat = archiveChat {
                    archiveChat = nil
                    archive(chat)
                }
            }
            Button("取消", role: .cancel) { archiveChat = nil }
        } message: {
            Text("对话从列表隐藏，记录保留，可在 dsh 里恢复。")
        }
        .confirmationDialog("对话还在运行",
                            isPresented: Binding(
                                get: { stopArchiveChat != nil },
                                set: { if !$0 { stopArchiveChat = nil } }),
                            titleVisibility: .visible) {
            Button("停止并归档", role: .destructive) {
                if let chat = stopArchiveChat {
                    stopArchiveChat = nil
                    archive(chat, stop: true)
                }
            }
            Button("取消", role: .cancel) { stopArchiveChat = nil }
        } message: {
            Text("这个对话有正在进行的任务。归档会先停止它。")
        }
        .refreshable { await load() }
        .task { await load() }
    }

    private func dotColor(_ session: DSHSession) -> Color {
        session.active == true ? Color.blue : Color.gray.opacity(0.5)
    }

    @ViewBuilder
    private func groupSection(_ group: Group) -> some View {
    Section {

        ForEach(group.sessions) { session in
            NavigationLink {
                DSHChatView(api: api, session: session)
            } label: {
                HStack(spacing: 6) {
                    Circle()
                        .fill(dotColor(session))
                        .frame(width: 8, height: 8)
                    if let n = session.number {
                        Text("#\(n)").font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                    }
                    Text(session.displayTitle).lineLimit(1)
                }
            }
            .contextMenu {
                if session.managed == true {
                    Button {
                        renameText = session.baseTitle
                        renameChat = session
                    } label: {
                        Label("改对话名", systemImage: "pencil")
                    }
                    Button(role: .destructive) {
                        archiveChat = session
                    } label: {
                        Label("归档", systemImage: "archivebox")
                    }
                }
            }
        }
        if group.managed, let wid = group.workspaceId, !wid.isEmpty {
            Button {
                createSession(workspaceId: wid)
            } label: {
                Label("新建对话", systemImage: "plus")
            }
        }
    } header: {
        HStack {
            Text(group.workspace)
            Spacer()
            if group.managed {
                Button {
                    renameText = group.workspace
                    renameWorkspace = DSHWorkspace(
                        id: group.id, title: group.workspace)
                } label: {
                    Image(systemName: "pencil").font(.caption2)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("改工作区名")
                Button {
                    removeWorkspace = group
                } label: {
                    Image(systemName: "trash").font(.caption2)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("移除工作区")
            }
        }
    }
    }

    private struct Group {
        var id: String
        var workspace: String
        var workspaceId: String?
        var managed: Bool
        var sessions: [DSHSession]
    }

    /// Web dshGroups: harness workspaces first in server order
    /// (listed while empty), then unmanaged chats by
    /// workspace_id / label; duplicate labels get an id suffix.
    private var grouped: [Group] {
        var order: [String] = []
        var map: [String: Group] = [:]
        var labels: [String: Int] = [:]
        for ws in directory.workspaces {
            let label = ws.title ?? ws.path ?? ws.id
            if map[ws.id] == nil { order.append(ws.id) }
            map[ws.id] = Group(id: ws.id, workspace: label,
                               workspaceId: ws.id, managed: true,
                               sessions: [])
            labels[label, default: 0] += 1
        }
        for session in directory.sessions {
            let label = session.workspace ?? "未指定工作区"
            let id = session.workspaceId ?? label
            if map[id] == nil {
                order.append(id)
                map[id] = Group(id: id, workspace: label,
                                workspaceId: session.workspaceId,
                                managed: false, sessions: [])
                labels[label, default: 0] += 1
            }
            map[id]?.sessions.append(session)
        }
        return order.compactMap { map[$0] }.map { group in
            var group = group
            if (labels[group.workspace] ?? 0) > 1 {
                group.workspace += " · " + String(group.id.prefix(6))
            }
            return group
        }
    }

    private func load() async {
        availability = await api.pluginAvailability(name: "dsh")
        do {
            var next = try await api.dshDirectory()
            // Merge the catalog endpoint: sessions the hosts
            // embedding has not caught up with still list.
            if availability == .available,
               let catalog = try? await api.dshSessions() {
                let known = Set(next.sessions.map(\.id))
                next.sessions += catalog.filter { !known.contains($0.id) }
            }
            next.sessions = next.sessions.filter {
                $0.chatProvider == .dsh
            }
            directory = next
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
        loaded = true
    }

    private func archive(_ session: DSHSession, stop: Bool = false) {
        Task {
            do {
                try await api.dshArchiveSession(sid: session.sid, stop: stop)
                await load()
            } catch {
                if case let APIError.http(code, _) = error, code == 423, !stop {
                    stopArchiveChat = session
                } else {
                    self.error = error.localizedDescription
                }
            }
        }
    }

    private func createSession(workspaceId: String) {
        Task {
            do {
                let sid = try await api.dshCreateSession(
                    workspaceId: workspaceId)
                await load()
                if let sid, !sid.isEmpty {
                    openedChat = DSHSession(id: "dsh:" + sid, title: "新对话",
                                            workspaceId: workspaceId,
                                            managed: true)
                }
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func createWorkspace() {
        let path = newWorkspacePath.trimmingCharacters(in: .whitespaces)
        guard !path.isEmpty else { return }
        Task {
            do {
                try await api.dshCreateWorkspace(path: path)
                newWorkspacePath = ""
                await load()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

/// The one structured Chat (dsh + Muse), unified 0.130.0: every
/// surface gates on ChatCapabilities computed once from the session
/// row -- never on provider/id-prefix checks scattered per feature.
/// Terminal-bound surfaces (terminal/Git/Diff/files panel without a
/// cwd, prompt cards, steer) have no cap here and never render.
struct DSHChatView: View {
    let api: APIClient
    let session: DSHSession
    private var provider: ChatProvider { session.chatProvider }
    private var isMuse: Bool { provider == .muse }
    private var caps: ChatCapabilities { session.chatCapabilities }
    private var draftKey: String { "draft-\(provider.rawValue):\(session.sid)" }
    private var translateChatKey: String { "\(provider.rawValue):\(session.sid)" }
    @State private var rows: [DSHRow] = []
    /// Delta text waiting for the next 100ms flush, keyed by
    /// prompt id; merging off-view keeps token bursts from
    /// re-rendering (and re-parsing Markdown) per token.
    @State private var pendingDelta: [String: String] = [:]
    @State private var deltaFlushTask: Task<Void, Never>?
    @State private var queuedNotice = false
    @State private var running = false
    @State private var stateLabel = ""
    @State private var offline = false
    // Perf isolation (0.130.0): the draft lives in a model only the
    // composer child observes. Held here as a plain reference (not
    // @StateObject), so a keystroke/IME composition re-renders the
    // composer alone -- never the row list, its context menus, or
    // Markdown. Parent code reads/writes it imperatively via `draft`.
    @State private var composer = ChatComposerModel()
    private var draft: String {
        get { composer.draft }
        nonmutating set { composer.draft = newValue }
    }
    @State private var error: String?
    @State private var sending = false
    @State private var scrollBox = ChatScrollBox()
    @State private var showModels = false
    @State private var showCommands = false
    @State private var showImporter = false
    @State private var attachments: [(name: String, receipt: String)] = []
    @State private var uploading = false
    @State private var previewFile: PreviewTarget?
    @State private var pluginDown = false
    @State private var streamToken = 0
    // Unified Chat state (0.130.0)
    @State private var title: String?
    @State private var showSearch = false
    @State private var showOutline = false
    @State private var showRename = false
    @State private var renameText = ""
    @State private var showArchive = false
    @State private var showQueue = false
    @State private var showFiles = false
    @State private var showTranslateOptions = false
    @State private var failedSends: [String: String] = [:]
    /// Receipts of a failed send, kept so resend replays the
    /// same attachment references (409 = expired, re-upload).
    @State private var failedReceipts: [String: [String]] = [:]
    @State private var runningSince: Date?
    @State private var scrollTarget: String?
    // Plain reference for the same reason: TranslationStore publishes
    // on poll/refresh, and that must not invalidate the whole Chat.
    @State private var translateStore: TranslationStore
    @State private var replyTranslations: [String: String] = [:]
    @State private var translatingReplies: Set<String> = []

    init(api: APIClient, session: DSHSession) {
        self.api = api
        self.session = session
        _translateStore = State(
            wrappedValue: TranslationStore(api: api))
    }
    @Environment(\.scenePhase) private var scenePhase

    private struct PreviewTarget: Identifiable {
        var seq: Int
        var file: DSHFile
        var id: String { "\(seq)/\(file.index ?? -1)" }
    }

    var body: some View {
        PerfProbe.body(provider.rawValue)
        return VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    ChatRowsView(
                        api: api, provider: provider, sid: session.sid,
                        rows: rows, failedSends: failedSends,
                        replyTranslations: replyTranslations,
                        running: running, stateLabel: stateLabel,
                        runningSince: runningSince, offline: offline,
                        queuedNotice: queuedNotice, error: error,
                        isMuse: isMuse, canTranslate: caps.translate,
                        onFileTap: { row, file in
                            previewFile = PreviewTarget(seq: row.seq,
                                                        file: file)
                        },
                        onResend: { resend(pid: $0) },
                        onCopy: { UIPasteboard.general.string = $0 },
                        onQuote: { quote($0) },
                        onEdit: { draft = $0 },
                        onTranslate: { toggleTranslation($0) })
                        .equatable()
                    .padding(.horizontal, 18)
                    .padding(.vertical, 12)
                    .background {
                        ChatScrollBridge(box: scrollBox) { _ in }
                    }
                }
                .defaultScrollAnchor(.bottom)
                // Entering a DSH chat also lands on the
                // latest message (same as pane Chat).
                .onAppear {
                    for delay in [0.0, 0.15, 0.45] {
                        DispatchQueue.main.asyncAfter(
                            deadline: .now() + delay) {
                            if !scrollBox.scrollToBottom(),
                               let last = rows.last {
                                proxy.scrollTo(last.id, anchor: .bottom)
                            }
                        }
                    }
                }
                .onChange(of: rows.count) {
                    if !scrollBox.scrollToBottom(animated: true),
                       let last = rows.last {
                        withAnimation { proxy.scrollTo(last.id, anchor: .bottom) }
                    }
                }
                // Streaming growth: follow only while already
                // near the bottom, never yank a reader back.
                .onChange(of: rows.last?.text?.count ?? 0) {
                    if (scrollBox.distanceToBottom ?? 0) < 160 {
                        scrollBox.scrollToBottom()
                    }
                }
                .onChange(of: scrollTarget) { _, target in
                    if let target {
                        withAnimation {
                            proxy.scrollTo(target, anchor: .center)
                        }
                        scrollTarget = nil
                    }
                }
            }
            // Same floating glass capsule as the pane Chat
            // composer; the plain rounded-border field read as
            // a different, older app (ui12-chat screenshot).
            if pluginDown {
                Text("\(provider.displayName) 插件未启用，消息无法发送。启用后回到本页即可恢复。")
                    .font(.caption).foregroundStyle(.orange)
                    .padding(.horizontal, 16).padding(.top, 4)
            }
            if !attachments.isEmpty || uploading {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(Array(attachments.enumerated()),
                                id: \.offset) { index, item in
                            HStack(spacing: 4) {
                                Label(item.name, systemImage: "paperclip")
                                    .font(.caption).lineLimit(1)
                                Button {
                                    attachments.remove(at: index)
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.caption)
                                }
                                .accessibilityLabel("移除附件 \(item.name)")
                            }
                            .padding(.horizontal, 8).padding(.vertical, 4)
                            .background(.quaternary, in: Capsule())
                        }
                        if uploading {
                            ProgressView().controlSize(.small)
                        }
                    }
                    .padding(.horizontal, 16)
                }
                .padding(.top, 4)
            }
            ChatComposerView(
                model: composer, caps: caps, draftKey: draftKey,
                providerName: provider.rawValue,
                hasAttachments: !attachments.isEmpty,
                sending: sending, uploading: uploading,
                pluginDown: pluginDown,
                onAttach: { showImporter = true },
                onTranslateOptions: { showTranslateOptions = true },
                onQueue: { showQueue = true },
                onSend: { send() })
        }
        .navigationTitle(title ?? session.displayTitle)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                if caps.modelLabel, !caps.modelSwitch,
                   let label = session.model?.text {
                    Text(label).font(.caption2)
                        .foregroundStyle(.secondary).lineLimit(1)
                        .accessibilityLabel("模型 \(label)")
                }
                Button { showSearch = true } label: {
                    Image(systemName: "magnifyingglass")
                }
                .accessibilityLabel("搜索对话")
                Menu {
                    Button { showOutline = true } label: {
                        Label("对话大纲", systemImage: "list.bullet")
                    }
                    if caps.queue {
                        Button { showQueue = true } label: {
                            Label("排队消息", systemImage: "tray.full")
                        }
                    }
                    // Muse 会话文件：caps.files 为真才渲染（旧
                    // daemon 不显示）；dsh 不走这条（其 fallback
                    // caps.files 为真也不能误开）。
                    if provider == .muse, caps.files {
                        Button { showFiles = true } label: {
                            Label("会话文件", systemImage: "folder")
                        }
                    }
                    if caps.translate {
                        Button { showTranslateOptions = true } label: {
                            Label("发送翻译", systemImage: "character.bubble")
                        }
                    }
                    if provider == .dsh {
                        Button { showCommands = true } label: {
                            Label("命令与技能", systemImage: "slash.circle")
                        }
                    }
                    if caps.modelSwitch {
                        Button { showModels = true } label: {
                            Label("切换模型", systemImage: "cpu")
                        }
                    }
                    if caps.rename {
                        Button {
                            renameText = title ?? session.baseTitle
                            showRename = true
                        } label: {
                            Label("改名", systemImage: "pencil")
                        }
                    }
                    if caps.archive {
                        Button(role: .destructive) {
                            showArchive = true
                        } label: {
                            Label("归档", systemImage: "archivebox")
                        }
                    }
                } label: {
                    Image(systemName: "ellipsis.circle")
                }
                .accessibilityLabel("对话操作")
            }
        }
        .sheet(isPresented: $showModels) {
            NavigationStack {
                DSHModelPickerView(api: api, sid: session.sid)
            }
        }
        .sheet(isPresented: $showCommands) {
            NavigationStack {
                DSHCommandsView(api: api, sid: session.sid) { command in
                    draft = command.hasPrefix("/") ? command + " " : "/" + command + " "
                    showCommands = false
                }
            }
        }
        .sheet(item: $previewFile) { target in
            NavigationStack {
                DSHDeliveryView(api: api, sid: session.sid,
                                seq: target.seq, file: target.file)
            }
        }
        // Sheets are lazy: search/outline index rows only on open.
        .sheet(isPresented: $showSearch) {
            ChatSearchSheet(rows: rows) { id in
                showSearch = false
                scrollTarget = id
            }
        }
        .sheet(isPresented: $showOutline) {
            ChatOutlineSheet(rows: rows) { id in
                showOutline = false
                scrollTarget = id
            }
        }
        .sheet(isPresented: $showQueue) {
            NavigationStack {
                MuseQueueView(api: api, sid: session.sid)
            }
        }
        // Lazy sheet: the file list loads only when opened.
        .sheet(isPresented: $showFiles) {
            NavigationStack {
                FilesView(client: api, museSessionId: session.sid)
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("关闭") { showFiles = false }
                        }
                    }
            }
        }
        .sheet(isPresented: $showTranslateOptions) {
            TranslateChatOptionsView(store: translateStore,
                                     chatKey: translateChatKey,
                                     onNotice: { error = $0 })
        }
        .alert("改对话名", isPresented: $showRename) {
            TextField("新名称（最长 120 字）", text: $renameText)
            Button("取消", role: .cancel) {}
            Button("保存") { rename() }
        }
        .alert("归档这个对话？", isPresented: $showArchive) {
            Button("取消", role: .cancel) {}
            Button("归档", role: .destructive) { archive() }
        } message: {
            Text("归档后它会从侧边栏消失。")
        }
        .fileImporter(isPresented: $showImporter,
                      allowedContentTypes: [.item],
                      allowsMultipleSelection: true) { result in
            if case .success(let urls) = result {
                Task { await upload(urls) }
            }
        }
        .onChange(of: scenePhase) { _, phase in
            // Plugin re-enabled while backgrounded: restart stream.
            if phase == .active && pluginDown { streamToken += 1 }
        }
        .onAppear {
            if caps.translate {
                Task { try? await translateStore.checkEnabled() }
            }
        }
        .onChange(of: running, initial: true) { PerfProbe.context(mode: provider.rawValue, activity: running ? "busy" : "idle") }
        .onDisappear { PerfProbe.context(mode: "other", activity: "-") }
        .task(id: streamToken) { await streamLoop() }
    }

    private var canSend: Bool {
        !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !attachments.isEmpty
    }

    private func quote(_ text: String) {
        let quoted = text.split(separator: "\n")
            .map { "> " + $0 }.joined(separator: "\n")
        draft = draft.isEmpty ? quoted + "\n\n"
            : draft + "\n" + quoted + "\n\n"
    }

    private func toggleTranslation(_ row: DSHRow) {
        if replyTranslations[row.id] != nil {
            replyTranslations[row.id] = nil
            return
        }
        guard let text = row.text, !text.isEmpty,
              !translatingReplies.contains(row.id) else { return }
        translatingReplies.insert(row.id)
        Task {
            do {
                replyTranslations[row.id] = try await translateStore
                    .translateReply(messageId: row.id, text: text)
            } catch {
                self.error = error.localizedDescription
            }
            translatingReplies.remove(row.id)
        }
    }

    private func rename() {
        let name = renameText.trimmingCharacters(in: .whitespaces)
        guard !name.isEmpty else { return }
        Task {
            do {
                try await api.chatRenameSession(
                    provider: provider, sid: session.sid, title: name)
                title = name
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func archive() {
        Task {
            do {
                try await api.chatArchiveSession(
                    provider: provider, sid: session.sid)
                title = "已归档"
                error = "对话已归档，返回侧边栏即可"
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func upload(_ urls: [URL]) async {
        // Fail-closed: no caps.attachments, no upload -- the
        // composer entry is already hidden in that case.
        guard caps.attachments else {
            error = "此对话不支持附件"
            return
        }
        uploading = true
        error = nil
        defer { uploading = false }
        // Muse contract: <=8 receipts per message, <=32MiB per
        // file. dsh keeps its wider 32-attachment composer cap.
        let limit = isMuse ? 8 : 32
        if urls.count > limit - attachments.count {
            error = "每条消息最多 \(limit) 个附件，多余的已忽略"
        }
        for url in urls.prefix(max(0, limit - attachments.count)) {
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            do {
                let data = try Data(contentsOf: url)
                if isMuse, data.count > 32 * 1024 * 1024 {
                    error = "\(url.lastPathComponent) 超过 32 MiB，未上传"
                    continue
                }
                let receipt = try await api.chatUpload(
                    provider: provider, sid: session.sid,
                    name: url.lastPathComponent, data: data)
                attachments.append((url.lastPathComponent, receipt))
            } catch {
                self.error = "附件上传失败：\(error.localizedDescription)"
            }
        }
    }

    /// Apply buffered deltas in one mutation: the Equatable
    /// row view then re-renders only the streaming bubble.
    private func flushDelta() {
        deltaFlushTask = nil
        guard !pendingDelta.isEmpty else { return }
        let pending = pendingDelta
        pendingDelta = [:]
        for (pid, text) in pending {
            // delta{id} is the prompt id, shared by the user row
            // and its reply: only the assistant row grows.
            if let i = rows.firstIndex(where: {
                $0.messageId == pid && $0.role == "assistant"
            }) {
                rows[i].text = (rows[i].text ?? "") + text
            } else {
                rows.append(DSHRow(messageId: pid, role: "assistant",
                                   text: text, streaming: true))
            }
        }
    }

    private func scheduleDeltaFlush() {
        guard deltaFlushTask == nil else { return }
        deltaFlushTask = Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(100))
            if !Task.isCancelled { flushDelta() }
        }
    }

    private func streamLoop() async {
        while !Task.isCancelled {
            do {
                for try await event in api.chatEvents(
                    provider: provider, sid: session.sid) {
                    switch event {
                    case .snapshot(let messages):
                        pluginDown = false
                        PerfProbe.mark(provider.rawValue + "Snap",
                                       value: messages.count)
                        deltaFlushTask?.cancel()
                        deltaFlushTask = nil
                        pendingDelta = [:]
                        var next = messages.sorted { $0.seq < $1.seq }
                        // Keep optimistic bubbles the snapshot has
                        // not echoed yet (same prompt id dedupes).
                        let echoed = Set(next.compactMap(\.messageId))
                        next += rows.filter {
                            $0.streaming && $0.role == "user"
                                && !echoed.contains($0.messageId ?? "")
                        }
                        if next != rows { rows = next }
                        if offline { offline = false }
                    case .message(let row):
                        if let pid = row.messageId {
                            pendingDelta[pid] = nil
                        }
                        if let i = rows.firstIndex(where: {
                            row.seq > 0 && $0.seq == row.seq
                        }) {
                            rows[i] = row
                        } else if let i = rows.firstIndex(where: {
                            $0.streaming && $0.messageId == row.messageId
                                && $0.role == row.role
                        }) {
                            // Final row takes its placeholder's place.
                            rows[i] = row
                        } else {
                            rows.append(row)
                        }
                        offline = false
                    case .delta(let pid, let text):
                        pendingDelta[pid, default: ""] += text
                        scheduleDeltaFlush()
                    case .state(let isRunning, let label):
                        if running != isRunning {
                            running = isRunning
                            runningSince = isRunning ? Date() : nil
                        }
                        if stateLabel != label { stateLabel = label }
                        if isMuse {
                            let away = label.contains("离线")
                                || label.contains("排队")
                            if offline != away { offline = away }
                            if !away { queuedNotice = false }
                        }
                    case .offline:
                        offline = true
                        running = false
                    }
                }
            } catch {
                if Task.isCancelled { return }
                // Plugin disabled/unloaded: degrade instead of
                // retrying forever; scenePhase return restarts.
                // Muse is not a plugin surface: just reconnect.
                if !isMuse,
                   await api.pluginAvailability(name: "dsh") != .available {
                    pluginDown = true
                    offline = false
                    running = false
                    return
                }
                offline = true
            }
            if Task.isCancelled { return }
            try? await Task.sleep(for: .seconds(5))
        }
    }

    private func send() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard canSend else { return }
        let receipts = attachments.map(\.receipt)
        draft = ""
        attachments = []
        Task {
            // 发送翻译: same TranslationStore + per-chat key shape
            // as pane Chat (muse:<sid> / dsh:<sid>).
            var content = text
            if caps.translate, translateStore.isEnabled, !text.isEmpty {
                if let translated = try? await translateStore
                    .outgoingText(text, chatKey: translateChatKey) {
                    content = translated
                }
            }
            await performSend(text: content, receipts: receipts)
        }
    }

    /// Optimistic bubble first; the server echo (same prompt id)
    /// replaces it in place. A failed send keeps the bubble with a
    /// resend affordance instead of eating the text.
    private func performSend(text: String, receipts: [String],
                             pid: String = UUID().uuidString) async {
        if !rows.contains(where: {
            $0.messageId == pid && $0.role == "user"
        }) {
            // Attachment-only send: a placeholder line until
            // the server echo replaces it with real chips.
            let shown = text.isEmpty && !receipts.isEmpty
                ? "已发送 \(receipts.count) 个附件" : text
            rows.append(DSHRow(messageId: pid, role: "user",
                               text: shown, streaming: true))
        }
        sending = true
        error = nil
        do {
            let queued = try await api.chatSend(
                provider: provider, sid: session.sid, text: text,
                id: pid, receipts: receipts)
            failedSends[pid] = nil
            failedReceipts[pid] = nil
            queuedNotice = queued
            if queued { offline = true }
        } catch {
            failedSends[pid] = text
            failedReceipts[pid] = receipts.isEmpty ? nil : receipts
            self.error = error.localizedDescription
            if !isMuse,
               await api.pluginAvailability(name: "dsh") != .available {
                pluginDown = true
            }
        }
        sending = false
    }

    private func resend(pid: String) {
        guard let text = failedSends[pid] else { return }
        let receipts = failedReceipts[pid] ?? []
        Task {
            await performSend(text: text, receipts: receipts, pid: pid)
        }
    }
}

// Equatable on `row` alone is safe: it is the only stored
// input, the view reads no @State/@Environment itself
// (descendant modifiers keep their own environment
// invalidation), and row strings are COW-shared with the
// rows array so == is a buffer check, not a text scan.
// Draft keystrokes then skip re-rendering every row
// (Markdown parse included), like Chat's MessageRow.
private struct DSHRowView: View, Equatable {
    static func == (lhs: DSHRowView, rhs: DSHRowView) -> Bool {
        lhs.provider == rhs.provider && lhs.sid == rhs.sid
            && lhs.row == rhs.row
    }

    let api: APIClient
    let provider: ChatProvider
    let sid: String
    let row: DSHRow
    var onFileTap: (DSHFile) -> Void = { _ in }

    var body: some View {
        switch row.role {
        case "user":
            HStack {
                Spacer(minLength: 56)
                VStack(alignment: .leading, spacing: 6) {
                    if let text = row.text, !text.isEmpty {
                        Text(text).font(.system(size: 15.5))
                    }
                    attachmentChips
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                // Solid fill, no material/gradient/shadow:
                // dozens of rows must stay cheap to scroll
                // and to re-render while streaming.
                .background(Color.accentColor.opacity(0.16),
                            in: RoundedRectangle(cornerRadius: 18,
                                                 style: .continuous))
            }
        case "assistant":
            // Full Markdown like pane Chat; plain Text left
            // ## / ** / [text](path) raw on screen
            // (2026-12-21 ui12-chat screenshot).
            VStack(alignment: .leading, spacing: 4) {
                if let text = row.text, !text.isEmpty {
                    MarkdownView(text: text)
                }
                attachmentChips
                fileChips
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.twSecondaryBackground,
                        in: RoundedRectangle(cornerRadius: 18,
                                             style: .continuous))
        case "delivery":
            VStack(alignment: .leading, spacing: 4) {
                Label("交付文件", systemImage: "paperclip")
                    .font(.caption.weight(.semibold))
                fileChips
            }
            .padding(10)
            .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 12))
        default:
            // activity / audit: one-line system note
            HStack(spacing: 4) {
                if row.failed == true {
                    Image(systemName: "exclamationmark.triangle")
                        .foregroundStyle(.red).font(.caption)
                }
                Text(row.text ?? "")
                    .font(.caption)
                    .foregroundStyle(row.failed == true ? Color.red : Color.secondary)
            }
            .frame(maxWidth: .infinity, alignment: .center)
        }
    }

    /// History attachments (user + assistant): image thumbnail
    /// chips / file chips, bytes fetched lazily per chip --
    /// the row list itself does no network or decode work.
    @ViewBuilder
    private var attachmentChips: some View {
        if let attachments = row.attachments, !attachments.isEmpty {
            ForEach(attachments) { attachment in
                ChatAttachmentChip(api: api, provider: provider,
                                   sid: sid, attachment: attachment)
            }
        }
    }

    @ViewBuilder
    private var fileChips: some View {
        if let files = row.files, !files.isEmpty {
            ForEach(Array(files.enumerated()), id: \.offset) { _, file in
                Button { onFileTap(file) } label: {
                    Label(file.name ?? "文件", systemImage: "doc")
                        .font(.caption)
                        .padding(.horizontal, 8).padding(.vertical, 4)
                        .background(.quaternary, in: Capsule())
                }
                .buttonStyle(.plain)
            }
        }
    }
}

/// One history attachment chip, mirroring pane Chat's
/// AttachmentChip: authenticated bytes via the API client
/// (cookie/Bearer plumbing), downsampled thumbnail cached by
/// provider:sid:aid, tap an image to view full-screen, tap a
/// file to download it into the share sheet.
private struct ChatAttachmentChip: View {
    let api: APIClient
    let provider: ChatProvider
    let sid: String
    let attachment: ChatAttachment
    @State private var thumb: UIImage?
    @State private var fullImage: UIImage?
    @State private var shareItem: ShareItem?
    @State private var showFull = false
    @State private var loading = false
    @State private var error: String?

    private struct ShareItem: Identifiable {
        let url: URL
        var id: String { url.path }
    }

    private var cacheKey: String {
        "chat-attachment:\(provider.rawValue):\(sid):\(attachment.id)"
    }

    var body: some View {
        Button {
            Task { await open() }
        } label: {
            HStack(spacing: 6) {
                if let thumb {
                    Image(uiImage: thumb)
                        .resizable()
                        .scaledToFill()
                        .frame(width: 44, height: 44)
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                } else if loading {
                    ProgressView().frame(width: 44, height: 44)
                } else {
                    Image(systemName: attachment.isImage
                          ? "photo" : "doc")
                        .foregroundStyle(.secondary)
                        .frame(width: 44, height: 44)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(attachment.displayName)
                        .font(.caption).lineLimit(1)
                    if let size = attachment.size {
                        Text(SharedFormat.byteCount.string(
                            fromByteCount: size))
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(.quaternary,
                        in: RoundedRectangle(cornerRadius: 8))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(attachment.isImage
            ? "图片 \(attachment.displayName)，点击放大"
            : "附件 \(attachment.displayName)，点击下载")
        .task {
            guard attachment.isImage, thumb == nil else { return }
            if let cached = ImageDecode.cached(key: cacheKey) {
                thumb = cached
                return
            }
            guard let data = try? await api.chatAttachmentData(
                provider: provider, sid: sid,
                attachmentId: attachment.id),
                  let image = ImageDecode.downsampled(
                    data, maxPixel: 320) else { return }
            ImageDecode.store(image, key: cacheKey)
            thumb = image
        }
        .fullScreenCover(isPresented: $showFull) {
            if let fullImage {
                FullScreenImageView(image: fullImage,
                                    title: attachment.displayName)
            }
        }
        .sheet(item: $shareItem) { item in
            VStack(spacing: 16) {
                Text(item.url.lastPathComponent).font(.headline)
                ShareLink(item: item.url) {
                    Label("分享 / 保存文件",
                          systemImage: "square.and.arrow.up")
                }
            }
            .padding()
            .presentationDetents([.large])
        }
        .alert("无法打开", isPresented: Binding(
            get: { error != nil },
            set: { if !$0 { error = nil } })) {
            Button("好") { error = nil }
        } message: {
            Text(error ?? "")
        }
    }

    private func open() async {
        loading = true
        defer { loading = false }
        do {
            if attachment.isImage {
                if fullImage == nil {
                    let data = try await api.chatAttachmentData(
                        provider: provider, sid: sid,
                        attachmentId: attachment.id)
                    guard let image = ImageDecode.downsampled(data)
                    else {
                        error = "图片无法解码：\(attachment.displayName)"
                        return
                    }
                    fullImage = image
                }
                showFull = true
            } else {
                let data = try await api.chatAttachmentData(
                    provider: provider, sid: sid,
                    attachmentId: attachment.id)
                let dir = FileManager.default.temporaryDirectory
                    .appendingPathComponent("tmuxweb-downloads",
                                            isDirectory: true)
                try FileManager.default.createDirectory(
                    at: dir, withIntermediateDirectories: true)
                // Attachment names are server/peer supplied:
                // keep only the last component inside the dir.
                let name = (attachment.displayName as NSString)
                    .lastPathComponent
                let url = dir.appendingPathComponent(
                    name.isEmpty ? "file" : name)
                try data.write(to: url)
                shareItem = ShareItem(url: url)
            }
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// DSH model picker: GET .../models, POST .../model.
/// Applies from the chat's next step (web parity).
private struct DSHModelPickerView: View {
    let api: APIClient
    let sid: String
    @Environment(\.dismiss) private var dismiss
    @State private var catalog: ModelCatalog?
    @State private var error: String?
    @State private var switching: String?

    var body: some View {
        List {
            if let catalog {
                Section {
                    LabeledContent("当前模型",
                                   value: catalog.current ?? "-")
                    if let provider = catalog.currentProvider {
                        LabeledContent("Provider", value: provider)
                    }
                }
                ForEach(catalog.groups) { group in
                    Section(group.provider) {
                        ForEach(group.models, id: \.self) { model in
                            Button {
                                Task { await choose(provider: group.provider,
                                                    model: model) }
                            } label: {
                                HStack {
                                    Text(model).foregroundStyle(.primary)
                                    Spacer()
                                    if switching == model {
                                        ProgressView().controlSize(.small)
                                    } else if catalog.isCurrent(
                                        model: model,
                                        groupProvider: group.provider) {
                                        Image(systemName: "checkmark")
                                            .foregroundStyle(.blue)
                                    }
                                }
                            }
                            .disabled(switching != nil)
                        }
                    }
                }
                if catalog.groups.isEmpty {
                    Section { Text("没有可切换的模型目录")
                        .foregroundStyle(.secondary) }
                }
            } else if let error {
                Section { Text(error).foregroundStyle(.red) }
            } else {
                Section { ProgressView("加载模型…") }
            }
            if let error, catalog != nil {
                Section { Text(error).foregroundStyle(.red) }
            }
        }
        .navigationTitle("切换模型")
        .navigationBarTitleDisplayMode(.inline)
        .task { await load() }
    }

    private func load() async {
        do {
            catalog = try await api.dshModels(sid: sid)
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func choose(provider: String, model: String) async {
        switching = model
        defer { switching = nil }
        do {
            catalog = try await api.dshChooseModel(
                sid: sid, provider: provider, model: model)
            error = nil
            dismiss()
        } catch {
            self.error = "切换模型失败：\(error.localizedDescription)"
        }
    }
}

/// DSH slash commands + skills: GET .../commands. Tapping one
/// seeds the composer (web completes inline; same end state).
private struct DSHCommandsView: View {
    let api: APIClient
    let sid: String
    var onPick: (String) -> Void
    @State private var skills: PaneSkills?
    @State private var error: String?

    var body: some View {
        List {
            if let skills {
                if !skills.commands.isEmpty {
                    Section("命令") {
                        ForEach(skills.commands, id: \.self) { command in
                            Button(command) { onPick(command) }
                                .foregroundStyle(.primary)
                        }
                    }
                }
                if !skills.skills.isEmpty {
                    Section("技能") {
                        ForEach(skills.skills, id: \.self) { skill in
                            Button(skill) { onPick(skill) }
                                .foregroundStyle(.primary)
                        }
                    }
                }
                if skills.commands.isEmpty && skills.skills.isEmpty {
                    Section { Text("暂无命令或技能")
                        .foregroundStyle(.secondary) }
                }
            } else if let error {
                Section { Text(error).foregroundStyle(.red) }
            } else {
                Section { ProgressView("加载中…") }
            }
        }
        .navigationTitle("命令与技能")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            do {
                skills = try await api.dshCommands(sid: sid)
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

/// Delivery file preview/download: GET .../deliveries/{seq}/{index}
/// (+ ?download=true for the raw bytes via share sheet).
private struct DSHDeliveryView: View {
    let api: APIClient
    let sid: String
    let seq: Int
    let file: DSHFile
    @State private var preview: DSHDeliveryPreview?
    @State private var error: String?
    @State private var shareURL: URL?
    @State private var downloading = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if let description = file.description,
                   !description.isEmpty {
                    Text(description).font(.caption)
                        .foregroundStyle(.secondary)
                }
                if let preview {
                    if let size = preview.size {
                        Text(ByteCountFormatter.string(
                            fromByteCount: size, countStyle: .file))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    switch preview.kind {
                    case "text":
                        if preview.truncated == true {
                            Text("仅预览前 128 KiB").font(.caption)
                                .foregroundStyle(.orange)
                        }
                        Text(preview.text ?? "")
                            .font(.system(.callout, design: .monospaced))
                            .textSelection(.enabled)
                    case "media":
                        if let data = preview.data,
                           let bytes = Data(base64Encoded: data),
                           let image = UIImage(data: bytes) {
                            Image(uiImage: image)
                                .resizable().scaledToFit()
                        } else {
                            Text("此格式可下载后查看。")
                                .foregroundStyle(.secondary)
                        }
                    case "large":
                        Text("文件超过 2 MiB，可下载查看。")
                            .foregroundStyle(.secondary)
                    default:
                        Text("此格式可下载后查看。")
                            .foregroundStyle(.secondary)
                    }
                } else if let error {
                    Text(error).foregroundStyle(.red)
                } else {
                    ProgressView("加载预览…")
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(16)
        }
        .navigationTitle(file.name ?? "交付文件")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                if let shareURL {
                    ShareLink(item: shareURL) {
                        Image(systemName: "square.and.arrow.down")
                    }
                    .accessibilityLabel("下载/分享")
                } else {
                    Button { Task { await download() } } label: {
                        if downloading {
                            ProgressView().controlSize(.small)
                        } else {
                            Image(systemName: "arrow.down.circle")
                        }
                    }
                    .disabled(downloading)
                    .accessibilityLabel("下载")
                }
            }
        }
        .task { await load() }
    }

    private func load() async {
        do {
            preview = try await api.dshDeliveryPreview(
                sid: sid, seq: seq, index: file.index ?? 0)
        } catch {
            self.error = "预览失败：\(error.localizedDescription)"
        }
    }

    private func download() async {
        downloading = true
        defer { downloading = false }
        do {
            let data = try await api.dshDeliveryDownload(
                sid: sid, seq: seq, index: file.index ?? 0)
            let dir = FileManager.default.temporaryDirectory
                .appendingPathComponent("tmuxweb-downloads",
                                        isDirectory: true)
            try FileManager.default.createDirectory(
                at: dir, withIntermediateDirectories: true)
            let url = dir.appendingPathComponent(file.name ?? "file")
            try data.write(to: url)
            shareURL = url
        } catch {
            self.error = "下载失败：\(error.localizedDescription)"
        }
    }
}

/// In-chat search: the index is built when the sheet opens, never
/// per keystroke in the composer and never while scrolling.
private struct ChatSearchSheet: View {
    let rows: [DSHRow]
    var onPick: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    @State private var index: [(id: String, role: String, text: String)] = []

    var body: some View {
        NavigationStack {
            List {
                ForEach(results, id: \.id) { hit in
                    Button { onPick(hit.id) } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(hit.role == "user" ? "我" : "助手")
                                .font(.caption).foregroundStyle(.secondary)
                            Text(hit.text).lineLimit(3)
                                .foregroundStyle(.primary)
                        }
                    }
                }
                if results.isEmpty {
                    Text(query.isEmpty ? "输入关键词搜索本对话"
                         : "没有匹配的消息")
                        .foregroundStyle(.secondary)
                }
            }
            .searchable(text: $query, prompt: "搜索消息")
            .navigationTitle("搜索对话")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                }
            }
            .onAppear {
                index = rows.compactMap { row in
                    guard let text = row.text, !text.isEmpty,
                          row.role == "user" || row.role == "assistant"
                    else { return nil }
                    return (row.id, row.role ?? "", text)
                }
            }
        }
    }

    private var results: [(id: String, role: String, text: String)] {
        let needle = query.trimmingCharacters(in: .whitespaces)
        guard !needle.isEmpty else { return [] }
        return index.filter {
            $0.text.localizedCaseInsensitiveContains(needle)
        }
    }
}

/// Outline: user turns as the table of contents, built on open.
private struct ChatOutlineSheet: View {
    let rows: [DSHRow]
    var onPick: (String) -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                ForEach(entries, id: \.id) { entry in
                    Button { onPick(entry.id) } label: {
                        Text(entry.text).lineLimit(2)
                            .foregroundStyle(.primary)
                    }
                }
                if entries.isEmpty {
                    Text("还没有消息").foregroundStyle(.secondary)
                }
            }
            .navigationTitle("对话大纲")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                }
            }
        }
    }

    private var entries: [(id: String, text: String)] {
        rows.compactMap { row in
            guard row.role == "user", let text = row.text,
                  !text.isEmpty else { return nil }
            return (row.id, text)
        }
    }
}

/// Queue (cap queue): pending prompts with cancel. Loaded on open;
/// no polling -- reopening refreshes, SSE settles the chat itself.
private struct MuseQueueView: View {
    let api: APIClient
    let sid: String
    @Environment(\.dismiss) private var dismiss
    @State private var items: [MuseQueueItem]?
    @State private var error: String?
    @State private var cancelling: Set<String> = []

    var body: some View {
        List {
            if let items {
                ForEach(items) { item in
                    HStack(alignment: .top, spacing: 8) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.text ?? "").lineLimit(3)
                            Text(item.status == "running"
                                 ? "运行中" : "排队中")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button(role: .destructive) {
                            cancel(item)
                        } label: {
                            if cancelling.contains(item.id) {
                                ProgressView().controlSize(.small)
                            } else {
                                Text("取消")
                            }
                        }
                        .disabled(cancelling.contains(item.id))
                    }
                }
                if items.isEmpty {
                    Text("没有排队或运行中的消息")
                        .foregroundStyle(.secondary)
                }
            } else if let error {
                Text(error).foregroundStyle(.red)
            } else {
                ProgressView("加载中…")
            }
        }
        .navigationTitle("排队消息")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button("完成") { dismiss() }
            }
        }
        .task { await load() }
    }

    private func load() async {
        do {
            items = try await api.museQueue(sid: sid)
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func cancel(_ item: MuseQueueItem) {
        cancelling.insert(item.id)
        Task {
            do {
                try await api.museCancelQueue(sid: sid, pid: item.id)
                items?.removeAll { $0.id == item.id }
            } catch {
                self.error = error.localizedDescription
            }
            cancelling.remove(item.id)
        }
    }
}

/// Draft state isolated from the Chat body (perf, 0.130.0): only
/// ChatComposerView observes this, so typing/IME composition never
/// re-evaluates the row list. Quantify on device with PerfProbe:
/// body counters "muse"/"dsh" (parent) vs "composer" vs "rows" --
/// per keystroke only "composer" should advance.
final class ChatComposerModel: ObservableObject {
    @Published var draft = ""
}

private struct ChatComposerView: View {
    @ObservedObject var model: ChatComposerModel
    let caps: ChatCapabilities
    let draftKey: String
    let providerName: String
    let hasAttachments: Bool
    let sending: Bool
    let uploading: Bool
    let pluginDown: Bool
    var onAttach: () -> Void
    var onTranslateOptions: () -> Void
    var onQueue: () -> Void
    var onSend: () -> Void
    @State private var saveTask: Task<Void, Never>?
    @State private var restored = false

    private var canSend: Bool {
        !model.draft.trimmingCharacters(in: .whitespacesAndNewlines)
            .isEmpty || hasAttachments
    }

    var body: some View {
        PerfProbe.body("composer")
        return HStack(alignment: .bottom, spacing: 8) {
            // Unified + menu: only cap-backed entries render.
            Menu {
                if caps.attachments {
                    Button { onAttach() } label: {
                        Label("添加附件", systemImage: "paperclip")
                    }
                }
                if caps.translate {
                    Button { onTranslateOptions() } label: {
                        Label("发送翻译", systemImage: "character.bubble")
                    }
                }
                Menu {
                    ForEach(["继续", "请详细说明", "请给出结论",
                             "换个角度再想想"], id: \.self) { phrase in
                        Button(phrase) {
                            model.draft = model.draft.isEmpty
                                ? phrase : model.draft + phrase
                        }
                    }
                } label: {
                    Label("快捷语", systemImage: "text.bubble")
                }
                if caps.queue {
                    Button { onQueue() } label: {
                        Label("排队消息", systemImage: "tray.full")
                    }
                }
            } label: {
                Image(systemName: "plus")
                    .font(.system(size: 16, weight: .semibold))
                    .frame(width: 30, height: 30)
            }
            .disabled(uploading || pluginDown)
            .accessibilityLabel("更多操作")
            TextField("发送消息", text: $model.draft, axis: .vertical)
                .lineLimit(1...5)
                .textFieldStyle(.plain)
                .padding(.vertical, 5)
            Button {
                onSend()
            } label: {
                Image(systemName: "arrow.up")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(.white)
                    .frame(width: 30, height: 30)
                    .background(
                        canSend ? Color.accentColor
                            : Color.secondary.opacity(0.4),
                        in: Circle())
            }
            .disabled(sending || uploading || !canSend)
            .accessibilityLabel("发送")
        }
        .padding(.leading, 16)
        .padding(.trailing, 6)
        .padding(.vertical, 6)
        .background(Color.twSecondaryBackground.opacity(0.96),
                    in: RoundedRectangle(cornerRadius: 24,
                                         style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 24, style: .continuous)
                .strokeBorder(Color.secondary.opacity(0.15),
                              lineWidth: 0.5)
        }
        .shadow(color: .black.opacity(0.08), radius: 8, y: 2)
        .padding(.horizontal, 12)
        .padding(.top, 4)
        .padding(.bottom, 8)
        .onAppear {
            if !restored {
                restored = true
                if model.draft.isEmpty {
                    model.draft = UserDefaults.standard.string(
                        forKey: draftKey) ?? ""
                }
            }
        }
        .onChange(of: model.draft) {
            PerfProbe.input(providerName + "Draft")
            // 300ms-debounced persistence; typing never touches
            // disk synchronously.
            saveTask?.cancel()
            let value = model.draft
            let key = draftKey
            saveTask = Task { @MainActor in
                try? await Task.sleep(for: .milliseconds(300))
                if Task.isCancelled { return }
                if value.isEmpty {
                    UserDefaults.standard.removeObject(forKey: key)
                } else {
                    UserDefaults.standard.set(value, forKey: key)
                }
            }
        }
    }
}

/// Row list as an Equatable child: parent body re-evaluations that
/// change none of these inputs (toolbar state, sheets, composer)
/// skip the whole list -- no per-row view construction, context
/// menus, or Markdown. Callbacks are excluded from ==.
private struct ChatRowsView: View, Equatable {
    static func == (lhs: ChatRowsView, rhs: ChatRowsView) -> Bool {
        lhs.provider == rhs.provider
            && lhs.sid == rhs.sid
            && lhs.rows == rhs.rows
            && lhs.failedSends == rhs.failedSends
            && lhs.replyTranslations == rhs.replyTranslations
            && lhs.running == rhs.running
            && lhs.stateLabel == rhs.stateLabel
            && lhs.runningSince == rhs.runningSince
            && lhs.offline == rhs.offline
            && lhs.queuedNotice == rhs.queuedNotice
            && lhs.error == rhs.error
            && lhs.isMuse == rhs.isMuse
            && lhs.canTranslate == rhs.canTranslate
    }

    let api: APIClient
    let provider: ChatProvider
    let sid: String
    let rows: [DSHRow]
    let failedSends: [String: String]
    let replyTranslations: [String: String]
    let running: Bool
    let stateLabel: String
    let runningSince: Date?
    let offline: Bool
    let queuedNotice: Bool
    let error: String?
    let isMuse: Bool
    let canTranslate: Bool
    var onFileTap: (DSHRow, DSHFile) -> Void
    var onResend: (String) -> Void
    var onCopy: (String) -> Void
    var onQuote: (String) -> Void
    var onEdit: (String) -> Void
    var onTranslate: (DSHRow) -> Void

    var body: some View {
        PerfProbe.body("rows")
        return LazyVStack(alignment: .leading, spacing: 16) {
            ForEach(rows) { row in
                VStack(alignment: .leading, spacing: 4) {
                    DSHRowView(api: api, provider: provider,
                               sid: sid, row: row) { file in
                        onFileTap(row, file)
                    }.equatable()
                    if let pid = row.messageId,
                       failedSends[pid] != nil {
                        Button("发送失败，点击重发") {
                            onResend(pid)
                        }
                        .font(.caption).foregroundStyle(.red)
                    }
                    if let translated = replyTranslations[row.id] {
                        Text(translated)
                            .font(.system(size: 14))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 14)
                    }
                }
                .id(row.id)
                .contextMenu { rowMenu(row) }
            }
            if running {
                statusCapsule
            }
            if offline {
                Text(isMuse
                     ? "Muse 离线，消息将排队，恢复后自动发送"
                     : "连接已断开，正在重连…")
                    .font(.caption).foregroundStyle(.orange)
            }
            if queuedNotice && !offline {
                Text("已排队，Muse 上线后自动发送")
                    .font(.caption).foregroundStyle(.orange)
            }
            if let error {
                Text(error).font(.caption).foregroundStyle(.red)
            }
        }
    }

    /// Single activity source: the SSE state frame. Elapsed ticks
    /// only while running (TimelineView pauses otherwise).
    private var statusCapsule: some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            HStack(spacing: 6) {
                ProgressView().controlSize(.small)
                Text(stateLabel.isEmpty ? "运行中…" : stateLabel)
                    .font(.caption).foregroundStyle(.secondary)
                    .lineLimit(1)
                if let runningSince {
                    Text(elapsedText(since: runningSince,
                                     now: context.date))
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 10).padding(.vertical, 5)
            .background(.quaternary.opacity(0.6), in: Capsule())
        }
    }

    private func elapsedText(since: Date, now: Date) -> String {
        let seconds = max(0, Int(now.timeIntervalSince(since)))
        return seconds < 60 ? "\(seconds)s"
            : "\(seconds / 60)m\(seconds % 60)s"
    }

    @ViewBuilder
    private func rowMenu(_ row: DSHRow) -> some View {
        if let text = row.text, !text.isEmpty {
            Button { onCopy(text) } label: {
                Label("复制", systemImage: "doc.on.doc")
            }
            Button { onQuote(text) } label: {
                Label("引用", systemImage: "quote.bubble")
            }
            if row.role == "user" {
                Button { onEdit(text) } label: {
                    Label("编辑重发", systemImage: "pencil")
                }
            }
            if canTranslate, row.role == "assistant" {
                Button { onTranslate(row) } label: {
                    Label(replyTranslations[row.id] == nil
                          ? "翻译" : "隐藏译文",
                          systemImage: "character.bubble")
                }
            }
        }
    }
}
