import SwiftUI

/// New-session form, mirroring the Web session dialog: with no
/// `anchorPane` it creates a tmux session on the picked host
/// (host-header +, path prefilled by the caller, e.g.
/// "$HOME/workspace" — the server expands it on that host);
/// with an `anchorPane` it creates a new pane/conversation
/// inside that pane's session (session-row +, path prefilled
/// with the session's current path, editable). `hosts` comes
/// from the integrator's loaded host list; agent choices are
/// fetched per selected host. `onCreated` receives the first
/// created pane id when the server reports one, so the
/// integrator can navigate straight to it.
struct NewSessionView: View {
    let api: APIClient
    let hosts: [Host]
    /// Session-row +: create inside this pane's session.
    var anchorPane: Pane?
    var anchorSession: String?
    var onCreated: ((String?) -> Void)?

    @Environment(\.dismiss) private var dismiss
    @State private var hostId: String
    @State private var name = ""
    @State private var path: String
    @State private var agent = ""
    @State private var fullAccess = false
    @State private var agents: [AgentInfo] = []
    @State private var launchPermissions: [String] = []
    @State private var error: String?
    @State private var busy = false

    init(api: APIClient, hosts: [Host],
         initialHostId: String? = nil, initialPath: String = "",
         anchorPane: Pane? = nil, anchorSession: String? = nil,
         onCreated: ((String?) -> Void)? = nil) {
        self.api = api
        self.hosts = hosts
        self.anchorPane = anchorPane
        self.anchorSession = anchorSession
        self.onCreated = onCreated
        _hostId = State(initialValue: initialHostId
                        ?? hosts.first?.id ?? "localhost")
        _path = State(initialValue: initialPath)
    }

    private var hostDisplayName: String {
        hosts.first(where: { $0.id == hostId })?.displayName ?? hostId
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("主机") {
                    if anchorPane != nil {
                        // Web dialog: 主机：<host> · <session>, fixed.
                        LabeledContent("主机", value: anchorSession
                            .map { "\(hostDisplayName) · \($0)" }
                            ?? hostDisplayName)
                    } else {
                        Picker("主机", selection: $hostId) {
                            ForEach(hosts) { host in
                                Text(host.displayName).tag(host.id)
                            }
                            if hosts.isEmpty {
                                Text("localhost").tag("localhost")
                            }
                        }
                    }
                }
                Section(anchorPane != nil ? "对话" : "会话") {
                    TextField(anchorPane != nil
                              ? "窗口名称（可选，默认工具名或 shell）"
                              : "名称", text: $name)
                        .autocorrectionDisabled()
                    TextField("工作目录（留空为默认）", text: $path)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                }
                Section {
                    Picker("Agent", selection: $agent) {
                        Text("纯终端（shell）").tag("")
                        ForEach(agents) { info in
                            Text(info.displayName).tag(info.name)
                        }
                    }
                    Toggle("完全访问（full access）", isOn: $fullAccess)
                        .disabled(agent.isEmpty)
                } footer: {
                    if !launchPermissions.isEmpty {
                        Text("启动权限：\(launchPermissions.joined(separator: "、"))")
                    }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle(anchorPane != nil ? "新建对话" : "新建会话")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "创建中…" : "创建") { create() }
                        .disabled(busy)
                }
            }
            .task(id: hostId) { await loadAgents() }
        }
    }

    private func loadAgents() async {
        do {
            let resp = try await api.agents(host: hostId)
            agents = resp.agents ?? []
            launchPermissions = resp.launchPermissions ?? []
            if !agent.isEmpty && !agents.contains(where: { $0.name == agent }) {
                agent = ""
            }
        } catch {
            agents = []
            launchPermissions = []
            self.error = error.localizedDescription
        }
    }

    private func create() {
        busy = true
        error = nil
        Task {
            do {
                let trimmedName = name.trimmingCharacters(in: .whitespaces)
                let trimmedPath = path.trimmingCharacters(in: .whitespaces)
                let resp: CreateSessionResponse
                if let anchorPane {
                    // Web: empty window name defaults to the
                    // tool name, or "shell" for a plain terminal.
                    resp = try await api.newPaneInSession(
                        anchor: anchorPane,
                        name: trimmedName.isEmpty
                            ? (agent.isEmpty ? "shell" : agent)
                            : trimmedName,
                        agent: agent, path: trimmedPath,
                        fullAccess: fullAccess && !agent.isEmpty)
                } else {
                    resp = try await api.createSession(
                        host: hostId, name: trimmedName,
                        path: trimmedPath, agent: agent,
                        fullAccess: fullAccess && !agent.isEmpty)
                }
                onCreated?(resp.panes?.first?.id)
                dismiss()
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }
}

/// Per-pane management actions: rename conversation, rename tmux
/// window, favorite, share entry point is left to the integrator,
/// close pane. `onDone` fires after a successful action so the
/// integrator can refresh lists / pop navigation.
struct PaneActionsView: View {
    let api: APIClient
    let pane: Pane
    var onDone: (() -> Void)?

    @Environment(\.dismiss) private var dismiss
    @State private var conversationName: String
    @State private var windowName: String
    @State private var confirmingClose = false
    @State private var error: String?
    @State private var busy = false

    init(api: APIClient, pane: Pane, onDone: (() -> Void)? = nil) {
        self.api = api
        self.pane = pane
        self.onDone = onDone
        _conversationName = State(initialValue: pane.customName ?? "")
        _windowName = State(initialValue: pane.windowName ?? "")
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("对话") {
                    TextField("对话名称", text: $conversationName)
                    Button("保存对话名称") {
                        perform {
                            try await api.renameConversation(
                                paneId: pane.id, name: conversationName)
                        }
                    }
                    .disabled(busy)
                }
                Section("窗口") {
                    TextField("窗口名", text: $windowName)
                        .autocorrectionDisabled()
                    Button("保存窗口名") {
                        perform {
                            try await api.renameWindow(
                                paneId: pane.id, name: windowName)
                        }
                    }
                    .disabled(busy || windowName.trimmingCharacters(
                        in: .whitespaces).isEmpty)
                }
                Section {
                    Button {
                        perform {
                            try await api.addFavorite(
                                pane: pane.id, note: "",
                                title: pane.displayTitle)
                        }
                    } label: {
                        Label("加入收藏", systemImage: "star")
                    }
                    .disabled(busy)
                }
                Section {
                    Button(role: .destructive) {
                        confirmingClose = true
                    } label: {
                        Label("关闭 pane", systemImage: "xmark.circle")
                    }
                    .disabled(busy)
                } footer: {
                    Text("关闭会结束该 pane 里的进程，无法撤销。")
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle(pane.displayTitle)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("完成") { dismiss() }
                }
            }
            .confirmationDialog("关闭这个 pane？",
                                isPresented: $confirmingClose,
                                titleVisibility: .visible) {
                Button("关闭 pane", role: .destructive) {
                    perform { try await api.closePane(paneId: pane.id) }
                }
                Button("取消", role: .cancel) {}
            }
        }
    }

    private func perform(_ action: @escaping () async throws -> Void) {
        busy = true
        error = nil
        Task {
            do {
                try await action()
                onDone?()
                dismiss()
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }
}
