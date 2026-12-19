import SwiftUI

/// Answer sheet for a pane that is waiting on the user. Two shapes,
/// tried in order: a structured native form (provider-owned, safe to
/// answer in-app when this client is the form owner), then a
/// screen-scraped prompt menu (only verified menus from known
/// sources are tappable; the rest is read-only + terminal hint).
struct PromptCardView: View {
    let client: APIClient
    let pane: Pane
    var onAnswered: () -> Void = {}

    @Environment(\.dismiss) private var dismiss
    @State private var phase: Phase = .loading
    @State private var busy = false
    @State private var error: String?

    enum Phase {
        case loading
        case form(NativeForm)
        case notOwner
        case prompt(Prompt, screen: [String])
        case empty(screen: [String])
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if let error {
                        Text(error).font(.caption).foregroundStyle(.red)
                    }
                    content
                }
                .padding()
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .navigationTitle("待作答")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        Task { await load() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .accessibilityLabel("重新检查")
                }
            }
            .task { await load() }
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
        case .form(let form):
            NativeFormAnswerView(form: form, busy: busy) { answers in
                submit(form: form, answers: answers)
            }
        case .notOwner:
            notice("这个提问只能在终端里回答",
                   detail: "当前客户端不是该表单的 owner（capabilities.native_form 不是 owner），请切到终端页操作。")
        case .prompt(let prompt, let screen):
            PromptMenuView(prompt: prompt, screen: screen, busy: busy) { index in
                choose(prompt: prompt, index: index)
            }
        case .empty(let screen):
            notice("当前没有待作答的提问", detail: nil)
            if !screen.isEmpty {
                ScreenTailView(lines: screen)
            }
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

    private func load() async {
        phase = .loading
        error = nil
        // Native form first: structured and unambiguous when present.
        if let resp = try? await client.nativeForm(pane: pane),
           let form = resp.allForms.first, !form.questions.isEmpty {
            // Unknown capability (e.g. jumped here from needs-you with
            // a bare pane id) still tries; a known non-owner may not.
            if let owner = pane.capabilities?.nativeForm, owner != "owner" {
                phase = .notOwner
            } else {
                phase = .form(form)
            }
            return
        }
        do {
            let resp = try await client.prompt(pane: pane)
            if let prompt = resp.prompt {
                phase = .prompt(prompt, screen: resp.screen ?? [])
            } else {
                phase = .empty(screen: resp.screen ?? [])
            }
        } catch {
            self.error = error.localizedDescription
            phase = .empty(screen: [])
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
        Task {
            do {
                _ = try await client.submitNativeForm(
                    pane: pane, revision: revision, answers: answers)
                onAnswered()
                // Another form may be queued behind this one.
                await load()
                if case .empty = phase { dismiss() }
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }

    private func choose(prompt: Prompt, index: Int) {
        guard let revision = prompt.revision else {
            error = "菜单缺少 revision，请重新检查"
            return
        }
        busy = true
        error = nil
        Task {
            do {
                try await client.choose(pane: pane, index: index, key: nil, revision: revision)
                onAnswered()
                await load()
                if case .empty = phase { dismiss() }
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }
}

/// Radio / checkbox / free-text answering for one native form.
struct NativeFormAnswerView: View {
    let form: NativeForm
    let busy: Bool
    var onSubmit: ([String: (indices: [Int], other: String?)]) -> Void

    @State private var selections: [String: Set<Int>] = [:]
    @State private var otherTexts: [String: String] = [:]

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            ForEach(form.questions) { question in
                questionView(question)
            }
            Button(busy ? "提交中…" : "提交") { onSubmit(answers) }
                .buttonStyle(.borderedProminent)
                .disabled(busy || !isComplete)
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
                Button {
                    toggle(question: question, index: index)
                } label: {
                    HStack(spacing: 10) {
                        Image(systemName: icon(question: question, index: index))
                            .foregroundStyle(isSelected(question, index) ? Color.accentColor : .secondary)
                        Text(choice)
                            .foregroundStyle(.primary)
                            .multilineTextAlignment(.leading)
                        Spacer()
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(busy)
            }
            if question.other {
                TextField("其他（自由填写）", text: otherBinding(question.id), axis: .vertical)
                    .lineLimit(1...4)
                    .textFieldStyle(.roundedBorder)
            }
        }
    }

    private func icon(question: NativeFormQuestion, index: Int) -> String {
        if question.multi {
            return isSelected(question, index) ? "checkmark.square.fill" : "square"
        }
        return isSelected(question, index) ? "largecircle.fill.circle" : "circle"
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
        }
        selections[question.id] = set
    }

    private func otherBinding(_ qid: String) -> Binding<String> {
        Binding(
            get: { otherTexts[qid] ?? "" },
            set: { otherTexts[qid] = $0 }
        )
    }

    private var isComplete: Bool {
        form.questions.allSatisfy { question in
            let picked = !(selections[question.id]?.isEmpty ?? true)
            let typed = !(otherTexts[question.id] ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            return picked || (question.other && typed)
        }
    }

    private var answers: [String: (indices: [Int], other: String?)] {
        var result: [String: (indices: [Int], other: String?)] = [:]
        for question in form.questions {
            let other = (otherTexts[question.id] ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            result[question.id] = (
                indices: (selections[question.id] ?? []).sorted(),
                other: other.isEmpty ? nil : other
            )
        }
        return result
    }
}

/// Screen-scraped menu. Tappable only when the server verified it
/// and it came from a structured source; otherwise read-only.
struct PromptMenuView: View {
    let prompt: Prompt
    let screen: [String]
    let busy: Bool
    var onChoose: (Int) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let title = prompt.title, !title.isEmpty {
                Text(title).font(.headline)
            }
            if let hint = prompt.hint, !hint.isEmpty {
                Text(hint).font(.caption).foregroundStyle(.secondary)
            }
            ForEach(Array((prompt.options ?? []).enumerated()), id: \.offset) { offset, option in
                optionRow(offset: offset, option: option)
            }
            if !prompt.isAnswerable {
                Label("此菜单未经验证或为只读，请在终端里操作",
                      systemImage: "terminal")
                    .font(.caption)
                    .foregroundStyle(.orange)
                if !screen.isEmpty {
                    ScreenTailView(lines: screen)
                }
            }
        }
    }

    @ViewBuilder
    private func optionRow(offset: Int, option: PromptOption) -> some View {
        let isCursor = option.selected == true || prompt.selected == offset
        Button {
            onChoose(option.index ?? offset)
        } label: {
            HStack(spacing: 10) {
                Image(systemName: option.checked == true
                      ? "checkmark.square.fill"
                      : (isCursor ? "largecircle.fill.circle" : "circle"))
                    .foregroundStyle(isCursor ? Color.accentColor : .secondary)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(option.label ?? "选项 \(offset + 1)")
                            .foregroundStyle(.primary)
                            .multilineTextAlignment(.leading)
                        if option.recommended == true {
                            Text("推荐")
                                .font(.caption2)
                                .padding(.horizontal, 5).padding(.vertical, 1)
                                .background(.quaternary, in: Capsule())
                        }
                    }
                    if let description = option.description
                        ?? prompt.descriptions?[safe: offset],
                       !description.isEmpty {
                        Text(description).font(.caption).foregroundStyle(.secondary)
                    }
                }
                Spacer()
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(busy || !prompt.isAnswerable)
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
