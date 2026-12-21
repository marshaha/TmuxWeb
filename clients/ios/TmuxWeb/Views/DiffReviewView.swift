import SwiftUI

// Diff review: per-hunk annotations sent back to a pane as one
// relay message. Mirrors web/assets/diff-review.js (hunks(),
// lineAnchor(), excerpt caps, 12-note batch, revision re-check
// before send, message format). The diff itself comes from the
// existing gitDiff(pane:path:); the base variant and the relay
// POST live in the extension below because APIClient+Git.swift
// has neither.

extension APIClient {
    /// GET /api/panes/{id}/git/diff?base=&path= — gitDiff(pane:path:)
    /// with an explicit comparison base (branch / ref).
    func gitDiffBase(pane: Pane, base: String?, path: String?) async throws -> GitDiff {
        var query: [URLQueryItem] = []
        if let base, !base.isEmpty {
            query.append(URLQueryItem(name: "base", value: base))
        }
        if let path, !path.isEmpty {
            query.append(URLQueryItem(name: "path", value: path))
        }
        let encoded = Self.encodePaneId(pane.id)
        return try await twSend(try twRequest(
            "/api/panes/\(encoded)/git/diff", query: query))
    }

    /// POST /api/relay/message {caller, target, text, submit:true}.
    /// Returns the server's `submitted` flag when present (nil when
    /// the response carries no such field: pasted, awaiting submit).
    @discardableResult
    func relayReviewMessage(caller: String, target: String,
                            text: String) async throws -> Bool? {
        struct RelayResult: Decodable {
            var submitted: Bool?
            var status: String?
            enum CodingKeys: String, CodingKey { case submitted, status }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                submitted = c.flexibleBool(forKey: .submitted)
                status = c.flexibleString(forKey: .status)
            }
        }
        let result: RelayResult = try await twSend(try twRequest(
            "/api/relay/message", method: "POST",
            jsonBody: ["caller": caller, "target": target,
                       "text": text, "submit": true]))
        return result.submitted
    }
}

// MARK: - patch parsing (web hunks() / lineAnchor())

struct DiffHunk: Identifiable {
    var id: Int
    var file: String
    var header: String
    var lines: [String]

    /// Split a unified patch into hunks exactly like the web
    /// hunks(): `diff --git` resets file state, `--- a/` /
    /// `+++ b/` name the file (requested path wins), an
    /// `@@ -a,b +c,d @@` line opens a hunk, everything after
    /// belongs to it until the next file / hunk header.
    static func parse(patch: String, requestedPath: String?) -> [DiffHunk] {
        var list: [DiffHunk] = []
        var file = requestedPath ?? ""
        var prior = ""
        var current: DiffHunk? = nil

        func flush() {
            if let current { list.append(current) }
            current = nil
        }

        for line in patch.components(separatedBy: "\n") {
            if line.hasPrefix("diff --git ") {
                flush()
                file = requestedPath ?? ""
                prior = ""
            } else if current == nil, line.hasPrefix("--- ") {
                prior = stripPrefix(String(line.dropFirst(4))
                    .components(separatedBy: "\t").first ?? "", "a/")
            } else if current == nil, line.hasPrefix("+++ ") {
                let next = String(line.dropFirst(4))
                    .components(separatedBy: "\t").first ?? ""
                if let requestedPath, !requestedPath.isEmpty {
                    file = requestedPath
                } else {
                    file = next == "/dev/null" ? prior : stripPrefix(next, "b/")
                }
            } else if isHunkHeader(line) {
                flush()
                current = DiffHunk(id: list.count, file: file,
                                   header: line, lines: [])
            } else if current != nil {
                current?.lines.append(line)
            }
        }
        flush()
        // Ids were assigned as list.count at open time, which is
        // already the final index; re-stamp to be safe.
        for index in list.indices { list[index].id = index }
        return list
    }

    private static func stripPrefix(_ value: String, _ prefix: String) -> String {
        value.hasPrefix(prefix) ? String(value.dropFirst(prefix.count)) : value
    }

    /// `@@ -<n>(,<n>)? +<n>(,<n>)? @@` — the web regex, by hand.
    static func isHunkHeader(_ line: String) -> Bool {
        hunkCoords(line) != nil
    }

