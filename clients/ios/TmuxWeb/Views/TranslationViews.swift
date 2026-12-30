import SwiftUI

// Translation UI mirroring web/assets/translation.js: per-chat options
// with 本对话/全局默认 scopes, the send-preview confirmation, and the
// plugin settings form. Solid system surfaces only, no timers —
// refresh is the integrator's poll (TranslationStore.poll()).

// MARK: - Per-chat options

/// Sheet content (owns its NavigationStack). Present only after
/// `store.refresh()` so the drafts and revision snapshot are current;
/// a revision move while open closes with an onNotice instead of
/// saving over someone else's change, like the web dialog.
@MainActor
struct TranslateChatOptionsView: View {
    @ObservedObject var store: TranslationStore
    let chatKey: String
    var onSaved: (() -> Void)?
    var onNotice: ((String) -> Void)?

    @Environment(\.dismiss) private var dismiss
    @State private var scope: Scope = .chat
    @State private var chatDraft: TranslateChatRow
    @State private var globalDraft: TranslateChatRow
    private let openedRevision: String
    @State private var saving = false
    @State private var error: String?

    private enum Scope: String, CaseIterable {
        case chat = "本对话"
        case global = "全局默认"
    }

    init(store: TranslationStore, chatKey: String,
         onSaved: (() -> Void)? = nil,
         onNotice: ((String) -> Void)? = nil) {
        self.store = store
        self.chatKey = chatKey
        self.onSaved = onSaved
        self.onNotice = onNotice
        _chatDraft = State(initialValue: store.chatRow(chatKey: chatKey))
        _globalDraft = State(initialValue: store.prefs.globalRow)
        openedRevision = store.revision
    }

    private struct Field {
        var keyPath: WritableKeyPath<TranslateChatRow, String?>
        var title: String
        var options: [(value: String, label: String)]
    }

    private static let fields: [Field] = [
        Field(keyPath: \.outgoing, title: "发送翻译", options: [
            ("on", "译为英文"), ("off", "关闭 · 原样发送")]),
        Field(keyPath: \.review, title: "译文发送方式", options: [
            ("preview", "预览并确认"), ("direct", "翻译后直接发送")]),
        Field(keyPath: \.sentView, title: "发送展示", options: [
            ("both", "双语 · 原文在上"), ("only", "只显示英文译文")]),
        Field(keyPath: \.incoming, title: "接收翻译", options: [
            ("auto", "自动译为中文"), ("manual", "仅手动翻译"),
            ("off", "关闭")]),
        Field(keyPath: \.view, title: "回复展示", options: [
            ("both", "双语 · 原文在上"), ("only", "只显示中文译文")]),
    ]

    private func selection(_ field: Field) -> Binding<String> {
        Binding(
            get: {
                let row = scope == .chat ? chatDraft : globalDraft
                return row[keyPath: field.keyPath] ?? ""
            },
            set: { newValue in
                let value = newValue.isEmpty ? nil : newValue
                if scope == .chat {
                    chatDraft[keyPath: field.keyPath] = value
                } else {
                    globalDraft[keyPath: field.keyPath] = value
                }
            })
    }

    private func defaultLabel(_ field: Field) -> String {
        let value = globalDraft[keyPath: field.keyPath]
        return field.options.first { $0.value == value }?.label ?? ""
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Picker("设置范围", selection: $scope) {
                        ForEach(Scope.allCases, id: \.self) { scope in
                            Text(scope.rawValue).tag(scope)
                        }
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                }
                Section {
                    ForEach(Self.fields, id: \.title) { field in
                        Picker(selection: selection(field)) {
                            if scope == .chat {
                                Text("跟随默认").tag("")
                            }
                            ForEach(field.options, id: \.value) { option in
                                Text(option.label).tag(option.value)
                            }
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(field.title)
                                if scope == .chat {
                                    Text("默认 · \(defaultLabel(field))")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                            }
                        }
                        .disabled(field.title == "发送展示"
                                  && !store.prefs.original)
                    }
                } footer: {
                    Text(footerText)
                }
                if let error {
                    Section {
                        Text(error).foregroundStyle(.red)
                    }
                }
            }
            .navigationTitle("聊天翻译")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                        .disabled(saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("保存") { save() }
                        .disabled(saving)
                }
            }
        }
    }

    private var footerText: String {
        var text = scope == .global
            ? "同步到此服务器的所有设备，保留对话单独设置。"
            : "本对话设置跨设备同步。选「跟随默认」恢复全局设置。"
        if !store.prefs.original { text += "原文缓存已关闭。" }
        text += "翻译会将正文交给插件配置的翻译服务。"
        return text
    }

    private func save() {
        guard store.revision == openedRevision else {
            onNotice?("翻译设置已更改，请重新打开核对")
            dismiss()
            return
        }
        saving = true
        error = nil
        Task {
            do {
                try await store.saveChatOptions(
                    chatKey: chatKey, row: chatDraft, global: globalDraft)
                onSaved?()
                dismiss()
            } catch let apiError as APIError
                where apiError.statusCode == 409 {
                if case .http(_, let detail) = apiError, !detail.isEmpty {
                    onNotice?(detail)
                } else {
                    onNotice?(apiError.localizedDescription)
                }
                dismiss()
            } catch {
                self.error = error.localizedDescription
                saving = false
            }
        }
    }
}

