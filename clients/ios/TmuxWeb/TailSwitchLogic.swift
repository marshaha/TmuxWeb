import Foundation

/// Tail-first pane switching (#413 tail-switch-20261231-01):
/// entry reads only the offline tail (40), never auto-expands.
/// Earlier history grows only on explicit user action.
enum TailSwitchLogic {
    static let initialLimit = 40  // == OfflineCache.transcriptMessageLimit
    static let maxLimit = 500
    static let steps = [40, 80, 160, 320, 500]

    /// Next explicit earlier-page limit, or nil at the cap.
    static func nextLimit(after current: Int) -> Int? {
        steps.first { $0 > current }
    }

    /// A truncated cache seed has earlier rows even when the
    /// server page that produced it said has_more=false.
    static func seedHasMore(serverHasMore: Bool, total: Int,
                            kept: Int) -> Bool {
        serverHasMore || total > kept
    }

    /// Scope identity for rejecting late responses: account/server
    /// profile + pane + known native session.
    static func scope(profile: String, pane: String,
                      session: String?) -> String {
        "\(profile)|\(pane)|\(session ?? "")"
    }
}
