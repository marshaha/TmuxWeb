import Foundation

// Model catalog / switching for one pane.
// GET  /api/panes/{id}/models -> ModelCatalog (422 when the pane is
//      not an agent with a model picker)
// POST /api/panes/{id}/model {model, provider, effort}

struct ModelGroup: Decodable, Identifiable, Hashable {
    var provider: String
    var models: [String]
    var id: String { provider }

    enum CodingKeys: String, CodingKey { case provider, models }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        provider = c.flexibleString(forKey: .provider) ?? ""
        models = (try? c.decode([String].self, forKey: .models)) ?? []
    }
}

struct ModelCatalog: Decodable {
    var pane: String?
    var provider: String?
    var current: String?
    var providerLabel: String?
    var currentProvider: String?
    var presets: [String]
    var groups: [ModelGroup]
    var currentPreset: String?
    var currentEffort: String?
    /// model name -> supported effort levels (codex catalog)
    var efforts: [String: [String]]
    var catalogSource: String?
    var nativePicker: Bool
    var pickerOnly: Bool
    var template: String?

    enum CodingKeys: String, CodingKey {
        case pane, provider, current, presets, groups, efforts, template
        case providerLabel = "provider_label"
        case currentProvider = "current_provider"
        case currentPreset = "current_preset"
        case currentEffort = "current_effort"
        case catalogSource = "catalog_source"
        case nativePicker = "native_picker"
        case pickerOnly = "picker_only"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pane = c.flexibleString(forKey: .pane)
        provider = c.flexibleString(forKey: .provider)
        current = c.flexibleString(forKey: .current)
        providerLabel = c.flexibleString(forKey: .providerLabel)
        currentProvider = c.flexibleString(forKey: .currentProvider)
        presets = (try? c.decode([String].self, forKey: .presets)) ?? []
        groups = (try? c.decode([ModelGroup].self, forKey: .groups)) ?? []
        currentPreset = c.flexibleString(forKey: .currentPreset)
        currentEffort = c.flexibleString(forKey: .currentEffort)
        efforts = (try? c.decode([String: [String]].self, forKey: .efforts)) ?? [:]
        catalogSource = c.flexibleString(forKey: .catalogSource)
        nativePicker = (try? c.decode(Bool.self, forKey: .nativePicker)) ?? false
        pickerOnly = (try? c.decode(Bool.self, forKey: .pickerOnly)) ?? false
        template = c.flexibleString(forKey: .template)
    }

    /// Effort levels offered for a model, empty when none/unknown.
    func efforts(for model: String) -> [String] {
        efforts[model] ?? []
    }

    /// Whether `model` (within `groupProvider`, nil for presets) is
    /// the one currently running.
    func isCurrent(model: String, groupProvider: String?) -> Bool {
        if let groupProvider, let currentProvider, !currentProvider.isEmpty,
           groupProvider != currentProvider {
            return false
        }
        if model == current { return true }
        if let currentPreset, !currentPreset.isEmpty, model == currentPreset { return true }
        return false
    }
}

struct ModelSwitchResult: Decodable {
    var status: String?
    var pane: String?
    var provider: String?
    var model: String?
    var command: String?

    enum CodingKeys: String, CodingKey { case status, pane, provider, model, command }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = c.flexibleString(forKey: .status)
        pane = c.flexibleString(forKey: .pane)
        provider = c.flexibleString(forKey: .provider)
        model = c.flexibleString(forKey: .model)
        command = c.flexibleString(forKey: .command)
    }
}

extension APIClient {
    func modelCatalog(pane: Pane) async throws -> ModelCatalog {
        try await extSend(try extRequest("/api/panes/\(pane.encodedId)/models"))
    }

    /// Switch model. `provider` matters for hermes groups; pass the
    /// group provider, or nil/empty otherwise. `effort` nil/empty
    /// leaves the effort untouched. 422 = unsupported combination,
    /// surfaced as APIError.http(422, detail).
    @discardableResult
    func switchModel(pane: Pane, model: String, provider: String? = nil,
                     effort: String? = nil) async throws -> ModelSwitchResult {
        var body: [String: Any] = ["model": model]
        if let provider, !provider.isEmpty { body["provider"] = provider }
        if let effort, !effort.isEmpty { body["effort"] = effort }
        return try await extSend(try extRequest(
            "/api/panes/\(pane.encodedId)/model", method: "POST", jsonBody: body))
    }
}