// MARK: - Send preview

/// Sheet content (owns its NavigationStack): the original plus the
/// editable English. Confirm/cancel dismiss first, then invoke the
/// callback; swipe-dismiss is disabled so the choice stays explicit.
struct TranslatePreviewView: View {
    let original: String
    var sourceLabel: String? = nil
    var onConfirm: (String) -> Void
    var onCancel: () -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var edited: String

    init(original: String, sourceLabel: String? = nil, translated: String,
         onConfirm: @escaping (String) -> Void,
         onCancel: @escaping () -> Void) {
        self.original = original
        self.sourceLabel = sourceLabel
        self.onConfirm = onConfirm
        self.onCancel = onCancel
        _edited = State(initialValue: translated)
    }

    private var confirmDisabled: Bool {
        edited.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || edited.count > 16000
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("原文") {
                    Text(original)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                Section {
                    TextEditor(text: $edited)
                        .frame(minHeight: 140)
                        .autocorrectionDisabled(false)
                } header: {
                    Text("发送内容 · 可编辑")
                } footer: {
                    if let sourceLabel {
                        Text(sourceLabel)
                    }
                    Text("\(edited.count) / 16000")
                        .foregroundStyle(edited.count > 16000
                                         ? .red : .secondary)
                }
            }
            .navigationTitle("确认英文译文")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") {
                        dismiss()
                        onCancel()
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("确认发送") {
                        let text = edited
                        dismiss()
                        onConfirm(text)
                    }
                    .disabled(confirmDisabled)
                }
            }
        }
        .interactiveDismissDisabled(true)
    }
}

// MARK: - Plugin settings

/// Push or wrap in a NavigationStack. Loads options on appear;
/// saving splits between /settings and /preferences inside
/// TranslationStore.saveSettings, like the web settings page.
@MainActor
struct TranslateSettingsView: View {
    @ObservedObject var store: TranslationStore

    @State private var options: TranslateOptions?
    @State private var loading = true
    @State private var loadError: String?
    @State private var engine = "model"
    @State private var freeProvider = "google2"
    @State private var allowFreeFallback = false
    @State private var probeStatus = "未测试"
    @State private var probeID: UUID?
    @State private var harness = ""
    @State private var harnessSearch = ""
    @State private var harnessTargets: [TranslateHarnessTarget] = []
    @State private var harnessLoaded = false
    @State private var loadingHarness = false
    @State private var harnessError: String?
    @State private var custom = false
    @State private var url = ""
    @State private var key = ""
    @State private var model = ""
    @State private var modelChoices: [String] = []
    @State private var modelChoice = ""
    @State private var loadingModels = false
    @State private var modelFetchStamp = 0
    @State private var activeModelFetch: Int?
    @State private var tone = "natural"
    @State private var viewMode = "both"
    @State private var sentView = "both"
    @State private var outgoing = false
    @State private var preview = true
    @State private var original = true
    @State private var incoming = false
    @State private var promptEn = ""
    @State private var promptZh = ""
    @State private var saving = false
    @State private var status: String?
    @State private var error: String?

