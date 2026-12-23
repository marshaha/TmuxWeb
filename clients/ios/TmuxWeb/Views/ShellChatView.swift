import SwiftUI

/// Port of Web 0.109.0 shell-chat.js: a plain shell pane's Chat
/// splits the screen capture by prompt into command bubbles and
/// output blocks, with command/flag/string/operator highlight.
/// Presentation only — screen text is never used to infer
/// success, send keys or answer a prompt. Unrecognised screens
/// keep the raw capture, and 查看原文 toggles back to it.
enum ShellChat {
    struct Block: Equatable, Identifiable {
        enum Kind { case command, output, prompt }
        let kind: Kind
        let text: String
        var id: String { "\(kind)-\(text.hashValue)" }
    }

    private static let shells = try! NSRegularExpression(
        pattern: #"^(?:bash|zsh|sh|ash|dash|ksh|fish|csh|tcsh|pwsh|powershell)(?:\.exe)?$"#,
        options: [.caseInsensitive])
    private static let prefix = try! NSRegularExpression(
        pattern: #"^(?:\([^()\n]{1,48}\)[ \t]+){0,3}"#)
    private static let identified = try! NSRegularExpression(
        pattern: #"^(?:[\w.-]+@[\w.-]+(?:[: ][^$#%>\n]{0,160})?|\[[^\]\n]{1,120}@[^\]\n]{1,120}\]|PS [A-Za-z]:\\[^>\n]{0,160})[ \t]?[$#%>](?=[ \t]|$)"#)
    private static let short = try! NSRegularExpression(
        pattern: #"^([$%❯])(?=[ \t]|$)"#)
    private static let ohMyZsh = try! NSRegularExpression(
        pattern: #"^➜[ \t]+\S{1,120}(?:[ \t]+git:\([^)]{1,80}\))?(?:[ \t]+✗)?(?=[ \t]|$)"#)

    static func isShellCommand(_ command: String?) -> Bool {
        let base = String((command ?? "").split(separator: "/").last ?? "")
            .replacingOccurrences(of: "^-", with: "",
                                  options: .regularExpression)
        return shells.firstMatch(
            in: base, range: NSRange(base.startIndex..., in: base)) != nil
    }

    private static func match(_ re: NSRegularExpression,
                              _ text: String) -> NSTextCheckingResult? {
        re.firstMatch(in: text, range: NSRange(text.startIndex..., in: text))
    }

    private static func prompt(_ line: String)
        -> (family: String, command: String)? {
        var envLen = 0
        if let m = match(prefix, line),
           let r = Range(m.range, in: line) {
            envLen = line.distance(from: line.startIndex,
                                   to: r.upperBound)
        }
        let body = String(line.dropFirst(envLen))
        for (re, isShort) in [(identified, false), (ohMyZsh, false),
                              (short, true)] {
            guard let m = match(re, body),
                  let range = Range(m.range, in: body) else { continue }
            let family = isShort ? String(body[range].prefix(1)) : "named"
            var rest = body[range.upperBound...]
            while let c = rest.first, c == " " || c == "\t" {
                rest = rest.dropFirst()
            }
            let command = String(rest)
            return (family, command)
        }
        return nil
    }

    /// Mirror of JS parse(): nil = fall back to raw capture.
    static func parse(command: String?, plainText: String) -> [Block]? {
        guard isShellCommand(command) else { return nil }
        var text = plainText
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
        while text.hasSuffix("\n") || text.hasSuffix(" ")
            || text.hasSuffix("\t") { text.removeLast() }
        let lines = text.components(separatedBy: "\n")
        let prompts = lines.map(prompt)
        // With a named prompt, "$ example" may just be documentation.
        let family = prompts.contains { $0?.family == "named" }
            ? "named" : prompts.compactMap { $0 }.first?.family
        guard let family else { return nil }
        var blocks: [Block] = []
        var start = 0
        var commands = 0
        func output(_ end: Int) {
            let body = lines[start..<end].joined(separator: "\n")
            if !body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                blocks.append(Block(kind: .output, text: body))
            }
        }
        for (i, p) in prompts.enumerated() {
            guard p?.family == family else { continue }
            output(i)
            if let cmd = p?.command, !cmd.isEmpty {
                blocks.append(Block(kind: .command, text: cmd))
                commands += 1
            } else if i == lines.count - 1 {
                blocks.append(Block(kind: .prompt, text: lines[i]))
            }
            start = i + 1
        }
        output(lines.count)
        // Pathological scrollback stays a single raw capture.
        return commands > 0 && blocks.count <= 500 ? blocks : nil
    }

    /// Strip ANSI escapes for prompt parsing (web stripAnsi).
    static func plain(_ raw: String) -> String {
        var out = ""
        let chars = Array(raw)
        var i = 0
        while i < chars.count {
            if chars[i] == "\u{1B}", i + 1 < chars.count {
                if chars[i + 1] == "[" {
                    var j = i + 2
                    while j < chars.count,
                          !(0x40...0x7E).contains(chars[j].asciiValue ?? 0) {
                        j += 1
                    }
                    i = min(j + 1, chars.count)
                    continue
                }
                if chars[i + 1] == "]" {
                    var j = i + 2
                    while j < chars.count, chars[j] != "\u{07}" {
                        if chars[j] == "\u{1B}", j + 1 < chars.count,
                           chars[j + 1] == "\\" { j += 1; break }
                        j += 1
                    }
                    i = min(j + 1, chars.count)
                    continue
                }
                i += 2
                continue
            }
            out.append(chars[i])
            i += 1
        }
        return out
    }

    /// JS highlight(): bin/op accent bold, flag blue, string
    /// green; at most 8 highlighted tokens per command.
    static func highlightedCommand(_ text: String) -> AttributedString {
        let tokens = try! NSRegularExpression(
            pattern: #""[^"\n]*"|'[^'\n]*'|&&|\|\||[|;<>]|[^\s"'|;&<>]+|\S"#)
        var result = AttributedString()
        var from = text.startIndex
        var first = true
        var budget = 8
        for m in tokens.matches(
            in: text, range: NSRange(text.startIndex..., in: text)) {
            if budget <= 0 { break }
            guard let range = Range(m.range, in: text) else { continue }
            let word = String(text[range])
            let op = word.first.map { "|;&<>".contains($0) } ?? false
            let kind: String? = op ? "op"
                : first ? "bin"
                : (word.hasPrefix("'") || word.hasPrefix("\"")) ? "str"
                : word.range(of: #"^--?\w"#, options: .regularExpression) != nil
                    ? "flag" : nil
            first = op
            guard let kind else { continue }
            if from < range.lowerBound {
                result.append(AttributedString(
                    String(text[from..<range.lowerBound])))
            }
            var piece = AttributedString(word)
            switch kind {
            case "bin", "op":
                piece.foregroundColor = .accentColor
                piece.font = .system(size: 13, weight: .bold,
                                     design: .monospaced)
            case "flag":
                piece.foregroundColor = Color(
                    red: 0.35, green: 0.55, blue: 0.95)
            default:
                piece.foregroundColor = Color(
                    red: 0.25, green: 0.75, blue: 0.45)
            }
            result.append(piece)
            from = range.upperBound
            budget -= 1
        }
        if from < text.endIndex {
            result.append(AttributedString(String(text[from...])))
        }
        return result
    }
}

/// Shell capture as chat: command = user bubble (right),
/// output = assistant body (left), trailing prompt muted.
/// Toggle 查看原文 / 对话显示 like Web .shell-toggle; parse
/// failure renders the raw ANSI capture instead.
struct ShellChatView: View {
    let command: String?
    /// ANSI capture text (tail endpoint, color=1).
    let capture: String
    @State private var raw = false

    var body: some View {
        let blocks = ShellChat.parse(
            command: command, plainText: ShellChat.plain(capture))
        VStack(alignment: .leading, spacing: 10) {
            if blocks != nil {
                HStack {
                    Spacer()
                    Button(raw ? "对话显示" : "查看原文") {
                        raw.toggle()
                    }
                    .font(.caption.weight(.medium))
                    .padding(.horizontal, 11).padding(.vertical, 6)
                    .background(Color.twSecondaryBackground,
                                in: Capsule())
                    .buttonStyle(.plain)
                }
            }
            if let blocks, !raw {
                ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                    blockView(block)
                }
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    Text(ANSIText.attributed(
                        capture.isEmpty ? "正在读取…" : capture))
                        .font(.system(size: 11.5, design: .monospaced))
                        .lineSpacing(3)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: true, vertical: false)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 12).padding(.vertical, 8)
                }
                .background(Color(red: 0.09, green: 0.10, blue: 0.11))
                .foregroundStyle(Color(red: 0.91, green: 0.90, blue: 0.87))
                .clipShape(RoundedRectangle(cornerRadius: 10))
            }
        }
        .accessibilityLabel("终端画面中的命令与输出")
    }

    @ViewBuilder
    private func blockView(_ block: ShellChat.Block) -> some View {
        switch block.kind {
        case .command:
            HStack(alignment: .bottom, spacing: 0) {
                Spacer(minLength: 28)
                Text(ShellChat.highlightedCommand(block.text))
                    .font(.system(size: 13, design: .monospaced))
                    .textSelection(.enabled)
                    .padding(.horizontal, 13).padding(.vertical, 9)
                    .background(Color.accentColor.opacity(0.14),
                                in: RoundedRectangle(cornerRadius: 18))
                    .accessibilityLabel("Shell 命令")
            }
            .frame(maxWidth: .infinity, alignment: .trailing)
        case .output:
            HStack(alignment: .bottom, spacing: 0) {
                ScrollView(.horizontal, showsIndicators: false) {
                    Text(block.text)
                        .font(.system(size: 12.5, design: .monospaced))
                        .lineSpacing(2)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: true, vertical: false)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.horizontal, 13).padding(.vertical, 10)
                .background(Color.twSecondaryBackground,
                            in: RoundedRectangle(cornerRadius: 18))
                .accessibilityLabel("终端输出")
                Spacer(minLength: 28)
            }
        case .prompt:
            Text(block.text)
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
        }
    }
}
