import SwiftUI

@main
struct TmuxWebApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
                .onOpenURL { model.handle(url: $0) }
                // Launch quote splash: overlay only, the
                // root loads underneath in parallel.
                .overlay { SplashQuoteView() }
        }
    }
}

/// tmuxweb:// deep links:
///   tmuxweb://pane/<percent-encoded pane id>
///   tmuxweb://share/<slug>
///   tmuxweb://import?url=<percent-encoded share url>
///   tmuxweb://needs
enum DeepLink: Equatable {
    case pane(String)
    case share(String)
    case importShare(String)
    case needs

    init?(url: URL) {
        guard url.scheme == "tmuxweb" else { return nil }
        let host = url.host ?? ""
        // Path without the leading slash, percent-decoded once.
        let rest = String(url.path.dropFirst())
            .removingPercentEncoding ?? String(url.path.dropFirst())
        switch host {
        case "pane":
            guard !rest.isEmpty else { return nil }
            self = .pane(rest)
        case "share":
            guard !rest.isEmpty else { return nil }
            self = .share(rest)
        case "import":
            // ?url=<encoded> preferred; a percent-encoded url as
            // the path also works (rest is already decoded once).
            let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?
                .queryItems?.first { $0.name == "url" }?.value ?? ""
            let target = query.isEmpty ? rest : query
            guard target.hasPrefix("http://") || target.hasPrefix("https://")
            else { return nil }
            self = .importShare(target)
        case "needs":
            self = .needs
        default:
            return nil
        }
    }
}

@Observable
final class AppModel {
    var client: APIClient?
    var serverVersion: String?
    /// Saved logins, most-recently-used first.
    var profiles: [AccountProfile] = []
    var activeProfileId: String?
    /// Set by onOpenURL, consumed by MainTabView once a client
    /// exists (links arriving on the setup screen wait there).
    var pendingDeepLink: DeepLink?

    func handle(url: URL) {
        if let link = DeepLink(url: url) {
            pendingDeepLink = link
        }
    }

    init() {
        // Remote-debug server is a per-session grant:
        // every launch lands off, never auto-listens.
        DebugServer.shared.resetToOffOnLaunch()
        profiles = AccountProfileStore.loadAll()
        activeProfileId = AccountProfileStore.activeId()
        if let active = profiles.first(where: { $0.id == activeProfileId }),
           let config = AccountProfileStore.config(for: active) {
            client = APIClient(config: config)
        } else if let first = profiles.first,
                  let config = AccountProfileStore.config(for: first) {
            activeProfileId = first.id
            client = APIClient(config: config)
        }
        Task { @MainActor in PushManager.shared.attach(client: client) }
    }

    /// Log in with a (possibly new) account and save it.
    /// Re-login to the same server+kind with the same credential
    /// reuses the saved profile instead of duplicating it.
    func configure(_ config: ServerConfig) async throws {
        let candidate = APIClient(config: config)
        try await candidate.establishSession()
        serverVersion = try? await candidate.version()
        var profile = profiles.first { $0.id == config.profileId }
            ?? AccountProfileLogic.match(
                profiles, url: config.baseURL.absoluteString,
                usesToken: config.usesToken)
                .flatMap { match in
                    AccountProfileStore.credential(for: match)
                        == config.credential ? match : nil
                }
            ?? AccountProfile(
                id: UUID().uuidString.lowercased(), name: "",
                url: config.baseURL.absoluteString,
                usesToken: config.usesToken, lastUsedAt: 0)
        if !config.profileName.isEmpty { profile.name = config.profileName }
        profile.url = config.baseURL.absoluteString
        profile.usesToken = config.usesToken
        profile.lastUsedAt = Date().timeIntervalSince1970
        Keychain.set(config.credential,
                     for: AccountProfileStore.keychainKey(profile.id))
        profiles = AccountProfileLogic.upsert(profiles, profile)
        AccountProfileStore.saveAll(profiles)
        // The candidate was built before the profile id was
        // resolved (empty for a new/re-login account): the
        // activated client must carry it, or profile-scoped
        // state (workspace tabs) keys on "|url" and leaks
        // across accounts on the same server.
        var finalClient = candidate
        if candidate.config.profileId != profile.id {
            var finalConfig = config
            finalConfig.profileId = profile.id
            finalConfig.profileName = profile.name
            finalClient = APIClient(config: finalConfig)
        }
        activate(profile, candidate: finalClient)
        AppLog.log("account",
                   "saved+activated profile \(profile.displayName) total=\(profiles.count)")
    }

    /// Quick-switch to a saved account. Failure keeps the
    /// current account untouched (no half-switched state).
    func switchTo(_ profile: AccountProfile) async throws {
        guard profile.id != activeProfileId else { return }
        guard let config = AccountProfileStore.config(for: profile)
        else { throw APIError.unauthorized }
        let candidate = APIClient(config: config)
        try await candidate.establishSession()
        serverVersion = try? await candidate.version()
        var bumped = profile
        bumped.lastUsedAt = Date().timeIntervalSince1970
        profiles = AccountProfileLogic.upsert(profiles, bumped)
        AccountProfileStore.saveAll(profiles)
        activate(bumped, candidate: candidate)
        AppLog.log("account", "switched to \(profile.displayName)")
    }

    private func activate(_ profile: AccountProfile,
                          candidate: APIClient) {
        // Retire the previous profile's tab sync owner
        // (and a same-profile owner bound to the replaced
        // credential) before the shell swaps, so a delayed
        // completion publishes nothing into the new profile.
        WorkspaceTabsSync.retireStale(for: candidate)
        if client?.config.profileId != profile.id {
            OfflineCache.clearAll()
            TransferOriginCache.shared.forget()
        }
        activeProfileId = profile.id
        AccountProfileStore.setActiveId(profile.id)
        // Legacy mirror so a downgrade still finds this login.
        candidate.config.save()
        client = candidate
        Task { @MainActor in
            await PushManager.shared.attach(client: candidate)
        }
    }

    /// Delete a saved account (credential included). Deleting
    /// the active one signs out to the account picker.
    func removeProfile(_ profile: AccountProfile) {
        // Clear the profile's scoped workspace-tab data
        // (retires its sync owner first).
        WorkspaceTabsSync.clearProfile(id: profile.id,
                                       url: profile.url)
        // Room drafts/intents/temp files for this profile go
        // with the account (scoped, other profiles untouched).
        MainActor.assumeIsolated {
            RoomScopeStore.clearProfile(profile.id)
        }
        Keychain.remove(AccountProfileStore.keychainKey(profile.id))
        profiles = AccountProfileLogic.removing(profiles, id: profile.id)
        AccountProfileStore.saveAll(profiles)
        AppLog.log("account", "removed profile \(profile.displayName)")
        if profile.id == activeProfileId { signOutLocal() }
    }

    func signOut() {
        if let active = profiles.first(where: { $0.id == activeProfileId }) {
            removeProfile(active)
        } else {
            signOutLocal()
        }
    }

    private func signOutLocal() {
        WorkspaceTabsSync.retireAll()
        // Logout discards every room scope: drafts, send
        // intents and attachment temp files.
        MainActor.assumeIsolated { RoomScopeStore.clearAll() }
        ServerConfig.clear()
        AccountProfileStore.setActiveId(nil)
        activeProfileId = nil
        OfflineCache.clearAll()
        TransferOriginCache.shared.forget()
        client = nil
        serverVersion = nil
        AppGroup.writeWidgetData(needsCount: 0, recentTitle: nil,
                                 recentPaneId: nil)
        Task { @MainActor in await PushManager.shared.detach() }
    }
}
