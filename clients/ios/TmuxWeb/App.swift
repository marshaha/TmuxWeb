import SwiftUI

@main
struct TmuxWebApp: App {
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
        }
    }
}

@Observable
final class AppModel {
    var client: APIClient?
    var serverVersion: String?

    init() {
        if let config = ServerConfig.load() {
            client = APIClient(config: config)
        }
    }

    func configure(_ config: ServerConfig) async throws {
        let candidate = APIClient(config: config)
        try await candidate.establishSession()
        serverVersion = try? await candidate.version()
        config.save()
        client = candidate
    }

    func signOut() {
        ServerConfig.clear()
        client = nil
        serverVersion = nil
    }
}
