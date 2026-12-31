import Foundation

// Chat translation (plugins/translate), mirroring web/assets/translation.js.
// Every endpoint requires the X-Tmuxweb-Translate: chat header; the server
// owns the provider route, model catalog and credentials.
//
//   GET  /api/translate/preferences[?revision=]  -> {revision} when the
//        revision still matches, else {revision, configured, preferences,
//        chats}
//   POST /api/translate/preferences {revision, preferences (all 8 fields),
//        chats: {chatKey: row}} — an empty row deletes that chat's override
//   GET  /api/translate/options  -> preferences payload + {custom, model,
//        prompts, defaults, ready, engine, harness}
//   POST /api/translate/settings {custom, url, key, revision, preferences,
//        model, prompts, engine, harness} -> options payload
//
// engine "model" (default) translates through the provider route
// above; engine "harness" sends each translation to the chosen
// harness pane (a pane ref, as handoff's compressor) or external
// bot ("ext:<name>") named by `harness`, and the server then
// reports ready without a model route. Older servers omit both
// fields, which decodes as model + no target.
//   POST /api/translate/models   {custom, url, key} -> {models: [String]}
//   POST /api/translate          {revision, tone, target, text,
//                                 source?, session?} -> {text}
//        Room text (web roomText) sends source "room:<roomId>"
//        and session "<roomId>" so it is scoped to the room,
//        never to an adjacent pane's per-chat overrides; plain
//        chat sends omit both keys.
//
// chatKey is JSON.stringify([paneId, session || "pid:" + panePid]) exactly
// as the web console builds it, so per-chat overrides sync across devices.

/// Global translation preferences: the 8 fields the server stores and
/// requires in full on every save.
struct TranslatePrefs: Codable, Equatable {
    var tone: String = "natural"       // natural | technical | literal
    var view: String = "both"          // reply display: both | only
    var sentView: String = "both"      // sent display: both | only
    var outgoing: Bool = false         // translate sends to English
    var preview: Bool = true           // confirm the English before sending
    var incoming: Bool = false         // auto-translate the latest reply
    var incomingOff: Bool = false      // incoming explicitly off (vs manual)
    var original: Bool = true          // cache sent originals on this device

    static let tones = ["natural", "technical", "literal"]
    static let views = ["both", "only"]

    init() {}

    enum CodingKeys: String, CodingKey {
        case tone, view, sentView, outgoing, preview, incoming
        case incomingOff, original
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let d = TranslatePrefs()
        let tone = c.flexibleString(forKey: .tone) ?? d.tone
        self.tone = Self.tones.contains(tone) ? tone : d.tone
        let view = c.flexibleString(forKey: .view) ?? d.view
        self.view = Self.views.contains(view) ? view : d.view
        let sentView = c.flexibleString(forKey: .sentView) ?? d.sentView
        self.sentView = Self.views.contains(sentView) ? sentView : d.sentView
        outgoing = c.flexibleBool(forKey: .outgoing) ?? d.outgoing
        preview = c.flexibleBool(forKey: .preview) ?? d.preview
        incoming = c.flexibleBool(forKey: .incoming) ?? d.incoming
        incomingOff = c.flexibleBool(forKey: .incomingOff) ?? d.incomingOff
        original = c.flexibleBool(forKey: .original) ?? d.original
    }

    /// The global defaults expressed as a chat row (every field set), the
    /// base a per-chat row overrides field by field.
    var globalRow: TranslateChatRow {
        TranslateChatRow(
            outgoing: outgoing ? "on" : "off",
            review: preview ? "preview" : "direct",
            incoming: incoming ? "auto" : (incomingOff ? "off" : "manual"),
            sentView: sentView,
            view: view)
    }

    /// Fold a (global-scope) row back into preferences, preserving the
    /// fields a row cannot express (tone, original). Nil fields keep the
    /// current value.
    func applying(_ row: TranslateChatRow) -> TranslatePrefs {
        var next = self
        if let outgoing = row.outgoing { next.outgoing = outgoing == "on" }
        if let review = row.review { next.preview = review != "direct" }
        if let incoming = row.incoming {
            next.incoming = incoming == "auto"
            next.incomingOff = incoming == "off"
        }
        if let sentView = row.sentView, Self.views.contains(sentView) {
            next.sentView = sentView
        }
        if let view = row.view, Self.views.contains(view) {
            next.view = view
        }
        return next
    }

    /// Resolve the effective options for one chat: the chat row's set
    /// fields win, the rest follow the global defaults.
    func effective(row: TranslateChatRow?) -> TranslateEffective {
        let merged = globalRow.merging(row)
        return TranslateEffective(
            outgoing: merged.outgoing == "on",
            review: merged.review ?? "preview",
            incoming: merged.incoming ?? "manual",
            sentView: merged.sentView ?? sentView,
            view: merged.view ?? view,
            tone: tone,
            original: original)
    }
}