    var body: some View {
        Form {
            if loading {
                Section {
                    HStack(spacing: 10) {
                        ProgressView()
                        Text("正在读取翻译设置…")
                            .foregroundStyle(.secondary)
                    }
                }
            } else if let loadError {
                Section {
                    Text(loadError).foregroundStyle(.red)
                    Button("重试") {
                        Task { await load() }
                    }
                }
            } else if let options {
                engineSection
                if engine == "harness" {
                    harnessSection
                } else if engine == "model" {
                    routeSection(options)
                    modelSection(options)
                }
                if engine != "free", options.allowFreeFallback != nil {
                    Section {
                        Toggle("主引擎失败时允许使用免费接口", isOn: $allowFreeFallback)
                    }
                }
                if engine == "free" || allowFreeFallback { freeSection }
                styleSection
                toggleSection
                if engine != "free" { promptSection(options) }
                saveSection
            }
        }
        .navigationTitle("智能翻译")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            if options == nil { await load() }
        }
        .onChange(of: custom) { _, isCustom in
            // Mirrors web route.onchange; idempotent under fill(),
            // which sets custom/model/url/key to the same values.
            guard let options else { return }
            url = ""
            key = ""
            model = isCustom == options.custom
                ? options.model : (isCustom ? "" : "deepseek-flash")
            resetModelList()
        }
        .onChange(of: url) { _, _ in resetModelList() }
        .onChange(of: key) { _, _ in resetModelList() }
        .onChange(of: modelChoice) { _, choice in
            guard !choice.isEmpty else { return }
            model = choice
            modelChoice = ""
        }
        .onChange(of: freeProvider) { _, _ in resetProbe() }
        .onChange(of: engine) { _, newEngine in
            resetProbe()
            allowFreeFallback = newEngine == options?.engine && options?.allowFreeFallback == true
            // Picker data loads only once the harness side is
            // first shown (fill() landing on a saved harness
            // engine counts); model mode never fetches it.
            if newEngine == "harness" { loadHarnessTargets() }
        }
    }

    private var engineSection: some View {
        Section {
            Picker("翻译引擎", selection: $engine) {
                Text("模型线路").tag("model")
                Text("Harness·Bot").tag("harness")
                Text("免费接口").tag("free")
            }
            .pickerStyle(.segmented)
            .labelsHidden()
        } header: {
            Text("翻译引擎")
        } footer: {
            Text(engine == "harness"
                 ? "翻译请求发给所选 Harness / Bot 会话处理，可能占用其上下文。模型线路配置会保留，切回即恢复。"
                 : engine == "free"
                 ? "无需密钥的公开接口（KISS Translator），可能限流或失效。模型线路配置会保留，切回即恢复。"
                 : "通过服务器配置的模型线路翻译，也可改由某个 Harness / Bot 会话翻译。")
        }
    }

    private func resetProbe() {
        probeID = nil
        probeStatus = "未测试"
    }

    private var freeSection: some View {
        Section {
            Picker("服务商", selection: $freeProvider) {
                Text("Microsoft").tag("microsoft")
                Text("Google").tag("google")
                Text("Google2").tag("google2")
                Text("Yandex Free").tag("yandexfree")
                Text("DeepL Free").tag("deeplfree")
            }
            if options?.allowFreeFallback != nil {
                HStack {
                    Text(probeStatus).foregroundStyle(.secondary)
                    Spacer()
                    Button("测试连接") {
                        let id = UUID()
                        let provider = freeProvider
                        probeID = id
                        probeStatus = "正在测试…"
                        Task {
                            let result: String
                            do {
                                let ms = try await store.api.probeTranslation(provider)
                                result = "可用 · \(ms) ms"
                            } catch {
                                result = "连接失败或已限流"
                            }
                            guard probeID == id, provider == freeProvider else { return }
                            probeStatus = result
                            probeID = nil
                        }
                    }
                    .disabled(probeID != nil)
                }
            }
        } footer: {
            Text(engine == "free"
                ? "待译正文将发送给所选公开服务商。测试只发送固定样例。"
                : "主引擎不可用时，待译正文将发送给所选公开服务商。测试只发送固定样例。")
        }
    }

    /// Harness target picker: external bots ("ext:<name>") plus
    /// harness panes (pane ref), the handoff compressor list
    /// widened with ext bots. Search mirrors HandoffView
    /// (sidebar content search, `#N` exact); unlike handoff,
    /// filtering never moves the selection — the saved target
    /// stays pinned in the 已选 row until another row is tapped.
    private var harnessSection: some View {
        let shown = filteredHarnessTargets
        return Section {
            LabeledContent("已选", value: selectedHarnessLabel)
                .font(.callout)
            if !harnessLoaded && harnessError == nil {
                HStack(spacing: 10) {
                    ProgressView()
                    Text("正在读取 Harness / Bot…")
                        .foregroundStyle(.secondary)
                }
            } else if let harnessError, harnessTargets.isEmpty {
                Text(harnessError).foregroundStyle(.red)
                Button("重试") { loadHarnessTargets(force: true) }
            } else if harnessLoaded && harnessTargets.isEmpty {
                Text("没有可用的 Harness 或 Bot，请先打开一个 Harness 会话或创建外部 Bot。")
                    .foregroundStyle(.secondary)
            } else {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .foregroundStyle(.secondary)
                    TextField("搜索编号、主机、会话或 Bot",
                              text: $harnessSearch)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    if !harnessSearch.isEmpty {
                        Button {
                            harnessSearch = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("清除搜索")
                    }
                }
                if shown.isEmpty {
                    Text("没有匹配的会话")
                        .foregroundStyle(.secondary)
                }
                ForEach(Array(shown.prefix(80))) { target in
                    Button {
                        harness = target.id
                    } label: {
                        TranslateHarnessRow(
                            target: target,
                            selected: target.id == harness)
                            .equatable()
                    }
                    .buttonStyle(.plain)
                }
            }
        } header: {
            HStack {
                Text("翻译会话")
                Spacer()
                Button("刷新") { loadHarnessTargets(force: true) }
                    .font(.caption)
                    .disabled(loadingHarness)
            }
        } footer: {
            if harnessLoaded && !harnessTargets.isEmpty {
                Text(shown.count > 80
                     ? "共 \(harnessTargets.count) 个目标，匹配 \(shown.count) 个，仅显示前 80 个，请搜索缩小范围。支持编号、主机、Bot 名称、多词与简繁匹配。"
                     : "共 \(harnessTargets.count) 个目标，当前显示 \(shown.count) 个。支持编号、主机、Bot 名称、多词与简繁匹配。")
            }
        }
    }

    private var selectedHarnessLabel: String {
        if harness.isEmpty { return "未选择" }
        if let target = harnessTargets.first(where: {
            $0.id == harness
        }) {
            return target.label
        }
        // Saved target not in the current list (pane closed,
        // bot removed, or list not loaded yet): show the raw
        // ref so the current setting is never invisible.
        return harnessLoaded ? "\(harness)（当前不可用）" : harness
    }

    private var filteredHarnessTargets: [TranslateHarnessTarget] {
        let terms = PaneContentSearch.terms(from: harnessSearch)
        guard !terms.isEmpty else { return harnessTargets }
        return harnessTargets.filter { target in
            terms.allSatisfy { term in
                if PaneContentSearch.isNumberTerm(term) {
                    return target.number.map {
                        term == "#\($0)"
                    } ?? false
                }
                return PaneContentSearch.matches(
                    target.haystack, terms: [term])
            }
        }
    }

    /// One fetch per settings visit (刷新 forces another):
    /// hosts for harness panes and the ext-bot list in
    /// parallel, then Bot names for bot-chat panes, like
    /// HandoffView.refreshPanesAndBotNames. An ext-bot read
    /// failure (e.g. non-admin) only drops those rows.
    private func loadHarnessTargets(force: Bool = false) {
        guard force || (!harnessLoaded && !loadingHarness)
        else { return }
        loadingHarness = true
        harnessError = nil
        Task {
            do {
                async let hostsTask = store.api.hosts(refresh: false)
                let extBots = try? await store.api.extBots()
                let hosts = try await hostsTask
                let panes = hosts
                    .flatMap { $0.panes ?? [] }
                    .filter { $0.isHandoffAgent }
                let botHosts = panes.compactMap { pane -> String? in
                    Self.botKey(pane) == nil
                        ? nil : (pane.hostId ?? "localhost")
                }
                var botNames: [String: String] = [:]
                if !botHosts.isEmpty {
                    botNames = await store.api.handoffBotNames(
                        hosts: botHosts)
                }
                var targets: [TranslateHarnessTarget] = []
                for bot in extBots?.bots ?? [] {
                    // Wire value is the relay mailbox ref
                    // "ext:<name>"; the #number is display /
                    // search only.
                    let number = bot.number
                    targets.append(TranslateHarnessTarget(
                        id: "ext:\(bot.name)", number: number,
                        label: number.map {
                            "#\($0) · Bot · \(bot.label)"
                        } ?? "Bot · \(bot.label)",
                        subtitle: (bot.waiting ?? 0) > 0
                            ? "外部 Bot · \(bot.waiting ?? 0) 条待处理"
                            : "外部 Bot",
                        haystack: "\(bot.label) \(bot.name) ext:\(bot.name) "
                            + (number.map { "#\($0) \($0) " } ?? "")
                            + "bot 外部"))
                }
                for pane in panes {
                    let label = Self.paneLabel(pane, botNames: botNames)
                    targets.append(TranslateHarnessTarget(
                        id: pane.id, number: pane.number,
                        label: label,
                        subtitle: Self.paneSubtitle(pane),
                        haystack: Self.paneHaystack(
                            pane, label: label, botNames: botNames)))
                }
                var seen: Set<String> = []
                harnessTargets = targets.filter {
                    seen.insert($0.id).inserted
                }
                harnessLoaded = true
            } catch {
                harnessError = error.localizedDescription
            }
            loadingHarness = false
        }
    }

    /// "host/botId" for a Bot pane (web bot key), nil otherwise
    /// — same helpers as HandoffView, kept minimal here.
    private static func botKey(_ pane: Pane) -> String? {
        guard let botChat = pane.botChat, !botChat.isEmpty else {
            return nil
        }
        let botId = botChat.split(separator: "/").first
            .map(String.init) ?? botChat
        return (pane.hostId ?? "localhost") + "/" + botId
    }

    private static func botLabel(_ pane: Pane,
                                 botNames: [String: String])
        -> String? {
        guard let key = botKey(pane) else { return nil }
        let fallback = key.split(separator: "/").last
            .map(String.init) ?? key
        return "Bot · " + (botNames[key] ?? fallback)
    }

    /// "#N Bot · name · title" (web option label).
    private static func paneLabel(_ pane: Pane,
                                  botNames: [String: String]) -> String {
        var parts: [String] = []
        if let number = pane.number { parts.append("#\(number)") }
        if let bot = botLabel(pane, botNames: botNames) {
            parts.append(bot)
        }
        parts.append(pane.displayTitle)
        return parts.joined(separator: " · ")
    }

    private static func paneSubtitle(_ pane: Pane) -> String {
        var parts = [pane.hostName ?? pane.hostId, pane.session,
                     pane.windowName, pane.provider ?? pane.command,
                     pane.path]
            .compactMap { $0 }
            .filter { !$0.isEmpty }
        if !pane.hasChat { parts.append("无对话记录") }
        return parts.joined(separator: " · ")
    }

    private static func paneHaystack(_ pane: Pane, label: String,
                                     botNames: [String: String])
        -> String {
        [label, pane.customName, pane.title, pane.target,
         pane.command, pane.provider, pane.id, pane.path,
         pane.session, pane.window, pane.windowName,
         pane.hostName, pane.hostId,
         pane.number.map(String.init),
         pane.number.map { "#\($0)" },
         pane.number.map { (pane.prefix ?? "") + "#\($0)" },
         botLabel(pane, botNames: botNames), botKey(pane),
         pane.botChat]
            .compactMap { $0 }
            .joined(separator: " ")
    }

    private func routeSection(_ options: TranslateOptions) -> some View {
        Section {
            Picker("服务线路", selection: $custom) {
                Text("服务器默认").tag(false)
                Text("自定义 · OpenAI 兼容").tag(true)
            }
            if custom {
                TextField("基础 URL（https://…/v1）", text: $url)
                    .keyboardType(.URL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                SecureField(
                    options.custom ? "API Key（已保存，留空沿用）"
                                   : "API Key（请填写密钥）",
                    text: $key)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
            }
        } header: {
            Text("智能翻译")
        } footer: {
            Text(custom
                 ? "仅支持公网 HTTPS。地址与密钥只写入服务器，更换时请同时填写。"
                 : ((options.defaultReady ?? options.ready) ? "服务器默认线路已配置" : "服务器默认线路未配置"))
        }
    }

    private func modelSection(_ options: TranslateOptions) -> some View {
        Section {
            TextField("翻译模型（手填或从列表选择）", text: $model)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
            HStack {
                Button(loadingModels ? "获取中…" : "获取列表") {
                    fetchModels()
                }
                .disabled(loadingModels || saving)
                Spacer()
                if !modelChoices.isEmpty {
                    Picker("选择翻译模型", selection: $modelChoice) {
                        Text("选择模型").tag("")
                        ForEach(modelChoices, id: \.self) { name in
                            Text(name).tag(name)
                        }
                    }
                    .labelsHidden()
                }
            }
        }
    }

    private var styleSection: some View {
        Section {
            if engine != "free" {
                Picker("翻译风格", selection: $tone) {
                    Text("自然流畅").tag("natural")
                    Text("技术 · 保留术语").tag("technical")
                    Text("忠实直译").tag("literal")
                }
            }
            Picker("发送展示", selection: $sentView) {
                Text("双语 · 原文在上").tag("both")
                Text("只显示英文译文").tag("only")
            }
            .disabled(!original)
            Picker("回复展示", selection: $viewMode) {
                Text("原文与中文对照").tag("both")
                Text("只看中文").tag("only")
            }
        }
    }

    private var toggleSection: some View {
        Section {
            Toggle("发送前译为英文", isOn: $outgoing)
            Toggle("发送前预览并确认英文译文（关闭后直接发送）",
                   isOn: $preview)
            Toggle("在各设备本地缓存发送原文", isOn: $original)
            Toggle("自动翻译最新完整回复", isOn: $incoming)
        } footer: {
            Text("每台设备最多保留 100 条原文，原文不会同步。"
                 + "关闭后各设备同步时会清空缓存。")
        }
    }

    private func promptSection(_ options: TranslateOptions) -> some View {
        Section {
            DisclosureGroup("翻译提示词") {
                VStack(alignment: .leading, spacing: 6) {
                    Text("发送 · 英文").font(.caption)
                        .foregroundStyle(.secondary)
                    TextEditor(text: $promptEn)
                        .frame(minHeight: 84)
                        .autocorrectionDisabled()
                    Text("\(promptEn.count) / 2000")
                        .font(.caption)
                        .foregroundStyle(promptEn.count > 2000
                                         ? .red : .secondary)
                    Text("回复 · 中文").font(.caption)
                        .foregroundStyle(.secondary)
                    TextEditor(text: $promptZh)
                        .frame(minHeight: 84)
                        .autocorrectionDisabled()
                    Text("\(promptZh.count) / 2000")
                        .font(.caption)
                        .foregroundStyle(promptZh.count > 2000
                                         ? .red : .secondary)
                    Button("恢复默认提示词") {
                        promptEn = options.defaults.en
                        promptZh = options.defaults.zh
                    }
                }
            }
        } footer: {
            Text("两份提示词由此服务器共用。系统会保留目标语言和 "
                 + "Markdown 保护规则。")
        }
    }

    private var saveSection: some View {
        Section {
            Button(saving ? "保存中…" : "保存翻译设置") { save() }
                .disabled(saving || loadingModels)
            if let status {
                Text(status).foregroundStyle(.secondary)
            }
            if let error {
                Text(error).foregroundStyle(.red)
            }
        } footer: {
            Text(engine == "free"
                ? "设置同步到此服务器。请勿翻译敏感内容。"
                : "设置同步到此服务器。翻译可能计费，请勿翻译敏感内容。")
        }
    }

    private func resetModelList() {
        modelFetchStamp += 1
        activeModelFetch = nil
        loadingModels = false
        modelChoices = []
        modelChoice = ""
    }

    private func fill(from options: TranslateOptions) {
        let prefs = store.prefs
        tone = prefs.tone
        viewMode = prefs.view
        sentView = prefs.sentView
        outgoing = prefs.outgoing
        preview = prefs.preview
        original = prefs.original
        incoming = prefs.incoming
        promptEn = options.prompts.en
        promptZh = options.prompts.zh
        url = ""
        key = ""
        model = options.model
        custom = options.custom
        harness = options.harness
        engine = options.engine
        freeProvider = options.freeProvider
        allowFreeFallback = options.allowFreeFallback ?? false
        resetModelList()
    }

    private func load() async {
        loading = true
        loadError = nil
        do {
            let loaded = try await store.loadOptions()
            options = loaded
            fill(from: loaded)
        } catch {
            loadError = error.localizedDescription
        }
        loading = false
    }

    private func fetchModels() {
        modelFetchStamp += 1
        let stamp = modelFetchStamp
        activeModelFetch = stamp
        loadingModels = true
        error = nil
        Task {
            do {
                let models = try await store.fetchModels(
                    custom: custom, url: url, key: key)
                if stamp == modelFetchStamp {
                    modelChoices = models
                    status = models.isEmpty ? "列表为空，请手填" : nil
                }
            } catch {
                if stamp == modelFetchStamp {
                    self.error = error.localizedDescription
                }
            }
            if activeModelFetch == stamp {
                activeModelFetch = nil
                loadingModels = false
            }
        }
    }

    private func save() {
        guard let options else { return }
        let prompts = engine == "free" ? options.prompts : TranslatePrompts(
            en: promptEn.trimmingCharacters(in: .whitespacesAndNewlines),
            zh: promptZh.trimmingCharacters(in: .whitespacesAndNewlines))
        guard !prompts.en.isEmpty, !prompts.zh.isEmpty,
              prompts.en.count <= 2000, prompts.zh.count <= 2000 else {
            error = "请填写两份翻译提示词，每份最多 2000 字"
            return
        }
        if engine == "model" {
            guard !model.trimmingCharacters(
                in: .whitespacesAndNewlines).isEmpty else {
                error = "请检查模型名称"
                return
            }
        }
        var prefs = store.prefs
        prefs.tone = tone
        prefs.view = viewMode
        prefs.sentView = sentView
        prefs.outgoing = outgoing
        prefs.preview = preview
        prefs.original = original
        prefs.incoming = incoming
        // Web settings save: an explicit incoming-off survives only
        // while auto-translate stays off.
        prefs.incomingOff = store.prefs.incomingOff && !incoming
        saving = true
        status = nil
        error = nil
        resetModelList()
        Task {
            do {
                let saved = try await store.saveSettings(
                    options: options, custom: engine == "model" ? custom : options.custom,
                    url: engine == "model" ? url : "", key: engine == "model" ? key : "",
                    model: engine == "model" ? model : options.model, prompts: prompts,
                    engine: engine, harness: engine == "harness" ? harness : options.harness,
                    freeProvider: (engine == "free" || allowFreeFallback) ? freeProvider : options.freeProvider,
                    allowFreeFallback: engine != "free" && allowFreeFallback,
                    preferences: prefs)
                self.options = saved
                fill(from: saved)
                status = "已保存"
            } catch {
                self.error = error.localizedDescription
            }
            saving = false
        }
    }
}

