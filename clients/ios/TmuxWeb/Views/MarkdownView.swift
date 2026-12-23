import SwiftUI
import UIKit

/// Block-level Markdown renderer for chat messages.
///
/// SwiftUI's AttributedString(markdown:) only handles inline syntax
/// well, so blocks (headings, code fences, tables, lists, quotes,
/// rules) are parsed here line by line and each block's inline
/// content goes through AttributedString. Deliberately forgiving:
/// anything unrecognized renders as a paragraph, never dropped.
struct MarkdownView: View {
let text: String
/// Chat-search pieces to mark inline (already phrase/wildcard
/// split by PaneContentSearch.highlightPieces); empty = no
/// search active. `highlightStrong` marks the message the
/// search cursor currently sits on.
var highlightPieces: [String] = []
var highlightStrong = false
/// Resolves a local (relative/absolute) image path to bytes via
/// the server; nil renders a placeholder. http(s) images load
/// directly and never hit the resolver.
var imageResolver: ((String) async -> UIImage?)? = nil
/// Narrow-cell rendering (grid workspace ~170pt): smaller type,
/// tighter spacing/indent; code and tables already scroll
/// horizontally so they never break the cell layout.
var compact = false
/// Quote the partial selection into the composer (Chat only;
/// nil elsewhere = system copy menu only). Declared last so
/// FilesView's trailing closure still binds imageResolver;
/// call sites pass imageResolver before onQuote.
var onQuote: ((String) -> Void)? = nil

var body: some View {
if text.count > 65536 {
// Web huge-message guard: plain text, no Markdown tree.
SelectableText(attributed: AttributedString(text),
               font: .systemFont(ofSize: compact ? 12 : 15.5),
               lineSpacing: compact ? 1.5 : 3, onQuote: onQuote)
.frame(maxWidth:.infinity, alignment:.leading)
} else {
VStack(alignment:.leading, spacing: compact ? 3 : 5) {
ForEach(Array(MarkdownBlock.cachedParse(text).enumerated()), id: \.offset) { _, block in
blockView(block)
}
}
.frame(maxWidth:.infinity, alignment:.leading)
.font(.system(size: compact ? 12 : 15.5))
.lineSpacing(compact ? 1.5 : 3)
}
}

@ViewBuilder
private func blockView(_ block: MarkdownBlock) -> some View {
switch block {
case .heading(let level, let content):
SelectableText(attributed: inline(content),
               font: headingUIFont(level),
               lineSpacing: compact ? 1.5 : 3, onQuote: onQuote)
.padding(.top, level <= 2 ? 4 : 2)
case .paragraph(let content):
SelectableText(attributed: inline(content),
               font: .systemFont(ofSize: compact ? 12 : 15.5),
               lineSpacing: compact ? 1.5 : 3, onQuote: onQuote)
.frame(maxWidth:.infinity, alignment:.leading)
case .code(let language, let code):
CodeBlockView(language: language, code: code,
              highlightPieces: highlightPieces,
              highlightStrong: highlightStrong,
              compact: compact, onQuote: onQuote)
case .image(let alt, let source):
MarkdownImageView(alt: alt, source: source, resolver: imageResolver)
case .table(let header, let rows):
TableBlockView(header: header, rows: rows,
               highlightPieces: highlightPieces,
               highlightStrong: highlightStrong,
               compact: compact)
case .listItem(let marker, let content, let indent):
HStack(alignment:.top, spacing: 6) {
Text(marker)
.font(.system(size: compact ? 11 : 14).monospaced())
.foregroundStyle(.secondary)
SelectableText(attributed: inline(content),
               font: .systemFont(ofSize: compact ? 12 : 15.5),
               lineSpacing: compact ? 1.5 : 3, onQuote: onQuote)
.frame(maxWidth:.infinity, alignment:.leading)
}
.padding(.leading, CGFloat(indent) * (compact ? 10 : 16))
case .quote(let content):
HStack(alignment:.top, spacing: 8) {
Rectangle()
.fill(Color.secondary.opacity(0.4))
.frame(width: 3)
SelectableText(attributed: inline(content),
               font: .systemFont(ofSize: compact ? 12 : 15.5),
               textColor: .secondaryLabel,
               lineSpacing: compact ? 1.5 : 3, onQuote: onQuote)
.frame(maxWidth:.infinity, alignment:.leading)
}
case .rule:
Divider()
}
}

private func inline(_ content: String) -> AttributedString {
InlineMarkdown.attributed(content, highlight: highlightPieces,
                          strong: highlightStrong)
}

private func headingUIFont(_ level: Int) -> UIFont {
if compact {
switch level {
case 1: return .systemFont(ofSize: 15, weight: .semibold)
case 2: return .systemFont(ofSize: 13.5, weight: .semibold)
default: return .systemFont(ofSize: 12.5, weight: .semibold)
}
}
switch level {
case 1: return .systemFont(ofSize: 20, weight: .semibold)
case 2: return .systemFont(ofSize: 17, weight: .semibold)
case 3: return .systemFont(ofSize: 15, weight: .semibold)
default: return .systemFont(ofSize: 15.5, weight: .semibold)
}
}

private func headingFont(_ level: Int) -> Font {
if compact {
switch level {
case 1: return.system(size: 15, weight: .semibold)
case 2: return.system(size: 13.5, weight: .semibold)
default: return.system(size: 12.5, weight: .semibold)
}
}
switch level {
case 1: return.title3.weight(.semibold)
case 2: return.system(size: 17, weight: .semibold)
case 3: return.subheadline.weight(.semibold)
default: return.body.weight(.semibold)
}
}
}

