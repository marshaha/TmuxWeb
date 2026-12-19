import SwiftUI

struct RootView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        if let client = model.client {
            MainTabView(client: client)
        } else {
            ServerSetupView()
        }
    }
}

/// Web console parity shell: home board, pane list, global search,
/// needs-you inbox, settings. Opening a pane from home/search
/// resolves the full Pane (capabilities etc.) from /api/hosts,
/// falling back to a bare id pane when the host sweep misses it.
struct MainTabView: View {
    @Environment(AppModel.self) private var model
    let client: APIClient
    @State private var openedPane: Pane?

    var body: some View {
        TabView {
            NavigationStack {
                HomeView(api: client, onOpenPane: open)
                    .navigationTitle("主页")
            }
            .tabItem { Label("主页", systemImage: "house") }

            PaneListView(client: client)
                .tabItem { Label("窗格", systemImage: "rectangle.stack") }

            NavigationStack {
                SearchView(api: client, onOpenPane: open)
                    .navigationTitle("搜索")
            }
            .tabItem { Label("搜索", systemImage: "magnifyingglass") }

            NavigationStack {
                NeedsYouView(client: client)
                    .navigationTitle("待处理")
            }
            .tabItem { Label("待处理", systemImage: "bell") }

            NavigationStack {
                SettingsView(api: client, onSignOut: { model.signOut() })
                    .navigationTitle("设置")
            }
            .tabItem { Label("设置", systemImage: "gearshape") }
        }
        .sheet(item: $openedPane) { pane in
            NavigationStack {
                PaneDetailView(client: client, pane: pane)
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("关闭") { openedPane = nil }
                        }
                    }
            }
        }
    }

    private func open(_ paneId: String) {
        Task {
            if let hosts = try? await client.hosts(refresh: false),
               let pane = hosts.flatMap({ $0.panes ?? [] }).first(where: { $0.id == paneId }) {
                openedPane = pane
            } else {
                openedPane = Pane(id: paneId)
            }
        }
    }
}

struct ServerSetupView: View {
    @Environment(AppModel.self) private var model
    @State private var urlText = "https://tmux.122990.xyz"
    @State private var credential = ""
    @State private var usesToken = true
    @State private var error: String?
    @State private var busy = false

