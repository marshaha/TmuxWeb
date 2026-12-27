// Standalone regression tests for the pure focus/cover/
// scene/canvas/log logic. Run with:
//   swiftc clients/ios/TmuxWeb/FocusLogic.swift \
//          clients/ios/Tests/main.swift -o /tmp/focus_test
//   /tmp/focus_test
// (swift interpreter runs only the first file; swiftc
// links both so the cases actually execute.)
// Each case is a shipped white-screen bug; see FocusLogic.
import Foundation

var failures = 0
func check(_ cond: Bool, _ name: String) {
    if cond { print("ok - \(name)") }
    else { failures += 1; print("FAIL - \(name)") }
}

// 1. inactive->active->background flap: scheduled restore
//    cancelled, resume intent stays armed, fire in
//    background does not focus (0.142 log e30c6a).
var s = FocusCoverState()
s.resumeOnForeground = true
let gen = s.scheduleRestore()
check(gen != nil && s.restoreScheduled, "flap: restore scheduled")
check(s.scheduleRestore() == nil, "flap: no double schedule")
check(s.cancelPendingRestore(), "flap: background cancels restore")
check(s.resumeOnForeground, "flap: resume intent kept armed")
check(s.restoreFireDecision(generation: gen!, app: .background)
      == .staleGeneration, "flap: stale closure no-ops")
let gen2 = s.scheduleRestore()!
check(s.restoreFireDecision(generation: gen2, app: .inactive)
      == .cancelledNotActive, "flap: fire while inactive cancels")
check(s.resumeOnForeground && !s.restoreScheduled,
      "flap: intent re-armed after cancelled fire")
let gen3 = s.scheduleRestore()!
check(s.restoreFireDecision(generation: gen3, app: .active)
      == .focus, "flap: true active edge focuses")
check(!s.resumeOnForeground, "flap: intent consumed on focus")

// 2. Cover nesting: sidebar -> settings, second resign
//    must not overwrite resume=true; closing inner cover
//    defers, closing outer restores.
var c = FocusCoverState()
c.coverResign(focused: true)
check(c.coverDepth == 1 && c.resumeAfterCover,
      "cover: first resign remembers editing")
c.coverResign(focused: false)
check(c.coverDepth == 2 && c.resumeAfterCover,
      "cover: second resign keeps resume=true")
check(c.coverRestore() == .deferredStillCovered
      && c.coverDepth == 1 && c.resumeAfterCover,
      "cover: inner close defers restore")
check(c.coverRestore() == .restoreNow && c.coverDepth == 0,
      "cover: outer close restores")
c.consumeCoverResume()
check(!c.resumeAfterCover, "cover: resume consumed after focus")

// 3. Covered entry does not focus; intent inherited.
var e = FocusCoverState()
e.coverResign(focused: false)
check(e.refocusDecision(focused: false, app: .active)
      == .blockedCovered, "entry: covered refocus blocked")
check(e.resumeAfterCover, "entry: intent inherited by cover")
var e2 = FocusCoverState()
e2.entryFocusPending = true
e2.coverResign(focused: false)
check(e2.resumeAfterCover && !e2.entryFocusPending,
      "entry: pending entry focus inherited on resign")

// 4. Refocus non-active intercepted; already-focused
//    idempotent (never toggle).
var r = FocusCoverState()
check(r.refocusDecision(focused: false, app: .inactive)
      == .blockedNotActive, "refocus: inactive blocked")
check(r.refocusDecision(focused: false, app: .background)
      == .blockedNotActive, "refocus: background blocked")
check(r.refocusDecision(focused: true, app: .background)
      == .alreadyFocused, "refocus: focused is idempotent no-op")
check(r.refocusDecision(focused: false, app: .active) == .focus,
      "refocus: active focuses")
r.resumeOnForeground = true
check(r.refocusDecision(focused: false, app: .active)
      == .blockedRestorePending,
      "refocus: foreground restore owns the raise")

// 5. Restore firing under a cover transfers intent.
var t = FocusCoverState()
t.resumeOnForeground = true
let tg = t.scheduleRestore()!
t.coverResign(focused: false)
check(t.restoreFireDecision(generation: tg, app: .active)
      == .transferredToCover, "restore: covered fire transfers")
