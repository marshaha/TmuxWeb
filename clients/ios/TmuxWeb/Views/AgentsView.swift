import SwiftUI

/// Sub-agent activity: who asked whom (relay calls) and the
/// operation event log. With a pane id, calls use the relations
/// view (one active/latest assignment per peer and direction) and
/// events are scoped to that pane; without one, both are global.
struct AgentsView: View {
    let api: APIClient
    var paneId: String?

    @State private var segment: Segment = .calls
    @State private var calls: [RelayCall] = []
    @State private var events: [AgentEvent] = []
    @State private var error: String?
    @State private var loading = false
    @State private var selectedCall: RelayCall?

    enum Segment: String, CaseIterable {
        case calls = "调用"
        case events = "事件"
    }

    var body: some View {
        VStack(spacing: 0) {
            Picker("", selection: $segment) {
                ForEach(Segment.allCases, id: \.self) { seg in
                    Text(seg.rawValue).tag(seg)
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
                        Button("重试") { Task { await load() } }
                    }
                }
                switch segment {
                case .calls:
                    if calls.isEmpty && error == nil && !loading {
                        ContentUnavailableView("暂无调用", systemImage: "arrow.triangle.branch",
                                               description: Text("agent 之间委派时会出现在这里"))
                    }
                    ForEach(calls) { call in
                        Button { selectedCall = call } label: {
                            RelayCallRow(call: call)
                        }
                        .buttonStyle(.plain)
                    }
                case .events:
                    if events.isEmpty && error == nil && !loading {
                        ContentUnavailableView("暂无事件", systemImage: "list.bullet.rectangle",
                                               description: Text("操作日志会出现在这里"))
                    }
                    ForEach(events) { event in
                        AgentEventRow(event: event)
                    }
                }
            }
            .listStyle(.insetGrouped)
        }
        .navigationTitle(paneId == nil ? "子 Agent" : "子 Agent · \(paneId ?? "")")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await load() }
        .task { await load() }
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

    private func load() async {
        loading = true
        defer { loading = false }
        do {
            async let callsTask = api.agentCalls(pane: paneId, limit: 40, relations: true)
            async let eventsTask = api.agentEvents(pane: paneId, limit: 60)
            calls = try await callsTask
            events = try await eventsTask
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// Shared call row: direction, status, question preview, timing.
struct RelayCallRow: View {
    let call: RelayCall

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                Circle()
                    .fill(statusColor)
                    .frame(width: 8, height: 8)
                Text(directionText)
                    .font(.subheadline.weight(.medium))
                    .lineLimit(1)
                if let stage = call.taskStage, !stage.isEmpty {
                    Text(stageLabel(stage))
                        .font(.caption2.weight(.semibold))
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(.quaternary, in: Capsule())
                }
                Spacer()
                if let created = call.created {
                    Text(Date(timeIntervalSince1970: created), style: .relative)
                        .font(.caption)
                        .foregroundStyle(.secondary)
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

    private var directionText: String {
        if let peer = call.peer, !peer.isEmpty {
            return call.relation == "parent" ? "\(peer) → 我" : "我 → \(peer)"
        }
        let from = call.parent ?? "?"
        let to = call.child ?? "?"
        return "\(from) → \(to)"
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
                Text(event.kind ?? "event")
                    .font(.subheadline.weight(.medium))
                    .lineLimit(1)
                if let status = event.status, !status.isEmpty {
                    Text(status)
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
