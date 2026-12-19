import SwiftUI

/// Global search: hosts / sessions / panes first (messages=0,
/// fast), then message-content hits merged in (messages=1).
/// Opening a pane is the integrator's job via `onOpenPane`.
struct SearchView: View {
    let api: APIClient
    var onOpenPane: (String) -> Void

    @State private var query = ""
    @State private var result: SearchResponse?
    @State private var loadingMessages = false
    @State private var error: String?

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red)
            }
            if query.trimmingCharacters(in: .whitespaces).isEmpty {
                Text("搜索主机、会话、pane 标题/路径，或消息内容")
                    .foregroundStyle(.secondary)
            } else if let result {
                hostsSection(result)
                sessionsSection(result)
                panesSection(result)
                messagesSection(result)
                if isEmpty(result) && !loadingMessages {
                    Text("无结果").foregroundStyle(.secondary)
                }
            }
        }
        .navigationTitle("搜索")
        .searchable(text: $query, prompt: "标题 / 路径 / 消息内容")
        .task(id: query) { await search() }
    }

    private func isEmpty(_ r: SearchResponse) -> Bool {
        (r.hosts?.isEmpty ?? true) && (r.sessions?.isEmpty ?? true)
            && (r.panes?.isEmpty ?? true) && (r.messages?.isEmpty ?? true)
    }

    @ViewBuilder
    private func hostsSection(_ r: SearchResponse) -> some View {
        if let hosts = r.hosts, !hosts.isEmpty {
            Section("主机") {
                ForEach(hosts) { host in
                    HStack {
                        Image(systemName: "server.rack")
                            .foregroundStyle(.secondary)
                        Text(host.name ?? host.id)
                        Spacer()
                        if let panes = host.panes {
                            Text("\(panes) pane")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func sessionsSection(_ r: SearchResponse) -> some View {
        if let sessions = r.sessions, !sessions.isEmpty {
            Section("会话") {
                ForEach(sessions) { session in
                    HStack {
                        Image(systemName: "rectangle.stack")
                            .foregroundStyle(.secondary)
                        Text(session.session ?? "")
                        if let host = session.host {
                            Text(host).font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        if let panes = session.panes {
                            Text("\(panes) pane")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func panesSection(_ r: SearchResponse) -> some View {
        if let panes = r.panes, !panes.isEmpty {
            Section("Pane") {
                ForEach(panes) { hit in
                    Button {
                        open(hit.id)
                    } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                if let n = hit.number {
                                    Text("#\(n)").font(.caption.monospaced())
                                        .foregroundStyle(.secondary)
                                }
                                Text(hit.displayTitle).lineLimit(1)
                                if let provider = hit.provider {
                                    Text(provider)
                                        .font(.caption2)
                                        .padding(.horizontal, 5).padding(.vertical, 1)
                                        .background(.quaternary, in: Capsule())
                                }
                                Spacer()
                                if let host = hit.hostName ?? hit.hostId {
                                    Text(host).font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                            }
                            if let path = hit.path {
                                Text(path).font(.caption)
                                    .foregroundStyle(.secondary).lineLimit(1)
                            }
                            if let match = hit.match, !match.isEmpty {
                                Text(match).font(.caption)
                                    .foregroundStyle(.secondary).lineLimit(2)
                            }
                        }
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    @ViewBuilder
    private func messagesSection(_ r: SearchResponse) -> some View {
        Section("消息") {
            if loadingMessages {
                HStack(spacing: 8) {
                    ProgressView()
                    Text("搜索消息内容…").foregroundStyle(.secondary)
                }
            }
            ForEach(r.messages ?? []) { hit in
                Button {
                    open(hit.pane)
                } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(hit.title ?? hit.session ?? hit.pane)
                                .lineLimit(1)
                            if let role = hit.role {
                                Text(role)
                                    .font(.caption2)
                                    .padding(.horizontal, 5).padding(.vertical, 1)
                                    .background(.quaternary, in: Capsule())
                            }
                            Spacer()
                            if let host = hit.host {
                                Text(host).font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                        }
                        if let snippet = hit.snippet, !snippet.isEmpty {
                            Text(snippet).font(.caption)
                                .foregroundStyle(.secondary).lineLimit(3)
                        }
                    }
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func open(_ paneId: String) {
        Task { try? await api.reportRecent(pane: paneId) }
        onOpenPane(paneId)
    }

    /// Two-stage search with debounce. `.task(id:)` cancels the
    /// previous run when the query changes; stale results are
    /// dropped by re-checking the query after each await.
    private func search() async {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else {
            result = nil
            error = nil
            loadingMessages = false
            return
        }
        try? await Task.sleep(for: .milliseconds(300))
        if Task.isCancelled { return }
        do {
            let fast = try await api.search(query: q, includeMessages: false)
            if Task.isCancelled || q != query.trimmingCharacters(in: .whitespaces) {
                return
            }
            result = fast
            error = nil
            loadingMessages = true
            let full = try await api.search(query: q, includeMessages: true)
            if Task.isCancelled || q != query.trimmingCharacters(in: .whitespaces) {
                return
            }
            // Merge: keep stage-1 structure, take message hits (and
            // any refreshed pane hits) from stage 2.
            var merged = fast
            merged.messages = full.messages
            if let panes = full.panes, !panes.isEmpty { merged.panes = panes }
            result = merged
        } catch {
            if !Task.isCancelled {
                self.error = error.localizedDescription
            }
        }
        loadingMessages = false
    }
}