private struct CodeBlockView: View {
let language: String?
let code: String
var highlightPieces: [String] = []
var highlightStrong = false
var compact = false
var onQuote: ((String) -> Void)? = nil
@State private var copied = false
@State private var showSource = false
@State private var mermaidFailed = false

private var isMermaid: Bool { language == "mermaid" }
private var showDiagram: Bool { isMermaid && !showSource && !mermaidFailed }

var body: some View {
VStack(alignment:.leading, spacing: 0) {
HStack {
Text(isMermaid ? (mermaidFailed ? "mermaid 图表（渲染失败，显示源码）" : "mermaid 图表") : (language ?? "code"))
.font(.caption2.monospaced())
.foregroundStyle(.secondary)
Spacer()
if isMermaid && !mermaidFailed {
Button {
showSource.toggle()
} label: {
Label(showSource ? "图表" : "源码",
systemImage: showSource ? "chart.bar" : "chevron.left.forwardslash.chevron.right")
.font(.caption2)
}
}
Button {
UIPasteboard.general.string = code
copied = true
} label: {
Label(copied ? "已复制" : "复制",
systemImage: copied ? "checkmark" : "doc.on.doc")
.font(.caption2)
}
}
.padding(.horizontal, 8)
.padding(.vertical, 4)
if showDiagram {
MermaidView(code: code, failed: $mermaidFailed)
.padding(.horizontal, 8)
.padding(.bottom, 8)
} else {
ScrollView(.horizontal, showsIndicators: false) {
SelectableText(
attributed: InlineMarkdown.applyingHighlight(
to: CodeHighlighter.highlighted(code, language: language),
pieces: highlightPieces, strong: highlightStrong),
font: .monospacedSystemFont(ofSize: compact ? 10.5 : 12,
                             weight: .regular),
lineSpacing: 1, wraps: false, onQuote: onQuote)
.fixedSize(horizontal: true, vertical: false)
.padding(.horizontal, compact ? 6 : 8)
.padding(.bottom, 8)
}
}
}
.background(Color.twTertiaryFill,
in: RoundedRectangle(cornerRadius: 8))
}
}

private struct TableBlockView: View {
let header: [String]
let rows: [[String]]
var highlightPieces: [String] = []
var highlightStrong = false
var compact = false
@State private var copied = false

var body: some View {
VStack(alignment:.trailing, spacing: 4) {
Button {
let tsv = ([header] + rows).map { $0.joined(separator: "\t") }
.joined(separator: "\n")
UIPasteboard.general.string = tsv
copied = true
} label: {
Label(copied ? "已复制" : "复制 TSV",
systemImage: copied ? "checkmark" : "doc.on.doc")
.font(.caption2)
}
ScrollView(.horizontal, showsIndicators: false) {
Grid(alignment:.leading, horizontalSpacing: 0, verticalSpacing: 0) {
GridRow {
ForEach(Array(header.enumerated()), id: \.offset) { _, cell in
cellView(cell, header: true)
}
}
ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
GridRow {
ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
cellView(cell, header: false)
}
}
}
}
.overlay {
RoundedRectangle(cornerRadius: 6)
.strokeBorder(Color.secondary.opacity(0.3))
}
}
}
}

