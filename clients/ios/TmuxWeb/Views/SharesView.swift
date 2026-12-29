import SwiftUI
import UIKit

/// Share links: list, create (auto slug + expiry picker), manage
/// (permissions / extend / password / open), stop, delete, copy.
/// Pass `paneId` when opened from a pane to prefill creation.
struct SharesView: View {
    let api: APIClient
    var paneId: String?

    @State private var shares: [ShareItem] = []
    @State private var error: String?
    @State private var showingCreate = false
    @State private var copiedId: String?
    @State private var managing: ShareItem?

    init(api: APIClient, paneId: String? = nil) {
        self.api = api
        self.paneId = paneId
    }

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red)
            }
            if shares.isEmpty {
                Text("暂无分享链接").foregroundStyle(.secondary)
            }
            ForEach(shares) { share in
                Button {
                    managing = share
                } label: {
                    ShareRow(share: share, copied: copiedId == share.id)
                }
                .buttonStyle(.plain)
                .swipeActions(edge: .trailing) {
                    Button(role: .destructive) {
                        Task { await delete(share) }
                    } label: {
                        Label("删除", systemImage: "trash")
                    }
                    if share.isActive {
                        Button {
                            Task { await stop(share) }
                        } label: {
                            Label("停用", systemImage: "pause.circle")
                        }
                        .tint(.orange)
                    }
                }
                .swipeActions(edge: .leading) {
                    if let url = absoluteURL(share) {
                        Button {
                            UIPasteboard.general.string = url
                            copiedId = share.id
                        } label: {
                            Label("复制链接", systemImage: "doc.on.doc")
                        }
                        .tint(.blue)
                    }
                }
                .contextMenu {
                    if let url = absoluteURL(share) {
                        Button {
                            UIPasteboard.general.string = url
                            copiedId = share.id
                        } label: {
                            Label("复制链接", systemImage: "doc.on.doc")
                        }
                        ShareLink(item: url) {
                            Label("分享…", systemImage: "square.and.arrow.up")
                        }
                        if let link = URL(string: url) {
                            Link(destination: link) {
                                Label("在 Safari 打开", systemImage: "safari")
                            }
                        }
                    }
                    Button {
                        managing = share
                    } label: {
                        Label("管理…", systemImage: "slider.horizontal.3")
                    }
                }
            }
        }
        .navigationTitle("分享")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    showingCreate = true
                } label: {
                    Label("新建分享", systemImage: "plus")
                }
            }
        }
        .sheet(isPresented: $showingCreate) {
            NewShareView(api: api, paneId: paneId ?? "") { await load() }
        }
        .sheet(item: $managing) { share in
            ShareManageView(api: api, share: share) { await load() }
        }
        .refreshable { await load() }
        .task { await load() }
    }

    private func absoluteURL(_ share: ShareItem) -> String? {
        api.absoluteShareURL(share.url, slug: share.slug)
    }

    private func load() async {
        do {
            shares = try await api.shares()
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func stop(_ share: ShareItem) async {
        do {
            try await api.stopShare(id: share.id)
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func delete(_ share: ShareItem) async {
        do {
            try await api.deleteShare(id: share.id)
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }
}

private struct ShareRow: View {
    let share: ShareItem
    let copied: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                Circle()
                    .fill(statusColor)
                    .frame(width: 8, height: 8)
                Text(share.displayTitle).lineLimit(1)
                if share.passwordProtected == true {
                    Image(systemName: "lock.fill")
                        .font(.caption2).foregroundStyle(.secondary)
                }
                Spacer()
                Text(share.statusLabel)
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 6).padding(.vertical, 2)
                    .background(statusColor, in: Capsule())
            }
            if let slug = share.slug {
                Text("/share/\(slug)").font(.caption.monospaced())
                    .foregroundStyle(.secondary).lineLimit(1)
            }
            HStack(spacing: 8) {
                if let paneId = share.paneId {
                    Text(paneId).font(.caption2).foregroundStyle(.secondary)
                }
                if share.allowInput == true { tag("可输入") }
                if share.allowTerminal == true { tag("终端") }
                if share.allowModelSwitch == true { tag("可切模型") }
                if copied {
                    Text("已复制").font(.caption2).foregroundStyle(.blue)
                }
                Spacer()
                if let expires = share.expiresAt, !expires.isEmpty {
                    Text("到期 \(Self.formatDate(expires))")
                        .font(.caption2).foregroundStyle(.secondary)
                }
            }
        }
        .contentShape(Rectangle())
    }

    private var statusColor: Color {
        switch share.statusKind {
        case "active", "online": return .green
        case "expired": return .orange
        default: return .gray
        }
    }

    private func tag(_ text: String) -> some View {
        Text(text)
            .font(.caption2)
            .padding(.horizontal, 5).padding(.vertical, 1)
            .background(.quaternary, in: Capsule())
    }

    /// expires_at may be epoch seconds or an ISO string.
    static func formatDate(_ raw: String) -> String {
        if let epoch = Double(raw) {
            let date = Date(timeIntervalSince1970: epoch)
            return date.formatted(date: .abbreviated, time: .shortened)
        }
        return raw
    }
}