check(t.resumeAfterCover && !t.resumeOnForeground,
      "restore: intent now owned by cover")

// 6. Log sanitize per line, newest kept, no 600-char
//    whole-log truncation (20261225-211220-c8b95a).
let secret = LogLogic.sanitizeLine("token=abc123 hello")
check(!secret.contains("abc123"), "log: secret redacted")
let longLine = String(repeating: "x", count: 900)
check(LogLogic.sanitizeLine(longLine).count == 600,
      "log: single line capped at 600")
let lines = (0..<50).map { "line-\($0) " + String(repeating: "y", count: 40) }
let tail = LogLogic.reportTail(lines: lines, maxBytes: 1024)
check(tail.last == lines.last, "log: newest line kept")
check(!tail.contains(lines.first!), "log: oldest dropped over budget")
check(tail.joined().count > 600,
      "log: report not truncated to oldest 600 chars")
check(LogLogic.reportTail(lines: ["a", "b"], maxBytes: 1024)
      == ["a", "b"], "log: small log intact")

// 7. Canvas: gesture cancel snaps to settled; rotation
//    clears transient offsets; rubber-band bounded.
check(CanvasLogic.snapAfterGestureCancel(dragX: 120) == 0,
      "canvas: cancel snaps dragX to settled")
check(CanvasLogic.snapAfterGestureCancel(dragX: 0) == 0,
      "canvas: cancel at settled stays")
let rot = CanvasLogic.rotationReset(dragX: 80, pageDragX: -40)
check(rot.dragX == 0 && rot.pageDragX == 0,
      "canvas: rotation clears transient offsets")
check(CanvasLogic.canvasOffset(base: 0, dragX: -500, panelW: 300)
      >= -28, "canvas: rubber-band bounded left")
check(CanvasLogic.canvasOffset(base: 300, dragX: 500, panelW: 300)
      <= 328, "canvas: rubber-band bounded right")
check(CanvasLogic.canvasOffset(base: 0, dragX: 100, panelW: 300)
      == 100, "canvas: in-range offset exact")
// Page-cover arbitration: a touch starting on the 主机与系统
// tab strip (excluded) scrolls tabs only — left or right,
// however far, the page never slides or dismisses.
check(CanvasLogic.pageDragOffset(dx: -160, dy: 4, startX: 200,
                                 startExcluded: true) == nil,
      "page: tab-strip left swipe never slides page")
check(CanvasLogic.pageDragOffset(dx: 160, dy: 4, startX: 20,
                                 startExcluded: true) == nil,
      "page: tab-strip edge swipe never slides page")
// Elsewhere the page gesture is unchanged.
check(CanvasLogic.pageDragOffset(dx: -120, dy: 10, startX: 200,
                                 startExcluded: false) == -120,
      "page: leftward anywhere still drags")
check(CanvasLogic.pageDragOffset(dx: 120, dy: 10, startX: 20,
                                 startExcluded: false) == 120,
      "page: rightward from left edge still drags")
check(CanvasLogic.pageDragOffset(dx: 120, dy: 10, startX: 200,
                                 startExcluded: false) == nil,
      "page: rightward mid-page does not drag")
check(CanvasLogic.pageDragOffset(dx: -60, dy: 80, startX: 200,
                                 startExcluded: false) == nil,
      "page: vertical-dominant drag keeps list scroll")
check(CanvasLogic.pageDragOffset(dx: -60, dy: 30, startX: 200,
                                 startExcluded: false) == nil,
      "page: exactly 2:1 is not clearly horizontal")
check(!CanvasLogic.pageDragShouldDismiss(offset: -80)
      && CanvasLogic.pageDragShouldDismiss(offset: -81),
      "page: dismiss threshold past 80")

// 8. 20261226-101444: restore firing between willHide
//    and didHide must defer, not focus mid-hide (stale
//    keyboard inset, lower half white on return).
var h = FocusCoverState()
h.resumeOnForeground = true
h.keyboardHiding = true
let hg = h.scheduleRestore()!
check(h.restoreFireDecision(generation: hg, app: .active)
      == .deferredKeyboardHiding,
      "hiding: restore defers during hide animation")
