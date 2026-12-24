import SwiftUI

/// Needs-you drawer, two tabs mirroring the web console:
/// 「需我处理」is the inbox (panes waiting on an answer, plus
/// pending file reviews riding the relay task list), 「有新结果」
/// is finished turns, work in flight, relay tasks and the
/// delivered-result stream.
///
/// Opening the drawer marks the inbox read server-side
/// (POST /inbox/open); rows keep their unread dot for this
/// viewing so you can see what was new. Tapping a row marks that
/// row read and opens its pane, carrying the form revision so the
/// integrator can locate the exact question.
struct NeedsYouView: View {
    let client: APIClient
    /// (paneId, revision) — nil falls back to pushing PaneDetailView.
    var onOpenPane: ((String, String?) -> Void)?

    init(client: APIClient, onOpenPane: ((String, String?) -> Void)? = nil) {
        self.client = client
        self.onOpenPane = onOpenPane
    }

    @State private var tab: Tab = .waiting
    @State private var items: [InboxItem] = []
    @State private var nextCursor: Int?
    @State private var showHistory = false
    @State private var statuses: [PaneStatus] = []
    @State private var tasks: [RelayCall] = []
    @State private var results: [RelayCall] = []
    @State private var resultsCursor = 0
    @State private var error: String?
    @State private var actionError: String?
    @State private var loading = false
    @State private var loadingMore = false
    @State private var openedPane: OpenedPane?
    @State private var reportingTask: RelayCall?
    @State private var busyTaskIds: Set<String> = []

    enum Tab: String, CaseIterable {
        case waiting = "需我处理"
        case results = "有新结果"
    }

    private struct OpenedPane: Identifiable {
        let paneId: String
        let revision: String?
        var id: String { paneId + "|" + (revision ?? "") }
    }

    private var completions: [PaneStatus] {
        statuses.filter { $0.completionId != nil }
            .sorted { ($0.finishedAt ?? 0) > ($1.finishedAt ?? 0) }
    }
    private var working: [PaneStatus] {
        statuses.filter { $0.status == "busy" && $0.completionId == nil }
    }
    private var fileReviews: [RelayCall] { tasks.filter { $0.isPendingReview } }
    private var relayTasks: [RelayCall] { tasks.filter { !$0.isFileReview } }

