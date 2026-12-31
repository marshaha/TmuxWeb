import Foundation

// State for Chat translation (plugins/translate), mirroring the web
// console's translation.js: the plugin's enabled flag comes from
// /api/plugins, preferences sync through a revision-guarded poll, and
// per-chat overrides ride along in the same payload.
//
// No timers live here or in the views: the integrator calls poll()
// from its existing cadence (web polls every 30s plus on focus) and
// checkEnabled() when the plugin list is refreshed.

enum TranslationError: LocalizedError {
    case message(String)

    var errorDescription: String? {
        switch self {
        case .message(let text): return text
        }
    }
}

/// A sent original matched to the user message it produced. Persisted
/// locally only (never synced), same shape as the web cache rows.
struct TranslateOriginalRecord: Codable, Equatable {
    var pane: String
    var session: String
    var id: String
    var timestamp: String?
    var text: String        // the sent (English) message text
    var original: String    // what the user actually typed
}

@MainActor
final class TranslationStore: ObservableObject {
    let api: APIClient

    /// nil until the first plugin-list check resolves.
    @Published private(set) var enabled: Bool?
    @Published private(set) var loaded = false
    @Published private(set) var configured = false
    @Published private(set) var revision = "initial"
    @Published private(set) var prefs = TranslatePrefs()
    @Published private(set) var chats: [String: TranslateChatRow] = [:]
    /// Visible engine label of the latest translation (fallback included).
    @Published private(set) var lastSourceLabel: String?

    /// Bumped whenever the revision moves or the plugin turns off, so
    /// in-flight translations and open previews can tell their settings
    /// went stale (web's `version` counter).
    private(set) var generation = 0

    private var refreshTask: Task<Void, Error>?
    private var refreshToken: UUID?

    // Reply translations by message id; dropped wholesale whenever the
    // revision changes, since tone/route may have moved under them.
    private var translations: [String: String] = [:]
    private var translationOrder: [String] = []

    // Sent-original cache: matched records persist in UserDefaults
    // (scoped per server baseURL, 100 rows), pending sends wait in
    // memory for their message to appear in the transcript.
    private var originals: [TranslateOriginalRecord]?
    private var pendingOriginals: [PendingOriginal] = []

    private struct PendingOriginal {
        var token: UUID
        var pane: String
        var session: String?
        var messageIds: Set<String>
        var anchorId: String?
        var sentText: String
        var original: String
        var at: Date
    }

    init(api: APIClient) {
        self.api = api
    }

    var isEnabled: Bool { enabled == true }

    // MARK: - enablement and refresh

    /// Re-read the plugin list; when translation is on, also refresh
    /// preferences. Returns the enabled flag.
    @discardableResult
    func checkEnabled() async throws -> Bool {
        let active = try await updateEnabled()
        if active { try await refresh() }
        return active
    }

    private func updateEnabled() async throws -> Bool {
        let rows = try await api.plugins().plugins ?? []
        // enabled alone is not enough: a plugin enabled in config
        // but failed to load has no routes. A recorded load error
        // also keeps it off; the diagnostic surfaces via the
        // shared 404 mapping on the next translate call.
        let active = rows.contains { $0.name == "translate"
            && $0.enabled == true && $0.loaded == true
            && ($0.error ?? "").isEmpty }
        if enabled != active {
            enabled = active
            if !active {
                loaded = false
                generation += 1
                clearTranslations()
            }
        }
        return active
    }

    /// Revision-guarded preferences refresh. Concurrent callers share
    /// one request; an unchanged revision is a no-op.
    func refresh() async throws {
        if let refreshTask {
            try await refreshTask.value
            return
        }
        let token = UUID()
        refreshToken = token
        let task = Task { @MainActor in
            defer {
                if self.refreshToken == token {
                    self.refreshTask = nil
                    self.refreshToken = nil
                }
            }
            try await self.performRefresh()
        }
        refreshTask = task
        try await task.value
    }

