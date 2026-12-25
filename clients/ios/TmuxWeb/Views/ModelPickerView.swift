import SwiftUI

/// Model (+ effort) picker for one pane. Matches the existing view
/// convention `init(client:pane:)` (cf. ChatView / FilesView).
struct ModelPickerView: View {
    let client: APIClient
    let pane: Pane
    var onSwitched: ((ModelSwitchResult) -> Void)? = nil

    /// First paint from the cached catalog (7d TTL); load() then
    /// refreshes and re-saves. Current-model marks may be stale
    /// until the refresh lands.
    init(client: APIClient, pane: Pane,
         onSwitched: ((ModelSwitchResult) -> Void)? = nil) {
        self.client = client
        self.pane = pane
        self.onSwitched = onSwitched
        let cached = OfflineCache.cachedModels(paneId: pane.id)
        _catalog = State(initialValue: cached)
        _loading = State(initialValue: cached == nil)
        _expandedProviders = State(initialValue:
            UserDefaults.standard.dictionary(
                forKey: Self.groupExpandedKey) as? [String: Bool] ?? [:])
        _currentGroupProvider = State(initialValue:
            cached.flatMap { Self.currentGroup(in: $0) })
    }

    @Environment(\.dismiss) private var dismiss
    @State private var catalog: ModelCatalog?
    @State private var loading = true
    @State private var switching: String?
    @State private var error: String?
    @State private var pendingEffort: PendingChoice?
    /// Interface-mode (native ⇄ structured) state. Fetched
    /// when the picker opens and again only when the pane's
    /// interface_revision changes under it (another face
    /// switched; rides the existing hosts poll, no new
    /// polling) or after a 409. Nil while loading / on error —
    /// the section still shows, with the reason.
    @State private var interfaceInfo: InterfaceModeInfo?
    @State private var interfaceLoading = false
    @State private var interfaceLoadError: String?
    @State private var confirmingInterfaceSwitch = false
    @State private var switchingInterface = false
    @State private var interfaceError: String?
    /// Local composer draft exists for this pane (read once
    /// per load from its isolated draft key; never written
    /// here, so switching cannot clobber the draft).
    @State private var hasLocalDraft = false
    /// Provider-group collapse state, persisted locally per
    /// provider name. A provider with no saved state defaults
    /// to expanded only when it holds the current model, so
    /// long catalogs (axera) open short.
    @State private var expandedProviders: [String: Bool] = [:]
    /// Group holding the current model, computed once per
    /// catalog load instead of scanning models in body.
    @State private var currentGroupProvider: String?

    private static let groupExpandedKey = "modelPickerGroupExpanded"

    private static func currentGroup(in catalog: ModelCatalog) -> String? {
        for group in catalog.groups {
            if group.models.contains(where: {
                catalog.isCurrent(model: $0, groupProvider: group.provider)
            }) {
                return group.provider
            }
        }
        if let currentProvider = catalog.currentProvider,
           catalog.groups.contains(where: { $0.provider == currentProvider }) {
            return currentProvider
        }
        return nil
    }

    private struct PendingChoice: Identifiable {
        var model: String
        var provider: String?
        var efforts: [String]
        var id: String { (provider ?? "") + "/" + model }
    }

