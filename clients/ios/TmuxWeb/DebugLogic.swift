import Foundation

/// Pure decision logic for the in-app remote-debug server
/// (0.164.0). No UIKit/SwiftUI/Network imports: every
/// security decision — LAN/tailnet source check, Bearer auth,
/// method/route gating, default-off — is made here so
/// Tests/main.swift can execute it on macOS CI / #614 and
/// the Linux regression can guard the wiring.
///
/// Security boundary (see clients/ios-debug-mcp/README.md):
/// default OFF; when on, read-only GET only, source must be
/// a LAN address (RFC1918 / link-local / ULA) or a Tailscale
/// tailnet address (CGNAT 100.64.0.0/10 or ULA
/// fd7a:115c:a1e0::/48) — user allowed LAN 2026-12-29 — and
/// a per-device Bearer token
/// (Keychain, rotatable in Settings) must match in
/// constant time. Anything unparseable fails closed.
enum DebugLogic {
    static let defaultPort: UInt16 = 8765
    /// Back-compat alias; live code uses configuredPort.
    static let port: UInt16 = defaultPort
    static let enabledDefaultsKey = "debugServerEnabled"
    static let portDefaultsKey = "debugServerPort"
    static let tokenKeychainAccount = "debug-server-token"
    static let tokenCreatedDefaultsKey =
        "debugServerTokenCreatedAt"
    /// Configurable to dodge conflicts (user report:
    /// 8765 may collide). Unprivileged range only.
    static let portRange: ClosedRange<Int> = 1024...65535

    static func validatedPort(_ raw: String) -> UInt16? {
        let trimmed = raw.trimmingCharacters(
            in: .whitespaces)
        guard !trimmed.isEmpty,
              trimmed.allSatisfy({ $0.isNumber }),
              !(trimmed.count > 1
                && trimmed.hasPrefix("0")),
              let value = Int(trimmed),
              portRange.contains(value) else { return nil }
        return UInt16(value)
    }

    /// Persisted value (0/absent = never set) resolved
    /// to a usable port; garbage falls back to default
    /// rather than silently listening somewhere odd.
    static func resolvedPort(stored: Int) -> UInt16 {
        portRange.contains(stored)
            ? UInt16(stored) : defaultPort
    }

    enum TokenDecision: Equatable {
        case keepExisting
        case generate
    }

    /// Token is persistent: an existing token is NEVER
    /// refreshed by toggling, relaunching or opening
    /// Settings — only explicit user rotation replaces
    /// it (user requirement, 2026-12-27).
    static func tokenDecision(
        existing: String?) -> TokenDecision {
        if let existing, existing.count >= 32 {
            return .keepExisting
        }
        return .generate
    }

    /// Where the token actually lives (peer review,
    /// 0.182.0): the fallback is weaker than Keychain
    /// and must be disclosed, not hidden. Keychain =
    /// AfterFirstUnlock; fallback file =
    /// CompleteUntilFirstUserAuthentication, excluded
    /// from backup, cleared on every rotation.
    enum TokenStorage: Equatable {
        case keychain, fallbackFile, none
        var disclosure: String {
            switch self {
            case .keychain:
                return "Keychain（首次解锁后可用）"
            case .fallbackFile:
                return "App 容器兜底文件（Keychain 不可用；"
                    + "首次解锁后可用、不进备份、"
                    + "轮换时清除旧兜底）"
            case .none:
                return "未保存"
            }
        }
    }

    static func tokenStorage(keychain: String?,
                             fallback: String?)
        -> TokenStorage {
        if let keychain, !keychain.isEmpty {
            return .keychain
        }
        if let fallback, !fallback.isEmpty {
            return .fallbackFile
        }
        return .none
    }

    /// Read-only routes. Screenshot is the only non-JSON
    /// one and the most sensitive (contains user content);
    /// it sits behind the same LAN/tailnet+token gate.
    static let routes: Set<String> = [
        "/health", "/state", "/logs", "/perf",
        "/network", "/screenshot",
    ]

    // Resource bounds (peer review, 0.165.0): a debug
    // listener must not become a local DoS / token-guessing
    // oracle. Concurrent connections are capped globally;
    // requests are fixed-window rate limited per source,
    // screenshots (the expensive, sensitive route) tighter.
    static let maxConnections = 8
    static let rateWindowSeconds: Double = 60
    static let maxRequestsPerWindow = 120
    static let maxScreenshotsPerWindow = 20

    static func admitConnection(current: Int) -> Bool {
        current >= 0 && current < maxConnections
    }

    /// Over-cap reply (peer ruling): an allowed caller
    /// over the connection cap gets an explicit 429
    /// `rate_limited`, never a silent close, so the MCP
    /// client can type and back off. Disallowed /
    /// unparseable sources still fail closed with no
    /// reply (they learn nothing, cap or not).
    static func excessConnectionStatus(
        remoteAddress: String?) -> Int? {
        guard let remoteAddress,
              isAllowedSourceAddress(remoteAddress) else {
            return nil
        }
        return 429
    }