private func cellView(_ cell: String, header: Bool) -> some View {
Text(InlineMarkdown.attributed(cell, highlight: highlightPieces,
                               strong: highlightStrong))
// Partial selection like every other Markdown text
// block (heading/paragraph/list/quote/code); the
// 复制 TSV button above still copies the whole table.
.textSelection(.enabled)
.font(header ? Font.system(size: compact ? 10.5 : 12, weight: .semibold)
      : Font.system(size: compact ? 10.5 : 12))
.padding(.horizontal, compact ? 5 : 8)
.padding(.vertical, compact ? 3 : 4)
.frame(maxWidth:.infinity, alignment:.leading)
.background(header ? Color.secondary.opacity(0.12) : Color.clear)
.overlay {
Rectangle().strokeBorder(Color.secondary.opacity(0.15))
}
}
}

// MARK: - Inline

enum InlineMarkdown {
// Inline parse cache: AttributedString(markdown:) per block
// per body render was a typing-lag hot spot (draft keystrokes
// and poll churn re-render the tail window). Keyed by content
// hash+length+highlight, like MarkdownBlock.cachedParse.
private static var cache: [String: AttributedString] = [:]
private static let cacheLock = NSLock()

static func attributed(_ raw: String,
                       highlight pieces: [String] = [],
                       strong: Bool = false) -> AttributedString {
let key = "\(raw.hashValue)-\(raw.count)-\(pieces.joined(separator: "\u{1}"))-\(strong)"
cacheLock.lock()
let hit = cache[key]
cacheLock.unlock()
if let hit { return hit }
let fixed = fixCJKEmphasis(raw)
let base = (try? AttributedString(
markdown: fixed,
options:.init(interpretedSyntax:.inlineOnlyPreservingWhitespace)))
?? AttributedString(raw)
let result = applyingHighlight(to: base, pieces: pieces, strong: strong)
cacheLock.lock()
if cache.count > 600 { cache.removeAll() }
cache[key] = result
cacheLock.unlock()
return result
}

/// Mark every occurrence of each search piece in the rendered
/// text (case-insensitive; pieces arrive phrase/wildcard split
/// and lowercased from PaneContentSearch.highlightPieces, so
/// multi-word AND, "quoted phrases" and `*` terms highlight
/// exactly what the unified search matched). Yellow ground +
/// black ink in both schemes — the conventional <mark> look,
/// readable on the dark bubble where primary-on-yellow is not.
/// The cursor message (`strong`) gets the deeper ground.
static func applyingHighlight(to base: AttributedString,
pieces: [String],
strong: Bool) -> AttributedString {
let needles = pieces.map { $0.lowercased() }.filter { !$0.isEmpty }
guard !needles.isEmpty else { return base }
var result = base
let plain = String(result.characters)
for needle in needles {
// Variant-aware: searching 后台 marks 後臺 original glyphs.
for range in PaneContentSearch.ranges(of: needle, in: plain) {
let offset = plain.distance(
from: plain.startIndex, to: range.lowerBound)
let length = plain.distance(
from: range.lowerBound, to: range.upperBound)
let start = result.index(
result.startIndex, offsetByCharacters: offset)
let end = result.index(start, offsetByCharacters: length)
result[start..<end].backgroundColor =
Color.yellow.opacity(strong ? 0.55 : 0.38)
result[start..<end].foregroundColor = .black
}
}
return result
}

/// CommonMark flanking rules make `**中文**，` / `。**中文**`
/// fail to parse as emphasis when CJK text touches punctuation.
/// Insert a zero-width space outside the markers so the parser
/// sees a word boundary; invisible in rendering.
static func fixCJKEmphasis(_ text: String) -> String {
guard text.contains("**") || text.contains("__") else { return text}
var out = ""
let chars = Array(text)
var i = 0
while i < chars.count {
if i + 1 < chars.count,
(chars[i] == "*" && chars[i + 1] == "*") ||
(chars[i] == "_" && chars[i + 1] == "_") {
// Opening marker right after CJK punctuation, or
// closing marker right before it: pad outside.
let prev = out.last
let next: Character? = i + 2 < chars.count ? chars[i + 2] : nil
if let prev, isCJKPunctuation(prev) {
out.append("\u{200B}")
}
out.append(chars[i]); out.append(chars[i + 1])
if let next, isCJKPunctuation(next) {
out.append("\u{200B}")
}
i += 2
} else {
out.append(chars[i])
i += 1
}
}
return out
}

private static func isCJKPunctuation(_ c: Character) -> Bool {
"，。、；：？！·…—「」『』《》〈〉（）".contains(c)
}
}

