import Foundation

/// Pure collaboration-panel rules (Web agents-panel.js parity),
/// split out of AgentsView so the delayed-response, number,
/// label and route behavior is deterministically testable in
/// clients/ios/Tests/main.swift (#413 review of PR #224).
enum AgentsPanelLogic {

    // MARK: - safe numbers

    /// JSON number rendering that can never trap: exact
    /// Int64/UInt64 when the Double is integral and in range,
    /// otherwise Swift's shortest round-trip spelling (1e30
    /// renders "1e+30", never Int(1e30)).
    static func numberText(_ value: Double) -> String {
        if value == value.rounded() {
            if let exact = Int64(exactly: value) {
                return String(exact)
            }
            if let exact = UInt64(exactly: value) {
                return String(exact)
            }
        }
        return String(value)
    }

    /// Web seconds(): nil for missing/non-positive/non-finite,
    /// one decimal under 10s, rounded whole seconds above --
    /// with the same no-trap fallback for huge durations.
    static func durationText(_ duration: Double?) -> String? {
        guard let duration, duration.isFinite, duration > 0
        else { return nil }
        if duration < 10 {
            return String(format: "%.1fs", duration)
        }
        return numberText(duration.rounded()) + "s"
    }

    /// Timestamps outside a sane wall-clock range (mixed or
    /// corrupt payloads, e.g. 1e30) render as no time at all
    /// instead of a garbage Date.
    static func saneTimestamp(_ value: Double?) -> Double? {
        guard let value, value.isFinite,
              value >= 0, value <= 4_102_444_800  // 2100-01-01Z
        else { return nil }
        return value
    }

    // MARK: - request identity / generation gate

    /// One panel request's scope: account profile, pane and
    /// visible segment. A response may write only while the
    /// panel still shows exactly this identity, in the active
    /// scene, uncancelled, at the ticket's generation.
    struct Identity: Equatable {
        var profile: String
        var pane: String?
        var segment: String
    }

    struct Ticket: Equatable {
        var identity: Identity
        var generation: Int
    }

    /// Serializes panel loads without ever letting a stale
    /// response write: beginning a load for a different
    /// identity supersedes the in-flight one (A -> B -> A
    /// fetches fresh data; the first A's late response is
    /// dropped), while a duplicate begin for the identity
    /// already in flight is refused (no overlap).
    struct Gate: Equatable {
        private(set) var generation = 0
        private(set) var inFlight: Ticket?

        mutating func begin(_ identity: Identity) -> Ticket? {
            if let inFlight, inFlight.identity == identity {
                return nil
            }
            generation += 1
            let ticket = Ticket(identity: identity,
                                generation: generation)
            inFlight = ticket
            return ticket
        }

        /// AND of every condition, checked before each
        /// success or error write.
        func mayWrite(_ ticket: Ticket, cancelled: Bool,
                      sceneActive: Bool,
                      current: Identity) -> Bool {
            !cancelled && sceneActive
                && ticket.generation == generation
                && ticket.identity == current
                && inFlight == ticket
        }

        /// A stale finisher must not clear a newer ticket.
        mutating func finish(_ ticket: Ticket) {
            if inFlight == ticket { inFlight = nil }
        }

        /// Segment/pane/profile change or disappear: every
        /// outstanding ticket becomes unwritable and the next
        /// begin starts fresh instead of waiting on a corpse.
        mutating func invalidate() {
            generation += 1
            inFlight = nil
        }

        /// Identity-change invalidation that is safe in
        /// either order against the new identity's first
        /// load: a ticket already begun for `current` is
        /// kept, anything older is killed.
        mutating func invalidateStale(current: Identity) {
            if inFlight?.identity == current { return }
            invalidate()
        }
    }

    /// A detail cached while its call was running must be
    /// refetched once the list shows a different status, so
    /// the arrived result replaces the stale preview.
    static func detailNeedsRefetch(cachedStatus: String?,
                                   listStatus: String?) -> Bool {
        guard let cachedStatus, let listStatus else {
            return false
        }
        return cachedStatus != listStatus
    }

    /// Empty error strings never hide a valid result.
    static func eventResultText(error: String?,
                                result: String?) -> String {
        if let error, !error.isEmpty { return error }
        return result ?? ""
    }

    // MARK: - pane labels / peer resolution

