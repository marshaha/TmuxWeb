import Foundation

// Skill / slash-command suggestions for the composer.
// GET /api/panes/{id}/skills -> {provider, skills:[...], commands:[...]?}
// Entries are plain strings in current payloads; object entries with a
// name/command field are also accepted so provider drift cannot blank
// the suggestion list.

struct PaneSkills: Decodable {
    var provider: String?
    var skills: [String]
    var commands: [String]

    enum CodingKeys: String, CodingKey { case provider, skills, commands }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        provider = c.flexibleString(forKey: .provider)
        skills = Self.stringList(c, forKey: .skills)
        commands = Self.stringList(c, forKey: .commands)
    }

    private static func stringList(_ c: KeyedDecodingContainer<CodingKeys>,
                                   forKey key: CodingKeys) -> [String] {
        if let strings = try? c.decode([String].self, forKey: key) {
            return strings
        }
        struct Entry: Decodable {
            var name: String?
            var command: String?
            var skill: String?
        }
        if let entries = try? c.decode([Entry].self, forKey: key) {
            return entries.compactMap { $0.name ?? $0.command ?? $0.skill }
        }
        return []
    }

    /// Everything the composer can complete, skills first, deduped.
    var allSuggestions: [String] {
        var seen = Set<String>()
        return (skills + commands).filter { seen.insert($0).inserted }
    }
}

extension APIClient {
    func paneSkills(pane: Pane) async throws -> PaneSkills {
        try await extSend(try extRequest("/api/panes/\(pane.encodedId)/skills"))
    }

    /// Convenience for the composer: just the suggestion strings.
    /// Returns [] instead of throwing when the pane has no skills —
    /// suggestions are an enhancement, never a blocker.
    func skillSuggestions(pane: Pane) async -> [String] {
        (try? await paneSkills(pane: pane))?.allSuggestions ?? []
    }
}