/// One selectable translation target: `id` is the wire value
/// saved as `harness` (pane ref, or "ext:<name>" for an
/// external bot); label/subtitle/haystack are precomputed at
/// load so search and row renders do no string building.
private struct TranslateHarnessTarget: Identifiable, Equatable {
    var id: String
    var number: Int?
    var label: String
    var subtitle: String
    var haystack: String
}

/// Picker row, Equatable so a search keystroke or selection
/// tap re-renders only rows whose target/selection changed
/// (same row shape as HandoffView's pane picker).
private struct TranslateHarnessRow: View, Equatable {
    var target: TranslateHarnessTarget
    var selected: Bool

    static func == (lhs: TranslateHarnessRow,
                    rhs: TranslateHarnessRow) -> Bool {
        lhs.target == rhs.target && lhs.selected == rhs.selected
    }

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: selected
                  ? "checkmark.circle.fill" : "circle")
                .foregroundStyle(selected
                                 ? Color.accentColor
                                 : Color.secondary)
            VStack(alignment: .leading, spacing: 2) {
                Text(target.label)
                    .lineLimit(1)
                    .foregroundStyle(.primary)
                if !target.subtitle.isEmpty {
                    Text(target.subtitle)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
            }
            Spacer()
        }
        .contentShape(Rectangle())
    }
}
