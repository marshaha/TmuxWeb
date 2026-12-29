import Foundation
import Network
import Security
import UIKit

/// In-app remote-debug server (0.164.0): read-only HTTP on
/// a configurable port (default 8765) for LAN/tailnet debugging from an MCP client
/// (clients/ios-debug-mcp). Default OFF — no listener, no
/// observers, no cost until Settings → 诊断 turns it on.
/// When on, every request passes DebugLogic.authorize:
/// LAN or tailnet source (RFC1918/link-local/ULA,
/// 100.64.0.0/10, fd7a:115c:a1e0::/48)
/// plus a Keychain Bearer token, GET only. Turning the
/// toggle off cancels the listener, disconnects every
/// live connection and terminates in-flight requests;
/// launch always lands off (per-session grant).
///
/// The listener binds all interfaces because iOS gives no
/// stable handle on the Tailscale utun interface; the
/// per-connection source check is the boundary, and it
/// fails closed on anything unparseable. HTTP is plain:
/// confidentiality comes from the token (and WireGuard
/// on tailnet; LAN is plaintext) — never expose this
/// port to the public internet.
final class DebugServer {
    static let shared = DebugServer()

    private let queue = DispatchQueue(label: "tmuxweb.debug")
    private let lock = NSLock()
    private var listener: NWListener?
    private var boundPort: UInt16?
    private var lastError: String?
    private var startedAt: Date?
    private var served = 0
    private var rejected = 0
    private var rateLimited = 0
    private var rateWindows: [String: DebugLogic.RateWindow]
        = [:]
    private var keyboardFrame: CGRect?
    private var keyboardVisible = false
    private var observers: [NSObjectProtocol] = []
    /// Live connections, so toggling off disconnects
    /// everyone immediately (not just the listener).
    private var connections: [ObjectIdentifier: NWConnection] = [:]
    /// Bumped on every start/stop; in-flight work from a
    /// previous generation must not answer after close.
    private var generation = 0

    private init() {}

    var isListening: Bool {
        lock.lock(); defer { lock.unlock() }
        return listener != nil
    }

    /// Port the listener actually bound (nil when off
    /// or failed, e.g. conflict) + last start error,
    /// surfaced in Settings instead of silent refusal.
    var status: (boundPort: UInt16?, error: String?) {
        lock.lock(); defer { lock.unlock() }
        return (boundPort, lastError)
    }

    static var configuredPort: UInt16 {
        DebugLogic.resolvedPort(stored:
            UserDefaults.standard.integer(
                forKey: DebugLogic.portDefaultsKey))
    }

    /// Persist a new port; restart the listener in
    /// place when on. Returns false on invalid input.
    @discardableResult
    func setPort(_ raw: String) -> Bool {
        guard let port = DebugLogic.validatedPort(raw)
        else { return false }
        UserDefaults.standard.set(
            Int(port), forKey: DebugLogic.portDefaultsKey)
        AppLog.log("debug", "port set to \(port)")
        if Self.enabledFlag {
            stop()
            start()
        }
        return true
    }

    static var enabledFlag: Bool {
        UserDefaults.standard.bool(
            forKey: DebugLogic.enabledDefaultsKey)
    }

    // MARK: - token (Keychain; never logged)

    /// Token persistence: Keychain first, verified by
    /// read-back. Sideloaded/unsigned installs can lose
    /// Keychain access (entitlement), which previously
    /// made every enable mint a fresh token — fall back
    /// to an app-container file with data protection so
    /// the token survives toggles/relaunches/updates
    /// until the user explicitly rotates it.
    private static var tokenFallbackURL: URL? {
        FileManager.default.urls(
            for: .applicationSupportDirectory,
            in: .userDomainMask).first?
            .appendingPathComponent("debug-token")
    }

