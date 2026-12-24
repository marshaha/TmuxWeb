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
        text += "翻译会将正文交给插件配置的模型。"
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
    var onConfirm: (String) -> Void
    var onCancel: () -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var edited: String

    init(original: String, translated: String,
         onConfirm: @escaping (String) -> Void,
         onCancel: @escaping () -> Void) {
        self.original = original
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
                routeSection(options)
                modelSection(options)
                styleSection
                toggleSection
                promptSection(options)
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
                 : summaryText(options))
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
        } footer: {
            Text(summaryText(options))
        }
    }

    private var styleSection: some View {
        Section {
            Picker("翻译风格", selection: $tone) {
                Text("自然流畅").tag("natural")
                Text("技术 · 保留术语").tag("technical")
                Text("忠实直译").tag("literal")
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
            Text("默认设置同步到此服务器的所有主控制台。翻译会把单条"
                 + "正文交给所选模型，可能计费。请勿发送敏感内容。")
        }
    }

    private func summaryText(_ options: TranslateOptions) -> String {
        (options.ready ? "已配置" : "尚未配置")
            + " · 线路和模型由此服务器共用。切回默认并保存将移除自定义配置。"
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
        let prompts = TranslatePrompts(
            en: promptEn.trimmingCharacters(in: .whitespacesAndNewlines),
            zh: promptZh.trimmingCharacters(in: .whitespacesAndNewlines))
        guard !prompts.en.isEmpty, !prompts.zh.isEmpty,
              prompts.en.count <= 2000, prompts.zh.count <= 2000 else {
            error = "请填写两份翻译提示词，每份最多 2000 字"
            return
        }
        guard !model.trimmingCharacters(in: .whitespacesAndNewlines)
            .isEmpty else {
            error = "请检查模型名称"
            return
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
                    options: options, custom: custom, url: url, key: key,
                    model: model, prompts: prompts, preferences: prefs)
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
