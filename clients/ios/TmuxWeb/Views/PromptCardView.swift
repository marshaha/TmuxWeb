import SwiftUI

/// Answer card for a pane waiting on the user, mirroring the web
/// console's operability grading (prompt-card.js / native-form.js /
/// terminal-selection.js, server 0.113.1–0.117) instead of treating
/// everything unverified or read-only as terminal-only:
///
/// 1. Native form (provider-owned) — submit by revision; a Codex
///    command approval also gets the ephemeral "remember prefix"
///    row (prefix_choice, confirmed via verified position) and an
///    explicit Y/P/Esc direct-key button.
/// 2. Hook-verified menu — POST /prompt/choose {index|Tab/BTab,
///    revision} (payload unchanged through 0.117).
/// 3. Verified position ticket — Codex command approval
///    (`position.confirm_cache` + command_revision ==
///    screen_revision) and confirmable harness cursor menus
///    (`navigation.confirm_cache`) confirm via POST /position;
///    the owner re-verifies every step server-side.
/// 4. Unverified Codex approval (incl. screen notice) — no choose,
///    but an explicit one-key shortcut: Y = approve once,
///    P = remember prefix, Esc = reject (never n). The button
///    names the key; a fresh inspect must still show the same
///    revision before the key is sent, unless reads are
///    transiently down (0.117 outage path).
/// 5. Sync-only navigation ticket — selection syncs into the
///    terminal via /position; final confirm stays in terminal.
/// 6. Truly read-only (view capability, generic notices,
///    follow-ups, no ticket) — display only + terminal hint.
///
/// Selection is always local first; nothing is sent until the
/// confirm button. After a submit the card follow-inspects
/// (bounded retries) and stays up for the next question.
/// Transient read failures keep the card and the draft, pause
/// verified submits, and keep the shortcut path open; a manual
/// recheck recovers. No polling: loads happen on appear, manual
/// refresh, and follow-inspect only. Verified/actionable cards
/// do not auto-hide after 5 minutes (0.113.1); only passive
/// notices do.
///
/// `embedded: true` renders the solid inline card for ChatView to
/// pin above the composer; the default sheet shape is unchanged
/// for the NeedsYou / Chat "检查待作答" entry points.
struct PromptCardView: View {
    let client: APIClient
    let pane: Pane
    var embedded: Bool = false
    /// Opens the live terminal for sync-only / read-only cards.
    /// Optional: without it those cards show a hint instead of a
    /// dead button.
    var onOpenTerminal: (() -> Void)?
    var onAnswered: () -> Void = {}
    var onTimeout: () -> Void = {}

    /// Original initializer, unchanged so existing sheet call
    /// sites (incl. trailing-closure form) bind as before.
    init(client: APIClient, pane: Pane, embedded: Bool = false,
         onAnswered: @escaping () -> Void = {},
         onTimeout: @escaping () -> Void = {}) {
        self.client = client
        self.pane = pane
        self.embedded = embedded
        self.onOpenTerminal = nil
        self.onAnswered = onAnswered
        self.onTimeout = onTimeout
    }

    /// Embedded initializer with a terminal hand-off for
    /// sync-only / read-only cards.
    init(client: APIClient, pane: Pane, embedded: Bool,
         onOpenTerminal: @escaping () -> Void,
         onAnswered: @escaping () -> Void = {},
         onTimeout: @escaping () -> Void = {}) {
        self.client = client
        self.pane = pane
        self.embedded = embedded
        self.onOpenTerminal = onOpenTerminal
        self.onAnswered = onAnswered
        self.onTimeout = onTimeout
    }

    @Environment(\.dismiss) private var dismiss
    @State private var phase: Phase = .loading
    @State private var busy = false
    @State private var error: String?
    @State private var statusNote: String?
    @State private var formIndex = 0
    /// Prompt read interrupted: keep card + selection, pause
    /// verified submits, shortcut stays available (web
    /// pauseApproval).
    @State private var suspended = false
    /// Native-form read interrupted / unavailable: same idea
    /// (web native-form pause).
    @State private var formPaused = false
    /// Revisions whose submit outcome is unknown; never resend.
    @State private var uncertainRevisions: Set<String> = []
    /// Revision just submitted; its confirm buttons stay disabled
    /// until the card changes or the user manually rechecks.
    @State private var submittedRevision: String?
    @State private var prefixChoice: PromptPrefixChoice?
    @State private var prefixRevision: String?
    @State private var loadGeneration = 0

    enum Phase {
        case loading
        case forms([NativeForm])
        case notOwner(String)
        case prompt(Prompt, screen: [String])
        case empty(screen: [String])
    }

    /// Web canUseTerminal, minus the `position` capability the
    /// iOS Pane model does not decode yet: a view-only share or a
    /// pane without terminal input must not get shortcut keys.
    /// (Server-side, position tickets are only issued when the
    /// pane is writable, so grading stays safe without it.)
    private var canUseTerminal: Bool {
        pane.hasTerminal && pane.capabilities?.nativeForm != "view"
    }

    private var currentPrompt: Prompt? {
        if case .prompt(let prompt, _) = phase { return prompt }
        return nil
    }

    private var currentForms: [NativeForm]? {
        if case .forms(let forms) = phase { return forms }
        return nil
    }

    private var currentRevision: String? {
        currentPrompt?.revision ?? currentForms?.first?.revision
    }

    var body: some View {
        Group {
            if embedded {
                cardBody
            } else {
                NavigationStack {
                    ScrollView { cardBody.padding() }
                        .background(Color.twGroupedBackground)
                        .navigationTitle("待作答")
                        .navigationBarTitleDisplayMode(.inline)
                        .toolbar {
                            ToolbarItem(placement: .cancellationAction) {
                                Button("关闭") { dismiss() }
                            }
                            ToolbarItem(placement: .topBarTrailing) {
                                Button {
                                    Task { await load(fresh: true, manual: true) }
                                } label: {
                                    Image(systemName: "arrow.clockwise")
                                }
                                .disabled(busy)
                                .accessibilityLabel("重新检查")
                            }
                        }
                }
            }
        }
        .task { await load(fresh: false) }
        .task(id: pausedKey) {
            // Bounded auto-recheck while reads are interrupted;
            // web sync polls, iOS previously stuck paused until a
            // manual tap. Stops as soon as a load recovers/empties.
            guard pausedKey != nil else { return }
            for _ in 0..<15 {
                try? await Task.sleep(for: .seconds(4))
                if Task.isCancelled || !(suspended || formPaused) { return }
                _ = await load(fresh: true)
                if !(suspended || formPaused) { return }
            }
        }
        .task(id: timeoutKey) {
            // Only passive notices auto-hide (web showStatus);
            // verified / Codex / cursor / native cards stay.
            guard timeoutKey != nil else { return }
            try? await Task.sleep(for: .seconds(300))
            if !Task.isCancelled { onTimeout() }
        }
    }

    private var pausedKey: String? {
        (suspended || formPaused) ? (currentRevision ?? "paused") : nil
    }

    private var timeoutKey: String? {
        switch phase {
        case .prompt(let prompt, _):
            if prompt.isAnswerable || prompt.isCodexCommandApproval
                || prompt.isCodexScreenNotice || prompt.isCursorMenu {
                return nil
            }
            return prompt.revision ?? "notice"
        case .notOwner(let owner):
            return "not-owner-\(owner)"
        case .loading, .forms, .empty:
            return nil
        }
    }

    // MARK: card chrome