    var body: some View {
        NavigationStack {
            Form {
                Section("服务器") {
                    TextField("https://…", text: $urlText)
                        .keyboardType(.URL)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                }
                Section {
                    Picker("凭据类型", selection: $usesToken) {
                        Text("API token").tag(true)
                        Text("登录密码").tag(false)
                    }
                    SecureField(usesToken ? "服务端 .env 里的 api_token" : "TmuxWeb 登录密码",
                                text: $credential)
                } footer: {
                    Text(usesToken
                         ? "推荐。token 长期有效，存入 Keychain；WebSocket 连接前自动换 session cookie。"
                         : "兜底方案。cookie 7 天过期，过期后需重新输入密码。")
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
                Section {
                    Button(busy ? "连接中…" : "连接") { connect() }
                        .disabled(busy || credential.isEmpty)
                }
            }
            .navigationTitle("TmuxWeb")
        }
    }

    private func connect() {
        guard let url = URL(string: urlText.trimmingCharacters(in: .whitespaces)),
              url.host != nil else {
            error = "服务器地址无效"
            return
        }
        busy = true
        error = nil
        Task {
            do {
                try await model.configure(ServerConfig(
                    baseURL: url, credential: credential, usesToken: usesToken))
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }
}

struct PaneListView: View {
    @Environment(AppModel.self) private var model
    let client: APIClient
    @State private var hosts: [Host] = []
    @State private var statuses: [String: PaneStatus] = [:]
    @State private var needsCount = 0
    @State private var error: String?
    @State private var search = ""
    @State private var showNewSession = false
    @State private var gridPane: Pane?

    private var allPanes: [Pane] { hosts.flatMap { $0.panes ?? [] } }

    private func openPaneById(_ paneId: String) {
        gridPane = allPanes.first(where: { $0.id == paneId }) ?? Pane(id: paneId)
    }

    var body: some View {
        NavigationStack {
            List {
                if let error {
                    Text(error).foregroundStyle(.red)
                }
                ForEach(filteredHosts) { host in
                    Section {
                        ForEach(host.panes ?? []) { pane in
                            NavigationLink(value: pane) {
                                PaneRow(pane: pane, status: statuses[pane.id])
                            }
                        }
                    } header: {
                        HStack {
                            Text(host.displayName)
                            if !host.isOnline {
                                Text("离线").foregroundStyle(.orange)
                            }
                        }
                    }
                }
            }
            .navigationTitle("TmuxWeb")
            .searchable(text: $search, prompt: "编号 / 标题 / 路径")
            .navigationDestination(for: Pane.self) { pane in
                PaneDetailView(client: client, pane: pane)
            }
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Menu {
                        Button {
                            showNewSession = true
                        } label: {
                            Label("新建会话", systemImage: "plus")
                        }
                        NavigationLink {
                            SharesView(api: client)
                        } label: {
                            Label("分享链接", systemImage: "link")
                        }
                        NavigationLink {
                            NeedsYouView(client: client)
                        } label: {
                            Label("待处理", systemImage: "bell")
                        }
                        NavigationLink {
                            BotsView(api: client, hosts: hosts, onOpenPane: openPaneById)
                        } label: {
                            Label("Bots", systemImage: "person.2")
                        }
                        NavigationLink {
                            GridView(client: client, panes: allPanes) { pane in
                                gridPane = pane
                            }
                        } label: {
                            Label("网格", systemImage: "square.grid.2x2")
                        }
                        NavigationLink {
                            ProjectsView(api: client, panes: allPanes, onOpenPane: openPaneById)
                        } label: {
                            Label("项目", systemImage: "folder.badge.gearshape")
                        }
                        NavigationLink {
                            DSHListView(api: client)
                        } label: {
                            Label("结构化聊天", systemImage: "bubble.left.and.bubble.right")
                        }
                        NavigationLink {
                            AdminView(api: client)
                        } label: {
                            Label("主机与系统", systemImage: "server.rack")
                        }
                    } label: {
                        Image(systemName: "ellipsis.circle")
                            .badge(needsCount)
                    }
                }
            }
            .sheet(isPresented: $showNewSession) {
                NavigationStack {
                    NewSessionView(api: client, hosts: hosts) { _ in
                        showNewSession = false
                        Task { await load(refresh: true) }
                    }
                    .navigationTitle("新建会话")
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("取消") { showNewSession = false }
                        }
                    }
                }
            }
            .sheet(item: $gridPane) { pane in
                NavigationStack {
                    PaneDetailView(client: client, pane: pane)
                        .toolbar {
                            ToolbarItem(placement: .topBarLeading) {
                                Button("关闭") { gridPane = nil }
                            }
                        }
                }
            }
            .refreshable { await load(refresh: true) }
            .task { await poll() }
            .task { await pollStatuses() }
        }
    }

    private var filteredHosts: [Host] {
        guard !search.isEmpty else { return hosts }
        let q = search.lowercased()
        return hosts.compactMap { host in
            var copy = host
            copy.panes = (host.panes ?? []).filter { pane in
                [pane.displayTitle, pane.path ?? "", pane.provider ?? "",
                 pane.number.map { "#\($0)" } ?? ""]
                    .contains { $0.lowercased().contains(q) }
            }
            return (copy.panes?.isEmpty ?? true) ? nil : copy
        }
    }

    private func load(refresh: Bool = false) async {
        do {
            hosts = try await client.hosts(refresh: refresh)
            needsCount = (try? await client.needsYouCount()) ?? needsCount
            error = nil
        } catch APIError.unauthorized {
            model.signOut()
        } catch {
            self.error = error.localizedDescription
        }
    }

    /// Sidebar refresh cadence mirrors the web console (20s sweep);
    /// needs-you count rides along. Push replaces this once the
    /// server grows a device-token endpoint (CONTRACT.md).
    private func poll() async {
        await load()
        while !Task.isCancelled {
            try? await Task.sleep(for: .seconds(20))
            await load()
        }
    }

    /// Status sweep is cache-backed server-side, so 9s is cheap and
    /// keeps busy / needs-input dots fresher than the 20s host sweep.
    private func pollStatuses() async {
        while !Task.isCancelled {
            if let rows = try? await client.paneStatuses() {
                statuses = Dictionary(rows.map { ($0.id, $0) },
                                      uniquingKeysWith: { _, last in last })
            }
            try? await Task.sleep(for: .seconds(9))
        }
    }
}

