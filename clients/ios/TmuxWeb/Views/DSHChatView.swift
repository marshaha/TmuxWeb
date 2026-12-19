import SwiftUI

/// dsh structured chats: list (grouped by workspace) + chat over SSE.
struct DSHListView: View {
    let api: APIClient
    @State private var directory = DSHDirectory()
    @State private var error: String?
    @State private var loaded = false
    @State private var newWorkspacePath = ""
    @State private var showNewWorkspace = false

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
            ForEach(grouped, id: \.workspace) { group in
                Section(group.workspace) {
                    ForEach(group.sessions) { session in
                        NavigationLink {
                            DSHChatView(api: api, session: session)
                        } label: {
                            HStack(spacing: 6) {
                                Circle()
                                    .fill(session.active == true ? Color.blue : Color.gray.opacity(0.5))
                                    .frame(width: 8, height: 8)
                                if let n = session.number {
                                    Text("#\(n)").font(.caption.monospaced())
                                        .foregroundStyle(.secondary)
                                }
                                Text(session.displayTitle).lineLimit(1)
                            }
                        }
                        .contextMenu {
                            Button("归档", role: .destructive) { archive(session) }
                        }
                    }
                    if let wid = group.workspaceId, !wid.isEmpty {
                        Button {
                            createSession(workspaceId: wid)
                        } label: {
                            Label("新建对话", systemImage: "plus")
                        }
                    }
                }
            }
        }
        .navigationTitle("dsh 对话")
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
        .refreshable { await load() }
        .task { await load() }
    }

    private struct Group {
        var workspace: String
        var workspaceId: String?
        var sessions: [DSHSession]
    }

    private var grouped: [Group] {
        var order: [String] = []
        var map: [String: Group] = [:]
        for session in directory.sessions {
            let key = session.workspace ?? "未指定工作区"
            if map[key] == nil {
                order.append(key)
                map[key] = Group(workspace: key, workspaceId: session.workspaceId, sessions: [])
            }
            map[key]?.sessions.append(session)
        }
        // Workspaces with no chats yet still get a section to add one.
        for ws in directory.workspaces {
            let key = ws.title ?? ws.path ?? ws.id
            if map[key] == nil {
                order.append(key)
                map[key] = Group(workspace: key, workspaceId: ws.id, sessions: [])
            }
        }
        return order.compactMap { map[$0] }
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

    private func archive(_ session: DSHSession) {
        Task {
            do {
                try await api.dshArchiveSession(sid: session.sid)
                await load()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func createSession(workspaceId: String) {
        Task {
            do {
                try await api.dshCreateSession(workspaceId: workspaceId)
                await load()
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

    var body: some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        ForEach(rows) { row in
                            DSHRowView(row: row).id(row.seq)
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
                    .padding()
                }
                .onChange(of: rows.count) {
                    if let last = rows.last {
                        withAnimation { proxy.scrollTo(last.seq, anchor: .bottom) }
                    }
                }
            }
            Divider()
            HStack(alignment: .bottom, spacing: 8) {
                TextField("发送消息", text: $draft, axis: .vertical)
                    .lineLimit(1...5)
                    .textFieldStyle(.roundedBorder)
                Button {
                    send()
                } label: {
                    Image(systemName: "arrow.up.circle.fill").font(.title2)
                }
                .disabled(sending || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            .padding(8)
        }
        .navigationTitle(session.displayTitle)
        .navigationBarTitleDisplayMode(.inline)
        .task { await streamLoop() }
    }

    private func streamLoop() async {
        while !Task.isCancelled {
            do {
                for try await event in api.dshEvents(sid: session.sid) {
                    switch event {
                    case .snapshot(let messages):
                        rows = messages.sorted { $0.seq < $1.seq }
                        offline = false
                    case .message(let row):
                        if let i = rows.firstIndex(where: { $0.seq == row.seq }) {
                            rows[i] = row
                        } else {
                            rows.append(row)
                            rows.sort { $0.seq < $1.seq }
                        }
                        offline = false
                    case .state(let isRunning, let label):
                        running = isRunning
                        stateLabel = label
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

private struct DSHRowView: View {
    let row: DSHRow

    var body: some View {
        switch row.role {
        case "user":
            HStack {
                Spacer(minLength: 40)
                Text(row.text ?? "")
                    .padding(10)
                    .background(Color.accentColor.opacity(0.15),
                                in: RoundedRectangle(cornerRadius: 12))
            }
        case "assistant":
            VStack(alignment: .leading, spacing: 4) {
                Text(row.text ?? "").textSelection(.enabled)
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
