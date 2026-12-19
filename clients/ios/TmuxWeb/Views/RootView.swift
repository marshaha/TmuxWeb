import SwiftUI

struct RootView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        if let client = model.client {
            PaneListView(client: client)
        } else {
            ServerSetupView()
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
    @State private var needsCount = 0
    @State private var error: String?
    @State private var search = ""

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
                                PaneRow(pane: pane)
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
                    NavigationLink {
                        NeedsYouView(client: client)
                    } label: {
                        Label("待处理", systemImage: "bell")
                            .badge(needsCount)
                    }
                }
                ToolbarItem(placement: .topBarLeading) {
                    Menu {
                        if let v = model.serverVersion {
                            Text("服务器 \(v)")
                        }
                        Button("退出登录", role: .destructive) { model.signOut() }
                    } label: {
                        Image(systemName: "gearshape")
                    }
                }
            }
            .refreshable { await load(refresh: true) }
            .task { await poll() }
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
}

struct PaneRow: View {
    let pane: Pane

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 6) {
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
            }
            if let path = pane.path {
                Text(path).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
        }
    }
}

struct PaneDetailView: View {
    let client: APIClient
    let pane: Pane
    @State private var tab: Tab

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
        }
    }
}
