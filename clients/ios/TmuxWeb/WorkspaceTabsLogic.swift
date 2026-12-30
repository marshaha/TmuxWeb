/// Pure workspace-tab ordering (0.225.0, #413): the strip
/// below the toolbar and the sidebar chips row render one
/// shared list, oldest -> newest with the most recently
/// activated tab rightmost, capped at 10. No SwiftUI/UIKit
/// imports -- views own state, persistence and sync; this
/// owns the order transitions. Cases:
/// clients/ios/Tests/main.swift.
///
/// Only a user activation (strip tap, sidebar row/chip tap)
/// calls visit(); load, sync responses, redraws and
/// rotations reorder through ordered()/replaying() and
/// never bump recency on their own.
enum WorkspaceTabsLogic {
    static let cap = 10

    /// A local change not yet confirmed by a sync response.
    /// Replayed over the server order when a response lands
    /// so a visit/remove made while a PATCH was in flight
    /// is never overwritten by that response.
    enum PendingChange: Equatable {
        case visit(String)
        case remove([String])
    }

    /// Server order: `members` is tab membership (the
    /// server's `tabs`), `recent` is recency oldest ->
    /// newest (the server's `recent`). Recent entries are
    /// deduped keeping their newest occurrence and filtered
    /// to members; members missing from recent keep their
    /// existing (member-list) order and are prepended as
    /// the oldest. The cap evicts from the oldest end.
    static func ordered(members: [String],
                        recent: [String]) -> [String] {
        var memberSet = Set<String>()
        var uniqueMembers: [String] = []
        for id in members where !id.isEmpty
            && memberSet.insert(id).inserted {
            uniqueMembers.append(id)
        }
        // Walk recent newest-first so the first sighting of
        // an id is its newest occurrence; reverse back to
        // oldest -> newest (recent rightmost).
        var seen = Set<String>()
        var recentOrdered: [String] = []
        for id in recent.reversed()
        where memberSet.contains(id)
            && seen.insert(id).inserted {
            recentOrdered.append(id)
        }
        recentOrdered.reverse()
        let missing = uniqueMembers.filter { !seen.contains($0) }
        return Array((missing + recentOrdered).suffix(cap))
    }

    /// User activation: move the tab to the rightmost
    /// (newest) end, adding it if new; the cap evicts the
    /// oldest. A B C visiting A is B C A.
    static func visit(_ tabs: [String],
                      _ paneId: String) -> [String] {
        guard !paneId.isEmpty else {
            return Array(tabs.suffix(cap))
        }
        var next = tabs.filter { $0 != paneId }
        next.append(paneId)
        return Array(next.suffix(cap))
    }

    static func removing(_ tabs: [String],
                         _ paneIds: [String]) -> [String] {
        let drop = Set(paneIds)
        return tabs.filter { !drop.contains($0) }
    }

    /// Replay unconfirmed local changes, in the order the
    /// user made them, over a server-ordered list.
    static func replaying(
        _ tabs: [String],
        pending: [PendingChange]
    ) -> [String] {
        var next = tabs
        for change in pending {
            switch change {
            case .visit(let paneId):
                next = visit(next, paneId)
            case .remove(let paneIds):
                next = removing(next, paneIds)
            }
        }
        return next
    }
}
