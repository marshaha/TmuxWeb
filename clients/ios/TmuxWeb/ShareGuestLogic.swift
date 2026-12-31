import Foundation

/// Pure guest-share transcript logic (#227 review):
/// the legacy guest route is distinct from the owner
/// cursor API — it accepts only `limit` (capped at 40
/// here) and `sig`, and answers `{unchanged:true,
/// permissions}` when the revision still matches.
enum ShareGuestLogic {
    static let pageLimit = 40

    /// Query for one guest transcript read. Entry has no
    /// signature; polls/refresh/post-send echo the last
    /// revision so an unchanged share costs a stub.
    static func transcriptQuery(
        signature: String?) -> [(name: String, value: String)] {
        var query = [(name: "limit", value: String(pageLimit))]
        if let signature, !signature.isEmpty {
            query.append((name: "sig", value: signature))
        }
        return query
    }

    static func transcriptPath(slug: String) -> String {
        "/share/\(slug)/api/transcript"
    }

    enum ApplyDecision: Equatable {
        /// Unchanged stub: keep rows, apply permissions.
        case preserveRows
        /// Fresh page from the same source: replace.
        case replace
        /// Source session changed under the share: clear
        /// everything, never splice two conversations.
        case clearSourceChanged
    }

    static func applyDecision(currentSession: String?,
                              responseSession: String?,
                              unchanged: Bool) -> ApplyDecision {
        // Source mismatch wins over the unchanged stub:
        // a stub naming a different session must never
        // preserve (or re-permission) the old rows.
        if let currentSession, !currentSession.isEmpty,
           let responseSession, !responseSession.isEmpty,
           currentSession != responseSession {
            return .clearSourceChanged
        }
        if unchanged { return .preserveRows }
        return .replace
    }

    /// Statuses that mean the share itself is gone or
    /// revoked (vs a transient failure): clear local
    /// state back to the entry form.
    static func isRevocation(status: Int?) -> Bool {
        guard let status else { return false }
        return [401, 403, 404, 409, 410].contains(status)
    }
}

/// Monotonic generation gate: one instance scopes a
/// share (connect/reset), a second mints per-request
/// refresh tickets so overlapping poll/manual/post-send
/// refreshes of the SAME slug cannot land out of order
/// — only the latest ticket may write rows/permissions
/// or clear state on revocation.
struct GenerationGate: Equatable {
    private(set) var current = 0
    mutating func begin() -> Int {
        current += 1
        return current
    }
    mutating func invalidate() { current += 1 }
    func isCurrent(_ generation: Int) -> Bool {
        generation == current
    }
}
