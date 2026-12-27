import Foundation
import UIKit
import os

/// Minimal on-device perf probe (2026-12-25, extbot lag hunt).
/// Default OFF (UserDefaults `perfProbeEnabled`); Settings →
/// 诊断 toggles it. While off every hook is one cached-Bool
/// check — no engine, no display link, no allocation, no
/// @State counters anywhere. While on, a CADisplayLink on the
/// main run loop (.common, so scroll tracking still ticks)
/// buckets frame times and flushes one <600-char AppLog line
/// every 10s; upload it via Settings → 日志反馈 as usual.
///
/// Flush line fields:
///   mode/act   last PerfProbe.context (chat/dsh/other, activity)
///   fps/fr     frames in window / active seconds
///   hist       frame ms buckets <9/<17/<25/<34/<50/<100/>=100
///   hitch/ht   frames >1.5x nominal duration, excess ms total
///   worst      slowest frame ms + context it happened in
///   iv         input→next vsync target: n/avg/max ms (+name)
///   body       SwiftUI body evaluations per view in window
///   mark       named events: n, value sum/max (poll, snapshot)
///   span       named intervals: n/avg/max ms (loadEarlier)
///   mem        phys_footprint/resident MB at flush
/// Marks/spans/context/hitch also emit os_signpost events
/// (subsystem xyz.122990.tmuxweb, category perf) for Instruments.
/// Hooks are main-thread only (SwiftUI body/onChange/tasks);
/// counters are lock-guarded regardless. Counts and timings
/// only — never message text, never tokens.
enum PerfProbe {
    static let defaultsKey = "perfProbeEnabled"

    /// Cached at first access; hooks never re-read UserDefaults.
    private(set) static var enabled =
        UserDefaults.standard.bool(forKey: defaultsKey)

    static func setEnabled(_ on: Bool) {
        guard on != enabled else { return }
        enabled = on
        UserDefaults.standard.set(on, forKey: defaultsKey)
        if on { Engine.shared.start() } else { Engine.shared.stop() }
        AppLog.log("perf", "probe \(on ? "on" : "off")")
    }

    /// Current surface + activity, for hitch attribution.
    /// Pass literals / precomputed labels: arguments are
    /// evaluated even while off.
    static func context(mode: String, activity: String) {
        guard enabled else { return }
        Engine.shared.context(mode: mode, activity: activity)
    }

    /// One SwiftUI body evaluation of the named view.
    static func body(_ name: String) {
        guard enabled else { return }
        Engine.shared.countBody(name)
    }

    /// User input (draft keystroke): latency to the next
    /// frame's targetTimestamp is sampled on the next tick.
    /// Earliest pending input wins (worst case per frame).
    static func input(_ name: String) {
        guard enabled else { return }
        Engine.shared.input(name)
    }

    /// Named event; `value` is a count payload (rows, msgs).
    static func mark(_ name: String, value: Int = 1) {
        guard enabled else { return }
        Engine.shared.mark(name, value: value)
    }

    struct Span {
        let name: String
        let start: Double
        let state: OSSignpostIntervalState?
    }

    static func begin(_ name: String) -> Span {
        guard enabled else { return Span(name: name, start: 0, state: nil) }
        return Engine.shared.begin(name)
    }

    static func end(_ span: Span) {
        guard enabled, span.start > 0 else { return }
        Engine.shared.end(span)
    }

    /// Read-only summary for the debug server's /perf.
    /// Does not reset the window; last_flush is the most
    /// recent 10s line exactly as written to AppLog.
    static func debugSnapshot() -> [String: Any] {
        Engine.shared.snapshot(enabled: enabled)
    }
}

private final class Engine: NSObject {
    static let shared = Engine()

    private let lock = NSLock()
    private let signposter = OSSignposter(
        subsystem: "xyz.122990.tmuxweb", category: "perf")
    private var link: CADisplayLink?
    private var windowStart = 0.0
    private var lastTimestamp = 0.0

    // Window state, reset on every flush.
    private var mode = "other"
    private var activity = "-"
    private var contextChanges = 0
    private var frames = 0
    private var activeSeconds = 0.0
    private var hist = [Int](repeating: 0, count: 7)
    private var hitches = 0
    private var hitchExcessMs = 0.0
    private var worstMs = 0.0
    private var worstContext = "-"
    private var pendingInput: (name: String, time: Double)?
    private var inputN = 0
    private var inputSumMs = 0.0
    private var inputMaxMs = 0.0
    private var inputMaxName = "-"
    private var bodies: [String: Int] = [:]
    private var marks: [String: (n: Int, sum: Int, max: Int)] = [:]
    private var spans: [String: (n: Int, sumMs: Double, maxMs: Double)] = [:]
    private var lastFlushLine: String?

