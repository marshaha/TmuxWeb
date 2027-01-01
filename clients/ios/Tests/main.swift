// Standalone regression tests for the pure focus/cover/
// scene/canvas/log logic. Run with:
//   swiftc clients/ios/TmuxWeb/FocusLogic.swift \
//          clients/ios/TmuxWeb/Keychain.swift \
//          clients/ios/TmuxWeb/AccountProfiles.swift \
//          clients/ios/TmuxWeb/DebugLogic.swift \
//          clients/ios/TmuxWeb/InterfaceDefaults.swift \
//          clients/ios/TmuxWeb/WidgetLogic.swift \
//          clients/ios/TmuxWeb/SplashQuoteLogic.swift \
//          clients/ios/TmuxWeb/WorkspaceTabsLogic.swift \
//          clients/ios/TmuxWeb/RoomLogic.swift \
//          clients/ios/TmuxWeb/SlackLogic.swift \
//          clients/ios/TmuxWeb/RelayTimelineLogic.swift \
//          clients/ios/TmuxWeb/TailSwitchLogic.swift \
//          clients/ios/TmuxWeb/AgentsLogic.swift \
//          clients/ios/TmuxWeb/ShareGuestLogic.swift \
//          clients/ios/TmuxWeb/TranscriptCacheLogic.swift \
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
check(CanvasLogic.keyboardOverlap(windowHeight: 852,
      keyboardMinY: 852) == 0, "kb hidden no overlap")
check(CanvasLogic.keyboardOverlap(windowHeight: 852,
      keyboardMinY: 516) == 336, "kb up overlap")
check(CanvasLogic.keyboardOverlap(windowHeight: 852,
      keyboardMinY: 900) == 0, "kb below window no overlap")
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


// 12. Remote-debug server gate (0.164.0; LAN allowed
//     2026-12-29): LAN/tailnet source,
//     source, Bearer auth, GET-only, default-off and
//     restart-off, token rotation. Every rejection here
//     is a security boundary, not a nicety.
check(DebugLogic.isTailnetAddress("100.64.0.1"),
      "debug: CGNAT low edge allowed")
check(DebugLogic.isTailnetAddress("100.127.255.254"),
      "debug: CGNAT high edge allowed")
check(DebugLogic.isTailnetAddress("100.123.123.3"),
      "debug: robo tailnet allowed")
check(!DebugLogic.isTailnetAddress("100.63.255.255"),
      "debug: below CGNAT rejected")
check(!DebugLogic.isTailnetAddress("100.128.0.1"),
      "debug: above CGNAT rejected")
check(!DebugLogic.isTailnetAddress("192.168.1.5"),
      "debug: LAN is not tailnet")
check(DebugLogic.isLANAddress("192.168.1.5")
      && DebugLogic.isLANAddress("10.0.0.5")
      && DebugLogic.isLANAddress("172.16.0.1")
      && DebugLogic.isLANAddress("172.31.255.254")
      && DebugLogic.isLANAddress("169.254.1.1"),
      "debug: LAN RFC1918/link-local allowed")
check(!DebugLogic.isLANAddress("172.15.0.1")
      && !DebugLogic.isLANAddress("172.32.0.1")
      && !DebugLogic.isLANAddress("192.167.1.1")
      && !DebugLogic.isLANAddress("8.8.8.8")
      && !DebugLogic.isLANAddress("127.0.0.1"),
      "debug: LAN edges/public/loopback rejected")
check(DebugLogic.isAllowedSourceAddress("192.168.1.5")
      && DebugLogic.isAllowedSourceAddress("100.100.1.2")
      && !DebugLogic.isAllowedSourceAddress("8.8.8.8")
      && !DebugLogic.isAllowedSourceAddress("127.0.0.1"),
      "debug: allowed source is LAN or tailnet")
check(!DebugLogic.isTailnetAddress("8.8.8.8"),
      "debug: public rejected")
check(!DebugLogic.isTailnetAddress("127.0.0.1"),
      "debug: loopback rejected")
check(!DebugLogic.isTailnetAddress("0100.64.0.1"),
      "debug: leading-zero spelling rejected")
check(!DebugLogic.isTailnetAddress("100.64.0"),
      "debug: short IPv4 rejected")
check(!DebugLogic.isTailnetAddress("100.64.0.256"),
      "debug: octet overflow rejected")
check(DebugLogic.isTailnetAddress("fd7a:115c:a1e0::1"),
      "debug: tailnet ULA allowed")
check(DebugLogic.isTailnetAddress(
        "fd7a:115c:a1e0:0:0:0:0:5"),
      "debug: tailnet ULA expanded allowed")
check(!DebugLogic.isTailnetAddress("fd7a:115c:a1e1::1"),
      "debug: neighbouring ULA rejected")
check(!DebugLogic.isTailnetAddress("fd00::1"),
      "debug: generic ULA is not tailnet")
check(DebugLogic.isLANAddress("fd00::1")
      && DebugLogic.isLANAddress("fc12:3456::1")
      && DebugLogic.isLANAddress("fe80::1%en0"),
      "debug: LAN ULA/link-local v6 allowed")
check(!DebugLogic.isLANAddress("fec0::1")
      && !DebugLogic.isLANAddress("2001:db8::1"),
      "debug: public v6 rejected")
check(DebugLogic.isTailnetAddress("::ffff:100.100.1.2"),
      "debug: v4-mapped tailnet allowed")
check(DebugLogic.isLANAddress("::ffff:192.168.1.5")
      && !DebugLogic.isLANAddress("::ffff:8.8.8.8"),
      "debug: v4-mapped LAN allowed, public rejected")
check(!DebugLogic.isTailnetAddress("garbage"),
      "debug: garbage fails closed")
check(!DebugLogic.isTailnetAddress(""),
      "debug: empty fails closed")

let dbgToken = String(repeating: "a", count: 43)
func dbgAuth(enabled: Bool = true, method: String = "GET",
             path: String = "/state",
             remote: String? = "100.100.1.2",
             header: String? = nil,
             token: String? = nil) -> DebugLogic.Decision {
    DebugLogic.authorize(
        enabled: enabled, method: method, path: path,
        remoteAddress: remote,
        authorization: header ?? "Bearer \(dbgToken)",
        token: token ?? dbgToken)
}
check(dbgAuth() == .allow(route: "/state"),
      "debug: tailnet+token GET allowed")
check(dbgAuth(path: "/screenshot")
      == .allow(route: "/screenshot"),
      "debug: screenshot same gate")
check(dbgAuth(enabled: false) == .disabled,
      "debug: disabled rejects everything")
check(dbgAuth(remote: "192.168.1.5")
        == .allow(route: "/state"),
      "debug: LAN+token GET allowed")
check(dbgAuth(remote: "8.8.8.8") == .forbiddenSource,
      "debug: public source 403 before auth")
check(dbgAuth(remote: nil) == .forbiddenSource,
      "debug: unknown source fails closed")
check(dbgAuth(header: "Bearer wrong") == .unauthorized,
      "debug: wrong token 401")
check(dbgAuth(header: "") == .unauthorized,
      "debug: missing header 401")
check(dbgAuth(header: "Basic \(dbgToken)") == .unauthorized,
      "debug: non-Bearer scheme 401")
check(dbgAuth(header: "Bearer") == .unauthorized,
      "debug: bare Bearer 401")
check(dbgAuth(token: "") == .unauthorized,
      "debug: empty stored token never matches")
check(dbgAuth(method: "POST") == .methodNotAllowed,
      "debug: POST 405 read-only")
check(dbgAuth(method: "DELETE", path: "/logs")
      == .methodNotAllowed, "debug: DELETE 405")
check(dbgAuth(path: "/admin") == .notFound,
      "debug: unknown route 404")
check(DebugLogic.constantTimeEqual("abc", "abc")
      && !DebugLogic.constantTimeEqual("abc", "abd")
      && !DebugLogic.constantTimeEqual("abc", "abcd")
      && !DebugLogic.constantTimeEqual("", "a"),
      "debug: constant-time compare semantics")
check(DebugLogic.tailParameter(nil) == 200
      && DebugLogic.tailParameter("tail=5") == 5
      && DebugLogic.tailParameter("tail=99999") == 2000
      && DebugLogic.tailParameter("tail=0") == 1
      && DebugLogic.tailParameter("tail=abc") == 200,
      "debug: tail clamped with default")
check(!DebugLogic.shouldListen(enabledFlag: nil,
                               hasToken: true),
      "debug: default off, no listener")
check(!DebugLogic.shouldListen(enabledFlag: false,
                               hasToken: true),
      "debug: explicit off, no listener")
check(!DebugLogic.shouldListen(enabledFlag: true,
                               hasToken: false),
      "debug: on without token, no listener")
check(DebugLogic.shouldListen(enabledFlag: true,
                              hasToken: true),
      "debug: on with token listens")
check(!DebugLogic.shouldListenOnLaunch(enabledFlag: true,
                                       hasToken: true),
      "debug: restart lands off even if left on")
var rotateCalls = 0
let rotated = DebugLogic.rotatedToken(current: dbgToken) {
    rotateCalls += 1
    return rotateCalls < 3
        ? dbgToken
        : String(repeating: "b", count: 43)
}
check(rotated == String(repeating: "b", count: 43),
      "debug: rotation replaces token")
check(DebugLogic.rotatedToken(current: dbgToken) {
        dbgToken
      } == nil,
      "debug: repeating generator yields nil, old not kept")
check(DebugLogic.rotatedToken(current: nil) { "short" }
      == nil,
      "debug: short token rejected")
// Port configurable + token persistent (0.181.0).
check(DebugLogic.validatedPort("8765") == 8765
      && DebugLogic.validatedPort(" 9000 ") == 9000
      && DebugLogic.validatedPort("1024") == 1024
      && DebugLogic.validatedPort("65535") == 65535,
      "debug: valid ports accepted")
check(DebugLogic.validatedPort("1023") == nil
      && DebugLogic.validatedPort("65536") == nil
      && DebugLogic.validatedPort("0") == nil
      && DebugLogic.validatedPort("08765") == nil
      && DebugLogic.validatedPort("87a65") == nil
      && DebugLogic.validatedPort("") == nil
      && DebugLogic.validatedPort("-1") == nil,
      "debug: invalid ports rejected")
check(DebugLogic.resolvedPort(stored: 0)
        == DebugLogic.defaultPort
      && DebugLogic.resolvedPort(stored: 99999)
        == DebugLogic.defaultPort
      && DebugLogic.resolvedPort(stored: 9001) == 9001,
      "debug: stored port resolved with fallback")
check(DebugLogic.tokenDecision(existing: dbgToken)
        == .keepExisting
      && DebugLogic.tokenDecision(existing: nil)
        == .generate
      && DebugLogic.tokenDecision(existing: "short")
        == .generate,
      "debug: existing token never refreshed")
check(DebugLogic.tokenStorage(keychain: "k",
        fallback: "f") == .keychain
      && DebugLogic.tokenStorage(keychain: nil,
        fallback: "f") == .fallbackFile
      && DebugLogic.tokenStorage(keychain: "",
        fallback: nil) == .none
      && DebugLogic.TokenStorage.fallbackFile
        .disclosure.contains("不进备份"),
      "debug: token storage disclosed")


// 13. Remote-debug bounds (0.165.0, peer review):
//     connection cap, per-source rate limit, log
//     redaction disclosure.
check(DebugLogic.admitConnection(current: 0)
      && DebugLogic.admitConnection(
        current: DebugLogic.maxConnections - 1)
      && !DebugLogic.admitConnection(
        current: DebugLogic.maxConnections)
      && !DebugLogic.admitConnection(current: -1),
      "debug: connection cap admits below, rejects at max")
check(DebugLogic.excessConnectionStatus(
        remoteAddress: "100.100.1.2") == 429
      && DebugLogic.excessConnectionStatus(
        remoteAddress: "fd7a:115c:a1e0::1") == 429
      && DebugLogic.excessConnectionStatus(
        remoteAddress: "192.168.1.2") == 429
      && DebugLogic.excessConnectionStatus(
        remoteAddress: "8.8.8.8") == nil
      && DebugLogic.excessConnectionStatus(
        remoteAddress: nil) == nil,
      "debug: over-cap allowed gets 429, others no reply")
var rate = DebugLogic.RateWindow()
var rateOK = true
for _ in 0..<DebugLogic.maxRequestsPerWindow {
    if rate.check(route: "/state", now: 1000) != nil {
        rateOK = false
    }
}
check(rateOK, "debug: rate window admits up to limit")
check(rate.check(route: "/state", now: 1000) != nil,
      "debug: rate limit blocks beyond limit")
check(rate.check(route: "/state", now: 1061) == nil,
      "debug: rate window rolls over after 60s")
var shotRate = DebugLogic.RateWindow()
var shotOK = true
for _ in 0..<DebugLogic.maxScreenshotsPerWindow {
    if shotRate.check(route: "/screenshot",
                      now: 2000) != nil { shotOK = false }
}
check(shotOK
      && shotRate.check(route: "/screenshot",
                        now: 2000) != nil
      && shotRate.check(route: "/state",
                        now: 2000) == nil,
      "debug: screenshot limit tighter than general")
check(DebugLogic.logRedactedFields.contains(
        "bearer_tokens")
      && DebugLogic.logSensitiveFields.contains(
        "pane/session/chat/host identifiers"),
      "debug: log redacted/sensitive fields disclosed")

// 13. Default-interface catalog: codex + hermes built in,
// plugin rows join via the server catalog, mode-switch set
// excludes codex (no live switch endpoint).
check(InterfaceDefaults.builtinHarnesses.map(\.id)
        == ["claude", "codex", "kimi", "agy", "hermes"],
      "interface: builtin catalog has codex and hermes")
check(InterfaceDefaults.supportsDefault("codex")
        && !InterfaceDefaults.canSwitchMode("codex")
        && InterfaceDefaults.canSwitchMode("hermes"),
      "interface: codex default only, hermes switchable")
let pluginRow = InterfaceDefaults.Harness(
    id: "my-cli", label: "My CLI",
    nativeLabel: "原生 TUI", structuredLabel: "结构化 Chat")
let withPlugin = InterfaceDefaults(
    raw: "{\"codex\":\"structured\",\"my-cli\":\"structured\"}",
    catalog: InterfaceDefaults.builtinHarnesses + [pluginRow])
check(withPlugin.mode(for: "codex") == "structured"
        && withPlugin.mode(for: "my-cli") == "structured"
        && withPlugin.mode(for: "claude") == "native"
        && withPlugin.harnessRow("my-cli")?.label == "My CLI",
      "interface: plugin catalog row parses and renders")
check(withPlugin.setting("my-cli", to: "native")
        .jsonString.contains("\"my-cli\":\"native\""),
      "interface: plugin row persists in prefs json")

// Widget tokens never render raw (0.172.0).
check(WidgetLogic.stripTokens(
        "想吃点啥？\n[[hatch_widget:widget-1]]") == "想吃点啥？",
      "widget: token stripped")
check(WidgetLogic.stripTokens("普通文本") == "普通文本"
        && !WidgetLogic.hasToken("普通文本")
        && WidgetLogic.hasToken("[[hatch_widget:x]]"),
      "widget: plain text untouched")

// Incremental merge updates known rows in place (0.176: a
// widget added to the tail row was filtered out as "known").
struct MergeRow: Identifiable, Equatable {
    var id: String
    var widgets: Int
}
let mergeBase = [MergeRow(id: "a", widgets: 0),
                 MergeRow(id: "b", widgets: 0)]
check(WidgetLogic.mergeIncremental(
        current: mergeBase,
        incoming: [MergeRow(id: "b", widgets: 6)])
      == [MergeRow(id: "a", widgets: 0),
          MergeRow(id: "b", widgets: 6)],
      "widget: incremental updates known row")
check(WidgetLogic.mergeIncremental(
        current: mergeBase,
        incoming: [MergeRow(id: "c", widgets: 1)])
      == mergeBase + [MergeRow(id: "c", widgets: 1)],
      "widget: incremental appends new row")
check(WidgetLogic.mergeIncremental(
        current: mergeBase, incoming: mergeBase) == nil,
      "widget: incremental no-change is nil")

// Multi-account profiles: save/switch ordering + dedupe.
func prof(_ id: String, _ url: String, token: Bool = true,
          used: Double, name: String = "") -> AccountProfile {
    AccountProfile(id: id, name: name, url: url,
                   usesToken: token, lastUsedAt: used)
}
var plist = [prof("a", "https://one.example", used: 100),
             prof("b", "https://two.example", used: 200)]
