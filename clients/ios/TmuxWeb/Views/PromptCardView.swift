import SwiftUI

/// Answer card for a pane waiting on the user. Two shapes, tried in
/// order: structured native form (provider-owned), then a
/// screen-scraped prompt menu (only verified menus from known
/// sources are answerable; the rest is read-only + terminal hint).
///
/// Selection model mirrors the web console: tapping an option only
/// selects it locally; nothing is sent until 确认. After a submit
/// the card follow-inspects (fresh capture) and stays up for the
/// next question, closing only when nothing is left.
///
/// `embedded: true` renders inline (no NavigationStack / toolbar)
/// for ChatView to pin above the composer; the 5-minute auto-hide
/// timer fires `onTimeout` either way.
struct PromptCardView: View {
    let client: APIClient
    let pane: Pane
    var embedded: Bool = false
    var onAnswered: () -> Void = {}
    var onTimeout: () -> Void = {}

    @Environment(\.dismiss) private var dismiss
    @State private var phase: Phase = .loading
    @State private var busy = false
    @State private var error: String?
    @State private var statusNote: String?
    @State private var formIndex = 0

    enum Phase {
        case loading
        case forms([NativeForm])
        case notOwner(String)
        case prompt(Prompt, screen: [String])
        case empty(screen: [String])
    }

    var body: some View {
        Group {
            if embedded {
                cardBody
            } else {
                NavigationStack {
                    ScrollView { cardBody.padding() }
                        .navigationTitle("待作答")
                        .navigationBarTitleDisplayMode(.inline)
                        .toolbar {
                            ToolbarItem(placement: .cancellationAction) {
                                Button("关闭") { dismiss() }
                            }
                            ToolbarItem(placement: .topBarTrailing) {
                                Button {
                                    Task { await load(fresh: true) }
                                } label: {
                                    Image(systemName: "arrow.clockwise")
                                }
                                .accessibilityLabel("重新检查")
                            }
                        }
                }
            }
        }
        .task { await load(fresh: false) }
        .task {
            // Web console auto-hides a stale card after 5 minutes;
            // the question itself stays answerable from the inbox.
            try? await Task.sleep(for: .seconds(300))
            if !Task.isCancelled { onTimeout() }
        }
    }

