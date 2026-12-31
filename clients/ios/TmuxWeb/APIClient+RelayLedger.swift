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

// Pure merge/status/scope logic lives in RelayTimelineLogic.swift
// (standalone-testable); these conformances wire the wire types in.
extension ChatMessage: RelayTimelineMessage {}

extension RelayCall: RelayTimelineCall {
    func withoutReply() -> RelayCall {
        var copy = self
        copy.reply = nil
        copy.replyPreview = nil
        copy.taskResult = nil
        return copy
    }
}

typealias ChatTimelineItem = RelayTimelineItem<ChatMessage, RelayCall>

// MARK: - Cards

func relayStatusText(_ call: RelayCall) -> String {
    RelayTimeline.statusText(call)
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
                if let created = RelayTimeline.validTimestamp(call.created) {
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