check(h.resumeOnForeground && !h.restoreScheduled,
      "hiding: intent kept for didHide edge")
check(h.refocusDecision(focused: false, app: .active)
      == .blockedRestorePending,
      "hiding: refocus blocked while restore pending")
var h2 = FocusCoverState()
h2.keyboardHiding = true
check(h2.refocusDecision(focused: false, app: .active)
      == .blockedKeyboardHiding,
      "hiding: plain refocus blocked mid-hide")
h.keyboardHiding = false
let hg2 = h.scheduleRestore()!
check(h.restoreFireDecision(generation: hg2, app: .active)
      == .focus, "hiding: after didHide restore focuses")

// 9. Same log: settings cover view recreated (appear
//    twice), unmatched disappear must not drop depth
//    while still covered; keyed covers are idempotent.
var k = FocusCoverState()
k.coverResign(surface: "sidebar", focused: true)
k.coverResign(surface: "page:settings", focused: false)
k.coverResign(surface: "page:settings", focused: false)
check(k.coverDepth == 2 && k.resumeAfterCover,
      "keyed: duplicate appear does not double-count")
check(k.coverRestore(surface: "page:settings")
      == .deferredStillCovered && k.coverDepth == 1,
      "keyed: inner close defers")
check(k.coverRestore(surface: "page:settings")
      == .nothingToRestore && k.coverDepth == 1,
      "keyed: unmatched disappear does not leak depth")
check(k.coverRestore(surface: "sidebar") == .restoreNow
      && k.coverDepth == 0,
      "keyed: outer close restores")


// 10. Wake timing: active->focus->willShow->didShow
//     measured, immediate fire (no fixed delay), and
//     non-wake didShow produces no summary.
var w = WakeTiming()
check(w.summary(didShowAt: 10) == nil,
      "wake: no active mark, no summary")
w.markActive(100.0)
w.markFocus(100.012)
w.markWillShow(100.180)
let wakeSummary = w.summary(didShowAt: 100.430)
check(wakeSummary == "activeToFocusMs=12 "
      + "focusToWillShowMs=168 activeToDidShowMs=430",
      "wake: summary ms chain")
check(w.summary(didShowAt: 101) == nil,
      "wake: summary consumed once")
var w2 = WakeTiming()
w2.markActive(0)
check(w2.summary(didShowAt: 0.3)?.contains("activeToFocusMs=nil")
      == true, "wake: missing focus reported nil")

// 11. Optimistic dedupe: client UUID uppercase, server
//     echo lowercase (2026-12-27 "hello" twice, log
//     20261227-084006-9f313b); remote history text
//     fallback timed + consumed one-for-one.
let upper = "77C3446F-E9DA-4BAD-A3FB-E1AC07E155AD"
check(MessageDedupeLogic.sameId(upper, upper.lowercased()),
      "dedupe: uuid case-insensitive")
check(!MessageDedupeLogic.sameId(nil, upper)
      && !MessageDedupeLogic.sameId("", ""),
      "dedupe: empty id never matches")
check(MessageDedupeLogic.unEchoed(
    snapshot: [(upper.lowercased(), "user", "hello", 100)],
    optimistic: [(upper, "hello", 99)]) == [false],
    "dedupe: lowercase echo drops optimistic")
check(MessageDedupeLogic.unEchoed(
    snapshot: [("remote:abc", "user", "hello", 100)],
    optimistic: [("pid-1", "hello", 99)]) == [false],
    "dedupe: remote history text fallback")
check(MessageDedupeLogic.unEchoed(
    snapshot: [("remote:old", "user", "hello", 10)],
    optimistic: [("pid-1", "hello", 99)]) == [true],
    "dedupe: earlier identical message keeps bubble")
check(MessageDedupeLogic.unEchoed(
    snapshot: [("remote:a", "user", "hello", 100)],
    optimistic: [("p1", "hello", 99), ("p2", "hello", 99)])
      == [false, true],
    "dedupe: repeat send consumed one-for-one")


if failures > 0 {
    print("\(failures) FAILURES")
    exit(1)
}
print("ALL PASS")