// MARK: - Block parsing

enum MarkdownBlock {
case heading(level: Int, content: String)
case paragraph(String)
case code(language: String?, code: String)
case table(header: [String], rows: [[String]])
case listItem(marker: String, content: String, indent: Int)
case quote(String)
case image(alt: String, source: String)
case rule

/// Parse cache: body re-renders on scroll/keyboard/poll churn
/// must not re-parse every message. Keyed by content hash+len.
private static var cache: [String: [MarkdownBlock]] = [:]
private static let cacheLock = NSLock()

static func cachedParse(_ text: String) -> [MarkdownBlock] {
let key = "\(text.hashValue)-\(text.count)"
cacheLock.lock()
let hit = cache[key]
cacheLock.unlock()
if let hit { return hit }
let parsed = parse(text)
cacheLock.lock()
if cache.count > 300 { cache.removeAll() }
cache[key] = parsed
cacheLock.unlock()
return parsed
}

static func parse(_ text: String) -> [MarkdownBlock] {
var blocks: [MarkdownBlock] = []
let lines = text.components(separatedBy: "\n")
var i = 0
var paragraph: [String] = []

func flushParagraph() {
let joined = paragraph.joined(separator: "\n")
.trimmingCharacters(in:.whitespacesAndNewlines)
if !joined.isEmpty { blocks.append(.paragraph(joined))}
paragraph = []
}

while i < lines.count {
let line = lines[i]
let trimmed = line.trimmingCharacters(in:.whitespaces)

// Code fence.
if trimmed.hasPrefix("```") {
flushParagraph()
let lang = String(trimmed.dropFirst(3))
.trimmingCharacters(in:.whitespaces)
var code: [String] = []
i += 1
while i < lines.count &&
!lines[i].trimmingCharacters(in:.whitespaces).hasPrefix("```") {
code.append(lines[i])
i += 1
}
i += 1 // closing fence (or EOF)
blocks.append(.code(language: lang.isEmpty ? nil : lang,
code: code.joined(separator: "\n")))
continue
}

// Table: header row + separator row of dashes.
if trimmed.hasPrefix("|"), i + 1 < lines.count,
isTableSeparator(lines[i + 1]) {
flushParagraph()
let header = splitRow(trimmed)
var rows: [[String]] = []
i += 2
while i < lines.count {
let row = lines[i].trimmingCharacters(in:.whitespaces)
guard row.hasPrefix("|") else { break}
var cells = splitRow(row)
while cells.count < header.count { cells.append("")}
rows.append(Array(cells.prefix(header.count)))
i += 1
}
blocks.append(.table(header: header, rows: rows))
continue
}

// Standalone image line: ![alt](src)
if let image = parseImageLine(trimmed) {
flushParagraph()
blocks.append(image)
i += 1
continue
}

if trimmed.isEmpty {
flushParagraph()
i += 1
continue
}

// Heading.
if let heading = parseHeading(trimmed) {
flushParagraph()
blocks.append(heading)
i += 1
continue
}

// Rule.
if trimmed == "---" || trimmed == "***" || trimmed == "___" {
flushParagraph()
blocks.append(.rule)
i += 1
continue
}

// Quote (consecutive lines merge).
if trimmed.hasPrefix(">") {
flushParagraph()
var quoted: [String] = []
while i < lines.count {
let q = lines[i].trimmingCharacters(in:.whitespaces)
guard q.hasPrefix(">") else { break}
quoted.append(String(q.dropFirst())
.trimmingCharacters(in:.whitespaces))
i += 1
}
blocks.append(.quote(quoted.joined(separator: "\n")))
continue
}

// List item.
if let item = parseListItem(line) {
flushParagraph()
blocks.append(item)
i += 1
continue
}

paragraph.append(line)
i += 1
}
flushParagraph()
return blocks.isEmpty ? [.paragraph(text)] : blocks
}

private static func parseImageLine(_ trimmed: String) -> MarkdownBlock? {
guard trimmed.hasPrefix("!["), trimmed.hasSuffix(")") else { return nil }
guard let close = trimmed.range(of: "](") else { return nil }
let alt = String(trimmed[trimmed.index(trimmed.startIndex, offsetBy: 2)..<close.lowerBound])
var source = String(trimmed[close.upperBound..<trimmed.index(before: trimmed.endIndex)])
// Drop optional "title" part: ![alt](src "title")
if let space = source.firstIndex(of: " ") {
source = String(source[..<space])
}
source = source.trimmingCharacters(in: CharacterSet(charactersIn: "<>"))
guard !source.isEmpty else { return nil }
return .image(alt: alt, source: source)
}

private static func parseHeading(_ trimmed: String) -> MarkdownBlock? {
var level = 0
for c in trimmed {
if c == "#" { level += 1} else { break}
}
guard (1...6).contains(level) else { return nil}
let rest = trimmed.dropFirst(level)
guard rest.hasPrefix(" ") else { return nil}
return.heading(level: level,
content: rest.trimmingCharacters(in:.whitespaces))
}

private static func parseListItem(_ line: String) -> MarkdownBlock? {
let indentSpaces = line.prefix(while: { $0 == " "}).count
let indent = indentSpaces / 2
let trimmed = line.trimmingCharacters(in:.whitespaces)
for marker in ["- ", "* ", "+ "] where trimmed.hasPrefix(marker) {
var content = String(trimmed.dropFirst(2))
var bullet = "•"
// Task list checkboxes.
if content.hasPrefix("[ ] ") {
bullet = "☐"; content = String(content.dropFirst(4))
} else if content.hasPrefix("[x] ") || content.hasPrefix("[X] ") {
bullet = "☑"; content = String(content.dropFirst(4))
}
return.listItem(marker: bullet, content: content, indent: indent)
}
// Ordered: "1. " / "2) "
let digits = trimmed.prefix(while: { $0.isNumber})
if !digits.isEmpty, digits.count <= 3 {
let rest = trimmed.dropFirst(digits.count)
if rest.hasPrefix(". ") || rest.hasPrefix(") ") {
return.listItem(marker: "\(digits).",
content: String(rest.dropFirst(2)),
indent: indent)
}
}
return nil
}

private static func isTableSeparator(_ line: String) -> Bool {
let trimmed = line.trimmingCharacters(in:.whitespaces)
guard trimmed.hasPrefix("|"), trimmed.contains("-") else { return false}
return trimmed.allSatisfy { "|-: ".contains($0)}
}

private static func splitRow(_ row: String) -> [String] {
var s = row
if s.hasPrefix("|") { s = String(s.dropFirst())}
if s.hasSuffix("|") { s = String(s.dropLast())}
return s.components(separatedBy: "|")
.map { $0.trimmingCharacters(in:.whitespaces)}
}
}


