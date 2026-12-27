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
        if let config = ServerConfig.load() {
            client = APIClient(config: config)
        }
        Task { @MainActor in PushManager.shared.attach(client: client) }
    }

    func configure(_ config: ServerConfig) async throws {
        let candidate = APIClient(config: config)
        try await candidate.establishSession()
        serverVersion = try? await candidate.version()
        // Cached hosts/transcripts belong to the previous server.
        if client?.config.baseURL != config.baseURL {
            OfflineCache.clearAll()
            TransferOriginCache.shared.forget()
        }
        config.save()
        client = candidate
        await PushManager.shared.attach(client: candidate)
    }

    func signOut() {
        ServerConfig.clear()
        OfflineCache.clearAll()
        TransferOriginCache.shared.forget()
        client = nil
        serverVersion = nil
        // Unregister this device's push token and blank the
        // widget: both would otherwise keep showing (and
        // waking for) the signed-out server.
        AppGroup.writeWidgetData(needsCount: 0, recentTitle: nil,
                                 recentPaneId: nil)
        Task { @MainActor in await PushManager.shared.detach() }
    }
}