    /// (oldStart, newStart) from an `@@ -a,b +c,d @@` header.
    static func hunkCoords(_ header: String) -> (old: Int, new: Int)? {
        // Tokens: "@@", "-a[,b]", "+c[,d]", "@@", ...
        let parts = header.split(separator: " ", omittingEmptySubsequences: true)
        guard parts.count >= 4, parts[0] == "@@", parts[3] == "@@",
              parts[1].hasPrefix("-"), parts[2].hasPrefix("+") else {
            return nil
        }
        func start(_ token: Substring) -> Int? {
            let digits = token.dropFirst().split(separator: ",").first ?? ""
            return Int(digits)
        }
        guard let old = start(parts[1]), let new = start(parts[2]) else {
            return nil
        }
        return (old, new)
    }

    /// Web lineAnchor(): file line number of lines[index], counted
    /// from the hunk header. Context/deletion lines advance the old
    /// file, context/addition lines advance the new file; the label
    /// names the side the anchored line belongs to.
    func lineAnchor(_ index: Int) -> String {
        guard let coords = Self.hunkCoords(header),
              lines.indices.contains(index) else { return header }
        var oldLine = coords.old
        var newLine = coords.new
        for previous in lines[..<index] {
            let first = previous.first
            if first == " " || first == "-" { oldLine += 1 }
            if first == " " || first == "+" { newLine += 1 }
        }
        return lines[index].hasPrefix("-")
            ? "旧文件 L\(oldLine)" : "新文件 L\(newLine)"
    }

    /// Web excerpt(): first 35 lines, capped at 2400 characters.
    var excerpt: String {
        String(lines.prefix(35).joined(separator: "\n").prefix(2400))
    }
}

/// One queued annotation. `base` / `path` remember which diff URL
/// produced it so send can re-fetch and compare revisions, like
/// the web client's per-URL revision map.
struct ReviewNote: Identifiable {
    var id = UUID()
    var file: String
    var header: String
    var excerpt: String
    var comment: String
    var revision: String
    var base: String?
    var path: String?
}

// MARK: - view

struct DiffReviewView: View {
    let client: APIClient
    let pane: Pane
    let panes: [Pane]
    /// Restrict the diff to one file (nil = whole working tree).
    var path: String? = nil
    /// Initial comparison base; editable in the view.
    var base: String? = nil

    @State private var diff: GitDiff?
    @State private var hunks: [DiffHunk] = []
    @State private var baseText: String = ""
    @State private var loading = false
    @State private var busy = false
    @State private var error: String?
    @State private var notice: String?
    @State private var notes: [ReviewNote] = []
    @State private var targetId: String = ""
    @State private var activeHunk: Int?
    @State private var anchorLine: [Int: Int] = [:]
    @State private var drafts: [Int: String] = [:]

    private var revision: String { diff?.revision ?? "" }
    private var canAnnotate: Bool { !revision.isEmpty && !busy }

    /// Target choices: the supplied panes, with this pane always
    /// present (and the default) even if the caller omitted it.
    private var targets: [Pane] {
        panes.contains(where: { $0.id == pane.id }) ? panes : [pane] + panes
    }

