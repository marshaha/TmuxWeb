import Foundation

// Shared plugin-availability judgement for plugin-backed surfaces
// (dsh, translate). A plugin route 404s in three different ways:
//   1. plugin never loaded at startup -> route unregistered,
//      generic 404 with no detail;
//   2. plugin disabled at runtime -> guard middleware 404 with
//      detail "plugin is disabled";
//   3. plugin healthy, resource genuinely missing -> real 404
//      that must reach the user untouched.
// /api/plugins is the primary signal (enabled + loaded + error),
// the 404 detail only corroborates. When the plugin list itself
// cannot be read, the original error passes through unchanged.

enum PluginAvailability: Equatable {
    /// enabled && loaded: routes should answer.
    case available
    /// Not enabled or not loaded, no load error recorded.
    case unavailable
    /// Load/setup failed; keep the real diagnostic visible.
    case failed(String)
    /// Plugin list unreadable; caller keeps its original error.
    case unknown
}

extension APIClient {

    func pluginAvailability(name: String) async -> PluginAvailability {
        guard let rows = try? await plugins().plugins else {
            return .unknown
        }
        guard let row = rows.first(where: { $0.name == name }) else {
            return .unavailable
        }
        if let error = row.error, !error.isEmpty {
            return .failed(error)
        }
        return (row.enabled == true && row.loaded == true)
            ? .available : .unavailable
    }

    /// Map a plugin-route error to what the user should see.
    /// Non-404 errors pass through. A 404 becomes "未启用" only
    /// when /api/plugins says the plugin is off/unloaded (or the
    /// runtime-disable detail says so); a recorded load error is
    /// surfaced as-is; a healthy plugin's 404 stays a real 404.
    func mapPluginError(name: String, displayName: String,
                        _ error: Error) async -> Error {
        guard case let APIError.http(404, detail) = error else {
            return error
        }
        switch await pluginAvailability(name: name) {
        case .available:
            return detail == "plugin is disabled"
                ? APIError.http(404, "\(displayName)插件未启用")
                : error
        case .unavailable:
            return APIError.http(404, "\(displayName)插件未启用")
        case .failed(let diagnostic):
            return APIError.http(404, "\(displayName)插件加载失败：\(diagnostic)")
        case .unknown:
            return error
        }
    }
}