    /// Web paneLabel: host prefix preserved (old#32, never
    /// collapsed to #32); unnumbered panes fall back to their
    /// title, then id -- never an empty label.
    static func paneLabel(number: Int?, prefix: String?,
                          title: String, id: String) -> String {
        if let number {
            let host = (prefix ?? "")
                .trimmingCharacters(in: .whitespaces)
            return host.isEmpty ? "#\(number)"
                                : "\(host)#\(number)"
        }
        let trimmed = title
            .trimmingCharacters(in: .whitespaces)
        return trimmed.isEmpty ? id : trimmed
    }

    /// Web findPane normalization: localhost~%N loses the
    /// localhost~, a bare/@/# number means the local #N, and
    /// host:N / host/N means host#N. Anything else (pane ids,
    /// old#32) passes through unchanged.
    static func normalizedRef(_ ref: String) -> String {
        var value = ref.trimmingCharacters(in: .whitespaces)
        if value.hasPrefix("localhost~%") {
            value = String(value.dropFirst("localhost~".count))
        }
        let digits: (Substring) -> Bool = {
            !$0.isEmpty && $0.allSatisfy(\.isNumber)
        }
        if value.hasPrefix("@") || value.hasPrefix("#") {
            let rest = value.dropFirst()
            if digits(rest) { return "#\(rest)" }
            return value
        }
        if digits(Substring(value)) { return "#\(value)" }
        if let sep = value.firstIndex(where: { $0 == ":" || $0 == "/" }) {
            let host = value[..<sep]
            let rest = value[value.index(after: sep)...]
            let hostOK = !host.isEmpty
                && host.first!.isLetter
                && host.allSatisfy {
                    $0.isLetter || $0.isNumber || $0 == "_"
                        || $0 == "-"
                }
            if hostOK, digits(rest) {
                return "\(host)#\(rest)"
            }
        }
        return value
    }

    /// First non-empty label wins; empty/whitespace labels
    /// are treated as absent.
    static func firstLabel(_ candidates: [String?]) -> String? {
        for candidate in candidates {
            if let candidate,
               !candidate.trimmingCharacters(
                   in: .whitespaces).isEmpty {
                return candidate
            }
        }
        return nil
    }

    /// Route line. Global history (no pane) shows the actual
    /// parent -> child, never a fabricated 当前会话; scoped
    /// history routes peer <-> me; partners mode names the
    /// relation. Empty labels fall back, never blank.
    static func routeText(historyMode: Bool, incoming: Bool,
                          paneId: String?, meLabel: String?,
                          peerLabel: String?,
                          parentLabel: String?,
                          childLabel: String?) -> String {
        let external = "外部调用"
        if historyMode, paneId == nil {
            let from = firstLabel([parentLabel]) ?? external
            let to = firstLabel([childLabel]) ?? external
            return "\(from) → \(to)"
        }
        let peer = firstLabel([peerLabel]) ?? external
        if historyMode {
            let me = firstLabel([meLabel, paneId]) ?? external
            return incoming ? "\(peer) → \(me)"
                            : "\(me) → \(peer)"
        }
        return (incoming ? "父会话 · " : "子会话 · ") + peer
    }
}

/// Arbitrary JSON rendered as pretty text for the operation
/// log detail (request/result payloads have no fixed schema).
/// Integers decode as Int64/UInt64 first so receipts keep
/// every digit; only genuinely fractional or out-of-range
/// numbers take the Double path, which formats safely.
struct RawJSONText: Decodable, Hashable {
    var text: String

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            text = ""
        } else if let value = try? container.decode(String.self) {
            text = value
        } else if let value = try? container.decode(Int64.self) {
            text = String(value)
        } else if let value = try? container.decode(UInt64.self) {
            text = String(value)
        } else if let value = try? container.decode(Double.self) {
            text = AgentsPanelLogic.numberText(value)
        } else if let value = try? container.decode(Bool.self) {
            text = value ? "true" : "false"
        } else if let value = try? container.decode([RawJSONText].self) {
            text = "[" + value.map(\.text).joined(separator: ", ") + "]"
        } else if let value = try? container.decode([String: RawJSONText].self) {
            text = value.keys.sorted()
                .map { "\($0): \(value[$0]?.text ?? "")" }
                .joined(separator: "\n")
        } else {
            text = ""
        }
    }
}
