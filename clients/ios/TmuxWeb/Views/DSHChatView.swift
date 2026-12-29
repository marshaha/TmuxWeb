import SwiftUI
import PhotosUI
import UniformTypeIdentifiers
import UIKit

/// Structured harness chats: dsh list (grouped by workspace)
/// + provider-parameterized chat (dsh / Muse / WorkBuddy)
/// over SSE. The dsh list itself stays dsh-only.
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

    @ViewBuilder
    private func groupSection(_ group: Group) -> some View {
    Section {

        ForEach(group.sessions) { session in
            NavigationLink {
                DSHChatView(api: api, session: session)
            } label: {
                ChatSidebarRow(
                    kind: session.active == true ? .busy : .idle,
                    statusLabel: session.active == true
                        ? "运行中" : "空闲",
                    title: session.displayTitle,
                    meta: [session.number.map { "#\($0)" },
                           session.active == true ? "运行中" : nil]
                        .compactMap { $0 }
                        .joined(separator: " · "),
                    museLogo: session.chatProvider == .muse,
                    dshLogo: session.chatProvider == .dsh)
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

/// The one structured Chat (dsh + Muse + WorkBuddy),
/// unified 0.130.0: every
/// surface gates on ChatCapabilities computed once from the session
/// row -- never on provider/id-prefix checks scattered per feature.
/// Terminal-bound surfaces (terminal/Git/Diff/files panel without a
/// cwd, prompt cards, steer) have no cap here and never render.
/// Chrome is the shared ChatSharedUI set pane Chat renders
/// (ChatTopBar / ComposerShell / ChatMessageFooter /
/// ChatPlusSheet), so the two Chats cannot drift apart again.
struct DSHChatView: View {
    let api: APIClient
    let session: DSHSession
    /// On the spliced sidebar canvas (same slot as pane
    /// Chat): no back chevron — sliding right is the way
    /// back, exactly like a hermes pane. Pushed/presented
    /// forms keep the chevron + dismiss.
    var canvasEmbedded = false
    private var provider: ChatProvider { session.chatProvider }
    private var isMuse: Bool { provider == .muse }
    private var caps: ChatCapabilities { session.chatCapabilities }
    private var draftKey: String { "draft-\(provider.rawValue):\(session.sid)" }
    private var translateChatKey: String { "\(provider.rawValue):\(session.sid)" }
    /// Compact width = immersive, exactly like pane Chat: no
    /// native nav bar, shared ChatTopBar instead.
    private var immersive: Bool { sizeClass == .compact }
    private var displayTitle: String { title ?? session.displayTitle }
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
    /// Widget-tap optimistic state (0.178): tokens (bubble
    /// pids) still holding the local 生成中 override, and the
    /// subset whose bubble the server user row has not echoed
    /// yet. The override bridges tap -> server running frame
    /// (history sync can lag seconds, or skip running entirely
    /// when the reply lands complete); it clears when the
    /// server reports running, a new assistant row lands, or
    /// the safety expiry fires -- never on an idle frame,
    /// which is exactly the gap it covers.
    @State private var widgetGenerating: Set<String> = []
    @State private var widgetBubbles: Set<String> = []
    @State private var widgetGeneratingSince: Date?
    @State private var widgetBaselineSeq: Int?
    private var widgetOptimisticRunning: Bool {
        !widgetGenerating.isEmpty
    }
    @State private var scrollTarget: String?
    // Plain reference for the same reason: TranslationStore publishes
    // on poll/refresh, and that must not invalidate the whole Chat.
    @State private var translateStore: TranslationStore
    @State private var replyTranslations: [String: String] = [:]
    @State private var translatingReplies: Set<String> = []
    // Caps-driven entries with no iOS surface before the
    // unification (share / handoff / interrupt) + the shared
    // + sheet's image pipeline, same as pane Chat.
    @State private var showShares = false
    @State private var showHandoff = false
    @State private var handoffPanes: [Pane] = []
    @State private var interrupting = false
    @State private var showPlusMenu = false
    @State private var showCamera = false
    @State private var showPhotoPicker = false
    @State private var showVideoPicker = false
    @State private var photoItems: [PhotosPickerItem] = []
    @State private var videoItems: [PhotosPickerItem] = []
    @State private var editItem: EditImageItem?
    @State private var pasteboardHasImage = false

    init(api: APIClient, session: DSHSession,
         canvasEmbedded: Bool = false) {
        self.api = api
        self.session = session
        self.canvasEmbedded = canvasEmbedded
        _translateStore = State(
            wrappedValue: TranslationStore(api: api))
    }
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.horizontalSizeClass) private var sizeClass
    @Environment(\.dismiss) private var dismiss

    private struct PreviewTarget: Identifiable {
        var seq: Int
        var file: DSHFile
        var id: String { "\(seq)/\(file.index ?? -1)" }
    }

    var body: some View {
        PerfProbe.body(provider.rawValue)
        return VStack(spacing: 0) {
            if immersive { immersiveTopBar }
            ScrollViewReader { proxy in
                ScrollView {
                    ChatRowsView(
                        api: api, provider: provider, sid: session.sid,
                        rows: rows, failedSends: failedSends,
                        replyTranslations: replyTranslations,
                        translatingReplies: translatingReplies,
                        error: error,
                        canTranslate: caps.translate,
                        onFileTap: { row, file in
                            previewFile = PreviewTarget(seq: row.seq,
                                                        file: file)
                        },
                        onResend: { resend(pid: $0) },
                        onQuote: { quote($0) },
                        onEdit: { editDraft($0) },
                        onTranslate: { toggleTranslation($0) },
                        onWidgetTap: { widgetTap(text: $0) },
                        onWidgetFailure: {
                            widgetTapFailed(token: $0, message: $1)
                        })
                        .equatable()
                    .padding(.horizontal, 18)
                    .padding(.vertical, 12)
                    .background {
                        ChatScrollBridge(box: scrollBox) { _ in }
                    }
                }
                .defaultScrollAnchor(.bottom)
                // Entering a structured chat also lands on the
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
            if provider == .muse {
                MuseApprovalsBar(api: api, sid: session.sid)
            }
            ChatComposerView(
                model: composer, caps: caps, draftKey: draftKey,
                providerName: provider.rawValue,
                status: composerStatus,
                hasAttachments: !attachments.isEmpty,
                sending: sending, uploading: uploading,
                pluginDown: pluginDown,
                running: running, interrupting: interrupting,
                onPlus: { showPlusMenu = true },
                onInterrupt: { interrupt() },
                onSend: { send() })
        }
        .background(Color.twSystemBackground)
        .navigationTitle(session.number.map {
            "#\($0) \(displayTitle)"
        } ?? displayTitle)
        .navigationBarTitleDisplayMode(.inline)
        .navigationBarBackButtonHidden(immersive)
        .toolbar(immersive ? .hidden : .visible, for: .navigationBar)
        .toolbar(immersive ? .hidden : .visible, for: .tabBar)
        .toolbar {
            if !immersive {
                twCompactItem(placement: .topBarTrailing) {
                    HStack(spacing: 2) {
                        if caps.modelLabel, !caps.modelSwitch,
                           let label = session.model?.text {
                            Text(label).font(.caption2)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                                .accessibilityLabel("模型 \(label)")
                        }
                        if caps.handoffSource { handoffButton }
                        if caps.share { shareButton }
                        Button { showSearch = true } label: {
                            CompactBarIcon(
                                systemName: "magnifyingglass",
                                width: 32)
                        }
                        .accessibilityLabel("搜索对话")
                        toolsMenu
                    }
                }
            }
        }
        .sheet(isPresented: $showModels) {
            NavigationStack {
                DSHModelPickerView(api: api, provider: provider,
                                   sid: session.sid)
            }
        }
        .sheet(isPresented: $showCommands) {
            NavigationStack {
                DSHCommandsView(api: api, provider: provider,
                                sid: session.sid) { command in
                    draft = command.hasPrefix("/") ? command + " " : "/" + command + " "
                    showCommands = false
                    composer.requestFocus()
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
        // Share/handoff ride the same server adaptations pane
        // Chat uses (muse:<sid> source/target, caps-gated).
        .sheet(isPresented: $showShares) {
            NavigationStack {
                SharesView(api: api, paneId: session.id)
                    .navigationTitle("分享链接")
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("关闭") { showShares = false }
                        }
                    }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showHandoff) {
            NavigationStack {
                HandoffView(api: api, sourcePane: sourcePane,
                            panes: handoffPanes)
                    .navigationTitle("交接会话")
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("关闭") { showHandoff = false }
                        }
                    }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showPlusMenu) {
            plusMenuSheet
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .photosPicker(isPresented: $showPhotoPicker,
                      selection: $photoItems, matching: .images)
        .photosPicker(isPresented: $showVideoPicker,
                      selection: $videoItems, matching: .videos)
        .sheet(isPresented: $showCamera) {
            CameraPicker(onImage: { img in
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) {
                    editItem = EditImageItem(image: img)
                }
            }, onVideo: { url in
                Task { await upload([url]) }
            })
            .ignoresSafeArea()
        }
        .sheet(item: $editItem) { item in
            ImageEditorView(source: item.image) { edited in
                addEditedImage(edited)
            }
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
        .onChange(of: photoItems) {
            let items = photoItems
            photoItems = []
            Task { await addPhotos(items) }
        }
        .onChange(of: videoItems) {
            let items = videoItems
            videoItems = []
            Task { await addVideos(items) }
        }
        .onChange(of: showPlusMenu) { _, open in
            if open {
                pasteboardHasImage = UIPasteboard.general.hasImages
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
            if caps.handoffSource {
                Task { await loadHandoffPanes() }
            }
        }
        .onChange(of: running, initial: true) { PerfProbe.context(mode: provider.rawValue, activity: running ? "busy" : "idle") }
        .onDisappear { PerfProbe.context(mode: "other", activity: "-") }
        .task(id: streamToken) { await streamLoop() }
    }

    // MARK: - Top bar (shared ChatTopBar, caps-driven)

    /// Same immersive row as pane Chat minus the Chat|终端
    /// pill: a structured chat has no terminal to switch to.
    /// The chevron replaces the hidden nav bar's back/close
    /// (push pops, cover dismisses -- dismiss does both).
    private var immersiveTopBar: some View {
        ChatTopBar(number: session.number,
                   title: displayTitle,
                   onRename: caps.rename ? {
                       renameText = title ?? session.baseTitle
                       showRename = true
                   } : nil,
                   onBack: canvasEmbedded ? nil : { dismiss() }) {
            EmptyView()
        } trailing: {
            if caps.modelLabel, !caps.modelSwitch,
               let label = session.model?.text {
                Text(label).font(.caption2)
                    .foregroundStyle(.secondary).lineLimit(1)
                    .frame(maxWidth: 96, alignment: .trailing)
                    .accessibilityLabel("模型 \(label)")
            }
            if caps.handoffSource { handoffButton }
            if caps.share { shareButton }
            Button { showSearch = true } label: {
                CompactBarIcon(systemName: "magnifyingglass",
                               width: 24, height: 30, glyph: 15)
            }
            .accessibilityLabel("搜索对话")
            toolsMenu
        }
    }

    private var handoffButton: some View {
        ChatHandoffButton { showHandoff = true }
    }

    private var shareButton: some View {
        Button { showShares = true } label: {
            CompactBarIcon(systemName: "link",
                           width: 24, height: 30, glyph: 15)
        }
        .accessibilityLabel("分享")
    }

    /// … menu: every entry gates on its cap, in both bars.
    private var toolsMenu: some View {
        Menu {
            Button { showSearch = true } label: {
                Label("在对话中搜索", systemImage: "magnifyingglass")
            }
            Button { showOutline = true } label: {
                Label("用户轮次大纲", systemImage: "list.bullet.indent")
            }
            Divider()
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
            if caps.share {
                Button { showShares = true } label: {
                    Label("分享", systemImage: "link")
                }
            }
            if caps.handoffSource {
                Button { showHandoff = true } label: {
                    Label("🤝🏻 交接到其他会话",
                          systemImage: "arrowshape.turn.up.right")
                }
            }
            if caps.translate {
                Button { showTranslateOptions = true } label: {
                    Label("发送翻译", systemImage: "character.bubble")
                }
            }
            if provider.supportsCommands {
                Button { showCommands = true } label: {
                    Label("命令与技能", systemImage: "slash.circle")
                }
            }
            if caps.modelSwitch {
                Button { showModels = true } label: {
                    Label("切换模型", systemImage: "cpu")
                }
            } else if caps.modelLabel,
                      let label = session.model?.text {
                Button {} label: {
                    Label(label, systemImage: "cpu")
                }
                .disabled(true)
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
            CompactBarIcon(systemName: "ellipsis", width: 24,
                           height: 30, glyph: 15)
        }
        .accessibilityLabel("对话操作")
    }

    /// Handoff source in pane shape: the server resolves
    /// muse:<sid> against the message store (caps.handoff_*).
    private var sourcePane: Pane {
        var pane = Pane(id: session.id)
        pane.number = session.number
        pane.title = session.baseTitle
        pane.provider = provider.rawValue
        pane.session = provider.rawValue
        pane.hostName = session.museName
        return pane
    }

    /// Handoff targets/compressors: agent panes plus Muse
    /// chats that accept handoffs (caps.handoff_target), in
    /// the same Pane shape HandoffView already filters.
    private func loadHandoffPanes() async {
        guard let hosts = try? await api.hosts(refresh: false)
        else { return }
        var panes = hosts.flatMap { $0.panes ?? [] }
        for chat in hosts.flatMap({ $0.chatSessions ?? [] })
        where chat.chatProvider == .muse
            && chat.chatCapabilities.handoffTarget {
            var pane = Pane(id: chat.id)
            pane.number = chat.number
            pane.title = chat.baseTitle
            pane.provider = "muse"
            pane.session = "muse"
            pane.hostName = chat.museName
            panes.append(pane)
        }
        handoffPanes = panes
    }

    /// Stop (cap interrupt): cancel the running prompt only,
    /// dispatched per provider (Muse queue cancel vs
    /// WorkBuddy tasks/<tid>/stop).
    private func interrupt() {
        guard caps.interrupt, !interrupting else { return }
        interrupting = true
        Task {
            do {
                try await api.chatInterrupt(provider: provider,
                                            sid: session.sid)
            } catch {
                self.error = "中断失败：\(error.localizedDescription)"
            }
            interrupting = false
        }
    }

    /// Composer capsule judgement: the SSE state frame is the
    /// single activity source, mapped onto the shared kinds.
    /// A widget tap adds a local 生成中 override until the
    /// server frame catches up; the stop button stays bound
    /// to server `running` (interrupt before the turn
    /// registers could cancel the wrong thing).
    private var composerStatus: ComposerStatus {
        if offline {
            return ComposerStatus(
                label: isMuse ? "离线 · 消息将排队"
                    : "连接已断开，重连中…",
                kind: .offline)
        }
        if running || widgetOptimisticRunning {
            var label = running
                ? (stateLabel.isEmpty ? "运行中…" : stateLabel)
                : "生成中…"
            if let model = session.model?.text {
                label += " · " + model
            }
            return ComposerStatus(
                label: label, kind: .busy,
                since: widgetGeneratingSince ?? runningSince)
        }
        if queuedNotice {
            return ComposerStatus(label: "已排队，等待上线",
                                  kind: .offline)
        }
        return ComposerStatus(label: "idle", kind: .idle)
    }

    // MARK: - Composer + sheet (shared ChatPlusSheet)

    private var plusMenuSheet: some View {
        var sections: [ChatPlusSection] = []
        if caps.attachments {
            var rows: [ChatPlusRow] = [
                ChatPlusRow(title: "相机", icon: "camera") {
                    showCamera = true
                },
                ChatPlusRow(title: "添加照片", icon: "photo") {
                    showPhotoPicker = true
                },
                ChatPlusRow(title: "添加视频", icon: "video") {
                    showVideoPicker = true
                },
                ChatPlusRow(title: "添加文件", icon: "doc") {
                    showImporter = true
                },
            ]
            if pasteboardHasImage {
                rows.append(ChatPlusRow(
                    title: "粘贴图片", icon: "doc.on.clipboard") {
                    pasteImage()
                })
            }
            sections.append(ChatPlusSection(rows: rows))
        }
        var tools: [ChatPlusRow] = []
        if caps.modelSwitch {
            tools.append(ChatPlusRow(
                title: "切换模型", icon: "cpu") {
                showModels = true
            })
        } else if caps.modelLabel,
                  let label = session.model?.text {
            tools.append(ChatPlusRow(
                title: "模型 · \(label)", icon: "cpu",
                enabled: false) {})
        }
        if caps.translate {
            tools.append(ChatPlusRow(
                title: "聊天翻译设置", icon: "character.bubble") {
                showTranslateOptions = true
            })
        }
        if provider.supportsCommands {
            tools.append(ChatPlusRow(
                title: "命令与技能", icon: "slash.circle") {
                showCommands = true
            })
        }
        if provider == .muse, caps.files {
            tools.append(ChatPlusRow(
                title: "会话文件", icon: "folder") {
                showFiles = true
            })
        }
        if caps.queue {
            tools.append(ChatPlusRow(
                title: "排队消息", icon: "tray.full") {
                showQueue = true
            })
        }
        if caps.interrupt, running {
            tools.append(ChatPlusRow(
                title: "中断当前回合", icon: "stop.circle",
                destructive: true) {
                interrupt()
            })
        }
        if !tools.isEmpty {
            sections.append(ChatPlusSection(rows: tools))
        }
        sections.append(ChatPlusSection(
            header: "快捷语",
            rows: ["继续", "请详细说明", "请给出结论",
                   "换个角度再想想"].map { phrase in
                ChatPlusRow(title: phrase, icon: "text.bubble") {
                    draft = draft.isEmpty ? phrase : draft + phrase
                    composer.requestFocus()
                }
            }))
        return ChatPlusSheet(
            title: "附件与工具",
            showRecentPhotos: caps.attachments,
            onPickImage: { img in
                editItem = EditImageItem(image: img)
            },
            sections: sections)
    }

    /// Image pipeline identical to pane Chat: first picked
    /// photo goes through the editor, extras attach directly.
    private func addPhotos(_ items: [PhotosPickerItem]) async {
        if let first = items.first,
           let data = try? await first.loadTransferable(type: Data.self),
           let img = ImageDecode.downsampled(data) {
            editItem = EditImageItem(image: img)
            for item in items.dropFirst() {
                await addPhotoDirect(item)
            }
            return
        }
        for item in items { await addPhotoDirect(item) }
    }

    private func addPhotoDirect(_ item: PhotosPickerItem) async {
        guard let data = try? await item.loadTransferable(type: Data.self)
        else { return }
        let ext = item.supportedContentTypes.first?
            .preferredFilenameExtension ?? "jpg"
        await uploadOne(name: "pasted-\(Self.photoStamp()).\(ext)",
                        data: data)
    }

    private func addVideos(_ items: [PhotosPickerItem]) async {
        for item in items {
            guard let data = try? await item.loadTransferable(type: Data.self)
            else { continue }
            let ext = item.supportedContentTypes.first?
                .preferredFilenameExtension ?? "mov"
            await uploadOne(
                name: "video-\(Self.photoStamp()).\(ext)", data: data)
        }
    }

    private func addEditedImage(_ image: UIImage) {
        guard let data = image.jpegData(compressionQuality: 0.9)
        else { return }
        Task {
            await uploadOne(
                name: "edited-\(Self.photoStamp()).jpg", data: data)
        }
    }

    private func pasteImage() {
        guard let image = UIPasteboard.general.image,
              let data = image.jpegData(compressionQuality: 0.9)
        else { return }
        Task {
            await uploadOne(
                name: "pasted-\(Self.photoStamp()).jpg", data: data)
        }
    }

    private static func photoStamp() -> String {
        SharedFormat.photoStamp.string(from: Date())
    }

    private func editDraft(_ text: String) {
        draft = text
        composer.requestFocus()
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
        composer.requestFocus()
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
        for url in urls {
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            do {
                let data = try Data(contentsOf: url)
                await uploadOne(name: url.lastPathComponent,
                                data: data)
            } catch {
                self.error = "附件读取失败：\(error.localizedDescription)"
            }
        }
    }

    /// One attachment through the shared upload path (files,
    /// photos, camera, paste all land here).
    private func uploadOne(name: String, data: Data) async {
        // Fail-closed: no caps.attachments, no upload -- the
        // composer entry is already hidden in that case.
        guard caps.attachments else {
            error = "此对话不支持附件"
            return
        }
        // Muse contract: <=8 receipts per message, <=32MiB per
        // file. dsh / WorkBuddy keep the wider 32-receipt cap
        // (WorkBuddy slices receipts at 32 server-side too).
        let limit = isMuse ? 8 : 32
        guard attachments.count < limit else {
            error = "每条消息最多 \(limit) 个附件，多余的已忽略"
            return
        }
        if isMuse, data.count > 32 * 1024 * 1024 {
            error = "\(name) 超过 32 MiB，未上传"
            return
        }
        uploading = true
        error = nil
        defer { uploading = false }
        do {
            let receipt = try await api.chatUpload(
                provider: provider, sid: session.sid,
                name: name, data: data)
            attachments.append((name, receipt))
        } catch {
            self.error = "附件上传失败：\(error.localizedDescription)"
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
                MessageDedupeLogic.sameId($0.messageId, pid)
                    && $0.role == "assistant"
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
                        // not echoed yet. Ids compare
                        // case-insensitively (client UUID is
                        // uppercase, server echo lowercase) with
                        // a timed text fallback for remote
                        // history rows; see MessageDedupeLogic.
                        let optimistic = rows.filter {
                            $0.streaming && $0.role == "user"
                        }
                        // WorkBuddy snapshot rows carry no id
                        // and no timestamp, so neither unEchoed
                        // signal can fire; judge its echoes by
                        // user-text counts instead, or the
                        // optimistic bubble duplicates forever.
                        let keep = provider == .workbuddy
                            ? MessageDedupeLogic.unEchoedByCount(
                                snapshotUserTexts: next
                                    .filter { $0.role == "user" }
                                    .map { $0.text ?? "" },
                                previousUserTexts: rows
                                    .filter {
                                        $0.role == "user"
                                            && !$0.streaming
                                    }
                                    .map { $0.text ?? "" },
                                optimisticTexts: optimistic
                                    .map { $0.text ?? "" })
                            : MessageDedupeLogic.unEchoed(
                                snapshot: next.map {
                                    ($0.messageId, $0.role, $0.text,
                                     Double($0.timestampRaw ?? ""))
                                },
                                optimistic: optimistic.map {
                                    ($0.messageId, $0.text,
                                     Double($0.timestampRaw ?? ""))
                                })
                        next += zip(optimistic, keep)
                            .filter(\.1).map(\.0)
                        if next != rows { rows = next }
                        if offline { offline = false }
                        // Widget bubbles the snapshot echoed are
                        // gone from rows; drop their tokens. A
                        // new assistant row past the tap baseline
                        // is the reply: the local 生成中 override
                        // has done its job.
                        if !widgetBubbles.isEmpty {
                            widgetBubbles.formIntersection(
                                Set(rows.compactMap(\.messageId)))
                        }
                        clearWidgetGeneratingIfReplied(in: rows)
                    case .message(let row):
                        if let pid = row.messageId {
                            pendingDelta[pid] = nil
                        }
                        if let i = rows.firstIndex(where: {
                            row.seq > 0 && $0.seq == row.seq
                        }) {
                            rows[i] = row
                        } else if let i = rows.firstIndex(where: {
                            $0.streaming
                                && MessageDedupeLogic.sameId(
                                    $0.messageId, row.messageId)
                                && $0.role == row.role
                        }) {
                            // Final row takes its placeholder's place.
                            rows[i] = row
                        } else if row.role == "user",
                                  let i = widgetEchoIndex(for: row) {
                            // Widget echo: the server user row
                            // carries a fresh id, not the bubble
                            // pid, so match the pending widget
                            // bubble by text+time (same heuristic
                            // as the snapshot unEchoed fallback)
                            // and take its place instead of
                            // duplicating it.
                            if let pid = rows[i].messageId {
                                widgetBubbles.remove(pid)
                            }
                            rows[i] = row
                        } else {
                            rows.append(row)
                        }
                        if row.role == "assistant" {
                            clearWidgetGeneratingIfReplied(in: [row])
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
                        // Server owns the status now; an idle
                        // frame must not clear the widget
                        // override (that gap is its whole job).
                        if isRunning { clearWidgetGenerating() }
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
                if let plugin = provider.pluginName,
                   await api.pluginAvailability(name: plugin)
                    != .available {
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
                             pid rawPid: String
                                = UUID().uuidString) async {
        // Server echoes the prompt id lowercase; mint it
        // lowercase so the echo dedupes the optimistic bubble.
        let pid = MessageDedupeLogic.canonicalId(rawPid)
        if !rows.contains(where: {
            MessageDedupeLogic.sameId($0.messageId, pid)
                && $0.role == "user"
        }) {
            // Attachment-only send: a placeholder line until
            // the server echo replaces it with real chips.
            let shown = text.isEmpty && !receipts.isEmpty
                ? "已发送 \(receipts.count) 个附件" : text
            rows.append(DSHRow(
                messageId: pid, role: "user", text: shown,
                streaming: true,
                timestampRaw: String(Date().timeIntervalSince1970)))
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
            if let plugin = provider.pluginName,
               await api.pluginAvailability(name: plugin)
                != .available {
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

    // MARK: - Widget tap optimistic bubble + 生成中 (0.178)

    /// Same-frame user bubble + generating override; returns
    /// the bubble pid as the rollback token. The bubble is a
    /// streaming user row like performSend's, so snapshot
    /// dedupe (unEchoed) already knows how to retire it.
    private func widgetTap(text: String) -> String {
        let pid = MessageDedupeLogic.canonicalId(
            UUID().uuidString)
        if widgetGenerating.isEmpty {
            widgetGeneratingSince = Date()
            widgetBaselineSeq = rows.map(\.seq).max() ?? 0
        }
        widgetGenerating.insert(pid)
        widgetBubbles.insert(pid)
        rows.append(DSHRow(
            messageId: pid, role: "user", text: text,
            streaming: true,
            timestampRaw: String(Date().timeIntervalSince1970)))
        error = nil
        // Safety expiry: server reply sync gives up after
        // ~2min; never strand the capsule on 生成中 if the
        // reply/running frame never lands.
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(150))
            widgetGenerating.remove(pid)
            if widgetGenerating.isEmpty {
                widgetGeneratingSince = nil
                widgetBaselineSeq = nil
            }
        }
        return pid
    }

    /// Respond failed: remove the bubble and the generating
    /// override, surface the error at the tail (the widget
    /// also shows it under the re-enabled options).
    private func widgetTapFailed(token: String, message: String) {
        rows.removeAll {
            $0.streaming && $0.role == "user"
                && MessageDedupeLogic.sameId($0.messageId, token)
        }
        widgetBubbles.remove(token)
        widgetGenerating.remove(token)
        if widgetGenerating.isEmpty {
            widgetGeneratingSince = nil
            widgetBaselineSeq = nil
        }
        error = message
    }

    private func clearWidgetGenerating() {
        guard !widgetGenerating.isEmpty else { return }
        widgetGenerating = []
        widgetGeneratingSince = nil
        widgetBaselineSeq = nil
    }

    /// A new assistant row past the tap baseline is the
    /// reply landing (possibly complete, with no running
    /// frame ever published): hand the status back.
    private func clearWidgetGeneratingIfReplied(
        in candidates: [DSHRow]) {
        guard !widgetGenerating.isEmpty,
              let baseline = widgetBaselineSeq else { return }
        if candidates.contains(where: {
            $0.role == "assistant" && $0.seq > baseline
        }) {
            clearWidgetGenerating()
        }
    }

    /// Pending widget bubble this server user row echoes:
    /// exact text, stamped no earlier than the tap (2s clock
    /// slack, mirroring MessageDedupeLogic.unEchoed).
    private func widgetEchoIndex(for row: DSHRow) -> Int? {
        guard !widgetBubbles.isEmpty, let text = row.text,
              !text.isEmpty else { return nil }
        let at = Double(row.timestampRaw ?? "")
        return rows.firstIndex { bubble in
            guard bubble.streaming, bubble.role == "user",
                  let pid = bubble.messageId,
                  widgetBubbles.contains(pid),
                  bubble.text == text else { return false }
            guard let at,
                  let sentAt = Double(bubble.timestampRaw ?? "")
            else { return true }
            return at >= sentAt - 2
        }
    }
}

// Equatable on the render inputs is safe: callbacks are
// excluded (they capture only the row text / parent actions
// whose own inputs are compared here; the widget optimistic
// callbacks likewise only touch parent @State storage, which
// is shared across view copies, so a retained closure never
// acts on stale state), the view reads no
// @State/@Environment itself (descendant modifiers keep their
// own environment invalidation), and row strings are
// COW-shared with the rows array so == is a buffer check, not
// a text scan. Draft keystrokes then skip re-rendering every
// row (Markdown parse included), like Chat's MessageRow.
private struct DSHRowView: View, Equatable {
    static func == (lhs: DSHRowView, rhs: DSHRowView) -> Bool {
        lhs.provider == rhs.provider && lhs.sid == rhs.sid
            && lhs.row == rhs.row
            && lhs.translation == rhs.translation
            && lhs.translating == rhs.translating
            && lhs.canTranslate == rhs.canTranslate
    }

    let api: APIClient
    let provider: ChatProvider
    let sid: String
    let row: DSHRow
    var translation: String? = nil
    var translating = false
    var canTranslate = false
    var onFileTap: (DSHFile) -> Void = { _ in }
    var onQuote: (String) -> Void = { _ in }
    var onEdit: (String) -> Void = { _ in }
    var onTranslate: () -> Void = {}
    // Widget optimistic callbacks: excluded from == above.
    var onWidgetTap: ((String) -> String)? = nil
    var onWidgetFailure: ((String, String) -> Void)? = nil

    private var text: String {
        WidgetLogic.stripTokens(row.text ?? "")
    }
    private var timestamp: Date? {
        ChatTimestamp.parse(row.timestampRaw)
    }

    var body: some View {
        switch row.role {
        case "user":
            // Same glass bubble + footer as pane Chat's
            // MessageRow; Markdown body (selectable, quote
            // menu) instead of plain Text.
            HStack(alignment: .bottom, spacing: 0) {
                Spacer(minLength: 56)
                VStack(alignment: .trailing, spacing: 3) {
                    VStack(alignment: .leading, spacing: 6) {
                        if !text.isEmpty {
                            MarkdownView(text: text,
                                         onQuote: onQuote)
                        }
                        attachmentChips
                        remoteFileChips
                    }
                    .foregroundStyle(Color.twLabel)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 9)
                    .glassUserBubble(failed: row.failed == true)
                    footer(expand: false, isUser: true)
                }
            }
        case "assistant":
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .bottom, spacing: 0) {
                    VStack(alignment: .leading, spacing: 6) {
                        if !text.isEmpty {
                            MarkdownView(text: text,
                                         onQuote: onQuote)
                        }
                        if let translation {
                            Divider()
                            MarkdownView(text: translation,
                                         onQuote: onQuote)
                        }
                        if provider == .muse,
                           let widgets = row.widgets,
                           !widgets.isEmpty {
                            MuseWidgetsView(
                                api: api, sid: sid, widgets: widgets,
                                assistantMessageId: row.remoteId,
                                onOptimisticTap: onWidgetTap,
                                onOptimisticFailure: onWidgetFailure)
                        }
                        attachmentChips
                        remoteFileChips
                        fileChips
                    }
                    .foregroundStyle(Color.twLabel)
                    .padding(.horizontal, 13)
                    .padding(.vertical, 10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .assistantBubble(failed: row.failed == true)
                    Spacer(minLength: 28)
                }
                footer(expand: true, isUser: false)
                    .padding(.trailing, 28)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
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
                ChatTimestampLabel(date: timestamp)
            }
            .frame(maxWidth: .infinity, alignment: .center)
        }
    }

    /// Shared footer: time / 编辑 / 翻译 / 复制全部, and the
    /// only context menu on the row (never on the bubble, so
    /// partial selection keeps its long press).
    private func footer(expand: Bool, isUser: Bool) -> some View {
        ChatMessageFooter(
            timestamp: timestamp,
            expand: expand,
            isUser: isUser,
            text: text,
            onEdit: isUser ? { onEdit(text) } : nil,
            onQuote: { onQuote(text) },
            translateTitle: canTranslate && !isUser
                ? translating ? "翻译中…"
                : translation == nil ? "翻译" : "隐藏译文"
                : nil,
            onTranslate: onTranslate)
    }

    /// History attachments (user + assistant): image thumbnail
    /// chips / file chips, bytes fetched lazily per chip --
    /// the row list itself does no network or decode work.
    @ViewBuilder
    private var attachmentChips: some View {
        // WorkBuddy rows carry no history attachments and the
        // provider has no attachments endpoint to fetch from.
        if provider != .workbuddy,
           let attachments = row.attachments, !attachments.isEmpty {
            ForEach(attachments) { attachment in
                ChatAttachmentChip(api: api, provider: provider,
                                   sid: sid, attachment: attachment)
            }
        }
    }

    /// Muse generated files (sandbox links): tap previews
    /// (shared FilePreviewView) via the session files gateway,
    /// download/share from the preview toolbar or long-press.
    @ViewBuilder
    private var remoteFileChips: some View {
        if provider == .muse, let files = row.remoteFiles,
           !files.isEmpty {
            ForEach(files) { file in
                MuseRemoteFileChip(api: api, sid: sid, file: file)
            }
        }
    }

    @ViewBuilder
    private var fileChips: some View {
        // Delivery files ride the dsh deliveries endpoint only.
        if provider == .dsh,
           let files = row.files, !files.isEmpty {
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
/// provider:sid:aid. Tap opens the shared FilePreviewView
/// (image/md/html/pdf/video/text preview + download in its
/// toolbar, same as Files/RelatedFiles); long-press shares.
private struct ChatAttachmentChip: View {
    let api: APIClient
    let provider: ChatProvider
    let sid: String
    let attachment: ChatAttachment
    @State private var thumb: UIImage?
    @State private var sheetItem: SheetItem?
    @State private var loading = false
    @State private var error: String?

    // One sheet only: two .sheet modifiers on one view
    // conflict and one silently never presents.
    private enum SheetItem: Identifiable {
        case preview
        case share(URL)
        var id: String {
            switch self {
            case .preview: return "preview"
            case .share(let url): return "share:" + url.path
            }
        }
    }

    private var cacheKey: String {
        "chat-attachment:\(provider.rawValue):\(sid):\(attachment.id)"
    }

    var body: some View {
        Button {
            sheetItem = .preview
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
                    Text("点击预览")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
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
        .accessibilityLabel(
            "附件 \(attachment.displayName)，点击预览")
        .contextMenu {
            Button {
                Task { await share() }
            } label: {
                Label("分享 / 保存",
                      systemImage: "square.and.arrow.up")
            }
        }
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
        .sheet(item: $sheetItem) { item in
            switch item {
            case .preview:
                FilePreviewView(
                    client: api,
                    entry: FileEntry(name: attachment.displayName,
                                     path: attachment.displayName),
                    dataLoader: {
                        try await api.chatAttachmentData(
                            provider: provider, sid: sid,
                            attachmentId: attachment.id)
                    },
                    downloadLoader: { try await downloadURL() })
            case .share(let url):
                VStack(spacing: 16) {
                    Text(url.lastPathComponent).font(.headline)
                    ShareLink(item: url) {
                        Label("分享 / 保存文件",
                              systemImage: "square.and.arrow.up")
                    }
                }
                .padding()
                .presentationDetents([.large])
            }
        }
        .alert("无法打开", isPresented: Binding(
            get: { error != nil },
            set: { if !$0 { error = nil } })) {
            Button("好") { error = nil }
        } message: {
            Text(error ?? "")
        }
    }

    private func downloadURL() async throws -> URL {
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
        return url
    }

    private func share() async {
        loading = true
        defer { loading = false }
        do {
            sheetItem = .share(try await downloadURL())
        } catch {
            self.error = error.localizedDescription
        }
    }
}


/// One Muse generated-file chip: tap opens the shared
/// FilePreviewView on the session files gateway (image/md/
/// html/pdf/video/text preview + download in its toolbar,
/// same as Files/RelatedFiles); long-press downloads into
/// the share sheet. Images load files/raw for the thumbnail.
private struct MuseRemoteFileChip: View {
    let api: APIClient
    let sid: String
    let file: MuseRemoteFile
    @State private var thumb: UIImage?
    @State private var sheetItem: SheetItem?
    @State private var loading = false
    @State private var error: String?

    // One sheet only: two .sheet modifiers on one view
    // conflict and one silently never presents.
    private enum SheetItem: Identifiable {
        case preview
        case share(URL)
        var id: String {
            switch self {
            case .preview: return "preview"
            case .share(let url): return "share:" + url.path
            }
        }
    }

    var body: some View {
        Button { sheetItem = .preview } label: {
            HStack(spacing: 6) {
                if let thumb {
                    Image(uiImage: thumb).resizable().scaledToFill()
                        .frame(width: 44, height: 44)
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                } else if loading {
                    ProgressView().frame(width: 44, height: 44)
                } else {
                    Image(systemName: file.isImage ? "photo" : "doc")
                        .foregroundStyle(.secondary)
                        .frame(width: 44, height: 44)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(file.name).font(.caption).lineLimit(1)
                    Text("点击预览")
                        .font(.caption2).foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 8).padding(.vertical, 5)
            .background(.quaternary,
                        in: RoundedRectangle(cornerRadius: 8))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("文件 \(file.name)，点击预览")
        .contextMenu {
            Button {
                Task { await share() }
            } label: {
                Label("分享 / 保存",
                      systemImage: "square.and.arrow.up")
            }
        }
        .task {
            guard file.isImage, thumb == nil,
                  let data = try? await api.museRawFileData(
                    sid: sid, path: file.path),
                  let image = ImageDecode.downsampled(
                    data, maxPixel: 320) else { return }
            thumb = image
        }
        .sheet(item: $sheetItem) { item in
            switch item {
            case .preview:
                FilePreviewView(
                    client: api, source: .museSession(sid: sid),
                    entry: FileEntry(name: file.name, path: file.path))
            case .share(let url):
                VStack(spacing: 16) {
                    Text(url.lastPathComponent).font(.headline)
                    ShareLink(item: url) {
                        Label("分享 / 保存文件",
                              systemImage: "square.and.arrow.up")
                    }
                }
                .padding()
                .presentationDetents([.large])
            }
        }
        .alert("无法打开", isPresented: Binding(
            get: { error != nil },
            set: { if !$0 { error = nil } })) {
            Button("好") { error = nil }
        } message: {
            Text(error ?? "")
        }
    }

    private func share() async {
        loading = true
        defer { loading = false }
        do {
            let entry = FileEntry(name: file.name, path: file.path)
            sheetItem = .share(
                try await api.museDownloadFile(
                    sid: sid, entry: entry))
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// DSH model picker: GET .../models, POST .../model.
/// Applies from the chat's next step (web parity).
private struct DSHModelPickerView: View {
    let api: APIClient
    let provider: ChatProvider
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
            catalog = try await api.chatModels(provider: provider,
                                               sid: sid)
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func choose(provider: String, model: String) async {
        switching = model
        defer { switching = nil }
        do {
            catalog = try await api.chatChooseModel(
                provider: self.provider, sid: sid,
                modelProvider: provider, model: model)
            error = nil
            dismiss()
        } catch {
            self.error = "切换模型失败：\(error.localizedDescription)"
        }
    }
}

/// Slash commands + skills: GET .../commands (dsh catalog;
/// WorkBuddy answers empty). Tapping one seeds the composer
/// (web completes inline; same end state).
private struct DSHCommandsView: View {
    let api: APIClient
    let provider: ChatProvider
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
                skills = try await api.chatCommands(
                    provider: provider, sid: sid)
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
                        if ["md", "markdown"].contains(
                            ((file.name ?? "") as NSString)
                                .pathExtension.lowercased()) {
                            MarkdownView(text: preview.text ?? "")
                        } else {
                            Text(preview.text ?? "")
                                .font(.system(.callout, design: .monospaced))
                                .textSelection(.enabled)
                        }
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

/// `.searchFocused` is iOS 18+; on iOS 17 the search field
/// simply does not autofocus (tap to focus still works).
private struct SearchFocusModifier: ViewModifier {
    var focused: FocusState<Bool>.Binding
    func body(content: Content) -> some View {
        if #available(iOS 18.0, *) {
            content.searchFocused(focused)
        } else {
            content
        }
    }
}

/// In-chat search: the index is built when the sheet opens,
/// never per keystroke in the composer and never while
/// scrolling. Hits render highlighted snippets (the sidebar's
/// HighlightedSnippet) with role + time; an empty query lists
/// recent user turns, so search and outline share one entry.
private struct ChatSearchSheet: View {
    let rows: [DSHRow]
    var onPick: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    @State private var index: [Entry] = []
    @FocusState private var searchFocused: Bool

    private struct Entry {
        var id: String
        var role: String
        var text: String
        var timestamp: Date?
    }

    var body: some View {
        NavigationStack {
            List {
                if query.trimmingCharacters(
                    in: .whitespaces).isEmpty {
                    Section("最近的用户轮次") {
                        ForEach(recentTurns, id: \.id) { entry in
                            rowButton(entry, terms: [])
                        }
                        if recentTurns.isEmpty {
                            Text("还没有消息")
                                .foregroundStyle(.secondary)
                        }
                    }
                } else {
                    Section("\(results.count) 条匹配") {
                        ForEach(results, id: \.id) { entry in
                            rowButton(entry, terms: terms)
                        }
                        if results.isEmpty {
                            Text("没有匹配的消息")
                                .foregroundStyle(.secondary)
                        }
                    }
                }
            }
            .searchable(text: $query, prompt: "搜索消息")
            .modifier(SearchFocusModifier(focused: $searchFocused))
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
                          row.role == "user"
                            || row.role == "assistant"
                    else { return nil }
                    return Entry(
                        id: row.id, role: row.role ?? "",
                        text: text,
                        timestamp: ChatTimestamp.parse(
                            row.timestampRaw))
                }
                searchFocused = true
            }
        }
    }

    private func rowButton(_ entry: Entry,
                           terms: [String]) -> some View {
        Button { onPick(entry.id) } label: {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(entry.role == "user" ? "我" : "助手")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(entry.role == "user"
                                         ? Color.accentColor
                                         : Color.secondary)
                    if let timestamp = entry.timestamp {
                        Text(timestamp,
                             format: .dateTime.month().day()
                                .hour().minute())
                            .font(.caption2.monospaced())
                            .foregroundStyle(.tertiary)
                    }
                }
                if terms.isEmpty {
                    Text(entry.text).lineLimit(3)
                        .foregroundStyle(.primary)
                } else {
                    HighlightedSnippet(
                        snippet: snippet(entry.text),
                        terms: terms)
                }
            }
        }
    }

    /// Window around the first hit so the mark is visible
    /// even in a long reply (snippet is capped, not the row).
    private func snippet(_ text: String) -> String {
        guard text.count > 240,
              let range = text.range(
                of: terms.first ?? "",
                options: .caseInsensitive) else { return text }
        let start = text.index(
            range.lowerBound,
            offsetBy: -80,
            limitedBy: text.startIndex) ?? text.startIndex
        let end = text.index(
            range.upperBound,
            offsetBy: 160,
            limitedBy: text.endIndex) ?? text.endIndex
        return (start > text.startIndex ? "…" : "")
            + text[start..<end]
            + (end < text.endIndex ? "…" : "")
    }

    private var terms: [String] {
        PaneContentSearch.terms(from: query)
    }

    private var results: [Entry] {
        let terms = terms
        guard !terms.isEmpty else { return [] }
        return index.filter {
            PaneContentSearch.matches($0.text,
                                      terms: terms)
        }
    }

    private var recentTurns: [Entry] {
        Array(index.filter { $0.role == "user" }.suffix(20)
            .reversed())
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
    /// Parent actions that seed the draft （引用/编辑/快捷语/命令）
    /// bump this; the composer child owns the FocusState.
    @Published var focusTick = 0
    func requestFocus() { focusTick += 1 }
}

/// Composer row inside the shared ComposerShell: + opens the
/// shared plus sheet (caps-gated rows built by the parent),
/// field auto-focuses on entry and after send (pane Chat
/// behaviour), and the send slot becomes Stop while a turn
/// runs with an empty draft (cap interrupt only).
private struct ChatComposerView: View {
    @ObservedObject var model: ChatComposerModel
    let caps: ChatCapabilities
    let draftKey: String
    let providerName: String
    let status: ComposerStatus
    let hasAttachments: Bool
    let sending: Bool
    let uploading: Bool
    let pluginDown: Bool
    let running: Bool
    let interrupting: Bool
    var onPlus: () -> Void
    var onInterrupt: () -> Void
    var onSend: () -> Void
    @State private var saveTask: Task<Void, Never>?
    @State private var restored = false
    @FocusState private var focused: Bool
    @Environment(\.scenePhase) private var scenePhase
    @State private var focusState = FocusCoverState()
    @State private var wakeTiming = WakeTiming()
    // Same focus ownership as pane Chat (0.143): cover
    // depth is the single cover truth, applicationState
    // (not the scenePhase closure) decides whether a
    // focus/restore may land, and resume flags are
    // consumed only when focus truly fires.

    @discardableResult
    private func refocusComposer() -> Bool {
        let decision = focusState.refocusDecision(
            focused: focused,
            app: AppActivity(applicationStateRaw:
                UIApplication.shared.applicationState.rawValue))
        switch decision {
        case .alreadyFocused:
            return true
        case .blockedCovered:
            AppLog.log("keyboard", "covered-block dsh "
                       + "provider=\(providerName) "
                       + "depth=\(focusState.coverDepth)")
            return false
        case .blockedNotActive:
            AppLog.log("keyboard", "refocus-blocked dsh "
                       + "provider=\(providerName) appState="
                       + "\(UIApplication.shared.applicationState.rawValue) "
                       + "scenePhase=\(scenePhase)")
            return false
        case .blockedRestorePending:
            return false
        case .blockedKeyboardHiding:
            AppLog.log("keyboard", "refocus-blocked dsh "
                       + "provider=\(providerName) "
                       + "reason=keyboard-hiding")
            return false
        case .focus:
            focused = true
            return true
        }
    }

    private func cancelPendingRestore(reason: String) {
        guard focusState.cancelPendingRestore() else { return }
        AppLog.log("keyboard", "restore-cancelled dsh "
                   + "provider=\(providerName) "
                   + "gen=\(focusState.restoreGeneration) reason=\(reason) "
                   + "appState="
                   + "\(UIApplication.shared.applicationState.rawValue)")
    }

    private var canSend: Bool {
        !model.draft.trimmingCharacters(in: .whitespacesAndNewlines)
            .isEmpty || hasAttachments
    }

    private var showStop: Bool {
        running && caps.interrupt && !canSend
    }

    var body: some View {
        PerfProbe.body("composer")
        return ComposerShell(status: status,
                             onTap: { refocusComposer() }) {
            HStack(alignment: .bottom, spacing: 4) {
                Button { onPlus() } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 17, weight: .medium))
                        .foregroundStyle(.secondary)
                        .frame(width: 32, height: 32)
                }
                .disabled(uploading || pluginDown)
                .accessibilityLabel("附件与工具")
                TextField("发送消息", text: $model.draft,
                          axis: .vertical)
                    .lineLimit(1...5)
                    .textFieldStyle(.plain)
                    .font(.system(size: 15.5))
                    .padding(.vertical, 6)
                    .focused($focused)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                    .onKeyPress(keys: [.return], phases: .down) {
                        press in
                        if press.modifiers.contains(.command) {
                            onSend()
                            return .handled
                        }
                        return .ignored
                    }
                if showStop {
                    // Busy + empty composer: Stop, like pane Chat.
                    Button { onInterrupt() } label: {
                        if interrupting {
                            ProgressView().controlSize(.small)
                                .frame(width: 32, height: 32)
                        } else {
                            Image(systemName: "stop.fill")
                                .font(.system(size: 12,
                                              weight: .bold))
                                .foregroundStyle(.white)
                                .frame(width: 32, height: 32)
                                .background(Color.red, in: Circle())
                        }
                    }
                    .disabled(interrupting)
                    .accessibilityLabel("停止当前回合")
                } else {
                    Button {
                        onSend()
                        refocusComposer()
                    } label: {
                        if sending {
                            ProgressView().controlSize(.small)
                                .frame(width: 32, height: 32)
                        } else {
                            Image(systemName: "arrow.up")
                                .font(.system(size: 15,
                                              weight: .bold))
                                .foregroundStyle(.white)
                                .frame(width: 32, height: 32)
                                .background(
                                    canSend ? Color.accentColor
                                        : Color.secondary
                                            .opacity(0.35),
                                    in: Circle())
                        }
                    }
                    .disabled(sending || uploading || !canSend)
                    .accessibilityLabel("发送")
                }
            }
        }
        .onAppear {
            if !restored {
                restored = true
                if model.draft.isEmpty {
                    model.draft = UserDefaults.standard.string(
                        forKey: draftKey) ?? ""
                }
            }
            // Composer auto-activates on entry (pane Chat),
            // through the guarded refocus: entry under a
            // cover or while not active must not raise the
            // IME over the covering surface / in background.
            DispatchQueue.main.asyncAfter(
                deadline: .now() + 0.35) {
                refocusComposer()
            }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: .resignComposer)) { note in
            if let surface = note.userInfo?["surface"] as? String {
                focusState.coverResign(surface: surface,
                                       focused: focused)
            } else {
                focusState.coverResign(focused: focused)
            }
            if focused { focused = false }
            AppLog.log("keyboard", "cover-resign dsh "
                       + "provider=\(providerName) "
                       + "resume=\(focusState.resumeAfterCover) "
                       + "depth=\(focusState.coverDepth)")
        }
        .onReceive(NotificationCenter.default.publisher(
            for: .refocusComposer)) { note in
            let decision = (note.userInfo?["surface"] as? String)
                .map { focusState.coverRestore(surface: $0) }
                ?? focusState.coverRestore()
            switch decision {
            case .deferredStillCovered:
                AppLog.log("keyboard", "covered-block dsh "
                           + "provider=\(providerName) "
                           + "depth=\(focusState.coverDepth) restore-deferred")
            case .nothingToRestore:
                return
            case .restoreNow:
                AppLog.log("keyboard", "cover-restore dsh "
                           + "provider=\(providerName)")
                if refocusComposer() {
                    focusState.consumeCoverResume()
                }
            }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: UIResponder.keyboardWillShowNotification)) { _ in
            wakeTiming.markWillShow(CFAbsoluteTimeGetCurrent())
        }
        .onReceive(NotificationCenter.default.publisher(
            for: UIResponder.keyboardDidShowNotification)) { _ in
            if let wake = wakeTiming.summary(
                didShowAt: CFAbsoluteTimeGetCurrent()) {
                AppLog.log("keyboard",
                           "wake dsh provider=\(providerName) \(wake)")
            }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: UIResponder.keyboardWillHideNotification)) { _ in
            focusState.keyboardHiding = true
        }
        .onReceive(NotificationCenter.default.publisher(
            for: UIResponder.keyboardDidHideNotification)) { _ in
            focusState.keyboardHiding = false
            if focusState.resumeOnForeground,
               focusState.coverDepth == 0,
               UIApplication.shared.applicationState == .active {
                refocusComposer()
                if focused { focusState.resumeOnForeground = false }
            }
        }
        .onChange(of: scenePhase) { oldPhase, phase in
            if oldPhase == .active, phase == .inactive {
                cancelPendingRestore(reason: "inactive")
                // Flap guard: pending/rearmed resume must
                // not be overwritten with focused=false.
                if !focusState.resumeOnForeground {
                    focusState.resumeOnForeground = focused
                }
            } else if phase == .background {
                cancelPendingRestore(reason: "background")
                if focused { focused = false }
            } else if phase == .active, focusState.resumeOnForeground,
                      !focusState.restoreScheduled {
                guard let generation =
                    focusState.scheduleRestore() else { return }
                wakeTiming.markActive(CFAbsoluteTimeGetCurrent())
                AppLog.log("keyboard", "restore-scheduled dsh "
                           + "provider=\(providerName) "
                           + "gen=\(generation)")
                DispatchQueue.main.async {
                    switch focusState.restoreFireDecision(
                        generation: generation,
                        app: AppActivity(applicationStateRaw:
                            UIApplication.shared
                                .applicationState.rawValue)) {
                    case .staleGeneration:
                        return
                    case .cancelledNotActive:
                        AppLog.log(
                            "keyboard",
                            "restore-cancelled dsh "
                            + "provider=\(providerName) "
                            + "gen=\(generation) "
                            + "reason=fire-not-active appState="
                            + "\(UIApplication.shared.applicationState.rawValue) "
                            + "scenePhase=\(scenePhase)")
                    case .transferredToCover:
                        AppLog.log(
                            "keyboard",
                            "covered-block dsh "
                            + "provider=\(providerName) "
                            + "depth=\(focusState.coverDepth) "
                            + "restore-transferred")
                    case .deferredKeyboardHiding:
                        AppLog.log("keyboard", "restore-deferred dsh "
                                   + "provider=\(providerName) "
                                   + "reason=keyboard-hiding")
                    case .focus:
                        AppLog.log("keyboard", "restore-fired dsh "
                                   + "provider=\(providerName) "
                                   + "gen=\(generation) "
                                   + "focused=\(focused)")
                        wakeTiming.markFocus(
                            CFAbsoluteTimeGetCurrent())
                        focused = true
                    }
                }
            } else if phase == .active, focusState.resumeAfterCover,
                      focusState.coverDepth == 0 {
                // Cover closed while not active: its
                // restore was blocked without consuming
                // the intent; this active edge triggers it.
                if refocusComposer() {
                    focusState.consumeCoverResume()
                }
            }
        }
        .onChange(of: model.focusTick) {
            DispatchQueue.main.asyncAfter(
                deadline: .now() + 0.35) {
                refocusComposer()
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
/// menus, or Markdown. Callbacks are excluded from ==
/// (widget optimistic ones included: they only mutate parent
/// @State, so a retained closure stays correct). Activity
/// status lives in the composer capsule now, not a row here.
private struct ChatRowsView: View, Equatable {
    static func == (lhs: ChatRowsView, rhs: ChatRowsView) -> Bool {
        lhs.provider == rhs.provider
            && lhs.sid == rhs.sid
            && lhs.rows == rhs.rows
            && lhs.failedSends == rhs.failedSends
            && lhs.replyTranslations == rhs.replyTranslations
            && lhs.translatingReplies == rhs.translatingReplies
            && lhs.error == rhs.error
            && lhs.canTranslate == rhs.canTranslate
    }

    let api: APIClient
    let provider: ChatProvider
    let sid: String
    let rows: [DSHRow]
    let failedSends: [String: String]
    let replyTranslations: [String: String]
    let translatingReplies: Set<String>
    let error: String?
    let canTranslate: Bool
    var onFileTap: (DSHRow, DSHFile) -> Void
    var onResend: (String) -> Void
    var onQuote: (String) -> Void
    var onEdit: (String) -> Void
    var onTranslate: (DSHRow) -> Void
    var onWidgetTap: ((String) -> String)? = nil
    var onWidgetFailure: ((String, String) -> Void)? = nil

    var body: some View {
        PerfProbe.body("rows")
        return LazyVStack(alignment: .leading, spacing: 16) {
            ForEach(rows) { row in
                VStack(alignment: .leading, spacing: 4) {
                    DSHRowView(
                        api: api, provider: provider,
                        sid: sid, row: row,
                        translation: replyTranslations[row.id],
                        translating: translatingReplies
                            .contains(row.id),
                        canTranslate: canTranslate,
                        onFileTap: { file in
                            onFileTap(row, file)
                        },
                        onQuote: onQuote,
                        onEdit: onEdit,
                        onTranslate: { onTranslate(row) },
                        onWidgetTap: onWidgetTap,
                        onWidgetFailure: onWidgetFailure)
                        .equatable()
                    if let pid = row.messageId,
                       failedSends[pid] != nil {
                        Button("发送失败，点击重发") {
                            onResend(pid)
                        }
                        .font(.caption).foregroundStyle(.red)
                        .frame(maxWidth: .infinity,
                               alignment: .trailing)
                    }
                }
                .id(row.id)
                // No whole-row contextMenu: it stole the long
                // press from partial text selection. Actions
                // live in the shared message footer.
            }
            if let error {
                Text(error).font(.caption).foregroundStyle(.red)
            }
        }
    }
}