    var body: some View {
        VStack(spacing: 0) {
            Picker("", selection: $tab) {
                ForEach(Tab.allCases, id: \.self) { t in
                    Text(t.rawValue).tag(t)
                }
            }
            .pickerStyle(.segmented)
            .padding(.horizontal)
            .padding(.vertical, 8)

            List {
                if let error {
                    Section {
                        Label(error, systemImage: "exclamationmark.triangle")
                            .foregroundStyle(.red)
                        Button("重试") { Task { await loadAll() } }
                    }
                }
                if let actionError {
                    Section {
                        Label(actionError, systemImage: "exclamationmark.circle")
                            .foregroundStyle(.orange)
                    }
                }
                switch tab {
                case .waiting: waitingSections
                case .results: resultsSections
                }
            }
            .listStyle(.insetGrouped)
        }
        .navigationTitle("待处理")
        .refreshable { await loadAll() }
        .task { await loadAll(markOpened: true) }
        .fullScreenCover(item: $openedPane) { opened in
            NavigationStack {
                PaneDetailView(client: client, pane: Pane(id: opened.paneId))
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("关闭") { openedPane = nil }
                        }
                    }
            }
        }
        .sheet(item: $reportingTask) { task in
            ReportTaskView(task: task) { stage, result in
                reportingTask = nil
                Task { await report(task: task, stage: stage, result: result) }
            }
        }
    }

    // MARK: - 需我处理

    @ViewBuilder
    private var waitingSections: some View {
        Section {
            Toggle("含已解决历史", isOn: $showHistory)
                .onChange(of: showHistory) { _, _ in
                    Task { await loadInbox() }
                }
        }
        if !fileReviews.isEmpty {
            Section("文件审阅") {
                ForEach(fileReviews) { review in
                    FileReviewRow(review: review,
                                  busy: busyTaskIds.contains(review.id)) { acknowledged in
                        Task { await decide(review: review, acknowledged: acknowledged) }
                    }
                }
            }
        }
        Section(showHistory ? "全部" : "正在等你") {
            if items.isEmpty && error == nil && !loading {
                ContentUnavailableView("没有待处理的", systemImage: "checkmark.circle",
                                       description: Text("agent 需要你时会出现在这里"))
            }
            ForEach(items) { item in
                Button { open(item) } label: {
                    InboxRow(item: item)
                }
                .buttonStyle(.plain)
                .disabled(item.paneAlive == false)
            }
            if nextCursor != nil {
                Button(loadingMore ? "加载中…" : "加载更多") {
                    Task { await loadMore() }
                }
                .disabled(loadingMore)
            }
        }
    }

    // MARK: - 有新结果

    @ViewBuilder
    private var resultsSections: some View {
        if !completions.isEmpty {
            Section("刚完成 · 未读") {
                ForEach(completions, id: \.id) { status in
                    Button { openPane(status.id, revision: nil) } label: {
                        HStack(spacing: 8) {
                            Circle().fill(.green).frame(width: 8, height: 8)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(status.title ?? status.id).lineLimit(1)
                                HStack(spacing: 6) {
                                    Text(status.id).font(.caption.monospaced())
                                    if let provider = status.provider {
                                        Text(provider).font(.caption)
                                    }
                                    if let finished = status.finishedAt {
                                        Text(Date(timeIntervalSince1970: finished),
                                             style: .relative)
                                            .font(.caption)
                                    }
                                }
                                .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Button("标已读") {
                                Task { await readCompletion(status) }
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        if !working.isEmpty {
            Section("工作中") {
                ForEach(working, id: \.id) { status in
                    Button { openPane(status.id, revision: nil) } label: {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(status.title ?? status.id).lineLimit(1)
                                HStack(spacing: 6) {
                                    Text(status.id).font(.caption.monospaced())
                                    if let provider = status.provider {
                                        Text(provider).font(.caption)
                                    }
                                    if status.needsInput == true {
                                        Text("待作答").font(.caption)
                                            .foregroundStyle(.orange)
                                    }
                                }
                                .foregroundStyle(.secondary)
                            }
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        if !relayTasks.isEmpty {
            Section("委派任务") {
                ForEach(relayTasks) { task in
                    VStack(alignment: .leading, spacing: 6) {
                        RelayCallRow(call: task)
                        taskActions(task)
                    }
                }
            }
        }
        Section("结果流") {
            if results.isEmpty && error == nil && !loading {
                ContentUnavailableView("暂无结果", systemImage: "tray",
                                       description: Text("委派交付的结果会出现在这里"))
            }
            ForEach(results.reversed()) { call in
                RelayCallRow(call: call)
            }
        }
    }

    @ViewBuilder
    private func taskActions(_ task: RelayCall) -> some View {
        let busy = busyTaskIds.contains(task.id)
        HStack(spacing: 8) {
            if task.taskStage == "assigned" {
                Button("接手") {
                    Task { await report(task: task, stage: "working", result: "") }
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .disabled(busy)
            }
            if task.taskStage == "working" {
                Button("交付 / 报告") { reportingTask = task }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .disabled(busy)
            }
            if let child = task.child, !child.isEmpty {
                Button("打开窗格") { openPane(child, revision: nil) }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
            }
            if busy { ProgressView().controlSize(.small) }
        }
    }

    // MARK: - loading

    private func loadAll(markOpened: Bool = false) async {
        loading = true
        defer { loading = false }
        await loadInbox()
        do {
            async let statusesTask = client.paneStatuses()
            async let tasksTask = client.relayTasks()
            async let resultsTask = client.relayResults()
            statuses = try await statusesTask
            tasks = try await tasksTask
            let page = try await resultsTask
            results = page.items
            resultsCursor = page.cursor
            if error == nil { actionError = nil }
        } catch {
            self.error = error.localizedDescription
        }
        if markOpened {
            // Drawer opened: clear unread server-side. Rows already
            // loaded keep their dot for this viewing.
            _ = try? await client.openInbox()
        }
    }

    private func loadInbox() async {
        do {
            let page = try await client.inboxPage(limit: 20, history: showHistory)
            items = page.items
            nextCursor = page.nextCursor
            error = nil
            if page.refreshRequests == true {
                // Server attached requests asynchronously; re-read once.
                try? await Task.sleep(for: .seconds(1))
                let fresh = try await client.inboxPage(limit: 20, history: showHistory)
                items = fresh.items
                nextCursor = fresh.nextCursor
            }
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func loadMore() async {
        guard let cursor = nextCursor, !loadingMore else { return }
        loadingMore = true
        defer { loadingMore = false }
        do {
            let page = try await client.inboxPage(limit: 20, before: cursor,
                                                  history: showHistory)
            let known = Set(items.map { $0.id })
            items += page.items.filter { $0.id == 0 || !known.contains($0.id) }
            nextCursor = page.nextCursor
        } catch {
            actionError = error.localizedDescription
        }
    }

    // MARK: - actions

    private func open(_ item: InboxItem) {
        if item.id != 0 {
            Task { _ = try? await client.markInboxRead(id: item.id) }
            if let index = items.firstIndex(where: { $0.id == item.id }) {
                items[index].readAt = Date().timeIntervalSince1970
            }
        }
        openPane(item.paneId, revision: item.locateRevision)
    }

    private func openPane(_ paneId: String, revision: String?) {
        if let onOpenPane {
            onOpenPane(paneId, revision)
        } else {
            openedPane = OpenedPane(paneId: paneId, revision: revision)
        }
    }

    private func readCompletion(_ status: PaneStatus) async {
        guard let completionId = status.completionId else { return }
        do {
            try await client.readCompletion(id: completionId)
            statuses.removeAll { $0.completionId == completionId }
        } catch {
            actionError = error.localizedDescription
        }
    }

    private func report(task: RelayCall, stage: String, result: String) async {
        guard let child = task.child, !child.isEmpty else {
            actionError = "任务没有接收窗格，无法报告"
            return
        }
        busyTaskIds.insert(task.id)
        defer { busyTaskIds.remove(task.id) }
        do {
            _ = try await client.updateRelayTask(id: task.id, pane: child,
                                                 stage: stage, result: result)
            tasks = try await client.relayTasks()
            let page = try await client.relayResults(after: resultsCursor)
            if !page.items.isEmpty {
                results += page.items
                resultsCursor = page.cursor
            }
            actionError = nil
        } catch {
            actionError = error.localizedDescription
        }
    }

    private func decide(review: RelayCall, acknowledged: Bool) async {
        busyTaskIds.insert(review.id)
        defer { busyTaskIds.remove(review.id) }
        do {
            _ = try await client.decideFileReview(id: review.id,
                                                  acknowledged: acknowledged)
            tasks = try await client.relayTasks()
            actionError = nil
        } catch {
            actionError = error.localizedDescription
        }
    }
}

/// One inbox row: unread dot, title, summary, options, every
/// pending request on the pane, resolved state, relative time.
private struct InboxRow: View {
    let item: InboxItem

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Circle()
                .fill(item.isUnread ? Color.orange : Color.clear)
                .frame(width: 8, height: 8)
                .padding(.top, 6)
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(item.title ?? "等待输入")
                        .font(.subheadline.weight(item.isUnread ? .semibold : .regular))
                        .lineLimit(2)
                    if item.isResolved {
                        Text(resolvedLabel)
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(.quaternary, in: Capsule())
                    }
                }
                if let summary = item.summary, !summary.isEmpty {
                    Text(summary)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(3)
                }
                if !item.options.isEmpty {
                    Text(item.options.compactMap { $0.label }.joined(separator: " · "))
                        .font(.caption)
                        .foregroundStyle(.tertiary)
                        .lineLimit(2)
                }
                ForEach(Array(item.requests.enumerated()), id: \.offset) { _, request in
                    HStack(spacing: 4) {
                        Image(systemName: "questionmark.circle")
                            .font(.caption2)
                            .foregroundStyle(.orange)
                        Text(request.title ?? "待作答")
                            .font(.caption)
                            .lineLimit(1)
                    }
                }
                HStack(spacing: 6) {
                    Text(item.paneId).font(.caption.monospaced())
                    if let host = item.hostId, !host.isEmpty {
                        Text(host).font(.caption)
                    }
                    if let kind = item.kind, !kind.isEmpty {
                        Text(kind).font(.caption)
                    }
                    if item.paneAlive == false {
                        Text("pane 已不存在").font(.caption).foregroundStyle(.orange)
                    }
                    if let created = item.createdAt {
                        Text(Date(timeIntervalSince1970: created), style: .relative)
                            .font(.caption)
                    }
                }
                .foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
            if item.paneAlive != false {
                Image(systemName: "chevron.right")
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
                    .padding(.top, 4)
            }
        }
        .padding(.vertical, 2)
        .contentShape(Rectangle())
        .opacity(item.isResolved ? 0.6 : 1)
    }

    private var resolvedLabel: String {
        switch item.resolvedReason {
        case "answered": return "已作答"
        case "expired": return "已过期"
        case "restarted": return "已重启"
        case "superseded": return "已被取代"
        default:
            if let reason = item.resolvedReason, !reason.isEmpty {
                return "已解决 · \(reason)"
            }
            return "已解决"
        }
    }
}

/// Pending file read/write approval. question carries the path,
/// parent the requester, child the pane owning the file.
private struct FileReviewRow: View {
    let review: RelayCall
    let busy: Bool
    let decide: (Bool) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: review.source == "file_write"
                      ? "pencil.and.list.clipboard" : "doc.text.magnifyingglass")
                    .foregroundStyle(.orange)
                Text(review.source == "file_write" ? "申请写文件" : "申请读文件")
                    .font(.subheadline.weight(.medium))
                Spacer()
                if let created = review.created {
                    Text(Date(timeIntervalSince1970: created), style: .relative)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            if let path = review.question, !path.isEmpty {
                Text(path)
                    .font(.caption.monospaced())
                    .lineLimit(3)
                    .textSelection(.enabled)
            }
            HStack(spacing: 6) {
                if let requester = review.parent, !requester.isEmpty {
                    Text("来自 \(requester)").font(.caption)
                }
                if let child = review.child, !child.isEmpty {
                    Text("窗格 \(child)").font(.caption.monospaced())
                }
            }
            .foregroundStyle(.secondary)
            HStack(spacing: 8) {
                Button("批准") { decide(true) }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .disabled(busy)
                Button("拒绝", role: .destructive) { decide(false) }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(busy)
                if busy { ProgressView().controlSize(.small) }
            }
        }
        .padding(.vertical, 2)
    }
}

/// Deliver/fail report for a working relay task.
private struct ReportTaskView: View {
    let task: RelayCall
    let submit: (String, String) -> Void
    @State private var result = ""
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                if let question = task.question, !question.isEmpty {
                    Section("任务") {
                        Text(question).lineLimit(6)
                    }
                }
                Section("结果") {
                    TextEditor(text: $result)
                        .frame(minHeight: 120)
                }
                Section {
                    Button("交付") { submit("delivered", result) }
                        .disabled(result.trimmingCharacters(in: .whitespaces).isEmpty)
                    Button("报告失败", role: .destructive) { submit("failed", result) }
                        .disabled(result.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
            .navigationTitle("报告结果")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") { dismiss() }
                }
            }
        }
    }
}