// MARK: - Markdown image

private struct MarkdownImageView: View {
let alt: String
let source: String
var resolver: ((String) async -> UIImage?)? = nil
@State private var localImage: UIImage?
@State private var failed = false
@State private var showFull = false

var body: some View {
Group {
if let localImage {
Image(uiImage: localImage)
.resizable()
.scaledToFit()
.clipShape(RoundedRectangle(cornerRadius: 10))
.contentShape(Rectangle())
.onTapGesture { showFull = true }
.accessibilityLabel(alt.isEmpty ? "图片，点击放大" : alt)
.contextMenu {
if let data = localImage.pngData() {
ShareLink(item: data,
          preview: SharePreview(alt.isEmpty ? "图片" : alt,
                                image: Image(uiImage: localImage))) {
Label("分享 / 保存", systemImage: "square.and.arrow.up")
}
}
}
} else if failed {
placeholder
} else {
ProgressView().frame(maxWidth:.infinity, minHeight: 80)
}
}
.frame(maxWidth:.infinity, alignment:.leading)
.task { await load() }
.fullScreenCover(isPresented: $showFull) {
if let localImage {
FullScreenImageView(image: localImage,
                    title: alt.isEmpty ? (source as NSString).lastPathComponent : alt)
}
}
}

private func load() async {
if source.hasPrefix("http://") || source.hasPrefix("https://") {
if let url = URL(string: source),
   let (data, _) = try? await URLSession.shared.data(from: url),
   let image = ImageDecode.downsampled(data) {
localImage = image
} else {
failed = true
}
return
}
if let resolver, let image = await resolver(source) {
localImage = image
} else {
failed = true
}
}

private var placeholder: some View {
Label(alt.isEmpty ? source : alt, systemImage: "photo")
.font(.caption)
.foregroundStyle(.secondary)
.padding(8)
.frame(maxWidth:.infinity, alignment:.leading)
.background(Color.twTertiaryFill,
in: RoundedRectangle(cornerRadius: 8))
}
}

