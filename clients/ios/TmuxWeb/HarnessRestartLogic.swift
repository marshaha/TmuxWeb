import Foundation

// Harness restart-resume permission choices (0.237),
// pure logic exercised standalone in Tests/main.swift.
// A permission choice belongs to one exact pane on one
// exact host: same provider on another host, a fallback
// pane, or a reused pane id with a new pid must never
// inherit it. Confirmations snapshot host + pane
// identities + access at tap time; late completions for
// a superseded host/generation write nothing.

enum HarnessRestartLogic {
    struct PaneIdentity: Equatable, Hashable {
        var id: String
        var pid: String
        var provider: String
    }

    /// One confirmed single restart, bound at tap time.
    struct Choice: Equatable {
        var host: String
        var provider: String
        var paneId: String
        var panePid: String
        var access: String
    }

    struct BatchTarget: Equatable {
        /// Local pane id (host prefix stripped, Web payload).
        var pane: String
        var provider: String
        var pid: String
    }

    /// One confirmed batch restart snapshot.
    struct Batch: Equatable {
        var host: String
        var provider: String
        var access: String
        var targets: [BatchTarget]
    }

    static func choiceKey(host: String, provider: String,
                          paneId: String,
                          panePid: String) -> String {
        [host, provider, paneId, panePid]
            .joined(separator: "\u{1f}")
    }

    /// The stored access for exactly this host/provider/
    /// pane identity, "" (default) for anything else —
    /// including an implicit fallback pane the user never
    /// chose a mode for.
    static func access(choices: [String: String],
                       host: String, provider: String,
                       pane: PaneIdentity?) -> String {
        guard let pane, pane.provider == provider
        else { return "" }
        return choices[choiceKey(host: host,
                                 provider: provider,
                                 paneId: pane.id,
                                 panePid: pane.pid)] ?? ""
    }

    /// "" omits full_access entirely; yolo/normal map to
    /// true/false. Anything else also omits.
    static func fullAccess(_ access: String) -> Bool? {
        access == "yolo" ? true
            : access == "normal" ? false : nil
    }

    /// Pane identity set changed (host switch, pane gone,
    /// pid reused): stored choices and confirmations are
    /// no longer about these panes.
    static func identitiesChanged(
        old: [PaneIdentity], new: [PaneIdentity]) -> Bool {
        Set(old) != Set(new)
    }

    /// A confirmation is still about the live pane only
    /// when host and the exact id+pid+provider all match.
    static func isCurrent(_ choice: Choice,
                          host: String,
                          panes: [PaneIdentity]) -> Bool {
        choice.host == host && panes.contains(
            PaneIdentity(id: choice.paneId,
                         pid: choice.panePid,
                         provider: choice.provider))
    }

    static func batch(host: String, provider: String,
                      access: String,
                      panes: [PaneIdentity]) -> Batch {
        Batch(host: host, provider: provider,
              access: access,
              targets: panes
                .filter { $0.provider == provider }
                .map { pane in
                    BatchTarget(
                        pane: pane.id.split(separator: "~")
                            .last.map(String.init) ?? pane.id,
                        provider: provider, pid: pane.pid)
                })
    }
}
