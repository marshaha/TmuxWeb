import Foundation

/// Muse structured-widget pure logic (0.172.0): option widgets
/// embed as `[[hatch_widget:<id>]]` tokens in message text; the
/// server strips them and sends structured `widgets`, but rows
/// cached/stored before widget support can still carry the token.
/// It must never render raw.
enum WidgetLogic {
    static func stripTokens(_ text: String) -> String {
        guard text.contains("[[hatch_widget:") else { return text }
        var result = text
        while let start = result.range(of: "[[hatch_widget:"),
              let end = result.range(of: "]]",
                                     range: start.upperBound..<result.endIndex) {
            result.removeSubrange(start.lowerBound..<end.upperBound)
        }
        return result
            .components(separatedBy: "\n")
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .joined(separator: "\n")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func hasToken(_ text: String) -> Bool {
        text.contains("[[hatch_widget:")
    }
}
