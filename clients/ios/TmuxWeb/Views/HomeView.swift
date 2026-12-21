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
            favoritesSection
            recentSection
            cardsSection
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
        var out = text
        for marker in ["**", "__", "`", "~~"] {
            out = out.replacingOccurrences(of: marker, with: "")
        }
        out = out.replacingOccurrences(
            of: "(?m)^#{1,6}\\s+|\\s#{2,6}\\s", with: " ",
            options: .regularExpression)
        out = out.replacingOccurrences(
            of: "\\[([^\\]]+)\\]\\([^)]*\\)", with: "$1",
            options: .regularExpression)
        return out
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

    @ViewBuilder
    private var cardsSection: some View {
        let cards = home?.cards ?? []
        Section {
            if cardsOpen {
            if cards.isEmpty {
                Text("暂无卡片").foregroundStyle(.secondary)
            }
            ForEach(cards) { card in
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Text(card.title ?? "无标题")
                            .font(.system(size: 15, weight: .medium))
                            .lineLimit(1)
                        if let kind = card.kind, !kind.isEmpty {
                            Text(kind)
                                .font(.caption2)
                                .padding(.horizontal, 5).padding(.vertical, 1)
                                .background(.quaternary, in: Capsule())
                        }
                        Spacer()
                        if let paneId = card.paneId, !paneId.isEmpty {
                            Button("打开") { open(paneId) }
                                .font(.caption)
                        }
                    }
                    if let body = card.body, !body.isEmpty {
                        Text(Self.plainPreview(body)).font(.footnote)
                            .foregroundStyle(.secondary)
                            .lineLimit(3)
                    }
                }
                .swipeActions(edge: .trailing) {
                    Button(role: .destructive) {
                        Task { await deleteCard(card) }
                    } label: {
                        Label("删除", systemImage: "trash")
                    }
                }
            }
            }
        } header: {
            sectionHeader("卡片", count: cards.count, open: $cardsOpen)
        }
    }

    // MARK: - actions

    private func open(_ paneId: String) {
        // Report the visit so 最近 stays fresh; don't block opening.
        Task { try? await api.reportRecent(pane: paneId) }
        onOpenPane(paneId)
    }

    private func load() async {
        do {
            home = try await api.home()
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
        let date = Date(timeIntervalSince1970: epoch)
        let formatter = RelativeDateTimeFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.unitsStyle = .abbreviated
        return formatter.localizedString(for: date, relativeTo: Date())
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
