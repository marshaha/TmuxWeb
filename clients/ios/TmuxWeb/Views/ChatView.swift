import SwiftUI
import PhotosUI
import UniformTypeIdentifiers
import UIKit

struct ChatView: View {
    let client: APIClient
    let pane: Pane

    @State private var messages: [ChatMessage] = []
    @State private var signature: String?
    @State private var waiting = false
    @State private var draft = ""
    @State private var error: String?
    @State private var sending = false
    @State private var queueItems: [QueueItem] = []
    @State private var showAnswer = false
    /// Revision/title of the last auto-presented question, so
    /// dismissing the sheet does not immediately reopen it; a new
    /// question (different key) presents again.
    @State private var presentedKey: String?

    // Composer attachments (uploaded at send time).
    @State private var attachments: [PendingAttachment] = []
    @State private var showFileImporter = false
    @State private var photoItems: [PhotosPickerItem] = []

    // Skills / quick phrases / @-delegation.
    @State private var skills: [String] = []
    @State private var skillsLoaded = false
    @State private var showQuick = false
    @State private var delegatePanes: [Pane] = []
    @State private var delegateTarget: Pane?

    // In-chat search + outline.
    @State private var showSearch = false
    @State private var searchQuery = ""
    @State private var searchCursor = 0
    @State private var showOutline = false
    @State private var scrollRequest: String?

    private var draftKey: String { "draft-\(pane.id)" }

