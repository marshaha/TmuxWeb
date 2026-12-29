import Foundation
import SwiftUI

// Pane content search — the web sidebar's 正文搜索, ported.
// POST /api/search/pane-content[?cached_only=1] takes an array of
// {pane, terms} (≤32 cached-only, ≤8 live) and answers per pane:
// a snippet hit, {next: route} when the server cache missed and
// the pane must be read over that route, or {unavailable: true}.
// Semantics mirror the shared 0.96 search syntax
// (tmuxweb/search_query.py): whitespace terms AND together,
// "double quotes" (or “ ”) match a literal phrase, `*` inside a
// term matches ordered pieces across intervening text. A pane
// whose metadata already matches every term is not a candidate;
// candidates are queried only for their missing terms (the
// server applies the same syntax to pane content); `#N` terms
// pin the pane number exactly.

struct PaneContentHit: Decodable, Identifiable {
    var pane: String
    var source: String?
    var snippet: String?
    var unavailable: Bool?
    var next: String?
    var routes: [String]?
    var id: String { pane }

    enum CodingKeys: String, CodingKey {
        case pane, source, snippet, unavailable, next, routes
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pane = c.flexibleString(forKey: .pane) ?? ""
        source = c.flexibleString(forKey: .source)
        snippet = c.flexibleString(forKey: .snippet)
        unavailable = c.flexibleBool(forKey: .unavailable)
        next = c.flexibleString(forKey: .next)
        routes = try? c.decode([String].self, forKey: .routes)
    }

    var sourceLabel: String {
        source == "screen" ? "终端" : "聊天"
    }
}

private struct PaneContentResponse: Decodable {
    var results: [PaneContentHit]?
}

struct PaneContentCandidate {
    var paneId: String
    var terms: [String]
    var hostName: String
    var number: Int
}

struct PaneContentProgress {
    var stage: String = "检查服务端缓存"
    var done: Int = 0
    var total: Int = 0
    var unread: Int = 0
    var routes: [String: Int] = [:]
    var finished: Bool = false

    var routeSummary: String {
        let labels = ["server_cache": "服务端缓存", "local": "本机",
                      "agent": "WS", "federation": "子节点",
                      "ssh": "SSH 回退", "shared": "复用读取",
                      "online": "在线"]
        return routes.sorted { $0.key < $1.key }
            .map { "\(labels[$0.key] ?? $0.key) \($0.value)" }
            .joined(separator: " · ")
    }
}

enum PaneContentSearch {
    /// search_query.tokens: quoted phrases stay one term.
    static func terms(from query: String) -> [String] {
        let lowered = query.lowercased()
        var out: [String] = []
        var current = ""
        var quote: Character?
        for ch in lowered {
            if let open = quote {
                current.append(ch)
                if ch == (open == "\"" ? "\"" : "”") {
                    out.append(current)
                    current = ""
                    quote = nil
                }
            } else if ch == "\"" || ch == "“" {
                if !current.isEmpty { out.append(current); current = "" }
                quote = ch
                current.append(ch)
            } else if ch.isWhitespace {
                if !current.isEmpty { out.append(current); current = "" }
            } else {
                current.append(ch)
            }
        }
        if !current.isEmpty { out.append(current) }
        return out.filter { !$0.isEmpty }
    }

    /// search_query.parts: quoted term = one literal piece,
    /// otherwise `*`-separated ordered pieces.
    static func parts(_ term: String) -> [String] {
        if term.count > 2,
           (term.hasPrefix("\"") && term.hasSuffix("\""))
            || (term.hasPrefix("“") && term.hasSuffix("”")) {
            return [String(term.dropFirst().dropLast())]
        }
        let pieces = term.split(separator: "*").map(String.init)
            .filter { !$0.isEmpty }
        return pieces.isEmpty ? [term] : pieces
    }

    /// search_query.positions as a predicate: AND between
    /// terms, ordered literal pieces inside one wildcard term.
    /// Simplified/traditional Han variants match both ways
    /// (Web search-query.js / tmuxweb/search_query.py): only
    /// the query expands, original text/offsets stay intact.
    static func matches(_ text: String, terms: [String]) -> Bool {
        for term in terms {
            var offset = text.startIndex
            for piece in parts(term) {
                guard let range = firstRange(
                    of: piece, in: text, from: offset) else {
                    return false
                }
                offset = range.upperBound
            }
        }
        return true
    }

    /// Convenience for picker filters (@选人 / 命令 / 交接目标):
    /// unified syntax over a single haystack string.
    static func matchesQuery(_ text: String, query: String) -> Bool {
        let terms = terms(from: query)
        return terms.isEmpty || matches(text, terms: terms)
    }

