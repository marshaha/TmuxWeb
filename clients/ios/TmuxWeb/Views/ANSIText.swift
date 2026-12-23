import SwiftUI

/// Minimal ANSI SGR renderer for the live tail: 16/256/truecolor
/// foreground & background, bold, dim, italic, underline, inverse.
/// Non-SGR escape sequences (cursor moves, OSC hyperlinks/titles)
/// are stripped. Output is an AttributedString for a single Text.
enum ANSIText {
    // Capture/tail text re-renders on every Chat body pass
    // (typing included); cache the parse by content.
    private static var cache: [String: AttributedString] = [:]
    private static let cacheLock = NSLock()

    static func attributed(_ raw: String) -> AttributedString {
        let key = "\(raw.hashValue)-\(raw.count)"
        cacheLock.lock()
        let hit = cache[key]
        cacheLock.unlock()
        if let hit { return hit }
        let result = parse(raw)
        cacheLock.lock()
        if cache.count > 60 { cache.removeAll() }
        cache[key] = result
        cacheLock.unlock()
        return result
    }

    private static func parse(_ raw: String) -> AttributedString {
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

/// Chat mini terminal preview, aligned with Web #live-tail:
/// a collapsed "实时终端" toggle by default; expanding shows
/// the last 12 lines (ANSI colour, dark surface, accent left
/// edge) plus a keyboard toggle revealing Web's live-keys row
/// (arrows / Tab / Enter / Esc / Shift+Tab / Space / Ctrl+C/D/S).
/// Input goes through REST /key (queued by ChatView), never the
/// terminal WebSocket, so it cannot resize the tmux window or
/// fight the full-screen terminal.
struct LiveTailView: View {
    let text: String
    @Binding var expanded: Bool
    var sending = false
    var error: String?
    var onKey: (String) -> Void = { _ in }
    @State private var keysExpanded = true

    /// Web live-keys-nav order and tmux key names.
    /// Enter and Ctrl+S first: most used, always on screen
    /// without scrolling the key row.
    private static let keys: [(label: String, key: String)] = [
        ("Enter", "Enter"), ("Ctrl+S", "C-s"),
        ("↑", "Up"), ("↓", "Down"), ("←", "Left"), ("→", "Right"),
        ("Tab", "Tab"), ("Esc", "Escape"),
        ("Shift+Tab", "BTab"), ("Space", "Space"),
        ("Ctrl+C", "C-c"), ("Ctrl+D", "C-d"),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Button {
                withAnimation(.easeInOut(duration: 0.16)) {
                    expanded.toggle()
                    if !expanded { keysExpanded = true }
                }
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: expanded
                          ? "chevron.down" : "chevron.right")
                        .font(.caption2.weight(.semibold))
                    Text("实时终端").font(.caption.weight(.medium))
                    if expanded && sending {
                        ProgressView().controlSize(.mini)
                    }
                    Spacer()
                }
                .foregroundStyle(.secondary)
                .padding(.horizontal, 8)
                .frame(minHeight: 32)
                .background(Color.twSecondaryBackground,
                            in: RoundedRectangle(cornerRadius: 8))
                .overlay {
                    RoundedRectangle(cornerRadius: 8)
                        .stroke(Color.twSeparator, lineWidth: 0.5)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(expanded ? "折叠实时终端" : "展开实时终端")

            if expanded {
                VStack(spacing: 0) {
                    ScrollView(.horizontal, showsIndicators: false) {
                        Text(ANSIText.attributed(
                            text.isEmpty ? "正在读取…" : text))
                            .font(.system(size: 11.5, design: .monospaced))
                            .lineSpacing(3)
                            .textSelection(.enabled)
                            .fixedSize(horizontal: true, vertical: false)
                            .frame(maxWidth: .infinity,
                                   alignment: .leading)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 8)
                    }
                    .frame(maxHeight: 170)
                    keyBar
                }
                .background(Color(red: 0.09, green: 0.10, blue: 0.11))
                .foregroundStyle(Color(red: 0.91, green: 0.90, blue: 0.87))
                .clipShape(RoundedRectangle(cornerRadius: 4))
                .overlay(alignment: .leading) {
                    Rectangle()
                        .fill(Color.accentColor)
                        .frame(width: 2)
                }
                if let error, !error.isEmpty {
                    Text(error)
                        .font(.caption2)
                        .foregroundStyle(.red)
                }
            }
        }
    }

    private var keyBar: some View {
        HStack(spacing: 4) {
            Button {
                withAnimation(.easeInOut(duration: 0.14)) {
                    keysExpanded.toggle()
                }
            } label: {
                HStack(spacing: 2) {
                    Image(systemName: "keyboard")
                        .font(.system(size: 13))
                    Image(systemName: keysExpanded
                          ? "chevron.left" : "chevron.right")
                        .font(.system(size: 8, weight: .semibold))
                }
                .frame(width: 34, height: 32)
            }
            .buttonStyle(MiniTerminalKeyStyle())
            .accessibilityLabel(keysExpanded ? "隐藏终端按键" : "终端按键")

            if keysExpanded {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 4) {
                        ForEach(Self.keys, id: \.key) { item in
                            Button(item.label) { onKey(item.key) }
                                .buttonStyle(MiniTerminalKeyStyle())
                                .font(.system(size: 12,
                                              design: .monospaced))
                                .accessibilityLabel(item.label)
                        }
                    }
                    .padding(.trailing, 6)
                }
                .reportChipRowFrame()
            } else {
                Spacer()
            }
        }
        .padding(.horizontal, 2)
        .padding(.vertical, 4)
        .background(Color(red: 0.09, green: 0.09, blue: 0.09))
        .overlay(alignment: .top) {
            Rectangle()
                .fill(Color.white.opacity(0.14))
                .frame(height: 0.5)
        }
    }
}

/// Web live-keys button metrics: min-width 34, height 32,
/// dark fill with a hairline border.
private struct MiniTerminalKeyStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .foregroundStyle(Color(red: 0.93, green: 0.93, blue: 0.93))
            .frame(minWidth: 34, minHeight: 32)
            .padding(.horizontal, 6)
            .background(configuration.isPressed
                        ? Color(red: 0.42, green: 0.20, blue: 0.14)
                        : Color(red: 0.16, green: 0.16, blue: 0.16),
                        in: RoundedRectangle(cornerRadius: 6))
            .overlay {
                RoundedRectangle(cornerRadius: 6)
                    .stroke(Color.white.opacity(0.28), lineWidth: 0.5)
            }
            .contentShape(Rectangle())
    }
}