// MARK: - create

/// Expiry choices in seconds (server range 300 … 90 days).
private let shareExpiryChoices: [(label: String, seconds: Int)] = [
    ("1 小时", 3600),
    ("1 天", 86400),
    ("7 天", 604800),
    ("30 天", 2592000),
    ("90 天", 7776000),
]

/// Random readable slug: word-word-NNNN, always matching
/// ^[a-z0-9][a-z0-9-]{2,47}$.
func generateShareSlug() -> String {
    let words = ["amber", "birch", "cedar", "delta", "ember", "fjord",
                 "glade", "harbor", "iris", "juniper", "keel", "lumen",
                 "maple", "north", "onyx", "pine", "quartz", "ridge",
                 "solar", "tide", "umber", "vale", "willow", "yonder",
                 "zephyr", "orbit", "pixel", "comet", "drift", "echo"]
    let a = words.randomElement() ?? "share"
    let b = words.randomElement() ?? "link"
    let n = Int.random(in: 1000...9999)
    return "\(a)-\(b)-\(n)"
}

func isValidShareSlug(_ slug: String) -> Bool {
    slug.range(of: "^[a-z0-9][a-z0-9-]{2,47}$",
               options: .regularExpression) != nil
}

/// One shareable pane with its precomputed search haystack
/// (built once on load, not per keystroke — performance).
private struct SharePaneEntry: Identifiable {
    let pane: Pane
    let hostName: String
    let haystack: String
    var id: String { pane.id }
    var subtitle: String {
        [hostName, pane.session, pane.path]
            .compactMap { $0 }
            .filter { !$0.isEmpty }
            .joined(separator: " · ")
    }
}

private struct NewShareView: View {
    let api: APIClient
    var onCreated: () async -> Void

    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    @State private var paneId: String
    @State private var slug = generateShareSlug()
    @State private var password = ""
    @State private var expiresSeconds = 604800
    @State private var allowInput = true
    @State private var allowModelSwitch = false
    @State private var allowTerminal = false
    @State private var error: String?
    @State private var busy = false
    @State private var paneQuery = ""
    @State private var paneEntries: [SharePaneEntry] = []
    @State private var panesLoaded = false
    @State private var created: CreatedShare?
    @State private var copied = false

    init(api: APIClient, paneId: String, onCreated: @escaping () async -> Void) {
        self.api = api
        self.onCreated = onCreated
        _paneId = State(initialValue: paneId)
    }

    private var slugValid: Bool {
        isValidShareSlug(slug.trimmingCharacters(in: .whitespaces))
    }