check(AccountProfileLogic.sorted(plist).map(\.id) == ["b", "a"],
      "accounts: most-recently-used first")
plist = AccountProfileLogic.upsert(
    plist, prof("a", "https://one.example", used: 300))
check(plist.map(\.id) == ["a", "b"] && plist.count == 2,
      "accounts: switch bumps to front, no duplicate")
plist = AccountProfileLogic.upsert(
    plist, prof("c", "https://one.example", token: false, used: 400))
check(plist.count == 3 && plist.first?.id == "c",
      "accounts: same server, second account coexists")
check(AccountProfileLogic.match(plist, url: "https://one.example",
                                usesToken: true)?.id == "a",
      "accounts: match same server+kind")
check(AccountProfileLogic.match(plist, url: "https://one.example",
                                usesToken: false)?.id == "c",
      "accounts: match distinguishes credential kind")
check(AccountProfileLogic.removing(plist, id: "c").count == 2,
      "accounts: remove one keeps others")
check(prof("x", "https://host.example", used: 0).displayName
      == "host.example",
      "accounts: display name falls back to host")
check(prof("x", "https://host.example", used: 0,
           name: " robo ").displayName == "robo",
      "accounts: custom name wins, trimmed")
check(AccountProfileLogic.normalizedURL("tmux.example/")
      == "https://tmux.example",
      "accounts: bare host gets https, slash trimmed")
check(AccountProfileLogic.normalizedURL("http://192.168.1.2:8787/")
      == "http://192.168.1.2:8787",
      "accounts: http LAN kept")
check(AccountProfileLogic.normalizedURL("ftp://x") == nil
      && AccountProfileLogic.normalizedURL("  ") == nil,
      "accounts: bad URL rejected")
let encoded = try! JSONEncoder().encode(plist)
check(try! JSONDecoder().decode([AccountProfile].self,
                                from: encoded) == plist,
      "accounts: profile list round-trips JSON")


// Splash quote duration: default 3s, 0 = off, clamped so a
// stored value can never trap the user; badge counts 3-2-1.
check(SplashQuoteLogic.defaultSeconds == 3, "splash: default 3s")
check(!SplashQuoteLogic.shouldShow(0), "splash: 0 disables")
check(SplashQuoteLogic.shouldShow(3), "splash: 3 shows")
check(SplashQuoteLogic.clamped(-5) == 0
      && SplashQuoteLogic.clamped(999) == SplashQuoteLogic.maxSeconds,
      "splash: clamped both ends")
check(SplashQuoteLogic.badgeSeconds(remaining: 2.9) == 3
      && SplashQuoteLogic.badgeSeconds(remaining: 2.0) == 2
      && SplashQuoteLogic.badgeSeconds(remaining: 0.01) == 1,
      "splash: badge rounds up, never 0")


// Workspace tabs (0.225.0): oldest -> newest, recent
// rightmost, cap 10. A B C visiting A is B C A; the
// server order dedupes recent (newest occurrence wins),
// filters non-members, and prepends members missing
// from recent in their existing order.
check(WorkspaceTabsLogic.visit(["A", "B", "C"], "A")
      == ["B", "C", "A"],
      "tabs: A B C visit A -> B C A")
check(WorkspaceTabsLogic.visit(["A", "B", "C"], "D")
      == ["A", "B", "C", "D"],
      "tabs: visit new appends rightmost")
check(WorkspaceTabsLogic.ordered(
        members: ["A", "B", "C"],
        recent: ["A", "B", "C", "A"]) == ["B", "C", "A"],
      "tabs: ordered dedupes recent, newest rightmost")
check(WorkspaceTabsLogic.ordered(
        members: ["A", "B", "C"],
        recent: ["C", "X", "A"]) == ["B", "C", "A"],
      "tabs: ordered filters non-members, missing prepends")
check(WorkspaceTabsLogic.ordered(
        members: ["A", "B", "C", "D"],
        recent: ["D", "B"]) == ["A", "C", "D", "B"],
      "tabs: missing members prepend in existing order")
check(WorkspaceTabsLogic.ordered(
        members: ["A", "A", "B"], recent: []) == ["A", "B"],
      "tabs: ordered dedupes members")
let ten = (1...10).map { "t\($0)" }
check(WorkspaceTabsLogic.visit(ten, "t11")
      == Array(ten.dropFirst()) + ["t11"],
      "tabs: visit past cap evicts oldest")
check(WorkspaceTabsLogic.visit(ten, "t1")
      == Array(ten.dropFirst()) + ["t1"],
      "tabs: visit existing at cap evicts nothing")
let twelve = (1...12).map { "t\($0)" }
check(WorkspaceTabsLogic.ordered(members: twelve,
                                 recent: twelve)
      == Array(twelve.suffix(10)),
      "tabs: ordered caps at 10, oldest evicted")
check(WorkspaceTabsLogic.replaying(
        ["A", "B", "C"],
        pending: [.visit("A"), .remove(["B"])])
      == ["C", "A"],
      "tabs: pending visit/remove replay in order")
check(WorkspaceTabsLogic.removing(["A", "B", "C"],
                                  ["B", "X"]) == ["A", "C"],
      "tabs: removing ignores unknown ids")


// Workspace tab sync owner (#413): one shared serialized
// owner, one stable key per intent, failed batches retained
// for retry, only the submitted batch acknowledged, later
// intents replayed, valid empty membership accepted, and
// first-run seed distinguished from an authoritative
// clear. The fake server mirrors HomeStore.workspace_tabs:
// seed applies only when no state row exists, each key
// applies once, visit moves to the recent tail.
final class FakeTabServer: @unchecked Sendable {
    private let lock = NSLock()
    private var row: (tabs: [String], recent: [String],
                      seen: [String])?
    init(tabs: [String]? = nil, recent: [String] = []) {
        if let tabs { row = (tabs, recent, []) }
    }
    func state() -> WorkspaceTabsLogic.ServerState {
        lock.lock(); defer { lock.unlock() }
        return WorkspaceTabsLogic.ServerState(
            tabs: row?.tabs ?? [], recent: row?.recent ?? [])
    }
    func apply(seed: [String],
               changes: [WorkspaceTabsLogic.Intent])
        -> WorkspaceTabsLogic.ServerState {
        lock.lock(); defer { lock.unlock() }
        if row == nil {
            let seeded = Array(seed.suffix(10))
            row = (seeded, seeded, [])
        }
        var tabs = row!.tabs, recent = row!.recent
        var seen = row!.seen
        for change in changes where !seen.contains(change.key) {
            seen.append(change.key)
            switch change.change {
            case .visit(let pane):
                if !tabs.contains(pane) { tabs.append(pane) }
                recent.removeAll { $0 == pane }
                recent.append(pane)
                if tabs.count > 10 {
                    tabs.removeAll { $0 == recent.removeFirst() }
                }
            case .remove(let panes):
                tabs.removeAll { panes.contains($0) }
                recent.removeAll { panes.contains($0) }
            }
        }
        row = (tabs, recent, seen)
        return WorkspaceTabsLogic.ServerState(
            tabs: tabs, recent: recent)
    }
}

final class TabSyncRecorder: @unchecked Sendable {
    private let lock = NSLock()
    private var recordedPublications:
        [WorkspaceTabsLogic.SyncOwner.Publication] = []
    private var recordedCalls:
        [(seed: [String], keys: [String])] = []
    private var recordedSeeded = 0
    let firstCallStarted = DispatchSemaphore(value: 0)
    let firstCallGate = DispatchSemaphore(value: 0)
    let sleepEntered = DispatchSemaphore(value: 0)
    let sleepGate = DispatchSemaphore(value: 0)
    var parkFirstCall = false
    var failuresBeforeSuccess = 0
    var parkSleep = false
    var publications:
        [WorkspaceTabsLogic.SyncOwner.Publication] {
        lock.lock(); defer { lock.unlock() }
        return recordedPublications
    }
    /// Server-acknowledged snapshots (queue drained):
    /// enqueue publications carry a non-empty queue.
    var applies: [[String]] {
        publications.filter { $0.queue.isEmpty }
            .map { $0.tabs }
    }
    var calls: [(seed: [String], keys: [String])] {
        lock.lock(); defer { lock.unlock() }
        return recordedCalls
    }
    var seededCount: Int {
        lock.lock(); defer { lock.unlock() }
        return recordedSeeded
    }
    func recordPublish(
        _ publication: WorkspaceTabsLogic.SyncOwner.Publication) {
        lock.lock()
        recordedPublications.append(publication)
        if publication.seeded { recordedSeeded += 1 }
        lock.unlock()
    }
    func transport(server: FakeTabServer)
        -> WorkspaceTabsLogic.SyncOwner.Transport {
        { seed, changes in
            self.lock.lock()
            self.recordedCalls.append(
                (seed, changes.map { $0.key }))
            let callIndex = self.recordedCalls.count
            let shouldFail =
                callIndex <= self.failuresBeforeSuccess
            self.lock.unlock()
            if callIndex == 1 && self.parkFirstCall {
                self.firstCallStarted.signal()
                _ = self.firstCallGate.wait(
                    timeout: .now() + 10)
            }
            if shouldFail {
                throw NSError(domain: "tabs-test", code: 1)
            }
            return server.apply(seed: seed, changes: changes)
        }
    }
    func sleeper() -> WorkspaceTabsLogic.SyncOwner.Sleeper {
        { _ in
            if self.parkSleep {
                self.sleepEntered.signal()
                _ = self.sleepGate.wait(timeout: .now() + 10)
            }
        }
    }
}

func waitForTabs(_ name: String,
                 _ condition: () -> Bool) {
    for _ in 0..<1000 {
        if condition() { return }
        Thread.sleep(forTimeInterval: 0.005)
    }
    check(false, "tabs sync: timeout waiting for \(name)")
}

let keyA = String(repeating: "a", count: 32)
let keyB = String(repeating: "b", count: 32)

// Delayed first request: A then B must reach the server
// A then B (C,A,B), never B then A (C,B,A); the first
// response acknowledges only A and replays B over it.
do {
    let server = FakeTabServer(tabs: ["A", "B", "C"],
                               recent: ["A", "B", "C"])
    let recorder = TabSyncRecorder()
    recorder.parkFirstCall = true
    let owner = WorkspaceTabsLogic.SyncOwner(
        tabs: ["A", "B", "C"], seeded: true,
        transport: recorder.transport(server: server),
        loader: { server.state() },
        sleep: recorder.sleeper(),
        onPublish: { recorder.recordPublish($0) })
    owner.enqueue(WorkspaceTabsLogic.Intent(
        key: keyA, change: .visit("A")))
    _ = recorder.firstCallStarted.wait(timeout: .now() + 10)
    owner.enqueue(WorkspaceTabsLogic.Intent(
        key: keyB, change: .visit("B")))
    check(recorder.calls.count == 1,
          "tabs sync: delayed request serializes later intent")
    recorder.firstCallGate.signal()
    waitForTabs("delayed A then B") {
        owner.pendingCount == 0 && recorder.calls.count == 2
    }
    check(recorder.calls.map { $0.keys } == [[keyA], [keyB]],
          "tabs sync: batches sent in intent order")
    check(recorder.publications.contains {
              $0.tabs == ["C", "A", "B"]
                  && $0.queue.map { $0.key } == [keyB] },
          "tabs sync: ack only submitted, later intent replays")
    check(recorder.publications.map { $0.revision }
              == Array(1...recorder.publications.count),
          "tabs sync: publication revisions monotonic")
    check(owner.tabs == ["C", "A", "B"]
          && server.state().recent == ["C", "A", "B"],
          "tabs sync: A then B delayed still ends C,A,B")
    check(owner.pendingCount == 0,
          "tabs sync: queue drained after acks")
}

// Duplicate observers forwarding the same intent apply
// and send it once, even interleaved with the next intent.
do {
    let server = FakeTabServer(tabs: ["A", "B", "C"],
                               recent: ["A", "B", "C"])
    let recorder = TabSyncRecorder()
    recorder.parkFirstCall = true
    let owner = WorkspaceTabsLogic.SyncOwner(
        tabs: ["A", "B", "C"], seeded: true,
        transport: recorder.transport(server: server),
        loader: { server.state() },
        sleep: recorder.sleeper(),
        onPublish: { recorder.recordPublish($0) })
    let intentA = WorkspaceTabsLogic.Intent(
        key: keyA, change: .visit("A"))
    owner.enqueue(intentA)
    _ = recorder.firstCallStarted.wait(timeout: .now() + 10)
    owner.enqueue(intentA)
    owner.enqueue(WorkspaceTabsLogic.Intent(
        key: keyB, change: .visit("B")))
    owner.enqueue(intentA)
    recorder.firstCallGate.signal()
    waitForTabs("duplicate observers") {
        owner.pendingCount == 0 && recorder.calls.count == 2
    }
    check(recorder.calls.flatMap { $0.keys } == [keyA, keyB],
          "tabs sync: duplicate observers send intent once")
    check(owner.tabs == ["C", "A", "B"],
          "tabs sync: duplicate observers keep C,A,B")
}

// Failed request retains the batch and retries with the
// same key; nothing is acknowledged before success.
do {
    let server = FakeTabServer(tabs: ["A", "B", "C"],
                               recent: ["A", "B", "C"])
    let recorder = TabSyncRecorder()
    recorder.failuresBeforeSuccess = 1
    recorder.parkSleep = true
    let owner = WorkspaceTabsLogic.SyncOwner(
        tabs: ["A", "B", "C"], seeded: true,
        transport: recorder.transport(server: server),
        loader: { server.state() },
        sleep: recorder.sleeper(),
        onPublish: { recorder.recordPublish($0) })
    owner.enqueue(WorkspaceTabsLogic.Intent(
        key: keyA, change: .visit("A")))
    _ = recorder.sleepEntered.wait(timeout: .now() + 10)
    check(owner.pendingCount == 1 && recorder.applies.isEmpty,
          "tabs sync: failed change retained, not acknowledged")
    recorder.sleepGate.signal()
    waitForTabs("failed retry") { recorder.applies.count == 1 }
    check(recorder.calls.map { $0.keys } == [[keyA], [keyA]],
          "tabs sync: retry reuses the stable key")
    check(owner.tabs == ["B", "C", "A"]
          && owner.pendingCount == 0,
          "tabs sync: retry applies retained visit")
}

// Clearing on another device: valid empty membership is
// accepted (strip empties) with no seed resurrection; the
// owner never touches the active conversation.
do {
    let server = FakeTabServer(tabs: [], recent: [])
    let recorder = TabSyncRecorder()
    var activeConversation = "A"
    let owner = WorkspaceTabsLogic.SyncOwner(
        tabs: ["A", "B"], seeded: true,
        transport: recorder.transport(server: server),
        loader: { server.state() },
        sleep: recorder.sleeper(),
        onPublish: { recorder.recordPublish($0) })
    owner.loadIfNeeded()
    waitForTabs("clearing on another device") {
        recorder.applies.count == 1
    }
    check(recorder.applies == [[]] && owner.tabs.isEmpty,
          "tabs sync: empty membership accepted")
    check(recorder.calls.isEmpty,
          "tabs sync: authoritative clear sends no seed")
    check(activeConversation == "A",
          "tabs sync: active conversation stays open")
    activeConversation = "B"
    _ = activeConversation
}

// First-run seed materializes when the server has no row.
do {
    let server = FakeTabServer()
    let recorder = TabSyncRecorder()
    let owner = WorkspaceTabsLogic.SyncOwner(
        tabs: ["A", "B"], seeded: false,
        transport: recorder.transport(server: server),
        loader: { server.state() },
        sleep: recorder.sleeper(),
        onPublish: { recorder.recordPublish($0) })
    owner.loadIfNeeded()
    waitForTabs("first-run seed") {
        recorder.applies.count == 1
    }
    check(recorder.calls.count == 1
          && recorder.calls[0].seed == ["A", "B"]
          && recorder.calls[0].keys.isEmpty,
          "tabs sync: first-run seed flushes once")
    check(owner.tabs == ["A", "B"] && owner.isSeeded
          && recorder.seededCount == 1
          && server.state().tabs == ["A", "B"],
          "tabs sync: first-run seed materializes")
}

