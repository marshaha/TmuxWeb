import Foundation
import SwiftUI

// Relay sender ledger (web console relayTimeline / refreshSenderLedger):
// GET /api/panes/{id}/relay-history?session=&first=&has_more=&revision=
//   -> {revision} when unchanged, {revision, calls:[Call]} otherwise.
// GET /api/panes/{id}/relay-context/{call}?side=&offset=&size=
//   -> {call, messages, offset, more, session_id, anchor?, notice?}
// Call rows reuse RelayCall (APIClient+Relay.swift); sender_history
// selects id/parent/child/created/question/status/progress/
// received_at/task_stage/return_state/source/relay_ask, all covered.

struct RelayHistoryResponse: Decodable {
    var revision: String?
    /// nil when the revision matched (nothing changed).
    var calls: [RelayCall]?

    enum CodingKeys: String, CodingKey { case revision, calls }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        revision = c.flexibleString(forKey: .revision)
        calls = try? c.decode([RelayCall].self, forKey: .calls)
    }
}

struct RelayContextResponse: Decodable {
    var call: RelayCall?
    var messages: [ChatMessage]
    var offset: Int?
    var more: Bool?
    var sessionId: String?
    var anchor: ChatMessage?
    var notice: String?

    enum CodingKeys: String, CodingKey {
        case call, messages, offset, more, anchor, notice
        case sessionId = "session_id"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        call = try? c.decode(RelayCall.self, forKey: .call)
        messages = (try? c.decode([ChatMessage].self, forKey: .messages)) ?? []
        offset = c.flexibleInt(forKey: .offset)
        more = c.flexibleBool(forKey: .more)
        sessionId = c.flexibleString(forKey: .sessionId)
        anchor = try? c.decode(ChatMessage.self, forKey: .anchor)
        notice = c.flexibleString(forKey: .notice)
    }
}

extension APIClient {
    func relayHistory(pane: Pane, session: String, first: Double,
                      hasMore: Bool, revision: String) async throws -> RelayHistoryResponse {
        try await twSend(try twRequest(
            "/api/panes/\(Self.encodePaneId(pane.id))/relay-history",
            query: [
                URLQueryItem(name: "session", value: session),
                URLQueryItem(name: "first", value: String(first)),
                URLQueryItem(name: "has_more", value: hasMore ? "true" : "false"),
                URLQueryItem(name: "revision", value: revision),
            ]))
    }

    func relayContext(pane: Pane, callId: String, side: String,
                      offset: Int, size: Int = 250) async throws -> RelayContextResponse {
        try await twSend(try twRequest(
            "/api/panes/\(Self.encodePaneId(pane.id))/relay-context/\(Self.encodePaneId(callId))",
            query: [
                URLQueryItem(name: "side", value: side),
                URLQueryItem(name: "offset", value: String(offset)),
                URLQueryItem(name: "size", value: String(size)),
            ]))
    }
}

// MARK: - Wire records in the transcript

/// A [TMUXWEB_RELAY …] ask or TMUXWEB_REPLY_<id>: answer turn.
/// Mirrors web relayTurns(): only the complete wire record counts,
/// so a streamed partial reply stays an ordinary assistant turn.
struct RelayWire {
    var source: String
    var body: String
    var replyId: String
    var isReply: Bool

    static func parse(_ message: ChatMessage) -> RelayWire? {
        guard let raw = message.text else { return nil }
        if message.role == "user", raw.hasPrefix("[TMUXWEB_RELAY") {
            let pattern = #"^\[TMUXWEB_RELAY(?: · ([^\]\r\n]{1,120}))?\]\r?\n([\s\S]+)\r?\n\r?\n直接在本会话回一行：以下标记后紧跟完整答案（JSON 字符串，换行用 \\n）。\r?\nTMUXWEB_REPLY_([a-f0-9]{24}):\s*$"#
            guard let match = firstMatch(pattern, in: raw) else { return nil }
            return RelayWire(source: match[1] ?? "Relay", body: match[2] ?? "",
                             replyId: match[3] ?? "", isReply: false)
        }
        if message.role == "assistant", raw.hasPrefix("TMUXWEB_REPLY_") {
            let pattern = #"^TMUXWEB_REPLY_([a-f0-9]{24}):\s*([\s\S]+)$"#
            guard let match = firstMatch(pattern, in: raw),
                  let payload = match[2],
                  let data = payload.data(using: .utf8),
                  let answer = try? JSONSerialization.jsonObject(with: data) else { return nil }
            var body: String?
            if let text = answer as? String {
                body = text
            } else if let object = answer as? [String: Any], object.count == 1,
                      let key = object.keys.first,
                      ["answer", "reply", "result", "text", "message"].contains(key),
                      let text = object[key] as? String {
                body = text
            } else {
                body = payload
            }
            guard let body, !body.isEmpty else { return nil }
            return RelayWire(source: "Relay", body: body,
                             replyId: match[1] ?? "", isReply: true)
        }
        return nil
    }