    /// One poll tick for the integrator's cadence: re-check the
    /// plugin flag, then the revision-guarded preferences. Failures
    /// are silent (the next tick or an explicit action surfaces them).
    func poll() async {
        _ = try? await checkEnabled()
    }

    private func performRefresh() async throws {
        if enabled == nil { _ = try await updateEnabled() }
        guard isEnabled else { return }
        let stamp = generation
        let response = try await api.translatePreferences(
            revision: loaded ? revision : nil)
        // A save or disable landed while the request was in flight;
        // its newer state wins over this response.
        guard stamp == generation, isEnabled else { return }
        if loaded && response.revision == revision { return }
        try apply(revision: response.revision,
                  configured: response.configured,
                  preferences: response.preferences,
                  chats: response.chats)
    }

    /// Adopt a preferences payload from any endpoint. A revision move
    /// invalidates in-flight work and the reply-translation cache;
    /// turning the original cache off clears it on this device.
    private func apply(revision newRevision: String, configured: Bool?,
                       preferences: TranslatePrefs?,
                       chats newChats: [String: TranslateChatRow]?) throws {
        guard let preferences, let newChats else {
            throw TranslationError.message("翻译设置读取失败")
        }
        if newRevision != revision {
            generation += 1
            clearTranslations()
        }
        revision = newRevision
        self.configured = configured ?? self.configured
        prefs = preferences
        chats = newChats
        loaded = true
        if !preferences.original { clearOriginals() }
    }

    // MARK: - effective options

    func chatRow(chatKey: String) -> TranslateChatRow {
        chats[chatKey]?.sanitized ?? TranslateChatRow()
    }

    func effective(chatKey: String?) -> TranslateEffective {
        prefs.effective(row: chatKey.map { chats[$0] } ?? nil)
    }

    func effective(paneId: String, session: String?,
                   panePid: String?) -> TranslateEffective {
        effective(chatKey: APIClient.translateChatKey(
            paneId: paneId, session: session, panePid: panePid))
    }

    // MARK: - saves

    /// Save global preferences, optionally with per-chat row changes
    /// (empty row = back to following the default).
    func savePreferences(_ newPrefs: TranslatePrefs,
                         chats changedChats: [String: TranslateChatRow] = [:])
        async throws {
        do {
            let response = try await api.saveTranslatePreferences(
                revision: revision, preferences: newPrefs,
                chats: changedChats)
            try apply(revision: response.revision,
                      configured: response.configured,
                      preferences: response.preferences,
                      chats: response.chats)
        } catch let error as APIError where error.statusCode == 409 {
            try? await refresh()
            throw error
        }
    }

    /// The chat-options dialog save: this chat's row plus the global
    /// defaults, in one revision-checked write.
    func saveChatOptions(chatKey: String, row: TranslateChatRow,
                         global: TranslateChatRow) async throws {
        try await savePreferences(prefs.applying(global),
                                  chats: [chatKey: row.sanitized])
    }

    /// Settings load: refresh, read options, and refuse a snapshot
    /// whose revision no longer matches the held preferences.
    func loadOptions() async throws -> TranslateOptions {
        try await refresh()
        guard isEnabled else {
            throw TranslationError.message("智能翻译插件未启用")
        }
        var options = try await api.translateOptions()
        if options.revision != revision {
            try await refresh()
            options = try await api.translateOptions()
        }
        guard options.revision == revision else {
            throw TranslationError.message("设置已变化，请重新打开")
        }
        return options
    }