struct PaneRow: View {
    let pane: Pane
    var status: PaneStatus?

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 6) {
                Circle()
                    .fill(statusColor)
                    .frame(width: 8, height: 8)
                    .accessibilityLabel(statusLabel)
                if let n = pane.number {
                    Text("#\(n)").font(.caption.monospaced()).foregroundStyle(.secondary)
                }
                Text(pane.displayTitle).lineLimit(1)
                if let provider = pane.provider {
                    Text(provider)
                        .font(.caption2)
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(.quaternary, in: Capsule())
                }
                if status?.needsInput == true {
                    Text("待作答")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(.orange, in: Capsule())
                }
            }
            if let path = pane.path {
                Text(path).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
        }
    }

    private var statusColor: Color {
        if status?.needsInput == true { return .orange }
        if status?.isBusy == true { return .blue }
        return .gray.opacity(0.5)
    }

    private var statusLabel: String {
        if status?.needsInput == true { return "待作答" }
        if status?.isBusy == true { return "忙碌" }
        return "空闲"
    }
}

struct PaneDetailView: View {
    let client: APIClient
    let pane: Pane
    @State private var tab: Tab
    @State private var showFiles = false
    @State private var showModels = false
    @State private var showShares = false
    @State private var showActions = false
    @State private var showGit = false

    enum Tab { case chat, terminal }

    init(client: APIClient, pane: Pane) {
        self.client = client
        self.pane = pane
        _tab = State(initialValue: pane.hasChat ? .chat : .terminal)
    }

    var body: some View {
        Group {
            switch tab {
            case .chat: ChatView(client: client, pane: pane)
            case .terminal: TerminalScreen(client: client, pane: pane)
            }
        }
        .navigationTitle(pane.displayTitle)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .principal) {
                Picker("", selection: $tab) {
                    Text("Chat").tag(Tab.chat)
                    Text("终端").tag(Tab.terminal)
                }
                .pickerStyle(.segmented)
                .frame(width: 160)
                .disabled(!pane.hasChat && tab == .terminal)
            }
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    Button { showFiles = true } label: {
                        Label("文件", systemImage: "folder")
                    }
                    Button { showModels = true } label: {
                        Label("模型", systemImage: "cpu")
                    }
                    Button { showShares = true } label: {
                        Label("分享", systemImage: "link")
                    }
                    Button { showActions = true } label: {
                        Label("窗格管理", systemImage: "slider.horizontal.3")
                    }
                    Button { showGit = true } label: {
                        Label("Git", systemImage: "arrow.triangle.branch")
                    }
                } label: {
                    Image(systemName: "ellipsis.circle")
                }
            }
        }
        .sheet(isPresented: $showFiles) {
            NavigationStack {
                FilesView(client: client, pane: pane)
                    .navigationTitle("文件")
                    .toolbar { closeButton { showFiles = false } }
            }
        }
        .sheet(isPresented: $showModels) {
            NavigationStack {
                ModelPickerView(client: client, pane: pane)
                    .navigationTitle("模型")
                    .toolbar { closeButton { showModels = false } }
            }
        }
        .sheet(isPresented: $showShares) {
            NavigationStack {
                SharesView(api: client, paneId: pane.id)
                    .navigationTitle("分享链接")
                    .toolbar { closeButton { showShares = false } }
            }
        }
        .sheet(isPresented: $showActions) {
            NavigationStack {
                PaneActionsView(api: client, pane: pane) { showActions = false }
                    .navigationTitle("窗格管理")
                    .toolbar { closeButton { showActions = false } }
            }
        }
        .sheet(isPresented: $showGit) {
            NavigationStack {
                GitView(client: client, pane: pane)
                    .navigationTitle("Git")
                    .toolbar { closeButton { showGit = false } }
            }
        }
        .task { try? await client.reportRecent(pane: pane.id) }
    }

    @ToolbarContentBuilder
    private func closeButton(_ action: @escaping () -> Void) -> some ToolbarContent {
        ToolbarItem(placement: .topBarLeading) {
            Button("关闭", action: action)
        }
    }
}