    private var cardBody: some View {
        VStack(alignment: .leading, spacing: 14) {
            if embedded {
                HStack {
                    Label("待作答", systemImage: "questionmark.bubble")
                        .font(.headline)
                    Spacer()
                    Button {
                        Task { await load(fresh: true) }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .accessibilityLabel("重新检查")
                }
            }
            if let statusNote {
                Label(statusNote, systemImage: "info.circle")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let error {
                Text(error).font(.caption).foregroundStyle(.red)
            }
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(embedded ? 12 : 0)
        .background(
            embedded ? Color.orange.opacity(0.08) : Color.clear,
            in: RoundedRectangle(cornerRadius: 14))
        .overlay {
            if embedded {
                RoundedRectangle(cornerRadius: 14)
                    .strokeBorder(Color.orange.opacity(0.35))
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        switch phase {
        case .loading:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("检查待作答内容…").foregroundStyle(.secondary)
            }
        case .forms(let forms):
            formsView(forms)
        case .notOwner(let owner):
            if owner == "view" {
                notice("只读提问",
                       detail: "这个提问以只读方式共享给你（capabilities.native_form = view），只能查看，不能在此作答。")
            } else {
                notice("这个提问只能在终端里回答",
                       detail: "当前客户端不是该表单的 owner（capabilities.native_form = \(owner)），请切到终端页操作。")
            }
        case .prompt(let prompt, let screen):
            PromptMenuView(prompt: prompt, screen: screen, busy: busy,
                           onConfirm: { index in
                               choose(prompt: prompt, index: index, key: nil)
                           },
                           onSwitchQuestion: { key in
                               choose(prompt: prompt, index: nil, key: key)
                           })
        case .empty(let screen):
            notice("当前没有待作答的提问", detail: nil)
            if !screen.isEmpty {
                ScreenTailView(lines: screen)
            }
        }
    }

    @ViewBuilder
    private func formsView(_ forms: [NativeForm]) -> some View {
        let index = min(formIndex, forms.count - 1)
        VStack(alignment: .leading, spacing: 12) {
            if forms.count > 1 {
                HStack(spacing: 12) {
                    Button {
                        formIndex = max(0, index - 1)
                    } label: {
                        Image(systemName: "chevron.left")
                    }
                    .disabled(index == 0)
                    Text("表单 \(index + 1) / \(forms.count)")
                        .font(.caption).foregroundStyle(.secondary)
                    Button {
                        formIndex = min(forms.count - 1, index + 1)
                    } label: {
                        Image(systemName: "chevron.right")
                    }
                    .disabled(index >= forms.count - 1)
                    Spacer()
                }
            }
            NativeFormAnswerView(form: forms[index], busy: busy) { answers in
                submit(form: forms[index], answers: answers)
            }
            .id(forms[index].revision ?? "form-\(index)")
        }
    }

    private func notice(_ title: String, detail: String?) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Label(title, systemImage: "info.circle").font(.headline)
            if let detail {
                Text(detail).font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    /// Load current question. `fresh` forces a new screen capture
    /// (follow-inspect after answering); returns true when a
    /// question is still presented.
    @discardableResult
    private func load(fresh: Bool) async -> Bool {
        error = nil
        if let resp = try? await client.nativeForm(pane: pane) {
            let forms = resp.allForms.filter { !$0.questions.isEmpty }
            if !forms.isEmpty {
                if let owner = pane.capabilities?.nativeForm, owner != "owner" {
                    phase = .notOwner(owner)
                } else {
                    formIndex = 0
                    phase = .forms(forms)
                }
                return true
            }
        }
        do {
            let resp = try await client.promptFresh(pane: pane, fresh: fresh)
            if let prompt = resp.prompt {
                phase = .prompt(prompt, screen: resp.screen ?? [])
                return true
            }
            phase = .empty(screen: resp.screen ?? [])
            return false
        } catch {
            self.error = error.localizedDescription
            phase = .empty(screen: [])
            return false
        }
    }

    private func submit(form: NativeForm,
                        answers: [String: (indices: [Int], other: String?)]) {
        guard let revision = form.revision else {
            error = "表单缺少 revision，请重新检查"
            return
        }
        busy = true
        error = nil
        statusNote = nil
        Task {
            do {
                let status = try await client.submitNativeForm(
                    pane: pane, revision: revision, answers: answers)
                switch status {
                case "resolved", "closed", nil:
                    NativeFormDraft.clear(revision: revision)
                    onAnswered()
                    statusNote = "已提交"
                    if await load(fresh: true) == false, !embedded {
                        dismiss()
                    }
                case "invalid":
                    // Keep selections; the form is still live.
                    error = "回答未被接受（invalid），请检查后重新提交"
                case "unconfirmed":
                    statusNote = "已发送，但未确认送达（unconfirmed），请稍后重新检查"
                    _ = await load(fresh: true)
                default:
                    statusNote = "提交结果：\(status ?? "未知")"
                    _ = await load(fresh: true)
                }
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }

    private func choose(prompt: Prompt, index: Int?, key: String?) {
        guard let revision = prompt.revision else {
            error = "菜单缺少 revision，请重新检查"
            return
        }
        busy = true
        error = nil
        statusNote = nil
        Task {
            do {
                try await client.choose(pane: pane, index: index, key: key,
                                        revision: revision)
                onAnswered()
                // Follow-inspect: next question stays presented.
                try? await Task.sleep(for: .milliseconds(400))
                if await load(fresh: true) == false, !embedded {
                    dismiss()
                }
            } catch {
                self.error = error.localizedDescription
                _ = await load(fresh: true)
            }
            busy = false
        }
    }
}

extension APIClient {
    /// prompt inspect with optional fresh capture (APIClient.prompt
    /// has no fresh flag; ext plumbing is module-internal).
    func promptFresh(pane: Pane, fresh: Bool) async throws -> PromptResponse {
        var query = [URLQueryItem(name: "inspect", value: "true")]
        if fresh { query.append(URLQueryItem(name: "fresh", value: "true")) }
        return try await extSend(try extRequest(
            "/api/panes/\(pane.encodedId)/prompt", query: query))
    }
}

// MARK: - native form draft persistence

/// Draft answers keyed by form revision, same as the web console:
/// reopening the same form restores selections and other-text.
enum NativeFormDraft {
    struct Entry: Codable {
        var indices: [Int]
        var other: String?
        var otherSelected: Bool
    }

    private static func key(_ revision: String) -> String {
        "native-form-draft-\(revision)"
    }

    static func load(revision: String?) -> [String: Entry] {
        guard let revision,
              let data = UserDefaults.standard.data(forKey: key(revision)),
              let decoded = try? JSONDecoder().decode([String: Entry].self, from: data)
        else { return [:] }
        return decoded
    }

    static func save(revision: String?, _ draft: [String: Entry]) {
        guard let revision,
              let data = try? JSONEncoder().encode(draft) else { return }
        UserDefaults.standard.set(data, forKey: key(revision))
    }

    static func clear(revision: String) {
        UserDefaults.standard.removeObject(forKey: key(revision))
    }
}

// MARK: - native form answering

/// Radio / checkbox / explicit-other answering for one native form.
/// "其他" is an explicit extra choice (web semantics): single-select
/// it replaces any normal choice; multi-select it may coexist.
/// The text field only expands while 其他 is selected, capped at
/// 2000 chars. Draft persists per revision.
struct NativeFormAnswerView: View {
    let form: NativeForm
    let busy: Bool
    var onSubmit: ([String: (indices: [Int], other: String?)]) -> Void

    @State private var selections: [String: Set<Int>] = [:]
    @State private var otherSelected: Set<String> = []
    @State private var otherTexts: [String: String] = [:]
    @State private var missingId: String?
    @State private var restored = false

    private var isApproval: Bool { form.kind == "approval" }

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            if let provider = form.provider {
                Text(provider + (isApproval ? " · 审批" : ""))
                    .font(.caption).foregroundStyle(.secondary)
            }
            ForEach(form.questions) { question in
                questionView(question)
                    .padding(8)
                    .background(
                        missingId == question.id
                            ? Color.red.opacity(0.08) : Color.clear,
                        in: RoundedRectangle(cornerRadius: 10))
                    .overlay {
                        if missingId == question.id {
                            RoundedRectangle(cornerRadius: 10)
                                .strokeBorder(Color.red.opacity(0.5))
                        }
                    }
            }
            if missingId != nil {
                Label("还有题目未作答，已标红", systemImage: "exclamationmark.circle")
                    .font(.caption).foregroundStyle(.red)
            }
            submitButton
        }
        .onAppear { restore() }
    }

    @ViewBuilder
    private var submitButton: some View {
        if isApproval, form.questions.count == 1,
           let question = form.questions.first, question.choices.count >= 2 {
            // Approval: explicit approve / reject actions, colored.
            HStack(spacing: 12) {
                Button(busy ? "提交中…" : "批准") {
                    submitApproval(question: question, index: 0)
                }
                .buttonStyle(.borderedProminent)
                .tint(.green)
                .disabled(busy)
                Button("拒绝") {
                    submitApproval(question: question,
                                   index: question.choices.count - 1)
                }
                .buttonStyle(.borderedProminent)
                .tint(.red)
                .disabled(busy)
            }
        } else {
            Button(busy ? "提交中…" : "确认提交") { attemptSubmit() }
                .buttonStyle(.borderedProminent)
                .disabled(busy)
        }
    }

    @ViewBuilder
    private func questionView(_ question: NativeFormQuestion) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if let title = question.title, !title.isEmpty {
                Text(title).font(.headline)
            }
            if let description = question.description, !description.isEmpty {
                Text(description).font(.caption).foregroundStyle(.secondary)
            }
            ForEach(Array(question.choices.enumerated()), id: \.offset) { index, choice in
                choiceRow(question: question,
                          label: choice,
                          selected: isSelected(question, index),
                          approvalTint: approvalTint(question: question, index: index)) {
                    toggle(question: question, index: index)
                }
            }
            if question.other && !question.choices.isEmpty {
                choiceRow(question: question,
                          label: "其他（自己填写）",
                          selected: otherSelected.contains(question.id),
                          approvalTint: nil) {
                    toggleOther(question: question)
                }
            }
            if question.other && (question.choices.isEmpty
                                  || otherSelected.contains(question.id)) {
                TextField("输入你的回答", text: otherBinding(question.id),
                          axis: .vertical)
                    .lineLimit(1...5)
                    .textFieldStyle(.roundedBorder)
                Text("\((otherTexts[question.id] ?? "").count) / 2000")
                    .font(.caption2).foregroundStyle(.secondary)
            }
        }
    }

    private func choiceRow(question: NativeFormQuestion, label: String,
                           selected: Bool, approvalTint: Color?,
                           action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: icon(question: question, selected: selected))
                    .foregroundStyle(selected ? Color.accentColor : .secondary)
                Text(label)
                    .foregroundStyle(approvalTint ?? .primary)
                    .multilineTextAlignment(.leading)
                Spacer()
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(busy)
    }

    private func approvalTint(question: NativeFormQuestion, index: Int) -> Color? {
        guard isApproval else { return nil }
        if index == 0 { return .green }
        if index == question.choices.count - 1 { return .red }
        return nil
    }

    private func icon(question: NativeFormQuestion, selected: Bool) -> String {
        if question.multi {
            return selected ? "checkmark.square.fill" : "square"
        }
        return selected ? "largecircle.fill.circle" : "circle"
    }

    private func isSelected(_ question: NativeFormQuestion, _ index: Int) -> Bool {
        selections[question.id]?.contains(index) ?? false
    }

    private func toggle(question: NativeFormQuestion, index: Int) {
        var set = selections[question.id] ?? []
        if question.multi {
            if set.contains(index) { set.remove(index) } else { set.insert(index) }
        } else {
            set = [index]
            otherSelected.remove(question.id)
        }
        selections[question.id] = set
        if missingId == question.id { missingId = nil }
        persist()
    }

    private func toggleOther(question: NativeFormQuestion) {
        if otherSelected.contains(question.id) {
            otherSelected.remove(question.id)
        } else {
            otherSelected.insert(question.id)
            if !question.multi {
                selections[question.id] = []
            }
        }
        if missingId == question.id { missingId = nil }
        persist()
    }

    private func otherBinding(_ qid: String) -> Binding<String> {
        Binding(
            get: { otherTexts[qid] ?? "" },
            set: { newValue in
                otherTexts[qid] = String(newValue.prefix(2000))
                persist()
            }
        )
    }

    private func isAnswered(_ question: NativeFormQuestion) -> Bool {
        let picked = !(selections[question.id]?.isEmpty ?? true)
        let typed = !(otherTexts[question.id] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let otherActive = question.choices.isEmpty
            || otherSelected.contains(question.id)
        return picked || (question.other && otherActive && typed)
    }

    private func attemptSubmit() {
        if let missing = form.questions.first(where: { !isAnswered($0) }) {
            missingId = missing.id
            return
        }
        missingId = nil
        onSubmit(answers)
    }

    private func submitApproval(question: NativeFormQuestion, index: Int) {
        selections[question.id] = [index]
        otherSelected.remove(question.id)
        missingId = nil
        onSubmit(answers)
    }

    private var answers: [String: (indices: [Int], other: String?)] {
        var result: [String: (indices: [Int], other: String?)] = [:]
        for question in form.questions {
            let otherActive = question.other
                && (question.choices.isEmpty || otherSelected.contains(question.id))
            let other = (otherTexts[question.id] ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            result[question.id] = (
                indices: (selections[question.id] ?? []).sorted(),
                other: otherActive && !other.isEmpty ? other : nil
            )
        }
        return result
    }

    // MARK: draft

    private func restore() {
        guard !restored else { return }
        restored = true
        let draft = NativeFormDraft.load(revision: form.revision)
        for question in form.questions {
            guard let entry = draft[question.id] else { continue }
            selections[question.id] = Set(entry.indices)
            if entry.otherSelected { otherSelected.insert(question.id) }
            if let other = entry.other { otherTexts[question.id] = other }
        }
    }

    private func persist() {
        var draft: [String: NativeFormDraft.Entry] = [:]
        for question in form.questions {
            draft[question.id] = NativeFormDraft.Entry(
                indices: (selections[question.id] ?? []).sorted(),
                other: otherTexts[question.id],
                otherSelected: otherSelected.contains(question.id))
        }
        NativeFormDraft.save(revision: form.revision, draft)
    }
}

// MARK: - prompt menu

/// Screen-scraped menu. Tap selects locally (multi kind toggles a
/// local checked set); 确认 submits. ↑↓ move the local cursor.
/// Multi-question menus switch with Tab / BTab. Answerable only
/// when verified from a known structured source.
struct PromptMenuView: View {
    let prompt: Prompt
    let screen: [String]
    let busy: Bool
    var onConfirm: (Int) -> Void
    var onSwitchQuestion: (String) -> Void = { _ in }

    @State private var cursor: Int?
    @State private var localChecked: Set<Int> = []

    private var options: [PromptOption] { prompt.options ?? [] }
    private var isMulti: Bool { prompt.kind == "multi" }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let title = prompt.title, !title.isEmpty {
                Text(title).font(.headline)
            }
            if let summary = prompt.summary, !summary.isEmpty {
                Text(summary).font(.caption).foregroundStyle(.secondary)
            }
            if let hint = prompt.hint, !hint.isEmpty {
                Text(hint).font(.caption).foregroundStyle(.secondary)
            }
            if let count = prompt.questionCount, count > 1 {
                HStack(spacing: 12) {
                    Text("多题菜单（共 \(count) 题）")
                        .font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    Button("上一题") { onSwitchQuestion("BTab") }
                        .disabled(busy || !prompt.isAnswerable)
                    Button("下一题") { onSwitchQuestion("Tab") }
                        .disabled(busy || !prompt.isAnswerable)
                }
                .font(.caption)
            }
            ForEach(Array(options.enumerated()), id: \.offset) { offset, option in
                optionRow(offset: offset, option: option)
            }
            if prompt.more == true {
                Text("还有更多选项未显示").font(.caption2).foregroundStyle(.secondary)
            }
            if let reason = prompt.blockingReason, !reason.isEmpty {
                Label(reason, systemImage: "exclamationmark.triangle")
                    .font(.caption).foregroundStyle(.orange)
            }
            if prompt.isAnswerable {
                actionBar
            } else {
                Label("此菜单未经验证或为只读，请在终端里操作",
                      systemImage: "terminal")
                    .font(.caption)
                    .foregroundStyle(.orange)
                if !screen.isEmpty {
                    ScreenTailView(lines: screen)
                }
            }
        }
        .onAppear {
            cursor = prompt.selected
                ?? options.firstIndex(where: { $0.selected == true })
            localChecked = Set(options.enumerated().compactMap { offset, option in
                let checked = option.checked ?? prompt.checked?[safe: offset]
                return checked == true ? offset : nil
            })
        }
    }

    private var actionBar: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let cursor, let option = options[safe: cursor],
               option.opensInput == true {
                Label("此选项会打开输入框，确认后请到 Chat 输入框填写并发送",
                      systemImage: "keyboard")
                    .font(.caption).foregroundStyle(.blue)
            }
            HStack(spacing: 12) {
                Button {
                    moveCursor(-1)
                } label: {
                    Image(systemName: "arrow.up")
                }
                .buttonStyle(.bordered)
                .disabled(busy || options.isEmpty)
                .accessibilityLabel("上移")
                Button {
                    moveCursor(1)
                } label: {
                    Image(systemName: "arrow.down")
                }
                .buttonStyle(.bordered)
                .disabled(busy || options.isEmpty)
                .accessibilityLabel("下移")
                Spacer()
                Button(busy ? "提交中…" : "确认") { confirm() }
                    .buttonStyle(.borderedProminent)
                    .disabled(busy || cursor == nil)
            }
        }
    }

