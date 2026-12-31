// Contract tests for the solid-bubble prototype
// (#413 ui-perf-8h-20261230-05). Standalone, Foundation
// only; run from the repo root:
//   swiftc clients/ios/Tests/bubble_contract.swift \
//       -o /tmp/bubble_contract && /tmp/bubble_contract
// Asserts the prototype invariants in Theme.swift (single
// opaque semantic fill, separator hairline, 16pt continuous
// corners, no sheen/shadow/accent wash, highlighted/failed
// strokes kept, public API names kept, no font/frame so
// Dynamic Type and density are untouched) and the WCAG
// contrast of label on secondarySystemBackground.
import Foundation

var failures = 0
func check(_ cond: Bool, _ name: String) {
    if cond { print("ok - \(name)") }
    else { failures += 1; print("FAIL - \(name)") }
}

let path = CommandLine.arguments.count > 1
    ? CommandLine.arguments[1]
    : "clients/ios/TmuxWeb/Theme.swift"
let src = try! String(contentsOfFile: path, encoding: .utf8)
let start = src.range(of: "private struct SolidBubbleModifier")!
let end = src.range(of: "/// Theme mark shown beside")!
let bubble = String(src[start.lowerBound..<end.lowerBound])

check(bubble.components(
        separatedBy: "shape.fill(Color.twSecondaryBackground)")
        .count == 2,
      "single opaque semantic fill")
for banned in ["LinearGradient", ".shadow", "accentColor",
               "Material", "colorScheme", ".font(", ".frame("] {
    check(!bubble.contains(banned), "no \(banned) in bubble")
}
check(bubble.contains("cornerRadius: 16, style: .continuous"),
      "16pt continuous corners")
check(bubble.contains("Color.twSeparator")
      && bubble.contains("lineWidth: 0.5"),
      "0.5pt separator hairline")
check(bubble.contains("Color.yellow, lineWidth: 2"),
      "highlighted stroke kept")
check(bubble.contains("Color.red.opacity(0.5)")
      && bubble.contains("lineWidth: 1"),
      "failed stroke kept")
for api in ["struct GlassBubbleModifier",
            "struct AssistantBubbleModifier",
            "func glassUserBubble(highlighted: Bool = false,",
            "func assistantBubble(highlighted: Bool = false,"] {
    check(src.contains(api), "API kept: \(api)")
}

// WCAG contrast, iOS semantic values:
// secondarySystemBackground light #F2F2F7 / dark #1C1C1E,
// label black / white.
func luminance(_ r: Double, _ g: Double, _ b: Double) -> Double {
    func f(_ c: Double) -> Double {
        let c = c / 255
        return c <= 0.03928 ? c / 12.92
            : pow((c + 0.055) / 1.055, 2.4)
    }
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)
}
func contrast(_ a: (Double, Double, Double),
              _ b: (Double, Double, Double)) -> Double {
    let (la, lb) = (luminance(a.0, a.1, a.2),
                    luminance(b.0, b.1, b.2))
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)
}
let light = contrast((0, 0, 0), (242, 242, 247))
let dark = contrast((255, 255, 255), (28, 28, 30))
print(String(format: "label contrast light %.2f dark %.2f",
             light, dark))
check(light > 7 && dark > 7, "label AAA (>7:1) both schemes")

if failures > 0 {
    print("\(failures) FAILURES")
    exit(1)
}
print("ALL PASS")