    /// Settings save, split like the web page: route/model/prompt
    /// edits go through /settings, preference-only edits through
    /// /preferences. An engine or harness-target change is a
    /// /settings edit too. Returns the options to repaint from.
    @discardableResult
    func saveSettings(options: TranslateOptions, custom: Bool,
                      url: String, key: String, model: String,
                      prompts: TranslatePrompts,
                      engine: String, harness: String,
                      freeProvider: String, allowFreeFallback: Bool,
                      preferences newPrefs: TranslatePrefs) async throws
        -> TranslateOptions {
        guard options.revision == revision else {
            throw TranslationError.message("设置已变化，请重新打开")
        }
        let trimmedURL = url.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedKey = key.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedModel = model.trimmingCharacters(
            in: .whitespacesAndNewlines)
        let trimmedPrompts = TranslatePrompts(
            en: prompts.en.trimmingCharacters(
                in: .whitespacesAndNewlines),
            zh: prompts.zh.trimmingCharacters(
                in: .whitespacesAndNewlines))
        guard !trimmedPrompts.en.isEmpty, !trimmedPrompts.zh.isEmpty,
              trimmedPrompts.en.count <= 2000,
              trimmedPrompts.zh.count <= 2000 else {
            throw TranslationError.message(
                "请填写两份翻译提示词，每份最多 2000 字")
        }
        let trimmedHarness = harness.trimmingCharacters(
            in: .whitespacesAndNewlines)
        let changed = custom != options.custom
            || !trimmedKey.isEmpty || !trimmedURL.isEmpty
            || trimmedModel != options.model
            || trimmedPrompts != options.prompts
            || engine != options.engine
            || trimmedHarness != options.harness
            || freeProvider != options.freeProvider
            || allowFreeFallback != (options.allowFreeFallback ?? false)
        if !changed && !options.ready
            && (newPrefs.incoming || newPrefs.outgoing) {
            throw TranslationError.message(engine == "harness"
                ? "所选 Harness / Bot 当前不可用，请重新选择"
                : "请先配置翻译服务")
        }
        do {
            if changed {
                let saved = try await api.saveTranslateSettings(
                    revision: options.revision, preferences: newPrefs,
                    custom: custom, url: trimmedURL, key: trimmedKey,
                    model: trimmedModel, prompts: trimmedPrompts,
                    engine: engine, harness: trimmedHarness,
                    freeProvider: freeProvider,
                    allowFreeFallback: options.allowFreeFallback.map { _ in allowFreeFallback })
                try apply(revision: saved.revision,
                          configured: saved.configured,
                          preferences: saved.preferences,
                          chats: saved.chats)
                return saved
            }
            let response = try await api.saveTranslatePreferences(
                revision: options.revision, preferences: newPrefs)
            try apply(revision: response.revision,
                      configured: response.configured,
                      preferences: response.preferences,
                      chats: response.chats)
            return options.withPreferences(response)
        } catch let error as APIError where error.statusCode == 409 {
            try? await refresh()
            throw error
        }
    }

    func fetchModels(custom: Bool, url: String, key: String) async throws
        -> [String] {
        try await api.translateModels(
            custom: custom,
            url: url.trimmingCharacters(in: .whitespacesAndNewlines),
            key: key.trimmingCharacters(in: .whitespacesAndNewlines))
    }

    // MARK: - translating

    /// Translate one message to "en" or "zh" under the held revision.
    /// Throws if settings moved while the request was in flight.
    func translate(text: String, target: String) async throws -> String {
        try await translateScoped(text: text, target: target,
                                  source: nil, session: nil)
    }

