import SwiftUI

/// Cursor frame from the capture WebSocket (server shell_prompt):
/// position + foreground command, plus a verified question when
/// the cursor sits on a confirm/continue/text prompt.
struct ShellCursor: Decodable, Equatable {
    struct Question: Decodable, Equatable {
        var kind: String
        var label: String
        var id: String
    }
    var x: Int
    var below: Int
    var command: String?
    var sensitive: Bool?
    var question: Question?
}

/// Port of Web shell-chat.js (0.109.0–0.110.0): a plain shell
/// pane's Chat splits the capture by prompt into command bubbles
/// and output blocks. Double-line prompt headers group as
/// context above their command; foreground programs (sudo/ssh/
/// git…) retain the conversation; Bash version prompts, csh/
/// tcsh and BeanShell are recognised; the tmux cursor marks the
/// last prompt ready/draft. Only server-verified questions get
/// an answer card, always with an explicit submit; passwords
/// lock the composer and must go through the terminal.
enum ShellChat {
    struct Block: Equatable {
        enum Kind { case command, output, prompt, ready, draft }
        let kind: Kind
        let text: String
        var context: String? = nil
    }

    private static let shells = try! NSRegularExpression(
        pattern: #"^(?:bash|bsh|zsh|sh|ash|dash|ksh|fish|bsd-csh|csh|tcsh|pwsh|powershell)(?:\.exe)?$"#,
        options: [.caseInsensitive])
    private static let programs = try! NSRegularExpression(
        pattern: #"^(?:sudo|doas|su|ssh|scp|rsync|git|apt|apt-get|brew|dnf|yum|pip3?|python3?|node|npm|pnpm|yarn|cargo|make|curl|wget|docker|kubectl|tar|cp|mv|rm|cat|grep|tail|sleep|env|xargs|tee|less|gpg|openssl)$"#)
    private static let prefix = try! NSRegularExpression(
        pattern: #"^(?:\([^()\n]{1,48}\)[ \t]+){0,3}"#)
    private static let identified = try! NSRegularExpression(
        pattern: #"^(?:[\w.-]+@[\w.-]+(?:[: ][^$#%>\n]{0,160})?|\[[^\]\n]{1,120}@[^\]\n]{1,120}\]|PS [A-Za-z]:\\[^>\n]{0,160})[ \t]?[$#%>](?=[ \t]|$)"#)
    private static let short = try! NSRegularExpression(
        pattern: #"^([$%❯])(?=[ \t]|$)"#)
    private static let ohMyZsh = try! NSRegularExpression(
        pattern: #"^➜[ \t]+\S{1,120}(?:[ \t]+git:\([^)]{1,80}\))?(?:[ \t]+✗)?(?=[ \t]|$)"#)
    private static let bshPrompt = try! NSRegularExpression(
        pattern: #"^bsh\s+%(?=\s|$)"#)
    private static let cshPrompt = try! NSRegularExpression(
        pattern: #"^(?:[\w.-]{1,64})?([>%])(?=\s|$)"#)
    private static let bashPrompt = try! NSRegularExpression(
        pattern: #"^(?:ba|b)?sh-\d+(?:\.\d+){1,3}[$#](?=\s|$)"#)
    private static let tokenRegex = try! NSRegularExpression(
        pattern: #""[^"\n]*"|'[^'\n]*'|&&|\|\||[|;<>]|[^\s"'|;&<>]+|\S"#)
    private static let location = try! NSRegularExpression(
        pattern: #"^(?:[#%❯]\s+)?([\w.-]{1,64})\s*@\s*([\w.-]{1,128})(?:\s+in\s+|:\s*|\s+)((?:~|\/|[A-Za-z]:\\).{0,1024}?)(?:\s+\[((?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)\])?$"#)

    static func front(_ command: String?) -> String {
        String((command ?? "").split(separator: "/").last ?? "")
            .replacingOccurrences(of: "^-", with: "",
                                  options: .regularExpression)
            .lowercased()
    }

    private static func matches(_ re: NSRegularExpression,
                                _ text: String) -> Bool {
        re.firstMatch(in: text,
                      range: NSRange(text.startIndex..., in: text)) != nil
    }

    static func isShellCommand(_ command: String?) -> Bool {
        matches(shells, front(command))
    }

    /// Panes whose Chat is the capture conversation: shells,
    /// BeanShell (java), and foreground programs that retain it.
    static func isCaptureCommand(_ command: String?) -> Bool {
        let job = front(command)
        return matches(shells, job) || job == "java"
            || matches(programs, job)
    }

    private static func match(_ re: NSRegularExpression,
                              _ text: String) -> NSTextCheckingResult? {
        re.firstMatch(in: text, range: NSRange(text.startIndex..., in: text))
    }

    private struct Prompt {
        var family: String
        var command: String
        var end: Int
        var context: String? = nil
    }

    private static func prompt(_ line: String, job: String) -> Prompt? {
        var envLen = 0
        if let m = match(prefix, line), let r = Range(m.range, in: line) {
            envLen = line.distance(from: line.startIndex, to: r.upperBound)
        }
        let body = String(line.dropFirst(envLen))
        var special: (NSTextCheckingResult, String)? = nil
        if job == "java" || job == "bsh" {
            if let m = match(bshPrompt, body) {
                special = (m, "named")
            }
            if job == "java" && special == nil { return nil }
        } else if ["bsd-csh", "tcsh", "csh"].contains(job) {
            if let m = match(cshPrompt, body),
               m.numberOfRanges > 1,
               let r = Range(m.range(at: 1), in: body) {
                special = (m, String(body[r]))
            }
        } else if ["bash", "sh", "bsh"].contains(job) {
            if let m = match(bashPrompt, body) {
                special = (m, "named")
            }
        }
        let candidates: [(NSTextCheckingResult, String)] =
            [special].compactMap { $0 }
            + [(identified, "named"), (ohMyZsh, "named")]
                .compactMap { re, fam in match(re, body).map { ($0, fam) } }
            + [match(short, body)].compactMap { m in
                m.flatMap { mm in
                    mm.numberOfRanges > 1
                        ? Range(mm.range(at: 1), in: body)
                            .map { (mm, String(body[$0])) }
                        : nil
                }
            }
        guard let (m, family) = candidates.first,
              let range = Range(m.range, in: body) else { return nil }
        var rest = body[range.upperBound...]
        while let c = rest.first, c == " " || c == "\t" {
            rest = rest.dropFirst()
        }
        return Prompt(family: family, command: String(rest),
                      end: envLen + body.distance(
                        from: body.startIndex, to: range.upperBound))
    }

    /// Two-line zsh header: identity/cwd/clock above the prompt.
    private static func header(_ line: String) -> String? {
        guard !line.isEmpty, line.count <= 1400 else { return nil }
        var stripped = line
        while stripped.hasSuffix(" ") || stripped.hasSuffix("\t") {
            stripped.removeLast()
        }
        if let m = match(prefix, stripped),
           let r = Range(m.range, in: stripped) {
            stripped = String(stripped[r.upperBound...])
        }
        guard let m = match(location, stripped), m.numberOfRanges > 3,
              let ur = Range(m.range(at: 1), in: stripped),
              let hr = Range(m.range(at: 2), in: stripped),
              let pr = Range(m.range(at: 3), in: stripped)
        else { return nil }
        let path = String(stripped[pr])
        if path.range(of: #"[$#%❯>](?:\s|$)"#,
                      options: .regularExpression) != nil { return nil }
        var out = "\(stripped[ur])@\(stripped[hr]) · \(path)"
        if m.numberOfRanges > 4, m.range(at: 4).location != NSNotFound,
           let cr = Range(m.range(at: 4), in: stripped) {
            out += " · \(stripped[cr])"
        }
        return out
    }

    /// Mirror of JS parse(): nil = fall back to raw capture.
    static func parse(command: String?, plainText: String,
                      cursor: ShellCursor? = nil) -> [Block]? {
        let job = front(cursor?.command ?? command)
        let shell = matches(shells, job) || job == "java"
        guard shell || matches(programs, job) else { return nil }
        var raw = plainText
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
            .components(separatedBy: "\n")
        if raw.last == "" { raw.removeLast() }
        let height = raw.count
        while let last = raw.last,
              last.trimmingCharacters(in: .whitespaces).isEmpty {
            raw.removeLast()
        }
        let lines = raw.map {
            String($0.reversed().drop(while: { $0 == " " || $0 == "\t" })
                .reversed())
        }
        var prompts: [Prompt?] = []
        for (i, line) in lines.enumerated() {
            let p = prompt(line, job: job)
            let context = i > 0 && p?.family != "named"
                ? header(lines[i - 1]) : nil
            if let context, p != nil
                || line.range(of: #"^#(?:\s|$)"#,
                              options: .regularExpression) != nil {
                prompts.append(Prompt(
                    family: "paired",
                    command: p?.command ?? String(line.dropFirst())
                        .trimmingCharacters(in: .whitespaces),
                    end: p?.end ?? 1, context: context))
            } else {
                prompts.append(p)
            }
        }
        let paired = prompts.filter { $0?.family == "paired" }.count
        let family = paired > 0 ? "paired"
            : prompts.contains { $0?.family == "named" } ? "named"
            : prompts.compactMap { $0 }.first?.family
        guard let family else { return nil }
        let familyMatches = prompts.compactMap { $0 }
            .filter { $0.family == family }
        if !shell && paired == 0
            && !familyMatches.contains(where: {
                family == "named"
                    || front($0.command.split(separator: " ").first
                        .map(String.init)) == job
            })
            && familyMatches.filter({ !$0.command.isEmpty }).count < 2 {
            return nil
        }
        var blocks: [Block] = []
        var start = 0
        var commands = 0
        func output(_ end: Int) {
            guard start <= end, end <= lines.count else { return }
            let body = lines[start..<end].joined(separator: "\n")
            if !body.trimmingCharacters(in: .whitespacesAndNewlines)
                .isEmpty {
                blocks.append(Block(kind: .output, text: body))
            }
        }
        for (i, p) in prompts.enumerated() {
            guard let p,
                  p.family == family
                    || (paired > 0 && p.family == "named") else { continue }
            output(p.context != nil ? i - 1 : i)
            let last = i == lines.count - 1
            let atInput = last && shell
                && (p.context != nil || family == "named"
                    || familyMatches.count >= 2 || p.command.isEmpty)
                && cursor?.below == height - i - 1
                && (cursor?.x ?? -1) >= p.end
                && (!p.command.isEmpty || (cursor?.x ?? 0) <= raw[i].count)
            let context = p.context
                ?? (p.family == "named" && !p.command.isEmpty
                    ? String(lines[i].prefix(p.end))
                        .trimmingCharacters(in: .whitespaces)
                    : nil)
            if atInput {
                blocks.append(Block(
                    kind: p.command.isEmpty ? .ready : .draft,
                    text: p.command.isEmpty ? lines[i] : p.command,
                    context: context))
            } else if !p.command.isEmpty {
                blocks.append(Block(kind: .command, text: p.command,
                                    context: context))
                commands += 1
            } else if last {
                blocks.append(Block(kind: .prompt, text: lines[i],
                                    context: context))
            }
            start = i + 1
        }
        output(lines.count)
        let active = blocks.last.map {
            $0.kind == .ready || $0.kind == .draft
        } ?? false
        return (commands > 0 || active) && blocks.count <= 500
            ? blocks : nil
    }

    /// Passive interaction hint from the tail line (Web
    /// interaction()): password / confirm / continue / "".
    static func interaction(_ plainText: String) -> String {
        let tail = plainText.trimmingCharacters(
            in: .whitespacesAndNewlines)
        let line = tail.components(separatedBy: "\n").last?
            .trimmingCharacters(in: .whitespaces) ?? ""
        guard !line.isEmpty, line.count <= 300,
              prompt(line, job: "") == nil else { return "" }
        func hit(_ pattern: String) -> Bool {
            line.range(of: pattern,
                       options: [.regularExpression,
                                 .caseInsensitive]) != nil
        }
        if hit(#"(?:password|passwd|passphrase|passcode|secret|token|verification code|api[ _-]?key|private key|\b(?:otp|pin|2fa|mfa)\b|密码|密碼|口令|密钥|密鑰|金鑰|验证码|驗證碼).*[:：]$"#)
            || hit(#"^(?:\[sudo\]\s*)?(?:password(?: for [^:\n]+)?|[^\s]+['’]s password|enter passphrase(?: for key [^\n]+)?|(?:请输入)?(?:[^：:\s]+的)?(?:密码|密碼)|[^:\n]{1,80} (?:的密码|的密碼))\s*[:：]$"#) {
            return "password"
        }
        if hit(#"(?:\[(?:y/n|yes/no)\]|\((?:y/n|yes/no(?:/\[fingerprint\])?)\))\s*[?？:：]?$"#) {
            return "confirm"
        }
        if hit(#"^(?:press (?:the )?(?:enter|return|any key) to (?:continue|proceed|exit)|按(?:下)?(?:回车|回車|任意键|任意鍵)(?:键|鍵)?(?:继续|繼續|退出))[ .…:：]*$"#) {
            return "continue"
        }
        return ""
    }

    /// Strip ANSI escapes for prompt parsing (web stripAnsi).
    static func plain(_ raw: String) -> String {
        var out = ""
        out.reserveCapacity(raw.count)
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
        let tokens = tokenRegex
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
                : (word.hasPrefix("-") && word.drop(while: { $0 == "-" }).first?.isLetter == true)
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
/// output = assistant body (left), context header above its
/// command, trailing prompt ready/draft muted. Toggle 查看原文 /
/// 对话显示 like Web; parse failure renders the raw ANSI capture.
/// A server-verified question renders the answer card (explicit
/// submit only); the question line is trimmed from the output.
struct ShellChatView: View, Equatable {
    // Skip re-render on composer keystrokes / poll churn when
    // the capture itself is unchanged.
    static func == (lhs: ShellChatView, rhs: ShellChatView) -> Bool {
        lhs.command == rhs.command
            && lhs.capture == rhs.capture
            && lhs.cursor == rhs.cursor
    }

    let command: String?
    let capture: String
    var cursor: ShellCursor? = nil
    var onAnswer: ((ShellCursor.Question, String) async throws -> Void)? = nil
    var onQuote: ((String) -> Void)? = nil
    @State private var raw = false
    @State private var blocks: [ShellChat.Block]? = nil
    @State private var parsedKey = ""

    private var question: ShellCursor.Question? {
        guard let q = cursor?.question, onAnswer != nil,
              cursor?.sensitive != true,
              ["text", "continue", "confirm"].contains(q.kind),
              q.label.count <= 160,
              q.id.range(of: #"^[a-f0-9]{64}$"#,
                         options: .regularExpression) != nil,
              ShellChat.plain(capture)
                .trimmingCharacters(in: .whitespacesAndNewlines)
                .components(separatedBy: "\n").last == q.label
        else { return nil }
        return q
    }

    var body: some View {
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
                ForEach(Array(displayBlocks(blocks).enumerated()),
                        id: \.offset) { _, block in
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
            if let question, !raw, let onAnswer {
                ShellAnswerCard(question: question, submit: onAnswer)
                    .id(question.id)
            }
        }
        .accessibilityLabel("终端画面中的命令与输出")
        // Parse once per capture/cursor change, not per render:
        // scroll/keyboard state churn must not re-run the regex
        // suite over the whole scrollback.
        .task(id: parseKey) {
            // Regex suite over up to 800 capture lines runs off
            // the main thread; WS frames arrive ~1.4/s while a
            // shell is active and must not fight typing/scroll.
            let cmd = command
            let cap = capture
            let cur = cursor
            let parsed = await Task.detached(priority: .userInitiated) {
                ShellChat.parse(command: cmd,
                                plainText: ShellChat.plain(cap),
                                cursor: cur)
            }.value
            guard !Task.isCancelled else { return }
            blocks = parsed
            parsedKey = parseKey
        }
    }

    private var parseKey: String {
        "\(capture.hashValue)|\(cursor?.x ?? -1)|\(cursor?.below ?? -1)"
            + "|\(cursor?.command ?? "")|\(command ?? "")"
    }

    private func displayBlocks(
        _ blocks: [ShellChat.Block]) -> [ShellChat.Block] {
        guard let question, var last = blocks.last,
              last.kind == .output else { return blocks }
        var text = last.text
        if text.hasSuffix(question.label) {
            text = String(text.dropLast(question.label.count))
                .trimmingCharacters(in: .whitespacesAndNewlines)
        }
        var out = Array(blocks.dropLast())
        if !text.isEmpty {
            last = ShellChat.Block(kind: .output, text: text,
                                   context: last.context)
            out.append(last)
        }
        return out
    }

    @ViewBuilder
    private func contextLabel(_ context: String?) -> some View {
        if let context, !context.isEmpty {
            Text(context)
                .font(.caption2.monospaced())
                .foregroundStyle(.secondary)
                .lineLimit(1).truncationMode(.middle)
        }
    }

    @ViewBuilder
    private func blockView(_ block: ShellChat.Block) -> some View {
        switch block.kind {
        case .command:
            VStack(alignment: .trailing, spacing: 3) {
                contextLabel(block.context)
                HStack(alignment: .bottom, spacing: 0) {
                    Spacer(minLength: 28)
                    SelectableText(
                        attributed: ShellChat.highlightedCommand(block.text),
                        font: .monospacedSystemFont(ofSize: 13, weight: .regular),
                        lineSpacing: 2, onQuote: onQuote)
                        .padding(.horizontal, 13).padding(.vertical, 9)
                        .background(Color.accentColor.opacity(0.14),
                                    in: RoundedRectangle(cornerRadius: 18))
                        .accessibilityLabel("Shell 命令")
                }
            }
            .frame(maxWidth: .infinity, alignment: .trailing)
        case .output:
            VStack(alignment: .leading, spacing: 3) {
                contextLabel(block.context)
                HStack(alignment: .bottom, spacing: 0) {
                    ScrollView(.horizontal, showsIndicators: false) {
                        SelectableText(
                            attributed: AttributedString(block.text),
                            font: .monospacedSystemFont(ofSize: 12.5,
                                                         weight: .regular),
                            lineSpacing: 2, wraps: false, onQuote: onQuote)
                            .fixedSize(horizontal: true, vertical: false)
                    }
                    .padding(.horizontal, 13).padding(.vertical, 10)
                    .background(Color.twSecondaryBackground,
                                in: RoundedRectangle(cornerRadius: 18))
                    .accessibilityLabel("终端输出")
                    Spacer(minLength: 28)
                }
            }
        case .prompt, .ready, .draft:
            VStack(alignment: .leading, spacing: 3) {
                contextLabel(block.context)
                Text(block.kind == .draft
                     ? "编辑中 · \(block.text)" : block.text)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
    }
}

/// Web answerCard: confirm = 是/否 radio + 确认提交， text =
/// validated plain-text entry, continue = 按回车继续. Nothing is
/// sent until the explicit submit; 409/403 surface as status.
private struct ShellAnswerCard: View {
    let question: ShellCursor.Question
    let submit: (ShellCursor.Question, String) async throws -> Void
    @State private var choice: String? = nil
    @State private var entry = ""
    @State private var status = ""
    @State private var sending = false

    private var value: String {
        question.kind == "confirm" ? (choice ?? "")
            : question.kind == "text" ? entry : ""
    }
    private var valid: Bool {
        switch question.kind {
        case "confirm": return choice != nil
        case "text":
            return !entry.trimmingCharacters(in: .whitespaces).isEmpty
                && entry.range(
                    of: #"^[\p{L}\p{N}_ .@+/-]+$"#,
                    options: .regularExpression) != nil
        default: return true
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(question.label)
                .font(.subheadline.weight(.medium))
                .textSelection(.enabled)
            HStack(spacing: 12) {
                if question.kind == "confirm" {
                    ForEach([("y", "是 (Y)"), ("n", "否 (N)")],
                            id: \.0) { value, title in
                        Button {
                            choice = value
                        } label: {
                            HStack(spacing: 5) {
                                Image(systemName: choice == value
                                      ? "largecircle.fill.circle"
                                      : "circle")
                                Text(title)
                            }
                            .font(.subheadline)
                            .padding(.horizontal, 12).padding(.vertical, 7)
                            .background(
                                choice == value
                                    ? Color.accentColor.opacity(0.15)
                                    : Color.twSecondaryBackground,
                                in: Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                } else if question.kind == "text" {
                    TextField("普通文本，请勿输入密码", text: $entry)
                        .textFieldStyle(.roundedBorder)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                        .onChange(of: entry) { _, new in
                            if new.count > 128 {
                                entry = String(new.prefix(128))
                            }
                            status = !new.isEmpty && !valid
                                ? "仅支持普通文字、数字或路径" : ""
                        }
                }
                Button(question.kind == "continue"
                       ? "按回车继续" : "确认提交") {
                    send()
                }
                .buttonStyle(.borderedProminent)
                .disabled(!valid || sending)
            }
            if !status.isEmpty {
                Text(status).font(.caption).foregroundStyle(.secondary)
            }
        }
        .padding(14)
        .background(Color.twSecondaryBackground,
                    in: RoundedRectangle(cornerRadius: 16))
        .overlay {
            RoundedRectangle(cornerRadius: 16)
                .strokeBorder(Color.orange.opacity(0.35), lineWidth: 0.7)
        }
    }

    private func send() {
        guard valid, !sending else { return }
        sending = true
        status = "提交中…"
        Task {
            do {
                try await submit(question, value)
                status = "已发送，等待画面更新"
            } catch let error as APIError {
                status = error.statusCode == 409
                    ? "画面已变化，请核对终端"
                    : error.statusCode == 403
                        ? "没有输入权限" : "未确认提交，请核对终端"
                sending = false
            } catch {
                status = "未确认提交，请核对终端"
                sending = false
            }
        }
    }
}