    var body: some View {
        List {
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            if let notice {
                Section { Text(notice).font(.callout) }
            }
            controlsSection
            if loading, diff == nil {
                Section {
                    HStack { Spacer(); ProgressView(); Spacer() }
                }
            } else if hunks.isEmpty {
                Section {
                    Text(diff == nil ? "尚未加载 diff" : "没有可审查的变更段")
                        .foregroundStyle(.secondary)
                }
            }
            ForEach(hunks) { hunk in
                hunkSection(hunk)
            }
            if !notes.isEmpty {
                notesSection
            }
        }
        .navigationTitle("代码审查")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    Task { await load() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .disabled(loading || busy)
            }
        }
        .task {
            if targetId.isEmpty { targetId = pane.id }
            if baseText.isEmpty { baseText = base ?? "" }
            if diff == nil { await load() }
        }
    }

    // MARK: sections

    private var controlsSection: some View {
        Section {
            HStack {
                Text("对比基准")
                TextField("默认（工作区）", text: $baseText)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                    .font(.body.monospaced())
                Button("重新加载") { Task { await load() } }
                    .disabled(loading || busy)
            }
            if let path, !path.isEmpty {
                LabeledContent("文件", value: path)
                    .font(.callout)
            }
            if let stat = diff?.stat, !stat.isEmpty {
                Text(stat)
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
            }
            if diff != nil, revision.isEmpty {
                Label("diff 已截断（无 revision），批注已禁用；请缩小范围（单文件或指定基准）后重试",
                      systemImage: "exclamationmark.triangle")
                    .font(.callout)
                    .foregroundStyle(.orange)
            } else if diff?.truncated == true {
                Label("diff 已截断，仅显示部分内容",
                      systemImage: "exclamationmark.triangle")
                    .font(.callout)
                    .foregroundStyle(.orange)
            }
            Picker("发送到", selection: $targetId) {
                ForEach(targets) { target in
                    Text(target.displayTitle).tag(target.id)
                }
            }
            .disabled(busy)
        } header: {
            Text(pane.displayTitle)
        }
    }

    private func hunkSection(_ hunk: DiffHunk) -> some View {
        Section {
            ScrollView(.horizontal, showsIndicators: false) {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(hunk.lines.prefix(300).enumerated()),
                            id: \.offset) { index, line in
                        lineRow(hunk: hunk, index: index, line: line)
                    }
                    if hunk.lines.count > 300 {
                        Text("… 还有 \(hunk.lines.count - 300) 行未显示")
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                            .padding(.vertical, 2)
                    }
                }
                .padding(.vertical, 4)
            }
            if activeHunk == hunk.id {
                composer(for: hunk)
            } else {
                Button {
                    activeHunk = hunk.id
                } label: {
                    Label("写批注", systemImage: "text.bubble")
                }
                .disabled(!canAnnotate)
            }
        } header: {
            Text("\(hunk.file)  \(hunk.header)")
                .font(.caption.monospaced())
                .textCase(nil)
        }
    }

    private func lineRow(hunk: DiffHunk, index: Int, line: String) -> some View {
        let selected = anchorLine[hunk.id] == index
        return Button {
            // Tap again to clear the anchor (whole-hunk excerpt).
            anchorLine[hunk.id] = selected ? nil : index
            activeHunk = hunk.id
        } label: {
            Text(line.isEmpty ? " " : line)
                .font(.caption.monospaced())
                .foregroundStyle(lineColor(line))
                .fixedSize(horizontal: true, vertical: false)
                .padding(.horizontal, 6)
                .padding(.vertical, 1)
                .background(selected ? Color.accentColor.opacity(0.25)
                                     : lineBackground(line))
        }
        .buttonStyle(.plain)
        .disabled(!canAnnotate)
    }

    private func lineColor(_ line: String) -> Color {
        if line.hasPrefix("+") { return .green }
        if line.hasPrefix("-") { return .red }
        if line.hasPrefix("@@") { return .purple }
        if line.hasPrefix("\\") { return .secondary }
        return .primary
    }

    private func lineBackground(_ line: String) -> Color {
        if line.hasPrefix("+") { return Color.green.opacity(0.10) }
        if line.hasPrefix("-") { return Color.red.opacity(0.10) }
        return Color.clear
    }

    private func composer(for hunk: DiffHunk) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if let index = anchorLine[hunk.id],
               hunk.lines.indices.contains(index) {
                Text("锚点：\(hunk.lineAnchor(index))")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                Text("未选行：批注附带本段前 35 行节选；点任意一行可锚定到该行")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            TextField("批注内容", text: draftBinding(for: hunk.id),
                      axis: .vertical)
                .lineLimit(2...6)
                .textFieldStyle(.roundedBorder)
            HStack {
                Button("加入批注列表") { addNote(hunk) }
                    .buttonStyle(.borderedProminent)
                    .disabled(!canAnnotate
                              || draft(for: hunk.id).isEmpty)
                Button("收起") { activeHunk = nil }
                    .disabled(busy)
            }
        }
        .padding(.vertical, 4)
    }

    private var notesSection: some View {
        Section {
            ForEach(Array(notes.enumerated()), id: \.element.id) { index, note in
                VStack(alignment: .leading, spacing: 2) {
                    Text("\(index + 1). \(note.file) \(note.header)")
                        .font(.caption.monospaced())
                    Text(note.comment).font(.callout)
                }
            }
            .onDelete { offsets in
                notes.remove(atOffsets: offsets)
            }
            Button {
                Task { await send() }
            } label: {
                if busy {
                    HStack { ProgressView(); Text("发送中…") }
                } else {
                    Label("发送 \(notes.count) 条批注", systemImage: "paperplane")
                }
            }
            .disabled(busy || targetId.isEmpty)
        } header: {
            Text("待发送批注（\(notes.count)/12，左滑删除）")
        }
    }

    // MARK: drafts

    private func draft(for hunkId: Int) -> String {
        (drafts[hunkId] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func draftBinding(for hunkId: Int) -> Binding<String> {
        Binding(get: { drafts[hunkId] ?? "" },
                set: { drafts[hunkId] = $0 })
    }

    // MARK: actions

    private var currentBase: String? {
        let trimmed = baseText.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    private func fetchDiff(base: String?, path: String?) async throws -> GitDiff {
        if let base {
            return try await client.gitDiffBase(pane: pane, base: base, path: path)
        }
        return try await client.gitDiff(pane: pane, path: path)
    }

    private func load() async {
        loading = true
        defer { loading = false }
        do {
            let fetched = try await fetchDiff(base: currentBase, path: path)
            diff = fetched
            hunks = DiffHunk.parse(patch: fetched.patch, requestedPath: path)
            activeHunk = nil
            anchorLine = [:]
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func addNote(_ hunk: DiffHunk) {
        let comment = draft(for: hunk.id)
        guard canAnnotate, !comment.isEmpty else { return }
        guard notes.count < 12 else {
            error = "每批最多 12 条意见"
            return
        }
        let header: String
        let excerpt: String
        if let index = anchorLine[hunk.id],
           hunk.lines.indices.contains(index) {
            header = "\(hunk.header) · \(hunk.lineAnchor(index))"
            excerpt = hunk.lines[index]
        } else {
            header = hunk.header
            excerpt = hunk.excerpt
        }
        notes.append(ReviewNote(file: hunk.file, header: header,
                                excerpt: excerpt, comment: comment,
                                revision: revision,
                                base: currentBase, path: path))
        drafts[hunk.id] = ""
        anchorLine[hunk.id] = nil
        activeHunk = nil
        error = nil
    }

    private func send() async {
        guard !busy, !notes.isEmpty, !targetId.isEmpty else { return }
        busy = true
        defer { busy = false }
        let batch = notes
        var submitting = false
        do {
            // Re-fetch each distinct diff and compare revisions,
            // like the web client: a moved diff invalidates notes.
            var revisions: [String: String] = [:]
            for note in batch {
                let key = "\(note.base ?? "")|\(note.path ?? "")"
                if revisions[key] == nil {
                    let fresh = try await fetchDiff(base: note.base, path: note.path)
                    revisions[key] = fresh.revision ?? ""
                }
                if revisions[key] != note.revision {
                    throw APIError.http(0, "\(note.file) 的 diff 已变化，请删除旧批注并重新选择")
                }
            }
            let message = "代码审查意见\n" + batch.enumerated().map { index, note in
                "\(index + 1). \(note.file) \(note.header) "
                    + "[diff \(String(note.revision.prefix(12)))]\n"
                    + "\(note.excerpt)\n意见：\(note.comment)"
            }.joined(separator: "\n\n")
            guard message.count <= 20000 else {
                throw APIError.http(0, "这批意见超过两万字，请分批发送")
            }
            submitting = true
            let submitted = try await client.relayReviewMessage(
                caller: pane.id, target: targetId, text: message)
            notes.removeFirst(min(batch.count, notes.count))
            let label = targets.first(where: { $0.id == targetId })?.displayTitle
                ?? targetId
            notice = submitted == true
                ? "已提交到 \(label)" : "已粘贴，等待提交确认"
            error = nil
        } catch {
            self.error = submitting
                ? "提交结果待核对，请先查看发送回执：\(error.localizedDescription)"
                : error.localizedDescription
        }
    }
}
