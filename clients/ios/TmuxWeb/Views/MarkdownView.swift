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

var body: some View {
VStack(alignment:.leading, spacing: 6) {
ForEach(Array(MarkdownBlock.parse(text).enumerated()), id: \.offset) { _, block in
blockView(block)
}
}
.frame(maxWidth:.infinity, alignment:.leading)
}

@ViewBuilder
private func blockView(_ block: MarkdownBlock) -> some View {
switch block {
case .heading(let level, let content):
Text(InlineMarkdown.attributed(content))
.font(headingFont(level))
.textSelection(.enabled)
.padding(.top, level <= 2 ? 4 : 2)
case .paragraph(let content):
Text(InlineMarkdown.attributed(content))
.textSelection(.enabled)
.frame(maxWidth:.infinity, alignment:.leading)
case .code(let language, let code):
CodeBlockView(language: language, code: code)
case .table(let header, let rows):
TableBlockView(header: header, rows: rows)
case .listItem(let marker, let content, let indent):
HStack(alignment:.top, spacing: 6) {
Text(marker)
.font(.body.monospaced())
.foregroundStyle(.secondary)
Text(InlineMarkdown.attributed(content))
.textSelection(.enabled)
.frame(maxWidth:.infinity, alignment:.leading)
}
.padding(.leading, CGFloat(indent) * 16)
case .quote(let content):
HStack(alignment:.top, spacing: 8) {
Rectangle()
.fill(Color.secondary.opacity(0.4))
.frame(width: 3)
Text(InlineMarkdown.attributed(content))
.foregroundStyle(.secondary)
.textSelection(.enabled)
.frame(maxWidth:.infinity, alignment:.leading)
}
case .rule:
Divider()
}
}

private func headingFont(_ level: Int) -> Font {
switch level {
case 1: return.title3.weight(.bold)
case 2: return.headline
case 3: return.subheadline.weight(.semibold)
default: return.body.weight(.semibold)
}
}
}

private struct CodeBlockView: View {
let language: String?
let code: String
@State private var copied = false

var body: some View {
VStack(alignment:.leading, spacing: 0) {
HStack {
Text(language ?? "code")
.font(.caption2.monospaced())
.foregroundStyle(.secondary)
Spacer()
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
ScrollView(.horizontal, showsIndicators: false) {
Text(code)
.font(.caption.monospaced())
.textSelection(.enabled)
.padding(.horizontal, 8)
.padding(.bottom, 8)
}
}
.background(Color.secondary.opacity(0.1),
in: RoundedRectangle(cornerRadius: 8))
}
}

private struct TableBlockView: View {
let header: [String]
let rows: [[String]]

var body: some View {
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

private func cellView(_ cell: String, header: Bool) -> some View {
Text(InlineMarkdown.attributed(cell))
.font(header ? .caption.weight(.semibold) : .caption)
.padding(.horizontal, 8)
.padding(.vertical, 4)
.frame(maxWidth:.infinity, alignment:.leading)
.background(header ? Color.secondary.opacity(0.12) : Color.clear)
.overlay {
Rectangle().strokeBorder(Color.secondary.opacity(0.15))
}
}
}

// MARK: - Inline

enum InlineMarkdown {
static func attributed(_ raw: String) -> AttributedString {
let fixed = fixCJKEmphasis(raw)
return (try? AttributedString(
markdown: fixed,
options:.init(interpretedSyntax:.inlineOnlyPreservingWhitespace)))
?? AttributedString(raw)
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
case rule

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
if content.hasPrefix("[] ") {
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
