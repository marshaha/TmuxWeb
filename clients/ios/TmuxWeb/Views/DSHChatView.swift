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
                        renameText = session.displayTitle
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

struct DSHChatView: View {
    let api: APIClient
    let session: DSHSession
    private var provider: ChatProvider { session.chatProvider }
    private var isMuse: Bool { provider == .muse }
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
    @State private var draft = ""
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
                    LazyVStack(alignment: .leading, spacing: 16) {
                        ForEach(rows) { row in
                            DSHRowView(row: row) { file in
                                previewFile = PreviewTarget(seq: row.seq,
                                                            file: file)
                            }.equatable().id(row.id)
                        }
                        if running {
                            HStack(spacing: 6) {
                                ProgressView().controlSize(.small)
                                Text(stateLabel.isEmpty ? "运行中…" : stateLabel)
                                    .font(.caption).foregroundStyle(.secondary)
                            }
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
            HStack(alignment: .bottom, spacing: 8) {
                if !isMuse {
                Button { showImporter = true } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 16, weight: .semibold))
                        .frame(width: 30, height: 30)
                }
                .disabled(uploading || pluginDown)
                .accessibilityLabel("添加附件")
                }
                TextField("发送消息", text: $draft, axis: .vertical)
                    .lineLimit(1...5)
                    .textFieldStyle(.plain)
                    .padding(.vertical, 5)
                Button {
                    send()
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
                RoundedRectangle(cornerRadius: 24,
                                 style: .continuous)
                    .strokeBorder(Color.secondary.opacity(0.15),
                                  lineWidth: 0.5)
            }
            .shadow(color: .black.opacity(0.08), radius: 8, y: 2)
            .padding(.horizontal, 12)
            .padding(.top, 4)
            .padding(.bottom, 8)
        }
        .navigationTitle(session.displayTitle)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if !isMuse {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button { showCommands = true } label: {
                    Image(systemName: "slash.circle")
                }
                .accessibilityLabel("命令与技能")
                Button { showModels = true } label: {
                    Image(systemName: "cpu")
                }
                .accessibilityLabel("切换模型")
            }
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
        .onChange(of: draft) { PerfProbe.input(provider.rawValue + "Draft") }
        .onChange(of: running, initial: true) { PerfProbe.context(mode: provider.rawValue, activity: running ? "busy" : "idle") }
        .onDisappear { PerfProbe.context(mode: "other", activity: "-") }
        .task(id: streamToken) { await streamLoop() }
    }

    private var canSend: Bool {
        !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !attachments.isEmpty
    }

    private func upload(_ urls: [URL]) async {
        uploading = true
        error = nil
        defer { uploading = false }
        for url in urls.prefix(32 - attachments.count) {
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            do {
                let data = try Data(contentsOf: url)
                let receipt = try await api.dshUpload(
                    sid: session.sid, name: url.lastPathComponent,
                    data: data)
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
                        let next = messages.sorted { $0.seq < $1.seq }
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
                        if running != isRunning { running = isRunning }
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
        sending = true
        error = nil
        Task {
            do {
                let queued = try await api.chatSend(
                    provider: provider, sid: session.sid, text: text,
                    receipts: receipts)
                queuedNotice = queued
                if queued { offline = true }
                draft = ""
                attachments = []
            } catch {
                self.error = error.localizedDescription
                if !isMuse,
                   await api.pluginAvailability(name: "dsh") != .available {
                    pluginDown = true
                }
            }
            sending = false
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
        lhs.row == rhs.row
    }

    let row: DSHRow
    var onFileTap: (DSHFile) -> Void = { _ in }

    var body: some View {
        switch row.role {
        case "user":
            HStack {
                Spacer(minLength: 56)
                Text(row.text ?? "")
                    .font(.system(size: 15.5))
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
                MarkdownView(text: row.text ?? "")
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
