import Foundation

/// One saved TmuxWeb login: a server plus the credential kind.
/// The credential itself never lives here — Keychain, keyed by
/// profile id, so two accounts on the same server (different
/// tokens/passwords) coexist. Metadata is UserDefaults JSON.
struct AccountProfile: Codable, Equatable, Identifiable {
    var id: String
    var name: String
    var url: String
    var usesToken: Bool
    var lastUsedAt: Double

    var baseURL: URL? { URL(string: url) }
    var displayName: String {
        let trimmed = name.trimmingCharacters(in: .whitespaces)
        if !trimmed.isEmpty { return trimmed }
        return baseURL?.host ?? url
    }
    var subtitle: String {
        "\(url) · \(usesToken ? "API token" : "登录密码")"
    }
}

/// Pure profile-list logic, unit-tested in Tests/main.swift.
enum AccountProfileLogic {
    /// Most-recently-used first; ties keep insertion order.
    static func sorted(_ profiles: [AccountProfile]) -> [AccountProfile] {
        profiles.enumerated()
            .sorted { a, b in
                a.element.lastUsedAt != b.element.lastUsedAt
                    ? a.element.lastUsedAt > b.element.lastUsedAt
                    : a.offset < b.offset
            }
            .map(\.element)
    }

    /// Insert or replace by id, then most-recent-first.
    static func upsert(_ profiles: [AccountProfile],
                       _ profile: AccountProfile) -> [AccountProfile] {
        sorted(profiles.filter { $0.id != profile.id } + [profile])
    }

    static func removing(_ profiles: [AccountProfile],
                         id: String) -> [AccountProfile] {
        profiles.filter { $0.id != id }
    }

    /// Same server + same credential kind + same credential is
    /// the same account: reuse its id instead of duplicating.
    /// (Credential compared by caller, never stored in profile.)
    static func match(_ profiles: [AccountProfile], url: String,
                      usesToken: Bool) -> AccountProfile? {
        profiles.first { $0.url == url && $0.usesToken == usesToken }
    }

    static func normalizedURL(_ raw: String) -> String? {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if !text.contains("://") { text = "https://" + text }
        guard let url = URL(string: text), url.host != nil,
              url.scheme == "http" || url.scheme == "https"
        else { return nil }
        var cleaned = url.absoluteString
        while cleaned.hasSuffix("/") { cleaned.removeLast() }
        return cleaned
    }
}

/// Persistence: profile metadata + active id in UserDefaults,
/// credentials in Keychain under "profile:<id>".
enum AccountProfileStore {
    private static let listKey = "accounts.profiles"
    private static let activeKey = "accounts.activeId"

    static func loadAll() -> [AccountProfile] {
        if let data = UserDefaults.standard.data(forKey: listKey),
           let list = try? JSONDecoder().decode(
               [AccountProfile].self, from: data) {
            return AccountProfileLogic.sorted(list)
        }
        // Migrate the legacy single-server config (server.url +
        // Keychain keyed by host) into the first profile.
        guard let legacy = ServerConfig.loadLegacy() else { return [] }
        let profile = AccountProfile(
            id: UUID().uuidString.lowercased(),
            name: legacy.baseURL.host ?? "",
            url: legacy.baseURL.absoluteString,
            usesToken: legacy.usesToken,
            lastUsedAt: Date().timeIntervalSince1970)
        Keychain.set(legacy.credential, for: keychainKey(profile.id))
        saveAll([profile])
        setActiveId(profile.id)
        return [profile]
    }

    static func saveAll(_ profiles: [AccountProfile]) {
        if let data = try? JSONEncoder().encode(profiles) {
            UserDefaults.standard.set(data, forKey: listKey)
        }
    }

    static func activeId() -> String? {
        UserDefaults.standard.string(forKey: activeKey)
    }

    static func setActiveId(_ id: String?) {
        if let id {
            UserDefaults.standard.set(id, forKey: activeKey)
        } else {
            UserDefaults.standard.removeObject(forKey: activeKey)
        }
    }

    static func keychainKey(_ profileId: String) -> String {
        "profile:\(profileId)"
    }

    static func credential(for profile: AccountProfile) -> String? {
        Keychain.get(keychainKey(profile.id))
    }

    static func config(for profile: AccountProfile) -> ServerConfig? {
        guard let url = profile.baseURL,
              let credential = credential(for: profile)
        else { return nil }
        return ServerConfig(baseURL: url, credential: credential,
                            usesToken: profile.usesToken,
                            profileId: profile.id,
                            profileName: profile.displayName)
    }
}