    /// Fixed-window per-source limiter. `now` is injected
    /// (seconds) so Tests can drive window rollover.
    /// Returns retry-after seconds when limited, else nil.
    /// Counts every authenticated-or-not allowed-source
    /// request the caller feeds it, so token guessing is
    /// bounded too; disallowed sources never reach it.
    struct RateWindow: Equatable {
        var windowStart: Double = 0
        var requests: Int = 0
        var screenshots: Int = 0

        mutating func check(route: String?,
                            now: Double) -> Int? {
            if now - windowStart >= rateWindowSeconds
                || now < windowStart {
                windowStart = now
                requests = 0
                screenshots = 0
            }
            let retry = max(1, Int(
                rateWindowSeconds - (now - windowStart)))
            if requests >= maxRequestsPerWindow {
                return retry
            }
            if route == "/screenshot"
                && screenshots >= maxScreenshotsPerWindow {
                return retry
            }
            requests += 1
            if route == "/screenshot" { screenshots += 1 }
            return nil
        }
    }

    /// What /logs redaction actually removes (per line,
    /// LogLogic.sanitizeLine) — listed in the payload and
    /// README so nobody over-trusts "sanitized".
    static let logRedactedFields = [
        "bearer_tokens",
        "token/password/secret/api_key/authorization values",
        "jwt_like_triplets",
        "line_tail_beyond_600_chars",
    ]
    /// What /logs may still contain. Treat as sensitive:
    /// decision-chain lines carry ids and state, and the
    /// screenshot/state routes carry screen content.
    static let logSensitiveFields = [
        "timestamps_and_event_names",
        "pane/session/chat/host identifiers",
        "request_ids_status_and_timings",
        "keyboard/focus/canvas/cover state",
        "error_summaries",
    ]

    enum Decision: Equatable {
        case allow(route: String)
        case disabled
        case forbiddenSource
        case unauthorized
        case methodNotAllowed
        case notFound
    }

    /// Single gate for every request. Order matters:
    /// disabled → source → auth → method → route, so a
    /// disallowed caller learns nothing (not even whether
    /// the token or route was right).
    static func authorize(enabled: Bool, method: String,
                          path: String, remoteAddress: String?,
                          authorization: String?,
                          token: String?) -> Decision {
        guard enabled else { return .disabled }
        guard let remoteAddress,
              isAllowedSourceAddress(remoteAddress) else {
            return .forbiddenSource
        }
        guard let token, !token.isEmpty,
              let presented = bearerToken(authorization),
              constantTimeEqual(presented, token) else {
            return .unauthorized
        }
        guard method == "GET" else { return .methodNotAllowed }
        guard routes.contains(path) else { return .notFound }
        return .allow(route: path)
    }

    /// "Bearer <token>" only; scheme case-insensitive,
    /// exactly one token, no embedded whitespace.
    static func bearerToken(_ header: String?) -> String? {
        guard let header else { return nil }
        let parts = header.split(separator: " ",
                                 omittingEmptySubsequences: true)
        guard parts.count == 2,
              parts[0].lowercased() == "bearer" else { return nil }
        return String(parts[1])
    }

    /// Constant-time over the longer length; length itself
    /// is not secret (fixed-size generated tokens).
    static func constantTimeEqual(_ a: String,
                                  _ b: String) -> Bool {
        let ab = Array(a.utf8), bb = Array(b.utf8)
        var diff = ab.count ^ bb.count
        for i in 0..<max(ab.count, bb.count) {
            let x: UInt8 = i < ab.count ? ab[i] : 0
            let y: UInt8 = i < bb.count ? bb[i] : 0
            diff |= Int(x ^ y)
        }
        return diff == 0
    }

    /// Allowed sources: tailnet OR LAN (user, 2026-12-29
    /// 「局域网可以允许接入」). Public and loopback stay
    /// rejected; garbage fails closed. Token still required.
    static func isAllowedSourceAddress(_ raw: String) -> Bool {
        isTailnetAddress(raw) || isLANAddress(raw)
    }

    /// LAN only: RFC1918 (10/8, 172.16/12, 192.168/16),
    /// IPv4 link-local 169.254/16, IPv6 ULA fc00::/7 and
    /// link-local fe80::/10. IPv4-mapped IPv6 unwraps first.
    static func isLANAddress(_ raw: String) -> Bool {
        let addr = normalized(raw)
        let lower = addr.lowercased()
        if lower.hasPrefix("::ffff:") {
            return isLANIPv4(String(lower.dropFirst(7)))
        }
        if addr.contains(":") {
            guard let values = ipv6Groups(lower) else { return false }
            return (values[0] & 0xfe00) == 0xfc00
                || (values[0] & 0xffc0) == 0xfe80
        }
        return isLANIPv4(addr)
    }

