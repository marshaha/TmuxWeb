import SwiftUI

/// Minimal ANSI SGR renderer for the live tail: 16/256/truecolor
/// foreground & background, bold, dim, italic, underline, inverse.
/// Non-SGR escape sequences (cursor moves, OSC hyperlinks/titles)
/// are stripped. Output is an AttributedString for a single Text.
enum ANSIText {
    static func attributed(_ raw: String) -> AttributedString {
        var result = AttributedString()
        var style = Style()
        var buffer = ""
        let chars = Array(raw)
        var i = 0

        func flush() {
            guard !buffer.isEmpty else { return }
            var piece = AttributedString(buffer)
            piece.foregroundColor = style.foreground
            piece.backgroundColor = style.background
            if style.bold || style.italic {
                var font = Font.system(.caption, design: .monospaced)
                if style.bold { font = font.bold() }
                if style.italic { font = font.italic() }
                piece.font = font
            }
            if style.underline { piece.underlineStyle = .single }
            result.append(piece)
            buffer = ""
        }

        while i < chars.count {
            let ch = chars[i]
            if ch == "\u{1B}", i + 1 < chars.count {
                let next = chars[i + 1]
                if next == "[" {
                    // CSI: params until final byte 0x40-0x7E.
                    var j = i + 2
                    var params = ""
                    while j < chars.count, !(0x40...0x7E).contains(chars[j].asciiValue ?? 0) {
                        params.append(chars[j])
                        j += 1
                    }
                    if j < chars.count, chars[j] == "m" {
                        flush()
                        style.apply(params: params)
                    }
                    i = min(j + 1, chars.count)
                    continue
                }
                if next == "]" {
                    // OSC: until BEL or ST (ESC \).
                    var j = i + 2
                    while j < chars.count, chars[j] != "\u{07}" {
                        if chars[j] == "\u{1B}", j + 1 < chars.count, chars[j + 1] == "\\" {
                            j += 1
                            break
                        }
                        j += 1
                    }
                    i = min(j + 1, chars.count)
                    continue
                }
                // Other two-byte escapes.
                i += 2
                continue
            }
            if ch == "\r" { i += 1; continue }
            buffer.append(ch)
            i += 1
        }
        flush()
        return result
    }

    private struct Style {
        var foreground: Color?
        var background: Color?
        var bold = false
        var italic = false
        var underline = false
        private var dim = false
        private var inverse = false
        private var fgBase: Color?
        private var bgBase: Color?

        mutating func apply(params: String) {
            let codes = params.isEmpty
                ? [0]
                : params.split(separator: ";").map { Int($0) ?? 0 }
            var idx = 0
            while idx < codes.count {
                let code = codes[idx]
                switch code {
                case 0:
                    self = Style()
                case 1: bold = true
                case 2: dim = true
                case 3: italic = true
                case 4: underline = true
                case 7: inverse = true
                case 22: bold = false; dim = false
                case 23: italic = false
                case 24: underline = false
                case 27: inverse = false
                case 30...37: fgBase = Self.palette[code - 30]
                case 38:
                    if let (color, used) = Self.extended(codes, at: idx) {
                        fgBase = color
                        idx += used
                    }
                case 39: fgBase = nil
                case 40...47: bgBase = Self.palette[code - 40]
                case 48:
                    if let (color, used) = Self.extended(codes, at: idx) {
                        bgBase = color
                        idx += used
                    }
                case 49: bgBase = nil
                case 90...97: fgBase = Self.palette[code - 90 + 8]
                case 100...107: bgBase = Self.palette[code - 100 + 8]
                default: break
                }
                idx += 1
            }
            foreground = inverse ? (bgBase ?? .black) : fgBase
            background = inverse ? (fgBase ?? .white) : bgBase
            if dim, let fg = foreground {
                foreground = fg.opacity(0.6)
            }
        }

        /// 38;5;n (256) and 38;2;r;g;b (truecolor). Returns colour
        /// plus how many extra codes were consumed.
        private static func extended(_ codes: [Int], at idx: Int) -> (Color, Int)? {
            guard idx + 1 < codes.count else { return nil }
            if codes[idx + 1] == 5, idx + 2 < codes.count {
                return (color256(codes[idx + 2]), 2)
            }
            if codes[idx + 1] == 2, idx + 4 < codes.count {
                return (Color(red: Double(codes[idx + 2]) / 255,
                              green: Double(codes[idx + 3]) / 255,
                              blue: Double(codes[idx + 4]) / 255), 4)
            }
            return nil
        }

        private static func color256(_ n: Int) -> Color {
            if n < 16 { return palette[max(0, n)] }
            if n >= 232 {
                let v = Double(8 + (n - 232) * 10) / 255
                return Color(red: v, green: v, blue: v)
            }
            let c = n - 16
            func level(_ v: Int) -> Double { v == 0 ? 0 : Double(55 + v * 40) / 255 }
            return Color(red: level(c / 36), green: level((c / 6) % 6), blue: level(c % 6))
        }

        private static let palette: [Color] = [
            .black, .red, .green, .yellow, .blue, .purple, .cyan, .white,
            .gray, Color(red: 1, green: 0.4, blue: 0.4), Color(red: 0.4, green: 1, blue: 0.4),
            Color(red: 1, green: 1, blue: 0.4), Color(red: 0.4, green: 0.4, blue: 1),
            Color(red: 1, green: 0.4, blue: 1), Color(red: 0.4, green: 1, blue: 1), .white,
        ]
    }
}

/// Live terminal tail card shown while the agent is busy.
struct LiveTailView: View {
    let text: String
    @Binding var expanded: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Button {
                withAnimation { expanded.toggle() }
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: expanded ? "chevron.down" : "chevron.right")
                    Text("终端实时输出").font(.caption2.weight(.semibold))
                    Spacer()
                }
                .foregroundStyle(.secondary)
            }
            .buttonStyle(.plain)
            if expanded {
                ScrollView(.horizontal, showsIndicators: false) {
                    Text(ANSIText.attributed(text))
                        .font(.caption.monospaced())
                        .textSelection(.enabled)
                        .fixedSize(horizontal: true, vertical: false)
                }
                .padding(8)
                .background(Color.black.opacity(0.85),
                            in: RoundedRectangle(cornerRadius: 8))
                .foregroundStyle(.white)
            }
        }
    }
}