// MARK: - Simple code highlighting

/// Lightweight tokenizer: comments, strings, numbers and a shared
/// keyword set get colors; everything else stays primary. Not a
/// real parser — good enough for chat code blocks.
enum CodeHighlighter {
private static let keywords: Set<String> = [
"func", "let", "var", "if", "else", "for", "while", "return",
"class", "struct", "enum", "import", "from", "def", "async",
"await", "try", "catch", "throw", "throws", "guard", "switch",
"case", "break", "continue", "in", "of", "new", "public",
"private", "static", "const", "fn", "impl", "match", "pub",
"void", "int", "bool", "true", "false", "nil", "null", "None",
"True", "False", "self", "this", "extends", "interface",
"package", "go", "defer", "select", "type", "where",
]

private static var cache: [String: AttributedString] = [:]
private static let cacheLock = NSLock()

static func highlighted(_ code: String, language: String?) -> AttributedString {
let key = "\(code.hashValue)-\(code.count)-\(language ?? "")"
cacheLock.lock()
let hit = cache[key]
cacheLock.unlock()
if let hit { return hit }
var result = AttributedString()
for (index, line) in code.components(separatedBy: "\n").enumerated() {
if index > 0 { result += AttributedString("\n") }
result += highlightedLine(line)
}
cacheLock.lock()
if cache.count > 200 { cache.removeAll() }
cache[key] = result
cacheLock.unlock()
return result
}

private static func highlightedLine(_ line: String) -> AttributedString {
var result = AttributedString()
let chars = Array(line)
var i = 0
func append(_ text: String, color: Color?) {
var part = AttributedString(text)
if let color { part.foregroundColor = color }
result += part
}
while i < chars.count {
let c = chars[i]
// Line comments: // or # (not inside strings, handled by order)
if (c == "/" && i + 1 < chars.count && chars[i + 1] == "/") || c == "#" {
append(String(chars[i...]), color: .secondary)
return result
}
// Strings
if c == "\"" || c == "'" || c == "`" {
var j = i + 1
while j < chars.count && chars[j] != c {
if chars[j] == "\\" { j += 1 }
j += 1
}
let end = min(j + 1, chars.count)
append(String(chars[i..<end]), color: .orange)
i = end
continue
}
// Numbers
if c.isNumber {
var j = i
while j < chars.count && (chars[j].isNumber || chars[j] == "." || chars[j] == "_") { j += 1 }
append(String(chars[i..<j]), color: .purple)
i = j
continue
}
// Identifiers / keywords
if c.isLetter || c == "_" {
var j = i
while j < chars.count && (chars[j].isLetter || chars[j].isNumber || chars[j] == "_") { j += 1 }
let word = String(chars[i..<j])
append(word, color: keywords.contains(word) ? .blue : nil)
i = j
continue
}
append(String(c), color: nil)
i += 1
}
return result
}
}


// MARK: - Partial selection (copy / quote)

/// Read-only UITextView: SwiftUI textSelection cannot read the
/// selection or add edit-menu items, so 选中若干单词复制/引用
/// needs UIKit. System copy stays; 引用 appends to the composer
/// via onQuote. Selection is per block (a paragraph / list item
/// / code block), matching the request.
struct SelectableText: UIViewRepresentable {
    let attributed: AttributedString
    var font: UIFont = .systemFont(ofSize: 15.5)
    var textColor: UIColor = .label
    var lineSpacing: CGFloat = 3
    var wraps = true
    var onQuote: ((String) -> Void)? = nil

    func makeUIView(context: Context) -> UITextView {
        let tv = UITextView()
        tv.isEditable = false
        tv.isSelectable = true
        tv.isScrollEnabled = false
        tv.backgroundColor = .clear
        tv.textContainerInset = .zero
        tv.textContainer.lineFragmentPadding = 0
        tv.delegate = context.coordinator
        tv.setContentCompressionResistancePriority(
            .defaultLow, for: .horizontal)
        return tv
    }

