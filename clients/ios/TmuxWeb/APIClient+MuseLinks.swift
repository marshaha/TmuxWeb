import Foundation

// Muse managed links (0.221.0, plugins/muse/transport.py):
// owner-issued independent keys for virtual sessions, optionally
// bound to an external bot so its traffic routes over the link
// (WSS push online, mailbox claim / reconnect replay offline).
// The secret is returned exactly once by issue/rotate; listing
// never carries it. Admin calls need the same write marker as
// the account API (X-Tmuxweb-Muse: chat).

struct MuseLinkRow: Decodable, Identifiable, Hashable {
    var id: String
    var bot: String?
    var revision: String
    var active: Bool
    var online: Bool

    enum CodingKeys: String, CodingKey {
        case id, bot, revision, active, online
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        bot = c.flexibleString(forKey: .bot)
        revision = c.flexibleString(forKey: .revision) ?? ""
        active = c.flexibleBool(forKey: .active) ?? false
        online = c.flexibleBool(forKey: .online) ?? false
    }
}

struct MuseLinkBot: Decodable, Identifiable, Hashable {
    var name: String
    var displayName: String?
    var id: String { name }
    enum CodingKeys: String, CodingKey {
        case name
        case displayName = "display_name"
    }
    var label: String {
        if let displayName, !displayName.isEmpty {
            return "\(displayName) · \(name)"
        }
        return name
    }
}

struct MuseLinksListing: Decodable {
    var items: [MuseLinkRow]
    var bots: [MuseLinkBot]
}

struct MuseLinkChange: Decodable {
    var id: String
    var revision: String
    /// Present only on issue/rotate, shown once, never stored.
    var token: String?
}

extension APIClient {
    private var museLinkHeaders: [String: String] {
        ["X-Tmuxweb-Muse": "chat"]
    }

    func museLinks() async throws -> MuseLinksListing {
        try await extSend(extRequest(
            "/api/muse/links", headers: museLinkHeaders))
    }

    /// action: issue | rotate | revoke. Rotate/revoke carry the
    /// row revision (stale revision -> 409, refresh). `bot` binds
    /// on issue and on re-issue of a revoked link; empty = virtual
    /// sessions only. Only bots without a webhook are bindable
    /// (the listing's bots are already filtered server-side).
    func changeMuseLink(action: String, museId: String,
                        bot: String = "", revision: String = "")
        async throws -> MuseLinkChange {
        var body: [String: Any] = ["muse_id": museId]
        if !bot.isEmpty { body["bot"] = bot }
        if !revision.isEmpty { body["revision"] = revision }
        return try await extSend(extRequest(
            "/api/muse/links/\(action)", method: "POST",
            jsonBody: body, headers: museLinkHeaders))
    }
}