// The same seed against an authoritative clear (row
// exists, empty) is ignored server-side and the clear
// applies -- seed never resurrects.
do {
    let server = FakeTabServer(tabs: [], recent: [])
    let recorder = TabSyncRecorder()
    let owner = WorkspaceTabsLogic.SyncOwner(
        tabs: ["A", "B"], seeded: false,
        transport: recorder.transport(server: server),
        loader: { server.state() },
        sleep: recorder.sleeper(),
        onPublish: { recorder.recordPublish($0) })
    owner.loadIfNeeded()
    waitForTabs("seed vs authoritative clear") {
        recorder.applies.count == 1
    }
    check(recorder.applies == [[]] && owner.tabs.isEmpty
          && owner.isSeeded
          && server.state().tabs.isEmpty,
          "tabs sync: seed does not resurrect a clear")
}

// A delayed load serializes PATCHes behind it, so its
// response cannot overwrite a newer acknowledged order.
do {
    let server = FakeTabServer(tabs: ["A", "B", "C"],
                               recent: ["A", "B", "C"])
    let recorder = TabSyncRecorder()
    let loadStarted = DispatchSemaphore(value: 0)
    let loadGate = DispatchSemaphore(value: 0)
    let owner = WorkspaceTabsLogic.SyncOwner(
        tabs: ["A", "B", "C"], seeded: true,
        transport: recorder.transport(server: server),
        loader: {
            loadStarted.signal()
            _ = loadGate.wait(timeout: .now() + 10)
            return server.state()
        },
        sleep: recorder.sleeper(),
        onPublish: { recorder.recordPublish($0) })
    owner.loadIfNeeded()
    _ = loadStarted.wait(timeout: .now() + 10)
    owner.enqueue(WorkspaceTabsLogic.Intent(
        key: keyA, change: .visit("A")))
    check(recorder.calls.isEmpty,
          "tabs sync: delayed load serializes patch")
    loadGate.signal()
    waitForTabs("delayed load then patch") {
        owner.pendingCount == 0 && recorder.calls.count == 1
    }
    check(owner.tabs == ["B", "C", "A"]
          && recorder.calls.map { $0.keys } == [[keyA]],
          "tabs sync: load replay then patch ack")
}

// Restored unconfirmed intents keep their keys and send
// before any new load.
do {
    let server = FakeTabServer(tabs: ["A", "B", "C"],
                               recent: ["A", "B", "C"])
    let recorder = TabSyncRecorder()
    let owner = WorkspaceTabsLogic.SyncOwner(
        tabs: ["B", "C", "A"], seeded: true,
        pending: [WorkspaceTabsLogic.Intent(
            key: keyA, change: .visit("A"))],
        transport: recorder.transport(server: server),
        loader: { server.state() },
        sleep: recorder.sleeper(),
        onPublish: { recorder.recordPublish($0) })
    owner.loadIfNeeded()
    waitForTabs("restored pending") {
        recorder.applies.count == 1
    }
    check(recorder.calls.map { $0.keys } == [[keyA]]
          && owner.tabs == ["B", "C", "A"]
          && owner.pendingCount == 0,
          "tabs sync: restored pending keeps its key")
}


// Publication race (#413): pause the old ack inside its
// publication (before the persistence write), enqueue a
// newer visit from another thread, then resume. The
// newer enqueue must not persist ahead of the ack: final
// persisted queue keeps the newer key and the visible
// order includes both visits. (Unlock-then-publish let
// the ack's empty queue overwrite the newer intent.)
final class TabRaceState: @unchecked Sendable {
    private let lock = NSLock()
    private var persistedKeys: [String] = []
    private var persistedTabs: [String] = []
    private var callCount = 0
    private var pausedOnce = false
    func nextCall() -> Int {
        lock.lock(); defer { lock.unlock() }
        callCount += 1
        return callCount
    }
    func shouldPauseAck(queueEmpty: Bool) -> Bool {
        lock.lock(); defer { lock.unlock() }
        let pause = queueEmpty && !pausedOnce
        if pause { pausedOnce = true }
        return pause
    }
    func persist(keys: [String], tabs: [String]) {
        lock.lock()
        persistedKeys = keys
        persistedTabs = tabs
        lock.unlock()
    }
    var keys: [String] {
        lock.lock(); defer { lock.unlock() }
        return persistedKeys
    }
    var tabs: [String] {
        lock.lock(); defer { lock.unlock() }
        return persistedTabs
    }
}
do {
    let server = FakeTabServer(tabs: ["A", "B", "C"],
                               recent: ["A", "B", "C"])
    let state = TabRaceState()
    let ackEntered = DispatchSemaphore(value: 0)
    let ackGate = DispatchSemaphore(value: 0)
    let secondCallStarted = DispatchSemaphore(value: 0)
    let secondCallGate = DispatchSemaphore(value: 0)
    let owner = WorkspaceTabsLogic.SyncOwner(
        tabs: ["A", "B", "C"], seeded: true,
        transport: { seed, changes in
            if state.nextCall() == 2 {
                secondCallStarted.signal()
                _ = secondCallGate.wait(timeout: .now() + 10)
            }
            return server.apply(seed: seed, changes: changes)
        },
        loader: { server.state() },
        sleep: { _ in },
        onPublish: { publication in
            // Pause only the ack publication (queue drained
            // by the ack), before its persistence write.
            if state.shouldPauseAck(
                queueEmpty: publication.queue.isEmpty) {
                ackEntered.signal()
                _ = ackGate.wait(timeout: .now() + 10)
            }
            state.persist(
                keys: publication.queue.map { $0.key },
                tabs: publication.tabs)
        })
    owner.enqueue(WorkspaceTabsLogic.Intent(
        key: keyA, change: .visit("A")))
    _ = ackEntered.wait(timeout: .now() + 10)
    let enqueueStarted = DispatchSemaphore(value: 0)
    DispatchQueue.global().async {
        enqueueStarted.signal()
        owner.enqueue(WorkspaceTabsLogic.Intent(
            key: keyB, change: .visit("B")))
    }
    _ = enqueueStarted.wait(timeout: .now() + 10)
    // Give the enqueue thread time to reach the owner lock;
    // it must still be blocked behind the paused ack.
    Thread.sleep(forTimeInterval: 0.15)
    check(state.keys == [keyA],
          "tabs sync: newer enqueue cannot publish before old ack")
    ackGate.signal()
    _ = secondCallStarted.wait(timeout: .now() + 10)
    check(state.keys == [keyB],
          "tabs sync: restored pending keeps newer key after ack")
    check(state.tabs == ["C", "A", "B"]
          && owner.tabs == ["C", "A", "B"],
          "tabs sync: visible order after paused ack resumes")
    secondCallGate.signal()
    waitForTabs("paused ack drain") { owner.pendingCount == 0 }
}

// Retired owner (#413 profile isolation): a delayed PATCH
// completing after invalidate() (profile switch/logout/
// credential change) publishes nothing and acknowledges
// nothing; the persisted queue keeps its key so the next
// owner for that profile resends the same intent.
do {
    let server = FakeTabServer(tabs: ["A", "B"],
                               recent: ["A", "B"])
    let recorder = TabSyncRecorder()
    recorder.parkFirstCall = true
    let owner = WorkspaceTabsLogic.SyncOwner(
        tabs: ["A", "B"], seeded: true,
        transport: recorder.transport(server: server),
        loader: { server.state() },
        sleep: recorder.sleeper(),
        onPublish: { recorder.recordPublish($0) })
    let intent = WorkspaceTabsLogic.Intent(
        key: keyA, change: .visit("A"))
    owner.enqueue(intent)
    _ = recorder.firstCallStarted.wait(timeout: .now() + 10)
    let publishedBeforeRetire = recorder.publications.count
    owner.invalidate()
    recorder.firstCallGate.signal()
    Thread.sleep(forTimeInterval: 0.2)
    check(recorder.publications.count == publishedBeforeRetire,
          "tabs sync: retired owner late completion publishes nothing")
    check(owner.pendingCount == 1 && owner.isRetired,
          "tabs sync: retired owner keeps pending key unacknowledged")
    owner.enqueue(WorkspaceTabsLogic.Intent(
        key: keyB, change: .visit("B")))
    owner.loadIfNeeded()
    Thread.sleep(forTimeInterval: 0.1)
    check(recorder.calls.count == 1
          && owner.pendingCount == 1,
          "tabs sync: retired owner accepts no new work")
    // Switching back: a fresh owner restores the same
    // pending intent and drains it with the same key.
    let recorder2 = TabSyncRecorder()
    let owner2 = WorkspaceTabsLogic.SyncOwner(
        tabs: ["B", "A"], seeded: true, pending: [intent],
        transport: recorder2.transport(server: server),
        loader: { server.state() },
        sleep: recorder2.sleeper(),
        onPublish: { recorder2.recordPublish($0) })
    check(owner2.generation != owner.generation,
          "tabs sync: new owner gets a fresh generation")
    owner2.loadIfNeeded()
    waitForTabs("switch back pending") {
        owner2.pendingCount == 0
    }
    check(recorder2.calls.map { $0.keys } == [[keyA]]
          && owner2.tabs == ["B", "A"],
          "tabs sync: switch back resends pending with same key")
}

// 14. Chatroom message merge: incremental after_seq pages
//     dedupe by seq, sort, cap the rendered tail, and an
//     unchanged page is nil so the poll writes no state.
func roomMsg(_ seq: Int, _ body: String = "") -> RoomMessage {
    RoomMessage(seq: seq, senderRef: "pane:%1",
                senderName: "甲", kind: "agent",
                body: body.isEmpty ? "m\(seq)" : body)
}
check(RoomLogic.mergeMessages(current: [], incoming: []) == nil,
      "room: empty page is nil")
check(RoomLogic.mergeMessages(
        current: [roomMsg(1)], incoming: [roomMsg(1)]) == nil,
      "room: re-polled overlap is nil (no state write)")
let roomMerged = RoomLogic.mergeMessages(
    current: [roomMsg(2), roomMsg(1)],
    incoming: [roomMsg(3), roomMsg(2, "edited")])
check(roomMerged?.map(\.seq) == [1, 2, 3],
      "room: merge dedupes and sorts by seq")
check(roomMerged?[1].body == "edited",
      "room: incoming wins for a known seq")
let roomCapped = RoomLogic.mergeMessages(
    current: (1...10).map { roomMsg($0) },
    incoming: [roomMsg(11)], cap: 5)
check(roomCapped?.map(\.seq) == [7, 8, 9, 10, 11],
      "room: merge tail-caps the rendered rows")
check(RoomLogic.lastSeq(of: [roomMsg(3), roomMsg(9)]) == 9
      && RoomLogic.lastSeq(of: []) == 0,
      "room: lastSeq is the after_seq cursor")
// Mentions: @display_name and @member_ref, roster order,
// longest name not shadowed by a prefix member.
let roomMembers = [
    RoomMember(memberRef: "%1", kind: "pane",
               displayName: "Annie"),
    RoomMember(memberRef: "%2", kind: "pane",
               displayName: "Annie Lee"),
    RoomMember(memberRef: "host~%3", kind: "pane",
               displayName: "小助手"),
]
check(RoomLogic.mentions(in: "@Annie Lee 看一下",
                         members: roomMembers)
      == ["%2"],
      "room: exact mention longest token wins, no prefix wake")
check(RoomLogic.mentions(
        in: "@%40 hi",
        members: [RoomMember(memberRef: "%4", kind: "pane",
                             displayName: "#1 codex"),
                  RoomMember(memberRef: "%40", kind: "pane",
                             displayName: "#2 codex")])
      == ["%40"]
      && RoomLogic.mentions(
        in: "@#1 codex2 hi",
        members: [RoomMember(memberRef: "%4", kind: "pane",
                             displayName: "#1 codex")]).isEmpty
      && RoomLogic.mentions(
        in: "@#1 codex hi",
        members: [RoomMember(memberRef: "%4", kind: "pane",
                             displayName: "#1 codex")])
      == ["%4"],
      "room: @%40 cannot wake %4, exact tokens only")
check(RoomLogic.mentions(in: "@host~%3 hi",
                         members: roomMembers)
      == ["host~%3"],
      "room: mention by member_ref")
check(RoomLogic.mentions(in: "@all 全体看一下",
                         members: roomMembers) == ["all"]
      && RoomLogic.mentions(in: "@allison hi",
                            members: roomMembers).isEmpty
      && RoomLogic.mentions(in: "邮箱 a@all 不是提及",
                            members: roomMembers).isEmpty,
      "room: @all is a whole-token mention")
check(RoomLogic.mentions(in: "没有提及", members: roomMembers)
      .isEmpty,
      "room: no @, no mentions")
check(RoomLogic.paneTarget(paneId: "%12") == "%12"
      && RoomLogic.paneTarget(paneId: "host~%3") == "host~%3",
      "room: add-member target is the pane id (Bot chats too)")
// Delivery aggregation + unsettled cursor.
let roomDeliveries = [
    RoomDelivery(memberRef: "%1", state: "delivered"),
    RoomDelivery(memberRef: "%2", state: "uncertain"),
    RoomDelivery(memberRef: "%3", state: "failed"),
    RoomDelivery(memberRef: "%4", state: "queued"),
    RoomDelivery(memberRef: "%5", state: "skipped"),
]
check(RoomLogic.deliveryLabel(roomDeliveries)
      == "已投递 1/5 · 等待 1 · 不确定 1 · 失败 1 · 已跳过 1"
      && RoomLogic.deliveryLabel([]) == nil,
      "room: delivery label aggregates states")
check(RoomLogic.deliveryKind("submitted") == .submitted
      && RoomLogic.deliveryLabel(
        [RoomDelivery(memberRef: "%1", state: "submitted")])
      == "已提交 1/1",
      "room: submitted renders as 已提交, not waiting")
let unsettledMsg = RoomMessage(
    seq: 7, deliveries: [RoomDelivery(memberRef: "%1",
                                      state: "uncertain")])
let submittedMsg = RoomMessage(
    seq: 8, deliveries: [RoomDelivery(memberRef: "%1",
                                      state: "submitted")])
check(RoomLogic.unsettledSeqs(
        [roomMsg(9), unsettledMsg, submittedMsg]) == [7]
      && RoomLogic.unsettledSeqs([roomMsg(9)]).isEmpty,
      "room: unsettled seqs refresh by seq, submitted terminal")
// Contiguous cursor: gaps and POST jumps never advance it.
check(RoomLogic.advanceCursor(
        5, messages: [roomMsg(6), roomMsg(8)]) == 6
      && RoomLogic.advanceCursor(
        5, messages: [roomMsg(8)]) == 5
      && RoomLogic.advanceCursor(
        5, messages: [roomMsg(6), roomMsg(7), roomMsg(8)]) == 8,
      "room: cursor advances only across contiguous seqs")
let roomHistory = RoomLogic.mergeMessages(
    current: [], incoming: (1...620).map { roomMsg($0) })
check(roomHistory?.count == 500
      && roomHistory?.first?.seq == 121
      && roomHistory?.last?.seq == 620,
      "room: history over 500 caps to the newest 500")
// Owner gate: server capabilities, not owner_ref guessing.
// An agent-created room (owner_ref is a pane) still gives
// the human owner controls when capabilities say so.
let agentRoomJSON = """
{"id": "r", "name": "群", "owner_ref": "%9",
 "capabilities": {"human_owner": true, "can_pause": true,
  "can_issue_grants": true, "can_revoke_grants": true,
  "can_set_roles": true, "can_create_harness": true,
  "can_invite": true, "mention_only_enforced": true,
  "grant_ops": ["read", "create_room", "create_harness"],
  "roles": ["coordinator", "member", "observer"]}}
"""
let agentRoom = try! JSONDecoder().decode(
    Room.self, from: Data(agentRoomJSON.utf8))
check(RoomLogic.humanIsOwner(room: agentRoom,
                             members: roomMembers)
      && agentRoom.caps.canIssueGrants
      && agentRoom.caps.grantOps.contains("create_harness"),
      "room: capabilities gate owner actions, agent room too")
// Timestamps: epoch number/string, milliseconds, ISO-8601.
check(RoomLogic.epoch("1700000000") == 1700000000,
      "room: epoch seconds string")
check(RoomLogic.epoch("1700000000000") == 1700000000,
      "room: epoch milliseconds folded to seconds")
check(RoomLogic.epoch("2023-11-14T22:13:20Z") == 1700000000,
      "room: ISO-8601 timestamp")