    var body: some View {
        NavigationStack {
            Form {
                if let created {
                    Section("分享已创建") {
                        if let url = created.absoluteURL {
                            Text(url)
                                .font(.callout.monospaced())
                                .textSelection(.enabled)
                            Button {
                                UIPasteboard.general.string = url
                                copied = true
                            } label: {
                                Label(copied ? "已复制" : "复制链接",
                                      systemImage: copied ? "checkmark" : "doc.on.doc")
                            }
                            ShareLink(item: url) {
                                Label("分享…", systemImage: "square.and.arrow.up")
                            }
                            Button {
                                if let link = URL(string: url) {
                                    openURL(link)
                                }
                            } label: {
                                Label("在 Safari 打开", systemImage: "safari")
                            }
                        }
                        if let expires = created.expiresAt {
                            LabeledContent("到期",
                                           value: ShareRow.formatDate(expires))
                        }
                    }
                } else {
                    Section("分享对象") {
                        // Search-filter picker reusing the
                        // sidebar search syntax (user
                        // 2026-12-29: 复用搜索筛选功能):
                        // multi-word AND, #N exact number,
                        // phrase/wildcard, 简繁 variants —
                        // PaneContentSearch terms/matches over
                        // the same haystack as the sidebar.
                        TextField("搜索 pane（编号 / 标题 / 路径 / 主机）",
                                  text: $paneQuery)
                            .autocorrectionDisabled()
                            .textInputAutocapitalization(.never)
                        if !paneId.isEmpty {
                            LabeledContent("已选", value: selectedLabel)
                                .font(.footnote)
                        }
                        ForEach(filteredEntries.prefix(50)) { entry in
                            Button {
                                paneId = entry.pane.id
                            } label: {
                                HStack(spacing: 6) {
                                    if let n = entry.pane.number {
                                        Text("#\(n)")
                                            .font(.caption.monospaced())
                                            .foregroundStyle(.secondary)
                                    }
                                    VStack(alignment: .leading,
                                           spacing: 1) {
                                        Text(entry.pane.displayTitle)
                                            .lineLimit(1)
                                        Text(entry.subtitle)
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                            .lineLimit(1)
                                    }
                                    Spacer()
                                    if paneId == entry.pane.id {
                                        Image(systemName: "checkmark")
                                            .foregroundStyle(Color.accentColor)
                                    }
                                }
                            }
                            .buttonStyle(.plain)
                        }
                        if panesLoaded && filteredEntries.isEmpty {
                            Text("无匹配 pane")
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        }
                        if filteredEntries.count > 50 {
                            Text("共 \(filteredEntries.count) 个，只显示前 50 个，继续输入缩小范围")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        HStack {
                            TextField("slug", text: $slug)
                                .autocorrectionDisabled()
                                .textInputAutocapitalization(.never)
                                .font(.body.monospaced())
                            Button {
                                slug = generateShareSlug()
                            } label: {
                                Image(systemName: "arrow.clockwise")
                            }
                            .accessibilityLabel("重新生成 slug")
                        }
                        if !slugValid {
                            Text("slug 须为 3–48 位小写字母、数字或连字符，且以字母/数字开头")
                                .font(.caption).foregroundStyle(.red)
                        }
                    }
                    Section("访问控制") {
                        SecureField("访问密码（可选）", text: $password)
                        Picker("有效期", selection: $expiresSeconds) {
                            ForEach(shareExpiryChoices, id: \.seconds) { choice in
                                Text(choice.label).tag(choice.seconds)
                            }
                        }
                        Toggle("允许输入", isOn: $allowInput)
                        Toggle("允许切换模型", isOn: $allowModelSwitch)
                        Toggle("允许终端", isOn: $allowTerminal)
                    }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .task { await loadPanes() }
            .navigationTitle("新建分享")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(created == nil ? "取消" : "完成") { dismiss() }
                }
                if created == nil {
                    ToolbarItem(placement: .confirmationAction) {
                        Button(busy ? "创建中…" : "创建") { create() }
                            .disabled(busy || !slugValid
                                      || paneId.trimmingCharacters(
                                          in: .whitespaces).isEmpty)
                    }
                }
            }
        }
    }

    private var filteredEntries: [SharePaneEntry] {
        let terms = PaneContentSearch.terms(from: paneQuery)
        guard !terms.isEmpty else { return paneEntries }
        return paneEntries.filter { entry in
            terms.allSatisfy { term in
                PaneContentSearch.isNumberTerm(term)
                    ? entry.pane.number.map {
                        term == "#\($0)"
                    } ?? false
                    : PaneContentSearch.matches(
                        entry.haystack, terms: [term])
            }
        }
    }

    private var selectedLabel: String {
        if let entry = paneEntries.first(where: {
            $0.pane.id == paneId
        }) {
            let number = entry.pane.number.map { "#\($0) " } ?? ""
            return number + entry.pane.displayTitle
        }
        return paneId
    }

    private func loadPanes() async {
        guard let hosts = try? await api.hosts(refresh: false)
        else { return }
        paneEntries = hosts.flatMap { host in
            (host.panes ?? [])
                .filter { !$0.id.hasPrefix("dsh:") }
                .map { pane in
                    SharePaneEntry(
                        pane: pane, hostName: host.displayName,
                        haystack: PaneContentSearch.haystack(
                            pane: pane, host: host))
                }
        }
        panesLoaded = true
    }

    private func create() {
        busy = true
        error = nil
        Task {
            do {
                let result = try await api.createShare(
                    paneId: paneId.trimmingCharacters(in: .whitespaces),
                    slug: slug.trimmingCharacters(in: .whitespaces),
                    password: password,
                    expiresInSeconds: expiresSeconds,
                    allowInput: allowInput,
                    allowModelSwitch: allowModelSwitch,
                    allowTerminal: allowTerminal)
                created = result
                // Auto-copy so the link is ready to paste anywhere.
                if let url = result.absoluteURL {
                    UIPasteboard.general.string = url
                    copied = true
                }
                await onCreated()
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }
}

// MARK: - manage

private struct ShareManageView: View {
    let api: APIClient
    let share: ShareItem
    var onChanged: () async -> Void

    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    @State private var allowInput: Bool
    @State private var allowModelSwitch: Bool
    @State private var allowTerminal: Bool
    @State private var newPassword = ""
    @State private var error: String?
    @State private var notice: String?
    @State private var busy = false
    @State private var copied = false

    init(api: APIClient, share: ShareItem,
         onChanged: @escaping () async -> Void) {
        self.api = api
        self.share = share
        self.onChanged = onChanged
        _allowInput = State(initialValue: share.allowInput ?? false)
        _allowModelSwitch = State(initialValue: share.allowModelSwitch ?? false)
        _allowTerminal = State(initialValue: share.allowTerminal ?? false)
    }

    private var absoluteURL: String? {
        api.absoluteShareURL(share.url, slug: share.slug)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    HStack(spacing: 6) {
                        Text(share.displayTitle).lineLimit(1)
                        Spacer()
                        Text(share.statusLabel)
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 6).padding(.vertical, 2)
                            .background(statusColor, in: Capsule())
                    }
                    if let url = absoluteURL {
                        Text(url)
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                            .textSelection(.enabled)
                        Button {
                            UIPasteboard.general.string = url
                            copied = true
                        } label: {
                            Label(copied ? "已复制" : "复制链接",
                                  systemImage: copied ? "checkmark" : "doc.on.doc")
                        }
                        ShareLink(item: url) {
                            Label("分享…", systemImage: "square.and.arrow.up")
                        }
                        Button {
                            if let link = URL(string: url) {
                                openURL(link)
                            }
                        } label: {
                            Label("在 Safari 打开", systemImage: "safari")
                        }
                    }
                    if let expires = share.expiresAt, !expires.isEmpty {
                        LabeledContent("到期",
                                       value: ShareRow.formatDate(expires))
                    }
                    LabeledContent("密码",
                                   value: share.passwordProtected == true
                                       ? "已设置" : "未设置")
                }
                Section("权限") {
                    Toggle("允许输入", isOn: $allowInput)
                    Toggle("允许切换模型", isOn: $allowModelSwitch)
                    Toggle("允许终端", isOn: $allowTerminal)
                    Button("保存权限") { savePermissions() }
                        .disabled(busy)
                }
                Section("续期") {
                    ForEach(shareExpiryChoices, id: \.seconds) { choice in
                        Button("延长 \(choice.label)") {
                            extend(seconds: choice.seconds)
                        }
                        .disabled(busy || share.statusKind == "stopped")
                    }
                }
                Section("访问密码") {
                    SecureField("新密码", text: $newPassword)
                    Button("重置密码") { resetPassword() }
                        .disabled(busy || newPassword.isEmpty)
                    if share.passwordProtected == true {
                        Button("取消密码", role: .destructive) {
                            clearPassword()
                        }
                        .disabled(busy)
                    }
                }
                if let notice {
                    Section { Text(notice).foregroundStyle(.green) }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("管理分享")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("完成") { dismiss() }
                }
            }
        }
    }

    private var statusColor: Color {
        switch share.statusKind {
        case "active", "online": return .green
        case "expired": return .orange
        default: return .gray
        }
    }

    private func run(_ action: @escaping () async throws -> String) {
        busy = true
        error = nil
        notice = nil
        Task {
            do {
                notice = try await action()
                await onChanged()
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }

    private func savePermissions() {
        run {
            try await api.updateSharePermissions(
                id: share.id, allowInput: allowInput,
                allowModelSwitch: allowModelSwitch,
                allowTerminal: allowTerminal)
            return "权限已保存"
        }
    }

    private func extend(seconds: Int) {
        run {
            try await api.extendShare(id: share.id, seconds: seconds)
            return "已续期"
        }
    }

    private func resetPassword() {
        let password = newPassword
        run {
            try await api.setSharePassword(id: share.id, password: password)
            newPassword = ""
            return "密码已重置"
        }
    }

    private func clearPassword() {
        run {
            try await api.setSharePassword(id: share.id, password: "")
            return "密码已取消"
        }
    }
}
