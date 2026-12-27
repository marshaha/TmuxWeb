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

    /// Merge an incremental transcript slice: rows already on
    /// screen are replaced in place (a widget added/selected on
    /// an existing row must render, 0.176 — filtering known ids
    /// dropped exactly that update), new rows append in order.
    /// Returns nil when nothing changed, so callers can skip the
    /// @State write (performance rule).
    static func mergeIncremental<Message: Identifiable & Equatable>(
        current: [Message], incoming: [Message]
    ) -> [Message]? where Message.ID == String {
        var merged = current
        var indexById: [String: Int] = [:]
        for (index, message) in merged.enumerated() {
            indexById[message.id] = index
        }
        var changed = false
        for message in incoming {
            if let index = indexById[message.id] {
                if merged[index] != message {
                    merged[index] = message
                    changed = true
                }
            } else {
                indexById[message.id] = merged.count
                merged.append(message)
                changed = true
            }
        }
        return changed ? merged : nil
    }
}
