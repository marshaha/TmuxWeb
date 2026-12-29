import Foundation

/// Launch splash duration rules （启动页名人格言）: pure,
/// unit-tested in clients/ios/Tests/main.swift.
enum SplashQuoteLogic {
    static let defaultsKey = "splashQuoteSeconds"
    static let defaultSeconds = 3
    static let maxSeconds = 10

    /// Stored values are clamped: a hand-edited or future
    /// value can never trap the user behind the splash.
    static func clamped(_ seconds: Int) -> Int {
        min(max(seconds, 0), maxSeconds)
    }

    static func shouldShow(_ seconds: Int) -> Bool {
        clamped(seconds) > 0
    }

    /// Whole seconds left for the countdown badge, rounded
    /// up so it reads 3 → 2 → 1 and never shows 0.
    static func badgeSeconds(remaining: Double) -> Int {
        max(1, Int(remaining.rounded(.up)))
    }
}