    /// First variant-aware, case-insensitive occurrence of a
    /// literal piece at or after `offset`.
    static func firstRange(of piece: String, in text: String,
                           from offset: String.Index)
        -> Range<String.Index>? {
        guard !piece.isEmpty, offset < text.endIndex else { return nil }
        guard let regex = pattern(for: piece) else {
            return text.range(of: piece,
                              options: .caseInsensitive,
                              range: offset..<text.endIndex)
        }
        let nsRange = NSRange(offset..<text.endIndex, in: text)
        guard let hit = regex.firstMatch(in: text, range: nsRange) else {
            return nil
        }
        return Range(hit.range, in: text)
    }

    /// All variant-aware occurrences, for highlight rendering
    /// (original glyphs are marked, e.g. searching 后台 marks
    /// 後臺 in the message).
    static func ranges(of piece: String, in text: String)
        -> [Range<String.Index>] {
        guard !piece.isEmpty else { return [] }
        guard let regex = pattern(for: piece) else {
            var out: [Range<String.Index>] = []
            var from = text.startIndex
            while let range = text.range(
                of: piece, options: .caseInsensitive,
                range: from..<text.endIndex) {
                out.append(range)
                from = range.upperBound
            }
            return out
        }
        return regex.matches(
            in: text, range: NSRange(text.startIndex..., in: text)
        ).compactMap { Range($0.range, in: text) }
    }

    private static var patternCache: [String: NSRegularExpression] = [:]
    private static let patternLock = NSLock()

    /// Literal regex with each Han char expanded to its
    /// simplified/traditional variant class; nil when the piece
    /// has no variant chars (plain case-insensitive search).
    private static func pattern(for piece: String)
        -> NSRegularExpression? {
        let lowered = piece.lowercased()
        guard lowered.contains(where: {
            SearchVariants.classes[$0] != nil
        }) else { return nil }
        patternLock.lock()
        defer { patternLock.unlock() }
        if let cached = patternCache[lowered] { return cached }
        var source = ""
        for char in lowered {
            if let variantClass = SearchVariants.classes[char] {
                source += variantClass
            } else {
                source += NSRegularExpression.escapedPattern(
                    for: String(char))
            }
        }
        guard let regex = try? NSRegularExpression(
            pattern: source, options: [.caseInsensitive]) else {
            return nil
        }
        if patternCache.count >= 64 { patternCache.removeAll() }
        patternCache[lowered] = regex
        return regex
    }

    /// Pieces to highlight for a query (phrase/wildcard aware).
    static func highlightPieces(from query: String) -> [String] {
        terms(from: query).flatMap { parts($0) }
    }

    static func isNumberTerm(_ term: String) -> Bool {
        term.hasPrefix("#") && term.count > 1
            && term.dropFirst().allSatisfy { $0.isNumber }
    }

    static func haystack(pane: Pane, host: Host) -> String {
        var parts: [String?] = [
            pane.customName, pane.title, pane.command, pane.provider,
            pane.id, pane.path, pane.session, pane.window,
            pane.windowName, host.name, host.id,
        ]
        if let number = pane.number {
            parts.append(String(number))
            parts.append("#\(number)")
            if let prefix = pane.prefix, !prefix.isEmpty {
                parts.append("\(prefix)#\(number)")
            }
        }
        parts.append(pane.searchAliases.joined(separator: " "))
        return parts.compactMap { $0 }.joined(separator: " ").lowercased()
    }

    /// Web `paneMatchesSearch`: every term must hit metadata,
    /// `#N` terms match the number exactly.
    static func metadataMatches(pane: Pane, host: Host, terms: [String]) -> Bool {
        let hay = haystack(pane: pane, host: host)
        return terms.allSatisfy { term in
            isNumberTerm(term)
                ? pane.number.map { term == "#\($0)" } ?? false
                : matches(hay, terms: [term])
        }
    }

    /// Web `searchCandidates`: panes missing at least one term in
    /// metadata, queried for just the missing terms, newest first.
    static func candidates(hosts: [Host], terms: [String]) -> [PaneContentCandidate] {
        var out: [PaneContentCandidate] = []
        for host in hosts {
            for pane in host.panes ?? [] {
                if pane.id.hasPrefix("dsh:") { continue }
                let numberPinned = terms.contains { term in
                    isNumberTerm(term)
                        && term != "#\(pane.number.map(String.init) ?? "")"
                }
                if numberPinned { continue }
                let hay = haystack(pane: pane, host: host)
                let missing = terms.filter { !matches(hay, terms: [$0]) }
                if missing.isEmpty { continue }
                out.append(PaneContentCandidate(
                    paneId: pane.id, terms: missing,
                    hostName: host.displayName, number: pane.number ?? 0))
            }
        }
        return out.sorted { $0.number > $1.number }
    }
}

