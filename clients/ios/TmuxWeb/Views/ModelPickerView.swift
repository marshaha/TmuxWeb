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

    private struct PendingChoice: Identifiable {
        var model: String
        var provider: String?
        var efforts: [String]
        var id: String { (provider ?? "") + "/" + model }
    }

    var body: some View {
        List {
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
                HStack { Spacer(); ProgressView(); Spacer() }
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
        .task { await load() }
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
        .disabled(switching != nil)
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
