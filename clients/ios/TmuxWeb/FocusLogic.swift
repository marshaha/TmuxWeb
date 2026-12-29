import Foundation

/// Pure focus/cover/scene decision logic, extracted from
/// ChatView/DSHChatView after the 0.142/0.143 keyboard
/// white-screen rounds: every shipped bug here was a state
/// transition, yet none was testable inside SwiftUI views.
/// No UIKit/SwiftUI imports — views own FocusState and
/// applicationState reads, this owns the transitions.
/// Cases: clients/ios/Tests/main.swift.

enum AppActivity {
    case active, inactive, background

    /// UIApplication.State raw values: active 0,
    /// inactive 1, background 2.
    init(applicationStateRaw raw: Int) {
        self = raw == 0 ? .active
            : raw == 1 ? .inactive : .background
    }
}

enum RefocusDecision: Equatable {
    case focus
    case alreadyFocused
    case blockedCovered
    case blockedNotActive
    case blockedRestorePending
    case blockedKeyboardHiding
}

enum CoverRestoreDecision: Equatable {
    case restoreNow
    case deferredStillCovered
    case nothingToRestore
}

enum RestoreFireDecision: Equatable {
    case focus
    case staleGeneration
    case cancelledNotActive
    case transferredToCover
    case deferredKeyboardHiding
}

struct FocusCoverState {
    /// External surfaces covering the Chat (sidebar, page
    /// cover, sheet). Depth, not Bool: sidebar -> settings
    /// is two covers; closing settings must not uncover
    /// the still-open sidebar.
    var coverDepth = 0
    var resumeAfterCover = false
    var resumeOnForeground = false
    var restoreScheduled = false
    var restoreGeneration = 0
    var entryFocusPending = false
    /// Keyed covers (sidebar, page:settings, ...): SwiftUI
    /// recreates cover views, so appear/disappear pairs are
    /// not balanced by count — the 20261226-101444 log shows
    /// settings appearing twice and an unmatched restore
    /// dropping depth 2->1 while still covered, raising the
    /// IME over the settings page. Identity, not counting.
    var activeCovers: Set<String> = []
    /// willHide seen, didHide not yet: focusing inside the
    /// hide animation (restore-fired between willHide and
    /// didShow in the same log) leaves SwiftUI's keyboard
    /// inset reserved with no IME rendered — lower half
    /// white on return. Raises wait for didHide.
    var keyboardHiding = false

    /// Refocus is idempotent: already focused never toggles
    /// (toggling during the IME raise animation blanked
    /// the keyboard window). Covered / non-active /
    /// restore-pending all block, remembering intent where
    /// a later edge can honour it.
    mutating func refocusDecision(focused: Bool,
                                  app: AppActivity)
        -> RefocusDecision {
        if focused { return .alreadyFocused }
        if coverDepth > 0 {
            resumeAfterCover = true
            return .blockedCovered
        }
        if app != .active { return .blockedNotActive }
        if resumeOnForeground { return .blockedRestorePending }
        if keyboardHiding { return .blockedKeyboardHiding }
        return .focus
    }

    /// A second resign in a cover chain lands after the
    /// first already resigned (focused == false); it must
    /// not overwrite resume=true with false.
    mutating func coverResign(focused: Bool) {
        coverDepth += 1
        resumeAfterCover = resumeAfterCover || focused
            || entryFocusPending
        entryFocusPending = false
    }

    mutating func coverResign(surface: String, focused: Bool) {
        guard !activeCovers.contains(surface) else { return }
        activeCovers.insert(surface)
        coverResign(focused: focused)
    }

    mutating func coverRestore(surface: String)
        -> CoverRestoreDecision {
        guard activeCovers.contains(surface) else {
            return .nothingToRestore
        }
        activeCovers.remove(surface)
        return coverRestore()
    }

    mutating func coverRestore() -> CoverRestoreDecision {
        if coverDepth > 0 { coverDepth -= 1 }
        if coverDepth > 0 { return .deferredStillCovered }
        return resumeAfterCover ? .restoreNow
            : .nothingToRestore
    }

    /// Consume only when focus truly lands; a blocked
    /// restore keeps the intent for the next active edge.
    mutating func consumeCoverResume() {
        resumeAfterCover = false
    }

    /// Exactly one scheduled restore per backgrounding.
    mutating func scheduleRestore() -> Int? {
        guard !restoreScheduled else { return nil }
        restoreScheduled = true
        restoreGeneration += 1
        return restoreGeneration
    }