    /// Room text (web roomText): scoped to the room via
    /// source "room:<roomId>" / session "<roomId>", using
    /// the global revision/tone only — a room never inherits
    /// an adjacent pane's per-chat overrides, so no chat row
    /// is consulted here.
    func translateRoom(text: String, target: String,
                       roomId: String) async throws -> String {
        guard !roomId.isEmpty else {
            throw TranslationError.message("聊天室 id 为空")
        }
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines)
            .isEmpty else {
            throw TranslationError.message("翻译内容为空")
        }
        return try await translateScoped(
            text: text, target: target,
            source: "room:\(roomId)", session: roomId)
    }

    private func translateScoped(text: String, target: String,
                                 source: String?,
                                 session: String?)
        async throws -> String {
        if !loaded { try await refresh() }
        guard isEnabled, loaded else {
            throw TranslationError.message("智能翻译插件未启用")
        }
        guard text.count <= 16000 else {
            throw TranslationError.message("单条翻译最多 16000 字")
        }
        let stamp = generation
        let outcome = try await api.translateText(
            revision: revision, tone: prefs.tone, target: target,
            text: text, source: source, session: session)
        let result = outcome.text
        guard stamp == generation, isEnabled else {
            throw TranslationError.message("翻译设置已变化")
        }
        guard !result.trimmingCharacters(in: .whitespacesAndNewlines)
            .isEmpty else {
            throw TranslationError.message("译文为空")
        }
        lastSourceLabel = outcome.sourceLabel
        return result
    }

    /// Command-like sends are never translated (web outgoing()).
    static func isCommandLike(_ text: String) -> Bool {
        let trimmed = text.drop(while: { $0.isWhitespace })
        guard let first = trimmed.first else { return false }
        if "/!@$".contains(first) { return true }
        if first == "#", trimmed.dropFirst().first?.isNumber == true {
            return true
        }
        let lower = trimmed.lowercased()
        if lower.hasPrefix("tmuxweb") || lower.hasPrefix("[tmuxweb") {
            // Web regex: \[?tmuxweb(?:\b|_) with ASCII word chars.
            let rest = lower.dropFirst(lower.hasPrefix("[") ? 8 : 7)
            guard let next = rest.first else { return true }
            let isWord = next.isASCII
                && (next.isLetter || next.isNumber || next == "_")
            if !isWord || next == "_" { return true }
        }
        if first == "[" || first == "{" {
            let rest = trimmed.dropFirst().drop(while: { $0.isWhitespace })
            if rest.first == "\"" { return true }
        }
        return false
    }

    /// The send path, mirroring web outgoing(): nil means "not a
    /// translation candidate, send the original untouched" (plugin
    /// off, blank, or command-like); a returned string is what to
    /// send — the original when this chat keeps sends untranslated,
    /// else the English to preview or send directly. Refreshes first
    /// so a stale toggle never decides a send.
    func outgoingText(_ text: String, chatKey: String?) async throws
        -> String? {
        guard isEnabled,
              !text.trimmingCharacters(in: .whitespacesAndNewlines)
                .isEmpty,
              !Self.isCommandLike(text) else { return nil }
        try await refresh()
        guard loaded, isEnabled else {
            throw TranslationError.message("对话或翻译设置已变化")
        }
        guard effective(chatKey: chatKey).outgoing else { return text }
        return try await translate(text: text, target: "en")
    }

    /// Web directMode(): non-nil only once preferences are
    /// loaded, the text is a translation candidate, and this
    /// chat sends English without preview. The caller shows
    /// the original at once and clears the composer (0.118);
    /// a not-yet-loaded store falls back to outgoingText(),
    /// which refreshes and then previews or sends directly.
    func isDirectMode(text: String, chatKey: String?) -> Bool {
        guard loaded, isEnabled,
              !text.trimmingCharacters(in: .whitespacesAndNewlines)
                .isEmpty,
              !Self.isCommandLike(text) else { return false }
        let options = effective(chatKey: chatKey)
        return options.outgoing && options.review == "direct"
    }

    /// Web translateDirect(): only the translation request is
    /// safe to replay (the server checks its revision), so
    /// transient failures — timeout, rate limit, 5xx, network
    /// loss — retry up to 3 extra times with 0.5/1/2 s
    /// backoff. Settings conflicts (409: refresh, then stop),
    /// rejected content and other 4xx stop at once, as does
    /// `isActive` going false (pane switch / settings change
    /// / password lock, checked by the caller like web).
    func translateDirect(text: String,
                         isActive: @MainActor () -> Bool,
                         onRetry: @MainActor (Int) -> Void)
        async throws -> String {
        let stamp = generation
        var attempt = 0
        while true {
            guard isActive(), stamp == generation else {
                throw TranslationError.message("对话或翻译设置已变化")
            }
            do {
                return try await translate(text: text, target: "en")
            } catch {
                if (error as? APIError)?.statusCode == 409 {
                    try? await refresh()
                }
                guard Self.isTransient(error), attempt < 3,
                      isActive(), stamp == generation else {
                    throw error
                }
                attempt += 1
                onRetry(attempt)
                try await Task.sleep(
                    for: .milliseconds(500 << (attempt - 1)))
            }
        }
    }

    /// Web: status >= 500, 408, 429, TypeError (network) or
    /// AbortError (timeout). URLSession surfaces those as
    /// URLError; a synthetic http(0) is a response we could
    /// not use. Cancellation is not transient here — nothing
    /// cancels a direct job except leaving the pane, which
    /// isActive already reports.
    private static func isTransient(_ error: Error) -> Bool {
        if let status = (error as? APIError)?.statusCode {
            return status == 0 || status >= 500
                || status == 408 || status == 429
        }
        guard let urlError = error as? URLError else { return false }
        switch urlError.code {
        case .timedOut, .cannotConnectToHost,
             .networkConnectionLost, .notConnectedToInternet,
             .dnsLookupFailed, .cannotFindHost,
             .resourceUnavailable, .dataNotAllowed:
            return true
        default:
            return false
        }
    }

    // MARK: - reply translation cache (by message id)

    func cachedTranslation(messageId: String) -> String? {
        translations[messageId]
    }

    func storeTranslation(_ text: String, messageId: String) {
        if translations[messageId] == nil {
            translationOrder.append(messageId)
        }
        translations[messageId] = text
        while translationOrder.count > 200 {
            translations[translationOrder.removeFirst()] = nil
        }
    }

    func clearTranslations() {
        translations.removeAll()
        translationOrder.removeAll()
    }

    /// Cache-aware reply translation to Chinese.
    func translateReply(messageId: String, text: String) async throws
        -> String {
        if let cached = cachedTranslation(messageId: messageId) {
            return cached
        }
        let result = try await translate(text: text, target: "zh")
        storeTranslation(result, messageId: messageId)
        return result
    }

    // MARK: - sent-original cache (local, per server, 100 rows)

    private var originalsDefaultsKey: String {
        // FNV-1a over the baseURL, same scoping as OfflineCache.
        var hash: UInt64 = 0xcbf29ce484222325
        for byte in api.config.baseURL.absoluteString.utf8 {
            hash ^= UInt64(byte)
            hash = hash &* 0x100000001b3
        }
        return "tmuxweb.translation.originals.v1."
            + String(hash, radix: 16)
    }

    private func loadOriginals() -> [TranslateOriginalRecord] {
        if let originals { return originals }
        var rows: [TranslateOriginalRecord] = []
        if let data = UserDefaults.standard.data(
            forKey: originalsDefaultsKey),
           let decoded = try? JSONDecoder().decode(
            [TranslateOriginalRecord].self, from: data) {
            rows = Array(decoded.suffix(100))
        }
        originals = rows
        return rows
    }

    private func persistOriginals() {
        guard var rows = originals else { return }
        if rows.count > 100 { rows = Array(rows.suffix(100)) }
        // Web caps the cache near 160k characters, oldest first out.
        while rows.count > 1,
              let data = try? JSONEncoder().encode(rows),
              data.count > 160_000 {
            rows.removeFirst()
        }
        originals = rows
        if rows.isEmpty {
            UserDefaults.standard.removeObject(forKey: originalsDefaultsKey)
        } else if let data = try? JSONEncoder().encode(rows) {
            UserDefaults.standard.set(data, forKey: originalsDefaultsKey)
        }
    }

    func clearOriginals() {
        pendingOriginals.removeAll()
        originals = []
        UserDefaults.standard.removeObject(forKey: originalsDefaultsKey)
    }

    /// Remember a just-sent translation's original until its message
    /// shows up in the transcript. Returns a token for forgetOriginal
    /// when the send itself fails; nil when caching is off or moot.
    @discardableResult
    func rememberOriginal(pane: String, session: String?,
                          messageIds: [String], anchorId: String?,
                          sentText: String, original: String) -> UUID? {
        guard prefs.original, !original.isEmpty, original != sentText
        else { return nil }
        let token = UUID()
        pendingOriginals.append(PendingOriginal(
            token: token, pane: pane, session: session,
            messageIds: Set(messageIds), anchorId: anchorId,
            sentText: sentText, original: original, at: Date()))
        if pendingOriginals.count > 100 {
            pendingOriginals = Array(pendingOriginals.suffix(100))
        }
        return token
    }

    func forgetOriginal(token: UUID?) {
        guard let token else { return }
        pendingOriginals.removeAll { $0.token == token }
    }

    /// Match cached/pending originals onto transcript messages,
    /// returning messageId -> original. A pending send only matches a
    /// user message after its anchor with the exact sent text, so
    /// loading older history never pins an original on an identical
    /// earlier message (web match()).
    func matchOriginals(pane: String, session: String,
                        messages: [ChatMessage]) -> [String: String] {
        var map: [String: String] = [:]
        guard prefs.original, !pane.isEmpty, !messages.isEmpty
        else { return map }
        var records = loadOriginals()
        let cutoff = Date().addingTimeInterval(-86400)
        pendingOriginals.removeAll { $0.at < cutoff }
        var candidates = pendingOriginals.filter {
            $0.pane == pane && ($0.session == nil || $0.session == session)
        }
        let saved = Dictionary(
            records.filter { $0.pane == pane && $0.session == session }
                .map { ($0.id, $0) },
            uniquingKeysWith: { _, last in last })
        guard !saved.isEmpty || !candidates.isEmpty else { return map }
        let positions = Dictionary(
            messages.enumerated().map { ($0.element.id, $0.offset) },
            uniquingKeysWith: { first, _ in first })
        var dirty = false
        for message in messages {
            guard message.role == "user", let text = message.text,
                  !text.isEmpty else { continue }
            if let old = saved[message.id], old.text == text,
               old.timestamp == message.timestamp {
                map[message.id] = old.original
                continue
            }
            guard !candidates.isEmpty else { continue }
            let unwrapped = Self.unwrapUserRequest(text)
            let position = positions[message.id] ?? -1
            guard let index = candidates.firstIndex(where: { row in
                let anchor = row.anchorId.flatMap { positions[$0] } ?? -1
                return position > anchor
                    && !row.messageIds.contains(message.id)
                    && row.sentText.trimmingCharacters(
                        in: .whitespacesAndNewlines)
                        == unwrapped.trimmingCharacters(
                            in: .whitespacesAndNewlines)
            }) else { continue }
            let row = candidates.remove(at: index)
            forgetOriginal(token: row.token)
            map[message.id] = row.original
            records.append(TranslateOriginalRecord(
                pane: pane, session: session, id: message.id,
                timestamp: message.timestamp, text: text,
                original: row.original))
            dirty = true
        }
        if dirty {
            originals = records
            persistOriginals()
        }
        return map
    }

    /// Strip the "## 用户请求" wrapper some adapters add around the
    /// sent text before it lands in the transcript.
    private static func unwrapUserRequest(_ text: String) -> String {
        let marker = "## 用户请求"
        guard text.hasPrefix(marker) else { return text }
        var rest = text.dropFirst(marker.count)
        if rest.hasPrefix("\r\n") { rest = rest.dropFirst(2) }
        else if rest.hasPrefix("\n") { rest = rest.dropFirst() }
        else { return text }
        if let range = rest.range(of: "<environment_context>") {
            rest = rest[..<range.lowerBound]
        }
        return String(rest)
    }
}
