import Foundation

/// Pure workspace-tab ordering and sync (0.225.0, #413):
/// the strip below the toolbar and the sidebar chips row
/// render one shared list, oldest -> newest with the most
/// recently activated tab rightmost, capped at 10. No
/// SwiftUI/UIKit imports -- views own rendering and
/// persistence; this owns the order transitions and the
/// one serialized sync owner. Cases:
/// clients/ios/Tests/main.swift.
///
/// Only a user activation (strip tap, sidebar row/chip tap)
/// calls visit(); load, sync responses, redraws, rotations
/// and onAppear reorder through ordered()/replaying() and
/// never bump recency on their own.
enum WorkspaceTabsLogic {
    static let cap = 10

    /// A local change not yet confirmed by a sync response.
    /// Replayed over the server order when a response lands
    /// so a visit/remove made while a PATCH was in flight
    /// is never overwritten by that response.
    enum PendingChange: Equatable, Sendable {
        case visit(String)
        case remove([String])
    }

    /// One user intent with its stable idempotency key,
    /// minted once where the intent is created. Duplicate
    /// observers forwarding the same intent, and retries
    /// after a failed request, reuse this key -- the server
    /// applies each key once, in the order the owner sends.
    struct Intent: Equatable, Sendable {
        let key: String
        let change: PendingChange

        static func visit(_ paneId: String) -> Intent {
            Intent(key: newKey(), change: .visit(paneId))
        }

        static func remove(_ paneIds: [String]) -> Intent {
            Intent(key: newKey(), change: .remove(paneIds))
        }

        private static func newKey() -> String {
            UUID().uuidString
                .replacingOccurrences(of: "-", with: "")
                .lowercased()
        }
    }

    /// Server payload: membership plus recency, oldest ->
    /// newest. Empty membership is valid (another device
    /// cleared every tab) and is applied as-is; it never
    /// closes the conversation open on this device, which
    /// the owner does not own.
    struct ServerState: Equatable, Sendable {
        var tabs: [String]
        var recent: [String]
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

    /// The one shared serialized sync owner (#413). Every
    /// view instance (shell strip, sidebar chips, list page)
    /// enqueues intents here instead of starting its own
    /// PATCH task: at most one request (load GET or PATCH)
    /// is in flight, batches go out in intent order, and a
    /// response acknowledges only the batch it submitted --
    /// later intents stay queued and replay over the
    /// response order. A failed request retains its batch
    /// with the same keys for retry. Generation checks
    /// cannot order server writes; serialization can:
    /// visits A then B reach the server A then B even when
    /// the first request is delayed.
    ///
    /// Publication is serialized with the transition that
    /// produced it: the recursive lock is held across the
    /// state change AND its single onPublish call, so a
    /// newer enqueue can never persist its queue/tabs
    /// before an older ack publishes its (empty-queue)
    /// snapshot over it. Publications carry a monotonic
    /// revision within this owner's generation; receivers
    /// that hop to the main thread drop any revision they
    /// have already passed. invalidate() retires the
    /// owner (profile switch/logout/credential change):
    /// late completions are rejected by generation and
    /// publish nothing, while the persisted queue keeps
    /// its keys for the next owner of that profile.
    ///
    /// First-run seed vs authoritative clear: until the
    /// first successful response the locally cached list
    /// rides as `seed` (the server uses it only when it
    /// has no state row yet, so it can never resurrect a
    /// cleared list). A first load that returns empty with
    /// a seed still pending flushes the seed once to
    /// materialize-or-confirm; after any success the seed
    /// is dropped for good and empty membership applies.
    final class SyncOwner: @unchecked Sendable {
        typealias Transport = (
            _ seed: [String], _ changes: [Intent]
        ) async throws -> ServerState
        typealias Loader = () async throws -> ServerState
        typealias Sleeper = (TimeInterval) async -> Void