/// One chat's overrides. Every field is optional: nil means "follow the
/// global default", and an all-nil row is stored as no row at all.
struct TranslateChatRow: Codable, Equatable {
    var outgoing: String?   // on | off
    var review: String?     // preview | direct
    var incoming: String?   // auto | manual | off
    var sentView: String?   // both | only
    var view: String?       // both | only

    init(outgoing: String? = nil, review: String? = nil,
         incoming: String? = nil, sentView: String? = nil,
         view: String? = nil) {
        self.outgoing = outgoing
        self.review = review
        self.incoming = incoming
        self.sentView = sentView
        self.view = view
    }

    var isEmpty: Bool {
        outgoing == nil && review == nil && incoming == nil
            && sentView == nil && view == nil
    }

    /// Drop values the server would reject (plugin CHAT_FIELDS), so a
    /// stale or hand-edited row degrades to "follow default" per field.
    var sanitized: TranslateChatRow {
        func pick(_ value: String?, _ allowed: [String]) -> String? {
            guard let value, allowed.contains(value) else { return nil }
            return value
        }
        return TranslateChatRow(
            outgoing: pick(outgoing, ["on", "off"]),
            review: pick(review, ["preview", "direct"]),
            incoming: pick(incoming, ["auto", "manual", "off"]),
            sentView: pick(sentView, TranslatePrefs.views),
            view: pick(view, TranslatePrefs.views))
    }

    /// This row with `other`'s set fields laid over it.
    func merging(_ other: TranslateChatRow?) -> TranslateChatRow {
        guard let other else { return self }
        let clean = other.sanitized
        return TranslateChatRow(
            outgoing: clean.outgoing ?? outgoing,
            review: clean.review ?? review,
            incoming: clean.incoming ?? incoming,
            sentView: clean.sentView ?? sentView,
            view: clean.view ?? view)
    }
}

/// Resolved per-chat options, ready for the send/receive paths.
struct TranslateEffective: Equatable {
    var outgoing: Bool      // translate sends to English
    var review: String      // preview | direct
    var incoming: String    // auto | manual | off
    var sentView: String    // both | only
    var view: String        // both | only
    var tone: String        // global only, carried for translate calls
    var original: Bool      // global only: cache sent originals locally

    var previewBeforeSend: Bool { outgoing && review != "direct" }
    var autoIncoming: Bool { incoming == "auto" }
    var incomingDisabled: Bool { incoming == "off" }
}

struct TranslatePrompts: Codable, Equatable {
    var en: String = ""
    var zh: String = ""

    init(en: String = "", zh: String = "") {
        self.en = en
        self.zh = zh
    }

    enum CodingKeys: String, CodingKey { case en, zh }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        en = c.flexibleString(forKey: .en) ?? ""
        zh = c.flexibleString(forKey: .zh) ?? ""
    }
}

/// GET/POST preferences payload. A revision-guarded GET that still
/// matches returns only `revision`; the rest stays nil.
struct TranslatePreferencesResponse: Decodable {
    var revision: String
    var configured: Bool?
    var preferences: TranslatePrefs?
    var chats: [String: TranslateChatRow]?

    var isUnchanged: Bool { preferences == nil && chats == nil }

    enum CodingKeys: String, CodingKey {
        case revision, configured, preferences, chats
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        revision = c.flexibleString(forKey: .revision) ?? "initial"
        configured = c.flexibleBool(forKey: .configured)
        preferences = try? c.decode(TranslatePrefs.self, forKey: .preferences)
        chats = try? c.decode([String: TranslateChatRow].self, forKey: .chats)
    }
}

/// GET options / POST settings payload: the preferences payload plus the
/// provider route state. `custom` says a custom route is saved; the saved
/// URL/key themselves are never sent back to clients.
struct TranslateOptions: Decodable {
    var revision: String
    var configured: Bool?
    var preferences: TranslatePrefs?
    var chats: [String: TranslateChatRow]?
    var custom: Bool
    var model: String
    var prompts: TranslatePrompts
    var defaults: TranslatePrompts
    var ready: Bool
    /// "model" | "harness" | "free"; anything else (or a missing field
    /// from an older server) reads as "model".
    var engine: String
    /// Harness pane ref or external bot "ext:<name>"; "" = unset.
    /// Kept even in model mode so switching back restores it.
    var harness: String
    /// Free provider id when engine == "free" (microsoft/google/
    /// google2/yandexfree/deeplfree); kept in other modes too.
    var freeProvider: String
    var allowFreeFallback: Bool?
    var defaultReady: Bool?

