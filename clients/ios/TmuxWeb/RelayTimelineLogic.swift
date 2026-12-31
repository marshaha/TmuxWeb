import Foundation

// Pure relay-timeline logic (no SwiftUI / API types) so the
// deterministic behavior tests in clients/ios/Tests/main.swift
// can compile it standalone, like FocusLogic. ChatMessage and
// RelayCall conform in APIClient+RelayLedger.swift.

protocol RelayTimelineMessage {
    var id: String { get }
    var timestamp: String? { get }
    var text: String? { get }
    var role: String? { get }
}

protocol RelayTimelineCall {
    var id: String { get }
    var created: Double? { get }
    var receivedAt: Double? { get }
    var status: String? { get }
    var progress: String? { get }
    var returnState: String? { get }
    var taskStage: String? { get }
    var source: String? { get }
    var relayAsk: Bool? { get }
    /// Copy with the reply body removed: the returned-reply
    /// transcript turn already renders it, so the outbound
    /// card must not duplicate it.
    func withoutReply() -> Self
}

enum RelayTimelineItem<Message: RelayTimelineMessage,
                       Call: RelayTimelineCall>: Identifiable {
    case message(Message)
    case relay(Call)

    var id: String {
        switch self {
        case .message(let message): return "msg:\(message.id)"
        case .relay(let call): return "relay:\(call.id)"
        }
    }
}

/// Scope gate for sender-ledger / outbound updates: a result
/// is only applied while the account+pane+native-session
/// scope it was fetched under is still current. Entering a
/// new scope bumps the generation, so delayed responses from
/// the old scope are discarded even if they land late.
struct RelayScopeGate: Equatable {
    private(set) var scope = ""
    private(set) var generation = 0

    /// Returns true when the scope changed (caller must
    /// invalidate scoped state: calls, disclosure, revision).
    mutating func enter(_ scope: String) -> Bool {
        guard scope != self.scope else { return false }
        self.scope = scope
        generation += 1
        return true
    }

    func accepts(generation: Int, scope: String) -> Bool {
        generation == self.generation && scope == self.scope
    }
}

enum RelayTimeline {
    /// Combined visible-row budget (Web TRANSCRIPT_PAGE_MAX):
    /// transcript rows + ledger cards + unplaced receipts +
    /// pending bubbles never exceed this.
    static let visibleLimit = 500

    /// A timestamp only counts when finite and positive.
    /// The server stores received_at/created defaults as 0
    /// (tmuxweb/agent_calls.py), and 0/nil/NaN/inf must never
    /// read as a confirmed receipt or a placement time.
    static func validTimestamp(_ value: Double?) -> Double? {
        guard let value, value.isFinite, value > 0 else { return nil }
        return value
    }

    static func awaiting<Call: RelayTimelineCall>(_ call: Call) -> Bool {
        ["waiting", "ready", "sending"].contains(call.returnState ?? "")
            || ["assigned", "working"].contains(call.taskStage ?? "")
            || call.status == "running"
    }