check(RoomLogic.epoch(nil) == nil
      && RoomLogic.epoch("garbage") == nil,
      "room: bad timestamp is nil")
check(RoomLogic.relativeLabel("1700000000", now: 1700000030)
      == "刚刚"
      && RoomLogic.relativeLabel("1700000000", now: 1700001800)
          == "30 分钟"
      && RoomLogic.relativeLabel(nil, now: 1700000000) == nil,
      "room: relative label wording")
// Tolerant decode: numeric id/timestamps, unknown settings
// keys preserved for the PATCH round-trip.
let roomJSON = """
{"id": 7, "name": "群", "topic": "t", "member_count": "3",
 "last_seq": 42, "last_message_at": 1700000000,
 "agent_paused": true,
 "settings": {"mention_only": true, "future_key": {"x": 1}}}
"""
let decodedRoom = try! JSONDecoder().decode(
    Room.self, from: Data(roomJSON.utf8))
check(decodedRoom.id == "7" && decodedRoom.memberCount == 3
      && decodedRoom.lastSeq == 42
      && decodedRoom.lastMessageAt == "1700000000"
      && decodedRoom.agentPaused
      && decodedRoom.mentionOnly
      && decodedRoom.settings["future_key"]
          == .object(["x": .number(1)]),
      "room: tolerant decode keeps unknown settings")
let roomMsgJSON = """
{"seq": "5", "room_id": 7, "sender_ref": "%1",
 "sender_name": "甲", "kind": "system", "body": "乙 加入",
 "mentions": ["%2"], "reply_to": 4, "hop": 1,
 "deliveries": [{"member_ref": "%2", "state": "uncertain"},
                {"member_ref": "%3"}]}
"""
let decodedMsg = try! JSONDecoder().decode(
    RoomMessage.self, from: Data(roomMsgJSON.utf8))
check(decodedMsg.seq == 5 && decodedMsg.roomId == "7"
      && decodedMsg.isSystem && decodedMsg.replyTo == 4
      && decodedMsg.mentions == ["%2"]
      && decodedMsg.deliveries.count == 2
      && decodedMsg.deliveries[1].state == nil,
      "room: message tolerant decode with deliveries")
