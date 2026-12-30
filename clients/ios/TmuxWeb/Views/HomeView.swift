import SwiftUI

/// Home tab: stats, favorites, recent panes, note cards.
/// Opening a pane is the integrator's job via `onOpenPane`
/// (pane id string, host-scoped like `%12` / `host~%12`).
struct HomeView: View {
    let api: APIClient
    var onOpenPane: (String) -> Void

    @State private var home: HomeResponse?
    @State private var error: String?
    @State private var showingNewCard = false
    @AppStorage("homeFavoritesOpen") private var favoritesOpen = true
    @AppStorage("homeRecentOpen") private var recentOpen = true
    @AppStorage("homeCardsOpen") private var cardsOpen = true

    private func sectionHeader(_ title: String, count: Int,
                               open: Binding<Bool>) -> some View {
        Button {
            withAnimation(.easeInOut(duration: 0.2)) { open.wrappedValue.toggle() }
        } label: {
            HStack(spacing: 4) {
                Text(title)
                Text("\(count)").foregroundStyle(.tertiary)
                Image(systemName: "chevron.right")
                    .font(.caption2.weight(.semibold))
                    .rotationEffect(.degrees(open.wrappedValue ? 90 : 0))
                Spacer()
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(title)，\(open.wrappedValue ? "已展开，点击折叠" : "已折叠，点击展开")")
    }

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red)
            }
            if let stats = home?.stats {
                Section {
                    HStack(spacing: 8) {
                        statItem("pane", stats.panes)
                        statItem("忙碌", stats.busy, accent: (stats.busy ?? 0) > 0)
                        statItem("空闲", stats.idle)
                        statItem("收藏", stats.favorites)
                        statItem("卡片", stats.cards)
                    }
                    .listRowInsets(EdgeInsets(top: 4, leading: 16,
                                              bottom: 4, trailing: 16))
                    .listRowBackground(Color.clear)
                }
            }
            callsSection
            cardsSection
            favoritesSection
            recentSection
        }
        .navigationTitle("主页")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            twCompactItem(placement: .topBarTrailing) {
                Button {
                    showingNewCard = true
                } label: {
                    CompactBarIcon(systemName: "plus")
                }
                .accessibilityLabel("新建卡片")
            }
        }
        .sheet(isPresented: $showingNewCard) {
            NewCardView(api: api) { await load() }
        }
        .sheet(item: $selectedCard) { card in
            NavigationStack {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        Text(card.title ?? "动态").font(.title2.bold())
                        cardProgress(card)
                        MarkdownView(text: card.body ?? "")
                        if let pane = card.paneId, !pane.isEmpty {
                            Button("打开会话") {
                                selectedCard = nil
                                open(pane)
                            }.buttonStyle(.bordered)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading).padding()
                }
                .navigationTitle(card.kindLabel)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("完成") { selectedCard = nil }
                    }
                }
            }
        }
        .listSectionSpacing(16)
        .contentMargins(.bottom, 96, for: .scrollContent)
        .refreshable { await load() }
        .task { await load() }
    }

    private func statItem(_ label: String, _ value: Int?,
                          accent: Bool = false) -> some View {
        VStack(spacing: 2) {
            Text(value.map(String.init) ?? "–")
                .font(.title3.weight(.semibold).monospacedDigit())
                .foregroundStyle(accent ? Color.accentColor : Color.primary)
            Text(label).font(.caption2).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 10)
        .background(Color.twSecondaryGroupedBackground,
                    in: RoundedRectangle(cornerRadius: 12))
    }

    /// Preview snippets come from agent transcripts; strip
    /// Markdown markers so **bold** / `code` / # headings do
    /// not render raw in the summary rows.
    static func plainPreview(_ text: String) -> String {
        // Rows show 2-3 lines; never regex the whole preview.
        var out = String(text.prefix(300))
        for marker in ["**", "__", "`", "~~"] {
            out = out.replacingOccurrences(of: marker, with: "")
        }
        out = out.replacingOccurrences(
            of: "(?m)^#{1,6}\\s+|\\s#{2,6}\\s", with: " ",
            options: .regularExpression)
        out = out.replacingOccurrences(
            of: "\\[([^\\]]+)\\]\\([^)]*\\)", with: "$1",
            options: .regularExpression)
        return out.replacingOccurrences(of: "[x] ", with: "✓ ")
            .replacingOccurrences(of: "[X] ", with: "✓ ")
            .replacingOccurrences(of: "[ ] ", with: "○ ")
    }

    @ViewBuilder
    private var favoritesSection: some View {
        let favorites = home?.favorites ?? []
        Section {
            if favoritesOpen {
            if favorites.isEmpty {
                Text("暂无收藏").foregroundStyle(.secondary)
            }
            ForEach(favorites) { fav in
                Button {
                    open(fav.pane)
                } label: {
                    FavoriteRow(favorite: fav)
                }
                .buttonStyle(.plain)
                .swipeActions(edge: .trailing) {
                    Button(role: .destructive) {
                        Task { await removeFavorite(fav) }
                    } label: {
                        Label("取消收藏", systemImage: "star.slash")
                    }
                }
            }
            }
        } header: {
            sectionHeader("收藏", count: favorites.count, open: $favoritesOpen)
        }
    }

    @ViewBuilder
    private var recentSection: some View {
        let recent = home?.recent ?? []
        Section {
            if recentOpen {
            if recent.isEmpty {
                Text("暂无最近访问").foregroundStyle(.secondary)
            }
            ForEach(recent) { item in
                Button {
                    open(item.pane)
                } label: {
                    HStack(spacing: 10) {
                        Text(item.displayTitle)
                            .font(.system(size: 15, weight: .medium))
                            .lineLimit(1)
                        Spacer(minLength: 8)
                        if item.pinned == true {
                            Image(systemName: "pin.fill")
                                .font(.system(size: 9))
                                .foregroundStyle(.tertiary)
                        }
                        Text([item.number.map { "#\($0)" },
                              item.visitedAt.map { Self.relativeTime($0) }]
                            .compactMap { $0 }.joined(separator: " · "))
                            .font(.caption2).foregroundStyle(.tertiary)
                            .lineLimit(1)
                    }
                    .padding(.vertical, 2)
                }
                .buttonStyle(.plain)
                .swipeActions(edge: .leading) {
                    Button {
                        Task { await togglePin(item) }
                    } label: {
                        Label(item.pinned == true ? "取消置顶" : "置顶",
                              systemImage: item.pinned == true ? "pin.slash" : "pin")
                    }
                    .tint(.orange)
                }
            }
            }
        } header: {
            sectionHeader("最近", count: recent.count, open: $recentOpen)
        }
    }

    @State private var callsOpen = false

    @ViewBuilder
    private var callsSection: some View {
        if let calls = home?.mcp_calls, !calls.isEmpty {
            Section {
                DisclosureGroup(isExpanded: $callsOpen) {
                    ForEach(calls) { call in
                        Button {
                            if !call.pane.isEmpty { open(call.pane) }
                        } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("\(call.sender) → \(call.target)").font(.subheadline.weight(.medium))
                                Text("\(call.tool) · \(call.label)").font(.caption)
                                Text(Date(timeIntervalSince1970: call.created)
                                    .formatted(date: .numeric, time: .standard))
                                    .font(.caption2).foregroundStyle(.secondary)
                            }
                        }.buttonStyle(.plain).disabled(call.pane.isEmpty)
                    }
                } label: {
                    Label("MCP 调用 · 近 24 小时 · \(calls.count)", systemImage: "terminal")
                        .font(.subheadline.weight(.medium))
                }
            }
        }
    }

    @State private var expandedGroups: Set<String> = []
    @State private var selectedCard: HomeCard?
    @State private var undoToken: String?
    @State private var changingCards = false
    @State private var loadID = UUID()

    @ViewBuilder
    private var cardsSection: some View {
        let cards = home?.cards ?? []
        let index = Dictionary(cards.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        Section {
            if let token = undoToken {
                HStack {
                    Text("已清空卡片").foregroundStyle(.secondary)
                    Spacer()
                    Button("撤销") { Task { await changeCards(ids: [], undo: token) } }
                        .disabled(changingCards)
                }
                .task(id: token) {
                    try? await Task.sleep(for: .seconds(15))
                    if !Task.isCancelled && undoToken == token { undoToken = nil }
                }
            }
            if cardsOpen {
                if let groups = home?.activity, !groups.isEmpty {
                    ForEach(groups) { group in
                        activityGroup(group, index: index)
                    }
                } else if cards.isEmpty {
                    Text("暂无动态").foregroundStyle(.secondary)
                } else {
                    ForEach(cards) { card in cardRow(card) }
                }
            }
        } header: {
            HStack(spacing: 8) {
                sectionHeader("动态", count: home?.activity?.count ?? cards.count, open: $cardsOpen)
                if home?.activity != nil && !cards.isEmpty {
                    Button {
                        let ids = cards.map(\.id)
                        Task { await changeCards(ids: ids, undo: nil) }
                    } label: {
                        Label("清空卡片", systemImage: "trash")
                            .font(.footnote).fixedSize(horizontal: false, vertical: true)
                    }
                    .buttonStyle(.borderless)
                    .disabled(changingCards)
                    .layoutPriority(1)
                }
            }
        }
    }

    @ViewBuilder
    private func activityGroup(_ group: HomeActivity, index: [String: HomeCard]) -> some View {
        let posts = group.ids.compactMap { index[$0] }
        if group.members == nil, posts.count == 1, let first = posts.first {
            cardRow(first)
        } else {
            DisclosureGroup(isExpanded: Binding(
                get: { expandedGroups.contains(group.id) },
                set: { open in
                    if open { expandedGroups.insert(group.id) }
                    else { expandedGroups.remove(group.id) }
                }
            )) {
                Button(role: .destructive) {
                    let project = group.id.hasPrefix("project:") ? group.name : nil
                    Task { await changeCards(ids: group.ids, undo: nil, project: project) }
                } label: {
                    Label("清空本组 · \(group.ids.count)", systemImage: "trash").font(.footnote)
                }.buttonStyle(.borderless).disabled(changingCards)
                ForEach(group.members ?? []) { member in
                    Button { open(member.id) } label: {
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(member.title).lineLimit(1)
                                Text([member.host, member.ref].filter { !$0.isEmpty }.joined(separator: " · "))
                                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                            }
                            Spacer()
                            Text(member.label).font(.caption).foregroundStyle(member.tint)
                                .fixedSize()
                        }
                    }.buttonStyle(.plain)
                }
                ForEach(posts) { card in cardRow(card, compact: true) }
            } label: {
                HStack(alignment: .top, spacing: 12) {
                    Image(systemName: group.name == nil ? "bell" : (group.id.hasPrefix("session:") ? "bubble.left" : "folder"))
                        .foregroundStyle(group.name == nil ? Color.orange : Color.accentColor)
                        .frame(width: 34, height: 34)
                        .background(.quaternary, in: RoundedRectangle(cornerRadius: 11))
                    VStack(alignment: .leading, spacing: 5) {
                        Text(group.name ?? posts.first?.title ?? "提醒").font(.headline).lineLimit(2)
                        Text(group.caption).font(.caption).foregroundStyle(.secondary)
                        if let first = posts.first {
                            Text(group.name == nil ? Self.plainPreview(first.body ?? "") : (first.title ?? ""))
                                .font(.subheadline).foregroundStyle(.secondary).lineLimit(2)
                            cardProgress(first)
                        } else if let active = group.members?.first, ["needs", "busy"].contains(active.status) {
                            Text(active.title).font(.subheadline).foregroundStyle(.secondary).lineLimit(1)
                        }
                    }
                }.padding(.vertical, 5)
            }
        }
    }

    @ViewBuilder
    private func cardProgress(_ card: HomeCard) -> some View {
        if let progress = card.progress, progress.total > 0 {
            HStack {
                ProgressView(value: Double(progress.done), total: Double(progress.total)).tint(.green)
                Text("清单 \(progress.done)/\(progress.total)").font(.caption).foregroundStyle(.secondary)
                    .fixedSize()
            }
            if let next = progress.next, !next.isEmpty {
                Text("下一步 · \(Self.plainPreview(next))").font(.footnote).foregroundStyle(.secondary).lineLimit(2)
            }
        }
    }

    private func cardRow(_ card: HomeCard, compact: Bool = false) -> some View {
        Button {
            Task {
                do {
                    if card.truncated == true { selectedCard = try await api.readHomeCard(id: card.id) }
                    else { selectedCard = card }
                } catch { self.error = error.localizedDescription }
            }
        } label: {
            VStack(alignment: .leading, spacing: 4) {
                HStack {
                    Text(card.kindLabel)
                    if let stamp = card.createdAt.flatMap({ Double($0) }) {
                        Text(Self.relativeTime(stamp))
                    }
                }.font(.caption).foregroundStyle(.secondary)
                Text(card.title ?? "无标题").font(.body.weight(.medium)).lineLimit(2)
                if !compact { cardProgress(card) }
                if let body = card.body, !body.isEmpty {
                    Text(Self.plainPreview(body)).font(.footnote).foregroundStyle(.secondary).lineLimit(2)
                }
            }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .swipeActions {
            Button(role: .destructive) { Task { await deleteCard(card) } } label: {
                Label("删除", systemImage: "trash")
            }
        }
    }

    private func changeCards(ids: [String], undo: String?, project: String? = nil) async {
        guard !changingCards else { return }
        changingCards = true
        defer { changingCards = false }
        do {
            let result = try await api.changeHomeCards(ids: ids, undo: undo, project: project)
            undoToken = result.undo
            await load()
        } catch { self.error = error.localizedDescription }
    }

    // MARK: - actions

    private func open(_ paneId: String) {
        // Report the visit so 最近 stays fresh; don't block opening.
        Task { try? await api.reportRecent(pane: paneId) }
        onOpenPane(paneId)
    }

    private func load() async {
        do {
            let id = UUID()
            loadID = id
            let result = try await api.home()
            guard loadID == id else { return }
            home = result
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func removeFavorite(_ fav: HomeFavorite) async {
        do {
            try await api.removeFavorite(pane: fav.pane)
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func togglePin(_ item: HomeRecent) async {
        do {
            try await api.pinRecent(pane: item.pane,
                                    label: item.label ?? item.title ?? "",
                                    pinned: !(item.pinned ?? false))
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func deleteCard(_ card: HomeCard) async {
        do {
            try await api.deleteCard(id: card.id)
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }

    static func relativeTime(_ epoch: Double) -> String {
        SharedFormat.relative.localizedString(
            for: Date(timeIntervalSince1970: epoch), relativeTo: Date())
    }
}

private struct FavoriteRow: View {
    let favorite: HomeFavorite

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 10) {
                Circle()
                    .fill(statusColor)
                    .frame(width: 7, height: 7)
                Text(favorite.displayTitle)
                    .font(.system(size: 15, weight: .medium))
                    .lineLimit(1)
                if let provider = favorite.provider,
                   !provider.isEmpty {
                    Text(provider)
                        .font(.caption2)
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(.quaternary, in: Capsule())
                }
                if favorite.waiting == true {
                    Text("等待输入")
                        .font(.caption2.weight(.medium))
                        .foregroundStyle(.orange)
                }
                Spacer()
                if let host = favorite.host, !host.isEmpty {
                    Text(host).font(.caption2).foregroundStyle(.tertiary)
                }
            }
            if let preview = favorite.preview?.text, !preview.isEmpty {
                Text(HomeView.plainPreview(preview))
                    .font(.caption).foregroundStyle(.secondary)
                    .lineLimit(2)
            } else if let path = favorite.path, !path.isEmpty {
                Text(path).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            } else if favorite.status == "offline"
                        || favorite.status == "missing"
                        || favorite.status == "dead" {
                Text("pane 已不在，收藏保留")
                    .font(.caption).foregroundStyle(.secondary)
                    .lineLimit(1)
            }
        }
    }

    private var statusColor: Color {
        if favorite.waiting == true { return .orange }
        switch favorite.status {
        case "busy", "running", "working": return .green
        case "idle": return .gray
        case "offline", "dead", "missing": return .red
        default: return .gray
        }
    }
}

private struct NewCardView: View {
    let api: APIClient
    var onCreated: () async -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var title = ""
    @State private var bodyText = ""
    @State private var pane = ""
    @State private var kind = "note"
    @State private var error: String?
    @State private var busy = false

    var body: some View {
        NavigationStack {
            Form {
                Section("卡片") {
                    TextField("标题", text: $title)
                    TextField("内容", text: $bodyText, axis: .vertical)
                        .lineLimit(3...8)
                    TextField("关联 pane（可选，如 %12）", text: $pane)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    Picker("类型", selection: $kind) {
                        Text("笔记").tag("note")
                        Text("任务").tag("task")
                        Text("链接").tag("link")
                    }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("新建卡片")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "创建中…" : "创建") { create() }
                        .disabled(busy || title.trimmingCharacters(
                            in: .whitespaces).isEmpty)
                }
            }
        }
    }

    private func create() {
        busy = true
        error = nil
        Task {
            do {
                let trimmedPane = pane.trimmingCharacters(in: .whitespaces)
                try await api.createCard(
                    title: title, body: bodyText,
                    pane: trimmedPane.isEmpty ? nil : trimmedPane,
                    kind: kind)
                await onCreated()
                dismiss()
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }
}

private extension HomeActivity.Member {
    var label: String {
        ["needs": "待回答", "busy": "运行中", "idle": "空闲", "offline": "离线"][status] ?? "未知"
    }

    var tint: Color {
        if status == "needs" { return .orange }
        if status == "busy" { return .green }
        return .secondary
    }
}
