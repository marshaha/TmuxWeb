import Foundation

/// Tail-first pane switching, 0.231.2 windowed contract
/// (#413): entry and live polls read only the latest page
/// (40, `windowed=1`); earlier history is explicit and
/// cursor-paged (`before` + `cached_session`), at most 40
/// rows per page and 500 rows expanded in total. No
/// automatic widening, no legacy limit-doubling.
enum TailSwitchLogic {
    /// Live page size; also the offline-tail size
    /// (OfflineCache aliases this).
    static let initialLimit = 40
    static let pageLimit = 40
    static let maxLimit = 500

    /// Rows to request for the next earlier page, or nil
    /// when the expanded cap is already reached.
    static func earlierPageLimit(loadedCount: Int) -> Int? {
        let remaining = maxLimit - loadedCount
        guard remaining > 0 else { return nil }
        return min(pageLimit, remaining)
    }

    /// A truncated cache seed has earlier rows even when the
    /// server page that produced it said has_more=false.
    static func seedHasMore(serverHasMore: Bool, total: Int,
                            kept: Int) -> Bool {
        serverHasMore || total > kept
    }

    /// Prefix rows to retain when a fresh live tail lands
    /// over previously paged history (Web acceptTail):
    /// only when the session is unchanged, a cursor is
    /// held, the tail still reports has_more, and the
    /// tail's first row overlaps the loaded rows without
    /// bridging a gap or exceeding the cap. Returns 0
    /// when the tail must replace the list wholesale.
    static func retainedPrefixCount(priorIds: [String],
                                    tailIds: [String],
                                    sameSession: Bool,
                                    hasCursor: Bool,
                                    tailHasMore: Bool) -> Int {
        guard sameSession, hasCursor, tailHasMore,
              let first = tailIds.first,
              let idx = priorIds.firstIndex(of: first),
              idx > 0,
              idx + tailIds.count <= maxLimit else { return 0 }
        return idx
    }

    /// Validate and merge an earlier page in front of the
    /// loaded rows: page must be non-empty, within the
    /// requested limit, and add at least one new row;
    /// already-known rows are dropped, never duplicated.
    /// Returns nil for a stale/ambiguous page (caller
    /// keeps the current list and cursor untouched).
    static func mergedEarlierIds(currentIds: [String],
                                 olderIds: [String],
                                 requestedLimit: Int) -> [String]? {
        guard !olderIds.isEmpty,
              olderIds.count <= requestedLimit else { return nil }
        let known = Set(currentIds)
        var seen = Set<String>()
        let fresh = olderIds.filter {
            !known.contains($0) && seen.insert($0).inserted
        }
        guard !fresh.isEmpty else { return nil }
        let merged = fresh + currentIds
        guard merged.count <= maxLimit else { return nil }
        return merged
    }
}