    enum CodingKeys: String, CodingKey {
        case revision, configured, preferences, chats
        case custom, model, prompts, defaults, ready
        case engine, harness, freeProvider, allowFreeFallback, defaultReady
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        revision = c.flexibleString(forKey: .revision) ?? "initial"
        configured = c.flexibleBool(forKey: .configured)
        preferences = try? c.decode(TranslatePrefs.self, forKey: .preferences)
        chats = try? c.decode([String: TranslateChatRow].self, forKey: .chats)
        custom = c.flexibleBool(forKey: .custom) ?? false
        model = c.flexibleString(forKey: .model) ?? ""
        prompts = (try? c.decode(TranslatePrompts.self, forKey: .prompts))
            ?? TranslatePrompts()
        defaults = (try? c.decode(TranslatePrompts.self, forKey: .defaults))
            ?? TranslatePrompts()
        ready = c.flexibleBool(forKey: .ready) ?? false
        let rawEngine = c.flexibleString(forKey: .engine) ?? "model"
        engine = ["harness", "free"].contains(rawEngine) ? rawEngine : "model"
        harness = c.flexibleString(forKey: .harness) ?? ""
        allowFreeFallback = c.flexibleBool(forKey: .allowFreeFallback)
        defaultReady = c.flexibleBool(forKey: .defaultReady)
        freeProvider = c.flexibleString(forKey: .freeProvider) ?? "google2"
    }

    /// Same options after a preferences-only save moved the revision.
    func withPreferences(_ response: TranslatePreferencesResponse)
        -> TranslateOptions {
        var next = self
        next.revision = response.revision
        next.configured = response.configured ?? configured
        next.preferences = response.preferences ?? preferences
        next.chats = response.chats ?? chats
        return next
    }
}

extension APIClient {
    /// Per-chat key, byte-identical to the web console's
    /// JSON.stringify([paneId, session || "pid:" + panePid]).
    static func translateChatKey(paneId: String, session: String?,
                                 panePid: String?) -> String {
        let second = (session?.isEmpty == false)
            ? session! : "pid:" + (panePid ?? "")
        return "[" + jsonStringLiteral(paneId) + ","
            + jsonStringLiteral(second) + "]"
    }

    /// JSON string literal with JSON.stringify's escaping (unicode and
    /// "/" stay raw, unlike JSONSerialization).
    private static func jsonStringLiteral(_ value: String) -> String {
        var out = "\""
        for scalar in value.unicodeScalars {
            switch scalar {
            case "\"": out += "\\\""
            case "\\": out += "\\\\"
            case "\u{08}": out += "\\b"
            case "\u{0C}": out += "\\f"
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\t": out += "\\t"
            default:
                if scalar.value < 0x20 {
                    out += String(format: "\\u%04x", scalar.value)
                } else {
                    out.unicodeScalars.append(scalar)
                }
            }
        }
        return out + "\""
    }

    /// One translate-plugin request: auth like extRequest, plus the
    /// plugin's required header and web-matching timeouts (8s for
    /// preferences, 40s for the rest).
    private func translateRequest(_ path: String, method: String = "GET",
                                  query: [URLQueryItem] = [],
                                  body: (any Encodable)? = nil,
                                  timeout: TimeInterval = 40) throws
        -> URLRequest {
        var req = URLRequest(url: try extURL(path, query: query))
        req.httpMethod = method
        req.timeoutInterval = timeout
        req.cachePolicy = .reloadIgnoringLocalCacheData
        if config.usesToken {
            req.setValue("Bearer \(config.credential)",
                         forHTTPHeaderField: "Authorization")
        }
        req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Translate")
        if let body {
            req.httpBody = try JSONEncoder().encode(body)
            req.setValue("application/json",
                         forHTTPHeaderField: "Content-Type")
        }
        return req
    }

    /// extSend with shared plugin-404 judgement: "未启用" only
    /// when /api/plugins says translate is off/unloaded; a healthy
    /// plugin's real 404 (missing resource) passes through.
    private func translateSend<T: Decodable>(_ req: URLRequest)
        async throws -> T {
        do {
            return try await extSend(req)
        } catch {
            throw await mapPluginError(name: "translate",
                                       displayName: "智能翻译", error)
        }
    }

    /// Revision-guarded read: pass the held revision once loaded and the
    /// server answers `{revision}` alone when nothing changed.
    func translatePreferences(revision: String?) async throws
        -> TranslatePreferencesResponse {
        var query: [URLQueryItem] = []
        if let revision {
            query.append(URLQueryItem(name: "revision", value: revision))
        }
        return try await translateSend(try translateRequest(
            "/api/translate/preferences", query: query, timeout: 8))
    }

