import Foundation
#if canImport(WidgetKit)
import WidgetKit
#endif

/// App Group shared between the app and the TmuxWebWidget
/// extension. The app writes needs-you count + most recent pane;
/// the widget only reads. Compiled into both targets (see
/// project.yml widget sources).
enum AppGroup {
    static let suiteName = "group.com.tmuxweb.app"

    static var defaults: UserDefaults? {
        UserDefaults(suiteName: suiteName)
    }

    enum Key {
        static let needsCount = "needsCount"
        static let recentTitle = "recentTitle"
        static let recentPaneId = "recentPaneId"
        static let updatedAt = "updatedAt"
    }

    static func writeWidgetData(needsCount: Int,
                                recentTitle: String?,
                                recentPaneId: String?) {
        guard let defaults else { return }
        defaults.set(needsCount, forKey: Key.needsCount)
        defaults.set(recentTitle, forKey: Key.recentTitle)
        defaults.set(recentPaneId, forKey: Key.recentPaneId)
        defaults.set(Date().timeIntervalSince1970, forKey: Key.updatedAt)
        #if canImport(WidgetKit)
        WidgetCenter.shared.reloadAllTimelines()
        #endif
    }

    static func readWidgetData() -> (needsCount: Int,
                                     recentTitle: String?,
                                     recentPaneId: String?,
                                     updatedAt: Date?) {
        guard let defaults else { return (0, nil, nil, nil) }
        let stamp = defaults.double(forKey: Key.updatedAt)
        return (defaults.integer(forKey: Key.needsCount),
                defaults.string(forKey: Key.recentTitle),
                defaults.string(forKey: Key.recentPaneId),
                stamp > 0 ? Date(timeIntervalSince1970: stamp) : nil)
    }
}