    private var cardBody: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            if suspended || formPaused {
                banner("核对中断，选择已保留。恢复后点重新检查；"
                       + "可用的快捷键仍可直接发送。",
                       icon: "wifi.exclamationmark", tint: .orange)
            }
            if let statusNote {
                banner(statusNote, icon: "info.circle", tint: .blue)
            }
            if let error {
                banner(error, icon: "exclamationmark.triangle", tint: .red)
            }
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(16)
        // Solid bubble (no material/blur, performance first):
        // static warm gradient, continuous corners, light shadow.
        .background {
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .fill(LinearGradient(
                    colors: [Color.twSecondaryGroupedBackground,
                             Color.orange.opacity(0.05)],
                    startPoint: .topLeading, endPoint: .bottomTrailing))
        }
        .overlay {
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(Color.orange.opacity(0.18), lineWidth: 0.8)
        }
        .shadow(color: .black.opacity(0.08), radius: 12, y: 4)
        .shadow(color: Color.orange.opacity(0.06), radius: 4, y: 1)
    }

    private var header: some View {
        let grade = self.grade
        return HStack(spacing: 10) {
            Image(systemName: "questionmark.bubble.fill")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: 32, height: 32)
                .background(
                    LinearGradient(colors: [.orange, .pink.opacity(0.75)],
                                   startPoint: .topLeading,
                                   endPoint: .bottomTrailing),
                    in: Circle())
                .shadow(color: Color.orange.opacity(0.35), radius: 5, y: 2)
            VStack(alignment: .leading, spacing: 1) {
                Text("待作答").font(.headline)
                Text(grade.detail)
                    .font(.caption).foregroundStyle(.secondary)
            }
            Spacer(minLength: 8)
            Text(grade.label)
                .font(.caption2.weight(.semibold))
                .foregroundStyle(grade.tint)
                .padding(.horizontal, 7).padding(.vertical, 3)
                .background(grade.tint.opacity(0.12), in: Capsule())
            Button {
                Task { await load(fresh: true, manual: true) }
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.subheadline.weight(.semibold))
                    .frame(width: 30, height: 30)
                    .background(Color.twTertiaryFill, in: Circle())
            }
            .buttonStyle(.plain)
            .disabled(busy)
            .accessibilityLabel("重新检查")
            if embedded {
                Button { onTimeout() } label: {
                    Image(systemName: "xmark")
                        .font(.subheadline.weight(.semibold))
                        .frame(width: 30, height: 30)
                        .background(Color.twTertiaryFill, in: Circle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("关闭待作答")
            }
        }
    }

    private var grade: (label: String, tint: Color, detail: String) {
        switch phase {
        case .loading:
            return ("检查中", .secondary, "正在核对当前请求")
        case .forms:
            return formPaused
                ? ("可直接按键", .orange, "原生请求暂时读不到")
                : ("原生表单", .green, "已核对请求，选好后确认")
        case .notOwner(let owner):
            return owner == "view"
                ? ("只读", .secondary, "只读共享，不能在此作答")
                : ("终端作答", .orange, "此连接仅支持终端作答")
        case .prompt(let prompt, _):
            if prompt.hasVerifiedPosition || prompt.hasConfirmableNavigation {
                return ("已核对", .green, "确认时会在终端逐步核对")
            }
            if prompt.isVerifiedChoose {
                return ("已核对", .green, "已核对请求，选好后确认")
            }
            if prompt.codexShortcutKey(index: 0, canUseTerminal: canUseTerminal) != nil
                || prompt.isCodexCommandApproval || prompt.isCodexScreenNotice {
                return canUseTerminal
                    ? ("快捷键", .orange, "直接发送 Y / P / Esc")
                    : ("只读", .secondary, "当前窗格不能直接按键")
            }
            if prompt.hasSyncableNavigation {
                return ("同步终端", .blue, "选好后同步，终端里确认")
            }
            return ("只读", .secondary, "仅供查看，可在终端核对")
        case .empty:
            return ("无待答", .secondary, "当前没有待作答的提问")
        }
    }

    private func banner(_ text: String, icon: String, tint: Color) -> some View {
        Label(text, systemImage: icon)
            .font(.caption)
            .foregroundStyle(tint)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(9)
            .background(tint.opacity(0.10),
                        in: RoundedRectangle(cornerRadius: 10))
    }

    @ViewBuilder
    private var content: some View {
        switch phase {
        case .loading:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("检查待作答内容…").foregroundStyle(.secondary)
            }
            .font(.subheadline)
        case .forms(let forms):
            formsView(forms)
        case .notOwner(let owner):
            notice(owner == "view" ? "只读提问" : "这个提问只能在终端里回答",
                   detail: owner == "view"
                       ? "这个提问以只读方式共享给你，只能查看，不能在此作答。"
                       : "当前客户端不是该表单的 owner，请切到终端页操作。")
            if owner != "view" {
                terminalButton(label: "在终端作答")
            }
        case .prompt(let prompt, let screen):
            PromptMenuView(
                prompt: prompt, screen: screen, busy: busy,
                suspended: suspended,
                submitted: submittedRevision != nil
                    && submittedRevision == prompt.revision,
                canUseTerminal: canUseTerminal,
                hasTerminalAction: onOpenTerminal != nil,
                onConfirm: { index in confirm(prompt: prompt, index: index) },
                onConfirmChecked: { checked in
                    confirmChecked(prompt: prompt, checked: checked)
                },
                onManualKey: { index in manualKey(prompt: prompt, index: index) },
                onSync: { target, checked in
                    sync(prompt: prompt, target: target, checked: checked)
                },
                onSwitchQuestion: { key in
                    choose(prompt: prompt, index: nil, key: key)
                },
                onOpenTerminal: { openTerminal(prompt: prompt) })
            .equatable()
        case .empty(let screen):
            notice("当前没有待作答的提问", detail: nil)
            if !embedded, !screen.isEmpty {
                ScreenTailView(lines: screen).equatable()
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
            NativeFormAnswerView(
                form: forms[index], busy: busy, paused: formPaused,
                uncertain: forms[index].revision.map {
                    uncertainRevisions.contains($0)
                } ?? false,
                submitted: submittedRevision != nil
                    && submittedRevision == forms[index].revision,
                prefixChoice: forms.count == 1
                    && prefixRevision == forms[index].revision
                    ? prefixChoice : nil,
                canShortcut: forms.count == 1 && canUseTerminal,
                onSubmit: { answers in
                    submit(form: forms[index], answers: answers)
                },
                onPrefixSubmit: { prefix in
                    submitPrefix(form: forms[index], prefix: prefix)
                },
                onShortcut: { key in
                    nativeShortcut(form: forms[index], key: key)
                })
            .equatable()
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

    @ViewBuilder
    private func terminalButton(label: String) -> some View {
        if let onOpenTerminal {
            Button(label, systemImage: "terminal") { onOpenTerminal() }
                .buttonStyle(.bordered)
                .disabled(busy)
        }
    }
}

// MARK: - loading & actions

extension PromptCardView {
    /// Load the current question. Native form first, then the
    /// prompt inspect. A transient failure (throw / unavailable)
    /// keeps whatever card is up and pauses verified submits
    /// instead of blanking it; a clean empty answer is
    /// authoritative. Returns true when a question is presented.
    @discardableResult
    func load(fresh: Bool, manual: Bool = false) async -> Bool {
        loadGeneration += 1
        let generation = loadGeneration
        if manual {
            error = nil
            submittedRevision = nil
        }
        var nativeError: Error?
        do {
            let resp = try await client.nativeForm(pane: pane)
            guard generation == loadGeneration else {
                return currentRevision != nil
            }
            let forms = resp.allForms.filter { !$0.questions.isEmpty }
            if !forms.isEmpty {
                if let owner = pane.capabilities?.nativeForm, owner != "owner" {
                    phase = .notOwner(owner)
                } else {
                    // prefix_choice rides the same response; a second
                    // native-form GET doubled federated read load and
                    // timed out into the paused state on #32.
                    if forms.count == 1, let form = forms.first {
                        prefixChoice = form.prefixChoice
                        prefixRevision = form.revision
                    } else {
                        prefixChoice = nil
                        prefixRevision = nil
                    }
                    if currentForms?.map(\.revision) != forms.map(\.revision) {
                        formIndex = 0
                        phase = .forms(forms)
                    }
                    formPaused = false
                    suspended = false
                }
                return true
            }
            if resp.status == "unavailable", currentForms != nil {
                formPaused = true
                statusNote = "暂时无法核对请求，选择已保留。请重新核对。"
                return true
            }
        } catch {
            guard generation == loadGeneration else {
                return currentRevision != nil
            }
            if currentForms != nil {
                formPaused = true
                statusNote = "读取中断，选择已保留。连接恢复后点重新检查。"
                return true
            }
            nativeError = error
        }
        do {
            let resp = try await client.promptFresh(pane: pane, fresh: fresh)
            guard generation == loadGeneration else {
                return currentRevision != nil
            }
            if let prompt = resp.prompt {
                let screen = resp.screen ?? []
                if currentPrompt != prompt || promptScreen != screen {
                    phase = .prompt(prompt, screen: screen)
                }
                suspended = false
                formPaused = false
                return true
            }
            phase = .empty(screen: resp.screen ?? [])
            suspended = false
            formPaused = false
            // No pending question: the inline card must not linger
            // (web hide()); sheet keeps its empty notice.
            if embedded { onTimeout() }
            return false
        } catch {
            guard generation == loadGeneration else {
                return currentRevision != nil
            }
            if currentPrompt != nil {
                suspended = true
                statusNote = "核对中断，选择已保留。"
                return true
            }
            if currentForms != nil {
                formPaused = true
                return true
            }
            self.error = (nativeError ?? error).localizedDescription
            phase = .empty(screen: [])
            return false
        }
    }

    private var promptScreen: [String] {
        if case .prompt(_, let screen) = phase { return screen }
        return []
    }

    /// prefix_choice is not in the Models NativeForm (Prompt-model
    /// scope), so read it from one extra native-form GET, cached
    /// by revision. The server caches the form for 3 s, and this
    /// only runs for a single Codex command approval.
    private func refreshPrefix(forms: [NativeForm], generation: Int) async {
        guard forms.count == 1, let form = forms.first,
              form.provider == "Codex", form.approvalType == "command",
              let revision = form.revision else {
            prefixChoice = nil
            prefixRevision = nil
            return
        }
        guard prefixRevision != revision else { return }
        // Cache only a successful read; a transient failure
        // retries on the next load instead of losing the row.
        guard let fetched = try? await client.nativePrefixChoice(
            pane: pane, revision: revision) else { return }
        if generation == loadGeneration {
            prefixChoice = fetched
            prefixRevision = revision
        }
    }

    /// After a submit, follow-inspect for the next question with
    /// bounded retries while the same revision is still shown
    /// (web inspect previousRevision, attempt < 2). Never resends.
    private func followInspect(previousRevision: String?) async {
        for attempt in 0..<3 {
            try? await Task.sleep(for: .milliseconds(attempt == 0 ? 400 : 650))
            let presented = await load(fresh: true)
            if !presented {
                if embedded { onTimeout() } else { dismiss() }
                return
            }
            if currentRevision != previousRevision { return }
        }
        if currentRevision == previousRevision, previousRevision != nil {
            statusNote = "已提交，等待画面更新。可点重新检查核对，勿重复提交。"
        }
    }

    private func beginAction() -> Bool {
        guard !busy else { return false }
        busy = true
        error = nil
        statusNote = nil
        return true
    }

    // MARK: native form submit

    func submit(form: NativeForm,
                answers: [String: (indices: [Int], other: String?)]) {
        guard let revision = form.revision else {
            error = "表单缺少 revision，请重新检查"
            return
        }
        guard !formPaused, !uncertainRevisions.contains(revision),
              beginAction() else { return }
        Task {
            do {
                let status = try await client.submitNativeForm(
                    pane: pane, revision: revision, answers: answers)
                switch status {
                case "resolved", "closed", nil:
                    NativeFormDraft.clear(revision: revision)
                    submittedRevision = revision
                    onAnswered()
                    statusNote = status == "closed"
                        ? "本题已结束或已由其他设备处理" : "已提交"
                    await followInspect(previousRevision: revision)
                case "invalid":
                    error = "回答未被接受（invalid），请检查后重新提交"
                case "unavailable":
                    formPaused = true
                    statusNote = "暂时无法核对请求，选择已保留。请重新核对。"
                default:
                    // unconfirmed / anything else: outcome unknown.
                    uncertainRevisions.insert(revision)
                    statusNote = "提交结果待核对，已暂停重复提交。可重新核对或查看终端。"
                }
            } catch {
                uncertainRevisions.insert(revision)
                self.error = "提交结果未知，请核对终端，勿重复提交。（\(error.localizedDescription)）"
            }
            busy = false
        }
    }

    /// "批准并记住前缀" on a native approval: confirmed through
    /// the verified position ticket, never through the native
    /// API, and never persisted as a draft/default.
    func submitPrefix(form: NativeForm, prefix: PromptPrefixChoice) {
        guard let revision = form.revision,
              !uncertainRevisions.contains(revision),
              beginAction() else { return }
        Task {
            do {
                try await client.confirmCommand(
                    pane: pane, position: prefix.position, target: 1)
                NativeFormDraft.clear(revision: revision)
                submittedRevision = revision
                onAnswered()
                statusNote = "已批准并记住命令前缀"
                await followInspect(previousRevision: revision)
            } catch let failure as PromptActionError {
                switch failure {
                case .beforeSubmit(let message):
                    formPaused = true
                    self.error = message
                case .uncertain(let message):
                    uncertainRevisions.insert(revision)
                    self.error = message
                }
            } catch {
                uncertainRevisions.insert(revision)
                self.error = error.localizedDescription
            }
            busy = false
        }
    }

    /// Direct Y/P/Esc for a single Codex command approval
    /// (native-form.js canPress). During a read outage the key
    /// still goes out — that is the point of the path — but when
    /// reads work, the live form must still be this revision.
    func nativeShortcut(form: NativeForm, key: String) {
        guard let revision = form.revision,
              !uncertainRevisions.contains(revision),
              beginAction() else { return }
        Task {
            if !formPaused,
               let resp = try? await client.nativeForm(pane: pane) {
                let live = resp.allForms.filter { !$0.questions.isEmpty }
                if live.count != 1 || live.first?.revision != revision {
                    error = "这条命令审批已结束或已更换，未发送按键。"
                    _ = await load(fresh: true)
                    busy = false
                    return
                }
            }
            do {
                try await client.commandKey(pane: pane, key: key)
                NativeFormDraft.clear(revision: revision)
                submittedRevision = revision
                onAnswered()
                statusNote = "已发送快捷键 \(Self.keyName(key))，等待 Codex 更新"
                await followInspect(previousRevision: revision)
            } catch {
                uncertainRevisions.insert(revision)
                self.error = "按键结果未知，请查看当前画面，勿重复发送。"
            }
            busy = false
        }
    }

    // MARK: prompt menu actions

    /// Primary confirm, dispatched by grading. The menu view
    /// already labels the button for the path taken here.
    func confirm(prompt: Prompt, index: Int) {
        if let key = prompt.codexShortcutKey(index: index,
                                             canUseTerminal: canUseTerminal) {
            sendShortcut(prompt: prompt, index: index, key: key)
        } else if prompt.hasVerifiedPosition, let position = prompt.position,
                  prompt.verified != true
                    || prompt.displayOptions[safe: index]?.nativeOnly == true {
            // Web guarded path only. A hook-verified row must use
            // /prompt/choose below; routing it through /position
            // failed federated panes with an unconfirmed result
            // while web choose succeeded.
            guard !suspended else { return }
            confirmPosition(prompt: prompt, navigation: position, target: index)
        } else if prompt.hasConfirmableNavigation,
                  let navigation = prompt.navigation {
            guard !suspended else { return }
            if navigation.checked != nil {
                // Checkbox menus confirm through onConfirmChecked.
                return
            }
            confirmPosition(prompt: prompt, navigation: navigation, target: index)
        } else if prompt.isVerifiedChoose {
            guard !suspended else { return }
            choose(prompt: prompt, index: index, key: nil)
        } else if prompt.hasVerifiedPosition, let position = prompt.position {
            guard !suspended else { return }
            confirmPosition(prompt: prompt, navigation: position, target: index)
        } else if prompt.isCodexCommandApproval, canUseTerminal,
                  onOpenTerminal != nil {
            openTerminal(prompt: prompt)
        }
    }

    func confirmChecked(prompt: Prompt, checked: [Bool]) {
        guard !suspended, prompt.hasConfirmableNavigation,
              let navigation = prompt.navigation else { return }
        confirmPosition(prompt: prompt, navigation: navigation,
                        target: nil, checked: checked)
    }

    /// Secondary direct-key button beside a verified confirm.
    func manualKey(prompt: Prompt, index: Int) {
        guard let key = prompt.codexManualKey(index: index,
                                              canUseTerminal: canUseTerminal)
        else { return }
        sendShortcut(prompt: prompt, index: index, key: key)
    }

    private func sendShortcut(prompt: Prompt, index: Int, key: String) {
        guard beginAction() else { return }
        Task {
            // No live-screen tracking in-card, so re-inspect first:
            // same revision or nothing is sent. A failed read is
            // the 0.117 outage case — the explicit key still goes.
            if !suspended,
               let resp = try? await client.promptFresh(pane: pane, fresh: true) {
                if resp.prompt?.revision != prompt.revision {
                    if let next = resp.prompt {
                        phase = .prompt(next, screen: resp.screen ?? [])
                    } else {
                        phase = .empty(screen: resp.screen ?? [])
                    }
                    error = "这条命令审批已结束或已更换，未发送按键。"
                    busy = false
                    return
                }
            }
            do {
                try await client.commandKey(pane: pane, key: key)
                submittedRevision = prompt.revision
                onAnswered()
                statusNote = "已发送快捷键 \(Self.keyName(key))，等待 Codex 更新"
                await followInspect(previousRevision: prompt.revision)
            } catch {
                suspended = true
                self.error = "按键结果未知，请查看当前画面，勿重复发送。"
            }
            busy = false
        }
    }

    private func confirmPosition(prompt: Prompt,
                                 navigation: PromptNavigation,
                                 target: Int?, checked: [Bool]? = nil) {
        guard beginAction() else { return }
        Task {
            do {
                if prompt.hasVerifiedPosition, let target {
                    // Renew the short-lived ticket against the live
                    // tail first (terminal-selection confirmCommand).
                    try await client.confirmCommand(
                        pane: pane, position: navigation, target: target)
                } else {
                    let reply = try await client.position(
                        pane: pane, navigation: navigation,
                        target: target, checked: checked, confirmCache: true)
                    guard reply.confirmed == true else {
                        throw PromptActionError.uncertain(
                            "未收到确认，请先核对终端，勿重复提交。")
                    }
                }
                submittedRevision = prompt.revision
                onAnswered()
                statusNote = navigation.nextQuestion == true
                    ? "已确认本题，继续下一题" : "已提交选择"
                await followInspect(previousRevision: prompt.revision)
            } catch let failure as PromptActionError {
                switch failure {
                case .beforeSubmit(let message):
                    suspended = true
                    self.error = message
                case .uncertain(let message):
                    suspended = true
                    self.error = message
                }
            } catch {
                suspended = true
                self.error = "未收到确认，请先核对终端，勿重复提交。（\(error.localizedDescription)）"
            }
            busy = false
        }
    }

    /// Sync-only ticket: move the terminal selection, then the
    /// user confirms in the terminal itself.
    func sync(prompt: Prompt, target: Int?, checked: [Bool]?) {
        guard !suspended, prompt.hasSyncableNavigation,
              let navigation = prompt.navigation, beginAction() else { return }
        Task {
            do {
                let reply = try await client.position(
                    pane: pane, navigation: navigation,
                    target: target, checked: checked, confirmCache: false)
                guard let notice = reply.notice,
                      notice.navigation?.identity == navigation.identity else {
                    throw PromptActionError.uncertain("菜单已变化，请查看当前选项")
                }
                phase = .prompt(notice, screen: promptScreen)
                statusNote = checked != nil
                    ? "勾选已同步。请在终端确认。" : "已定位。请在终端确认。"
            } catch {
                suspended = true
                self.error = "定位结果未知，请先核对终端，勿重复提交。（\(error.localizedDescription)）"
            }
            busy = false
        }
    }

    func choose(prompt: Prompt, index: Int?, key: String?) {
        guard let revision = prompt.revision else {
            error = "菜单缺少 revision，请重新检查"
            return
        }
        guard beginAction() else { return }
        Task {
            do {
                try await client.choose(pane: pane, index: index, key: key,
                                        revision: revision)
                onAnswered()
                if key == nil { submittedRevision = revision }
                await followInspect(previousRevision: revision)
            } catch let failure as APIError
                where failure.statusCode == 503 && prompt.isCodexCommandApproval {
                // Web: 503 on a Codex card pauses, keeps selection.
                suspended = true
                statusNote = "核对中断，选择已保留。"
            } catch {
                self.error = error.localizedDescription
                _ = await load(fresh: true)
            }
            busy = false
        }
    }

    /// Terminal hand-off for the truly terminal-only remainder.
    /// Re-inspect first so a stale card cannot open the terminal
    /// on a different command (web viaTerminal).
    func openTerminal(prompt: Prompt) {
        guard let onOpenTerminal, beginAction() else { return }
        Task {
            if let resp = try? await client.promptFresh(pane: pane, fresh: true),
               resp.prompt?.revision != prompt.revision {
                if let next = resp.prompt {
                    phase = .prompt(next, screen: resp.screen ?? [])
                } else {
                    phase = .empty(screen: resp.screen ?? [])
                }
                error = "这条交互已结束或已更换。"
                busy = false
                return
            }
            busy = false
            onOpenTerminal()
        }
    }

    static func keyName(_ key: String) -> String {
        key == "Escape" ? "Esc" : key.uppercased()
    }
}

// MARK: - prompt API plumbing (position / key / prefix)

/// Ephemeral "remember prefix" choice from a native Codex
/// command approval (form.prefix_choice).
struct PromptPrefixChoice: Decodable, Equatable {
    var prefix: String
    var position: PromptNavigation
}

enum PromptActionError: LocalizedError {
    /// Nothing was submitted; safe to recheck and retry.
    case beforeSubmit(String)
    /// A submit may have landed; never resend blindly.
    case uncertain(String)

    var errorDescription: String? {
        switch self {
        case .beforeSubmit(let message), .uncertain(let message):
            return message
        }
    }
}

struct PromptPositionReply: Decodable {
    var pane: String?
    var confirmed: Bool?
    var notice: Prompt?
}

extension APIClient {
    /// Prompt inspect with optional fresh capture (APIClient.prompt
    /// has no fresh flag; ext plumbing is module-internal).
    func promptFresh(pane: Pane, fresh: Bool) async throws -> PromptResponse {
        var query = [URLQueryItem(name: "inspect", value: "true")]
        if fresh { query.append(URLQueryItem(name: "fresh", value: "true")) }
        return try await extSend(try extRequest(
            "/api/panes/\(pane.encodedId)/prompt", query: query))
    }

    /// POST /position — sync a selection, or confirm it when
    /// `confirmCache` is set. Payload mirrors TerminalPosition:
    /// {state, snapshot, target|checked, confirm_cache?, request_id?}.
    func position(pane: Pane, navigation: PromptNavigation,
                  target: Int?, checked: [Bool]?,
                  confirmCache: Bool) async throws -> PromptPositionReply {
        guard let state = navigation.state,
              let snapshot = navigation.snapshot else {
            throw PromptActionError.beforeSubmit("菜单票据不完整，请重新检查")
        }
        var body: [String: Any] = ["state": state, "snapshot": snapshot,
                                   "request_id": UUID().uuidString
                                       .replacingOccurrences(of: "-", with: "")
                                       .lowercased()]
        if let target { body["target"] = target }
        if let checked { body["checked"] = checked }
        if confirmCache { body["confirm_cache"] = true }
        let reply: PromptPositionReply = try await extSend(try extRequest(
            "/api/panes/\(pane.encodedId)/position",
            method: "POST", jsonBody: body))
        if let replyPane = reply.pane, replyPane != pane.id {
            throw PromptActionError.uncertain("服务器返回了其他窗格的状态，请核对终端")
        }
        return reply
    }

    /// Confirm a Codex command through its verified position
    /// ticket (terminal-selection confirmCommand): renew the
    /// identical ticket from the live tail, then POST /position.
    /// A changed command/option submits nothing.
    func confirmCommand(pane: Pane, position: PromptNavigation,
                        target: Int) async throws {
        guard position.confirmCache == true,
              let commandRevision = position.commandRevision else {
            throw PromptActionError.beforeSubmit("请重新核对命令")
        }
        struct Tail: Decodable {
            struct Approval: Decodable { var position: PromptNavigation? }
            var codexPositionApproval: Approval?
            enum CodingKeys: String, CodingKey {
                case codexPositionApproval = "codex_position_approval"
            }
        }
        // Bounded re-reads only when the ticket is unreadable
        // (federated capture lag / redraw briefly drops it, #32):
        // initial read + up to 2 retries. A readable ticket whose
        // state/revision truly changed aborts at once, no retry.
        var fresh: PromptNavigation?
        for attempt in 0...2 {
            if attempt > 0 {
                try? await Task.sleep(for: .milliseconds(600))
            }
            let read: PromptNavigation? = try? await {
                let tail: Tail = try await extSend(try extRequest(
                    "/api/panes/\(pane.encodedId)/tail",
                    query: [URLQueryItem(name: "lines", value: "12"),
                            URLQueryItem(name: "color", value: "1")]))
                return tail.codexPositionApproval?.position
            }()
            guard let read, let state = read.state,
                  let revision = read.commandRevision,
                  read.snapshot != nil else { continue }
            guard state == position.state,
                  revision == commandRevision else {
                throw PromptActionError.beforeSubmit(
                    "命令或选项已变化，未提交。请重新核对。")
            }
            fresh = read
            break
        }
        guard let fresh else {
            throw PromptActionError.beforeSubmit(
                "未能核对原命令和当前选项，未提交。请重新核对。")
        }
        let reply: PromptPositionReply
        do {
            reply = try await self.position(
                pane: pane, navigation: fresh,
                target: target, checked: nil, confirmCache: true)
        } catch {
            throw PromptActionError.uncertain(
                "提交结果未知，请核对终端，勿重复提交。（\(error.localizedDescription)）")
        }
        guard reply.confirmed == true else {
            throw PromptActionError.uncertain("未能确认审批结果，请核对终端")
        }
    }

    /// One explicit Codex shortcut key (terminal-selection
    /// commandKey): exactly y / p / Escape, validated reply,
    /// never retried.
    func commandKey(pane: Pane, key: String) async throws {
        guard ["y", "p", "Escape"].contains(key) else {
            throw PromptActionError.beforeSubmit("没有可用的快捷键")
        }
        struct Reply: Decodable {
            var status: String?
            var pane: String?
            var key: String?
        }
        let reply: Reply = try await extSend(try extRequest(
            "/api/panes/\(pane.encodedId)/key",
            method: "POST", jsonBody: ["key": key]))
        guard reply.status == "sent", reply.key == key else {
            throw PromptActionError.uncertain(
                "按键结果未知，请查看当前画面，勿重复发送。")
        }
    }

    /// form.prefix_choice for one native-form revision, decoded
    /// locally because NativeForm lives outside the Prompt model.
    func nativePrefixChoice(pane: Pane,
                            revision: String) async throws -> PromptPrefixChoice? {
        struct Form: Decodable {
            var revision: String?
            var prefixChoice: PromptPrefixChoice?
            enum CodingKeys: String, CodingKey {
                case revision
                case prefixChoice = "prefix_choice"
            }
        }
        struct Response: Decodable {
            var form: Form?
            var forms: [Form]?
        }
        let resp: Response = try await extSend(try extRequest(
            "/api/panes/\(pane.encodedId)/native-form"))
        let forms = resp.forms ?? resp.form.map { [$0] } ?? []
        return forms.first(where: { $0.revision == revision })?.prefixChoice
    }
}

// MARK: - native form draft persistence

/// Draft answers keyed by form revision, same as the web console:
/// reopening the same form restores selections and other-text.
/// The remember-prefix choice is never persisted.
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
///
/// A single Codex command approval additionally offers the
/// ephemeral remember-prefix row (confirmed via verified
/// position, target 1) and an explicit Y/P/Esc direct-key button;
/// while reads are paused the native submit locks but the
/// shortcut stays open, unless a previous submit is uncertain.
struct NativeFormAnswerView: View, Equatable {
    let form: NativeForm
    let busy: Bool
    var paused: Bool = false
    var uncertain: Bool = false
    var submitted: Bool = false
    var prefixChoice: PromptPrefixChoice?
    var canShortcut: Bool = false
    var onSubmit: ([String: (indices: [Int], other: String?)]) -> Void
    var onPrefixSubmit: (PromptPrefixChoice) -> Void = { _ in }
    var onShortcut: (String) -> Void = { _ in }

    static func == (lhs: NativeFormAnswerView,
                    rhs: NativeFormAnswerView) -> Bool {
        lhs.form.revision == rhs.form.revision
            && lhs.form.questions.count == rhs.form.questions.count
            && lhs.busy == rhs.busy && lhs.paused == rhs.paused
            && lhs.uncertain == rhs.uncertain
            && lhs.submitted == rhs.submitted
            && lhs.prefixChoice == rhs.prefixChoice
            && lhs.canShortcut == rhs.canShortcut
    }

    @State private var selections: [String: Set<Int>] = [:]
    @State private var otherSelected: Set<String> = []
    @State private var otherTexts: [String: String] = [:]
    @State private var missingId: String?
    @State private var restored = false
    @State private var prefixSelected = false

    private var isApproval: Bool { form.kind == "approval" }

    /// Web canPress: one Codex command approval, one decision
    /// question, two native choices, outcome not uncertain.
    private var canPressShortcut: Bool {
        canShortcut && !uncertain && !submitted
            && form.provider == "Codex" && form.approvalType == "command"
            && form.questions.count == 1
            && form.questions.first?.id == "decision"
            && form.questions.first?.choices.count == 2
    }

    private var chosenKey: String? {
        guard canPressShortcut else { return nil }
        if prefixSelected { return "p" }
        guard let index = selections["decision"]?.first else { return nil }
        return index == 0 ? "y" : index == 1 ? "Escape" : nil
    }

    private var locked: Bool { busy || uncertain || submitted }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let provider = form.provider {
                Text(provider + (isApproval ? " · 审批" : ""))
                    .font(.caption).foregroundStyle(.secondary)
            }
            ForEach(form.questions) { question in
                questionView(question)
                    .padding(missingId == question.id ? 8 : 0)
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
            if uncertain {
                Label("提交结果待核对，已暂停重复提交。可重新核对或查看终端。",
                      systemImage: "exclamationmark.triangle")
                    .font(.caption).foregroundStyle(.orange)
            } else if paused {
                Label(canPressShortcut
                      ? "暂时无法读取原生请求。直接按键会发到当前窗格，请确认仍是这条命令。"
                      : "暂时无法核对请求，选择已保留。请重新核对。",
                      systemImage: "wifi.exclamationmark")
                    .font(.caption).foregroundStyle(.orange)
            } else if canPressShortcut {
                Text("提交审批决定会核对请求；直接按键会发到当前窗格。")
                    .font(.caption).foregroundStyle(.secondary)
            }
            submitArea
        }
        .onAppear { restore() }
    }

    @ViewBuilder
    private var submitArea: some View {
        VStack(alignment: .leading, spacing: 8) {
            if prefixSelected, let prefixChoice {
                Button(busy ? "提交中…" : "批准并记住前缀") {
                    onPrefixSubmit(prefixChoice)
                }
                .buttonStyle(.borderedProminent)
                .tint(.green)
                .disabled(locked || paused)
            } else if isApproval, form.questions.count == 1,
                      let question = form.questions.first,
                      question.choices.count >= 2 {
                HStack(spacing: 10) {
                    Button(busy ? "提交中…" : "批准") {
                        submitApproval(question: question, index: 0)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.green)
                    .frame(maxWidth: .infinity)
                    .disabled(locked || paused)
                    Button("拒绝") {
                        submitApproval(question: question,
                                       index: question.choices.count - 1)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.red)
                    .frame(maxWidth: .infinity)
                    .disabled(locked || paused)
                }
            } else {
                Button(busy ? "提交中…" : "确认提交") { attemptSubmit() }
                    .buttonStyle(.borderedProminent)
                    .disabled(locked || paused)
            }
            if canPressShortcut {
                if let key = chosenKey {
                    if paused {
                        Button(Self.shortcutLabel(key)) { onShortcut(key) }
                            .buttonStyle(.borderedProminent)
                            .disabled(busy)
                    } else {
                        Button(Self.shortcutLabel(key)) { onShortcut(key) }
                            .buttonStyle(.bordered)
                            .disabled(busy)
                    }
                } else if paused {
                    Text("选好后可直接按键").font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    static func shortcutLabel(_ key: String) -> String {
        switch key {
        case "y": return "直接按 Y · 仅批准一次"
        case "p": return "直接按 P · 记住前缀"
        default: return "直接按 Esc · 拒绝"
        }
    }

    @ViewBuilder
    private func questionView(_ question: NativeFormQuestion) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if let title = question.title, !title.isEmpty {
                Text(title).font(.subheadline.weight(.semibold))
            }
            if let description = question.description, !description.isEmpty {
                Text(description).font(.caption).foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
            ForEach(Array(question.choices.enumerated()), id: \.offset) { index, choice in
                PromptOptionRow(
                    label: choice, detail: nil,
                    selected: !prefixSelected && isSelected(question, index),
                    checked: question.multi ? isSelected(question, index) : nil,
                    tint: approvalTint(question: question, index: index),
                    badges: [], disabled: locked) {
                    toggle(question: question, index: index)
                }
                .equatable()
            }
            if let prefixChoice, question.id == "decision",
               form.approvalType == "command" {
                PromptOptionRow(
                    label: "批准并记住命令前缀",
                    detail: prefixChoice.prefix,
                    selected: prefixSelected, checked: nil,
                    tint: .green, badges: ["P"], disabled: locked) {
                    prefixSelected = true
                    selections[question.id] = []
                    otherSelected.remove(question.id)
                    if missingId == question.id { missingId = nil }
                    persist()
                }
                .equatable()
            }
            if question.other && !question.choices.isEmpty {
                PromptOptionRow(
                    label: "其他（自己填写）", detail: nil,
                    selected: otherSelected.contains(question.id),
                    checked: question.multi
                        ? otherSelected.contains(question.id) : nil,
                    tint: nil, badges: [], disabled: locked) {
                    toggleOther(question: question)
                }
                .equatable()
            }
            if question.other && (question.choices.isEmpty
                                  || otherSelected.contains(question.id)) {
                TextField("输入你的回答", text: otherBinding(question.id),
                          axis: .vertical)
                    .lineLimit(1...5)
                    .textFieldStyle(.roundedBorder)
                    .disabled(locked || paused)
                Text("\((otherTexts[question.id] ?? "").count) / 2000")
                    .font(.caption2).foregroundStyle(.secondary)
            }
        }
    }

    private func approvalTint(question: NativeFormQuestion, index: Int) -> Color? {
        guard isApproval else { return nil }
        if index == 0 { return .green }
        if index == question.choices.count - 1 { return .red }
        return nil
    }

    private func isSelected(_ question: NativeFormQuestion, _ index: Int) -> Bool {
        selections[question.id]?.contains(index) ?? false
    }

    private func toggle(question: NativeFormQuestion, index: Int) {
        prefixSelected = false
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
        prefixSelected = false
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
        if prefixSelected, question.id == "decision" { return true }
        let picked = !(selections[question.id]?.isEmpty ?? true)
        let typed = !(otherTexts[question.id] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let otherActive = question.choices.isEmpty
            || otherSelected.contains(question.id)
        return picked || (question.other && otherActive && typed)
    }

    private func attemptSubmit() {
        if prefixSelected, let prefixChoice {
            onPrefixSubmit(prefixChoice)
            return
        }
        if let missing = form.questions.first(where: { !isAnswered($0) }) {
            missingId = missing.id
            return
        }
        missingId = nil
        onSubmit(answers)
    }

    private func submitApproval(question: NativeFormQuestion, index: Int) {
        prefixSelected = false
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
            selections[question.id] = Set(
                entry.indices.filter { question.choices.indices.contains($0) })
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

// MARK: - shared option row

/// One tappable option card: solid fill, accent border when
/// selected, key/badge capsules on the trailing edge.
struct PromptOptionRow: View, Equatable {
    let label: String
    var detail: String?
    let selected: Bool
    /// Non-nil renders a checkbox instead of a radio circle.
    var checked: Bool?
    var tint: Color?
    var badges: [String] = []
    var disabled: Bool = false
    var action: () -> Void

    static func == (lhs: PromptOptionRow, rhs: PromptOptionRow) -> Bool {
        lhs.label == rhs.label && lhs.detail == rhs.detail
            && lhs.selected == rhs.selected && lhs.checked == rhs.checked
            && lhs.badges == rhs.badges && lhs.disabled == rhs.disabled
    }

    var body: some View {
        Button(action: action) {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: icon)
                    .font(.system(size: 18))
                    .foregroundStyle(selected || checked == true
                                     ? Color.accentColor : Color.secondary)
                    .padding(.top, 1)
                VStack(alignment: .leading, spacing: 2) {
                    Text(label)
                        .font(.subheadline.weight(selected ? .semibold : .regular))
                        .foregroundStyle(tint ?? .primary)
                        .multilineTextAlignment(.leading)
                    if let detail, !detail.isEmpty {
                        Text(detail)
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.leading)
                            .lineLimit(3)
                            .textSelection(.enabled)
                    }
                }
                Spacer(minLength: 6)
                ForEach(badges, id: \.self) { badge in
                    Text(badge)
                        .font(.caption2.weight(.semibold).monospaced())
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 6).padding(.vertical, 2)
                        .background(Color.twTertiaryFill, in: Capsule())
                }
            }
            .padding(.horizontal, 11).padding(.vertical, 9)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(selected ? Color.accentColor.opacity(0.10)
                                 : Color.twGroupedBackground,
                        in: RoundedRectangle(cornerRadius: 14,
                                             style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .strokeBorder(selected ? Color.accentColor
                                           : Color.twSeparator,
                                  lineWidth: selected ? 1.5 : 0.5)
            }
            .shadow(color: selected
                        ? Color.accentColor.opacity(0.14) : .clear,
                    radius: 6, y: 2)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .opacity(disabled && !selected ? 0.55 : 1)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private var icon: String {
        if let checked {
            return checked ? "checkmark.square.fill" : "square"
        }
        return selected ? "largecircle.fill.circle" : "circle"
    }
}

// MARK: - prompt menu

/// Screen-scraped / cursor menu, graded like the web card. Tap
/// selects locally (checkbox menus toggle a local set); the
/// primary button names exactly what confirming does — verified
/// submit, position confirm, sync-to-terminal, or the explicit
/// Y/P/Esc shortcut — and only a truly read-only menu falls back
/// to a terminal hint.
struct PromptMenuView: View, Equatable {
    let prompt: Prompt
    let screen: [String]
    let busy: Bool
    var suspended: Bool = false
    var submitted: Bool = false
    var canUseTerminal: Bool = true
    var hasTerminalAction: Bool = false
    var onConfirm: (Int) -> Void
    var onConfirmChecked: ([Bool]) -> Void = { _ in }
    var onManualKey: (Int) -> Void = { _ in }
    var onSync: (Int?, [Bool]?) -> Void = { _, _ in }
    var onSwitchQuestion: (String) -> Void = { _ in }
    var onOpenTerminal: () -> Void = {}

    static func == (lhs: PromptMenuView, rhs: PromptMenuView) -> Bool {
        lhs.prompt == rhs.prompt && lhs.screen == rhs.screen
            && lhs.busy == rhs.busy && lhs.suspended == rhs.suspended
            && lhs.submitted == rhs.submitted
            && lhs.canUseTerminal == rhs.canUseTerminal
            && lhs.hasTerminalAction == rhs.hasTerminalAction
    }

    @State private var cursor: Int?
    @State private var localChecked: Set<Int> = []
    @State private var draftRevision: String?

    private var options: [PromptOption] { prompt.displayOptions }
    private var navigation: PromptNavigation? { prompt.navigation }
    private var isCheckedMenu: Bool {
        navigation?.checked != nil || prompt.kind == "multi"
    }
    private var locked: Set<Int> { Set(navigation?.locked ?? []) }
    private var selectable: Bool {
        prompt.canSelectLocally && !submitted
            && (canUseTerminal || prompt.isAnswerable)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            heading
            if let count = prompt.questionCount, count > 1,
               prompt.isVerifiedChoose {
                HStack(spacing: 10) {
                    Text("多题菜单（共 \(count) 题）")
                        .font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    Button("上一题") { onSwitchQuestion("BTab") }
                        .disabled(busy || suspended || submitted)
                    Button("下一题") { onSwitchQuestion("Tab") }
                        .disabled(busy || suspended || submitted)
                }
                .font(.caption)
            }
            optionsList
            if prompt.more == true {
                Text("还有更多选项未显示").font(.caption2)
                    .foregroundStyle(.secondary)
            }
            if let note = gradeNote {
                Label(note, systemImage: gradeNoteIcon)
                    .font(.caption)
                    .foregroundStyle(gradeNoteTint)
            }
            if let reason = blockingText {
                Label(reason, systemImage: "exclamationmark.triangle")
                    .font(.caption).foregroundStyle(.orange)
            }
            actionBar
            if !prompt.isAnswerable, !screen.isEmpty,
               prompt.source != "cursor_menu_notice" {
                ScreenTailView(lines: screen).equatable()
            }
        }
        .onAppear { resetDraftIfNeeded() }
        .onChange(of: prompt.revision) { _, _ in resetDraftIfNeeded() }
    }

    @ViewBuilder
    private var heading: some View {
        if prompt.isCursorMenu {
            // Web cursor card: the question is the headline.
            if let hint = prompt.hint, !hint.isEmpty {
                Text(hint).font(.subheadline.weight(.semibold))
            }
            if let summary = prompt.summary, !summary.isEmpty {
                Text(summary).font(.caption).foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        } else {
            Text(prompt.title ?? (prompt.kind == "confirm"
                                  ? "需要确认" : "等待选择"))
                .font(.subheadline.weight(.semibold))
            if let summary = prompt.summary, !summary.isEmpty {
                Text(summary).font(.caption).foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
            if let hint = prompt.hint, !hint.isEmpty,
               prompt.source != "codex_screen_notice" {
                Text(hint).font(.caption).foregroundStyle(.secondary)
            }
            if prompt.isCodexScreenNotice, let hint = prompt.hint,
               !hint.isEmpty {
                Text(hint).font(.caption.monospaced())
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
    }

    @ViewBuilder
    private var optionsList: some View {
        let rows = visibleOffsets
        if rows.count > 6 {
            // Cap the inline card; the sheet scrolls as a whole.
            ScrollView {
                VStack(spacing: 7) {
                    ForEach(rows, id: \.self) { offset in
                        optionRow(offset: offset)
                    }
                }
            }
            .frame(height: 330)
        } else {
            VStack(spacing: 7) {
                ForEach(rows, id: \.self) { offset in
                    optionRow(offset: offset)
                }
            }
        }
    }

    private var visibleOffsets: [Int] {
        options.indices.filter { offset in
            // The multi-select submit row is reached by the
            // confirm button, not ticked (terminal-selection).
            !(navigation != nil && navigation?.submit == offset)
        }
    }

    private func optionRow(offset: Int) -> some View {
        let option = options[offset]
        let isCursor = cursor == offset
        let checked = isCheckedMenu ? localChecked.contains(offset) : nil
        return PromptOptionRow(
            label: rowLabel(offset: offset, option: option),
            detail: rowDetail(offset: offset, option: option),
            selected: isCheckedMenu ? checked == true : isCursor,
            checked: checked,
            tint: approvalTint(offset: offset),
            badges: rowBadges(offset: offset, option: option),
            disabled: busy || submitted || !selectable
                || locked.contains(offset)) {
            select(offset: offset)
        }
        .equatable()
    }

    private func rowLabel(offset: Int, option: PromptOption) -> String {
        let label = option.label ?? "选项 \(offset + 1)"
        if let number = option.number, !number.isEmpty {
            return "\(number). \(label)"
        }
        return label
    }

    private func rowDetail(offset: Int, option: PromptOption) -> String? {
        var parts: [String] = []
        if let description = option.description
            ?? prompt.descriptions?[safe: offset], !description.isEmpty {
            parts.append(description)
        }
        if let meta = option.meta, !meta.isEmpty { parts.append(meta) }
        if locked.contains(offset) { parts.append("在终端填写") }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    private func rowBadges(offset: Int, option: PromptOption) -> [String] {
        var badges: [String] = []
        if let key = prompt.codexShortcutKey(index: offset,
                                             canUseTerminal: canUseTerminal) {
            badges.append(PromptCardView.keyName(key))
        }
        if option.recommended == true { badges.append("推荐") }
        if navigation != nil, prompt.selected == offset {
            badges.append("终端当前")
        }
        if option.opensInput == true { badges.append("输入") }
        if option.nativeOnly == true, !prompt.hasVerifiedPosition,
           prompt.codexShortcutKey(index: offset,
                                   canUseTerminal: canUseTerminal) == nil {
            badges.append("Codex 中确认")
        }
        return badges
    }

    private func approvalTint(offset: Int) -> Color? {
        guard prompt.isCodexCommandApproval || prompt.isCodexScreenNotice
        else { return nil }
        if offset == 0 { return .green }
        if offset == options.count - 1 { return .red }
        return nil
    }

    private func select(offset: Int) {
        guard selectable, !locked.contains(offset) else { return }
        cursor = offset
        if isCheckedMenu {
            if localChecked.contains(offset) {
                localChecked.remove(offset)
            } else {
                localChecked.insert(offset)
            }
        }
    }

    private func resetDraftIfNeeded() {
        guard draftRevision != prompt.revision else { return }
        draftRevision = prompt.revision
        cursor = prompt.selected
            ?? options.firstIndex(where: { $0.selected == true })
            ?? (options.isEmpty ? nil : 0)
        if let cursor, locked.contains(cursor) {
            self.cursor = visibleOffsets.first { !locked.contains($0) }
        }
        localChecked = Set(options.indices.filter { offset in
            let checked = navigation?.checked?[safe: offset]
                ?? options[offset].checked
                ?? prompt.checked?[safe: offset]
            return checked == true
        })
    }

    // MARK: grading copy

    private var gradeNote: String? {
        if submitted {
            return "已提交，等待画面更新。"
        }
        if prompt.hasVerifiedPosition {
            return options.count == 3
                ? "已核对当前命令。记住前缀将允许今后匹配的命令。"
                : "已核对当前命令，提交时会重新核对终端。"
        }
        if prompt.hasConfirmableNavigation {
            if navigation?.nextQuestion == true {
                return "确认本题后继续，最后核对答案。"
            }
            return isCheckedMenu
                ? "勾选答案，然后提交。会在终端逐步核对。"
                : "选择一项，然后确认提交。会在终端逐步核对。"
        }
        if let cursor,
           let key = prompt.codexShortcutKey(index: cursor,
                                             canUseTerminal: canUseTerminal) {
            if prompt.verified == true {
                return "记住前缀将直接发送 \(PromptCardView.keyName(key)) 到当前窗格。"
            }
            return "未经 Hook 核对：确认后直接发送快捷键 "
                + "\(PromptCardView.keyName(key)) 到当前窗格，请确认仍是这条命令。"
        }
        if prompt.isVerifiedChoose {
            if let cursor, options[safe: cursor]?.opensInput == true {
                return "此选项会打开输入框，确认后请到 Chat 输入框填写并发送。"
            }
            return "已核对请求，选好后确认。"
        }
        if prompt.hasSyncableNavigation {
            return isCheckedMenu
                ? "先勾选，再同步到终端。最终确认在终端完成。"
                : "先选好，再同步到终端。最终确认在终端完成。"
        }
        if prompt.isCodexCommandApproval || prompt.isCodexScreenNotice {
            return canUseTerminal
                ? "请在 Codex 中确认此选项。"
                : "当前窗格不能直接按键，请在终端或其他设备上审批。"
        }
        if let note = prompt.navigationNote, !note.isEmpty {
            return note
        }
        if prompt.source == "codex_followup" {
            return prompt.hint ?? "展开终端作答。"
        }
        return "仅供查看。可在终端核对。"
    }

    private var gradeNoteIcon: String {
        if prompt.isAnswerable { return "checkmark.shield" }
        if prompt.hasSyncableNavigation { return "arrow.triangle.2.circlepath" }
        if prompt.isCodexCommandApproval || prompt.isCodexScreenNotice {
            return canUseTerminal ? "keyboard" : "lock"
        }
        return "eye"
    }

    private var gradeNoteTint: Color {
        if prompt.isAnswerable { return .green }
        if prompt.hasSyncableNavigation { return .blue }
        if (prompt.isCodexCommandApproval || prompt.isCodexScreenNotice)
            && canUseTerminal { return .orange }
        return .secondary
    }

    private var blockingText: String? {
        switch prompt.blockingReason {
        case nil, "":
            return nil
        case "kimi_cache_expiry":
            return "缓存即将过期，请尽快确认。"
        case "command_approval":
            return nil
        default:
            return prompt.blockingReason
        }
    }

    // MARK: actions

    private var shortcutKey: String? {
        guard let cursor else { return nil }
        return prompt.codexShortcutKey(index: cursor,
                                       canUseTerminal: canUseTerminal)
    }

    private var manualKey: String? {
        guard let cursor, shortcutKey == nil else { return nil }
        return prompt.codexManualKey(index: cursor,
                                     canUseTerminal: canUseTerminal)
    }

    private var checkedPayload: [Bool] {
        options.indices.map { localChecked.contains($0) }
    }

    private var hasSyncDraft: Bool {
        if isCheckedMenu {
            let terminal = navigation?.checked ?? prompt.checked ?? []
            return options.indices.contains {
                localChecked.contains($0) != (terminal[safe: $0] ?? false)
            }
        }
        return cursor != nil && cursor != prompt.selected
    }

    private var primary: (label: String, enabled: Bool)? {
        guard !options.isEmpty else { return nil }
        if let key = shortcutKey {
            return (NativeFormAnswerView.shortcutLabel(key),
                    !busy && !submitted)
        }
        if prompt.hasVerifiedPosition {
            let remember = options.count == 3 && cursor == 1
            return (remember ? "批准并记住前缀" : "确认选择",
                    !busy && !submitted && !suspended && cursor != nil)
        }
        if prompt.hasConfirmableNavigation {
            let label = navigation?.nextQuestion == true
                ? "确认并继续"
                : isCheckedMenu ? "提交回答" : "确认提交"
            let answered = isCheckedMenu
                ? localChecked.contains { !locked.contains($0) }
                : cursor != nil
            return (label, !busy && !submitted && !suspended && answered)
        }
        if prompt.isVerifiedChoose {
            let remember = prompt.isCodexCommandApproval
                && options.count == 3 && cursor == 1
            return (remember ? "批准并记住前缀" : "确认选择",
                    !busy && !submitted && !suspended && cursor != nil)
        }
        if prompt.hasSyncableNavigation {
            return (isCheckedMenu ? "同步勾选到终端" : "定位到此选项",
                    !busy && !submitted && !suspended && hasSyncDraft)
        }
        if prompt.isCodexCommandApproval, canUseTerminal, hasTerminalAction {
            return ("在 Codex 中确认", !busy && !submitted)
        }
        return nil
    }

    @ViewBuilder
    private var actionBar: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let primary {
                HStack(spacing: 10) {
                    if selectable, options.count > 1, !isCheckedMenu {
                        Button { moveCursor(-1) } label: {
                            Image(systemName: "arrow.up")
                        }
                        .buttonStyle(.bordered)
                        .disabled(busy || submitted)
                        .accessibilityLabel("上移")
                        Button { moveCursor(1) } label: {
                            Image(systemName: "arrow.down")
                        }
                        .buttonStyle(.bordered)
                        .disabled(busy || submitted)
                        .accessibilityLabel("下移")
                    }
                    Spacer(minLength: 0)
                    if isCodexRejectOffered {
                        Button("拒绝", role: .destructive) {
                            cursor = options.count - 1
                            onConfirm(options.count - 1)
                        }
                        .buttonStyle(.bordered)
                        .disabled(busy || submitted
                                  || (suspended && rejectShortcut == nil))
                    }
                    Button(busy ? "提交中…" : primary.label) {
                        confirmPrimary()
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(primaryTint)
                    .disabled(!primary.enabled)
                }
                if let manualKey, let cursor {
                    Button(NativeFormAnswerView.shortcutLabel(manualKey)) {
                        onManualKey(cursor)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(busy || submitted)
                }
                if prompt.hasSyncableNavigation, hasTerminalAction {
                    Button("展开终端确认", systemImage: "terminal") {
                        onOpenTerminal()
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(busy)
                }
            } else if hasTerminalAction {
                Button(terminalLabel, systemImage: "terminal") {
                    onOpenTerminal()
                }
                .buttonStyle(.bordered)
                .disabled(busy)
            } else if !options.isEmpty {
                Label("此菜单只能查看，请在终端里操作",
                      systemImage: "terminal")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private var terminalLabel: String {
        switch prompt.source {
        case "codex_screen_notice", "codex_command_approval":
            return "在终端审批"
        case "codex_followup":
            return "展开终端作答"
        default:
            return "展开实时终端"
        }
    }

    private var primaryTint: Color {
        if let cursor, cursor == options.count - 1,
           prompt.isCodexCommandApproval || prompt.isCodexScreenNotice {
            return .red
        }
        if cursor == 0,
           prompt.isCodexCommandApproval || prompt.isCodexScreenNotice {
            return .green
        }
        return .accentColor
    }

    /// Explicit reject beside an approve selection (Codex only;
    /// goes through the same graded path as selecting the last row).
    private var isCodexRejectOffered: Bool {
        (prompt.isCodexCommandApproval || prompt.isCodexScreenNotice)
            && options.count >= 2 && cursor != options.count - 1
            && (prompt.isAnswerable || shortcutKey != nil
                || rejectShortcut != nil)
    }

    private var rejectShortcut: String? {
        prompt.codexShortcutKey(index: options.count - 1,
                                canUseTerminal: canUseTerminal)
    }

    private func confirmPrimary() {
        if prompt.hasSyncableNavigation, !prompt.isAnswerable {
            onSync(isCheckedMenu ? nil : cursor,
                   isCheckedMenu ? checkedPayload : nil)
        } else if prompt.hasConfirmableNavigation, isCheckedMenu {
            onConfirmChecked(checkedPayload)
        } else if let cursor {
            onConfirm(cursor)
        }
    }

    private func moveCursor(_ delta: Int) {
        let rows = visibleOffsets.filter { !locked.contains($0) }
        guard !rows.isEmpty else { return }
        let current = cursor.flatMap { rows.firstIndex(of: $0) } ?? 0
        cursor = rows[(current + delta + rows.count) % rows.count]
    }
}

struct ScreenTailView: View, Equatable {
    let lines: [String]
    private let text: String

    init(lines: [String]) {
        self.lines = lines
        self.text = lines.joined(separator: "\n")
    }

    static func == (lhs: ScreenTailView, rhs: ScreenTailView) -> Bool {
        lhs.lines == rhs.lines
    }

    var body: some View {
        Text(text)
            .font(.caption.monospaced())
            .foregroundStyle(.secondary)
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(10)
            .background(Color.twGroupedBackground,
                        in: RoundedRectangle(cornerRadius: 10))
    }
}

extension Array {
    subscript(safe index: Int) -> Element? {
        indices.contains(index) ? self[index] : nil
    }
}