    private func moveCursor(_ delta: Int) {
        guard !options.isEmpty else { return }
        let current = cursor ?? 0
        cursor = min(max(0, current + delta), options.count - 1)
    }

    private func confirm() {
        guard let cursor, let option = options[safe: cursor] else { return }
        onConfirm(option.index ?? cursor)
    }

    @ViewBuilder
    private func optionRow(offset: Int, option: PromptOption) -> some View {
        let isCursor = cursor == offset
        let checked = isMulti
            ? localChecked.contains(offset)
            : (option.checked ?? prompt.checked?[safe: offset]) == true
        Button {
            guard prompt.isAnswerable else { return }
            cursor = offset
            if isMulti {
                if localChecked.contains(offset) {
                    localChecked.remove(offset)
                } else {
                    localChecked.insert(offset)
                }
            }
        } label: {
            HStack(spacing: 10) {
                Image(systemName: rowIcon(checked: checked, isCursor: isCursor))
                    .foregroundStyle(isCursor ? Color.accentColor : .secondary)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        if let number = option.number {
                            Text(number).font(.caption.monospaced())
                                .foregroundStyle(.secondary)
                        }
                        Text(option.label ?? "选项 \(offset + 1)")
                            .foregroundStyle(.primary)
                            .multilineTextAlignment(.leading)
                        if option.recommended == true {
                            Text("推荐")
                                .font(.caption2)
                                .padding(.horizontal, 5).padding(.vertical, 1)
                                .background(.quaternary, in: Capsule())
                        }
                        if option.opensInput == true {
                            Image(systemName: "keyboard")
                                .font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                    if let meta = option.meta, !meta.isEmpty {
                        Text(meta).font(.caption2).foregroundStyle(.secondary)
                    }
                    if let description = option.description
                        ?? prompt.descriptions?[safe: offset],
                       !description.isEmpty {
                        Text(description).font(.caption).foregroundStyle(.secondary)
                    }
                    if option.nativeOnly == true {
                        Text("此选项只能在原生界面/终端里完成")
                            .font(.caption2).foregroundStyle(.orange)
                    }
                }
                Spacer()
            }
            .padding(8)
            .background(
                isCursor ? Color.accentColor.opacity(0.10) : Color.clear,
                in: RoundedRectangle(cornerRadius: 10))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(busy)
    }

    private func rowIcon(checked: Bool, isCursor: Bool) -> String {
        if isMulti || checked {
            return checked ? "checkmark.square.fill" : "square"
        }
        return isCursor ? "largecircle.fill.circle" : "circle"
    }
}

struct ScreenTailView: View {
    let lines: [String]

    var body: some View {
        Text(lines.joined(separator: "\n"))
            .font(.caption.monospaced())
            .foregroundStyle(.secondary)
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(10)
            .background(Color.secondary.opacity(0.06),
                        in: RoundedRectangle(cornerRadius: 10))
    }
}

extension Array {
    subscript(safe index: Int) -> Element? {
        indices.contains(index) ? self[index] : nil
    }
}