    private static func fallbackToken() -> String? {
        guard let url = tokenFallbackURL,
              let raw = try? String(
                contentsOf: url, encoding: .utf8)
        else { return nil }
        // Existing fallback files (pre-0.182) may still
        // be backup-included; exclude on sight.
        excludeFromBackup(url)
        let trimmed = raw.trimmingCharacters(
            in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    static func token() -> String? {
        if let stored = Keychain.get(
            DebugLogic.tokenKeychainAccount),
           !stored.isEmpty { return stored }
        return fallbackToken()
    }

    /// Disclosed in Settings: which store holds the
    /// token and at what protection level.
    static var tokenStorage: DebugLogic.TokenStorage {
        DebugLogic.tokenStorage(
            keychain: Keychain.get(
                DebugLogic.tokenKeychainAccount),
            fallback: fallbackToken())
    }

    private static func excludeFromBackup(_ url: URL) {
        var url = url
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try? url.setResourceValues(values)
    }

    /// Rotation clears the old fallback FIRST, so a
    /// failed store can never leave the old token
    /// valid in the container file.
    private static func clearTokenFallback() {
        if let url = tokenFallbackURL {
            try? FileManager.default.removeItem(at: url)
        }
    }

    static var tokenCreatedAt: Date? {
        let stamp = UserDefaults.standard.double(
            forKey: DebugLogic.tokenCreatedDefaultsKey)
        return stamp > 0
            ? Date(timeIntervalSince1970: stamp) : nil
    }

    private static func storeToken(_ value: String) {
        clearTokenFallback()
        let inKeychain = Keychain.set(
            value, for: DebugLogic.tokenKeychainAccount)
            && Keychain.get(
                DebugLogic.tokenKeychainAccount) == value
        if !inKeychain, let url = tokenFallbackURL {
            try? FileManager.default.createDirectory(
                at: url.deletingLastPathComponent(),
                withIntermediateDirectories: true)
            try? value.write(
                to: url, atomically: true,
                encoding: .utf8)
            try? FileManager.default.setAttributes(
                [.protectionKey:
                    FileProtectionType
                        .completeUntilFirstUserAuthentication],
                ofItemAtPath: url.path)
            excludeFromBackup(url)
            AppLog.log("debug",
                "keychain unavailable, token kept "
                + "in app container")
        }
        UserDefaults.standard.set(
            Date().timeIntervalSince1970,
            forKey: DebugLogic.tokenCreatedDefaultsKey)
    }

    /// Never refreshes an existing token.
    @discardableResult
    static func ensureToken() -> String? {
        if DebugLogic.tokenDecision(existing: token())
            == .keepExisting {
            return token()
        }
        return rotateToken()
    }

    @discardableResult
    static func rotateToken() -> String? {
        guard let fresh = DebugLogic.rotatedToken(
            current: token(), generate: generateToken) else {
            return nil
        }
        storeToken(fresh)
        // Rotation disconnects old connections: live
        // sockets (possibly authenticated with the old
        // token) are cancelled and in-flight work is
        // invalidated via the generation bump. The
        // listener itself stays up for the new token.
        shared.disconnectForTokenRotation()
        AppLog.log("debug", "token rotated, "
            + "old connections disconnected")
        return fresh
    }

    private static func generateToken() -> String? {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault,
                                 bytes.count, &bytes)
                == errSecSuccess else { return nil }
        return Data(bytes).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    // MARK: - lifecycle

    /// Launch always lands OFF: clear any persisted "on"
    /// from a previous session and never auto-listen.
    /// The user re-enables explicitly per session.
    func resetToOffOnLaunch() {
        UserDefaults.standard.set(
            false, forKey: DebugLogic.enabledDefaultsKey)
        stop()
    }

    func setEnabled(_ on: Bool) {
        UserDefaults.standard.set(
            on, forKey: DebugLogic.enabledDefaultsKey)
        if on {
            Self.ensureToken()
            start()
        } else {
            stop()
        }
        AppLog.log("debug", "server \(on ? "on" : "off")")
    }

    private func start() {
        lock.lock()
        guard listener == nil else { lock.unlock(); return }
        lock.unlock()
        let wanted = Self.configuredPort
        guard let port = NWEndpoint.Port(
            rawValue: wanted),
              let listener = try? NWListener(
                using: .tcp, on: port) else {
            lock.lock()
            lastError = "端口 \(wanted) 监听创建失败"
            lock.unlock()
            AppLog.log("debug", "listener create failed")
            return
        }
        listener.newConnectionHandler = { [weak self] conn in
            self?.handle(conn)
        }
        listener.stateUpdateHandler = {
            [weak self] state in
            switch state {
            case .ready:
                self?.lock.lock()
                self?.boundPort = wanted
                self?.lastError = nil
                self?.lock.unlock()
                AppLog.log("debug",
                           "listening port=\(wanted)")
            case .failed(let error):
                // Port conflict lands here: surface it,
                // clear the dead listener so Settings
                // shows 启动失败/冲突 instead of a
                // silent connection-refused.
                self?.lock.lock()
                if self?.listener === listener {
                    self?.listener = nil
                    self?.boundPort = nil
                }
                self?.lastError =
                    "端口 \(wanted) 启动失败（可能冲突）：\(error)"
                self?.lock.unlock()
                AppLog.log("debug",
                           "listener failed \(error)")
            default:
                break
            }
        }
        lock.lock()
        self.listener = listener
        startedAt = Date()
        generation += 1
        lock.unlock()
        listener.start(queue: queue)
        observeKeyboard()
    }

    /// Close means close: cancel the listener, disconnect
    /// every live connection, and invalidate in-flight
    /// requests via the generation bump. After this the
    /// port is unreachable until toggled on again.
    private func stop() {
        lock.lock()
        let current = listener
        listener = nil
        boundPort = nil
        startedAt = nil
        generation += 1
        let live = Array(connections.values)
        connections = [:]
        lock.unlock()
        current?.cancel()
        for conn in live { conn.cancel() }
        for observer in observers {
            NotificationCenter.default.removeObserver(observer)
        }
        observers = []
    }

    /// Cancel every live connection and invalidate
    /// in-flight requests without stopping the listener
    /// (token rotation). New connections capture the new
    /// generation and must present the new token.
    private func disconnectForTokenRotation() {
        lock.lock()
        generation += 1
        let live = Array(connections.values)
        connections = [:]
        lock.unlock()
        for conn in live { conn.cancel() }
    }

    private func observeKeyboard() {
        guard observers.isEmpty else { return }
        let center = NotificationCenter.default
        observers.append(center.addObserver(
            forName: UIResponder.keyboardWillShowNotification,
            object: nil, queue: .main) { [weak self] note in
            let frame = note.userInfo?[
                UIResponder.keyboardFrameEndUserInfoKey]
                as? CGRect
            self?.lock.lock()
            self?.keyboardFrame = frame
            self?.keyboardVisible = true
            self?.lock.unlock()
        })
        observers.append(center.addObserver(
            forName: UIResponder.keyboardWillHideNotification,
            object: nil, queue: .main) { [weak self] _ in
            self?.lock.lock()
            self?.keyboardVisible = false
            self?.lock.unlock()
        })
    }

    // MARK: - HTTP (one request per connection, GET only)

    private func handle(_ conn: NWConnection) {
        let remote = Self.remoteAddress(conn.endpoint)
        lock.lock()
        let gen = generation
        let listening = listener != nil
        // Connection cap: an allowed caller over the cap
        // gets an explicit 429 rate_limited (peer
        // ruling, never a silent close) so the MCP
        // client can type it and back off; disallowed
        // sources still fail closed with no reply.
        let admitted = listening
            && DebugLogic.admitConnection(
                current: connections.count)
        if admitted {
            connections[ObjectIdentifier(conn)] = conn
        } else if listening {
            rejected += 1
            if DebugLogic.excessConnectionStatus(
                remoteAddress: remote) == 429 {
                rateLimited += 1
            }
        }
        lock.unlock()
        guard admitted else {
            if listening,
               DebugLogic.excessConnectionStatus(
                   remoteAddress: remote) == 429 {
                conn.start(queue: queue)
                send(conn, status: 429,
                     body: Self.json([
                        "error": "rate_limited",
                        "retry_after_s": 1]),
                     contentType: "application/json",
                     extraHeaders: ["Retry-After": "1"])
            } else {
                conn.cancel()
            }
            return
        }
        conn.stateUpdateHandler = { [weak self] state in
            switch state {
            case .cancelled, .failed:
                self?.forget(conn)
            default:
                break
            }
        }
        conn.start(queue: queue)
        conn.receive(minimumIncompleteLength: 1,
                     maximumLength: 16 * 1024) {
            [weak self] data, _, _, _ in
            guard let self else { conn.cancel(); return }
            guard let data, !data.isEmpty,
                  let text = String(data: data,
                                    encoding: .utf8) else {
                conn.cancel()
                return
            }
            self.respond(conn, request: text, remote: remote,
                         generation: gen)
        }
    }

    static func remoteAddress(_ endpoint: NWEndpoint) -> String? {
        guard case .hostPort(let host, _) = endpoint else {
            return nil
        }
        switch host {
        case .ipv4(let addr): return "\(addr)"
        case .ipv6(let addr): return "\(addr)"
        case .name(let name, _): return name
        @unknown default: return nil
        }
    }

    private func forget(_ conn: NWConnection) {
        lock.lock()
        connections.removeValue(forKey: ObjectIdentifier(conn))
        lock.unlock()
    }

    private func isCurrent(_ gen: Int) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return gen == generation && listener != nil
    }

    private func respond(_ conn: NWConnection,
                         request: String, remote: String?,
                         generation gen: Int) {
        guard isCurrent(gen) else { conn.cancel(); return }
        let lines = request.components(separatedBy: "\r\n")
        let first = lines.first ?? ""
        let parts = first.split(separator: " ")
        let method = parts.count > 0 ? String(parts[0]) : ""
        let target = parts.count > 1 ? String(parts[1]) : ""
        var headers: [String: String] = [:]
        for line in lines.dropFirst() {
            guard let colon = line.firstIndex(of: ":") else {
                continue
            }
            let key = line[..<colon].lowercased()
                .trimmingCharacters(in: .whitespaces)
            let value = line[line.index(after: colon)...]
                .trimmingCharacters(in: .whitespaces)
            headers[key] = value
        }
        let pathQuery = target.split(separator: "?",
                                     maxSplits: 1)
        let path = pathQuery.first.map(String.init) ?? ""
        let query = pathQuery.count > 1
            ? String(pathQuery[1]) : nil

        let decision = DebugLogic.authorize(
            enabled: Self.enabledFlag && isListening,
            method: method, path: path,
            remoteAddress: remote,
            authorization: headers["authorization"],
            token: Self.token())
        // Rate limit allowed callers (including failed
        // auth, bounding token guessing). Disabled /
        // disallowed callers get their plain rejection
        // first and learn nothing about the limiter.
        if decision != .disabled
            && decision != .forbiddenSource {
            let route: String?
            if case .allow(let r) = decision {
                route = r
            } else { route = nil }
            if let retry = checkRate(remote: remote,
                                     route: route) {
                count(served: false)
                lock.lock(); rateLimited += 1; lock.unlock()
                send(conn, status: 429,
                     body: Self.json([
                        "error": "rate_limited",
                        "retry_after_s": retry]),
                     contentType: "application/json",
                     extraHeaders: [
                        "Retry-After": String(retry)])
                return
            }
        }
        switch decision {
        case .allow(let route):
            count(served: true)
            serve(route, query: query, conn: conn,
                  generation: gen)
        case .disabled, .forbiddenSource, .unauthorized,
             .methodNotAllowed, .notFound:
            count(served: false)
            let status: Int
            let error: String
            switch decision {
            case .disabled: status = 503; error = "disabled"
            case .forbiddenSource:
                status = 403; error = "forbidden_source"
            case .unauthorized:
                status = 401; error = "unauthorized"
            case .methodNotAllowed:
                status = 405; error = "method_not_allowed"
            default: status = 404; error = "not_found"
            }
            send(conn, status: status,
                 body: Self.json(["error": error]),
                 contentType: "application/json")
        }
    }

    private func checkRate(remote: String?,
                           route: String?) -> Int? {
        let key = remote ?? "unknown"
        let now = Date().timeIntervalSince1970
        lock.lock(); defer { lock.unlock() }
        // Bound the table itself: stale windows dropped
        // when it grows past a small multiple of the
        // connection cap.
        if rateWindows.count > 64 {
            rateWindows = rateWindows.filter {
                now - $0.value.windowStart
                    < DebugLogic.rateWindowSeconds
            }
        }
        var window = rateWindows[key]
            ?? DebugLogic.RateWindow()
        let retry = window.check(route: route, now: now)
        rateWindows[key] = window
        return retry
    }

    private func count(served ok: Bool) {
        lock.lock()
        if ok { served += 1 } else { rejected += 1 }
        lock.unlock()
    }

    private func serve(_ route: String, query: String?,
                       conn: NWConnection, generation gen: Int) {
        let tail = DebugLogic.tailParameter(query)
        // UIKit state and screenshot must read on main;
        // the connection waits (debug path, not hot).
        DispatchQueue.main.async { [weak self] in
            // Toggled off while queued: terminate, no reply.
            guard let self, self.isCurrent(gen) else {
                conn.cancel(); return
            }
            // Awake-but-background is a typed error, not a
            // hang: only /health answers (with the state),
            // everything else says app_background. Fully
            // suspended processes cannot answer at all;
            // the MCP client types that as a timeout.
            if route != "/health"
                && UIApplication.shared.applicationState
                    == .background {
                self.sendJSON(conn, [
                    "error": "app_background",
                    "application_state": "background",
                ], status: 503)
                return
            }
            switch route {
            case "/screenshot":
                if let png = Self.screenshotPNG() {
                    self.send(conn, status: 200, body: png,
                              contentType: "image/png")
                } else {
                    self.send(conn, status: 500,
                              body: Self.json(
                                ["error": "no_window"]),
                              contentType: "application/json")
                }
            case "/health":
                self.sendJSON(conn, self.healthPayload())
            case "/state":
                self.sendJSON(conn, self.statePayload())
            case "/logs":
                self.sendJSON(conn, [
                    "tail": tail,
                    "lines": Self.logTail(tail),
                    "note": "AppLog, sanitized per line; "
                        + "still sensitive, see fields",
                    "redacted_fields":
                        DebugLogic.logRedactedFields,
                    "sensitive_fields":
                        DebugLogic.logSensitiveFields,
                ])
            case "/perf":
                self.sendJSON(conn, PerfProbe.debugSnapshot())
            case "/network":
                self.sendJSON(conn, [
                    "tail": tail,
                    "requests": DebugNetworkRing.recent(tail),
                    "note": "REST decision chain only "
                        + "(method/path/status/ms/rid); "
                        + "no query, headers or body; "
                        + "WebSocket frames not recorded",
                ])
            default:
                self.sendJSON(conn, ["error": "not_found"],
                              status: 404)
            }
        }
    }

    private func sendJSON(_ conn: NWConnection,
                          _ payload: [String: Any],
                          status: Int = 200) {
        send(conn, status: status, body: Self.json(payload),
             contentType: "application/json")
    }

    private func send(_ conn: NWConnection, status: Int,
                      body: Data, contentType: String,
                      extraHeaders: [String: String] = [:]) {
        let reason: String
        switch status {
        case 200: reason = "OK"
        case 401: reason = "Unauthorized"
        case 403: reason = "Forbidden"
        case 404: reason = "Not Found"
        case 405: reason = "Method Not Allowed"
        case 429: reason = "Too Many Requests"
        case 503: reason = "Service Unavailable"
        default: reason = "Error"
        }
        let head = "HTTP/1.1 \(status) \(reason)\r\n"
            + "Content-Type: \(contentType)\r\n"
            + "Content-Length: \(body.count)\r\n"
            + "Cache-Control: no-store\r\n"
            + extraHeaders.sorted { $0.key < $1.key }
                .map { "\($0.key): \($0.value)\r\n" }
                .joined()
            + "Connection: close\r\n\r\n"
        var data = Data(head.utf8)
        data.append(body)
        conn.send(content: data,
                  completion: .contentProcessed { [weak self] _ in
                      self?.forget(conn)
                      conn.cancel()
                  })
    }

    static func json(_ payload: [String: Any]) -> Data {
        (try? JSONSerialization.data(
            withJSONObject: payload,
            options: [.sortedKeys])) ?? Data("{}".utf8)
    }

    // MARK: - payloads (main thread)

    private func healthPayload() -> [String: Any] {
        lock.lock()
        let uptime = startedAt.map {
            Int(Date().timeIntervalSince($0))
        } ?? 0
        let counts = (served, rejected, rateLimited,
                      connections.count)
        lock.unlock()
        return [
            "ok": true,
            "app_version": Self.appVersion,
            "port": Int(Self.configuredPort),
            "uptime_s": uptime,
            "served": counts.0,
            "rejected": counts.1,
            "rate_limited": counts.2,
            "connections": counts.3,
            "max_connections": DebugLogic.maxConnections,
            "rate_limit": [
                "window_s": Int(
                    DebugLogic.rateWindowSeconds),
                "max_requests":
                    DebugLogic.maxRequestsPerWindow,
                "max_screenshots":
                    DebugLogic.maxScreenshotsPerWindow,
            ],
            "application_state": Self.stateName(
                UIApplication.shared.applicationState),
            "routes": DebugLogic.routes.sorted(),
        ]
    }

    private func statePayload() -> [String: Any] {
        lock.lock()
        let kbVisible = keyboardVisible
        let kbFrame = keyboardFrame
        lock.unlock()
        let app = UIApplication.shared
        let scenes = app.connectedScenes.compactMap {
            $0 as? UIWindowScene
        }
        let window = scenes.flatMap { $0.windows }
            .first { $0.isKeyWindow }
            ?? scenes.first?.windows.first
        var cover: [String] = []
        var presented = window?.rootViewController
        while let next = presented?.presentedViewController {
            cover.append(String(describing: type(of: next)))
            presented = next
        }
        let responder = window.flatMap {
            Self.firstResponder(in: $0)
        }
        return [
            "app_version": Self.appVersion,
            "build": Bundle.main.infoDictionary?[
                "CFBundleVersion"] as? String ?? "?",
            "device": UIDevice.current.model,
            "ios": UIDevice.current.systemVersion,
            "application_state": Self.stateName(
                app.applicationState),
            "scenes": scenes.map {
                Self.activationName($0.activationState)
            },
            "window": window.map {
                ["w": Int($0.bounds.width),
                 "h": Int($0.bounds.height),
                 "scale": Double($0.screen.scale)]
                    as [String: Any]
            } ?? [String: Any](),
            "surface": DebugState.snapshot(),
            "cover_presented": cover,
            "keyboard": [
                "visible": kbVisible,
                "height": kbFrame.map {
                    Int($0.height)
                } ?? 0,
            ],
            "first_responder": responder.map {
                String(describing: type(of: $0))
            } ?? NSNull(),
            "perf_enabled": PerfProbe.enabled,
            "memory_mb": Self.memoryMB(),
            "network_recent": DebugNetworkRing.recent(10),
            "screenshot_note": "GET /screenshot returns the "
                + "key window as PNG; it contains user "
                + "content and is gated by LAN/tailnet+token",
        ]
    }

    static var appVersion: String {
        Bundle.main.infoDictionary?[
            "CFBundleShortVersionString"] as? String ?? "?"
    }

    private static func stateName(
        _ state: UIApplication.State) -> String {
        switch state {
        case .active: return "active"
        case .inactive: return "inactive"
        case .background: return "background"
        @unknown default: return "unknown"
        }
    }

    private static func activationName(
        _ state: UIScene.ActivationState) -> String {
        switch state {
        case .foregroundActive: return "foregroundActive"
        case .foregroundInactive: return "foregroundInactive"
        case .background: return "background"
        case .unattached: return "unattached"
        @unknown default: return "unknown"
        }
    }

    private static func firstResponder(
        in view: UIView) -> UIView? {
        if view.isFirstResponder { return view }
        for sub in view.subviews {
            if let found = firstResponder(in: sub) {
                return found
            }
        }
        return nil
    }

    private static func screenshotPNG() -> Data? {
        let scenes = UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
        guard let window = scenes.flatMap({ $0.windows })
            .first(where: { $0.isKeyWindow })
            ?? scenes.first?.windows.first else { return nil }
        let renderer = UIGraphicsImageRenderer(
            bounds: window.bounds)
        let image = renderer.image { _ in
            window.drawHierarchy(
                in: window.bounds,
                afterScreenUpdates: false)
        }
        return image.pngData()
    }

    private static func logTail(_ tail: Int) -> [String] {
        AppLog.flush()
        let lines = AppLog.readAll()
            .split(separator: "\n")
            .map { AppLog.sanitize(String($0)) }
        return Array(lines.suffix(tail))
    }

    private static func memoryMB() -> [String: Int] {
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(
            MemoryLayout<task_vm_info_data_t>.size
                / MemoryLayout<integer_t>.size)
        let result = withUnsafeMutablePointer(to: &info) {
            pointer in
            pointer.withMemoryRebound(
                to: integer_t.self,
                capacity: Int(count)) {
                task_info(mach_task_self_,
                          task_flavor_t(TASK_VM_INFO),
                          $0, &count)
            }
        }
        guard result == KERN_SUCCESS else {
            return ["footprint": 0, "resident": 0]
        }
        return [
            "footprint": Int(info.phys_footprint / 1_048_576),
            "resident": Int(info.resident_size / 1_048_576),
        ]
    }
}

/// Last-known shell surface, updated from RootView
/// onChange hooks (change-only, never per frame). Values
/// are ids/labels only — no message text.
enum DebugState {
    private static let lock = NSLock()
    private static var values: [String: String] = [:]

