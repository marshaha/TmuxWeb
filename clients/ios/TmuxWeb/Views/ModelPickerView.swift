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
    }

    @Environment(\.dismiss) private var dismiss
    @State private var catalog: ModelCatalog?
    @State private var loading = true
    @State private var switching: String?
    @State private var error: String?
    @State private var pendingEffort: PendingChoice?
    /// Interface-mode (native ⇄ structured) state, fetched
    /// once when the picker opens — never on catalog refresh,
    /// so the session/child identity the confirm echoes is
    /// the one the user saw. Nil = not eligible / not ready.
    @State private var interfaceInfo: InterfaceModeInfo?
    @State private var interfaceFetchStarted = false
    @State private var confirmingInterfaceSwitch = false
    @State private var switchingInterface = false
    @State private var interfaceError: String?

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
                        Section(group.provider) {
                            ForEach(group.models, id: \.self) { model in
                                modelRow(catalog: catalog, model: model, groupProvider: group.provider)
                            }
                        }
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
            async let interface: Void = loadInterfaceModeOnce()
            await load()
            await interface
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
            Button("切换到\(interfaceNextLabel)") {
                Task { await switchInterface() }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text(interfaceConfirmMessage)
        }
    }

    // MARK: - interface mode section

    /// Web showInterfaceMode eligibility: claude/kimi must run
    /// under their sleep owner, hermes needs no owner; parked
    /// (sleep_session) and non-local panes cannot switch.
    private var interfaceProvider: String? {
        guard let provider = pane.provider,
              ["claude", "kimi", "hermes"].contains(provider),
              provider == "hermes" || pane.sleepOwner == provider,
              (pane.sleepSession ?? "").isEmpty,
              (pane.hostId ?? "localhost") == "localhost"
                || (pane.hostId ?? "").isEmpty,
              (pane.prefix ?? "").isEmpty
        else { return nil }
        return provider
    }

    private var interfaceNextMode: String {
        interfaceInfo?.mode == "structured" ? "native" : "structured"
    }

    private func interfaceLabel(_ mode: String?) -> String {
        if pane.provider == "hermes" {
            return mode == "structured" ? "网关发送" : "终端发送"
        }
        return mode == "structured" ? "结构化 Chat" : "原生终端"
    }

    private var interfaceNextLabel: String {
        interfaceLabel(interfaceNextMode)
    }

    private var interfaceProviderName: String {
        switch pane.provider {
        case "claude": return "Claude Code"
        case "kimi": return "Kimi"
        case "hermes": return "Hermes"
        default: return pane.provider ?? ""
        }
    }

    private var interfaceConfirmTitle: String {
        "切换到\(interfaceNextLabel)？"
    }

    private var interfaceConfirmMessage: String {
        if pane.provider == "hermes" {
            return "保留 Hermes 终端，普通消息改用\(interfaceNextLabel)。斜杠命令仍走终端。确认切换？"
        }
        return "将重启此窗格的 \(interfaceProviderName) 并续接原对话。切换到\(interfaceNextLabel)？"
    }

    @ViewBuilder
    private var interfaceSection: some View {
        if let info = interfaceInfo {
            Section("会话界面") {
                LabeledContent("当前界面",
                               value: interfaceLabel(info.mode))
                Button {
                    confirmingInterfaceSwitch = true
                } label: {
                    HStack {
                        Text("切换到\(interfaceNextLabel)")
                        Spacer()
                        if switchingInterface {
                            ProgressView().controlSize(.small)
                        }
                    }
                }
                .disabled(switchingInterface || switching != nil)
                if switchingInterface {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text(pane.provider == "hermes"
                             ? "正在切换发送方式…"
                             : "正在恢复 \(interfaceProviderName) 对话…")
                            .font(.callout).foregroundStyle(.secondary)
                    }
                }
                if let interfaceError {
                    Text(interfaceError)
                        .font(.callout).foregroundStyle(.red)
                }
            }
        }
    }

    private func loadInterfaceModeOnce() async {
        guard !interfaceFetchStarted else { return }
        interfaceFetchStarted = true
        guard let provider = interfaceProvider else { return }
        // Web parity: a 409 (not ready / draft / unmanaged)
        // simply hides the switch instead of erroring the
        // whole picker.
        guard let info = try? await client.interfaceMode(
            paneId: pane.id, provider: provider),
              let mode = info.mode,
              mode == "native" || mode == "structured",
              !(info.session ?? "").isEmpty, info.child != nil
        else { return }
        interfaceInfo = info
    }

    private func switchInterface() async {
        guard let provider = interfaceProvider,
              let info = interfaceInfo,
              let session = info.session, let child = info.child,
              !switchingInterface else { return }
        let next = interfaceNextMode
        switchingInterface = true
        interfaceError = nil
        defer { switchingInterface = false }
        do {
            let result = try await client.switchInterfaceMode(
                paneId: pane.id, provider: provider,
                mode: next, session: session, child: child)
            interfaceInfo = InterfaceModeInfo(
                session: result.session ?? session,
                mode: result.mode ?? next, child: child)
            // Web closes the model menu on switch; reopening
            // refetches the (now changed) child identity
            // instead of echoing the stale one.
            dismiss()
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

    private func load() async {
        loading = true
        defer { loading = false }
        do {
            catalog = try await client.modelCatalogCaching(pane: pane)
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
