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
    @State private var contentHits: [String: PaneContentHit] = [:]
    @State private var contentProgress: PaneContentProgress?
    @State private var contentPanes: [String: Pane] = [:]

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
                contentSection
                if isEmpty(result) && !loadingMessages
                    && contentHits.isEmpty
                    && (contentProgress?.finished ?? true) {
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

    /// Pane-content hits from /api/search/pane-content: every pane
    /// whose metadata misses a term is read (cache first, then by
    /// route), web-sidebar style, with live progress.
    @ViewBuilder
    private var contentSection: some View {
        let hits = contentHits.values.sorted {
            (contentPanes[$0.pane]?.number ?? 0)
                > (contentPanes[$1.pane]?.number ?? 0)
        }
        if contentProgress != nil || !hits.isEmpty {
            Section("对话内容") {
                if let progress = contentProgress, !progress.finished {
                    HStack(spacing: 8) {
                        ProgressView()
                        VStack(alignment: .leading, spacing: 1) {
                            Text("\(progress.stage) · 正文 \(progress.done)/\(progress.total)")
                                .font(.caption).foregroundStyle(.secondary)
                            if !progress.routeSummary.isEmpty {
                                Text(progress.routeSummary)
                                    .font(.caption2).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
                ForEach(hits) { hit in
                    Button {
                        open(hit.pane)
                    } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                if let pane = contentPanes[hit.pane] {
                                    if let n = pane.number {
                                        Text("#\(n)").font(.caption.monospaced())
                                            .foregroundStyle(.secondary)
                                    }
                                    Text(pane.displayTitle).lineLimit(1)
                                } else {
                                    Text(hit.pane).lineLimit(1)
                                }
                                Text(hit.sourceLabel)
                                    .font(.caption2)
                                    .padding(.horizontal, 5).padding(.vertical, 1)
                                    .background(.quaternary, in: Capsule())
                                Spacer()
                                if let host = contentPanes[hit.pane]?.hostName {
                                    Text(host).font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                            }
                            if let snippet = hit.snippet {
                                HighlightedSnippet(
                                    snippet: snippet,
                                    terms: PaneContentSearch.terms(from: query))
                            }
                        }
                    }
                    .buttonStyle(.plain)
                }
                if let progress = contentProgress, progress.finished,
                   progress.unread > 0 {
                    Text("\(progress.unread) 个 pane 无法读取")
                        .font(.caption).foregroundStyle(.secondary)
                }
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
            contentHits = [:]
            contentProgress = nil
            return
        }
        try? await Task.sleep(for: .milliseconds(300))
        if Task.isCancelled { return }
        contentHits = [:]
        contentProgress = nil
        async let content: Void = contentSearch(q)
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
        await content
    }

    private func contentSearch(_ q: String) async {
        let terms = PaneContentSearch.terms(from: q)
        guard !terms.isEmpty,
              let hosts = try? await api.hosts(refresh: false) else { return }
        if Task.isCancelled || q != query.trimmingCharacters(in: .whitespaces) {
            return
        }
        contentPanes = Dictionary(
            hosts.flatMap { host in
                (host.panes ?? []).map { pane -> (String, Pane) in
                    var copy = pane
                    if copy.hostName == nil { copy.hostName = host.displayName }
                    return (pane.id, copy)
                }
            },
            uniquingKeysWith: { first, _ in first })
        let candidates = PaneContentSearch.candidates(hosts: hosts, terms: terms)
        guard !candidates.isEmpty else { return }
        await api.runPaneContentSearch(candidates: candidates) { progress, hits in
            guard q == query.trimmingCharacters(in: .whitespaces) else { return }
            contentProgress = progress
            contentHits = hits
        }
    }
}
