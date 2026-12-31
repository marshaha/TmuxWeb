import SwiftUI

/// Collaboration panel (Web agents-panel.js parity): correspondence
/// history （往来记录， default), collaboration partners （协作对象，
/// one active/latest assignment per peer and direction) and the
/// operation log （操作）. Polls every 4s only while open, like Web;
/// unchanged payloads never rewrite state (performance rule).
struct AgentsView: View {
    let api: APIClient
    var paneId: String?
    /// Known panes for peer label resolution + 打开对方 Chat;
    /// empty (settings/global) hides the open-peer action, like
    /// Web when findPane misses.
    var panes: [Pane] = []
    var onOpenPane: ((String) -> Void)? = nil

    @State private var segment: Segment = .history
    @State private var history: [RelayCall] = []
    @State private var calls: [RelayCall] = []
    @State private var events: [AgentEvent] = []
    @State private var loaded: Set<Segment> = []
    @State private var error: String?
    @State private var refreshFailed = false
    @State private var selectedCall: RelayCall?
    @State private var expandedCalls: Set<String> = []
    @State private var callDetails: [String: RelayCall] = [:]
    @State private var expandedEvents: Set<String> = []
    @State private var eventDetails: [String: AgentEventDetail] = [:]
    @State private var inFlight: Set<Segment> = []
    @State private var generation = 0
    @Environment(\.scenePhase) private var scenePhase

    /// Settings/global (no pane) has no partners tab: globally
    /// it would duplicate history (#413 direction).
    private var visibleSegments: [Segment] {
        paneId == nil ? [.history, .events] : Segment.allCases
    }

    enum Segment: String, CaseIterable {
        case history = "往来记录"
        case calls = "协作对象"
        case events = "操作"
    }

    private var countText: String {
        let items: Int
        let running: Int
        switch segment {
        case .history:
            items = history.count
            running = history.filter { $0.status == "running" }.count
        case .calls:
            items = calls.count
            running = calls.filter { $0.status == "running" }.count
        case .events:
            items = events.count
            running = 0
        }
        if refreshFailed, loaded.contains(segment) { return "刷新失败" }
        guard items > 0 else { return "" }
        var text = (segment == .history ? "最近 " : "") + "\(items) 条"
        if running > 0 { text += " · \(running) 在跑" }
        return text
    }