extension APIClient {
    func searchPaneContent(batch: [PaneContentCandidate],
                           cachedOnly: Bool) async throws -> [PaneContentHit] {
        guard var comps = URLComponents(url: config.baseURL,
                                        resolvingAgainstBaseURL: false) else {
            throw APIError.badURL
        }
        comps.path = "/api/search/pane-content"
        if cachedOnly {
            comps.queryItems = [URLQueryItem(name: "cached_only", value: "1")]
        }
        guard let url = comps.url else { throw APIError.badURL }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        if config.usesToken {
            req.setValue("Bearer \(config.credential)",
                         forHTTPHeaderField: "Authorization")
        }
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let body: [[String: Any]] = batch.map {
            ["pane": $0.paneId, "terms": $0.terms]
        }
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let response: PaneContentResponse = try await twSend(req)
        return response.results ?? []
    }

    /// Full web pipeline: server-cache sweep (32/batch), then the
    /// misses grouped by route (local/agent/federation/online/ssh,
    /// 8/batch). Progress and hits stream through `onUpdate`;
    /// cancelling the task aborts between batches.
    func runPaneContentSearch(
        candidates: [PaneContentCandidate],
        onUpdate: @MainActor (PaneContentProgress, [String: PaneContentHit]) -> Void
    ) async {
        var progress = PaneContentProgress(total: candidates.count)
        var hits: [String: PaneContentHit] = [:]
        func emit() async {
            let snapshot = progress
            let current = hits
            await onUpdate(snapshot, current)
        }
        func apply(_ hit: PaneContentHit) {
            if let snippet = hit.snippet, !snippet.isEmpty {
                hits[hit.pane] = hit
            } else if hit.unavailable != true {
                hits.removeValue(forKey: hit.pane)
            }
            if hit.unavailable == true { progress.unread += 1 }
            for route in hit.routes ?? [] {
                progress.routes[route, default: 0] += 1
            }
            progress.done += 1
        }

        var queues: [String: [PaneContentCandidate]] = [:]
        progress.stage = "检查服务端缓存"
        await emit()
        var index = 0
        while index < candidates.count {
            if Task.isCancelled { return }
            let batch = Array(candidates[index..<min(index + 32, candidates.count)])
            index += batch.count
            do {
                let results = try await searchPaneContent(batch: batch, cachedOnly: true)
                let byPane = Dictionary(results.map { ($0.pane, $0) },
                                        uniquingKeysWith: { first, _ in first })
                for item in batch {
                    if let hit = byPane[item.paneId], hit.next == nil {
                        apply(hit)
                    } else {
                        queues[byPane[item.paneId]?.next ?? "online", default: []]
                            .append(item)
                    }
                }
            } catch {
                if Task.isCancelled { return }
                queues["online", default: []].append(contentsOf: batch)
            }
            await emit()
        }

        let routeLabels = ["local": "本机", "agent": "WS",
                           "federation": "子节点", "online": "在线",
                           "ssh": "SSH 回退"]
        for route in ["local", "agent", "federation", "online", "ssh"] {
            let items = queues[route] ?? []
            var offset = 0
            while offset < items.count {
                if Task.isCancelled { return }
                let batch = Array(items[offset..<min(offset + 8, items.count)])
                offset += batch.count
                let hostNames = Array(Set(batch.map(\.hostName))).sorted()
                progress.stage = "正在查询 \(routeLabels[route] ?? route) · "
                    + (hostNames.first ?? "")
                    + (hostNames.count > 1 ? " 等 \(hostNames.count) 台" : "")
                await emit()
                do {
                    let results = try await searchPaneContent(batch: batch, cachedOnly: false)
                    let byPane = Dictionary(results.map { ($0.pane, $0) },
                                            uniquingKeysWith: { first, _ in first })
                    for item in batch {
                        if let hit = byPane[item.paneId] {
                            apply(hit)
                        } else {
                            progress.unread += 1
                            progress.done += 1
                        }
                    }
                } catch {
                    if Task.isCancelled { return }
                    progress.unread += batch.count
                    progress.done += batch.count
                }
                await emit()
            }
        }
        progress.stage = "搜索完成"
        progress.finished = true
        await emit()
    }
}

/// Snippet with every search term highlighted (case-insensitive).
struct HighlightedSnippet: View {
    let snippet: String
    let terms: [String]

    var body: some View {
        Text(attributed)
            .font(.caption)
            .foregroundStyle(.secondary)
            .lineLimit(3)
    }

    private var attributed: AttributedString {
        var result = AttributedString(snippet)
        for term in terms.flatMap({ PaneContentSearch.parts($0) })
        where !term.isEmpty {
            // Variant-aware ranges on the original snippet:
            // searching 后台 marks 後臺 with its own glyphs.
            for range in PaneContentSearch.ranges(of: term, in: snippet) {
                let start = result.index(
                    result.startIndex,
                    offsetByCharacters: snippet.distance(
                        from: snippet.startIndex, to: range.lowerBound))
                let end = result.index(
                    start,
                    offsetByCharacters: snippet.distance(
                        from: range.lowerBound, to: range.upperBound))
                result[start..<end].backgroundColor = .yellow.opacity(0.45)
                // Black ink: primary-on-yellow is unreadable in
                // dark mode (white on yellow).
                result[start..<end].foregroundColor = .black
            }
        }
        return result
    }
}