    /// Full-preferences save. `chats` carries only the rows being
    /// changed; an empty row deletes that chat's override server-side.
    @discardableResult
    func saveTranslatePreferences(revision: String,
                                  preferences: TranslatePrefs,
                                  chats: [String: TranslateChatRow] = [:])
        async throws -> TranslatePreferencesResponse {
        struct Body: Encodable {
            var revision: String
            var preferences: TranslatePrefs
            var chats: [String: TranslateChatRow]
        }
        return try await translateSend(try translateRequest(
            "/api/translate/preferences", method: "POST",
            body: Body(revision: revision, preferences: preferences,
                       chats: chats),
            timeout: 8))
    }

    func translateOptions() async throws -> TranslateOptions {
        try await translateSend(try translateRequest(
            "/api/translate/options"))
    }

    /// Provider-route save (route/model/prompts plus preferences in one
    /// revision-checked write). Empty url/key on a custom route keeps
    /// the saved pair; custom=false removes the custom configuration.
    /// engine/harness ride along either way: the inactive side's
    /// configuration is preserved, not cleared, on an engine switch.
    @discardableResult
    func saveTranslateSettings(revision: String,
                               preferences: TranslatePrefs,
                               custom: Bool, url: String, key: String,
                               model: String, prompts: TranslatePrompts,
                               engine: String, harness: String,
                               freeProvider: String, allowFreeFallback: Bool?)
        async throws -> TranslateOptions {
        struct Body: Encodable {
            var custom: Bool
            var url: String
            var key: String
            var revision: String
            var preferences: TranslatePrefs
            var model: String
            var prompts: TranslatePrompts
            var engine: String
            var harness: String
            var freeProvider: String
            var allowFreeFallback: Bool?
        }
        return try await translateSend(try translateRequest(
            "/api/translate/settings", method: "POST",
            body: Body(custom: custom, url: url, key: key,
                       revision: revision, preferences: preferences,
                       model: model, prompts: prompts,
                       engine: engine, harness: harness,
                       freeProvider: freeProvider, allowFreeFallback: allowFreeFallback)))
    }

    func probeTranslation(_ provider: String) async throws -> Int {
        struct Body: Encodable { var freeProvider: String }
        struct Response: Decodable { var latencyMs: Int }
        let response: Response = try await translateSend(try translateRequest(
            "/api/translate/probe", method: "POST",
            body: Body(freeProvider: provider), timeout: 15))
        return response.latencyMs
    }

    /// Model list for the given route draft; empty url/key on a custom
    /// route asks with the saved pair.
    func translateModels(custom: Bool, url: String, key: String)
        async throws -> [String] {
        struct Body: Encodable {
            var custom: Bool
            var url: String
            var key: String
        }
        struct Response: Decodable { var models: [String]? }
        let response: Response = try await translateSend(try translateRequest(
            "/api/translate/models", method: "POST",
            body: Body(custom: custom, url: url, key: key)))
        return response.models ?? []
    }

    /// Translate one message. `target` is "en" or "zh"; the revision
    /// pins the provider configuration the user confirmed against.
    struct TranslateResult {
        var text: String
        var sourceLabel: String?
    }

    /// `source`/`session` scope the request server-side
    /// (room text: "room:<roomId>" / "<roomId>"); nil (or
    /// empty) omits the key, preserving the plain-chat body.
    func translateText(revision: String, tone: String, target: String,
                       text: String, source: String? = nil,
                       session: String? = nil)
        async throws -> TranslateResult {
        struct Body: Encodable {
            var revision: String
            var tone: String
            var target: String
            var text: String
            var source: String?
            var session: String?
        }
        struct Response: Decodable {
            var text: String?
            var engine: String?
            var freeProvider: String?
            var fallback: Bool?
        }
        // Harness/Bot engine waits up to 90s server-side; leave time for an optional fallback.
        let response: Response = try await translateSend(try translateRequest(
            "/api/translate", method: "POST",
            body: Body(revision: revision, tone: tone, target: target,
                       text: text,
                       source: source?.isEmpty == false ? source : nil,
                       session: session?.isEmpty == false
                           ? session : nil),
            timeout: 150))
        let providers = ["microsoft": "Microsoft", "google": "Google",
                         "google2": "Google2", "yandexfree": "Yandex Free",
                         "deeplfree": "DeepL Free"]
        let label = response.freeProvider.flatMap { providers[$0] }
            ?? ["model": "模型", "harness": "Harness/Bot"][response.engine ?? ""]
        return TranslateResult(
            text: response.text ?? "",
            sourceLabel: label.map {
                (response.fallback == true ? "已回退至免费接口 " : "翻译来自 ") + $0
            })
    }
}
