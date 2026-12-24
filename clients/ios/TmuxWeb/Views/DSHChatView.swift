import SwiftUI

/// dsh structured chats: list (grouped by workspace) + chat over SSE.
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

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red)
            }
            if loaded && directory.sessions.isEmpty && directory.workspaces.isEmpty {
                ContentUnavailableView("没有 dsh 对话", systemImage: "bubble.left.and.bubble.right",
                                       description: Text(directory.pending
                                           ? "dsh 目录加载中，稍后下拉刷新"
                                           : "服务端未启用 dsh 插件或暂无会话"))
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
            }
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
        do {
            directory = try await api.dshDirectory()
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
    @State private var rows: [DSHRow] = []
    @State private var running = false
    @State private var stateLabel = ""
    @State private var offline = false
    @State private var draft = ""
    @State private var error: String?
    @State private var sending = false
    @State private var scrollBox = ChatScrollBox()

    var body: some View {
        PerfProbe.body("dsh")
        return VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 16) {
                        ForEach(rows) { row in
                            DSHRowView(row: row).equatable().id(row.seq)
                        }
                        if running {
                            HStack(spacing: 6) {
                                ProgressView().controlSize(.small)
                                Text(stateLabel.isEmpty ? "运行中…" : stateLabel)
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                        if offline {
                            Text("连接已断开，正在重连…")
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
                                proxy.scrollTo(last.seq, anchor: .bottom)
                            }
                        }
                    }
                }
                .onChange(of: rows.count) {
                    if !scrollBox.scrollToBottom(animated: true),
                       let last = rows.last {
                        withAnimation { proxy.scrollTo(last.seq, anchor: .bottom) }
                    }
                }
            }
            // Same floating glass capsule as the pane Chat
            // composer; the plain rounded-border field read as
            // a different, older app (ui12-chat screenshot).
            HStack(alignment: .bottom, spacing: 8) {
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
                            draft.trimmingCharacters(
                                in: .whitespacesAndNewlines).isEmpty
                                ? Color.secondary.opacity(0.4)
                                : Color.accentColor,
                            in: Circle())
                }
                .disabled(sending || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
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
        .onChange(of: draft) { PerfProbe.input("dshDraft") }
        .onChange(of: running, initial: true) { PerfProbe.context(mode: "dsh", activity: running ? "busy" : "idle") }
        .onDisappear { PerfProbe.context(mode: "other", activity: "-") }
        .task { await streamLoop() }
    }

    private func streamLoop() async {
        while !Task.isCancelled {
            do {
                for try await event in api.dshEvents(sid: session.sid) {
                    switch event {
                    case .snapshot(let messages):
                        PerfProbe.mark("dshSnap", value: messages.count)
                        let next = messages.sorted { $0.seq < $1.seq }
                        if next != rows { rows = next }
                        if offline { offline = false }
                    case .message(let row):
                        if let i = rows.firstIndex(where: { $0.seq == row.seq }) {
                            rows[i] = row
                        } else {
                            rows.append(row)
                            rows.sort { $0.seq < $1.seq }
                        }
                        offline = false
                    case .state(let isRunning, let label):
                        if running != isRunning { running = isRunning }
                        if stateLabel != label { stateLabel = label }
                    case .offline:
                        offline = true
                        running = false
                    }
                }
            } catch {
                if Task.isCancelled { return }
                offline = true
            }
            if Task.isCancelled { return }
            try? await Task.sleep(for: .seconds(5))
        }
    }

    private func send() {
        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        sending = true
        error = nil
        Task {
            do {
                try await api.dshSend(sid: session.sid, text: text)
                draft = ""
            } catch {
                self.error = error.localizedDescription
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

    var body: some View {
        switch row.role {
        case "user":
            HStack {
                Spacer(minLength: 56)
                Text(row.text ?? "")
                    .font(.system(size: 15.5))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .glassUserBubble()
            }
        case "assistant":
            // Full Markdown like pane Chat; plain Text left
            // ## / ** / [text](path) raw on screen
            // (2026-12-21 ui12-chat screenshot).
            VStack(alignment: .leading, spacing: 4) {
                MarkdownView(text: row.text ?? "")
                fileChips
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
            }
            .frame(maxWidth: .infinity, alignment: .center)
        }
    }

    @ViewBuilder
    private var fileChips: some View {
        if let files = row.files, !files.isEmpty {
            ForEach(Array(files.enumerated()), id: \.offset) { _, file in
                Label(file.name ?? "文件", systemImage: "doc")
                    .font(.caption)
                    .padding(.horizontal, 8).padding(.vertical, 4)
                    .background(.quaternary, in: Capsule())
            }
        }
    }
}