    var body: some View {
        List {
            interfaceSection
            if let catalog {
                Section {
                    LabeledContent("Provider", value: catalog.providerLabel ?? catalog.provider ?? "-")
                    LabeledContent("当前模型", value: currentText(catalog))
                    if let effort = catalog.currentEffort, !effort.isEmpty {
                        LabeledContent("当前 Effort", value: effort)
                    }
                }
                if catalog.pickerOnly && catalog.presets.isEmpty && catalog.groups.isEmpty {
                    Section {
                        Label("此 agent 只能用终端内的原生选择器切换模型",
                              systemImage: "terminal")
                            .font(.callout).foregroundStyle(.secondary)
                    }
                }
                if !catalog.groups.isEmpty {
                    ForEach(catalog.groups) { group in
                        groupSection(catalog: catalog, group: group)
                    }
                } else if !catalog.presets.isEmpty {
                    Section("模型") {
                        ForEach(catalog.presets, id: \.self) { model in
                            modelRow(catalog: catalog, model: model, groupProvider: nil)
                        }
                    }
                } else if !catalog.pickerOnly {
                    Section {
                        Text("没有可切换的模型目录").foregroundStyle(.secondary)
                    }
                }
                if let error {
                    Section {
                        Text(error).font(.callout).foregroundStyle(.red)
                    }
                }
            } else if loading {
QuoteView(label: "加载模型…")
            } else if let error {
                Section {
                    Text(error).font(.callout).foregroundStyle(.red)
                }
            }
        }
        .navigationTitle("切换模型")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    Task { await load() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .accessibilityLabel("刷新")
            }
        }
        .task {
            async let interface: Void = loadInterfaceMode()
            await load()
            await interface
        }
        .onChange(of: pane.effectiveInterfaceRevision) { _, _ in
            // Another face switched this pane: refresh the
            // mode display. Our own in-flight switch is
            // authoritative, so it is not second-guessed.
            guard !switchingInterface else { return }
            Task { await loadInterfaceMode() }
        }
        .confirmationDialog("选择 Effort", isPresented: effortPresented,
                            titleVisibility: .visible, presenting: pendingEffort) { choice in
            ForEach(choice.efforts, id: \.self) { effort in
                Button(effort) {
                    pendingEffort = nil
                    Task { await switchTo(model: choice.model, provider: choice.provider, effort: effort) }
                }
            }
            Button("不改 Effort") {
                pendingEffort = nil
                Task { await switchTo(model: choice.model, provider: choice.provider, effort: nil) }
            }
            Button("取消", role: .cancel) { pendingEffort = nil }
        } message: { choice in
            Text(choice.model)
        }
        .confirmationDialog(interfaceConfirmTitle,
                            isPresented: $confirmingInterfaceSwitch,
                            titleVisibility: .visible) {
            if interfaceBlockers.isEmpty {
                Button("切换到\(interfaceNextLabel)") {
                    Task { await switchInterface(onBusy: "reject") }
                }
            } else {
                // Blockers are explicit, never silently dropped:
                // wait for the queue/turn, cancel the queue, or
                // abandon the switch.
                Button("等排队完成再切换") {
                    Task { await switchInterface(onBusy: "wait") }
                }
                Button("取消队列并切换", role: .destructive) {
                    Task { await switchInterface(onBusy: "cancel") }
                }
            }
            Button("放弃", role: .cancel) {}
        } message: {
            Text(interfaceConfirmMessage)
        }
    }

    // MARK: - interface mode section

    /// The section is shown for every harness that has an
    /// interface mode; eligibility only decides whether the
    /// switch button is enabled and which reason is printed.
    /// (Regression: a kimi pane whose sleepOwner/host guard
    /// failed used to hide the whole section silently.)
    private var interfaceProvider: String? {
        guard let provider = pane.provider,
              InterfaceDefaults.supportsDefault(provider)
        else { return nil }
        return provider
    }

    /// Reasons decidable client-side, before any request.
    /// Non-local also skips the GET: this server cannot see
    /// that pane's real mode, so guessing would mislead.
    private var clientIneligibleReason: String? {
        guard let provider = interfaceProvider else { return nil }
        let host = pane.hostId ?? "localhost"
        if !(pane.prefix ?? "").isEmpty
            || (host != "localhost" && !host.isEmpty) {
            return "非本机窗格，请在所属主机切换界面"
        }
        if !(pane.sleepSession ?? "").isEmpty {
            return "会话休眠中，唤醒后才能切换界面"
        }
        if provider != "hermes" && provider != "agy"
            && pane.sleepOwner != provider {
            return "非托管旧进程：此会话不是由 TmuxWeb 托管启动的，不能原地切换界面；新建会话时可选默认界面"
        }
        return nil
    }

    private var isNonLocalPane: Bool {
        let host = pane.hostId ?? "localhost"
        return !(pane.prefix ?? "").isEmpty
            || (host != "localhost" && !host.isEmpty)
    }

    private var interfaceNextMode: String {
        interfaceInfo?.mode == "structured" ? "native" : "structured"
    }

    private func interfaceLabel(_ mode: String?) -> String {
        guard let mode, let provider = pane.provider,
              let harness = InterfaceDefaults.harness(provider)
        else { return "未知" }
        return harness.modeLabel(mode)
    }

    private var interfaceNextLabel: String {
        interfaceLabel(interfaceNextMode)
    }

    private var interfaceProviderName: String {
        guard let provider = pane.provider,
              let harness = InterfaceDefaults.harness(provider)
        else { return pane.provider ?? "" }
        return harness.label
    }

    private var interfaceBlockers: InterfaceBlockers {
        interfaceInfo?.blockers ?? InterfaceBlockers()
    }

    private var interfaceEligible: Bool {
        guard let info = interfaceInfo else { return false }
        return info.isEligible && clientIneligibleReason == nil
    }

    /// Server reason wins; the client-side reason and the
    /// load error are the fallbacks, so the sheet always
    /// explains a disabled switch.
    private var interfaceReason: String? {
        if let reason = interfaceInfo?.reason, !reason.isEmpty {
            return reason
        }
        if let interfaceLoadError { return interfaceLoadError }
        return clientIneligibleReason
    }

    private var interfaceConfirmTitle: String {
        "切换到\(interfaceNextLabel)？"
    }

    private var interfaceConfirmMessage: String {
        var lines: [String] = []
        if pane.provider == "hermes" {
            lines.append("保留 Hermes 终端，普通消息改用\(interfaceNextLabel)。斜杠命令仍走终端。")
        } else {
            lines.append("将重启此窗格的 \(interfaceProviderName) 并续接原对话。")
        }
        if !interfaceBlockers.isEmpty {
            lines.append("当前阻塞："
                + interfaceBlockers.descriptions.joined(separator: "、")
                + "。等排队完成会等它们处理完再切换；取消队列会丢弃排队中的消息。")
        }
        if hasLocalDraft {
            lines.append("注意：本机输入框有未发送草稿。草稿按窗格隔离保存，切换不会删除它；但终端里未提交的输入可能让服务端拒绝切换，请先清空终端输入。")
        }
        return lines.joined(separator: "\n")
    }

    @ViewBuilder
    private var interfaceSection: some View {
        if interfaceProvider != nil {
            InterfaceModeSectionView(
                currentLabel: interfaceInfo == nil
                    ? (interfaceLoading ? "加载中…" : "未知")
                    : interfaceLabel(interfaceInfo?.mode),
                nextLabel: interfaceNextLabel,
                providerName: interfaceProviderName,
                isHermes: pane.provider == "hermes",
                eligible: interfaceEligible,
                loading: interfaceLoading,
                switching: switchingInterface,
                modelSwitching: switching != nil,
                reason: interfaceEligible ? nil : interfaceReason,
                blockers: interfaceBlockers.descriptions,
                hasLocalDraft: hasLocalDraft,
                error: interfaceError,
                onSwitch: { confirmingInterfaceSwitch = true },
                onRefresh: { Task { await loadInterfaceMode() } })
                .equatable()
        }
    }

    private func loadInterfaceMode() async {
        guard let provider = interfaceProvider,
              !interfaceLoading else { return }
        // Draft isolation: read-only peek at this pane's own
        // draft key for the warning; never write it here.
        let draft = UserDefaults.standard
            .string(forKey: "draft-\(pane.id)") ?? ""
        hasLocalDraft = !draft.trimmingCharacters(
            in: .whitespacesAndNewlines).isEmpty
        if isNonLocalPane {
            interfaceInfo = nil
            interfaceLoadError = clientIneligibleReason
            return
        }
        interfaceLoading = true
        defer { interfaceLoading = false }
        do {
            interfaceInfo = try await client.interfaceMode(
                paneId: pane.id, provider: provider)
            interfaceLoadError = nil
        } catch {
            // 409 detail is the reason (old server / busy /
            // draft); show it instead of hiding the section.
            interfaceLoadError = error.localizedDescription
        }
    }

    private func switchInterface(onBusy: String) async {
        guard let provider = interfaceProvider,
              let info = interfaceInfo,
              !switchingInterface else { return }
        let next = interfaceNextMode
        switchingInterface = true
        interfaceError = nil
        defer { switchingInterface = false }
        do {
            let result = try await client.switchInterfaceMode(
                paneId: pane.id, provider: provider,
                mode: next, session: info.session ?? "",
                child: info.child ?? 0,
                revision: info.revision, onBusy: onBusy)
            interfaceInfo = InterfaceModeInfo(
                session: result.session ?? info.session,
                mode: result.mode ?? next, child: info.child,
                revision: result.revision ?? info.revision,
                eligible: true, reason: "",
                blockers: InterfaceBlockers())
            // Web closes the model menu on switch; reopening
            // refetches the (now changed) child identity
            // instead of echoing the stale one.
            dismiss()
        } catch let apiError as APIError {
            // 409: show the server's reason, then refresh the
            // authoritative mode/revision/blockers so the next
            // attempt echoes fresh state.
            interfaceError = apiError.localizedDescription
            if apiError.statusCode == 409 {
                await loadInterfaceMode()
            }
        } catch {
            interfaceError = error.localizedDescription
        }
    }

    private var effortPresented: Binding<Bool> {
        Binding(get: { pendingEffort != nil }, set: { if !$0 { pendingEffort = nil } })
    }

    private func currentText(_ catalog: ModelCatalog) -> String {
        if let current = catalog.current, !current.isEmpty { return current }
        if let preset = catalog.currentPreset, !preset.isEmpty { return preset }
        return "-"
    }

    @ViewBuilder
    private func modelRow(catalog: ModelCatalog, model: String, groupProvider: String?) -> some View {
        let isCurrent = catalog.isCurrent(model: model, groupProvider: groupProvider)
        Button {
            let efforts = catalog.efforts(for: model)
            if efforts.isEmpty {
                Task { await switchTo(model: model, provider: groupProvider, effort: nil) }
            } else {
                pendingEffort = PendingChoice(model: model, provider: groupProvider, efforts: efforts)
            }
        } label: {
            HStack {
                Text(model).foregroundStyle(.primary)
                Spacer()
                if switching == model {
                    ProgressView().controlSize(.small)
                } else if isCurrent {
                    Image(systemName: "checkmark").foregroundStyle(.blue)
                }
            }
        }
        .disabled(switching != nil || switchingInterface)
    }

    private func isGroupExpanded(_ group: ModelGroup) -> Bool {
        if let saved = expandedProviders[group.provider] {
            return saved
        }
        return group.provider == currentGroupProvider
    }

    private func toggleGroup(_ group: ModelGroup) {
        let next = !isGroupExpanded(group)
        withAnimation(.easeInOut(duration: 0.2)) {
            expandedProviders[group.provider] = next
        }
        UserDefaults.standard.set(expandedProviders,
                                  forKey: Self.groupExpandedKey)
    }

    /// One provider group: tappable header (name, model
    /// count, current badge, chevron); model rows are only
    /// built while expanded, so collapsed long groups cost
    /// one row each.
    @ViewBuilder
    private func groupSection(catalog: ModelCatalog,
                              group: ModelGroup) -> some View {
        let expanded = isGroupExpanded(group)
        Section {
            Button {
                toggleGroup(group)
            } label: {
                HStack(spacing: 8) {
                    Text(group.provider)
                        .font(.headline)
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Text("\(group.models.count)")
                        .font(.caption.monospaced())
                        .foregroundStyle(.secondary)
                    if group.provider == currentGroupProvider {
                        Text("当前")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(.blue)
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                        .rotationEffect(.degrees(expanded ? 90 : 0))
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(
                "\(group.provider)，\(group.models.count) 个模型，"
                + (expanded ? "已展开" : "已折叠"))
            if expanded {
                ForEach(group.models, id: \.self) { model in
                    modelRow(catalog: catalog, model: model,
                             groupProvider: group.provider)
                }
            }
        }
    }

    private func load() async {
        loading = true
        defer { loading = false }
        do {
            catalog = try await client.modelCatalogCaching(pane: pane)
            if let catalog {
                currentGroupProvider = Self.currentGroup(in: catalog)
            }
            error = nil
        } catch let apiError as APIError {
            // 422 = pane is not an agent with a model picker.
            if case .http(422, let detail) = apiError {
                error = detail.isEmpty ? "此 pane 不支持切换模型" : "不支持切换模型：\(detail)"
            } else {
                error = apiError.localizedDescription
            }
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func switchTo(model: String, provider: String?, effort: String?) async {
        switching = model
        defer { switching = nil }
        do {
            let result = try await client.switchModel(
                pane: pane, model: model, provider: provider, effort: effort)
            error = nil
            onSwitched?(result)
            await load()
            dismiss()
        } catch let apiError as APIError {
            if case .http(422, let detail) = apiError {
                error = detail.isEmpty ? "该模型/Effort 组合不受支持" : "不受支持：\(detail)"
            } else {
                error = apiError.localizedDescription
            }
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// 会话界面 section of the model sheet: current mode and the
/// switch button are always rendered for claude/kimi/agy/
/// hermes; ineligibility shows its reason with the button
/// disabled instead of hiding the section. Equatable on its
/// value inputs (closures excluded) so catalog refreshes and
/// unrelated state changes skip re-rendering it.
private struct InterfaceModeSectionView: View, Equatable {
    var currentLabel: String
    var nextLabel: String
    var providerName: String
    var isHermes: Bool
    var eligible: Bool
    var loading: Bool
    var switching: Bool
    var modelSwitching: Bool
    var reason: String?
    var blockers: [String]
    var hasLocalDraft: Bool
    var error: String?
    var onSwitch: () -> Void
    var onRefresh: () -> Void

    static func == (lhs: InterfaceModeSectionView,
                    rhs: InterfaceModeSectionView) -> Bool {
        lhs.currentLabel == rhs.currentLabel
            && lhs.nextLabel == rhs.nextLabel
            && lhs.providerName == rhs.providerName
            && lhs.isHermes == rhs.isHermes
            && lhs.eligible == rhs.eligible
            && lhs.loading == rhs.loading
            && lhs.switching == rhs.switching
            && lhs.modelSwitching == rhs.modelSwitching
            && lhs.reason == rhs.reason
            && lhs.blockers == rhs.blockers
            && lhs.hasLocalDraft == rhs.hasLocalDraft
            && lhs.error == rhs.error
    }

    var body: some View {
        Section("会话界面") {
            LabeledContent("当前界面", value: currentLabel)
            Button {
                onSwitch()
            } label: {
                HStack {
                    Text("切换到\(nextLabel)")
                    Spacer()
                    if switching || loading {
                        ProgressView().controlSize(.small)
                    }
                }
            }
            .disabled(!eligible || switching || loading || modelSwitching)
            if switching {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text(isHermes
                         ? "正在切换发送方式…"
                         : "正在恢复 \(providerName) 对话…")
                        .font(.callout).foregroundStyle(.secondary)
                }
            }
            if !blockers.isEmpty {
                Label("切换阻塞：" + blockers.joined(separator: "、"),
                      systemImage: "exclamationmark.triangle")
                    .font(.callout).foregroundStyle(.orange)
            }
            if hasLocalDraft {
                Label("本机有未发送草稿，切换不会删除它；终端内未提交输入可能被服务端拒绝",
                      systemImage: "pencil.line")
                    .font(.callout).foregroundStyle(.orange)
            }
            if let reason {
                Text(reason)
                    .font(.callout).foregroundStyle(.secondary)
            }
            if let error {
                Text(error)
                    .font(.callout).foregroundStyle(.red)
            }
            Button {
                onRefresh()
            } label: {
                Label("刷新界面状态", systemImage: "arrow.clockwise")
            }
            .disabled(loading || switching)
        }
    }
}