// Missing fields never crash: no settings = mention-only
// default, not paused; grant id/token spellings tolerant.
let bareRoom = try! JSONDecoder().decode(
    Room.self, from: Data(#"{"id":"r2","name":"群"}"#.utf8))
check(bareRoom.mentionOnly && !bareRoom.agentPaused
      && bareRoom.settings.isEmpty,
      "room: bare room defaults to explicit-mention wake")
let grantJSON = #"{"grant_id":"g1","member_ref":"%2","token":"tok"}"#
let decodedGrant = try! JSONDecoder().decode(
    RoomGrant.self, from: Data(grantJSON.utf8))
check(decodedGrant.id == "g1"
      && decodedGrant.memberRef == "%2"
      && !decodedGrant.managed && decodedGrant.isActive,
      "room: grant tolerant decode, legacy token ignored")


// Room alignment (Web 0.231.4): managed access first,
// then attachments, translation mentions, avatars,
// directory. Managed grants never carry a token in the
// model; legacy manual grants only drive 替换授权.
let alignMember = RoomMember(
    memberRef: "%10", kind: "pane", displayName: "甲",
    role: "member", state: "joined", provider: "codex",
    avatar: "fox", hasReadGrant: true, observer: false)
let alignObserver = RoomMember(
    memberRef: "%11", displayName: "乙", role: "observer",
    state: "joined")
let alignFlagObserver = RoomMember(
    memberRef: "%12", displayName: "丙", role: "member",
    state: "joined", observer: true)
let alignInvited = RoomMember(
    memberRef: "%13", displayName: "丁", role: "member",
    state: "invited")
let alignCoordinator = RoomMember(
    memberRef: "%14", displayName: "戊", role: "coordinator",
    state: "joined")
let alignOwner = RoomMember(
    memberRef: "%15", displayName: "己", role: "owner",
    state: "joined")
check(alignMember.isOnline && !alignInvited.isOnline
      && alignObserver.isObserver
      && alignFlagObserver.isObserver
      && alignInvited.isInvited
      && alignCoordinator.isOwnerOrCoordinator
      && alignOwner.isOwnerOrCoordinator
      && !alignMember.isOwnerOrCoordinator,
      "room align: joined online, invited not, observer/roles")
check(RoomLogic.basicOps(for: alignMember)
        == ["read", "join", "leave", "send"]
      && RoomLogic.basicOps(for: alignObserver)
        == ["read", "join", "leave"]
      && RoomLogic.basicOps(for: alignFlagObserver)
        == ["read", "join", "leave"],
      "room align: basic ops exact order, observer no send")
let alignCapsOps = ["send", "read", "invite", "create_room",
                    "remove", "resolve", "create_harness",
                    "join", "leave", "read"]
check(RoomLogic.grantOpsChoices(capsOps: alignCapsOps,
                                member: alignMember)
        == ["send", "read", "create_room", "join", "leave"]
      && RoomLogic.grantOpsChoices(capsOps: alignCapsOps,
                                   member: alignObserver)
        == ["read", "create_room", "join", "leave"]
      && RoomLogic.grantOpsChoices(capsOps: alignCapsOps,
                                   member: alignInvited)
        == ["send", "read", "join", "leave"]
      && RoomLogic.grantOpsChoices(capsOps: alignCapsOps,
                                   member: alignCoordinator)
        == ["send", "read", "invite", "create_room",
            "remove", "resolve", "create_harness",
            "join", "leave"],
      "room align: grant choices filter privileged/send/create_room, caps order kept")
check(RoomLogic.lockedGrantOps(for: alignMember) == ["read"]
      && RoomLogic.lockedGrantOps(for: alignInvited)
        == ["read", "join"]
      && RoomLogic.lockedGrantOps(for: alignObserver) == ["read"],
      "room align: locked ops read always, join when invited")
// Access state: none -> 授权, manual -> 替换授权,
// managed (even beside manual) -> 已授权; revoked grants
// and other members' grants never count.
let manualGrant = RoomGrant(
    id: "g-manual", memberRef: "%10", state: "active",
    ops: ["read", "send"], managed: false)
let managedGrant = RoomGrant(
    id: "g-managed", memberRef: "%10", state: "active",
    ops: ["read", "join", "leave", "send"], managed: true)
let revokedManaged = RoomGrant(
    id: "g-old", memberRef: "%10", state: "revoked",
    ops: ["read"], active: false, managed: true)
check(RoomLogic.accessState(grants: [], memberRef: "%10") == .none
      && RoomLogic.accessLabel(grants: [], memberRef: "%10")
        == "授权"
      && RoomLogic.accessState(grants: [manualGrant],
                               memberRef: "%10") == .manual
      && RoomLogic.accessLabel(grants: [manualGrant],
                               memberRef: "%10") == "替换授权"
      && RoomLogic.accessState(
            grants: [manualGrant, managedGrant],
            memberRef: "%10") == .managed
      && RoomLogic.accessLabel(
            grants: [manualGrant, managedGrant],
            memberRef: "%10") == "已授权"
      && RoomLogic.accessState(grants: [revokedManaged],
                               memberRef: "%10") == .none
      && RoomLogic.accessState(grants: [managedGrant],
                               memberRef: "%99") == .none
      && RoomLogic.activeGrants(
            [manualGrant, revokedManaged, managedGrant],
            memberRef: "%10").map(\.id)
        == ["g-manual", "g-managed"],
      "room align: manual-to-managed access state and labels")
// Defaults: active union, else basicOps only — a
// coordinator with no grant does not silently gain
// privileged ops; stale ineligible ops drop from union.
check(RoomLogic.defaultGrantOps(active: [],
                                member: alignCoordinator)
        == ["read", "join", "leave", "send"]
      && RoomLogic.defaultGrantOps(active: [],
                                   member: alignObserver)
        == ["read", "join", "leave"]
      && RoomLogic.defaultGrantOps(
            active: [manualGrant,
                     RoomGrant(id: "g2", memberRef: "%10",
                               ops: ["send", "invite"])],
            member: alignMember) == ["read", "send"]
      && RoomLogic.defaultGrantOps(
            active: [RoomGrant(id: "g3", memberRef: "%11",
                               ops: ["read", "send", "invite"])],
            member: alignObserver) == ["read"]
      && RoomLogic.defaultGrantOps(
            active: [revokedManaged], member: alignMember)
        == ["read", "join", "leave", "send"],
      "room align: default ops active union else basic only")
check(RoomLogic.harnessName(provider: "codex") == "Codex"
      && RoomLogic.harnessName(provider: "kimi") == "Kimi"
      && RoomLogic.harnessName(provider: "kimi-code") == "Kimi"
      && RoomLogic.harnessName(provider: "claude")
        == "Claude Code"
      && RoomLogic.harnessName(provider: "hermes") == "Hermes"
      && RoomLogic.harnessName(provider: "agy") == "Antigravity"
      && RoomLogic.harnessName(provider: "my-cli") == "my-cli"
      && RoomLogic.harnessName(provider: "") == "未知工具"
      && RoomLogic.harnessName(provider: nil) == "未知工具"
      && RoomLogic.memberMeta(alignMember)
        == "Codex · member · joined"
      && RoomLogic.memberMeta(RoomMember(memberRef: "%x"))
        == nil,
      "room align: harness names and member meta")
// Delivery explanations: exact Web wording per category,
// exhausted before busy, unknown never echoes raw error.
check(RoomLogic.deliveryExplanation(
        "waiting for room read grant") == "等待聊天室读取授权"
      && RoomLogic.deliveryExplanation(
        "waiting for native conversation id")
        == "正在连接成员会话，自动重试中"
      && RoomLogic.deliveryExplanation(
        "cannot verify bound conversation identity")
        == "无法核对会话，请检查成员 Chat"
      && RoomLogic.deliveryExplanation(
        "busy; busy retry exhausted")
        == "等待超时，请检查后重试"
      && RoomLogic.deliveryExplanation("target busy") == "成员忙碌"
      && RoomLogic.deliveryExplanation(
        "permission decision required")
        == "成员等待确认"
      && RoomLogic.deliveryExplanation("ambiguous result")
        == "无法确认成员是否空闲"
      && RoomLogic.deliveryExplanation("binding changed")
        == "会话已变更，请核对成员"
      && RoomLogic.deliveryExplanation("something else")
        == "暂未送达，请检查成员 Chat"
      && RoomLogic.deliveryExplanation(nil) == nil
      && RoomLogic.deliveryExplanation("  ") == nil,
      "room align: delivery error explanations")
// 已接单 counts only finite started_at > 0; pending is
// waiting/unsettled, submitted stays terminal.
let startedDelivery = RoomDelivery(
    memberRef: "%10", state: "submitted",
    startedAt: 1_700_000_000)
check(RoomLogic.deliveryLabel([startedDelivery])
        == "已提交 1/1 · 已接单 1"
      && RoomLogic.deliveryLabel(
            [RoomDelivery(memberRef: "%10",
                          state: "submitted", startedAt: 0)])
        == "已提交 1/1"
      && RoomLogic.deliveryLabel(
            [RoomDelivery(memberRef: "%10",
                          state: "submitted", startedAt: -5)])
        == "已提交 1/1"
      && !RoomDelivery(memberRef: "%10",
                       startedAt: .infinity).hasStarted
      && !RoomDelivery(memberRef: "%10",
                       startedAt: .nan).hasStarted
      && RoomLogic.deliveryKind("pending") == .waiting
      && RoomLogic.unsettledSeqs(
            [RoomMessage(seq: 20, deliveries: [
                RoomDelivery(memberRef: "%10",
                             state: "pending")]),
             RoomMessage(seq: 21, deliveries: [startedDelivery])])
        == [20],
      "room align: started_at receipt, pending unsettled")
// Avatars: 16 presets in Web order; empty/unknown resets
// to the initial-letter fallback.
check(RoomLogic.avatarPresets.map(\.id)
        == ["fox", "owl", "panda", "orca", "cat", "dog",
            "frog", "bee", "octopus", "lion", "robot",
            "alien", "rocket", "moon", "sun", "tree"]
      && RoomLogic.avatarPresets.map(\.emoji)
        == ["🦊", "🦉", "🐼", "🐳", "🐱", "🐶", "🐸", "🐝",
            "🐙", "🦁", "🤖", "👽", "🚀", "🌙", "☀️", "🌲"]
      && RoomLogic.avatarIcon("fox", fallbackName: "甲") == "🦊"
      && RoomLogic.avatarIcon("", fallbackName: "甲") == "甲"
      && RoomLogic.avatarIcon(nil, fallbackName: " Annie ")
        == "A"
      && RoomLogic.avatarIcon("unknown", fallbackName: "乙")
        == "乙"
      && RoomLogic.avatarIcon(nil, fallbackName: "") == "?",
      "room align: avatar presets and reset fallback")
// Upload limits/token + translation mention preservation.
let freshUploadToken = RoomLogic.newUploadToken()
check(RoomLogic.maxUploadFiles == 8
      && RoomLogic.maxUploadBytes == 32 * 1024 * 1024
      && RoomLogic.uploadChunkBytes == 4 * 1024 * 1024
      && RoomLogic.isValidUploadToken(
            String(repeating: "a", count: 24))
      && RoomLogic.isValidUploadToken(
            String(repeating: "0123456789abcdef", count: 2))
      && !RoomLogic.isValidUploadToken(
            String(repeating: "a", count: 23))
      && !RoomLogic.isValidUploadToken(
            String(repeating: "a", count: 33))
      && !RoomLogic.isValidUploadToken(
            String(repeating: "A", count: 24))
      && !RoomLogic.isValidUploadToken(
            String(repeating: "g", count: 24))
      && freshUploadToken.count == 24
      && RoomLogic.isValidUploadToken(freshUploadToken),
      "room align: upload limits and token validation")
check(RoomLogic.mentionsPreserved(before: ["%1", "%2"],
                                  after: ["%1", "%2"])
      && !RoomLogic.mentionsPreserved(before: ["%1", "%2"],
                                      after: ["%2", "%1"])
      && !RoomLogic.mentionsPreserved(before: ["%1"],
                                      after: ["%1", "%2"])
      && RoomLogic.mentionsPreserved(before: [], after: []),
      "room align: translation preserves mentions exactly")
// Unique mention tokens (Web uniqueToken): ambiguous
// display names fall back to member_ref and stop being
// wake tokens; the ref itself still wakes exactly one.
let dupNameA = RoomMember(memberRef: "%21",
                          displayName: "同名")
let dupNameB = RoomMember(memberRef: "%22",
                          displayName: "同名")
let refNameClash = RoomMember(memberRef: "%23",
                              displayName: "%24")
let refOwner = RoomMember(memberRef: "%24",
                          displayName: "丁")
let allNamed = RoomMember(memberRef: "%25",
                          displayName: "all")
var emptyNamed = RoomMember(memberRef: "%26",
                            displayName: "戊")
emptyNamed.displayName = ""
let uniqueRoster = [dupNameA, dupNameB, refNameClash,
                    refOwner, allNamed, emptyNamed,
                    alignMember]
check(RoomLogic.uniqueMentionToken(alignMember,
                                   members: uniqueRoster)
        == "甲"
      && RoomLogic.uniqueMentionToken(dupNameA,
                                      members: uniqueRoster)
        == "%21"
      && RoomLogic.uniqueMentionToken(dupNameB,
                                      members: uniqueRoster)
        == "%22"
      && RoomLogic.uniqueMentionToken(refNameClash,
                                      members: uniqueRoster)
        == "%23"
      && RoomLogic.uniqueMentionToken(allNamed,
                                      members: uniqueRoster)
        == "%25"
      && RoomLogic.uniqueMentionToken(emptyNamed,
                                      members: uniqueRoster)
        == "%26",
      "room align: unique mention token fallbacks")
check(RoomLogic.mentions(in: "@同名 看一下",
                         members: uniqueRoster).isEmpty
      && RoomLogic.mentions(in: "@%21 看一下",
                            members: uniqueRoster) == ["%21"]
      && RoomLogic.mentions(in: "@甲 看一下",
                            members: uniqueRoster) == ["%10"],
      "room align: duplicated name wakes nobody, ref wakes one")
// Decode fixtures: directory/provider/has_read/avatar,
// attachments, delivery error/started, managed grant with
// a legacy token key that must be ignored, grant_id wins
// over id.
let alignRoom = try! JSONDecoder().decode(
    Room.self, from: Data(
        #"{"id":"r9","name":"群","directory":"/work/room"}"#.utf8))
let alignDecodedMember = try! JSONDecoder().decode(
    RoomMember.self, from: Data(#"""
    {"member_ref":"%10","display_name":"甲","role":"member",
     "state":"joined","provider":"kimi-code","avatar":"owl",
     "has_read_grant":true,"observer":false}
    """#.utf8))
let alignResetMember = try! JSONDecoder().decode(
    RoomMember.self, from: Data(
        #"{"member_ref":"%11","display_name":"乙","avatar":""}"#.utf8))
check(alignRoom.directory == "/work/room"
      && alignDecodedMember.provider == "kimi-code"
      && alignDecodedMember.avatar == "owl"
      && alignDecodedMember.hasReadGrant == true
      && alignDecodedMember.observer == false
      && alignDecodedMember.isOnline
      && alignResetMember.avatar == nil
      && RoomLogic.avatarIcon(alignResetMember.avatar,
                              fallbackName: "乙") == "乙",
      "room align: directory/member decode, avatar reset")
let alignMessage = try! JSONDecoder().decode(
    RoomMessage.self, from: Data(#"""
    {"seq":31,"body":"看附件","wake":true,
     "attachments":[{"id":"a1","name":"note.txt","size":123,
                      "sha256":"abc123"},
                     {"id":2,"name":"big.bin","size":"33554432"}],
     "deliveries":[{"member_ref":"%10","state":"pending",
                     "error":"waiting room read grant",
                     "attempts":2,"next_at":1700000100,
                     "updated_at":"1700000050",
                     "started_at":0},
                    {"member_ref":"%11","state":"submitted",
                     "started_at":1700000060.5}]}
    """#.utf8))
check(alignMessage.wake == true
      && alignMessage.attachments.count == 2
      && alignMessage.attachments[0]
        == RoomAttachment(id: "a1", name: "note.txt",
                          size: 123, sha256: "abc123")
      && alignMessage.attachments[1].id == "2"
      && alignMessage.attachments[1].size == 33_554_432
      && alignMessage.deliveries[0].error
        == "waiting room read grant"
      && alignMessage.deliveries[0].attempts == 2
      && alignMessage.deliveries[0].nextAt == 1_700_000_100
      && alignMessage.deliveries[0].updatedAt == 1_700_000_050
      && !alignMessage.deliveries[0].hasStarted
      && alignMessage.deliveries[1].hasStarted
      && RoomLogic.unsettledSeqs([alignMessage]) == [31],
      "room align: attachment/delivery decode")
let alignManaged = try! JSONDecoder().decode(
    RoomGrant.self, from: Data(#"""
    {"grant_id":"g-managed","id":"ignored","member_ref":"%10",
     "state":"active","ops":["read","send"],"managed":true,
     "token":"must-not-be-stored"}
    """#.utf8))
check(alignManaged.id == "g-managed" && alignManaged.managed
      && alignManaged.ops == ["read", "send"]
      && RoomLogic.accessLabel(grants: [alignManaged],
                               memberRef: "%10") == "已授权",
      "room align: managed grant decode ignores token key")

// 0.231.5 roster: departed members retire from roster and
// mentions, history keeps its sender, re-add is allowed.
let rosterJoined = RoomMember(memberRef: "%1", kind: "pane",
                              displayName: "甲", state: "joined")
let rosterInvited = RoomMember(memberRef: "%2", kind: "pane",
                               displayName: "乙", state: "invited")
let rosterLeft = RoomMember(memberRef: "%3", kind: "pane",
                            displayName: "丙", state: "left")
let rosterRemoved = RoomMember(memberRef: "%4", kind: "pane",
                               displayName: "丁", state: "REMOVED")
let rosterAll = [rosterJoined, rosterInvited, rosterLeft,
                 rosterRemoved]
check(RoomLogic.roster(rosterAll).map(\.memberRef) == ["%1", "%2"]
      && rosterLeft.isDeparted && rosterRemoved.isDeparted
      && !rosterJoined.isDeparted && !rosterInvited.isDeparted,
      "room roster: left/removed retire, joined/invited stay")
check(RoomLogic.mentions(in: "@丙 @丁 @甲 看一下",
                         members: rosterAll) == ["%1"],
      "room roster: departed members cannot be mentioned")
check(RoomLogic.roster([rosterLeft]).isEmpty
      && RoomLogic.mentions(in: "@all", members: [rosterLeft])
        == ["all"],
      "room roster: empty live roster still allows @all token")



// Relay timeline (#225 review): receipt validity, merge
// ordering, dedupe, 500-row cap, scope gate. Fixtures are
// deterministic; delayed responses are simulated by
// capturing a generation, changing scope, then delivering.
struct RelayMsgFixture: RelayTimelineMessage {
    var id: String
    var timestamp: String? = nil
    var text: String? = nil
    var role: String? = "user"
}
struct RelayCallFixture: RelayTimelineCall {
    var id: String
    var created: Double? = nil
    var receivedAt: Double? = nil
    var status: String? = nil
    var progress: String? = nil
    var returnState: String? = nil
    var taskStage: String? = nil
    var source: String? = nil
    var relayAsk: Bool? = nil
    var reply: String? = nil
    func withoutReply() -> RelayCallFixture {
        var copy = self; copy.reply = nil; return copy
    }
}
func relayIds(
    _ items: [RelayTimelineItem<RelayMsgFixture, RelayCallFixture>]
) -> [String] { items.map(\.id) }

// received_at=0 is the server default, not a receipt.
check(RelayTimeline.statusText(RelayCallFixture(
        id: "a", receivedAt: 0, progress: "submitted"))
      == "已提交 · 尚未确认接收", "relay: received_at 0 not received")
check(RelayTimeline.statusText(RelayCallFixture(
        id: "a", progress: "submitted"))
      == "已提交 · 尚未确认接收", "relay: received_at nil not received")
for bad in [Double.nan, .infinity, -5.0] {
    check(RelayTimeline.statusText(RelayCallFixture(
            id: "a", receivedAt: bad, progress: "submitted"))
          == "已提交 · 尚未确认接收",
          "relay: non-finite/negative receipt ignored")
}
check(RelayTimeline.statusText(RelayCallFixture(
        id: "a", receivedAt: 1_700_000_000, progress: "submitted"))
      == "目标会话已接收", "relay: positive receipt confirmed")
check(RelayTimeline.statusText(RelayCallFixture(
        id: "a", receivedAt: 0, status: "error"))
      == "发送失败", "relay: failure beats zero receipt")
check(RelayTimeline.statusText(RelayCallFixture(
        id: "a", receivedAt: 0, returnState: "submitted"))
      == "回复已提交给发送方", "relay: returned reply submitted")
check(RelayTimeline.statusText(RelayCallFixture(
        id: "a", receivedAt: 0, returnState: "received"))
      == "发送方已接收回复", "relay: returned reply received")
check(RelayTimeline.statusText(RelayCallFixture(
        id: "a", receivedAt: 1_700_000_000, status: "ok",
        relayAsk: true))
      == "已回复", "relay: relay-ask terminal keeps reply label")

// Epoch validity: 0/negative/inf/nan are untimed, ms and
// ISO parse.
check(RelayTimeline.epoch("0") == nil
      && RelayTimeline.epoch("-5") == nil
      && RelayTimeline.epoch("inf") == nil
      && RelayTimeline.epoch("nan") == nil
      && RelayTimeline.epoch("") == nil
      && RelayTimeline.epoch(nil) == nil,
      "relay: invalid epochs are untimed")
check(RelayTimeline.epoch("1700000000000") == 1_700_000_000,
      "relay: epoch milliseconds")
check(RelayTimeline.epoch("2023-11-14T22:13:20Z") == 1_700_000_000,
      "relay: ISO epoch")

// Untimed native row must not flush a later receipt early;
// strict tie lands after the message.
let untimed = RelayTimeline.merge(
    messages: [RelayMsgFixture(id: "m1", timestamp: "10"),
               RelayMsgFixture(id: "m2"),
               RelayMsgFixture(id: "m3", timestamp: "30")],
    history: [RelayCallFixture(id: "c20", created: 20),
              RelayCallFixture(id: "c30", created: 30)],
    outbound: [])
check(relayIds(untimed.items)
      == ["msg:m1", "msg:m2", "relay:c20", "msg:m3", "relay:c30"],
      "relay: untimed row does not flush, strict tie after")
check(untimed.unplaced.isEmpty, "relay: placed history not unplaced")

// Dedupe by call id across history/outbound and within
// each; history copy wins.
let deduped = RelayTimeline.merge(
    messages: [RelayMsgFixture(id: "m1", timestamp: "10")],
    history: [RelayCallFixture(id: "dup", created: 11, reply: "hist"),
              RelayCallFixture(id: "dup", created: 12, reply: "copy")],
    outbound: [RelayCallFixture(id: "dup", created: 11, reply: "out"),
               RelayCallFixture(id: "solo", created: 13),
               RelayCallFixture(id: "solo", created: 13)])
check(relayIds(deduped.items)
      == ["msg:m1", "relay:dup", "relay:solo"],
      "relay: dedupe by call id")
if case .relay(let kept) = deduped.items[1] {
    check(kept.reply == "hist", "relay: history owns deduped call")
} else { check(false, "relay: history owns deduped call") }

// Unknown-time and out-of-range receipts stay distinct in
// unplaced (timed first, unknown last); settled
// out-of-range outbound is dropped.
let distinct = RelayTimeline.merge(
    messages: [RelayMsgFixture(id: "m1", timestamp: "100")],
    history: [RelayCallFixture(id: "hist-unknown", created: 0)],
    outbound: [
        RelayCallFixture(id: "early-waiting", created: 50,
                         status: "running"),
        RelayCallFixture(id: "early-settled", created: 60,
                         status: "ok"),
        RelayCallFixture(id: "no-time"),
        RelayCallFixture(id: "nan-time", created: .nan),
    ])
check(relayIds(distinct.items) == ["msg:m1"],
      "relay: unknown/out-of-range not flushed into timeline")
check(distinct.unplaced.map(\.id)
      == ["early-waiting", "hist-unknown", "nan-time", "no-time"],
      "relay: unplaced timed first, unknown distinct last")

// No timed message: outbound cannot be placed, history
// still trails the transcript.
let noAnchor = RelayTimeline.merge(
    messages: [RelayMsgFixture(id: "m1")],
    history: [RelayCallFixture(id: "hist", created: 10)],
    outbound: [RelayCallFixture(id: "out", created: 11)])
check(relayIds(noAnchor.items) == ["msg:m1", "relay:hist"]
      && noAnchor.unplaced.map(\.id) == ["out"],
      "relay: no timed anchor keeps outbound unplaced")

// Already-rendered reverse reply is stripped from the
// outbound card; other replies stay.
let returned = RelayTimeline.merge(
    messages: [
        RelayMsgFixture(id: "m1", timestamp: "10",
                        text: "[TmuxWeb 委派结果 abc123]\nthe answer"),
        RelayMsgFixture(id: "m2", timestamp: "40")],
    history: [RelayCallFixture(id: "abc123", created: 20,
                               reply: "the answer"),
              RelayCallFixture(id: "other", created: 21,
                               reply: "kept")],
    outbound: [])
let returnedReplies = returned.items.compactMap { item -> String? in
    if case .relay(let call) = item { return call.reply ?? "<nil>" }
    return nil
}
check(returnedReplies == ["<nil>", "kept"],
      "relay: rendered reverse reply not duplicated in card")

// 500 combined cap incl. ledger + pending, anchor and
// newest preserved.
let bigMessages = (0 ..< 600).map {
    RelayMsgFixture(id: "m\($0)", timestamp: "\($0 + 1)")
}
let bigHistory = (0 ..< 10).map {
    RelayCallFixture(id: "c\($0)", created: Double(590 + $0))
}
let capped = RelayTimeline.merge(
    messages: bigMessages, history: bigHistory, outbound: [],
    pendingCount: 5)
check(capped.items.count + capped.unplaced.count + 5
      <= RelayTimeline.visibleLimit,
      "relay: combined rows capped at 500 incl pending")
check(capped.items.first?.id == "msg:m0",
      "relay: cap preserves history anchor")
check(capped.items.last?.id == "msg:m599",
      "relay: cap preserves newest row")
check(relayIds(capped.items).contains("relay:c9"),
      "relay: cap preserves newest ledger card")

// Cap also bounds a flood of unplaced receipts.
let flood = RelayTimeline.merge(
    messages: [RelayMsgFixture(id: "m1", timestamp: "100")],
    history: [],
    outbound: (0 ..< 600).map {
        RelayCallFixture(id: "u\($0)", created: Double($0) / 10,
                         status: "running")
    })
check(flood.items.count + flood.unplaced.count
      <= RelayTimeline.visibleLimit
      && flood.items.first?.id == "msg:m1",
      "relay: unplaced flood capped, anchor kept")

// Large history: merge stays linearithmic and capped
// (deterministic completion, elapsed printed for perf).
let hugeMessages = (0 ..< 20_000).map {
    RelayMsgFixture(id: "h\($0)", timestamp: "\($0 + 1)")
}
let hugeHistory = (0 ..< 5_000).map {
    RelayCallFixture(id: "hc\($0)", created: Double($0 * 4 + 1))
}
let mergeStart = Date()
let huge = RelayTimeline.merge(
    messages: hugeMessages, history: hugeHistory, outbound: [])
print("relay: large merge 20000+5000 in "
      + "\(Date().timeIntervalSince(mergeStart))s")
check(huge.items.count <= RelayTimeline.visibleLimit
      && huge.items.first?.id == "msg:h0",
      "relay: large history capped with anchor")

// Scope gate: delayed response from a previous
// account/pane/session scope is discarded; re-entering
// the same scope does not invalidate.
var gate = RelayScopeGate()
check(gate.enter("acctA|pane1|session1"), "relay: scope enter")
let delayedGeneration = gate.generation
let delayedScope = gate.scope
check(!gate.enter("acctA|pane1|session1"),
      "relay: same scope does not invalidate")
check(gate.accepts(generation: delayedGeneration,
                   scope: delayedScope),
      "relay: current scope result accepted")
check(gate.enter("acctA|pane1|session2"),
      "relay: native session change invalidates")
check(!gate.accepts(generation: delayedGeneration,
                    scope: delayedScope),
      "relay: delayed old-session result discarded")
check(gate.enter("acctB|pane1|session2")
      && gate.enter("acctB|pane2|session2"),
      "relay: account/pane change invalidates")


// Tail switch (0.231.2 windowed): entry 40, cursor pages
// of 40 to the 500 cap, acceptTail retention, page merge.
check(TailSwitchLogic.initialLimit == 40
      && TailSwitchLogic.pageLimit == 40
      && TailSwitchLogic.maxLimit == 500,
      "tail: windowed page/cap")
check(TailSwitchLogic.earlierPageLimit(loadedCount: 40) == 40
      && TailSwitchLogic.earlierPageLimit(loadedCount: 480) == 20
      && TailSwitchLogic.earlierPageLimit(loadedCount: 499) == 1
      && TailSwitchLogic.earlierPageLimit(loadedCount: 500) == nil
      && TailSwitchLogic.earlierPageLimit(loadedCount: 640) == nil,
      "tail: earlier page limit to cap")
check(TailSwitchLogic.seedHasMore(serverHasMore: false, total: 200, kept: 40)
      && !TailSwitchLogic.seedHasMore(serverHasMore: false, total: 40, kept: 40),
      "tail: truncated seed has earlier")
let priorIds = (0..<80).map { "m\($0)" }
let tailIds = (40..<80).map { "m\($0)" }
check(TailSwitchLogic.retainedPrefixCount(
        priorIds: priorIds, tailIds: tailIds,
        sameSession: true, hasCursor: true,
        tailHasMore: true) == 40,
      "tail: acceptTail retains paged prefix on overlap")
check(TailSwitchLogic.retainedPrefixCount(
        priorIds: priorIds, tailIds: tailIds,
        sameSession: false, hasCursor: true,
        tailHasMore: true) == 0
      && TailSwitchLogic.retainedPrefixCount(
        priorIds: priorIds, tailIds: tailIds,
        sameSession: true, hasCursor: false,
        tailHasMore: true) == 0
      && TailSwitchLogic.retainedPrefixCount(
        priorIds: priorIds, tailIds: tailIds,
        sameSession: true, hasCursor: true,
        tailHasMore: false) == 0,
      "tail: acceptTail refuses session/cursor/has_more mismatch")
check(TailSwitchLogic.retainedPrefixCount(
        priorIds: priorIds,
        tailIds: (200..<240).map { "m\($0)" },
        sameSession: true, hasCursor: true,
        tailHasMore: true) == 0,
      "tail: acceptTail never bridges a gap")
check(TailSwitchLogic.mergedEarlierIds(
        currentIds: ["c", "d"], olderIds: ["a", "b"],
        requestedLimit: 40) == ["a", "b", "c", "d"],
      "tail: earlier page prepends")
check(TailSwitchLogic.mergedEarlierIds(
        currentIds: ["c", "d"], olderIds: ["b", "c"],
        requestedLimit: 40) == ["b", "c", "d"],
      "tail: earlier page dedupes known rows")
check(TailSwitchLogic.mergedEarlierIds(
        currentIds: ["c", "d"], olderIds: ["c", "d"],
        requestedLimit: 40) == nil
      && TailSwitchLogic.mergedEarlierIds(
        currentIds: ["c"], olderIds: [],
        requestedLimit: 40) == nil
      && TailSwitchLogic.mergedEarlierIds(
        currentIds: ["c"],
        olderIds: (0..<41).map { "x\($0)" },
        requestedLimit: 40) == nil,
      "tail: stale/empty/oversize page rejected")


// #413 review items 2-4: account scope, send intent,
// submitted-receipt tracking, attachment integrity.
// A -> B with the same room id is a different scope; the
// same server spelled with default port / trailing slash /
// host case is the same scope.
let scopeA = RoomLogic.roomScope(
    profileId: "profile-a",
    baseURL: URL(string: "https://Example.com:443/")!,
    roomId: "room-1")
check(scopeA == RoomLogic.roomScope(
        profileId: "profile-a",
        baseURL: URL(string: "https://example.com")!,
        roomId: "room-1")
      && scopeA != RoomLogic.roomScope(
        profileId: "profile-b",
        baseURL: URL(string: "https://example.com")!,
        roomId: "room-1")
      && scopeA != RoomLogic.roomScope(
        profileId: "profile-a",
        baseURL: URL(string: "https://example.com:8443")!,
        roomId: "room-1")
      && scopeA != RoomLogic.roomScope(
        profileId: "profile-a",
        baseURL: URL(string: "https://example.com")!,
        roomId: "room-2")
      && RoomLogic.canonicalServer(
        URL(string: "http://host:80/tw/")!)
        == "http://host/tw",
      "room scope: profile+canonical server+room isolation")
// Delayed ACK: an attachment-only send (original draft
// empty) must not clear a draft typed during the flight,
// even when it reads exactly 附件； a newly selected reply
// (revision moved, even same seq) survives too.
let attachIntent = RoomLogic.SendIntent(
    text: "附件", clientMsgId: "msg-1", replyToSeq: 9,
    mentions: [], fileIds: ["0123456789abcdef0123456789abcdef"],
    attachmentIds: [], originalDraft: "", replyRevision: 3)
check(!attachIntent.shouldClearDraft(currentDraft: "附件")
      && attachIntent.shouldClearDraft(currentDraft: "")
      && !attachIntent.shouldClearDraft(currentDraft: "新草稿")
      && attachIntent.shouldClearReply(currentSeq: 9,
                                       currentRevision: 3)
      && !attachIntent.shouldClearReply(currentSeq: 9,
                                        currentRevision: 4)
      && !attachIntent.shouldClearReply(currentSeq: 10,
                                        currentRevision: 3)
      && !attachIntent.shouldClearReply(currentSeq: nil,
                                        currentRevision: 4),
      "room intent: delayed ACK keeps new draft and reply")
// Response-lost retry: identical fields reuse the same
// client_msg_id; any change is a new intent.
check(attachIntent.matches(
        text: "附件", mentions: [], replyToSeq: 9,
        fileIds: ["0123456789abcdef0123456789abcdef"])
      && !attachIntent.matches(
        text: "附件2", mentions: [], replyToSeq: 9,
        fileIds: ["0123456789abcdef0123456789abcdef"])
      && !attachIntent.matches(
        text: "附件", mentions: [], replyToSeq: 10,
        fileIds: ["0123456789abcdef0123456789abcdef"])
      && !attachIntent.matches(
        text: "附件", mentions: [], replyToSeq: 9,
        fileIds: []),
      "room intent: same-key retry only for identical intent")
// Upload attempts: disappear/reopen mints a new attempt; a
// stale completion cannot finish/clear the newer attempt.
var attemptGate = RoomLogic.UploadAttemptGate()
let uploadId = UUID()
let attempt1 = attemptGate.begin(uploadId)!
check(attemptGate.begin(uploadId) == nil
      && attemptGate.isCurrent(uploadId, attempt1),
      "room upload: one attempt per attachment")
attemptGate.cancelAll()
let attempt2 = attemptGate.begin(uploadId)!
check(attempt1 != attempt2
      && !attemptGate.finish(uploadId, attempt1)
      && attemptGate.isCurrent(uploadId, attempt2)
      && attemptGate.finish(uploadId, attempt2)
      && attemptGate.activeCount == 0,
      "room upload: stale finish never clears newer attempt")
// Poll coalescing: overlapping send/timer polls collapse
// into one rerun; idle finish is fully idle.
var coalescer = RoomLogic.PollCoalescer()
check(coalescer.begin() && !coalescer.begin()
      && !coalescer.begin() && coalescer.finish()
      && !coalescer.finish() && coalescer.begin()
      && !coalescer.finish(),
      "room poll: overlapping polls coalesce to one rerun")
check(RoomLogic.initialLoadBackoff(attempt: 0) == 3
      && RoomLogic.initialLoadBackoff(attempt: 1) == 6
      && RoomLogic.initialLoadBackoff(attempt: 2) == 12
      && RoomLogic.initialLoadBackoff(attempt: 3) == 24
      && RoomLogic.initialLoadBackoff(attempt: 9) == 30,
      "room load: initial retry backoff capped")
// Submitted -> started_at without a new message or reopen:
// the tracker dues the seq, acceptance stops tracking, and
// an idle (fully receipted) room dues nothing.
func submittedRow(_ seq: Int, startedAt: Double? = nil,
                  createdAt: String? = "1700000000")
    -> RoomMessage {
    RoomMessage(seq: seq, createdAt: createdAt, deliveries: [
        RoomDelivery(memberRef: "%1", state: "submitted",
                     startedAt: startedAt)])
}
var tracker = RoomLogic.SubmittedReceiptTracker()
tracker.observe([submittedRow(41)], now: 1_700_000_010)
check(tracker.trackedSeqs == [41]
      && tracker.dueSeqs(now: 1_700_000_010).isEmpty
      && tracker.dueSeqs(now: 1_700_000_014) == [41],
      "room receipt: submitted tracked, due after backoff")
tracker.markPolled([41], now: 1_700_000_014)
check(tracker.dueSeqs(now: 1_700_000_016).isEmpty
      && tracker.dueSeqs(now: 1_700_000_018) == [41],
      "room receipt: refresh backs off between polls")
let acceptedRow = submittedRow(41, startedAt: 1_700_000_020)
tracker.observe([acceptedRow], now: 1_700_000_020)
check(tracker.isEmpty
      && tracker.dueSeqs(now: 1_700_100_000).isEmpty
      && RoomLogic.deliveryLabel(acceptedRow.deliveries)
        == "已提交 1/1 · 已接单 1",
      "room receipt: started_at stops tracking, label接单")
// Old submitted rows are bounded out, capacity evicts the
// oldest, and rows absent from a page stay tracked.
var oldTracker = RoomLogic.SubmittedReceiptTracker()
oldTracker.observe([submittedRow(1)], now: 1_700_000_000 + 3 * 3600)
check(oldTracker.isEmpty,
      "room receipt: old submitted rows not tracked")
var capTracker = RoomLogic.SubmittedReceiptTracker()
capTracker.observe(
    (1...60).map {
        submittedRow($0, createdAt: "\(1_700_000_000 + $0)")
    }, now: 1_700_000_100)
check(capTracker.trackedSeqs.count
        == RoomLogic.SubmittedReceiptTracker.capacity
      && capTracker.trackedSeqs.first == 11,
      "room receipt: tracker capacity evicts oldest")
capTracker.observe([roomMsg(999)], now: 1_700_000_101)
check(capTracker.trackedSeqs.count
        == RoomLogic.SubmittedReceiptTracker.capacity,
      "room receipt: absent rows stay tracked")
// Attachment integrity: valid 32-hex id + exact size +
// matching SHA-256 only; empty/oversized import gates.
let goodReceipt = RoomAttachment(
    id: "0123456789abcdef0123456789abcdef", name: "a.bin",
    size: 3, sha256: "ABCDEF")
check(RoomLogic.validateReceipt(
        goodReceipt, expectedSize: 3,
        expectedSHA256: "abcdef") == .ok
      && RoomLogic.validateReceipt(
        RoomAttachment(id: "", size: 3, sha256: "abcdef"),
        expectedSize: 3, expectedSHA256: "abcdef")
        == .invalidId
      && RoomLogic.validateReceipt(
        RoomAttachment(id: "xyz", size: 3, sha256: "abcdef"),
        expectedSize: 3, expectedSHA256: "abcdef")
        == .invalidId
      && RoomLogic.validateReceipt(
        RoomAttachment(
            id: "0123456789abcdef0123456789abcdefg",
            size: 3, sha256: "abcdef"),
        expectedSize: 3, expectedSHA256: "abcdef")
        == .invalidId
      && RoomLogic.validateReceipt(
        goodReceipt, expectedSize: 4,
        expectedSHA256: "abcdef") == .sizeMismatch
      && RoomLogic.validateReceipt(
        RoomAttachment(
            id: "0123456789abcdef0123456789abcdef",
            size: nil, sha256: "abcdef"),
        expectedSize: 3, expectedSHA256: "abcdef")
        == .sizeMismatch
      && RoomLogic.validateReceipt(
        RoomAttachment(
            id: "0123456789abcdef0123456789abcdef",
            size: 3, sha256: nil),
        expectedSize: 3, expectedSHA256: "abcdef")
        == .missingDigest
      && RoomLogic.validateReceipt(
        goodReceipt, expectedSize: 3,
        expectedSHA256: "000000") == .digestMismatch,
      "room attachment: receipt id/size/sha all required")
check(RoomLogic.isValidRoomFileId(
        "0123456789ABCDEF0123456789abcdef")
      && !RoomLogic.isValidRoomFileId("")
      && RoomLogic.sendableFileIds(
        ["0123456789abcdef0123456789abcdef",
         "0123456789abcdef0123456789abcdef"])
        == ["0123456789abcdef0123456789abcdef"]
      && RoomLogic.sendableFileIds(["bad-id"]) == nil
      && RoomLogic.sendableFileIds([]) == [],
      "room attachment: invalid ids never sent, dedupe kept")
check(RoomLogic.downloadMatchesMetadata(
        size: 3, sha256: "abcdef", byteCount: 3,
        digest: "ABCDEF")
      && !RoomLogic.downloadMatchesMetadata(
        size: 3, sha256: "abcdef", byteCount: 4,
        digest: "abcdef")
      && !RoomLogic.downloadMatchesMetadata(
        size: nil, sha256: "abcdef", byteCount: 3,
        digest: nil)
      && RoomLogic.downloadMatchesMetadata(
        size: nil, sha256: nil, byteCount: 3, digest: nil),
      "room attachment: download verified vs metadata")
check(RoomLogic.importDecision(size: 0, existingCount: 0)
        == .ok
      && RoomLogic.importDecision(
        size: RoomLogic.maxUploadBytes, existingCount: 7)
        == .ok
      && RoomLogic.importDecision(
        size: RoomLogic.maxUploadBytes + 1, existingCount: 0)
        == .oversized
      && RoomLogic.importDecision(size: 1, existingCount: 8)
        == .tooMany
      && RoomLogic.maxConcurrentUploads == 2,
      "room attachment: empty ok, oversized/count gated")

// 15. Collaboration panel (#224 review): safe numbers,
//     identity/generation gate with delayed responses,
//     host-prefix labels, global route, empty labels,
//     mixed timestamps, large histories.
check(AgentsPanelLogic.numberText(1e30) == "1e+30",
      "agents: 1e30 formats without trapping")
check(AgentsPanelLogic.numberText(-1e30) == "-1e+30",
      "agents: -1e30 formats without trapping")
check(AgentsPanelLogic.numberText(42) == "42"
      && AgentsPanelLogic.numberText(-7) == "-7"
      && AgentsPanelLogic.numberText(1.5) == "1.5",
      "agents: ordinary numbers exact")
check(AgentsPanelLogic.numberText(9_223_372_036_854_775_808.0)
        == "9223372036854775808",
      "agents: 2^63 uses UInt64, not a trapping Int")
check(AgentsPanelLogic.durationText(1e30) == "1e+30s",
      "agents: huge duration formats without trapping")
check(AgentsPanelLogic.durationText(9.94) == "9.9s"
      && AgentsPanelLogic.durationText(61.6) == "62s"
      && AgentsPanelLogic.durationText(0) == nil
      && AgentsPanelLogic.durationText(-3) == nil
      && AgentsPanelLogic.durationText(.infinity) == nil
      && AgentsPanelLogic.durationText(.nan) == nil
      && AgentsPanelLogic.durationText(nil) == nil,
      "agents: duration bounds")
func rawJSON(_ json: String) -> String {
    try! JSONDecoder().decode(RawJSONText.self,
                              from: Data(json.utf8)).text
}
check(rawJSON(#"{"n":1e30}"#) == "n: 1e+30",
      "agents: receipt {n:1e30} decodes safely")
check(rawJSON(#"{"n":9223372036854775807}"#)
        == "n: 9223372036854775807",
      "agents: receipt Int64 max keeps every digit")
check(rawJSON(#"{"n":-9223372036854775808}"#)
        == "n: -9223372036854775808",
      "agents: receipt Int64 min keeps every digit")
check(rawJSON(#"{"n":18446744073709551615}"#)
        == "n: 18446744073709551615",
      "agents: receipt UInt64 max keeps every digit")
check(rawJSON(#"{"n":1.5,"ok":true,"items":[1,2]}"#)
        == "items: [1, 2]\nn: 1.5\nok: true",
      "agents: receipt mixed payload renders")
check(rawJSON(#"{"n":1e400}"#).hasPrefix("n: "),
      "agents: overflow exponent never traps")

// Delayed responses: A begins, B supersedes, A's late
// success/error writes are dropped; A again is fresh and
// the first A's ticket stays dead. Duplicate begin for
// the in-flight identity is refused (no overlap).
func agentsIdentity(_ pane: String?, _ segment: String,
                    profile: String = "p1")
    -> AgentsPanelLogic.Identity {
    AgentsPanelLogic.Identity(profile: profile, pane: pane,
                              segment: segment)
}
do {
    var gate = AgentsPanelLogic.Gate()
    let idA = agentsIdentity("#32", "往来记录")
    let idB = agentsIdentity("old#32", "往来记录")
    let ticketA = gate.begin(idA)!
    check(gate.begin(idA) == nil,
          "agents gate: duplicate begin refused, no overlap")
    check(gate.mayWrite(ticketA, cancelled: false,
                        sceneActive: true, current: idA),
          "agents gate: current ticket may write")
    check(!gate.mayWrite(ticketA, cancelled: true,
                         sceneActive: true, current: idA),
          "agents gate: cancelled write dropped (AND)")
    check(!gate.mayWrite(ticketA, cancelled: false,
                         sceneActive: false, current: idA),
          "agents gate: backgrounded write dropped (AND)")
    let ticketB = gate.begin(idB)!
    check(!gate.mayWrite(ticketA, cancelled: false,
                         sceneActive: true, current: idB),
          "agents gate: delayed A dropped after B begins")
    check(!gate.mayWrite(ticketA, cancelled: false,
                         sceneActive: true, current: idA),
          "agents gate: delayed A dropped even back on A identity")
    gate.finish(ticketA)
    check(gate.mayWrite(ticketB, cancelled: false,
                        sceneActive: true, current: idB),
          "agents gate: stale finish does not clear newer ticket")
    let ticketA2 = gate.begin(idA)!
    check(ticketA2.generation > ticketB.generation
          && gate.mayWrite(ticketA2, cancelled: false,
                           sceneActive: true, current: idA)
          && !gate.mayWrite(ticketB, cancelled: false,
                            sceneActive: true, current: idA),
          "agents gate: A->B->A fetches fresh, B late dropped")
    gate.invalidateStale(current: idA)
    check(gate.mayWrite(ticketA2, cancelled: false,
                        sceneActive: true, current: idA),
          "agents gate: invalidateStale keeps current ticket")
    gate.invalidateStale(current: idB)
    check(!gate.mayWrite(ticketA2, cancelled: false,
                         sceneActive: true, current: idA),
          "agents gate: invalidateStale kills stale ticket")
    let ticketSeg = gate.begin(
        agentsIdentity("#32", "操作"))!
    check(!gate.mayWrite(ticketSeg, cancelled: false,
                         sceneActive: true, current: idA),
          "agents gate: segment identity must match")
    let ticketProfile = gate.begin(
        agentsIdentity("#32", "操作", profile: "p2"))!
    check(!gate.mayWrite(ticketSeg, cancelled: false,
                         sceneActive: true,
                         current: agentsIdentity("#32", "操作")),
          "agents gate: profile switch supersedes")
    _ = ticketProfile
}
check(AgentsPanelLogic.detailNeedsRefetch(
        cachedStatus: "running", listStatus: "ok"),
      "agents: running detail refetches on completion")
check(!AgentsPanelLogic.detailNeedsRefetch(
        cachedStatus: "ok", listStatus: "ok")
      && !AgentsPanelLogic.detailNeedsRefetch(
        cachedStatus: nil, listStatus: "ok"),
      "agents: settled detail not refetched")
check(AgentsPanelLogic.eventResultText(error: "",
                                       result: "done")
        == "done",
      "agents: empty error never hides a valid result")
check(AgentsPanelLogic.eventResultText(error: "boom",
                                       result: "done")
        == "boom"
      && AgentsPanelLogic.eventResultText(error: nil,
                                          result: nil) == "",
      "agents: event result precedence")

// Host prefix preserved; empty labels fall back.
check(AgentsPanelLogic.paneLabel(number: 32, prefix: "old",
                                 title: "t", id: "%9")
        == "old#32",
      "agents: host prefix preserved old#32")
check(AgentsPanelLogic.paneLabel(number: 32, prefix: "",
                                 title: "t", id: "%9") == "#32"
      && AgentsPanelLogic.paneLabel(number: 32, prefix: nil,
                                    title: "t", id: "%9")
            == "#32",
      "agents: local pane stays #32")
check(AgentsPanelLogic.paneLabel(number: nil, prefix: "old",
                                 title: "  ", id: "%9") == "%9",
      "agents: empty title falls back to id, never blank")
check(AgentsPanelLogic.normalizedRef("old#32") == "old#32"
      && AgentsPanelLogic.normalizedRef("#32") == "#32"
      && AgentsPanelLogic.normalizedRef("32") == "#32"
      && AgentsPanelLogic.normalizedRef("@32") == "#32"
      && AgentsPanelLogic.normalizedRef("old:32") == "old#32"
      && AgentsPanelLogic.normalizedRef("old/32") == "old#32"
      && AgentsPanelLogic.normalizedRef("localhost~%9") == "%9"
      && AgentsPanelLogic.normalizedRef("%9") == "%9",
      "agents: ref normalization keeps old#32 distinct")
check(AgentsPanelLogic.firstLabel([nil, "", "  ", "x"]) == "x"
      && AgentsPanelLogic.firstLabel([nil, ""]) == nil,
      "agents: empty peer labels treated as absent")

// Global history: actual parent -> child, never 当前会话.
check(AgentsPanelLogic.routeText(
        historyMode: true, incoming: false, paneId: nil,
        meLabel: nil, peerLabel: "old#32",
        parentLabel: "#7", childLabel: "old#32")
        == "#7 → old#32",
      "agents: global history shows parent -> child")
check(AgentsPanelLogic.routeText(
        historyMode: true, incoming: true, paneId: nil,
        meLabel: "当前会话", peerLabel: nil,
        parentLabel: "", childLabel: nil)
        == "外部调用 → 外部调用",
      "agents: global empty labels never fabricate a session")
check(AgentsPanelLogic.routeText(
        historyMode: true, incoming: true, paneId: "%1",
        meLabel: "#32", peerLabel: "old#32",
        parentLabel: "old#32", childLabel: "#32")
        == "old#32 → #32",
      "agents: scoped incoming route keeps prefix")
check(AgentsPanelLogic.routeText(
        historyMode: false, incoming: false, paneId: "%1",
        meLabel: "#32", peerLabel: "",
        parentLabel: "#32", childLabel: nil)
        == "子会话 · 外部调用",
      "agents: partners empty peer falls back")

// Mixed timestamps: only sane wall-clock values render.
let mixedStamps: [Double?] = [nil, -1, 0, 1_700_000_000,
                              1e30, .nan, .infinity,
                              4_102_444_800, 4_102_444_801]
check(mixedStamps.map(AgentsPanelLogic.saneTimestamp)
        == [nil, nil, 0, 1_700_000_000, nil, nil, nil,
            4_102_444_800, nil],
      "agents: mixed timestamps filtered to sane range")

// Large history: label/route derivation stays exact and
// the unchanged comparison the poll relies on holds.
do {
    let large = (0..<5000).map { index in
        AgentsPanelLogic.routeText(
            historyMode: true, incoming: index % 2 == 0,
            paneId: nil, meLabel: nil, peerLabel: nil,
            parentLabel: "#\(index)",
            childLabel: "old#\(index)")
    }
    check(large.count == 5000
          && large.first == "#0 → old#0"
          && large.last == "#4999 → old#4999"
          && large == large.map { $0 },
          "agents: large history routes exact, unchanged equal")
}



// ---- #227 review: guest share + transcript cache ----
// Captured URL sequence: entry (no sig) -> poll (sig) ->
// post-send refresh (sig); every read capped at 40 on
// the legacy guest route, never the owner cursor API.
do {
    func guestURL(_ signature: String?) -> String {
        let query = ShareGuestLogic.transcriptQuery(
            signature: signature)
            .map { "\($0.name)=\($0.value)" }
            .joined(separator: "&")
        return ShareGuestLogic.transcriptPath(slug: "abc")
            + "?" + query
    }
    let sequence = [guestURL(nil), guestURL("rev1"),
                    guestURL("rev1")]
    check(sequence == [
        "/share/abc/api/transcript?limit=40",
        "/share/abc/api/transcript?limit=40&sig=rev1",
        "/share/abc/api/transcript?limit=40&sig=rev1"],
        "guest: captured URLs cap 40 + sig sequence")
    check(!sequence.joined().contains("before")
          && !sequence.joined().contains("windowed"),
          "guest: legacy route, no owner cursor params")
    // Unchanged stub preserves rows; permissions still
    // apply (decision), source change clears.
    check(ShareGuestLogic.applyDecision(
            currentSession: "s1", responseSession: nil,
            unchanged: true) == .preserveRows,
          "guest: unchanged preserves rows")
    check(ShareGuestLogic.applyDecision(
            currentSession: "s1", responseSession: "s1",
            unchanged: false) == .replace,
          "guest: same source replaces")
    check(ShareGuestLogic.applyDecision(
            currentSession: "s1", responseSession: "s2",
            unchanged: false) == .clearSourceChanged,
          "guest: source change clears")
    check(ShareGuestLogic.isRevocation(status: 403)
          && ShareGuestLogic.isRevocation(status: 409)
          && !ShareGuestLogic.isRevocation(status: 500)
          && !ShareGuestLogic.isRevocation(status: nil),
          "guest: revocation statuses clear, 500 keeps")
}

// Late A error after B loaded: generation gate discards
// success and failure alike; baseline reset invalidates
// an in-flight older poll.
do {
    var gate = GenerationGate()
    let genA = gate.begin()          // session A loadEarlier
    let genB = gate.begin()          // session B lands
    check(!gate.isCurrent(genA) && gate.isCurrent(genB),
          "gate: late A completion is stale after B")
    gate.invalidate()                // baseline reset
    check(!gate.isCurrent(genB),
          "gate: reset invalidates in-flight poll")
}

// Out-of-order saves / purge: generations minted at
// adoption; only the newest executes, purge kills all
// previously minted saves.
do {
    var gate = GenerationGate()
    let save1 = gate.begin()
    let save2 = gate.begin()
    check(!gate.isCurrent(save1) && gate.isCurrent(save2),
          "cache: out-of-order older save drops itself")
    gate.invalidate()                // purge
    check(!gate.isCurrent(save2),
          "cache: purge drops queued save")
    let save3 = gate.begin()
    check(gate.isCurrent(save3),
          "cache: post-purge save is current")
}

// Reused pane: pid/host mismatch rejects the seed;
// missing fields on one side do not.
do {
    let cached = ["host": "h1", "panePid": "111",
                  "command": "claude", "nativeSession": "s1"]
    check(TranscriptCacheLogic.identityMatches(
            cached: cached,
            current: ["host": "h1", "panePid": "111",
                      "command": "claude",
                      "nativeSession": ""]),
          "cache: same pane identity seeds")
    check(!TranscriptCacheLogic.identityMatches(
            cached: cached,
            current: ["host": "h1", "panePid": "222",
                      "command": "claude",
                      "nativeSession": ""]),
          "cache: reused pane pid rejects seed")
    check(!TranscriptCacheLogic.identityMatches(
            cached: cached,
            current: ["host": "h2", "panePid": "111",
                      "command": "claude",
                      "nativeSession": ""]),
          "cache: different host rejects seed")
}

// Oversized-file preflight + envelope accounting.
do {
    check(TranscriptCacheLogic.shouldDeleteUnread(
            fileBytes: 256 * 1024 + 1, ageSeconds: 0),
          "cache: oversized envelope deleted unread")
    check(!TranscriptCacheLogic.shouldDeleteUnread(
            fileBytes: 256 * 1024, ageSeconds: 60),
          "cache: at-cap fresh envelope kept")
    check(TranscriptCacheLogic.shouldDeleteUnread(
            fileBytes: 100,
            ageSeconds: 8 * 24 * 3600),
          "cache: expired envelope deleted unread")
    check(TranscriptCacheLogic.envelopeFits(
            payloadBytes: 128 * 1024),
          "cache: 128 KiB payload envelope fits 256 KiB")
    check(!TranscriptCacheLogic.envelopeFits(
            payloadBytes: 128 * 1024 + 1),
          "cache: payload over 128 KiB refused")
    check(TranscriptCacheLogic.containsInlineBinary(
            "img data:image/png;base64,iVBOR")
          && !TranscriptCacheLogic.containsInlineBinary(
            "plain ;base64, mention"),
          "cache: inline binary detected, prose kept")
}

// Aggregate eviction across profiles: 70 files from two
// profiles -> oldest evicted regardless of profile until
// 64 files / 8 MiB; the kept (just-written) file stays.
do {
    let now = 1_800_000_000.0
    var entries: [TranscriptCacheLogic.Entry] = []
    for i in 0..<70 {
        entries.append(.init(
            name: (i % 2 == 0 ? "profA-" : "profB-")
                + "\(i).json",
            bytes: 100 * 1024,
            modifiedAt: now - Double(70 - i) * 60))
    }
    let plan = TranscriptCacheLogic.evictionPlan(
        entries: entries, now: now, keeping: "profB-69.json")
    check(plan.count == 6
          && plan.contains("profA-0.json")
          && plan.contains("profB-5.json")
          && !plan.contains("profB-69.json"),
          "cache: aggregate LRU evicts across profiles")
    // Byte bound: 40 x 256 KiB (each at the envelope
    // cap, so none is oversize-doomed) -> evict the
    // oldest 8, leaving exactly 8 MiB.
    let big = (0..<40).map { i in
        TranscriptCacheLogic.Entry(
            name: String(format: "p%02d.json", i),
            bytes: 256 * 1024,
            modifiedAt: now - Double(40 - i) * 60)
    }
    let bigPlan = TranscriptCacheLogic.evictionPlan(
        entries: big, now: now)
    check(bigPlan == (0..<8).map {
            String(format: "p%02d.json", $0) },
          "cache: aggregate 8 MiB bound evicts oldest")
    // Expired/oversize go first even when newest.
    let mixed = [
        TranscriptCacheLogic.Entry(
            name: "fresh.json", bytes: 1000,
            modifiedAt: now),
        TranscriptCacheLogic.Entry(
            name: "huge.json", bytes: 300 * 1024,
            modifiedAt: now),
        TranscriptCacheLogic.Entry(
            name: "old.json", bytes: 1000,
            modifiedAt: now - 8 * 24 * 3600),
    ]
    let mixedPlan = TranscriptCacheLogic.evictionPlan(
        entries: mixed, now: now)
    check(Set(mixedPlan) == ["huge.json", "old.json"],
          "cache: expired/oversize evicted first")
}

// #227 follow-up 1: logout epoch. A save minted before
// clearAll and suspended in the writer queue (or still
// encoding) is stale when it finally runs; a save
// minted after clearAll for the same key is current
// and the old generation never collides with it.
do {
    var writeGate = TranscriptCacheLogic.WriteGate()
    let suspended = writeGate.mint(key: "profA:transcript:%1")
    let otherPane = writeGate.mint(key: "profA:transcript:%2")
    check(writeGate.isCurrent(key: "profA:transcript:%1",
                              generation: suspended),
          "cache: save current before clearAll")
    writeGate.invalidateAll()        // clearAll epoch bump
    check(!writeGate.isCurrent(key: "profA:transcript:%1",
                               generation: suspended)
          && !writeGate.isCurrent(key: "profA:transcript:%2",
                                  generation: otherPane),
          "cache: suspended save dropped after clearAll")
    let relogin = writeGate.mint(key: "profA:transcript:%1")
    check(writeGate.isCurrent(key: "profA:transcript:%1",
                              generation: relogin)
          && !writeGate.isCurrent(key: "profA:transcript:%1",
                                  generation: suspended)
          && relogin != suspended,
          "cache: post-clearAll save current, old never revives")
}

// #227 follow-up 2: same-slug overlapping refreshes.
// Poll, manual and post-send refreshes share one share
// generation; per-request tickets decide, so a late
// older response/revocation cannot restore stale
// rows/permissions over the newest refresh.
do {
    var shareGate = GenerationGate()
    _ = shareGate.begin()            // connect
    var refreshGate = GenerationGate()
    let poll = refreshGate.begin()
    let manual = refreshGate.begin()
    check(!refreshGate.isCurrent(poll)
          && refreshGate.isCurrent(manual),
          "guest: stale same-slug poll ticket dropped")
    let postSend = refreshGate.begin()
    check(!refreshGate.isCurrent(manual)
          && refreshGate.isCurrent(postSend),
          "guest: post-send ticket supersedes manual")
    refreshGate.invalidate()         // clearShareState
    check(!refreshGate.isCurrent(postSend),
          "guest: clear invalidates in-flight refresh")
    // Unchanged stub naming a NEW session clears; the
    // source check runs before preserveRows.
    check(ShareGuestLogic.applyDecision(
            currentSession: "s1", responseSession: "s2",
            unchanged: true) == .clearSourceChanged,
          "guest: unchanged + new session clears")
    check(ShareGuestLogic.applyDecision(
            currentSession: "s1", responseSession: "s1",
            unchanged: true) == .preserveRows,
          "guest: unchanged + same session preserves")
}

// #227 follow-up 3: eviction when `keeping` sorts
// oldest / timestamps are equal / clock rolled back.
// The kept entry counts toward the caps but never
// stops eviction of the other candidates.
do {
    let now = 1_800_000_000.0
    // Equal timestamps, keeping first by name tie-break.
    let equal = (0..<70).map { i in
        TranscriptCacheLogic.Entry(
            name: String(format: "f%02d.json", i),
            bytes: 1000, modifiedAt: now)
    }
    let equalPlan = TranscriptCacheLogic.evictionPlan(
        entries: equal, now: now, keeping: "f00.json")
    check(equalPlan.count == 6
          && !equalPlan.contains("f00.json")
          && equal.count - equalPlan.count
            == TranscriptCacheLogic.maxFiles,
          "cache: equal timestamps evict to file cap")
    // Keeping is strictly oldest, byte cap still binds:
    // 41 x 256 KiB, keeping counted, evict 9 others.
    var oldestKept = [TranscriptCacheLogic.Entry(
        name: "keeping.json", bytes: 256 * 1024,
        modifiedAt: now - 3600)]
    oldestKept += (0..<40).map { i in
        TranscriptCacheLogic.Entry(
            name: String(format: "p%02d.json", i),
            bytes: 256 * 1024,
            modifiedAt: now - Double(40 - i) * 60)
    }
    let oldestPlan = TranscriptCacheLogic.evictionPlan(
        entries: oldestKept, now: now,
        keeping: "keeping.json")
    check(oldestPlan == (0..<9).map {
            String(format: "p%02d.json", $0) },
          "cache: oldest keeping does not block eviction")
    // Clock rollback: every mtime is in the future
    // (negative age), equal among themselves.
    let rolled = (0..<70).map { i in
        TranscriptCacheLogic.Entry(
            name: String(format: "r%02d.json", i),
            bytes: 200_000, modifiedAt: now + 86_400)
    }
    let rolledPlan = TranscriptCacheLogic.evictionPlan(
        entries: rolled, now: now, keeping: "r69.json")
    let rolledSurvivors = rolled.filter {
        !rolledPlan.contains($0.name)
    }
    check(!rolledPlan.contains("r69.json")
          && rolledSurvivors.count
            <= TranscriptCacheLogic.maxFiles
          && rolledSurvivors.reduce(0) { $0 + $1.bytes }
            <= TranscriptCacheLogic.maxTotalBytes,
          "cache: clock rollback still reaches hard caps")
}



// 0.233-0.240 alignment: blocked deliveries, role briefs,
// Bot-dedicated candidates, child/YOLO launch options,
// Slack status/link-out.
do {
    let json = """
    {"seq":9,"kind":"user","body":"later","setup":true,
     "deliveries":[{"member_ref":"%1","state":"pending",
       "blocked_by_seq":4,"mode":"direct",
       "error":"waiting for native conversation id"}]}
    """
    let msg = try! JSONDecoder().decode(
        RoomMessage.self, from: Data(json.utf8))
    check(msg.setup == true, "align0240: setup retained")
    check(msg.deliveries.first?.blockedBySeq == 4,
          "align0240: blocked_by_seq retained")
    check(msg.deliveries.first?.mode == "direct",
          "align0240: delivery mode retained")
    check(RoomLogic.blockedSeq(msg.deliveries[0]) == 4,
          "align0240: blocked seq for pending")
    check(RoomLogic.blockedSeq(RoomDelivery(
        memberRef: "%1", state: "uncertain",
        blockedBySeq: 4)) == nil,
          "align0240: blocked only while pending")
    let old = RoomMessage(
        seq: 4, body: String(repeating: "x", count: 200),
        deliveries: [RoomDelivery(memberRef: "%1",
                                  state: "uncertain")])
    check(RoomLogic.blockedStillUncertain(old, memberRef: "%1"),
          "align0240: blocker still uncertain")
    check(!RoomLogic.blockedStillUncertain(old, memberRef: "%2"),
          "align0240: blocker is per-member")
    check(RoomLogic.blockedPreview(old.body).count == 161,
          "align0240: preview caps at 160 + ellipsis")
    check(RoomLogic.deliveryExplanation(
        "empty harness input; busy") == "等待成员输入框清空",
          "align0240: empty-input explanation first")
    let kimi = RoomMember(memberRef: "%1", kind: "pane",
                          provider: "kimi")
    check(RoomLogic.isKimiFirstConversation(
        member: kimi, delivery: msg.deliveries[0]),
          "align0240: kimi first conversation")
    check(RoomLogic.joinPrompt(autoBrief: false, prompt: "")
            == .none,
          "align0240: brief toggle off sends nothing")
    check(RoomLogic.joinPrompt(autoBrief: true, prompt: " ")
            == .empty,
          "align0240: brief toggle on needs prompt")
    check(RoomLogic.joinPrompt(autoBrief: true, prompt: "看",
                               role: "observer")
            == .prompt("仅观察，不在群里发言。看"),
          "align0240: observer brief prefix")
    check(RoomLogic.defaultBriefPrompt(role: "coordinator")
            == RoomLogic.briefPresets[1].prompt,
          "align0240: coordinator default brief")
    check(RoomLogic.setupStatus(setup: true, setupError: nil)
            == "，角色已排队",
          "align0240: setup queued status")
    check(RoomLogic.setupStatus(setup: nil,
                                setupError: "boom")
            .contains("请在成员行重试"),
          "align0240: setup error status")

    let memberJSON = """
    {"member_ref":"host~%9","kind":"pane","display_name":"Bot",
     "role":"member","state":"joined","bot_host":"host",
     "bot_id":"abc","dedicated_chat":true,
     "last_read_seq":3,"roster_seen":5,"muted":false}
    """
    let member = try! JSONDecoder().decode(
        RoomMember.self, from: Data(memberJSON.utf8))
    check(member.botId == "abc" && member.dedicatedChat == true
          && member.lastReadSeq == 3 && member.rosterSeen == 5,
          "align0240: member bot fields retained")
    check((RoomLogic.memberMeta(member) ?? "")
            .contains("房间专属"),
          "align0240: dedicated chat meta")
    let legacy = RoomMember(memberRef: "%2", botId: "abc",
                            dedicatedChat: false)
    check((RoomLogic.memberMeta(legacy) ?? "").contains("旧会话"),
          "align0240: legacy chat meta")

    func cand(_ target: String, _ host: String,
              _ botChat: String?, _ name: String)
        -> RoomLogic.CandidateInput {
        RoomLogic.CandidateInput(
            target: target, hostId: host, hostName: host,
            hostKind: host == "localhost" ? nil : "fed",
            paneNumber: 1, name: name, botChat: botChat,
            botName: botChat == nil ? nil : "MyBot",
            provider: "codex", searchText: name)
    }
    let merged = RoomLogic.mergeCandidates(
        [cand("%1", "localhost", "abc/chat1", "one"),
         cand("%2", "localhost", "abc/chat2", "two"),
         cand("%3", "localhost", nil, "plain"),
         cand("kid~%4", "kid", "xyz/chat9", "kidbot")],
        joinedBotKeys: ["kid/xyz"])
    check(merged.count == 2,
          "align0240: bot panes merge, joined bot hidden")
    check(merged[0].isBot && merged[0].name == "MyBot"
          && merged[0].haystack.contains("two"),
          "align0240: merged bot keeps search text")
    check(merged[0].meta.contains("Bot · 房间专属"),
          "align0240: candidate dedicated meta")
    check(RoomLogic.joinedBotKeys([member]) == ["host/abc"],
          "align0240: joined bot keys")

    check(RoomLogic.fullAccess(toggle: true, agent: "kimi"),
          "align0240: yolo for kimi")
    check(!RoomLogic.fullAccess(toggle: true, agent: "agy"),
          "align0240: no yolo flag for agy")
    check(!RoomLogic.fullAccess(toggle: false, agent: "codex"),
          "align0240: yolo toggle off")
    check(RoomLogic.childOnceNeeded(
        hostKind: "fed", hostId: "kid", hostName: "Kid",
        limitHosts: ["localhost"]),
          "align0240: child once outside limits")
    check(!RoomLogic.childOnceNeeded(
        hostKind: "fed", hostId: "kid", hostName: "Kid",
        limitHosts: ["localhost", "Kid"]),
          "align0240: child in limits by name")
    check(!RoomLogic.childOnceNeeded(
        hostKind: nil, hostId: "localhost", hostName: nil,
        limitHosts: ["localhost"]),
          "align0240: local host needs no approval")
    let room = Room(id: "r", name: "r", settings: [
        "harness_limits": .object([
            "hosts": .array([.string("localhost"),
                             .string("kid")])])])
    check(RoomLogic.harnessLimitHosts(room)
            == ["localhost", "kid"],
          "align0240: harness limit hosts decoded")

    let slackJSON = """
    {"enabled":true,"team":"T1","channel":"C12345",
     "peer":"U12345","revision":"r1","callback_at":10,
     "channel_type":"private","webhook_conflict":false,
     "probe":{"id":"p1","state":"posted","matched_at":20},
     "recent":[{"id":"a","state":"posted","answered":30,
                "handoff":"slack"}],
     "setup":{"id":"s1","phase":"confirm","kind":"private",
              "team":"T1","channel":"C12345","peer":"U12345",
              "callback":true}}
    """
    let slack = try! JSONDecoder().decode(
        SlackStatus.self, from: Data(slackJSON.utf8))
    check(slack.enabled && slack.setup?.phase == "confirm",
          "align0240: slack status + setup decoded")
    check(SlackLogic.checks(slack).reply == "已答复",
          "align0240: slack reply check")
    check(SlackLogic.targetLine(botName: "dot",
                                setup: slack.setup!)
            == "ext:dot → T1 / C12345 / U12345。"
            + "频道成员可见后续主聊消息。",
          "align0240: slack confirm target line")
    check(SlackLogic.pollDelay(phase: "install") == 3.5
          && SlackLogic.pollDelay(phase: "channel") == nil,
          "align0240: slack poll phases")
    check(SlackLogic.httpsOrigin(
        URL(string: "https://example.org:8443/x")!)
            == "https://example.org:8443",
          "align0240: slack https origin")
    check(SlackLogic.httpsOrigin(
        URL(string: "http://100.123.123.3:8787")!) == nil,
          "align0240: slack http origin rejected")
    check(SlackLogic.webSettingsURL(
        URL(string: "https://example.org:8443/x")!)?.absoluteString
            == "https://example.org:8443/?settings=1",
          "align0240: slack web settings link-out")
    check(SlackLogic.webSettingsURL(
        URL(string: "http://100.123.123.3:8787")!) == nil,
          "align0240: slack link-out needs https")
    check(SlackLogic.recentLine(slack.recent[0])
            == "a · 已答复",
          "align0240: slack recent line")
}


// #229 review fixes: blocked-row identity, brief retry
// preservation, candidate name upgrade, harness restart
// choice binding.
do {
    // Blocker N→M under the same member resets state.
    var row = RoomLogic.BlockedRowState()
    let keyN = RoomLogic.blockedRowKey(
        scope: "p|s|r", memberRef: "%1", blockedSeq: 4)
    let keyM = RoomLogic.blockedRowKey(
        scope: "p|s|r", memberRef: "%1", blockedSeq: 7)
    row.retarget(key: keyN)
    _ = row.toggleExpanded()
    check(row.beginLoad(), "review229: blocked load begins")
    check(row.finishLoad(key: keyN, preview: "old"),
          "review229: blocked preview lands")
    check(row.beginResolve(), "review229: resolve busy")
    row.retarget(key: keyM)
    check(row.preview == nil && !row.busy && !row.expanded
          && !row.loading,
          "review229: N to M resets preview and busy")
    check(!row.finishLoad(key: keyN, preview: "stale"),
          "review229: late N preview rejected")
    check(!row.finishResolve(key: keyN, action: "skip",
                             success: true),
          "review229: late N resolve rejected")
    // Disappear/return: loading cleared, same-key preview
    // retained, failed skip recovers buttons.
    row.retarget(key: keyM)
    _ = row.toggleExpanded()
    check(row.beginLoad(), "review229: M load begins")
    row.disappear()
    check(!row.loading && row.expanded,
          "review229: disappear clears loading only")
    check(row.beginLoad(), "review229: return reloads")
    check(row.finishLoad(key: keyM, preview: "m"),
          "review229: M preview lands")
    check(row.beginResolve(), "review229: M resolve busy")
    check(row.finishResolve(key: keyM, action: "skip",
                            success: false)
          && !row.busy && row.preview == "m",
          "review229: failed skip recovers buttons")
    check(row.beginResolve(), "review229: retry after failure")
    check(row.finishResolve(key: keyM, action: "retry",
                            success: true) && !row.busy,
          "review229: ack settles resolve")

    // setup_error preservation: only with member+prompt+
    // error; failure keeps state, success clears.
    check(RoomLogic.BriefRetryState.make(
        memberRef: nil, memberName: "x", prompt: "p",
        setupError: "boom", clientMsgId: "c1") == nil,
          "review229: brief retry needs member")
    check(RoomLogic.BriefRetryState.make(
        memberRef: "%9", memberName: "x", prompt: "p",
        setupError: nil, clientMsgId: "c1") == nil,
          "review229: no setup error no retry state")
    var brief = RoomLogic.BriefRetryState.make(
        memberRef: "%9", memberName: "Bot", prompt: "role",
        setupError: "boom", clientMsgId: "c1")!
    check(brief.beginRetry() && !brief.beginRetry(),
          "review229: brief retry single-flight")
    check(!brief.finishRetry(success: false, error: "again")
          && brief.error == "again" && !brief.busy
          && brief.clientMsgId == "c1",
          "review229: brief failure keeps same intent")
    check(brief.beginRetry()
          && brief.finishRetry(success: true, error: nil),
          "review229: brief success clears")

    // Candidate Bot name: stable ID until a later pane
    // supplies bot_name; harness shown in meta.
    func botCand(_ target: String, _ botName: String?,
                 _ title: String)
        -> RoomLogic.CandidateInput {
        RoomLogic.CandidateInput(
            target: target, hostId: "localhost",
            hostName: "localhost", paneNumber: 1,
            name: title, botChat: "abc/chat",
            botName: botName, provider: "kimi",
            searchText: title)
    }
    let unnamed = RoomLogic.mergeCandidates(
        [botCand("%1", nil, "random chat title")],
        joinedBotKeys: [])
    check(unnamed.first?.name == "abc",
          "review229: bot id over chat title")
    check(unnamed.first?.meta.contains("Kimi") == true,
          "review229: bot candidate shows harness")
    let upgraded = RoomLogic.mergeCandidates(
        [botCand("%1", nil, "random chat title"),
         botCand("%2", "MyBot", "other title")],
        joinedBotKeys: [])
    check(upgraded.count == 1
          && upgraded.first?.name == "MyBot",
          "review229: later bot_name upgrades row")

    // Harness restart choice binding.
    typealias HR = HarnessRestartLogic
    let paneA = HR.PaneIdentity(id: "%1", pid: "10",
                                provider: "codex")
    let paneB = HR.PaneIdentity(id: "%1", pid: "11",
                                provider: "codex")
    var choices: [String: String] = [:]
    choices[HR.choiceKey(host: "h1", provider: "codex",
                         paneId: "%1", panePid: "10")] = "yolo"
    check(HR.access(choices: choices, host: "h1",
                    provider: "codex", pane: paneA) == "yolo",
          "review229: exact choice kept")
    check(HR.access(choices: choices, host: "h2",
                    provider: "codex", pane: paneA) == "",
          "review229: same provider other host cleared")
    check(HR.access(choices: choices, host: "h1",
                    provider: "codex", pane: paneB) == "",
          "review229: reused pane id new pid cleared")
    check(HR.access(choices: choices, host: "h1",
                    provider: "codex", pane: nil) == "",
          "review229: missing pane no choice")
    check(HR.fullAccess("") == nil
          && HR.fullAccess("yolo") == true
          && HR.fullAccess("normal") == false,
          "review229: omission true false")
    check(HR.identitiesChanged(old: [paneA], new: [paneB])
          && !HR.identitiesChanged(old: [paneA], new: [paneA]),
          "review229: identity change detection")
    let choice = HR.Choice(host: "h1", provider: "codex",
                           paneId: "%1", panePid: "10",
                           access: "yolo")
    check(HR.isCurrent(choice, host: "h1", panes: [paneA])
          && !HR.isCurrent(choice, host: "h2", panes: [paneA])
          && !HR.isCurrent(choice, host: "h1", panes: [paneB]),
          "review229: confirmation bound to host and pid")
    let batch = HR.batch(
        host: "h1", provider: "codex", access: "normal",
        panes: [HR.PaneIdentity(id: "kid~%3", pid: "30",
                                provider: "codex"),
                HR.PaneIdentity(id: "%4", pid: "40",
                                provider: "kimi")])
    check(batch.targets.count == 1
          && batch.targets[0].pane == "%3"
          && batch.targets[0].pid == "30"
          && batch.access == "normal",
          "review229: batch snapshot exact targets")
}

if failures > 0 {
    print("\(failures) FAILURES")
    exit(1)
}
print("ALL PASS")