    /// Cancel without consuming the resume intent: the
    /// next true active edge reschedules. This is the
    /// inactive->active->background flap from the 0.142
    /// log, where the restore fired in the background and
    /// the IME came back allocated-but-blank.
    @discardableResult
    mutating func cancelPendingRestore() -> Bool {
        guard restoreScheduled else { return false }
        restoreScheduled = false
        restoreGeneration += 1
        return true
    }

    mutating func restoreFireDecision(generation: Int,
                                      app: AppActivity)
        -> RestoreFireDecision {
        guard generation == restoreGeneration else {
            return .staleGeneration
        }
        restoreScheduled = false
        guard app == .active else {
            restoreGeneration += 1
            return .cancelledNotActive
        }
        if coverDepth > 0 {
            resumeOnForeground = false
            resumeAfterCover = true
            return .transferredToCover
        }
        if keyboardHiding {
            // Keep resumeOnForeground armed; didHide edge
            // reschedules. Focusing mid-hide is the stale
            // inset / blank IME sequence.
            return .deferredKeyboardHiding
        }
        resumeOnForeground = false
        resumeAfterCover = false
        return .focus
    }
}

/// Foreground wake timing: active edge -> focus ->
/// willShow -> didShow, milliseconds. The restore used
/// to wait a fixed 350ms after the active edge before
/// focusing; wake now fires immediately (guards in
/// restoreFireDecision still block hiding/covered/
/// not-active) and this clock proves where time goes.
struct WakeTiming {
    var activeAt: Double?
    var focusAt: Double?
    var willShowAt: Double?

    mutating func markActive(_ t: Double) {
        activeAt = t; focusAt = nil; willShowAt = nil
    }
    mutating func markFocus(_ t: Double) {
        if activeAt != nil, focusAt == nil { focusAt = t }
    }
    mutating func markWillShow(_ t: Double) {
        if activeAt != nil, willShowAt == nil { willShowAt = t }
    }
    /// Summary at didShow; nil when not a wake raise.
    mutating func summary(didShowAt t: Double) -> String? {
        guard let activeAt else { return nil }
        func ms(_ a: Double?, _ b: Double?) -> String {
            guard let a, let b else { return "nil" }
            return String(Int((b - a) * 1000))
        }
        let out = "activeToFocusMs=\(ms(activeAt, focusAt)) "
            + "focusToWillShowMs=\(ms(focusAt, willShowAt)) "
            + "activeToDidShowMs=\(ms(activeAt, t))"
        self.activeAt = nil; focusAt = nil; willShowAt = nil
        return out
    }
}

/// Diagnostic-log sanitize/tail, pure. sanitize caps one
/// line at 600 chars; applying it to the whole log once
/// truncated uploads to the oldest 600 chars and destroyed
/// the decision chain (20261225-211220-c8b95a).
enum LogLogic {
    static func sanitizeLine(_ text: String) -> String {
        var out = text
        let patterns = [
            "(?i)bearer\\s+[A-Za-z0-9._~+/=-]+",
            "(?i)(token|password|secret|api[_-]?key|authorization)"
                + "\\s*[:=]\\s*\\S+",
            "[A-Za-z0-9_-]{32,}\\.[A-Za-z0-9_-]{16,}\\.[A-Za-z0-9_-]{16,}",
        ]
        for pattern in patterns {
            out = out.replacingOccurrences(
                of: pattern, with: "<redacted>",
                options: .regularExpression)
        }
        return String(out.prefix(600))
    }

    /// Newest lines within the byte budget, order kept.
    static func reportTail(lines: [String],
                           maxBytes: Int) -> [String] {
        var tail: [String] = []
        var bytes = 0
        for line in lines.reversed() {
            bytes += line.utf8.count + 1
            if bytes > maxBytes { break }
            tail.append(line)
        }
        return tail.reversed()
    }
}

/// Canvas transient-offset rules: settled state
/// (sidebarOpen/page) is the single source; drag offsets
/// never survive gesture cancellation or rotation.
enum CanvasLogic {
    static func snapAfterGestureCancel(dragX: Double) -> Double {
        _ = dragX
        return 0
    }

    static func rotationReset(dragX: Double, pageDragX: Double)
        -> (dragX: Double, pageDragX: Double) {
        _ = (dragX, pageDragX)
        return (0, 0)
    }

    /// Full-screen page drag arbitration. A touch that starts
    /// on a horizontal scroller inside the page (e.g. the
    /// 主机与系统 tab strip) belongs to that scroller for its
    /// whole lifetime: it must never slide/dismiss the page,
    /// however far it travels. Elsewhere the page keeps its
    /// gesture: leftward anywhere, rightward only from the
    /// left edge (iOS edge-back), and only on a clearly
    /// horizontal drag (|dx| > 2|dy|) so vertical list
    /// scrolling keeps its touches. Returns the page offset
    /// to apply, or nil to leave the page settled.
    static func pageDragOffset(dx: Double, dy: Double,
                               startX: Double,
                               startExcluded: Bool) -> Double? {
        if startExcluded { return nil }
        guard abs(dx) > abs(dy) * 2 else { return nil }
        if dx < 0 { return dx }
        if startX < 36 { return dx }
        return nil
    }