    private static var regexCache: [String: NSRegularExpression] = [:]
    private static let regexLock = NSLock()
    private static func firstMatch(_ pattern: String, in raw: String) -> [String?]? {
        regexLock.lock()
        var regex = regexCache[pattern]
        if regex == nil {
            regex = try? NSRegularExpression(pattern: pattern)
            if let regex { regexCache[pattern] = regex }
        }
        regexLock.unlock()
        guard let regex else { return nil }
        let range = NSRange(raw.startIndex..., in: raw)
        guard let match = regex.firstMatch(in: raw, range: range) else { return nil }
        return (0 ..< match.numberOfRanges).map { index in
            let part = match.range(at: index)
            guard part.location != NSNotFound, let swiftRange = Range(part, in: raw) else { return nil }
            return String(raw[swiftRange])
        }
    }
}

// MARK: - Timeline merge

enum ChatTimelineItem: Identifiable {
    case message(ChatMessage)
    case relay(RelayCall)

    var id: String {
        switch self {
        case .message(let message): return "msg:\(message.id)"
        case .relay(let call): return "relay:\(call.id)"
        }
    }
}

enum RelayTimeline {
    /// Weave sender-ledger cards into the transcript by creation
    /// time (web relayTimeline). Cards keep their slot when status
    /// updates arrive; only `created` decides position.
    static func build(messages: [ChatMessage], calls: [RelayCall]) -> [ChatTimelineItem] {
        merge(messages: messages, history: calls, outbound: []).items
    }

    /// Web relayTimeline (0.230.1): history owns the full
    /// question; status-only outbound calls not in history
    /// join the timeline when sent at/after the first visible
    /// message, otherwise awaiting ones go to the expandable
    /// unplaced receipts. Dedupe by call id, strict < insert.
    static func merge(messages: [ChatMessage], history: [RelayCall],
                      outbound: [RelayCall])
        -> (items: [ChatTimelineItem], unplaced: [RelayCall]) {
        var seen = Set(history.map(\.id))
        var extra: [RelayCall] = []
        var unplaced: [RelayCall] = []
        let first = messages.lazy.compactMap { epoch($0.timestamp) }.first
        for call in outbound where !seen.contains(call.id) {
            seen.insert(call.id)
            if let first, let at = call.created, at >= first {
                extra.append(call)
            } else if first == nil || call.created == nil
                        || awaiting(call) {
                unplaced.append(call)
            }
        }
        let sorted = (history + extra).sorted {
            ($0.created ?? .infinity, $0.id) < ($1.created ?? .infinity, $1.id)
        }
        var items: [ChatTimelineItem] = []
        var index = 0
        for message in messages {
            let at = epoch(message.timestamp) ?? .infinity
            while index < sorted.count, (sorted[index].created ?? .infinity) < at {
                items.append(.relay(sorted[index]))
                index += 1
            }
            items.append(.message(message))
        }
        while index < sorted.count {
            items.append(.relay(sorted[index]))
            index += 1
        }
        unplaced.sort {
            ($0.created ?? .infinity, $0.id) < ($1.created ?? .infinity, $1.id)
        }
        return (items, unplaced)
    }

    static func awaiting(_ call: RelayCall) -> Bool {
        ["waiting", "ready", "sending"].contains(call.returnState ?? "")
            || ["assigned", "working"].contains(call.taskStage ?? "")
            || call.status == "running"
    }

    // build() runs on every Chat body render (each composer
    // keystroke); allocating an ISO8601DateFormatter per
    // message there was pure main-thread churn. Cache parses.
    private static var epochCache: [String: Double] = [:]
    private static let epochLock = NSLock()

    static func epoch(_ raw: String?) -> Double? {
        guard let raw, !raw.isEmpty else { return nil }
        if let value = Double(raw) {
            // Epoch milliseconds from some providers.
            return value > 10_000_000_000 ? value / 1000 : value
        }
        epochLock.lock()
        let hit = epochCache[raw]
        epochLock.unlock()
        if let hit { return hit }
        var parsed = SharedFormat.parseISO(raw)?.timeIntervalSince1970
        if let parsed {
            epochLock.lock()
            if epochCache.count > 1000 { epochCache.removeAll() }
            epochCache[raw] = parsed
            epochLock.unlock()
        }
        return parsed
    }
}

// MARK: - Cards

func relayStatusText(_ call: RelayCall) -> String {
    // Web outboundLabel: return_state wins, then received,
    // then status/progress phase.
    switch call.returnState {
    case "ready": return "已回复 · 等待发送方空闲"
    case "sending": return "正在回传 · 待确认"
    case "submitted": return "回复已提交给发送方"
    case "received": return "发送方已接收回复"
    case "uncertain": return "回传未确认，请核对发送方 Chat"
    case "session_changed": return "原会话已切换，回复保留在此"
    default: break
    }
    if call.receivedAt != nil,
       !(call.relayAsk == true
         && ["ok", "timeout", "error"].contains(call.status ?? "")) {
        return "目标会话已接收"
    }
    let phase: String = switch call.progress {
    case "submitted": "已提交 · 尚未确认接收"
    case "pasted": "已粘贴"
    case "unsubmitted": "已粘贴 · 回车未确认"
    case "retrying": "正在重试回车"
    case "working": "对方已开始"
    case "blocked": "等待人工确认"
    default: "尚未确认接收"
    }
    if call.status == "timeout" { return "等待超时 · \(phase)" }
    if call.status == "error", call.progress != "unsubmitted" {
        return "发送失败"
    }
    if call.status == "ok", call.source != "message" { return "已回复" }
    if let stage = call.taskStage {
        switch stage {
        case "assigned": return "已委派"
        case "working": return "执行中"
        case "delivered": return "已交付"
        case "failed": return "执行失败"
        default: break
        }
    }
    return phase
}