    var body: some View {
        VStack(spacing: 0) {
            Picker("", selection: $segment) {
                ForEach(visibleSegments, id: \.self) { seg in
                    Text(seg.rawValue).tag(seg)
                }
            }
            .pickerStyle(.segmented)
            .padding(.horizontal)
            .padding(.top, 8)
            HStack {
                Spacer()
                if !countText.isEmpty {
                    Text(countText)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal)
            .frame(height: 20)

            List {
                if let error, !loaded.contains(segment) {
                    Section {
                        Label(error, systemImage: "exclamationmark.triangle")
                            .foregroundStyle(.red)
                        Button("重试") { Task { await load(segment) } }
                    }
                }
                switch segment {
                case .history:
                    if history.isEmpty, loaded.contains(.history) {
                        ContentUnavailableView("暂无协作记录",
                                               systemImage: "arrow.triangle.branch",
                                               description: Text("agent 之间往来时会出现在这里"))
                    }
                    ForEach(history) { call in
                        callRow(call, historyMode: true)
                    }
                case .calls:
                    if calls.isEmpty, loaded.contains(.calls) {
                        ContentUnavailableView("暂无协作对象",
                                               systemImage: "person.2",
                                               description: Text("当前窗格还没有 relay 问答记录"))
                    }
                    ForEach(calls) { call in
                        callRow(call, historyMode: false)
                    }
                case .events:
                    if events.isEmpty, loaded.contains(.events) {
                        ContentUnavailableView("暂无操作记录",
                                               systemImage: "list.bullet.rectangle",
                                               description: Text("操作日志会出现在这里"))
                    }
                    ForEach(events) { event in
                        eventRow(event)
                    }
                }
            }
            .listStyle(.insetGrouped)
        }
        .navigationTitle(segment == .events ? "操作日志" : "协作记录")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await load(segment) }
        // Web parity: refresh on open/tab switch, then poll
        // every 4s while the panel stays open; the task is
        // cancelled on dismiss or segment change.
        .task(id: segment) {
            await load(segment)
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(4))
                if Task.isCancelled { break }
                // Web document.hidden parity: no requests
                // while backgrounded.
                guard scenePhase == .active else { continue }
                await load(segment)
            }
        }
        .sheet(item: $selectedCall) { call in
            NavigationStack {
                RelayCallDetailView(api: api, call: call)
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("关闭") { selectedCall = nil }
                        }
                    }
            }
        }
    }

    @ViewBuilder
    private func callRow(_ call: RelayCall, historyMode: Bool) -> some View {
        let peerId = peerId(of: call, historyMode: historyMode)
        let peerPane = peerId.flatMap { id in panes.first { $0.id == id } }
        VStack(alignment: .leading, spacing: 2) {
            Button { toggleCall(call) } label: {
                RelayCallRow(call: call, historyMode: historyMode,
                             paneId: paneId,
                             peerLabel: peerPane.map(Self.paneLabel),
                             meLabel: meLabel)
            }
            .buttonStyle(.plain)
            if expandedCalls.contains(call.id) {
                let full = callDetails[call.id] ?? call
                if let question = full.question, !question.isEmpty {
                    Text("任务").font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Text(question).font(.caption)
                        .textSelection(.enabled)
                }
                Text("结果").font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
                Text(full.displayReply
                     ?? (full.error.map { "（没有回复：\($0)）" } ?? "（还在等）"))
                    .font(.caption).textSelection(.enabled)
                Button("完整详情") { selectedCall = full }
                    .font(.caption).buttonStyle(.borderless)
            }
            if let peerPane, let onOpenPane {
                Button {
                    onOpenPane(peerPane.id)
                } label: {
                    Label(historyMode ? "打开对方 Chat"
                          : (isIncoming(call, historyMode: historyMode)
                             ? "打开父会话" : "打开子会话"),
                          systemImage: "arrow.up.right.square")
                        .font(.caption)
                }
                .buttonStyle(.borderless)
            }
        }
    }

    /// Web findPane label: #N when numbered, else title.
    /// Resolution is exact-id only: never infer an alias
    /// from a bare pane number (#413 direction).
    private static func paneLabel(_ pane: Pane) -> String {
        if let number = pane.number { return "#\(number)" }
        return pane.displayTitle
    }

    private var meLabel: String? {
        guard let paneId else { return nil }
        return panes.first { $0.id == paneId }.map(Self.paneLabel)
    }

    private func isIncoming(_ call: RelayCall, historyMode: Bool) -> Bool {
        call.relation == "parent"
            || (call.relation == nil && historyMode && call.child == paneId)
    }

    private func peerId(of call: RelayCall, historyMode: Bool) -> String? {
        if let peer = call.peer, !peer.isEmpty { return peer }
        return isIncoming(call, historyMode: historyMode) ? call.parent : call.child
    }

    private func toggleCall(_ call: RelayCall) {
        if expandedCalls.contains(call.id) {
            expandedCalls.remove(call.id)
            return
        }
        expandedCalls.insert(call.id)
        guard callDetails[call.id] == nil else { return }
        Task {
            if let full = try? await api.agentCall(id: call.id),
               expandedCalls.contains(call.id) {
                callDetails[call.id] = full
            }
        }
    }

    @ViewBuilder
    private func eventRow(_ event: AgentEvent) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Button { toggleEvent(event) } label: {
                AgentEventRow(event: event)
            }
            .buttonStyle(.plain)
            if expandedEvents.contains(event.id),
               let detail = eventDetails[event.id] {
                if let request = detail.request?.text, !request.isEmpty {
                    Text("请求").font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Text(request).font(.caption.monospaced())
                        .textSelection(.enabled)
                }
                let result = detail.error ?? detail.result?.text ?? ""
                if !result.isEmpty {
                    Text("结果").font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Text(result).font(.caption.monospaced())
                        .textSelection(.enabled)
                }
            }
        }
    }

    private func toggleEvent(_ event: AgentEvent) {
        if expandedEvents.contains(event.id) {
            expandedEvents.remove(event.id)
            return
        }
        expandedEvents.insert(event.id)
        guard eventDetails[event.id] == nil else { return }
        Task {
            if let full = try? await api.agentEvent(id: event.id),
               expandedEvents.contains(event.id) {
                eventDetails[event.id] = full
            }
        }
    }

    private func load(_ target: Segment) async {
        // No overlapping fetches for one segment; a late
        // response for a segment no longer visible is dropped.
        guard !inFlight.contains(target) else { return }
        inFlight.insert(target)
        generation += 1
        let ticket = generation
        defer { inFlight.remove(target) }
        do {
            switch target {
            case .history:
                var items = try await api.agentCalls(
                    pane: paneId, limit: 60, relations: false)
                // Running durations tick every poll and are not
                // displayed in history (Web deletes them too),
                // so they must not defeat the unchanged guard.
                for index in items.indices { items[index].duration = nil }
                if items != history { history = items }
            case .calls:
                let items = try await api.agentCalls(
                    pane: paneId, limit: 40, relations: true)
                if items != calls { calls = items }
            case .events:
                let items = try await api.agentEvents(pane: paneId, limit: 60)
                if items != events { events = items }
            }
            guard ticket == generation || segment == target else { return }
            loaded.insert(target)
            if segment == target {
                error = nil
                refreshFailed = false
            }
        } catch {
            if Task.isCancelled { return }
            if segment == target {
                if loaded.contains(target) {
                    refreshFailed = true
                } else {
                    self.error = "暂时无法读取，稍后重试"
                }
            }
        }
    }
}

