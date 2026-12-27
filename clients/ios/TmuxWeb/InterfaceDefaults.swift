import Foundation

/// Per-harness default interface mode, synced through
/// GET/PUT /api/prefs as the `interface_defaults` key whose
/// value is a JSON string, e.g. {"claude":"structured"}.
/// Missing harnesses fall back to native (原生 TUI is the
/// universal base; structured is opt-in), mirroring the
/// server's parse_defaults. Value type + Equatable so
/// settings / new-session rows can skip re-rendering.
struct InterfaceDefaults: Equatable {
    struct Harness: Identifiable, Equatable {
        var id: String
        var label: String
        var nativeLabel: String
        var structuredLabel: String

        func modeLabel(_ mode: String) -> String {
            mode == "structured" ? structuredLabel : nativeLabel
        }
    }

    /// Built-in catalog; the server harness_catalog (built-ins +
    /// plugin [harness] declarations) replaces it at load time so
    /// a plugin harness appears without an app update.
    static let builtinHarnesses: [Harness] = [
        // Structured = the ACP structured Chat (interface_mode
        // "structured" on create); named ACP in the picker so
        // the TUI/ACP choice reads as such, not a bare 结构化.
        Harness(id: "claude", label: "Claude Code",
                nativeLabel: "原生 TUI", structuredLabel: "ACP 结构化 Chat"),
        Harness(id: "codex", label: "Codex",
                nativeLabel: "原生 TUI", structuredLabel: "结构化 Chat"),
        Harness(id: "kimi", label: "Kimi",
                nativeLabel: "原生 TUI", structuredLabel: "ACP 结构化 Chat"),
        Harness(id: "agy", label: "Antigravity (agy)",
                nativeLabel: "原生 TUI", structuredLabel: "ACP 结构化 Chat"),
        Harness(id: "hermes", label: "Hermes",
                nativeLabel: "终端发送", structuredLabel: "网关发送"),
    ]

    static var harnesses: [Harness] { builtinHarnesses }

    static func harness(_ id: String) -> Harness? {
        harnesses.first(where: { $0.id == id })
    }

    /// Built-in harnesses with a default (plugin rows join via
    /// the loaded catalog instance).
    static func supportsDefault(_ agent: String) -> Bool {
        harness(agent) != nil
    }

    /// Harnesses with a live in-session mode-switch endpoint.
    /// Codex/plugin harnesses carry a new-session default only.
    static let modeSwitchAgents: Set<String> =
        ["claude", "kimi", "agy", "hermes"]

    static func canSwitchMode(_ agent: String) -> Bool {
        modeSwitchAgents.contains(agent)
    }

    /// Agents whose structured mode is an ACP structured Chat
    /// (server managed launchers: kimi_acp / agy_acp /
    /// claude_chat / codex_shared, interface_mode
    /// "structured"). Hermes structured is gateway send, not
    /// ACP, so it is not in this set.
    static let acpAgents: Set<String> = ["claude", "kimi", "agy", "codex"]

    static func isACPAgent(_ agent: String) -> Bool {
        acpAgents.contains(agent)
    }

    private var modes: [String: String]
    /// Rows to render: server catalog when loaded, else built-ins.
    var catalog: [Harness]

    init(modes: [String: String] = [:],
         catalog: [Harness] = InterfaceDefaults.builtinHarnesses) {
        self.catalog = catalog.isEmpty
            ? Self.builtinHarnesses : catalog
        var filled: [String: String] = [:]
        for harness in self.catalog {
            filled[harness.id] = modes[harness.id] == "structured"
                ? "structured" : "native"
        }
        self.modes = filled
    }

    func harnessRow(_ agent: String) -> Harness? {
        catalog.first(where: { $0.id == agent })
    }

    /// Parse the prefs JSON string; anything malformed or
    /// unknown degrades to native per harness, never throws.
    init(raw: String?,
         catalog: [Harness] = InterfaceDefaults.builtinHarnesses) {
        var parsed: [String: String] = [:]
        if let raw, let data = raw.data(using: .utf8),
           let object = try? JSONSerialization.jsonObject(with: data),
           let dict = object as? [String: Any] {
            for harness in catalog {
                if let mode = dict[harness.id] as? String {
                    parsed[harness.id] = mode
                }
            }
        }
        self.init(modes: parsed, catalog: catalog)
    }

    func mode(for agent: String) -> String {
        modes[agent] ?? "native"
    }

    func setting(_ agent: String, to mode: String) -> InterfaceDefaults {
        var next = modes
        next[agent] = mode == "structured" ? "structured" : "native"
        return InterfaceDefaults(modes: next, catalog: catalog)
    }

    /// Canonical JSON string for PUT /api/prefs (sorted keys,
    /// every catalog harness explicit so other faces agree).
    var jsonString: String {
        guard let data = try? JSONSerialization.data(
            withJSONObject: modes, options: [.sortedKeys]),
              let text = String(data: data, encoding: .utf8)
        else { return "{}" }
        return text
    }
}