    private static func isLANIPv4(_ addr: String) -> Bool {
        guard let o = ipv4Octets(addr) else { return false }
        return o[0] == 10
            || (o[0] == 172 && (16...31).contains(o[1]))
            || (o[0] == 192 && o[1] == 168)
            || (o[0] == 169 && o[1] == 254)
    }

    /// Tailscale addresses only:
    ///   IPv4 CGNAT 100.64.0.0/10 (100.64–100.127)
    ///   IPv6 ULA fd7a:115c:a1e0::/48
    /// IPv4-mapped IPv6 (::ffff:100.x) unwraps first.
    static func isTailnetAddress(_ raw: String) -> Bool {
        let addr = normalized(raw)
        let lower = addr.lowercased()
        if lower.hasPrefix("::ffff:") {
            return isTailnetIPv4(String(lower.dropFirst(7)))
        }
        if addr.contains(":") {
            return isTailnetIPv6(lower)
        }
        return isTailnetIPv4(addr)
    }

    private static func normalized(_ raw: String) -> String {
        var addr = raw.trimmingCharacters(in: .whitespaces)
        // Strip a zone id (fe80::1%en0); parse deterministically.
        if let pct = addr.firstIndex(of: "%") {
            addr = String(addr[..<pct])
        }
        return addr
    }

    private static func ipv4Octets(_ addr: String) -> [Int]? {
        let parts = addr.split(separator: ".",
                               omittingEmptySubsequences: false)
        guard parts.count == 4 else { return nil }
        var octets: [Int] = []
        for part in parts {
            // No leading zeros / signs / spaces: inet_aton
            // spellings (0100.64.0.1, 0x64...) fail closed.
            guard !part.isEmpty, part.count <= 3,
                  part.allSatisfy({ $0.isNumber }),
                  !(part.count > 1 && part.hasPrefix("0")),
                  let value = Int(part), value <= 255 else {
                return nil
            }
            octets.append(value)
        }
        return octets
    }

    private static func isTailnetIPv4(_ addr: String) -> Bool {
        guard let octets = ipv4Octets(addr) else { return false }
        return octets[0] == 100 && (64...127).contains(octets[1])
    }

    private static func ipv6Groups(_ addr: String) -> [UInt16]? {
        let halves = addr.split(separator: ":",
                                omittingEmptySubsequences: false)
        var groups: [String] = []
        if halves.contains("") {
            let sides = addr.components(separatedBy: "::")
            guard sides.count == 2 else { return nil }
            let left = sides[0].isEmpty ? []
                : sides[0].split(separator: ":").map(String.init)
            let right = sides[1].isEmpty ? []
                : sides[1].split(separator: ":").map(String.init)
            guard left.count + right.count <= 8 else { return nil }
            groups = left
                + Array(repeating: "0",
                        count: 8 - left.count - right.count)
                + right
        } else {
            groups = halves.map(String.init)
        }
        guard groups.count == 8 else { return nil }
        var values: [UInt16] = []
        for group in groups {
            guard !group.isEmpty, group.count <= 4,
                  let value = UInt16(group, radix: 16) else {
                return nil
            }
            values.append(value)
        }
        return values
    }

    private static func isTailnetIPv6(_ addr: String) -> Bool {
        guard let values = ipv6Groups(addr) else { return false }
        return values[0] == 0xfd7a && values[1] == 0x115c
            && values[2] == 0xa1e0
    }

    /// `?tail=N` for /logs and /network: default 200,
    /// clamped 1...2000, garbage falls back to default.
    static func tailParameter(_ query: String?) -> Int {
        guard let query else { return 200 }
        for pair in query.split(separator: "&") {
            let kv = pair.split(separator: "=",
                                maxSplits: 1)
            if kv.count == 2, kv[0] == "tail",
               let value = Int(kv[1]) {
                return min(max(value, 1), 2000)
            }
        }
        return 200
    }

    /// Token rotation: the replacement must differ from
    /// the current token; a generator that repeats itself
    /// (broken RNG) yields nil rather than silently
    /// keeping the old credential valid.
    static func rotatedToken(current: String?,
                             generate: () -> String?) -> String? {
        for _ in 0..<4 {
            guard let candidate = generate(),
                  candidate.count >= 32 else { continue }
            if candidate != current { return candidate }
        }
        return nil
    }

    /// Default-off is a load-bearing invariant: absent or
    /// false in defaults means no listener, ever.
    static func shouldListen(enabledFlag: Bool?,
                             hasToken: Bool) -> Bool {
        enabledFlag == true && hasToken
    }

    /// Restart always lands OFF (user requirement): the
    /// toggle is a per-session grant, never restored by
    /// launch. A persisted "on" from a previous session
    /// is cleared at startup; only an explicit in-session
    /// toggle starts the listener. "Off" therefore also
    /// persists trivially across restarts.
    static func shouldListenOnLaunch(enabledFlag: Bool?,
                                     hasToken: Bool) -> Bool {
        _ = enabledFlag; _ = hasToken
        return false
    }
}