        /// One atomic snapshot of everything persistence
        /// and the UI mirror need, published in transition
        /// order under the owner's lock.
        struct Publication: Equatable, Sendable {
            var tabs: [String]
            var queue: [Intent]
            var revision: Int
            var generation: String
            var seeded: Bool
        }

        /// Identity of this owner lifetime; a retired
        /// owner's queued main-thread publications are
        /// rejected against the registry's current value.
        let generation = UUID().uuidString.lowercased()

        private let lock = NSRecursiveLock()
        private let transport: Transport
        private let loader: Loader
        private let retryDelay: TimeInterval
        private let sleep: Sleeper
        private let onPublish: (Publication) -> Void

        private var currentTabs: [String]
        private var seed: [String]
        private var seeded: Bool
        private var queue: [Intent] = []
        private var seenKeys: [String] = []
        private var busy = false
        private var loadWanted = false
        private var loaded = false
        private var seedFlushWanted = false
        private var awaitingRetry = false
        private var retryGeneration = 0
        private var revision = 0
        private var retired = false

        init(tabs: [String], seeded: Bool,
             pending: [Intent] = [],
             transport: @escaping Transport,
             loader: @escaping Loader,
             retryDelay: TimeInterval = 15,
             sleep: @escaping Sleeper = { delay in
                 try? await Task.sleep(
                     nanoseconds: UInt64(delay * 1_000_000_000))
             },
             onPublish: @escaping (Publication) -> Void) {
            self.currentTabs = Array(tabs.suffix(cap))
            self.seeded = seeded
            self.seed = seeded ? [] : Array(tabs.suffix(cap))
            // Restored unconfirmed intents keep their keys;
            // the cached list already reflects them locally.
            self.queue = pending
            self.seenKeys = pending.map { $0.key }
            self.transport = transport
            self.loader = loader
            self.retryDelay = retryDelay
            self.sleep = sleep
            self.onPublish = onPublish
        }

        var tabs: [String] {
            lock.lock(); defer { lock.unlock() }
            return currentTabs
        }

        var pendingCount: Int {
            lock.lock(); defer { lock.unlock() }
            return queue.count
        }

        var isSeeded: Bool {
            lock.lock(); defer { lock.unlock() }
            return seeded
        }

        var isRetired: Bool {
            lock.lock(); defer { lock.unlock() }
            return retired
        }

        /// Retire this owner: in-flight completions and
        /// scheduled retries become no-ops, and no new
        /// intent/load is accepted. The queue is left
        /// exactly as persisted for the next owner.
        func invalidate() {
            lock.lock()
            retired = true
            busy = false
            awaitingRetry = false
            retryGeneration += 1
            lock.unlock()
        }

        /// Publish the current snapshot. Caller holds the
        /// lock; the callback runs under it (recursive, so
        /// reading owner state inside is safe) and must
        /// stay cheap: persist + mirror, never network.
        private func publishLocked() {
            revision += 1
            onPublish(Publication(tabs: currentTabs,
                                  queue: queue,
                                  revision: revision,
                                  generation: generation,
                                  seeded: seeded))
        }

        /// Enqueue one user intent. The same intent forwarded
        /// by duplicate observers is applied and sent once.
        /// Local order updates and publishes at once; the
        /// request follows in queue order behind any
        /// in-flight batch.
        func enqueue(_ intent: Intent) {
            lock.lock()
            if retired || seenKeys.contains(intent.key) {
                lock.unlock()
                return
            }
            seenKeys.append(intent.key)
            if seenKeys.count > 256 {
                seenKeys.removeFirst(seenKeys.count - 256)
            }
            queue.append(intent)
            currentTabs = replaying(currentTabs,
                                    pending: [intent.change])
            publishLocked()
            lock.unlock()
            // A fresh user action also retries a failed batch
            // ahead of it, with its original keys.
            advance(force: true)
        }