    static func update(_ key: String, _ value: String?) {
        lock.lock()
        if let value { values[key] = value }
        else { values.removeValue(forKey: key) }
        lock.unlock()
    }

    static func snapshot() -> [String: String] {
        lock.lock(); defer { lock.unlock() }
        return values
    }
}

/// REST decision-chain ring (method/path/status/ms/rid),
/// fed by APIClient.loggedData — the same facts AppLog
/// writes for mutations/failures/slow GETs, kept for all
/// requests so /network can answer after the fact.
/// Capped at 64; one lock+append per network request.
enum DebugNetworkRing {
    private static let lock = NSLock()
    private static var entries: [[String: Any]] = []
    private static let cap = 64

    static func record(method: String, path: String,
                       status: Int, ms: Int, rid: String,
                       error: String? = nil) {
        var entry: [String: Any] = [
            "ts": SharedFormat.isoPlain.string(from: Date()),
            "method": method, "path": path,
            "status": status, "ms": ms, "rid": rid,
        ]
        if let error { entry["error"] = error }
        lock.lock()
        entries.append(entry)
        if entries.count > cap {
            entries.removeFirst(entries.count - cap)
        }
        lock.unlock()
    }

    static func recent(_ tail: Int) -> [[String: Any]] {
        lock.lock(); defer { lock.unlock() }
        return Array(entries.suffix(tail))
    }
}