    /// Keyboard overlap to pad the chat surface by, from the
    /// keyboard frame in window coordinates. The canvas
    /// ignores the keyboard safe area (a stuck inset after
    /// backgrounding left the lower ~40% blank, log
    /// 20261227-175337-6091fa), so lift is manual: only a
    /// keyboard actually intersecting the window counts.
    static func keyboardOverlap(windowHeight: Double,
                                keyboardMinY: Double) -> Double {
        max(0, windowHeight - keyboardMinY)
    }

    static func pageDragShouldDismiss(offset: Double) -> Bool {
        abs(offset) > 80
    }

    /// Bounded rubber-band: past either end the canvas
    /// yields at most 28pt, never a growing white edge.
    static func canvasOffset(base: Double, dragX: Double,
                             panelW: Double) -> Double {
        let raw = base + dragX
        func rubber(_ over: Double) -> Double {
            28 * over / (over + 56)
        }
        if raw < 0 { return -rubber(-raw) }
        if raw > panelW { return panelW + rubber(raw - panelW) }
        return raw
    }
}

/// Optimistic-bubble dedupe against the server echo.
/// The client mints the prompt id as an uppercase UUID
/// string; the server parses it as a UUID and echoes it
/// back lowercase, so exact string equality never matched
/// and the optimistic bubble survived next to its echo
/// (2026-12-27 account chat "hello" shown twice, log
/// 20261227-084006-9f313b). Ids compare case-insensitively;
/// a text fallback (remote history rows carry a different
/// id) only counts echoes at/after the optimistic send,
/// consumed one-for-one so a repeated identical message
/// keeps its own bubble.
enum MessageDedupeLogic {
    static func canonicalId(_ id: String?) -> String {
        (id ?? "").lowercased()
    }

    static func sameId(_ a: String?, _ b: String?) -> Bool {
        let ca = canonicalId(a)
        return !ca.isEmpty && ca == canonicalId(b)
    }

    /// Which optimistic user bubbles a snapshot has NOT
    /// echoed yet. `snapshot` rows are (id, role, text, at);
    /// `optimistic` rows are (id, text, sentAt).
    static func unEchoed(
        snapshot: [(id: String?, role: String?, text: String?,
                    at: Double?)],
        optimistic: [(id: String?, text: String?,
                      sentAt: Double?)]
    ) -> [Bool] {
        let echoedIds = Set(snapshot.map { canonicalId($0.id) })
        var textEchoes: [(text: String, at: Double)] =
            snapshot.compactMap { row in
                guard row.role == "user", let text = row.text,
                      let at = row.at else { return nil }
                return (text, at)
            }
        return optimistic.map { bubble in
            if echoedIds.contains(canonicalId(bubble.id)),
               !canonicalId(bubble.id).isEmpty {
                return false
            }
            guard let text = bubble.text, !text.isEmpty,
                  let sentAt = bubble.sentAt,
                  let i = textEchoes.firstIndex(where: {
                      $0.text == text && $0.at >= sentAt - 2
                  }) else { return true }
            textEchoes.remove(at: i)
            return false
        }
    }

    /// Count-based echo judgement for providers whose snapshot
    /// rows carry neither message id nor timestamp (WorkBuddy
    /// tasks): an optimistic bubble is echoed when the snapshot
    /// holds more user rows with its text than the previous
    /// row set did. Each surplus echo retires one bubble, so
    /// sending the same text twice still needs two echoes.
    /// Returns keep-flags aligned with `optimisticTexts`.
    static func unEchoedByCount(snapshotUserTexts: [String],
                                previousUserTexts: [String],
                                optimisticTexts: [String]) -> [Bool] {
        var snapshotCounts: [String: Int] = [:]
        for text in snapshotUserTexts {
            snapshotCounts[text, default: 0] += 1
        }
        var previousCounts: [String: Int] = [:]
        for text in previousUserTexts {
            previousCounts[text, default: 0] += 1
        }
        return optimisticTexts.map { text in
            guard !text.isEmpty,
                  (snapshotCounts[text] ?? 0)
                    > (previousCounts[text] ?? 0) else {
                return true
            }
            previousCounts[text, default: 0] += 1
            return false
        }
    }
}
