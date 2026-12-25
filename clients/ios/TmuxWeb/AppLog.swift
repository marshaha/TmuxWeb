import Foundation
import UIKit

/// On-device diagnostic log for blank-screen / scroll /
/// keyboard issues. Decision-chain only: counts, geometry,
/// state transitions, error codes — never message bodies,
/// never tokens. Sanitized again on write and on upload.
/// Settings → 日志反馈 can share or upload it in one tap.
enum AppLog {
    private static let queue = DispatchQueue(label: "tmuxweb.applog")
    private static let maxBytes = 512 * 1024

    static var fileURL: URL {
        let dir = FileManager.default.urls(
            for: .documentDirectory, in: .userDomainMask)[0]
        return dir.appendingPathComponent("app-log.txt")
    }

    static func log(_ category: String, _ message: String) {
        let stamp = SharedFormat.isoPlain.string(from: Date())
        let line = "\(stamp) [\(category)] \(sanitize(message))\n"
        queue.async {
            let url = fileURL
            if let handle = try? FileHandle(forWritingTo: url) {
                handle.seekToEndOfFile()
                handle.write(Data(line.utf8))
                try? handle.close()
            } else {
                try? Data(line.utf8).write(to: url)
            }
            trimIfNeeded()
        }
    }

    private static func trimIfNeeded() {
        let url = fileURL
        guard let data = try? Data(contentsOf: url),
              data.count > maxBytes else { return }
        // Keep the newest half, aligned to a line boundary.
        var tail = data.suffix(maxBytes / 2)
        if let nl = tail.firstIndex(of: 0x0A) {
            tail = tail[tail.index(after: nl)...]
        }
        try? Data(tail).write(to: url)
    }

    /// Strip anything credential-shaped before it can reach
    /// disk or the server.
    static func sanitize(_ text: String) -> String {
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

    /// Barrier: all queued writes land on disk before an
    /// upload reads the file (events must not be lost to
    /// the async queue when the user uploads right after
    /// reproducing).
    static func flush() {
        queue.sync {}
    }

    static func readAll() -> String {
        queue.sync {
            (try? String(contentsOf: fileURL, encoding: .utf8)) ?? ""
        }
    }

    static func clear() {
        queue.async { try? FileManager.default.removeItem(at: fileURL) }
    }

    /// Header + log, ready to share/upload. Device/model/OS
    /// and app version only — no account or message content.
    static func report() -> String {
        let version = Bundle.main.infoDictionary?[
            "CFBundleShortVersionString"] as? String ?? "?"
        let build = Bundle.main.infoDictionary?[
            "CFBundleVersion"] as? String ?? "?"
        let device = UIDevice.current
        let header = """
        TmuxWeb iOS diagnostic log
        app: \(version) (\(build))
        device: \(device.model) iOS \(device.systemVersion)
        exported: \(SharedFormat.isoPlain.string(from: Date()))
        note: counts/geometry/state only; no tokens, no message text
        ---
        """
        // Sanitize per line and keep the newest tail:
        // sanitize() caps at 600 chars, so applying it to
        // the whole log truncated uploads to the oldest
        // 600 chars and destroyed the decision chain
        // (20261225-211220-c8b95a arrived as 799 bytes of
        // stale scroll lines).
        flush()
        let lines = readAll().split(separator: "\n")
            .map { sanitize(String($0)) }
        var tail: [String] = []
        var bytes = 0
        for line in lines.reversed() {
            bytes += line.utf8.count + 1
            if bytes > 256 * 1024 { break }
            tail.append(line)
        }
        return header + "\n" + tail.reversed()
            .joined(separator: "\n")
    }
}