        /// One authoritative load per owner lifetime (retry
        /// after failure included); never polled. Serialized
        /// with PATCHes so a delayed GET cannot overwrite a
        /// newer acknowledged order.
        func loadIfNeeded() {
            lock.lock()
            if retired {
                lock.unlock()
                return
            }
            if !loaded { loadWanted = true }
            lock.unlock()
            advance(force: false)
        }

        func retryNow() {
            lock.lock()
            if retired {
                lock.unlock()
                return
            }
            awaitingRetry = false
            retryGeneration += 1
            lock.unlock()
            advance(force: true)
        }

        private func advance(force: Bool) {
            lock.lock()
            if retired || busy || (awaitingRetry && !force) {
                lock.unlock()
                return
            }
            if !queue.isEmpty || seedFlushWanted {
                busy = true
                awaitingRetry = false
                retryGeneration += 1
                let batch = Array(queue.prefix(32))
                let seedToSend = seeded ? [] : seed
                lock.unlock()
                Task { [self] in
                    do {
                        let response = try await transport(
                            seedToSend, batch)
                        patchSucceeded(batch: batch,
                                       response: response)
                    } catch {
                        operationFailed()
                    }
                }
            } else if loadWanted && !loaded {
                busy = true
                awaitingRetry = false
                retryGeneration += 1
                lock.unlock()
                Task { [self] in
                    do {
                        let response = try await loader()
                        loadSucceeded(response: response)
                    } catch {
                        operationFailed()
                    }
                }
            } else {
                lock.unlock()
            }
        }

        private func patchSucceeded(batch: [Intent],
                                    response: ServerState) {
            lock.lock()
            // Retired while in flight (profile switch,
            // logout, credential change): reject the late
            // completion whole -- no ack, no publication,
            // persisted queue keeps the batch's keys.
            if retired {
                lock.unlock()
                return
            }
            // Acknowledge only the submitted batch; intents
            // queued behind it replay over the response.
            queue.removeFirst(min(batch.count, queue.count))
            seedFlushWanted = false
            seeded = true
            seed = []
            loaded = true
            loadWanted = false
            busy = false
            currentTabs = replaying(
                ordered(members: response.tabs,
                        recent: response.recent),
                pending: queue.map { $0.change })
            publishLocked()
            lock.unlock()
            advance(force: false)
        }

        private func loadSucceeded(response: ServerState) {
            lock.lock()
            if retired {
                lock.unlock()
                return
            }
            busy = false
            if response.tabs.isEmpty && !seeded && !seed.isEmpty
                && queue.isEmpty {
                // Empty could be no server row yet (seed must
                // materialize) or an authoritative clear
                // (seed must not resurrect). The seed PATCH
                // distinguishes server-side: seed is used
                // only when no row exists.
                seedFlushWanted = true
                lock.unlock()
                advance(force: true)
                return
            }
            // Empty with a seed still pending and intents
            // queued: the seed rides their PATCH, so it is
            // neither dropped nor confirmed yet, and the
            // seed list stays visible until that response
            // materializes or clears it.
            let seedPending = !seeded && !seed.isEmpty
                && response.tabs.isEmpty
            if !seedPending {
                seeded = true
                seed = []
            }
            loaded = true
            loadWanted = false
            let base = seedPending ? seed : ordered(
                members: response.tabs, recent: response.recent)
            currentTabs = replaying(
                base, pending: queue.map { $0.change })
            publishLocked()
            lock.unlock()
            advance(force: false)
        }

        private func operationFailed() {
            // Retain the failed batch (same keys) and any
            // pending load; retry after the delay, on the
            // next user intent, or on retryNow().
            lock.lock()
            if retired {
                lock.unlock()
                return
            }
            busy = false
            awaitingRetry = true
            retryGeneration += 1
            let generation = retryGeneration
            lock.unlock()
            Task { [self] in
                await sleep(retryDelay)
                lock.lock()
                let current = !retired
                    && generation == retryGeneration
                    && awaitingRetry
                if current { awaitingRetry = false }
                lock.unlock()
                if current { advance(force: true) }
            }
        }
    }
}
