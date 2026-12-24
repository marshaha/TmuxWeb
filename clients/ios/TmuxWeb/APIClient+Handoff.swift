import Foundation

// Chat handoff, main 0.111 + 0.119 surface: four modes
// (quick excerpt, demand = excerpt + revocable read-only MCP
// snapshot grant, smart = opt-in model summary — defaulting
// to the server APIRouter DeepSeek Flash alias the options
// route lists first, harness = an idle Harness/Bot Chat the
// user picks as compressor), the options route (summary
// models + live grants for a source pane) and grant revocation.
// The pre-0.111 HandoffPlan / handoff(...) in APIClient+LongTail
// stay untouched for compatibility; HandoffView uses the types
// and overloads here. Reuses twRequest / twSend / twSendVoid
// from APIClient+Home.swift.

/// Wire values of HandoffRequest.mode (tmux_web.py), in web
/// picker order. The server defaults old clients that omit
/// mode to quick; the web dialog defaults to smart (0.119,
/// DeepSeek Flash via the server APIRouter), and so does
/// HandoffView.
enum HandoffMode: String, CaseIterable, Identifiable {
    case demand
    case quick
    case smart
    case harness

    var id: String { rawValue }

    /// Both compression modes need consent, produce a
    /// downloadable handover.md preview, reuse it on confirm
    /// and never open history lookup.
    var isCompression: Bool { self == .smart || self == .harness }

    var label: String {
        switch self {
        case .demand: return "按需交接"
        case .quick: return "快速交接"
        case .smart: return "智能压缩 · 模型"
        case .harness: return "智能压缩 · Harness / Bot"
        }
    }

    /// Same guidance the web dialog shows under the mode picker
    /// (describe() in chat-handoff.js; the view overrides the
    /// smart/harness lines with the selected service/session).
    var hint: String {
        switch self {
        case .demand:
            return "提交后，接收方可通过本机的 TmuxWeb MCP 回查这份只读快照，30 分钟内可用，可随时撤销。"
        case .quick:
            return "只发送对话节选和最近的工具状态，不开放历史回查。"
        case .smart:
            return "未发现摘要服务，可选 Harness / Bot 或按需交接。"
        case .harness:
            return "请另选一个空闲的 Harness 或 Bot Chat，不能与来源或目标相同。"
        }
    }
}

/// One alias from GET /api/chat/handoff/options. The client only
/// ever sends `id` back; url / key stay server-side
/// (TMUXWEB_HANDOFF_MODELS), host + model are display-only.
struct HandoffModelOption: Decodable, Identifiable, Hashable {
    var id: String
    var host: String?
    var model: String?

    enum CodingKeys: String, CodingKey { case id, host, model }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        host = c.flexibleString(forKey: .host)
        model = c.flexibleString(forKey: .model)
    }

    /// "host · model" for the consent hint, nil when unknown.
    var serviceLabel: String? {
        let parts = [host, model].compactMap { $0 }.filter { !$0.isEmpty }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}

/// One live demand grant from the options route. `revision` is
/// the revocation handle (never the thx_ token itself, which
/// only travels inside the signed handoff text). Preview-stage
/// grants are not listed; `active == false` means a confirmed
/// draft that has not been submitted yet (10-minute window),
/// `active == true` means submitted and queryable for
/// `seconds` more (30 minutes from activation).
struct HandoffGrant: Decodable, Identifiable, Hashable {
    var revision: String
    var target: String
    var active: Bool
    var seconds: Int

    var id: String { revision }

    enum CodingKeys: String, CodingKey {
        case revision, target, active, seconds
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        revision = c.flexibleString(forKey: .revision) ?? ""
        target = c.flexibleString(forKey: .target) ?? ""
        active = c.flexibleBool(forKey: .active) ?? false
        seconds = c.flexibleInt(forKey: .seconds) ?? 0
    }
}

struct HandoffOptions: Decodable {
    var models: [HandoffModelOption]
    var grants: [HandoffGrant]

    enum CodingKeys: String, CodingKey { case models, grants }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        models = (try? c.decode([HandoffModelOption].self, forKey: .models)) ?? []
        grants = (try? c.decode([HandoffGrant].self, forKey: .grants)) ?? []
    }
}

/// POST /api/chat/handoff result, 0.111 fields included.
/// `mode` echoes the request mode; `snapshotCount` /
/// `snapshotLimited` describe the demand snapshot that would
/// become queryable (also present for smart, where no snapshot
/// is kept — only show them for demand, as the web does).
/// For smart, `history` is the generated summary and the server
/// forces incremental=false, limited=true. The grant token is
/// deliberately not a field: it exists only inside `text`.
struct HandoffResult: Decodable {
    var text: String?
    var history: String?
    var revision: String?
    var targetSession: String?
    var count: Int?
    var omitted: Int?
    var incremental: Bool?
    var limited: Bool?
    var direct: Bool?
    var submitted: Bool?
    var mode: String?
    var snapshotCount: Int?
    var snapshotLimited: Bool?

