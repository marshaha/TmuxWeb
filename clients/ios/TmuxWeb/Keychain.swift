import Foundation
#if canImport(Security)
import Security
#endif

/// Minimal Keychain wrapper for the API token / password.
/// Credentials never go in UserDefaults.
enum Keychain {
#if canImport(Security)
    private static let service = "xyz.122990.tmuxweb"

    @discardableResult
    static func set(_ value: String, for account: String) -> Bool {
        let data = Data(value.utf8)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(query as CFDictionary)
        var add = query
        add[kSecValueData as String] = data
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        return SecItemAdd(add as CFDictionary, nil)
            == errSecSuccess
    }

    static func get(_ account: String) -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess,
              let data = item as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    static func remove(_ account: String) {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(query as CFDictionary)
    }
#else
    // Non-Apple platforms have no Security framework: this
    // in-memory stand-in exists only so the pure-logic cases in
    // clients/ios/Tests/main.swift compile and run on Linux CI.
    // It is never compiled into the iOS app.
    private static var memory: [String: String] = [:]

    @discardableResult
    static func set(_ value: String, for account: String) -> Bool {
        memory[account] = value
        return true
    }

    static func get(_ account: String) -> String? {
        memory[account]
    }

    static func remove(_ account: String) {
        memory[account] = nil
    }
#endif
}

/// One configured server. The URL is not secret (UserDefaults);
/// the credential lives in the Keychain keyed by host.
struct ServerConfig: Equatable {
    var baseURL: URL
    var credential: String
    var usesToken: Bool  // true: API token; false: login password
    /// Saved-account identity (multi-account); empty for a
    /// not-yet-saved candidate.
    var profileId: String = ""
    var profileName: String = ""

    private static let urlKey = "server.url"
    private static let kindKey = "server.usesToken"

    /// Legacy single-server config, migrated by
    /// AccountProfileStore on first multi-account launch.
    static func loadLegacy() -> ServerConfig? {
        guard let raw = UserDefaults.standard.string(forKey: urlKey),
              let url = URL(string: raw),
              let host = url.host,
              let credential = Keychain.get(host) else { return nil }
        return ServerConfig(baseURL: url, credential: credential,
                            usesToken: UserDefaults.standard.bool(forKey: kindKey))
    }

    func save() {
        UserDefaults.standard.set(baseURL.absoluteString, forKey: Self.urlKey)
        UserDefaults.standard.set(usesToken, forKey: Self.kindKey)
        if let host = baseURL.host { Keychain.set(credential, for: host) }
    }

    static func clear() {
        if let raw = UserDefaults.standard.string(forKey: urlKey),
           let host = URL(string: raw)?.host {
            Keychain.remove(host)
        }
        UserDefaults.standard.removeObject(forKey: urlKey)
        UserDefaults.standard.removeObject(forKey: kindKey)
    }
}