/// Shared call row: direction, status, question preview, timing.
struct RelayCallRow: View {
    let call: RelayCall
    /// Web history mode: route "who → me / me → who" with an
    /// absolute clock; partners mode: 父/子会话 · who + duration.
    var historyMode = false
    var paneId: String? = nil
    var peerLabel: String? = nil
    var meLabel: String? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                Circle()
                    .fill(statusColor)
                    .frame(width: 8, height: 8)
                Text(directionText)
                    .font(.subheadline.weight(.medium))
                    .lineLimit(1)
                Text(statusText)
                    .font(.caption2.weight(.semibold))
                    .padding(.horizontal, 5).padding(.vertical, 1)
                    .background(.quaternary, in: Capsule())
                if let stage = call.taskStage, !stage.isEmpty {
                    Text(stageLabel(stage))
                        .font(.caption2.weight(.semibold))
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(.quaternary, in: Capsule())
                }
                Spacer()
                if let created = call.created {
                    if historyMode {
                        Text(Self.clock.string(
                            from: Date(timeIntervalSince1970: created)))
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                    } else {
                        Text(Date(timeIntervalSince1970: created),
                             style: .relative)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            if let question = call.question, !question.isEmpty {
                Text(question)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            if let reply = call.displayReply {
                Text(reply)
                    .font(.caption)
                    .foregroundStyle(.tertiary)
                    .lineLimit(2)
            }
            if let error = call.error, !error.isEmpty {
                Text(error).font(.caption).foregroundStyle(.red).lineLimit(2)
            }
        }
        .padding(.vertical, 2)
        .contentShape(Rectangle())
    }

    private static let clock: DateFormatter = {
        let formatter = DateFormatter()
        formatter.dateFormat = "MM-dd HH:mm:ss"
        return formatter
    }()

    private var incoming: Bool {
        call.relation == "parent"
            || (call.relation == nil && historyMode && call.child == paneId)
    }

    private var directionText: String {
        let peer = peerLabel ?? call.peer
            ?? (incoming ? call.parent : call.child) ?? "外部调用"
        if historyMode {
            let me = meLabel ?? "当前会话"
            return incoming ? "\(peer) → \(me)" : "\(me) → \(peer)"
        }
        if call.peer != nil || paneId != nil {
            return (incoming ? "父会话 · " : "子会话 · ") + peer
        }
        let from = call.parent ?? "?"
        let to = call.child ?? "?"
        return "\(from) → \(to)"
    }

    /// Web statusText: progress stage wins while running (and
    /// for message-source rows), else status word + duration
    /// outside history.
    private var statusText: String {
        let stage: String? = switch call.progress {
        case "submitted": "已提交"
        case "pasted": "仅粘贴"
        case "unsubmitted": "回车未确认"
        case "retrying": "正在重试回车"
        case "working": "对方已开始"
        case "blocked": "等待人工确认"
        default: nil
        }
        var text: String
        if call.status == "running" {
            text = stage ?? "在等回复"
        } else if call.source == "message", let stage {
            text = stage
        } else if call.status == "timeout" {
            text = "超时"
        } else if call.status == "error" {
            text = "失败"
        } else {
            text = "已回复"
        }
        if !historyMode, let duration = call.duration, duration > 0 {
            text += " · " + (duration < 10
                ? String(format: "%.1fs", duration)
                : "\(Int(duration.rounded()))s")
        }
        return text
    }

    private var statusColor: Color {
        switch call.status {
        case "running": return .blue
        case "ok": return .green
        case "error", "timeout": return .red
        default: return .gray.opacity(0.5)
        }
    }

    private func stageLabel(_ stage: String) -> String {
        switch stage {
        case "assigned": return "待接手"
        case "working": return "进行中"
        case "delivered": return "已交付"
        case "failed": return "失败"
        case "review": return "待审阅"
        case "acknowledged": return "已批准"
        case "declined": return "已拒绝"
        default: return stage
        }
    }
}

struct AgentEventRow: View {
    let event: AgentEvent

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 6) {
                Text(kindLabel(event.kind))
                    .font(.subheadline.weight(.medium))
                    .lineLimit(1)
                if let status = event.status, !status.isEmpty {
                    Text(statusLabel(status))
                        .font(.caption2)
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(.quaternary, in: Capsule())
                }
                Spacer()
                if let at = event.at {
                    Text(Date(timeIntervalSince1970: at), style: .relative)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            if let summary = event.summary, !summary.isEmpty {
                Text(summary).font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            HStack(spacing: 8) {
                if let pane = event.pane, !pane.isEmpty {
                    Text(pane).font(.caption2.monospaced())
                }
                if let actor = event.actor, !actor.isEmpty {
                    Text(actor).font(.caption2)
                }
                if let duration = event.duration, duration > 0 {
                    Text(String(format: "%.1fs", duration)).font(.caption2)
                }
            }
            .foregroundStyle(.tertiary)
            if let error = event.error, !error.isEmpty {
                Text(error).font(.caption).foregroundStyle(.red).lineLimit(2)
            }
        }
        .padding(.vertical, 2)
    }

    private func kindLabel(_ kind: String?) -> String {
        switch kind {
        case "send": return "发消息"
        case "key": return "按键"
        case "exec": return "跑命令"
        case "session.kill": return "删会话"
        case "session.create": return "建会话"
        case "rename": return "改名"
        default: return kind ?? "event"
        }
    }

    private func statusLabel(_ status: String) -> String {
        switch status {
        case "running": return "在跑"
        case "ok": return "成功"
        case "error": return "失败"
        case "unknown": return "结果不明"
        case "retrying": return "等回车"
        default: return status
        }
    }
}

/// Full call detail; list rows are truncated, so refetch by id.
struct RelayCallDetailView: View {
    let api: APIClient
    let call: RelayCall
    @State private var detail: RelayCall?
    @State private var error: String?