    enum CodingKeys: String, CodingKey {
        case text, history, revision, count, omitted
        case incremental, limited, direct, submitted, mode
        case targetSession = "target_session"
        case snapshotCount = "snapshot_count"
        case snapshotLimited = "snapshot_limited"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        text = c.flexibleString(forKey: .text)
        history = c.flexibleString(forKey: .history)
        revision = c.flexibleString(forKey: .revision)
        targetSession = c.flexibleString(forKey: .targetSession)
        count = c.flexibleInt(forKey: .count)
        omitted = c.flexibleInt(forKey: .omitted)
        incremental = c.flexibleBool(forKey: .incremental)
        limited = c.flexibleBool(forKey: .limited)
        direct = c.flexibleBool(forKey: .direct)
        submitted = c.flexibleBool(forKey: .submitted)
        mode = c.flexibleString(forKey: .mode)
        snapshotCount = c.flexibleInt(forKey: .snapshotCount)
        snapshotLimited = c.flexibleBool(forKey: .snapshotLimited)
    }
}

extension APIClient {

    /// Summary models + this source's live (non-preview) grants.
    /// Failure must not block quick / demand handoff — the web
    /// dialog only toasts and continues with empty lists; smart
    /// stays unavailable until a model is known.
    func handoffOptions(source: String) async throws -> HandoffOptions {
        try await twSend(try twRequest(
            "/api/chat/handoff/options",
            query: [URLQueryItem(name: "source", value: source)]))
    }

    /// DELETE /api/chat/handoff/grants/{revision}. Idempotent
    /// server-side (revoking an expired grant still succeeds);
    /// revocation kills MCP lookups but cannot unsend text that
    /// already reached the target.
    func revokeHandoffGrant(revision: String) async throws {
        let encoded = revision.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? revision
        try await twSendVoid(try twRequest(
            "/api/chat/handoff/grants/\(encoded)", method: "DELETE"))
    }

    /// Bot display names for the picker search, keyed
    /// "host/botId" (web TmuxBotSidebar.chatNames): one
    /// agents read per host that actually has Bot panes,
    /// failures ignored — the picker falls back to the bot
    /// id segment, like web.
    func handoffBotNames(hosts: [String]) async -> [String: String] {
        let unique = Array(Set(hosts)).filter { !$0.isEmpty }
        guard !unique.isEmpty else { return [:] }
        return await withTaskGroup(
            of: [String: String].self) { group in
            for host in unique {
                group.addTask {
                    guard let agents = try? await self.hostAgents(
                        host: host) else { return [:] }
                    var names: [String: String] = [:]
                    for bot in agents.bots {
                        if let name = bot.name, !name.isEmpty {
                            names[host + "/" + bot.id] = name
                        }
                    }
                    return names
                }
            }
            var merged: [String: String] = [:]
            for await names in group {
                merged.merge(names) { _, new in new }
            }
            return merged
        }
    }

    /// Handoff call. delivery: "preview" (no revision),
    /// "direct" or "draft" (echo the preview revision, and the
    /// preview's direct flag must match, else 409 re-preview).
    /// Confirming must repeat the preview's mode / model /
    /// compressor / consent exactly — the server signature
    /// covers them, and for both compression modes the
    /// confirmed call reuses the previewed summary instead of
    /// charging again. Model rides only with smart, compressor
    /// (a pane id, distinct from source and target) only with
    /// harness, consent only with compression, mirroring the
    /// web dialog (the server rejects compression without its
    /// service/session and explicit consent with 422).
    func handoff(source: String, target: String, request: String,
                 mode: HandoffMode, model: String,
                 compressor: String = "", consent: Bool,
                 revision: String = "",
                 delivery: String = "preview") async throws -> HandoffResult {
        var req = try twRequest(
            "/api/chat/handoff", method: "POST",
            jsonBody: ["source": source, "target": target,
                       "request": request, "mode": mode.rawValue,
                       "model": mode == .smart ? model : "",
                       "compressor": mode == .harness ? compressor : "",
                       "consent": mode.isCompression && consent,
                       "revision": revision, "delivery": delivery])
        // A smart preview waits on the summary service (35 s
        // server-side), a harness preview on the compressor
        // Chat's relay reply (90 s), both on top of transcript
        // reads; the shared 40 s request timeout is too tight.
        req.timeoutInterval = mode == .harness ? 150 : 90
        return try await twSend(req)
    }
}