struct RelayLedgerCard: View {
    let client: APIClient
    let pane: Pane
    let call: RelayCall
    var showsContextButton = true
    @State private var showContext = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "arrow.triangle.branch")
                    .font(.caption)
                    .foregroundStyle(.purple)
                Text("\(label(call.parent)) → \(label(call.child))")
                    .font(.caption.weight(.semibold))
                    .lineLimit(1)
                Spacer()
                if let created = call.created, created > 0 {
                    Text(Date(timeIntervalSince1970: created),
                         format: .dateTime.month().day().hour().minute())
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
            if let question = call.question, !question.isEmpty {
                Text(question).font(.callout)
            }
            if let reply = call.displayReply {
                Text(reply)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(4)
            }
            HStack {
                Text(relayStatusText(call))
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(statusColor)
                Spacer()
                if showsContextButton {
                    Button("查看上下文") { showContext = true }
                        .font(.caption2)
                }
            }
        }
        .padding(10)
        .background(Color.purple.opacity(0.07),
                    in: RoundedRectangle(cornerRadius: 10))
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .strokeBorder(Color.purple.opacity(0.25)))
        .sheet(isPresented: $showContext) {
            NavigationStack {
                RelayContextView(client: client, pane: pane, call: call)
                    .navigationTitle("委派上下文")
                    .navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("关闭") { showContext = false }
                        }
                    }
            }
        }
    }

    private var statusColor: Color {
        switch call.status {
        case "ok": return .green
        case "error", "timeout": return .orange
        default: return .purple
        }
    }

    private func label(_ paneId: String?) -> String {
        guard let paneId, !paneId.isEmpty else { return "Relay" }
        if paneId == pane.id { return pane.displayTitle }
        return paneId
    }
}

/// Incoming wire turn rendered as a card instead of the raw
/// [TMUXWEB_RELAY …] / TMUXWEB_REPLY_… protocol text.
struct RelayWireRow: View {
    let wire: RelayWire

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: wire.isReply ? "arrowshape.turn.up.left" : "tray.and.arrow.down")
                    .font(.caption)
                    .foregroundStyle(.purple)
                Text(wire.isReply ? "Relay 回复" : "\(wire.source) 经 Relay 提问")
                    .font(.caption.weight(.semibold))
                Spacer()
            }
            MarkdownView(text: wire.body)
            Text(wire.isReply ? "目标会话已回复" : "目标会话已接收")
                .font(.caption2.weight(.semibold))
                .foregroundStyle(.purple)
        }
        .padding(10)
        .background(Color.purple.opacity(0.07),
                    in: RoundedRectangle(cornerRadius: 10))
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .strokeBorder(Color.purple.opacity(0.25)))
    }
}

/// Paged relay-context around the original turn. side=sent when
/// this pane is the sender (call.parent), received otherwise.
struct RelayContextView: View {
    let client: APIClient
    let pane: Pane
    let call: RelayCall

    @State private var anchor: ChatMessage?
    @State private var messages: [ChatMessage] = []
    @State private var offset = 0
    @State private var more = false
    @State private var notice: String?
    @State private var error: String?
    @State private var loading = false
    @State private var started = false

    private var side: String { call.parent == pane.id ? "sent" : "received" }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                RelayLedgerCard(client: client, pane: pane, call: call, showsContextButton: false)
                if let notice {
                    Text(notice)
                        .font(.caption)
                        .foregroundStyle(.orange)
                }
                if let anchor {
                    MessageRow(client: client, pane: pane, message: anchor)
                }
                ForEach(messages) { message in
                    MessageRow(client: client, pane: pane, message: message)
                }
                if let error {
                    Text(error).font(.caption).foregroundStyle(.red)
                }
                if more {
                    Button(loading ? "加载中…" : "加载更多上下文") {
                        Task { await load() }
                    }
                    .font(.caption)
                    .disabled(loading)
                    .frame(maxWidth: .infinity)
                } else if loading {
                    ProgressView().frame(maxWidth: .infinity)
                }
            }
            .padding()
        }
        .task {
            guard !started else { return }
            started = true
            await load()
        }
    }

    private func load() async {
        guard !loading else { return }
        loading = true
        defer { loading = false }
        do {
            let result = try await client.relayContext(
                pane: pane, callId: call.id, side: side, offset: offset)
            if let anchor = result.anchor { self.anchor = anchor }
            let known = Set(messages.map(\.id))
            let fresh = result.messages.filter { !known.contains($0.id) }
            messages.append(contentsOf: fresh)
            offset += result.messages.count
            more = result.more ?? false
            notice = result.notice
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }
}