    // MARK: - lifecycle (main thread)

    func start() {
        lock.lock(); defer { lock.unlock() }
        startLocked()
    }

    /// Lazy start for a persisted-on probe: the first hook
    /// after launch brings the link up, so App needs no hook.
    private func ensureStartedLocked() {
        if link == nil { startLocked() }
    }

    private func startLocked() {
        guard link == nil else { return }
        resetWindowLocked()
        windowStart = CACurrentMediaTime()
        lastTimestamp = 0
        let link = CADisplayLink(target: self,
                                 selector: #selector(tick(_:)))
        link.add(to: .main, forMode: .common)
        self.link = link
    }

    func stop() {
        lock.lock()
        let line = frames > 0 || !bodies.isEmpty ? flushLineLocked() : nil
        link?.invalidate()
        link = nil
        pendingInput = nil
        lock.unlock()
        if let line { AppLog.log("perf", line) }
    }

    // MARK: - hooks

    func context(mode: String, activity: String) {
        lock.lock(); defer { lock.unlock() }
        ensureStartedLocked()
        guard mode != self.mode || activity != self.activity else { return }
        self.mode = mode
        self.activity = activity
        contextChanges += 1
        signposter.emitEvent("context")
    }

    func countBody(_ name: String) {
        lock.lock(); defer { lock.unlock() }
        ensureStartedLocked()
        bodies[name, default: 0] += 1
    }

    func input(_ name: String) {
        lock.lock(); defer { lock.unlock() }
        ensureStartedLocked()
        if pendingInput == nil {
            pendingInput = (name, CACurrentMediaTime())
        }
    }

    func mark(_ name: String, value: Int) {
        lock.lock(); defer { lock.unlock() }
        ensureStartedLocked()
        var stat = marks[name] ?? (0, 0, 0)
        stat.n += 1
        stat.sum += value
        stat.max = max(stat.max, value)
        marks[name] = stat
        signposter.emitEvent(Self.eventName(name), "\(value)")
    }

    func begin(_ name: String) -> PerfProbe.Span {
        lock.lock(); defer { lock.unlock() }
        ensureStartedLocked()
        let state = signposter.beginInterval(
            Self.eventName(name), id: signposter.makeSignpostID())
        return PerfProbe.Span(name: name,
                              start: CACurrentMediaTime(), state: state)
    }

    func end(_ span: PerfProbe.Span) {
        let ms = (CACurrentMediaTime() - span.start) * 1000
        lock.lock(); defer { lock.unlock() }
        var stat = spans[span.name] ?? (0, 0, 0)
        stat.n += 1
        stat.sumMs += ms
        stat.maxMs = max(stat.maxMs, ms)
        spans[span.name] = stat
        if let state = span.state {
            signposter.endInterval(Self.eventName(span.name), state)
        }
    }

    // MARK: - display link

    @objc private func tick(_ link: CADisplayLink) {
        lock.lock()
        if let pending = pendingInput {
            pendingInput = nil
            let ms = (link.targetTimestamp - pending.time) * 1000
            if ms >= 0, ms < 1000 {
                inputN += 1
                inputSumMs += ms
                if ms > inputMaxMs {
                    inputMaxMs = ms
                    inputMaxName = pending.name
                }
            }
        }
        if lastTimestamp > 0 {
            let dt = link.timestamp - lastTimestamp
            if dt > 0, dt < 1 {
                let ms = dt * 1000
                frames += 1
                activeSeconds += dt
                hist[Self.bucket(ms)] += 1
                let nominal = link.duration > 0 ? link.duration : 1.0 / 60
                if dt > nominal * 1.5 {
                    hitches += 1
                    hitchExcessMs += (dt - nominal) * 1000
                    if ms > 50 {
                        signposter.emitEvent("hitch", "\(Int(ms))")
                    }
                }
                if ms > worstMs {
                    worstMs = ms
                    worstContext = "\(mode)/\(activity)"
                }
            }
        }
        lastTimestamp = link.timestamp
        var line: String?
        if CACurrentMediaTime() - windowStart >= 10 {
            line = flushLineLocked()
            windowStart = CACurrentMediaTime()
        }
        lock.unlock()
        if let line { AppLog.log("perf", line) }
    }

    /// Signpost names must be StaticString; map the fixed
    /// hook names so Instruments rows stay distinguishable.
    private static func eventName(_ name: String) -> StaticString {
        switch name {
        case "pollNew": return "pollNew"
        case "pollSame": return "pollSame"
        case "dshSnap": return "dshSnap"
        case "museSnap": return "museSnap"
        case "loadEarlier": return "loadEarlier"
        default: return "mark"
        }
    }

    private static func bucket(_ ms: Double) -> Int {
        switch ms {
        case ..<9: return 0
        case ..<17: return 1
        case ..<25: return 2
        case ..<34: return 3
        case ..<50: return 4
        case ..<100: return 5
        default: return 6
        }
    }

    // MARK: - flush

    private func resetWindowLocked() {
        contextChanges = 0
        frames = 0
        activeSeconds = 0
        hist = [Int](repeating: 0, count: 7)
        hitches = 0
        hitchExcessMs = 0
        worstMs = 0
        worstContext = "-"
        inputN = 0
        inputSumMs = 0
        inputMaxMs = 0
        inputMaxName = "-"
        bodies = [:]
        marks = [:]
        spans = [:]
    }

    /// Builds the window line and resets. Caller holds lock.
    /// Hard-capped at 590 chars (AppLog itself caps at 600).
    private func flushLineLocked() -> String {
        let fps = activeSeconds > 0
            ? Double(frames) / activeSeconds : 0
        let bodyText = bodies.sorted { $0.value > $1.value }
            .prefix(5).map { "\($0.key)=\($0.value)" }
            .joined(separator: ",")
        let markText = marks.sorted { $0.value.n > $1.value.n }
            .prefix(5)
            .map { "\($0.key)=\($0.value.n)/\($0.value.sum)/\($0.value.max)" }
            .joined(separator: ",")
        let spanText = spans.sorted { $0.value.n > $1.value.n }
            .prefix(3)
            .map { name, s in
                "\(name)=\(s.n)/\(Self.fmt(s.sumMs / Double(s.n)))"
                    + "/\(Self.fmt(s.maxMs))"
            }
            .joined(separator: ",")
        let mem = Self.memoryMB()
        var line = "mode=\(mode) act=\(activity) ctx=\(contextChanges)"
            + " fps=\(Self.fmt(fps)) fr=\(frames)"
            + " hist=\(hist.map(String.init).joined(separator: "/"))"
            + " hitch=\(hitches) ht=\(Int(hitchExcessMs))ms"
            + " worst=\(Self.fmt(worstMs))ms@\(worstContext)"
            + " iv=\(inputN)/\(Self.fmt(inputN > 0 ? inputSumMs / Double(inputN) : 0))"
            + "/\(Self.fmt(inputMaxMs))@\(inputMaxName)"
            + " body[\(bodyText)] mark[\(markText)] span[\(spanText)]"
            + " mem=\(mem.footprint)/\(mem.resident)MB"
        if line.count > 590 { line = String(line.prefix(590)) }
        lastFlushLine = line
        resetWindowLocked()
        return line
    }

    /// Non-destructive snapshot for /perf (caller: debug
    /// server). Window counters are the in-progress 10s
    /// window; last_flush is the previous completed line.
    func snapshot(enabled: Bool) -> [String: Any] {
        lock.lock(); defer { lock.unlock() }
        let fps = activeSeconds > 0
            ? Double(frames) / activeSeconds : 0
        let mem = Self.memoryMB()
        return [
            "enabled": enabled,
            "mode": mode,
            "activity": activity,
            "window_frames": frames,
            "window_fps": (fps * 10).rounded() / 10,
            "window_hitches": hitches,
            "window_worst_ms": (worstMs * 10).rounded() / 10,
            "window_worst_context": worstContext,
            "last_flush": lastFlushLine ?? NSNull(),
            "memory_mb": ["footprint": mem.footprint,
                          "resident": mem.resident],
            "note": enabled
                ? "10s flush lines also land in AppLog [perf]"
                : "probe off; enable in Settings → 诊断",
        ]
    }

    private static func fmt(_ value: Double) -> String {
        String(format: "%.1f", value)
    }

    /// phys_footprint (jetsam accounting) / resident, MB.
    private static func memoryMB() -> (footprint: Int, resident: Int) {
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(
            MemoryLayout<task_vm_info_data_t>.size
                / MemoryLayout<integer_t>.size)
        let result = withUnsafeMutablePointer(to: &info) { pointer in
            pointer.withMemoryRebound(
                to: integer_t.self, capacity: Int(count)) {
                task_info(mach_task_self_,
                          task_flavor_t(TASK_VM_INFO), $0, &count)
            }
        }
        guard result == KERN_SUCCESS else { return (0, 0) }
        return (Int(info.phys_footprint / 1_048_576),
                Int(info.resident_size / 1_048_576))
    }
}