    func updateUIView(_ tv: UITextView, context: Context) {
        context.coordinator.onQuote = onQuote
        // Skip the NSAttributedString rebuild + full equality
        // compare when nothing render-relevant changed: body
        // re-renders (typing, poll, keyboard) used to redo this
        // for every block of every tail message. Re-assigning
        // would also clear an in-progress selection.
        let coord = context.coordinator
        let styleKey = "\(font.fontName)-\(font.pointSize)-\(textColor)-\(lineSpacing)"
        if coord.lastAttributed != attributed
            || coord.lastStyleKey != styleKey {
            coord.lastAttributed = attributed
            coord.lastStyleKey = styleKey
            tv.attributedText = Self.nsAttributed(
                attributed, font: font, color: textColor,
                lineSpacing: lineSpacing)
        }
        tv.textContainer.lineBreakMode = wraps ? .byWordWrapping : .byClipping
        tv.textContainer.widthTracksTextView = wraps
    }

    func sizeThatFits(_ proposal: ProposedViewSize,
                      uiView: UITextView,
                      context: Context) -> CGSize? {
        let width = wraps ? (proposal.width ?? 320)
            : CGFloat.greatestFiniteMagnitude
        let size = uiView.sizeThatFits(
            CGSize(width: width, height: .greatestFiniteMagnitude))
        return CGSize(width: wraps ? width : ceil(size.width),
                      height: ceil(size.height))
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    final class Coordinator: NSObject, UITextViewDelegate {
        var onQuote: ((String) -> Void)?
        var lastAttributed: AttributedString?
        var lastStyleKey = ""

        func textView(_ textView: UITextView,
                      editMenuForTextIn range: NSRange,
                      suggestedActions: [UIMenuElement]) -> UIMenu? {
            let selected = (textView.text as NSString)
                .substring(with: range)
            guard let onQuote, !selected.isEmpty else {
                return UIMenu(children: suggestedActions)
            }
            let quote = UIAction(
                title: "引用",
                image: UIImage(systemName: "quote.bubble")) { _ in
                onQuote(selected)
            }
            return UIMenu(children: suggestedActions + [quote])
        }
    }

    /// AttributedString → NSAttributedString preserving inline
    /// intent (bold/italic/code/strike), link, and SwiftUI
    /// foreground/background colours where set.
    static func nsAttributed(_ attr: AttributedString, font: UIFont,
                             color: UIColor,
                             lineSpacing: CGFloat) -> NSAttributedString {
        let out = NSMutableAttributedString()
        let paragraph = NSMutableParagraphStyle()
        paragraph.lineSpacing = lineSpacing
        for run in attr.runs {
            let text = String(attr[run.range].characters)
            var attrs: [NSAttributedString.Key: Any] = [
                .font: font, .foregroundColor: color,
                .paragraphStyle: paragraph,
            ]
            if let intent = run.inlinePresentationIntent {
                var traits = font.fontDescriptor.symbolicTraits
                if intent.contains(.stronglyEmphasized) {
                    traits.insert(.traitBold)
                }
                if intent.contains(.emphasized) {
                    traits.insert(.traitItalic)
                }
                if intent.contains(.code) {
                    attrs[.font] = UIFont.monospacedSystemFont(
                        ofSize: font.pointSize - 1, weight: .regular)
                    attrs[.backgroundColor] = UIColor.tertiarySystemFill
                } else if let desc = font.fontDescriptor
                    .withSymbolicTraits(traits) {
                    attrs[.font] = UIFont(descriptor: desc,
                                          size: font.pointSize)
                }
                if intent.contains(.strikethrough) {
                    attrs[.strikethroughStyle] =
                        NSUnderlineStyle.single.rawValue
                }
            } else if run.font != nil {
                // Shell command bin/op runs carry a bold mono font.
                attrs[.font] = UIFont.monospacedSystemFont(
                    ofSize: font.pointSize, weight: .bold)
            }
            if let fg = run.foregroundColor {
                attrs[.foregroundColor] = UIColor(fg)
            }
            if let bg = run.backgroundColor {
                attrs[.backgroundColor] = UIColor(bg)
            }
            if let link = run.link {
                attrs[.link] = link
            }
            out.append(NSAttributedString(string: text, attributes: attrs))
        }
        return out
    }
}
