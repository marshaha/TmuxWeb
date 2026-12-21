import SwiftUI

/// New-session form. `hosts` comes from the integrator's loaded
/// host list; agent choices are fetched per selected host.
/// `onCreated` receives the first created pane id when the server
/// reports one, so the integrator can navigate straight to it.
struct NewSessionView: View {
    let api: APIClient
    let hosts: [Host]
    var onCreated: ((String?) -> Void)?

    @Environment(\.dismiss) private var dismiss
    @State private var hostId: String
    @State private var name = ""
    @State private var path = ""
    @State private var agent = ""
    @State private var fullAccess = false
    @State private var agents: [AgentInfo] = []
    @State private var launchPermissions: [String] = []
    @State private var error: String?
    @State private var busy = false

    init(api: APIClient, hosts: [Host],
         onCreated: ((String?) -> Void)? = nil) {
        self.api = api
        self.hosts = hosts
        self.onCreated = onCreated
        _hostId = State(initialValue: hosts.first?.id ?? "localhost")
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("主机") {
                    Picker("主机", selection: $hostId) {
                        ForEach(hosts) { host in
                            Text(host.displayName).tag(host.id)
                        }
                        if hosts.isEmpty {
                            Text("localhost").tag("localhost")
                        }
                    }
                }
                Section("会话") {
                    TextField("名称", text: $name)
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
            .navigationTitle("新建会话")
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
                let resp = try await api.createSession(
                    host: hostId,
                    name: name.trimmingCharacters(in: .whitespaces),
                    path: path.trimmingCharacters(in: .whitespaces),
                    agent: agent,
                    fullAccess: fullAccess)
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