    private var shown: RelayCall { detail ?? call }

    var body: some View {
        List {
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            Section("调用") {
                LabeledContent("ID", value: shown.id)
                if let parent = shown.parent { LabeledContent("发起", value: parent) }
                if let child = shown.child { LabeledContent("接收", value: child) }
                if let status = shown.status { LabeledContent("状态", value: status) }
                if let source = shown.source { LabeledContent("来源", value: source) }
                if let stage = shown.taskStage { LabeledContent("任务阶段", value: stage) }
                if let created = shown.created {
                    LabeledContent("创建", value: Date(timeIntervalSince1970: created)
                        .formatted(date: .abbreviated, time: .shortened))
                }
                if let duration = shown.duration, duration > 0 {
                    LabeledContent("耗时", value: String(format: "%.1fs", duration))
                }
            }
            if let question = shown.question, !question.isEmpty {
                Section("问题") {
                    Text(question).textSelection(.enabled)
                }
            }
            if let reply = shown.displayReply {
                Section("结果") {
                    Text(reply).textSelection(.enabled)
                }
            }
            if let error = shown.error, !error.isEmpty {
                Section("错误") {
                    Text(error).foregroundStyle(.red).textSelection(.enabled)
                }
            }
        }
        .navigationTitle("调用详情")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            do {
                detail = try await api.agentCall(id: call.id)
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