    /// Web outboundLabel: return_state wins, then a valid
    /// receipt, then status/progress phase.
    static func statusText<Call: RelayTimelineCall>(_ call: Call) -> String {
        switch call.returnState {
        case "ready": return "已回复 · 等待发送方空闲"
        case "sending": return "正在回传 · 待确认"
        case "submitted": return "回复已提交给发送方"
        case "received": return "发送方已接收回复"
        case "uncertain": return "回传未确认，请核对发送方 Chat"
        case "session_changed": return "原会话已切换，回复保留在此"
        default: break
        }
        if validTimestamp(call.receivedAt) != nil,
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

    /// Weave sender-ledger cards into the transcript by
    /// creation time (Web relayTimeline). History owns the
    /// full question; status-only outbound calls not in
    /// history join when sent at/after the first timed
    /// visible message. Unknown-time and out-of-range
    /// awaiting receipts stay distinct in `unplaced` instead
    /// of flushing into the timeline. Dedupe by call id,
    /// strict < insert (a call tied with a message lands
    /// after it), and only valid message timestamps advance
    /// the ledger cursor — an untimed native row must not
    /// flush later receipts ahead of it.
    static func merge<Message: RelayTimelineMessage,
                      Call: RelayTimelineCall>(
        messages: [Message], history: [Call], outbound: [Call],
        pendingCount: Int = 0, limit: Int = visibleLimit)
        -> (items: [RelayTimelineItem<Message, Call>],
            unplaced: [Call]) {
        var seen = Set<String>()
        seen.reserveCapacity(history.count + outbound.count)
        var placed: [(at: Double, call: Call)] = []
        var unplaced: [Call] = []
        for call in history where seen.insert(call.id).inserted {
            if let at = validTimestamp(call.created) {
                placed.append((at, call))
            } else {
                unplaced.append(call)
            }
        }
        let first = messages.lazy
            .compactMap { epoch($0.timestamp) }.first
        for call in outbound where seen.insert(call.id).inserted {
            guard let at = validTimestamp(call.created),
                  let first else {
                // Unknown time, or no timed message to place
                // against: keep distinct, never guess a slot.
                unplaced.append(call)
                continue
            }
            if at >= first {
                placed.append((at, call))
            } else if awaiting(call) {
                unplaced.append(call)
            }
            // Out-of-range and settled: history owns it once
            // the reader pages back; not a visible receipt.
        }
        placed.sort { ($0.at, $0.call.id) < ($1.at, $1.call.id) }

        var items: [RelayTimelineItem<Message, Call>] = []
        items.reserveCapacity(min(max(0, limit),
                                  messages.count + placed.count))
        var index = 0
        for message in messages {
            if let at = epoch(message.timestamp) {
                while index < placed.count, placed[index].at < at {
                    items.append(.relay(placed[index].call))
                    index += 1
                }
            }
            items.append(.message(message))
        }
        while index < placed.count {
            items.append(.relay(placed[index].call))
            index += 1
        }
        // Timed receipts first (oldest first), unknown-time
        // receipts last, each group stable by call id.
        unplaced.sort {
            switch (validTimestamp($0.created),
                    validTimestamp($1.created)) {
            case let (a?, b?): return (a, $0.id) < (b, $1.id)
            case (_?, nil): return true
            case (nil, _?): return false
            case (nil, nil): return $0.id < $1.id
            }
        }

        cap(&items, &unplaced,
            budget: max(0, limit - max(0, pendingCount)))
        stripRenderedReplies(&items, &unplaced)
        return (items, unplaced)
    }

    /// Bound combined rows to the budget, preserving the
    /// history anchor (first message, the load-earlier /
    /// scroll-restore reference) and the newest row.
    /// Trim order: oldest non-anchor timeline rows, then
    /// oldest settled receipts, then oldest awaiting
    /// receipts, then the newest row, anchor last.
    private static func cap<Message: RelayTimelineMessage,
                            Call: RelayTimelineCall>(
        _ items: inout [RelayTimelineItem<Message, Call>],
        _ unplaced: inout [Call], budget: Int) {
        var excess = items.count + unplaced.count - budget
        guard excess > 0 else { return }
        let anchor = items.firstIndex {
            if case .message = $0 { return true }
            return false
        }
        var dropItems = Set<Int>()
        var dropUnplaced = Set<Int>()
        func dropItem(_ index: Int) {
            if excess > 0, dropItems.insert(index).inserted {
                excess -= 1
            }
        }
        for index in items.indices
        where index != anchor && index != items.count - 1 {
            dropItem(index)
        }
        for index in unplaced.indices
        where excess > 0 && !awaiting(unplaced[index]) {
            if dropUnplaced.insert(index).inserted { excess -= 1 }
        }
        for index in unplaced.indices where excess > 0 {
            if dropUnplaced.insert(index).inserted { excess -= 1 }
        }
        for index in items.indices where index != anchor {
            dropItem(index)
        }
        if let anchor { dropItem(anchor) }
        if !dropItems.isEmpty {
            items = items.enumerated()
                .filter { !dropItems.contains($0.offset) }
                .map(\.element)
        }
        if !dropUnplaced.isEmpty {
            unplaced = unplaced.enumerated()
                .filter { !dropUnplaced.contains($0.offset) }
                .map(\.element)
        }
    }

    /// The returned reply renders as its own transcript
    /// turn ("[TmuxWeb 委派结果 <id>]\n<body>", server
    /// return_text); strip it from the outbound card so the
    /// answer is not shown twice. Only replies whose turn
    /// survived the cap are stripped.
    private static func stripRenderedReplies<
        Message: RelayTimelineMessage, Call: RelayTimelineCall>(
        _ items: inout [RelayTimelineItem<Message, Call>],
        _ unplaced: inout [Call]) {
        var returned = Set<String>()
        for item in items {
            guard case .message(let message) = item,
                  message.role == "user",
                  let text = message.text,
                  text.hasPrefix("[TmuxWeb 委派结果 "),
                  let close = text.firstIndex(of: "]")
            else { continue }
            let prefix = "[TmuxWeb 委派结果 "
            let id = text[text.index(
                text.startIndex, offsetBy: prefix.count) ..< close]
            if !id.isEmpty { returned.insert(String(id)) }
        }
        guard !returned.isEmpty else { return }
        for index in items.indices {
            if case .relay(let call) = items[index],
               returned.contains(call.id) {
                items[index] = .relay(call.withoutReply())
            }
        }
        for index in unplaced.indices
        where returned.contains(unplaced[index].id) {
            unplaced[index] = unplaced[index].withoutReply()
        }
    }

    // merge() runs on every Chat body render (each composer
    // keystroke); cache ISO parses instead of allocating a
    // formatter per message.
    private static var epochCache: [String: Double] = [:]
    private static let epochLock = NSLock()
    private static let isoFractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime,
                           .withFractionalSeconds]
        return f
    }()
    private static let isoPlain: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    static func epoch(_ raw: String?) -> Double? {
        guard let raw, !raw.isEmpty else { return nil }
        if let value = Double(raw) {
            // Epoch milliseconds from some providers.
            return validTimestamp(
                value > 10_000_000_000 ? value / 1000 : value)
        }
        epochLock.lock()
        let hit = epochCache[raw]
        epochLock.unlock()
        if let hit { return hit }
        let parsed = validTimestamp(
            (isoFractional.date(from: raw)
             ?? isoPlain.date(from: raw))?
                .timeIntervalSince1970)
        if let parsed {
            epochLock.lock()
            if epochCache.count > 1000 { epochCache.removeAll() }
            epochCache[raw] = parsed
            epochLock.unlock()
        }
        return parsed
    }
}