    var body: some View {
        ScrollViewReader { proxy in
            VStack(spacing: 0) {
                if showSearch { searchBar(proxy: proxy) }
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        ForEach(messages) { message in
                            MessageRow(client: client, pane: pane, message: message,
                                       highlighted: isSearchHit(message),
                                       onEdit: { draft = $0 })
                                .id(message.id)
                        }
                        if waiting {
                            // waiting=true means the agent is mid-turn
                            // (busy), not that it needs the user.
                            HStack(spacing: 6) {
                                ProgressView().controlSize(.small)
                                Text("忙碌中…无附件发送将自动入队").foregroundStyle(.blue)
                            }
                            .font(.caption)
                        }
                    }
                    .padding()
                }
                .onChange(of: messages.count) {
                    if !showSearch, let last = messages.last {
                        withAnimation { proxy.scrollTo(last.id, anchor: .bottom) }
                    }
                }
                .onChange(of: scrollRequest) {
                    if let target = scrollRequest {
                        withAnimation { proxy.scrollTo(target, anchor: .center) }
                        scrollRequest = nil
                    }
                }
                if let error {
                    Text(error).font(.caption).foregroundStyle(.red)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal)
                }
                if !queueItems.isEmpty { queueBar }
                suggestionBar
                if !attachments.isEmpty { attachmentBar }
                if let delegateTarget { delegateBar(delegateTarget) }
                if showQuick { quickBar }
                composer
            }
        }
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button { showSearch.toggle() } label: {
                    Image(systemName: "magnifyingglass")
                }
                .accessibilityLabel("在对话中搜索")
                Button { showOutline = true } label: {
                    Image(systemName: "list.bullet.indent")
                }
                .accessibilityLabel("用户轮次大纲")
                Button { showAnswer = true } label: {
                    Image(systemName: "questionmark.bubble")
                }
                .accessibilityLabel("检查待作答提问")
            }
        }
        .sheet(isPresented: $showAnswer) {
            PromptCardView(client: client, pane: pane) {
                Task { await refreshQueue() }
            }
        }
        .sheet(isPresented: $showOutline) { outlineSheet }
        .fileImporter(isPresented: $showFileImporter,
                      allowedContentTypes: [.item],
                      allowsMultipleSelection: true) { result in
            if case .success(let urls) = result {
                for url in urls {
                    attachments.append(PendingAttachment(name: url.lastPathComponent,
                                                         fileURL: url))
                }
            }
        }
        .onChange(of: photoItems) {
            let items = photoItems
            photoItems = []
            Task { await addPhotos(items) }
        }
        .onChange(of: draft) {
            UserDefaults.standard.set(draft, forKey: draftKey)
            maybeLoadSuggestions()
        }
        .task {
            if draft.isEmpty {
                draft = UserDefaults.standard.string(forKey: draftKey) ?? ""
            }
        }
        .task { await pollLoop() }
        .task { await pollQueue() }
        .task { await pollAnswerState() }
    }

    // MARK: - Search & outline

    private var searchHits: [ChatMessage] {
        let q = searchQuery.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { return [] }
        return messages.filter { ($0.text ?? "").localizedCaseInsensitiveContains(q) }
    }

    private func isSearchHit(_ message: ChatMessage) -> Bool {
        showSearch && searchHits.contains { $0.id == message.id }
    }

    private func searchBar(proxy: ScrollViewProxy) -> some View {
        HStack(spacing: 8) {
            TextField("搜索对话…", text: $searchQuery)
                .textFieldStyle(.roundedBorder)
                .autocorrectionDisabled()
                .onChange(of: searchQuery) { searchCursor = 0 }
            Text(searchHits.isEmpty ? "0" : "\(min(searchCursor + 1, searchHits.count))/\(searchHits.count)")
                .font(.caption.monospaced())
                .foregroundStyle(.secondary)
            Button { jumpSearch(by: -1, proxy: proxy) } label: {
                Image(systemName: "chevron.up")
            }
            .disabled(searchHits.isEmpty)
            Button { jumpSearch(by: 1, proxy: proxy) } label: {
                Image(systemName: "chevron.down")
            }
            .disabled(searchHits.isEmpty)
            Button("完成") { showSearch = false; searchQuery = "" }
                .font(.caption)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(.bar)
    }

    private func jumpSearch(by delta: Int, proxy: ScrollViewProxy) {
        let hits = searchHits
        guard !hits.isEmpty else { return }
        searchCursor = (searchCursor + delta + hits.count) % hits.count
        withAnimation { proxy.scrollTo(hits[searchCursor].id, anchor: .center) }
    }

    private var outlineSheet: some View {
        NavigationStack {
            List(messages.filter { $0.role == "user" }) { message in
                Button {
                    showOutline = false
                    scrollRequest = message.id
                } label: {
                    Text((message.text ?? "").replacingOccurrences(of: "\n", with: " "))
                        .lineLimit(2)
                        .foregroundStyle(.primary)
                }
            }
            .navigationTitle("我的消息")
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("关闭") { showOutline = false }
                }
            }
        }
    }

    // MARK: - Suggestions (skills / @-delegation)

    /// Draft starts with / or $ → skill/command completions.
    /// Draft starts with @ → pane picker for delegation.
    @ViewBuilder
    private var suggestionBar: some View {
        if draft.hasPrefix("@"), delegateTarget == nil {
            let query = String(draft.dropFirst())
                .trimmingCharacters(in: .whitespaces).lowercased()
            let candidates = delegatePanes.filter {
                $0.id != pane.id &&
                (query.isEmpty || $0.displayTitle.lowercased().contains(query) ||
                 ($0.number.map { "#\($0)" } ?? "").contains(query))
            }
            if !candidates.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(candidates.prefix(20)) { target in
                            Button {
                                delegateTarget = target
                                draft = ""
                            } label: {
                                Label(target.number.map { "#\($0) \(target.displayTitle)" }
                                      ?? target.displayTitle,
                                      systemImage: "arrowshape.turn.up.right")
                                    .font(.caption)
                                    .lineLimit(1)
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                }
                .background(.bar)
            }
        } else if draft.hasPrefix("/") || draft.hasPrefix("$") {
            let query = String(draft.dropFirst()).lowercased()
            let matches = skills.filter {
                query.isEmpty || $0.lowercased().contains(query)
            }
            if !matches.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(matches.prefix(30), id: \.self) { skill in
                            Button {
                                draft = skill.hasPrefix("/") || skill.hasPrefix("$")
                                    ? skill + " "
                                    : String(draft.prefix(1)) + skill + " "
                            } label: {
                                Text(skill).font(.caption.monospaced()).lineLimit(1)
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                }
                .background(.bar)
            }
        }
    }

    private func maybeLoadSuggestions() {
        if (draft.hasPrefix("/") || draft.hasPrefix("$")), !skillsLoaded {
            skillsLoaded = true
            Task { skills = await client.skillSuggestions(pane: pane) }
        }
        if draft.hasPrefix("@"), delegatePanes.isEmpty {
            Task {
                if let hosts = try? await client.hosts(refresh: false) {
                    delegatePanes = hosts.flatMap { $0.panes ?? [] }
                }
            }
        }
    }

    private func delegateBar(_ target: Pane) -> some View {
        HStack(spacing: 6) {
            Image(systemName: "arrowshape.turn.up.right.fill")
                .foregroundStyle(.purple)
            Text("委派给 \(target.number.map { "#\($0) " } ?? "")\(target.displayTitle)")
                .font(.caption)
                .lineLimit(1)
            Spacer()
            Button("取消") { delegateTarget = nil }
                .font(.caption)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(Color.purple.opacity(0.08))
    }

    private var quickBar: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(["继续", "总结", "检查", "修报错", "解释", "自查"], id: \.self) { phrase in
                    Button(phrase) {
                        draft = draft.isEmpty ? phrase : draft + " " + phrase
                    }
                    .font(.caption)
                    .buttonStyle(.bordered)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
        }
        .background(.bar)
    }

    // MARK: - Attachments

    private var attachmentBar: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(attachments) { item in
                    HStack(spacing: 4) {
                        Image(systemName: item.isImage ? "photo" : "doc")
                        Text(item.name).font(.caption).lineLimit(1)
                        Button {
                            attachments.removeAll { $0.id == item.id }
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .background(.quaternary, in: Capsule())
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
        }
        .background(.bar)
    }

    private func addPhotos(_ items: [PhotosPickerItem]) async {
        for item in items {
            guard let data = try? await item.loadTransferable(type: Data.self) else { continue }
            let ext = item.supportedContentTypes.first?.preferredFilenameExtension ?? "jpg"
            let stamp = Self.photoStamp()
            let name = "pasted-\(stamp).\(ext)"
            let url = FileManager.default.temporaryDirectory.appendingPathComponent(name)
            if (try? data.write(to: url)) != nil {
                attachments.append(PendingAttachment(name: name, fileURL: url))
            }
        }
    }

    private static func photoStamp() -> String {
        let fmt = DateFormatter()
        fmt.dateFormat = "yyyyMMdd-HHmmss"
        return fmt.string(from: Date())
    }

    // MARK: - Queue

    private var queueBar: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(queueItems) { item in
                HStack(spacing: 8) {
                    Image(systemName: item.mode == "steer" ? "bolt.fill" : "clock")
                        .foregroundStyle(item.mode == "steer" ? .orange : .secondary)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(item.text ?? "").lineLimit(2)
                        Text(queueCaption(item))
                            .font(.caption2).foregroundStyle(.secondary)
                    }
                    Spacer()
                    if item.mode != "steer" {
                        Button("立刻发") { steer(item) }
                            .font(.caption)
                    }
                    Button(role: .destructive) {
                        delete(item)
                    } label: {
                        Image(systemName: "trash")
                    }
                    .accessibilityLabel("删除排队消息")
                }
                .font(.caption)
            }
        }
        .padding(.horizontal)
        .padding(.vertical, 8)
        .background(Color.secondary.opacity(0.06))
    }

    private func queueCaption(_ item: QueueItem) -> String {
        var parts = [item.mode == "steer" ? "打断并立刻发送" : "排队中"]
        if let state = item.state, state != "pending" { parts.append(state) }
        if let error = item.error, !error.isEmpty { parts.append(error) }
        return parts.joined(separator: " · ")
    }

    // MARK: - Composer & send

    private var composer: some View {
        HStack(alignment: .bottom, spacing: 8) {
            Menu {
                Button { showFileImporter = true } label: {
                    Label("选文件", systemImage: "doc")
                }
                // PhotosPicker inside a Menu needs its own label view.
            } label: {
                Image(systemName: "plus.circle")
            }
            .accessibilityLabel("添加附件")
            PhotosPicker(selection: $photoItems, matching: .images) {
                Image(systemName: "photo")
            }
            .accessibilityLabel("选图片")
            Button { showQuick.toggle() } label: {
                Image(systemName: "text.bubble")
            }
            .accessibilityLabel("快捷语")
            TextField(delegateTarget == nil
                      ? "发消息到 #\(pane.number.map(String.init) ?? pane.id)…（@ 委派，/ 命令）"
                      : "委派任务内容…",
                      text: $draft, axis: .vertical)
                .lineLimit(1...5)
                .textFieldStyle(.roundedBorder)
            Button {
                Task { try? await client.interrupt(pane: pane) }
            } label: {
                Image(systemName: "stop.circle")
            }
            .accessibilityLabel("中断当前回合")
            Button {
                send()
            } label: {
                if sending {
                    ProgressView().controlSize(.small)
                } else {
                    Image(systemName: "arrow.up.circle.fill").font(.title2)
                }
            }
            .disabled(sending ||
                      (draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                       attachments.isEmpty))
        }
        .padding(10)
        .background(.bar)
    }

    private func send() {
        let typed = draft
        let pending = attachments
        let target = delegateTarget
        sending = true
        Task {
            do {
                if let target {
                    // @-delegation: relay/message, no attachments.
                    guard pending.isEmpty else {
                        throw APIError.http(0, "附件属于当前 Chat，请先移除附件")
                    }
                    try await client.delegateMessage(caller: pane.id,
                                                     target: target.id,
                                                     text: typed)
                    delegateTarget = nil
                } else if !pending.isEmpty {
                    // Attachments upload first; the message then leads
                    // with user uploaded file “a & b” + blank line
                    // (web composer-files.js format). Attachments
                    // always send directly, even while busy.
                    var names: [String] = []
                    for item in pending {
                        names.append(try await client.uploadAttachment(
                            pane: pane, fileURL: item.fileURL))
                    }
                    let line = "user uploaded file \u{201C}\(names.joined(separator: " & "))\u{201D}"
                    let text = typed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        ? line : line + "\n\n" + typed
                    _ = try await client.sendInput(pane: pane, text: text)
                    attachments = []
                } else if waiting {
                    // Agent is mid-turn: queue instead of pasting into
                    // a busy TUI; the server sends at turn end.
                    try await client.enqueue(pane: pane, text: typed)
                    await refreshQueue()
                } else {
                    let resp = try await client.sendInput(pane: pane, text: typed)
                    if resp.submitted == false {
                        // Pasted but Enter is being retried server-side.
                        // Do NOT resend; the text already arrived.
                        error = "已粘贴，服务器正在重试发送…"
                        draft = ""
                        sending = false
                        return
                    }
                }
                error = nil
                draft = ""
            } catch {
                self.error = error.localizedDescription
            }
            sending = false
        }
    }

    private func refreshQueue() async {
        if let items = try? await client.queue(pane: pane) {
            queueItems = items
        }
    }

    private func pollQueue() async {
        while !Task.isCancelled {
            await refreshQueue()
            try? await Task.sleep(for: .seconds(4))
        }
    }

    private func delete(_ item: QueueItem) {
        Task {
            do {
                try await client.deleteQueueItem(pane: pane, item: item)
                await refreshQueue()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func steer(_ item: QueueItem) {
        Task {
            do {
                try await client.steerQueueItem(pane: pane, item: item)
                await refreshQueue()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    /// Watch the status sweep for this pane; when it flips to
    /// needs-input / a pending prompt, present the answer sheet
    /// (once per distinct question).
    private func pollAnswerState() async {
        while !Task.isCancelled {
            if let rows = try? await client.paneStatuses(),
               let mine = rows.first(where: { $0.id == pane.id }) {
                if mine.wantsAnswer {
                    let key = mine.prompt?.revision ?? mine.prompt?.title ?? "needs-input"
                    if key != presentedKey && !showAnswer {
                        presentedKey = key
                        showAnswer = true
                    }
                } else {
                    // Resolved: the next question may reuse the key.
                    presentedKey = nil
                }
            }
            try? await Task.sleep(for: .seconds(9))
        }
    }

    /// Long-poll loop per CONTRACT.md: sig + since + wait.
    /// Unchanged stubs cost a few dozen bytes; incremental responses
    /// append; anything else replaces the list.
    private func pollLoop() async {
        while !Task.isCancelled {
            do {
                let resp = try await client.transcript(
                    pane: pane, signature: signature,
                    since: messages.last?.id, wait: 20)
                signature = resp.signature ?? signature
                waiting = resp.waiting ?? waiting
                if resp.unchanged == true {
                    // Held server-side (long_poll) or instant stub for
                    // a remote pane — throttle the latter.
                    if resp.longPoll != true {
                        try? await Task.sleep(for: .seconds(2))
                    }
                } else if resp.incremental == true, let new = resp.messages {
                    let known = Set(messages.map(\.id))
                    messages.append(contentsOf: new.filter { !known.contains($0.id) })
                } else if let full = resp.messages {
                    messages = full
                }
                error = nil
            } catch is CancellationError {
                return
            } catch {
                self.error = error.localizedDescription
                try? await Task.sleep(for: .seconds(3))
            }
        }
    }
}

struct PendingAttachment: Identifiable {
    let id = UUID()
    let name: String
    let fileURL: URL

    var isImage: Bool {
        ["png", "jpg", "jpeg", "gif", "webp", "heic", "heif"]
            .contains((name as NSString).pathExtension.lowercased())
    }
}

extension APIClient {
    /// @-delegation to another pane (web sendDelegation).
    func delegateMessage(caller: String, target: String, text: String) async throws {
        try await extSendVoid(try extRequest(
            "/api/relay/message", method: "POST",
            jsonBody: ["caller": caller, "target": target, "text": text,
                       "submit": true, "delegate": true,
                       "agent_only": true, "return_result": true]))
    }

    /// Attachment thumbnail bytes: GET /api/panes/{id}/uploads/{name}?thumb=1
    func uploadThumb(pane: Pane, name: String) async throws -> Data {
        let encoded = name.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? name
        return try await extSendData(try extRequest(
            "/api/panes/\(pane.encodedId)/uploads/\(encoded)",
            query: [URLQueryItem(name: "thumb", value: "1")]))
    }
}

struct MessageRow: View {
    let client: APIClient
    let pane: Pane
    let message: ChatMessage
    var highlighted = false
    var onEdit: ((String) -> Void)?

    var body: some View {
        if message.isSystemNotice {
            // status / interaction rows: centered system capsule.
            HStack {
                Spacer()
                Text(message.text ?? message.kind ?? "")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 10).padding(.vertical, 4)
                    .background(.quaternary, in: Capsule())
                Spacer()
            }
        } else {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(roleLabel)
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(roleColor)
                    if message.failed == true {
                        Label("失败", systemImage: "exclamationmark.triangle.fill")
                            .font(.caption2)
                            .foregroundStyle(.red)
                    }
                }
                if !attachmentNames.isEmpty {
                    attachmentChips
                }
                if !bodyText.isEmpty {
                    MarkdownView(text: bodyText)
                }
                if message.turnFinal == true {
                    Divider().padding(.top, 4)
                }
            }
            .padding(10)
            .background(highlighted ? Color.yellow.opacity(0.25) : background,
                        in: RoundedRectangle(cornerRadius: 10))
            .overlay {
                if message.failed == true {
                    RoundedRectangle(cornerRadius: 10)
                        .strokeBorder(Color.red.opacity(0.5))
                }
            }
            .contextMenu {
                Button {
                    UIPasteboard.general.string = message.text ?? ""
                } label: {
                    Label("复制", systemImage: "doc.on.doc")
                }
                if message.role == "user" {
                    Button {
                        onEdit?(message.text ?? "")
                    } label: {
                        Label("编辑重发", systemImage: "pencil")
                    }
                }
            }
        }
    }

    /// Parse the leading `user uploaded file “a & b”` line (web
    /// composer format) back into attachment names.
    private var attachmentNames: [String] {
        guard message.role == "user",
              let first = (message.text ?? "").components(separatedBy: "\n").first,
              first.hasPrefix("user uploaded file \u{201C}"),
              first.hasSuffix("\u{201D}") else { return [] }
        let inner = first.dropFirst("user uploaded file \u{201C}".count).dropLast()
        return inner.components(separatedBy: " & ")
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
    }

    /// Message text minus the attachment announcement line.
    private var bodyText: String {
        let text = message.text ?? ""
        guard !attachmentNames.isEmpty else { return text }
        let lines = text.components(separatedBy: "\n")
        return lines.dropFirst()
            .joined(separator: "\n")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var attachmentChips: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(attachmentNames, id: \.self) { name in
                    AttachmentChip(client: client, pane: pane, name: name)
                }
            }
        }
    }

    private var roleLabel: String {
        switch message.role {
        case "user": return "你"
        case "assistant": return "助手"
        case "tool": return "工具"
        default: return message.role ?? "—"
        }
    }

    private var roleColor: Color {
        message.role == "user" ? .blue : .secondary
    }

    private var background: Color {
        message.role == "user" ? Color.blue.opacity(0.08) : Color.secondary.opacity(0.06)
    }
}

struct AttachmentChip: View {
    let client: APIClient
    let pane: Pane
    let name: String
    @State private var thumb: UIImage?

    private var isImage: Bool {
        ["png", "jpg", "jpeg", "gif", "webp", "heic", "heif"]
            .contains((name as NSString).pathExtension.lowercased())
    }

    var body: some View {
        HStack(spacing: 6) {
            if let thumb {
                Image(uiImage: thumb)
                    .resizable()
                    .scaledToFill()
                    .frame(width: 44, height: 44)
                    .clipShape(RoundedRectangle(cornerRadius: 6))
            } else {
                Image(systemName: isImage ? "photo" : "doc")
                    .foregroundStyle(.secondary)
            }
            Text(name).font(.caption).lineLimit(1)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 5)
        .background(.quaternary, in: RoundedRectangle(cornerRadius: 8))
        .task {
            guard isImage, thumb == nil,
                  let data = try? await client.uploadThumb(pane: pane, name: name) else { return }
            thumb = UIImage(data: data)
        }
    }
}
