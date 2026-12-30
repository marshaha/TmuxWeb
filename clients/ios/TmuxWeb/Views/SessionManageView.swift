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
    /// Handoff target: a plain shell is not a valid target.
    var requireAgent = false
    /// Created pane id (nil when the server reported no
    /// pane yet), host id and session name, so a handoff
    /// target can be adopted exactly once it is listed.
    var onCreatedDetail: ((String?, String, String?) -> Void)?

    @Environment(\.dismiss) private var dismiss
    @State private var hostId: String
    @State private var name = ""
    @State private var path: String
    @State private var agent = ""
    /// Web dialog default: 完整授权 starts checked, and only
    /// shows for agents in the host's launch_permissions.
    @State private var fullAccess = true
    /// One-off interface override for this create only:
    /// "" follows the per-harness default preference
    /// (interface_defaults), "native"/"structured" overrides
    /// it once. Codex has no default, so it starts "native".
    @State private var interfaceOverride = ""
    @State private var interfaceDefaults = InterfaceDefaults()
    @State private var interfaceDefaultsLoaded = false
    @State private var agentArgs = ""
    @State private var agents: [AgentInfo] = []
    @State private var launchPermissions: [String] = []
    @State private var structuredChatAgents: [String] = []
    /// Generation guard for loadAgents: a slow catalog fetch
    /// for a previously picked host must not overwrite the
    /// current host's agents/permissions.
    @State private var agentsGeneration = 0
    @State private var error: String?
    @State private var busy = false

    init(api: APIClient, hosts: [Host],
         initialHostId: String? = nil, initialPath: String = "",
         anchorPane: Pane? = nil, anchorSession: String? = nil,
         requireAgent: Bool = false,
         onCreatedDetail: ((String?, String, String?) -> Void)? = nil,
         onCreated: ((String?) -> Void)? = nil) {
        self.api = api
        // Chat-host rows (Muse groups, the dsh gateway) are
        // sidebar groups, not tmux hosts: creating a session
        // on one can never offer agents/ACP, so they stay out
        // of this picker and out of the default host pick.
        let tmuxHosts = hosts.filter {
            !$0.isMuseChatHost && $0.id != "dsh-gateway"
        }
        self.hosts = tmuxHosts
        self.anchorPane = anchorPane
        self.anchorSession = anchorSession
        self.requireAgent = requireAgent
        self.onCreatedDetail = onCreatedDetail
        self.onCreated = onCreated
        let initial = initialHostId.flatMap { wanted in
            tmuxHosts.contains(where: { $0.id == wanted })
                ? wanted : nil
        }
        _hostId = State(initialValue: initial
                        ?? tmuxHosts.first(where: {
                            $0.id == "localhost"
                        })?.id
                        ?? tmuxHosts.first?.id ?? "localhost")
        _path = State(initialValue: initialPath)
    }

    private var hostDisplayName: String {
        hosts.first(where: { $0.id == hostId })?.displayName ?? hostId
    }

    /// 完整授权 / 自动信任 only exist for these agents
    /// (server rejects full_access/trust_workspace otherwise).
    private var supportsLaunchPermissions: Bool {
        !agent.isEmpty && launchPermissions.contains(agent)
    }

    /// Structured Chat is a localhost-Linux launch mode; the
    /// server already empties structured_chat elsewhere, the
    /// host check mirrors Web's syncAgentHint. This only says
    /// the host *reported* ACP support — it no longer gates
    /// whether the ACP option exists (see interfacePicker):
    /// a missing/empty structured_chat list (catalog fetch
    /// raced, federation child, older server) used to leave
    /// 原生 TUI as the only visible choice.
    private var supportsStructuredChat: Bool {
        !agent.isEmpty && hostId == "localhost"
            && structuredChatAgents.contains(agent)
    }

    /// Kimi/agy/Claude/codex can start as an ACP structured
    /// Chat; the picker always offers that option for them
    /// and submits interface_mode "structured" (the server
    /// creates it where supported and answers a readable
    /// 422 where it is not, instead of silently making a TUI).
    private var isACPAgent: Bool {
        InterfaceDefaults.isACPAgent(agent)
    }

    /// Effective interface for the picked agent: the one-off
    /// override when set, else the saved per-harness default.
    private var effectiveInterfaceMode: String {
        if !interfaceOverride.isEmpty { return interfaceOverride }
        return interfaceDefaults.mode(for: agent)
    }

    private var structuredSelected: Bool {
        (supportsStructuredChat || isACPAgent)
            && effectiveInterfaceMode == "structured"
    }

    /// The 会话界面 picker shows for every harness with a
    /// default (hermes included: gateway send needs no
    /// structured launch) and for every ACP agent (codex
    /// included), so TUI vs ACP is always a visible choice.
    private var showsInterfacePicker: Bool {
        InterfaceDefaults.supportsDefault(agent)
            || isACPAgent
            || supportsStructuredChat
    }

    /// Args hide for structured launches (server rejects them)
    /// except agy, whose --conversation ID resumes a chat.
    private var showsAgentArgs: Bool {
        !agent.isEmpty && !(structuredSelected && agent != "agy")
    }

    private var effectiveAgentArgs: String {
        showsAgentArgs
            ? agentArgs.trimmingCharacters(in: .whitespaces) : ""
    }

    /// Web rule: with launch permissions, a named working
    /// directory and no custom args, trust that directory.
    private var trustWorkspace: Bool {
        supportsLaunchPermissions
            && !path.trimmingCharacters(in: .whitespaces).isEmpty
            && effectiveAgentArgs.isEmpty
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
                    if showsInterfacePicker {
                        interfacePicker
                    }
                    if supportsLaunchPermissions {
                        Toggle("完整授权", isOn: $fullAccess)
                    }
                    if showsAgentArgs {
                        TextField("agent 参数（可选）", text: $agentArgs,
                                  prompt: Text(structuredSelected
                                               && agent == "agy"
                                               ? "--conversation ID（留空新建）"
                                               : "--model sonnet …"))
                            .autocorrectionDisabled()
                            .textInputAutocapitalization(.never)
                    }
                } footer: {
                    if requireAgent && agent.isEmpty {
                        Text("交接目标必须是 harness 会话，请选择 Agent（纯 shell 不能作为目标）。")
                    } else if agent == "hermes" {
                        Text("Hermes 终端始终保留；网关发送只改普通消息的发送方式，斜杠命令仍走终端。")
                    } else if isACPAgent && !supportsStructuredChat
                                && structuredSelected {
                        Text("此主机未报告 ACP 结构化支持；仍会按 ACP 结构化 Chat 创建（interface_mode: structured），服务端不支持时会返回原因，不会静默降级为 TUI。")
                    } else if structuredSelected && agent == "agy" {
                        Text("需先在本机运行 agy 登录。填写 --conversation ID 可续聊。")
                    } else if supportsLaunchPermissions {
                        Text("指定工作目录并留空启动参数时，自动信任该目录。")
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
            .task { await loadInterfaceDefaults() }
            .onChange(of: agent) { _, newAgent in
                // A one-off override belongs to the agent it was
                // picked for; switching agent re-follows that
                // harness's default.
                interfaceOverride = InterfaceDefaults
                    .supportsDefault(newAgent) ? "" : "native"
            }
        }
    }

    /// 会话界面 picker: 跟随默认（显示当前默认）/ 原生 TUI /
    /// ACP 结构化 Chat for catalog harnesses (codex and plugin
    /// rows included). The ACP option
    /// is always offered for ACP agents (Kimi/agy/Claude/
    /// codex) — gating it on the host's structured_chat
    /// report is what made ACP disappear from this dialog —
    /// and hermes keeps its gateway-send option.
    @ViewBuilder
    private var interfacePicker: some View {
        if let harness = interfaceDefaults.harnessRow(agent)
            ?? InterfaceDefaults.harness(agent) {
            let canStructure = agent == "hermes" || isACPAgent
                || supportsStructuredChat
            Picker("会话界面", selection: $interfaceOverride) {
                Text(interfaceDefaultsLoaded
                     ? "跟随默认（\(harness.modeLabel(interfaceDefaults.mode(for: agent)))）"
                     : "跟随默认").tag("")
                Text(harness.nativeLabel).tag("native")
                if canStructure {
                    Text(harness.structuredLabel).tag("structured")
                }
            }
        } else {
            Picker("会话界面", selection: $interfaceOverride) {
                Text("原生 TUI").tag("native")
                Text("ACP 结构化 Chat + 终端").tag("structured")
            }
        }
    }

    /// One prefs read when the form opens (no polling): the
    /// picker label shows the saved default it will follow.
    /// A failed read still submits interface_mode "" and the
    /// server applies its own copy of the default.
    private func loadInterfaceDefaults() async {
        guard !interfaceDefaultsLoaded else { return }
        if let fetched = try? await api.prefsWithCatalog() {
            interfaceDefaults = InterfaceDefaults(
                raw: fetched.prefs["interface_defaults"],
                catalog: fetched.catalog)
            interfaceDefaultsLoaded = true
        }
    }

    private func loadAgents() async {
        agentsGeneration += 1
        let generation = agentsGeneration
        let requestedHost = hostId
        // Reset like Web loadSessionAgents: nothing from the
        // previous host (agent, permissions, args, interface)
        // may leak into this host's launch.
        agents = []
        launchPermissions = []
        structuredChatAgents = []
        agent = ""
        interfaceOverride = ""
        agentArgs = ""
        fullAccess = true
        error = nil
        do {
            let resp = try await api.agents(host: requestedHost)
            guard generation == agentsGeneration,
                  requestedHost == hostId, !Task.isCancelled else { return }
            agents = resp.agents ?? []
            launchPermissions = resp.launchPermissions ?? []
            structuredChatAgents = resp.structuredChat ?? []
        } catch {
            guard generation == agentsGeneration,
                  requestedHost == hostId, !Task.isCancelled else { return }
            agents = []
            launchPermissions = []
            structuredChatAgents = []
            self.error = error.localizedDescription
        }
    }

    private func create() {
        if requireAgent && agent.isEmpty {
            error = "交接目标必须是 harness 会话，请选择 Agent（纯 shell 不能作为目标）"
            return
        }
        busy = true
        error = nil
        // Capture the launch options now; the form stays
        // editable while the request is in flight.
        let launchAgent = agent
        let launchFullAccess = supportsLaunchPermissions && fullAccess
        let launchArgs = effectiveAgentArgs
        // ACP agents keep their override even when the host
        // did not report structured_chat: picking ACP must
        // reach the server as interface_mode "structured"
        // (plus the legacy structured_chat flag below), never
        // be dropped here and created as a plain TUI.
        var launchOverride = InterfaceDefaults.supportsDefault(launchAgent)
            || InterfaceDefaults.isACPAgent(launchAgent)
            || supportsStructuredChat ? interfaceOverride : ""
        // Args disable the server-side default lookup (agy
        // --conversation / hermes flags); pin the followed
        // structured default explicitly so it still applies.
        if launchOverride.isEmpty && !launchArgs.isEmpty
            && effectiveInterfaceMode == "structured"
            && (supportsStructuredChat || isACPAgent
                || launchAgent == "hermes") {
            launchOverride = "structured"
        }
        let launchStructured = launchOverride == "structured"
            && structuredSelected
        let launchTrust = trustWorkspace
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
                            ? (launchAgent.isEmpty ? "shell" : launchAgent)
                            : trimmedName,
                        agent: launchAgent, path: trimmedPath,
                        fullAccess: launchFullAccess,
                        agentArgs: launchArgs,
                        structuredChat: launchStructured,
                        interfaceMode: launchOverride,
                        trustWorkspace: launchTrust)
                } else {
                    resp = try await api.createSession(
                        host: hostId, name: trimmedName,
                        path: trimmedPath, agent: launchAgent,
                        fullAccess: launchFullAccess,
                        agentArgs: launchArgs,
                        structuredChat: launchStructured,
                        interfaceMode: launchOverride,
                        trustWorkspace: launchTrust)
                }
                onCreatedDetail?(resp.panes?.first?.id, hostId,
                                 resp.sessionName)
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
