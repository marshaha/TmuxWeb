import Foundation

/// Pure transcript-cache budget/identity logic (#227
/// review). OfflineCache owns the IO; every bound and
/// eviction decision lives here so it is executable in
/// the standalone Swift tests.
enum TranscriptCacheLogic {
    static let maxFiles = 64
    static let maxTotalBytes = 8 * 1024 * 1024
    static let maxEnvelopeBytes = 256 * 1024
    static let maxPayloadBytes = 128 * 1024
    static let maxAgeSeconds: Double = 7 * 24 * 3600

    /// Serialized envelope size for a payload: JSON with
    /// base64 Data. Overhead covers keys/savedAt/quotes.
    static func envelopeBytes(payloadBytes: Int) -> Int {
        let base64 = ((payloadBytes + 2) / 3) * 4
        return base64 + 64
    }

    static func envelopeFits(payloadBytes: Int) -> Bool {
        payloadBytes <= maxPayloadBytes
            && envelopeBytes(payloadBytes: payloadBytes)
                <= maxEnvelopeBytes
    }

    /// Preflight decision from file attributes alone —
    /// an oversized/expired file is deleted unread.
    static func shouldDeleteUnread(fileBytes: Int,
                                   ageSeconds: Double) -> Bool {
        fileBytes > maxEnvelopeBytes
            || ageSeconds > maxAgeSeconds
    }

    struct Entry: Equatable {
        var name: String
        var bytes: Int
        var modifiedAt: Double
    }

    /// Aggregate LRU across ALL profiles (names carry
    /// their profile scope): expired/oversize first,
    /// then oldest until count and bytes fit. The entry
    /// being written (`keeping`) is never evicted.
    static func evictionPlan(entries: [Entry],
                             now: Double,
                             keeping: String? = nil) -> [String] {
        var doomed: [String] = []
        var survivors: [Entry] = []
        for entry in entries {
            if entry.name != keeping,
               shouldDeleteUnread(
                   fileBytes: entry.bytes,
                   ageSeconds: now - entry.modifiedAt) {
                doomed.append(entry.name)
            } else {
                survivors.append(entry)
            }
        }
        // The kept entry is retained but still occupies
        // its slot/bytes; it is excluded from candidates
        // rather than stopping eviction when it happens
        // to sort oldest (equal timestamps, clock
        // rollback). Candidates evict oldest-first with
        // a name tie-break, so equal/skewed timestamps
        // still reach the hard caps deterministically.
        var total = survivors.reduce(0) { $0 + $1.bytes }
        var count = survivors.count
        let candidates = survivors
            .filter { $0.name != keeping }
            .sorted {
                $0.modifiedAt != $1.modifiedAt
                    ? $0.modifiedAt < $1.modifiedAt
                    : $0.name < $1.name
            }
        for candidate in candidates {
            guard count > maxFiles
                    || total > maxTotalBytes else { break }
            count -= 1
            total -= candidate.bytes
            doomed.append(candidate.name)
        }
        return doomed
    }

    /// Writer generations with a logout epoch (#227
    /// review): minting supersedes earlier saves for
    /// the same key; `invalidateAll` (logout / profile
    /// switch) kills every generation minted so far —
    /// including a save suspended in the writer queue
    /// or already encoding — while saves minted after
    /// it stay current. The counter never resets, so a
    /// pre-logout generation can never collide with a
    /// post-login mint for the same key.
    struct WriteGate: Equatable {
        private(set) var epoch = 0
        private var counter = 0
        private var generations: [String: Int] = [:]

        mutating func mint(key: String) -> Int {
            counter += 1
            generations[key] = counter
            return counter
        }

        mutating func invalidateAll() {
            epoch += 1
            generations.removeAll()
        }

        func isCurrent(key: String,
                       generation: Int) -> Bool {
            generations[key] == generation
        }
    }

    /// Inline binary (data:…;base64,) never enters the
    /// cache: it bloats the tail and replays stale media.
    static func containsInlineBinary(_ text: String) -> Bool {
        guard let range = text.range(of: ";base64,") else {
            return false
        }
        let head = text[..<range.lowerBound]
        return head.contains("data:")
    }

    /// Identity fingerprint fields for pane-reuse
    /// validation. A field present on both sides must
    /// match; panePid is the reuse discriminator.
    static func identityMatches(cached: [String: String],
                                current: [String: String]) -> Bool {
        for (key, value) in cached where !value.isEmpty {
            if let now = current[key], !now.isEmpty,
               now != value {
                return false
            }
        }
        return true
    }
}
