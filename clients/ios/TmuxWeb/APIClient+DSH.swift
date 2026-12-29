import Foundation

// Batch G: dsh structured chats (plugins/dsh/plugin.py), plus
// Muse and WorkBuddy harness chats on the same
// provider-parameterized path. WorkBuddy account rows are
// {id:"workbuddy-account:<account_id>",name:<account name>,
// icon:"workbuddy",provider:"workbuddy",account_id,
// chat_sessions} and their task sessions are
// {id:"workbuddy:<task_id>",provider:"workbuddy",account_id,
// account_name}; the task surface is /api/workbuddy/tasks/<tid>
// (messages/events/models/model/commands/stop, PATCH/DELETE,
// chunked uploads), writes carry X-Tmuxweb-Workbuddy: chat.
// Sessions ride along on GET /api/hosts as chat_sessions on the
// owner host row (dsh) or their own chat_hosts row (Muse: one row
// per Muse, {id:"muse:<muse_id>",name,kind:"chat",status,
// chat_sessions}; legacy single Muse is id "muse"). Muse session
// rows carry muse_id / muse_name. Account rows are
// {id:"muse-account:<account_id>",name:<account name>,
// icon:"muse",account_id,chat_sessions} and their sessions carry
// mode:"account" / account_id / provider:"muse" -- the same
// muse chat path as virtual sessions, grouped by account.
// Live rows stream over SSE: snapshot{messages},
// message{message}, delta{id,text} (Muse), state{running,label},
// offline. Writes require header X-Tmuxweb-Dsh / X-Tmuxweb-Muse: chat.

/// Structured-chat provider. dsh-only surfaces (workspaces,
/// deliveries) stay dsh-gated at their call sites; models /
/// commands / stop dispatch per provider (WorkBuddy serves
/// them under tasks/<tid>/...); uploads are shared
/// (caps.attachments gates the entry); everything shared goes
/// through here.
enum ChatProvider: String, Hashable {
    case dsh, muse, workbuddy
    var displayName: String {
        switch self {
        case .dsh: return "dsh"
        case .muse: return "Muse"
        case .workbuddy: return "WorkBuddy"
        }
    }
    var header: String {
        switch self {
        case .dsh: return "X-Tmuxweb-Dsh"
        case .muse: return "X-Tmuxweb-Muse"
        case .workbuddy: return "X-Tmuxweb-Workbuddy"
        }
    }
    /// Plugin backing this provider, for the shared 404 /
    /// availability judgement; Muse is not a plugin surface.
    var pluginName: String? {
        switch self {
        case .dsh: return "dsh"
        case .workbuddy: return "workbuddy"
        case .muse: return nil
        }
    }
    /// GET .../commands exists for dsh and WorkBuddy (the
    /// latter answers an empty catalog); Muse has none.
    var supportsCommands: Bool { self != .muse }
    func sessionPath(_ sid: String) -> String {
        self == .workbuddy
            ? "/api/workbuddy/tasks/\(sid)"
            : "/api/\(rawValue)/sessions/\(sid)"
    }
}

/// Unified Chat capabilities (0.130.0): the same isomorphic dict the
/// server sends for pane / dsh / muse rows. Computed once per session
/// (Equatable value), never per row or per keystroke; UI gates on
/// these fields only, never on id prefixes. Missing fields fail
/// closed -- an old daemon that reports nothing hides the surface.
struct ChatCapabilities: Decodable, Hashable {
    var terminal = false
    var transcript = false
    var translate = false
    var share = false
    var handoffSource = false
    var handoffTarget = false
    var modelLabel = false
    var modelSwitch = false
    var attachments = false
    var files = false
    var queue = false
    var interrupt = false
    var promptCard = false
    var rename = false
    var archive = false

    enum CodingKeys: String, CodingKey {
        case terminal, transcript, translate, share, attachments, files
        case queue, interrupt, rename, archive
        case handoffSource = "handoff_source"
        case handoffTarget = "handoff_target"
        case modelLabel = "model_label"
        case modelSwitch = "model_switch"
        case promptCard = "prompt_card"
    }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        terminal = c.flexibleBool(forKey: .terminal) ?? false
        transcript = c.flexibleBool(forKey: .transcript) ?? false
        translate = c.flexibleBool(forKey: .translate) ?? false
        share = c.flexibleBool(forKey: .share) ?? false
        handoffSource = c.flexibleBool(forKey: .handoffSource) ?? false
        handoffTarget = c.flexibleBool(forKey: .handoffTarget) ?? false
        modelLabel = c.flexibleBool(forKey: .modelLabel) ?? false
        modelSwitch = c.flexibleBool(forKey: .modelSwitch) ?? false
        attachments = c.flexibleBool(forKey: .attachments) ?? false
        files = c.flexibleBool(forKey: .files) ?? false
        queue = c.flexibleBool(forKey: .queue) ?? false
        interrupt = c.flexibleBool(forKey: .interrupt) ?? false
        promptCard = c.flexibleBool(forKey: .promptCard) ?? false
        rename = c.flexibleBool(forKey: .rename) ?? false
        archive = c.flexibleBool(forKey: .archive) ?? false
    }

    /// Fallback when the server row carries no caps at all (old
    /// server, or a just-created chat opened before the directory
    /// refresh swaps in its real row): only the surfaces that
    /// provider is known to carry. A Muse account session is
    /// server-worker routed, not daemon-declared, so its
    /// attachments/interrupt/model-label/files surfaces are known
    /// the same way the server's _caps_for_row account row declares
    /// them (account files are the workspace, read-only); a virtual
    /// session's attachments stay fail-closed until its daemon
    /// declares them.
    static func fallback(provider: ChatProvider,
                         isAccountSession: Bool = false)
        -> ChatCapabilities {
        var caps = ChatCapabilities()
        caps.transcript = true
        caps.translate = true
        caps.rename = true
        caps.archive = true
        switch provider {
        case .dsh:
            caps.modelLabel = true
            caps.modelSwitch = true
            caps.attachments = true
            caps.files = true
        case .workbuddy:
            // Mirror the server's declared WorkBuddy caps.
            caps.modelLabel = true
            caps.modelSwitch = true
            caps.attachments = true
            caps.interrupt = true
        case .muse:
            caps.share = true
            caps.handoffSource = true
            caps.handoffTarget = true
            caps.queue = true
            if isAccountSession {
                caps.attachments = true
                caps.interrupt = true
                caps.modelLabel = true
                caps.files = true
            }
        }
        return caps
    }
}

/// Read-only model identity for the Chat model chip.
struct ChatModelLabel: Decodable, Hashable {
    var provider: String?
    var model: String?
    var effort: String?
    var text: String? {
        let parts = [provider, model, effort]
            .compactMap { $0 }.filter { !$0.isEmpty }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
    enum CodingKeys: String, CodingKey { case provider, model, effort }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        provider = c.flexibleString(forKey: .provider)
        model = c.flexibleString(forKey: .model)
        effort = c.flexibleString(forKey: .effort)
    }
}

struct DSHSession: Decodable, Identifiable, Hashable {
    var id: String            // "dsh:{sid}"
    var title: String?
    var provider: String?
    var workspace: String?
    var workspaceId: String?
    var active: Bool?
    var managed: Bool?
    var number: Int?
    /// Owning Muse (multi-Muse); nil for dsh / legacy rows.
    var museId: String?
    var museName: String?
    /// Muse session mode: "virtual" (plugin, invisible in the
    /// Muse app) or "account" (native side chat under a Muse
    /// account). Nil on dsh / legacy rows.
    var mode: String?
    var accountId: String?
    /// Account display name, filled from the owning account
    /// row at decode time when the session omits it.
    var accountName: String?
    /// Sidebar hierarchy group (main/side/direct + label).
    var groupKind: String?
    var groupLabel: String?
    /// Last-used stamp for sidebar order (official client order).
    var remoteUpdatedAt: Double?
    /// Official list position; the sidebar sort truth when
    /// present (mirrors Web museGroups).
    var remoteOrder: Int?
    var capabilities: ChatCapabilities?
    var model: ChatModelLabel?

    init(id: String, title: String? = nil, workspaceId: String? = nil,
         managed: Bool? = nil) {
        self.id = id
        self.title = title
        self.workspaceId = workspaceId
        self.managed = managed
    }

    var chatProvider: ChatProvider {
        if provider == "workbuddy" || id.hasPrefix("workbuddy:") {
            return .workbuddy
        }
        if provider == "muse" || id.hasPrefix("muse:") { return .muse }
        return .dsh
    }
    var sid: String {
        for prefix in ["dsh:", "muse:", "workbuddy:"]
        where id.hasPrefix(prefix) {
            return String(id.dropFirst(prefix.count))
        }
        return id
    }
    /// The chat's own name, without owner attribution; rename
    /// fields seed from this so the suffix is never written back.
    var baseTitle: String {
        if let title, !title.isEmpty { return title }
        switch chatProvider {
        case .muse: return "Muse 对话"
        case .workbuddy: return "WorkBuddy 对话"
        case .dsh: return "dsh 对话"
        }
    }
    /// Muse account-native session only: WorkBuddy tasks also
    /// carry account_id, but that is plain ownership, not the
    /// Muse 账号原生 mode.
    var isAccountSession: Bool {
        chatProvider == .muse
            && (mode == "account" || !(accountId ?? "").isEmpty)
    }
    /// Title as shown: a Muse session carries its owner's name
    /// (account first, else its Muse) wherever it surfaces
    /// outside that owner's sidebar group.
    var displayTitle: String {
        let base = baseTitle
        let owner = accountName ?? museName
        guard chatProvider != .dsh, let owner,
              !owner.isEmpty, owner != "Muse",
              !base.contains(owner) else { return base }
        return "\(base) · \(owner)"
    }

    enum CodingKeys: String, CodingKey {
        case id, title, provider, workspace, active, managed, number
        case workspaceId = "workspace_id"
        case museId = "muse_id"
        case museName = "muse_name"
        case mode
        case accountId = "account_id"
        case accountName = "account_name"
        case groupKind = "group_kind"
        case groupLabel = "group_label"
        case remoteUpdatedAt = "remote_updated_at"
        case remoteOrder = "remote_order"
        case capabilities, model
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        title = c.flexibleString(forKey: .title)
        provider = c.flexibleString(forKey: .provider)
        workspace = c.flexibleString(forKey: .workspace)
        workspaceId = c.flexibleString(forKey: .workspaceId)
        active = c.flexibleBool(forKey: .active)
        managed = c.flexibleBool(forKey: .managed)
        number = c.flexibleInt(forKey: .number)
        museId = c.flexibleString(forKey: .museId)
        museName = c.flexibleString(forKey: .museName)
        mode = c.flexibleString(forKey: .mode)
        accountId = c.flexibleString(forKey: .accountId)
        accountName = c.flexibleString(forKey: .accountName)
        groupKind = c.flexibleString(forKey: .groupKind)
        groupLabel = c.flexibleString(forKey: .groupLabel)
        remoteUpdatedAt = try? c.decodeIfPresent(Double.self,
                                         forKey: .remoteUpdatedAt)
        remoteOrder = c.flexibleInt(forKey: .remoteOrder)
        capabilities = try? c.decode(ChatCapabilities.self,
                                     forKey: .capabilities)
        model = try? c.decode(ChatModelLabel.self, forKey: .model)
    }

    /// The one caps value the Chat UI gates on.
    var chatCapabilities: ChatCapabilities {
        capabilities ?? .fallback(provider: chatProvider,
                                  isAccountSession: isAccountSession)
    }
}

struct MuseQueueItem: Decodable, Identifiable, Hashable {
    var id: String
    var text: String?
    var status: String?
    var source: String?
    enum CodingKeys: String, CodingKey { case id, text, status, source }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        text = c.flexibleString(forKey: .text)
        status = c.flexibleString(forKey: .status)
        source = c.flexibleString(forKey: .source)
    }
}

struct DSHWorkspace: Decodable, Identifiable, Hashable {
    var id: String
    var title: String?
    var path: String?

    init(id: String, title: String? = nil, path: String? = nil) {
        self.id = id
        self.title = title
        self.path = path
    }

    enum CodingKeys: String, CodingKey { case id, title, path }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        title = c.flexibleString(forKey: .title)
        path = c.flexibleString(forKey: .path)
    }
}

struct DSHDirectory: Decodable {
    init() {}
    var sessions: [DSHSession] = []
    var workspaces: [DSHWorkspace] = []
    var pending: Bool = false

    private struct HostRow: Decodable {
        var id: String?
        var name: String?
        var icon: String?
        var provider: String?
        var accountId: String?
        var chatSessions: [DSHSession]?
        var workspaces: [DSHWorkspace]?
        enum CodingKeys: String, CodingKey {
            case id, name, icon, provider
            case accountId = "account_id"
            case chatSessions = "chat_sessions"
            case workspaces = "dsh_workspaces"
        }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = c.flexibleString(forKey: .id)
            name = c.flexibleString(forKey: .name)
            icon = c.flexibleString(forKey: .icon)
            provider = c.flexibleString(forKey: .provider)
            accountId = c.flexibleString(forKey: .accountId)
            chatSessions = try? c.decode([DSHSession].self, forKey: .chatSessions)
            workspaces = try? c.decode([DSHWorkspace].self, forKey: .workspaces)
            // Fill Muse attribution from the owning row when the
            // session row itself does not carry it yet.
            if let id, id == "muse" || id.hasPrefix("muse:") {
                chatSessions = chatSessions?.map { session in
                    var session = session
                    if session.museId == nil, id.hasPrefix("muse:") {
                        session.museId = String(id.dropFirst(5))
                    }
                    if session.museName == nil { session.museName = name }
                    return session
                }
            } else if let id,
                      id.hasPrefix("muse-account:")
                        || (icon == "muse"
                            && !(accountId ?? "").isEmpty) {
                let ownerAccountId =
                    (accountId?.isEmpty == false ? accountId : nil)
                    ?? String(id.dropFirst("muse-account:".count))
                chatSessions = chatSessions?.map { session in
                    var session = session
                    if session.mode == nil { session.mode = "account" }
                    if session.accountId == nil {
                        session.accountId = ownerAccountId
                    }
                    if session.accountName == nil {
                        session.accountName = name
                    }
                    if session.provider == nil {
                        session.provider = "muse"
                    }
                    return session
                }
            } else if let id,
                      id.hasPrefix("workbuddy-account:")
                        || (provider == "workbuddy"
                            && !(accountId ?? "").isEmpty) {
                // WorkBuddy account row: task sessions carry
                // account_id / account_name already; fill from
                // the owning row when a row omits them.
                let ownerAccountId =
                    (accountId?.isEmpty == false ? accountId : nil)
                    ?? String(id.dropFirst(
                        "workbuddy-account:".count))
                chatSessions = chatSessions?.map { session in
                    var session = session
                    if session.accountId == nil {
                        session.accountId = ownerAccountId
                    }
                    if session.accountName == nil {
                        session.accountName = name
                    }
                    if session.provider == nil {
                        session.provider = "workbuddy"
                    }
                    return session
                }
            }
        }
    }

    enum CodingKeys: String, CodingKey {
        case hosts, chatHosts = "chat_hosts", pending = "dsh_pending"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rows = (try? c.decode([HostRow].self, forKey: .hosts)) ?? []
        let chatRows = (try? c.decode([HostRow].self, forKey: .chatHosts)) ?? []
        sessions = (rows + chatRows).flatMap { $0.chatSessions ?? [] }
        workspaces = (rows + chatRows).flatMap { $0.workspaces ?? [] }
        pending = c.flexibleBool(forKey: .pending) ?? false
    }
}

struct DSHFile: Decodable, Hashable {
    var index: Int?
    var name: String?
    var description: String?
    enum CodingKeys: String, CodingKey { case index, name, description }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        index = c.flexibleInt(forKey: .index)
        name = c.flexibleString(forKey: .name)
        description = c.flexibleString(forKey: .description)
    }
}

/// History attachment on a harness row (user or assistant):
/// {id,name,mime,size,sha256}. Bytes ride
/// GET .../sessions/{sid}/attachments/{id} (owner auth).
struct ChatAttachment: Decodable, Identifiable, Hashable {
    var id: String
    var name: String?
    var mime: String?
    var size: Int64?
    var sha256: String?

    var displayName: String {
        if let name, !name.isEmpty { return name }
        return "附件"
    }
    /// Raster images the client can thumbnail inline; svg and
    /// everything else stay a file chip (download/share).
    var isImage: Bool {
        guard let mime = mime?.lowercased() else { return false }
        return ["image/png", "image/jpeg", "image/gif", "image/webp",
                "image/heic", "image/heif", "image/avif",
                "image/bmp"].contains(mime)
    }

    enum CodingKeys: String, CodingKey {
        case id, name, mime, size, sha256
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        name = c.flexibleString(forKey: .name)
        mime = c.flexibleString(forKey: .mime)
        size = c.flexibleInt(forKey: .size).map(Int64.init)
        sha256 = c.flexibleString(forKey: .sha256)
    }
}

/// Muse generated file from a sandbox link in the reply text:
/// {name, path} with path workspace/... -- bytes ride the
/// session files gateway (files/download, files/raw preview).
struct MuseRemoteFile: Decodable, Identifiable, Hashable {
    var name: String
    var path: String
    var id: String { path }
    var isImage: Bool {
        ["png","jpg","jpeg","gif","webp","avif","bmp","heic"]
            .contains((name as NSString).pathExtension.lowercased())
    }
    enum CodingKeys: String, CodingKey { case name, path }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        path = c.flexibleString(forKey: .path) ?? ""
        name = c.flexibleString(forKey: .name)
            ?? (path as NSString).lastPathComponent
    }
}

struct DSHRow: Decodable, Identifiable, Hashable {
    var seq: Int
    /// Server message id when the provider keys rows by id
    /// (Muse delta{id}); dsh rows key by seq instead.
    var messageId: String?
    var role: String?
    var text: String?
    var files: [DSHFile]?
    var attachments: [ChatAttachment]?
    var failed: Bool?
    /// Muse structured option widgets (0.177: DSHRow dropped
    /// them, so Muse sessions in this view never rendered the
    /// buttons the server snapshot already carried).
    var widgets: [MuseWidget]?
    var remoteFiles: [MuseRemoteFile]?
    var remoteId: String?
    /// Server timestamp raw (epoch string for Muse `at`, ISO
    /// or epoch for dsh `time`); parsed once per render by
    /// ChatTimestamp's cache for the message footer.
    var timestampRaw: String?
    /// Streaming placeholder fed by delta frames; the final
    /// message row supersedes it.
    var streaming: Bool = false
    /// Rows key by seq: a Muse user row and its reply share the
    /// prompt id, so messageId alone would collide in the list.
    var id: String { seq > 0 ? "seq-\(seq)" : (messageId ?? "seq-0") }

    init(seq: Int = 0, messageId: String? = nil, role: String? = nil,
         text: String? = nil, streaming: Bool = false,
         timestampRaw: String? = nil) {
        self.seq = seq
        self.messageId = messageId
        self.role = role
        self.text = text
        self.streaming = streaming
        self.timestampRaw = timestampRaw
    }

    enum CodingKeys: String, CodingKey {
        case seq, id, role, text, content, files, attachments
        case failed, time, at, error, widgets
        case remoteFiles = "remote_files"
        case remoteId = "remote_id"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        seq = c.flexibleInt(forKey: .seq) ?? 0
        messageId = c.flexibleString(forKey: .id)
        role = c.flexibleString(forKey: .role)
        text = c.flexibleString(forKey: .text)
            ?? c.flexibleString(forKey: .content)
        if let error = c.flexibleString(forKey: .error), !error.isEmpty {
            text = (text?.isEmpty == false ? text! + "\n\n" : "")
                + "⚠ " + error
            failed = true
        } else {
            failed = c.flexibleBool(forKey: .failed)
        }
        timestampRaw = c.flexibleString(forKey: .at)
            ?? c.flexibleString(forKey: .time)
        files = try? c.decode([DSHFile].self, forKey: .files)
        attachments = try? c.decode([ChatAttachment].self,
                                     forKey: .attachments)
        widgets = try? c.decode([MuseWidget].self, forKey: .widgets)
        remoteFiles = try? c.decode([MuseRemoteFile].self,
                                     forKey: .remoteFiles)
        remoteId = c.flexibleString(forKey: .remoteId)
    }
}

enum DSHEvent {
    case snapshot([DSHRow])
    case message(DSHRow)
    case delta(id: String, text: String)
    case state(running: Bool, label: String)
    case offline
}

private struct DSHFrame: Decodable {
    var type: String?
    var messages: [DSHRow]?
    var message: DSHRow?
    var id: String?
    var text: String?
    var running: Bool?
    var label: String?
    enum CodingKeys: String, CodingKey {
        case type, messages, message, id, text, running, label
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        type = c.flexibleString(forKey: .type)
        messages = try? c.decode([DSHRow].self, forKey: .messages)
        message = try? c.decode(DSHRow.self, forKey: .message)
        id = c.flexibleString(forKey: .id)
        text = c.flexibleString(forKey: .text)
        running = c.flexibleBool(forKey: .running)
        label = c.flexibleString(forKey: .label)
    }
}

/// Long-lived SSE session (no request timeout; server keepalives).
private enum DSHStreamSession {
    static let shared: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.httpCookieStorage = .shared
        cfg.httpShouldSetCookies = true
        cfg.timeoutIntervalForRequest = 3600
        cfg.timeoutIntervalForResource = 3600
        return URLSession(configuration: cfg)
    }()
}

/// Side Chat creation session: claiming a pooled channel can
/// queue server-side for up to 600s with no bytes flowing, so
/// this request cannot ride the shared 40s request timeout
/// (BatchCSession in APIClient+Home.swift). 660s covers the
/// server queue plus the round trip.
private enum MuseChannelSession {
    static let shared: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.httpCookieStorage = .shared
        cfg.httpShouldSetCookies = true
        cfg.timeoutIntervalForRequest = 660
        cfg.timeoutIntervalForResource = 660
        return URLSession(configuration: cfg)
    }()
}

/// Delivery-file preview (GET .../deliveries/{seq}/{index}):
/// kind text (<=128KiB prefix), media (image/pdf <=2MiB, base64
/// in `data`), large, or binary (download only).
struct DSHDeliveryPreview: Decodable {
    var name: String?
    var size: Int64?
    var kind: String?
    var mime: String?
    var text: String?
    var data: String?
    var truncated: Bool?

    enum CodingKeys: String, CodingKey {
        case name, size, kind, mime, text, data, truncated
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name)
        size = c.flexibleInt(forKey: .size).map(Int64.init)
        kind = c.flexibleString(forKey: .kind)
        mime = c.flexibleString(forKey: .mime)
        text = c.flexibleString(forKey: .text)
        data = c.flexibleString(forKey: .data)
        truncated = c.flexibleBool(forKey: .truncated)
    }
}

extension APIClient {

    func dshDirectory() async throws -> DSHDirectory {
        try await twSend(try twRequest("/api/hosts"))
    }

    /// All plugin-backed chat calls funnel plugin 404s through
    /// the shared judgement: 未启用 only when /api/plugins
    /// agrees, load errors keep their diagnostic, real 404s
    /// pass through. Muse is not a plugin surface.
    private func pluginMapped<T>(provider: ChatProvider,
                                 _ body: () async throws -> T)
        async throws -> T {
        guard let plugin = provider.pluginName else {
            return try await body()
        }
        do {
            return try await body()
        } catch {
            throw await mapPluginError(
                name: plugin, displayName: provider.displayName, error)
        }
    }

    private func dshMapped<T>(_ body: () async throws -> T) async throws -> T {
        try await pluginMapped(provider: .dsh, body)
    }

    private func dshWrite(_ path: String, method: String,
                          jsonBody: [String: Any]? = nil) async throws {
        try await chatWrite(provider: .dsh, path: path, method: method,
                            jsonBody: jsonBody)
    }

    /// Shared write path: provider header (value "chat" for
    /// every provider, WorkBuddy's write_guard included) plus
    /// the plugin-404 mapping for plugin-backed providers.
    func chatWrite(provider: ChatProvider, path: String, method: String,
                   jsonBody: [String: Any]? = nil) async throws {
        try await pluginMapped(provider: provider) {
            var req = try self.twRequest(path, method: method,
                                         jsonBody: jsonBody)
            req.setValue("chat", forHTTPHeaderField: provider.header)
            try await self.twSendVoid(req)
        }
    }

    /// GET /api/dsh/sessions — the catalog list (items carry
    /// id "dsh:{sid}"). Complements the hosts-embedded directory.
    func dshSessions() async throws -> [DSHSession] {
        struct Response: Decodable {
            var items: [DSHSession]?
            enum CodingKeys: String, CodingKey { case items }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                items = try? c.decode([DSHSession].self, forKey: .items)
            }
        }
        let response: Response = try await dshMapped {
            try await twSend(try twRequest("/api/dsh/sessions"))
        }
        return response.items ?? []
    }

    /// GET .../commands -> {provider, commands, skills}; same
    /// shape the pane composer already consumes. WorkBuddy
    /// serves the same shape (empty catalog) under tasks/<tid>.
    func chatCommands(provider: ChatProvider, sid: String)
        async throws -> PaneSkills {
        try await pluginMapped(provider: provider) {
            try await twSend(try twRequest(
                provider.sessionPath(sid) + "/commands"))
        }
    }

    func dshCommands(sid: String) async throws -> PaneSkills {
        try await chatCommands(provider: .dsh, sid: sid)
    }

    /// GET .../models -> ModelCatalog shape (groups/current/
    /// current_provider), same picker as panes.
    func chatModels(provider: ChatProvider, sid: String)
        async throws -> ModelCatalog {
        try await pluginMapped(provider: provider) {
            try await twSend(try twRequest(
                provider.sessionPath(sid) + "/models"))
        }
    }

    func dshModels(sid: String) async throws -> ModelCatalog {
        try await chatModels(provider: .dsh, sid: sid)
    }

    /// POST .../model {provider, model}; returns the refreshed
    /// catalog. Applies from the chat's next step (web parity).
    /// WorkBuddy reads `model` only (its catalog is one group)
    /// and ignores the provider field.
    func chatChooseModel(provider: ChatProvider, sid: String,
                         modelProvider: String, model: String)
        async throws -> ModelCatalog {
        try await pluginMapped(provider: provider) {
            var req = try twRequest(provider.sessionPath(sid) + "/model",
                                    method: "POST",
                                    jsonBody: ["provider": modelProvider,
                                               "model": model])
            req.setValue("chat", forHTTPHeaderField: provider.header)
            return try await twSend(req)
        }
    }

    func dshChooseModel(sid: String, provider: String, model: String)
        async throws -> ModelCatalog {
        try await chatChooseModel(provider: .dsh, sid: sid,
                                  modelProvider: provider, model: model)
    }

    func dshDeliveryPreview(sid: String, seq: Int, index: Int)
        async throws -> DSHDeliveryPreview {
        try await dshMapped {
            try await twSend(try twRequest(
                "/api/dsh/sessions/\(sid)/deliveries/\(seq)/\(index)"))
        }
    }

    /// GET .../deliveries/{seq}/{index}?download=true — raw bytes.
    func dshDeliveryDownload(sid: String, seq: Int, index: Int)
        async throws -> Data {
        try await dshMapped {
            try await extSendData(try extRequest(
                "/api/dsh/sessions/\(sid)/deliveries/\(seq)/\(index)",
                query: [URLQueryItem(name: "download", value: "true")]))
        }
    }

    /// PUT .../uploads/{token}?name&total&offset, chunked at the
    /// server's 4MiB cap; returns the receipt id to attach to a
    /// prompt. 409 carries the server's offset for resume. One
    /// protocol for both providers; only the path prefix and
    /// write header differ (Muse: X-Tmuxweb-Muse: chat, single
    /// file <=32MiB, <=8 receipts per message -- enforced at
    /// the composer call site).
    func chatUpload(provider: ChatProvider, sid: String,
                    name: String, data: Data) async throws -> String {
        struct Chunk: Decodable {
            var offset: Int?
            var receipt: String?
            enum CodingKeys: String, CodingKey { case offset, receipt }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                offset = c.flexibleInt(forKey: .offset)
                receipt = c.flexibleString(forKey: .receipt)
            }
        }
        let token = UUID().uuidString.lowercased()
        let chunkSize = 4 * 1024 * 1024
        var offset = 0
        while true {
            let end = min(offset + chunkSize, data.count)
            let slice = data.subdata(in: offset..<end)
            var req = try extRequest(
                provider.sessionPath(sid) + "/uploads/\(token)",
                method: "PUT",
                query: [URLQueryItem(name: "name", value: name),
                        URLQueryItem(name: "total", value: String(data.count)),
                        URLQueryItem(name: "offset", value: String(offset))],
                rawBody: slice)
            req.setValue("chat", forHTTPHeaderField: provider.header)
            do {
                let result: Chunk = try await pluginMapped(
                    provider: provider) {
                    try await extSend(req)
                }
                if let receipt = result.receipt, !receipt.isEmpty {
                    return receipt
                }
                offset = result.offset ?? end
                if offset >= data.count && data.count > 0 {
                    // Final chunk answered without a receipt: ask
                    // once more at EOF (server replays the receipt).
                    if end == data.count && slice.isEmpty {
                        throw APIError.http(502, "附件传输未确认，请重试")
                    }
                }
            } catch let APIError.http(409, _) {
                // Offset drift: the 409 body is not surfaced by
                // extSend; restart from the server's last ack by
                // re-probing with an empty final chunk is unsafe,
                // so surface for a fresh retry with a new token.
                throw APIError.http(409, "附件上传进度不一致，请重试")
            }
            if data.isEmpty { break }
        }
        throw APIError.http(502, "附件传输未确认，请重试")
    }

    func dshUpload(sid: String, name: String, data: Data)
        async throws -> String {
        try await chatUpload(provider: .dsh, sid: sid,
                             name: name, data: data)
    }

    func museUpload(sid: String, name: String, data: Data)
        async throws -> String {
        try await chatUpload(provider: .muse, sid: sid,
                             name: name, data: data)
    }

    /// GET .../attachments/{aid} — raw bytes (owner auth rides
    /// the shared cookie/Bearer plumbing, like pane uploads).
    func chatAttachmentData(provider: ChatProvider, sid: String,
                            attachmentId: String) async throws -> Data {
        let aid = attachmentId.addingPercentEncoding(
            withAllowedCharacters: CharacterSet(
                charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                    + "abcdefghijklmnopqrstuvwxyz0123456789-._~"))
            ?? attachmentId
        // WorkBuddy has no attachments endpoint (its rows carry
        // no history attachments); callers gate on provider.
        return try await pluginMapped(provider: provider) {
            try await self.extSendData(try self.extRequest(
                provider.sessionPath(sid) + "/attachments/\(aid)"))
        }
    }

    /// POST .../messages {id:uuid,text,receipts?}. The uuid is
    /// the idempotency key; text may be empty when receipts are
    /// present. Returns the server's queued flag (Muse queues
    /// offline prompts server-side and delivers on hello).
    @discardableResult
    func chatSend(provider: ChatProvider, sid: String, text: String,
                  id: String = UUID().uuidString,
                  receipts: [String] = []) async throws -> Bool {
        struct Sent: Decodable {
            var queued: Bool?
            enum CodingKeys: String, CodingKey { case queued }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                queued = c.flexibleBool(forKey: .queued)
            }
        }
        var body: [String: Any] = ["id": id, "text": text]
        if !receipts.isEmpty { body["receipts"] = receipts }
        return try await pluginMapped(provider: provider) {
            var req = try self.twRequest(
                provider.sessionPath(sid) + "/messages",
                method: "POST", jsonBody: body)
            req.setValue("chat", forHTTPHeaderField: provider.header)
            let sent: Sent = try await self.twSend(req)
            return sent.queued ?? false
        }
    }

    func dshSend(sid: String, text: String,
                 receipts: [String] = []) async throws {
        try await chatSend(provider: .dsh, sid: sid, text: text,
                           receipts: receipts)
    }

    func chatRenameSession(provider: ChatProvider, sid: String,
                           title: String) async throws {
        try await chatWrite(provider: provider,
                            path: provider.sessionPath(sid),
                            method: "PATCH", jsonBody: ["title": title])
    }

    func dshRenameSession(sid: String, title: String) async throws {
        try await chatRenameSession(provider: .dsh, sid: sid, title: title)
    }

    func chatArchiveSession(provider: ChatProvider, sid: String,
                            stop: Bool = false) async throws {
        // Stop-first spelling differs: dsh ?stop=true,
        // WorkBuddy ?stop=1 (its route checks exactly "1").
        let stopValue = provider == .workbuddy ? "1" : "true"
        try await pluginMapped(provider: provider) {
            var req = try self.twRequest(
                provider.sessionPath(sid), method: "DELETE",
                query: stop
                    ? [URLQueryItem(name: "stop", value: stopValue)]
                    : [])
            req.setValue("chat", forHTTPHeaderField: provider.header)
            try await self.twSendVoid(req)
        }
    }

    /// Interrupt (cap interrupt), per provider: Muse cancels
    /// the running queued prompt, WorkBuddy POSTs tasks/<tid>/stop.
    /// dsh declares no interrupt surface; the entry is caps-gated
    /// and never renders there.
    func chatInterrupt(provider: ChatProvider, sid: String)
        async throws {
        switch provider {
        case .muse:
            try await museInterrupt(sid: sid)
        case .workbuddy:
            try await chatWrite(
                provider: provider,
                path: provider.sessionPath(sid) + "/stop",
                method: "POST", jsonBody: [:])
        case .dsh:
            break
        }
    }

    func dshArchiveSession(sid: String, stop: Bool = false) async throws {
        try await chatArchiveSession(provider: .dsh, sid: sid, stop: stop)
    }

    /// GET /api/muse/sessions/{sid}/queue (cap queue): pending prompts.
    func museQueue(sid: String) async throws -> [MuseQueueItem] {
        struct Response: Decodable {
            var items: [MuseQueueItem]?
            enum CodingKeys: String, CodingKey { case items }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                items = try? c.decode([MuseQueueItem].self, forKey: .items)
            }
        }
        let response: Response = try await twSend(try twRequest(
            "/api/muse/sessions/\(sid)/queue"))
        return response.items ?? []
    }

    /// Interrupt (cap interrupt): cancel the running prompt(s)
    /// only -- queued prompts stay queued, mirroring pane
    /// Chat's Stop which interrupts the current turn.
    func museInterrupt(sid: String) async throws {
        let items = try await museQueue(sid: sid)
        for item in items where item.status == "running" {
            try await museCancelQueue(sid: sid, pid: item.id)
        }
    }

    /// DELETE .../queue/{pid}: cancel one queued/running prompt.
    func museCancelQueue(sid: String, pid: String) async throws {
        var req = try twRequest(
            "/api/muse/sessions/\(sid)/queue/\(pid)", method: "DELETE")
        req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Muse")
        try await twSendVoid(req)
    }

    // MARK: - Muse

    /// GET /api/muse/sessions -> {items, online}. Items carry
    /// id "muse:{sid}", provider "muse".
    func museSessions() async throws -> (items: [DSHSession], online: Bool) {
        struct Response: Decodable {
            var items: [DSHSession]?
            var online: Bool?
            enum CodingKeys: String, CodingKey { case items, online }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                items = try? c.decode([DSHSession].self, forKey: .items)
                online = c.flexibleBool(forKey: .online)
            }
        }
        let response: Response = try await twSend(
            try twRequest("/api/muse/sessions"))
        // Items may carry the bare sid; normalize to muse:{sid}.
        let items = (response.items ?? []).map { item -> DSHSession in
            var item = item
            if !item.id.hasPrefix("muse:") { item.id = "muse:" + item.id }
            if item.provider == nil { item.provider = "muse" }
            return item
        }
        return (items, response.online ?? false)
    }

    /// Tolerant read of a muse-session creation response
    /// ({session|pane|id|item}); the sid opens the chat at once.
    private struct MuseSessionCreated: Decodable {
        var session: String?
        var pane: String?
        var id: String?
        var itemId: String?
        enum CodingKeys: String, CodingKey {
            case session, pane, id, item
        }
        private struct Item: Decodable {
            var id: String?
            enum CodingKeys: String, CodingKey { case id }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                id = c.flexibleString(forKey: .id)
            }
        }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            session = c.flexibleString(forKey: .session)
            pane = c.flexibleString(forKey: .pane)
            id = c.flexibleString(forKey: .id)
            itemId = (try? c.decode(Item.self, forKey: .item))?.id
        }
        var sid: String? {
            for raw in [pane, session, id, itemId] {
                guard let raw, !raw.isEmpty else { continue }
                return raw.hasPrefix("muse:")
                    ? String(raw.dropFirst(5)) : raw
            }
            return nil
        }
    }

    /// POST /api/muse/sessions {title?, muse_id?, mode:"virtual"};
    /// returns the new sid so callers can open the chat immediately
    /// like web does. This is the plugin virtual-session mode
    /// (invisible in the Muse app, handled by the main chat);
    /// account native side chats go through
    /// museCreateAccountSession. museId attributes the chat to
    /// that Muse; a server that does not know muse_id / mode yet
    /// (validation error naming it) gets plainer retries instead
    /// of a dead button.
    func museCreateSession(title: String? = nil,
                           museId: String? = nil) async throws -> String? {
        func attempt(withMuseId: Bool, withMode: Bool)
            async throws -> MuseSessionCreated {
            var body: [String: Any] = [:]
            if let title, !title.isEmpty { body["title"] = title }
            if withMuseId, let museId, !museId.isEmpty {
                body["muse_id"] = museId
            }
            if withMode { body["mode"] = "virtual" }
            var req = try twRequest("/api/muse/sessions", method: "POST",
                                    jsonBody: body)
            req.setValue("chat", forHTTPHeaderField: ChatProvider.muse.header)
            return try await twSend(req)
        }
        func isUnsupported(_ error: APIError) -> Bool {
            guard case .http(let code, let text) = error,
                  code == 400 || code == 422 else { return false }
            let detail = text.lowercased()
            return ["extra", "unsupported", "unexpected",
                    "unrecognized", "unknown field", "not supported"]
                .contains { detail.contains($0) }
        }
        // Full body first; an older server that rejects an unknown
        // field drops mode, then muse_id, one field at a time.
        let hasMuseId = !(museId ?? "").isEmpty
        let combos: [(withMuseId: Bool, withMode: Bool)] = hasMuseId
            ? [(withMuseId: true, withMode: true),
               (withMuseId: true, withMode: false),
               (withMuseId: false, withMode: false)]
            : [(withMuseId: false, withMode: true),
               (withMuseId: false, withMode: false)]
        var made: MuseSessionCreated?
        for (index, combo) in combos.enumerated() {
            do {
                made = try await attempt(withMuseId: combo.withMuseId,
                                         withMode: combo.withMode)
                break
            } catch let error as APIError {
                guard index < combos.count - 1,
                      isUnsupported(error) else { throw error }
            }
        }
        return made?.sid
    }

    /// POST /api/muse/sessions {mode:"account", account_id,
    /// title?}: create a native side chat under that Muse
    /// account; returns the new sid for the shared muse chat
    /// path. No plainer retry here -- dropping mode/account_id
    /// would silently create a virtual session instead, so a
    /// server that rejects the body surfaces its error.
    func museCreateAccountSession(title: String? = nil,
                                  accountId: String)
        async throws -> String? {
        var body: [String: Any] = ["mode": "account",
                                   "account_id": accountId]
        if let title, !title.isEmpty { body["title"] = title }
        var req = try twRequest("/api/muse/sessions", method: "POST",
                                jsonBody: body)
        req.setValue("chat", forHTTPHeaderField: ChatProvider.muse.header)
        let made: MuseSessionCreated = try await twSend(req)
        return made.sid
    }

    /// POST /api/muse/channels {title?, muse_id?}: claim a pooled
    /// pre-created channel bound to a real Side Chat and return
    /// its sid (server: {channel_id, session, pane, muse_id,
    /// title}). An empty pool queues server-side for up to 600s
    /// while the daemon refills it; Muse offline is a 503. Runs
    /// on MuseChannelSession (660s) instead of twSend's 40s
    /// session, with the same status/detail error mapping.
    func museCreateChannel(title: String? = nil,
                           museId: String? = nil) async throws -> String? {
        struct Made: Decodable {
            var session: String?
            var pane: String?
            enum CodingKeys: String, CodingKey { case session, pane }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                session = c.flexibleString(forKey: .session)
                pane = c.flexibleString(forKey: .pane)
            }
        }
        var body: [String: Any] = [:]
        if let title, !title.isEmpty { body["title"] = title }
        if let museId, !museId.isEmpty { body["muse_id"] = museId }
        var req = try twRequest("/api/muse/channels", method: "POST",
                                jsonBody: body)
        req.setValue("chat", forHTTPHeaderField: ChatProvider.muse.header)
        req.timeoutInterval = 660
        let (data, response) = try await MuseChannelSession.shared
            .data(for: req)
        if let http = response as? HTTPURLResponse {
            if http.statusCode == 401 { throw APIError.unauthorized }
            guard (200..<300).contains(http.statusCode) else {
                let object = try? JSONSerialization.jsonObject(with: data)
                let detail = (object as? [String: Any])?["detail"] as? String
                throw APIError.http(http.statusCode, detail ?? "")
            }
        }
        let made: Made
        do {
            made = try JSONDecoder().decode(Made.self, from: data)
        } catch {
            throw APIError.http(
                0, "/api/muse/channels 解码失败: \(error.localizedDescription)")
        }
        for raw in [made.session, made.pane] {
            guard let raw, !raw.isEmpty else { continue }
            return raw.hasPrefix("muse:") ? String(raw.dropFirst(5)) : raw
        }
        return nil
    }

    /// Returns the new session id (server: {session, pane:"dsh:<sid>"}),
    /// so callers can open the chat immediately like web does.
    func dshCreateSession(workspaceId: String) async throws -> String? {
        struct Made: Decodable {
            var session: String?
            var pane: String?
            enum CodingKeys: String, CodingKey { case session, pane }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                session = c.flexibleString(forKey: .session)
                pane = c.flexibleString(forKey: .pane)
            }
        }
        let made: Made = try await dshMapped {
            var req = try twRequest("/api/dsh/workspaces/\(workspaceId)/sessions",
                                    method: "POST")
            req.setValue("chat", forHTTPHeaderField: "X-Tmuxweb-Dsh")
            return try await twSend(req)
        }
        if let session = made.session, !session.isEmpty { return session }
        if let pane = made.pane, pane.hasPrefix("dsh:") {
            return String(pane.dropFirst(4))
        }
        return nil
    }

    func dshCreateWorkspace(path: String) async throws {
        try await dshWrite("/api/dsh/workspaces", method: "POST",
                           jsonBody: ["path": path, "create": true])
    }

    func dshRenameWorkspace(id: String, title: String) async throws {
        try await dshWrite("/api/dsh/workspaces/\(id)", method: "PATCH",
                           jsonBody: ["title": title])
    }

    func dshDeleteWorkspace(id: String) async throws {
        try await dshWrite("/api/dsh/workspaces/\(id)", method: "DELETE")
    }

    func dshEvents(sid: String) -> AsyncThrowingStream<DSHEvent, Error> {
        chatEvents(provider: .dsh, sid: sid)
    }

    /// SSE event stream. Ends on offline frame or task cancellation;
    /// caller reconnects (server suggests retry: 5000).
    func chatEvents(provider: ChatProvider,
                    sid: String) -> AsyncThrowingStream<DSHEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let req = try twRequest(
                        provider.sessionPath(sid) + "/events")
                    let (bytes, response) = try await DSHStreamSession.shared.bytes(for: req)
                    if let http = response as? HTTPURLResponse,
                       !(200..<300).contains(http.statusCode) {
                        throw APIError.http(
                            http.statusCode,
                            "\(provider.displayName) 事件流连接失败")
                    }
                    for try await line in bytes.lines {
                        if Task.isCancelled { break }
                        guard line.hasPrefix("data:") else { continue }
                        let payload = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                        guard let data = payload.data(using: .utf8),
                              let frame = try? JSONDecoder().decode(DSHFrame.self, from: data)
                        else { continue }
                        switch frame.type {
                        case "snapshot":
                            continuation.yield(.snapshot(frame.messages ?? []))
                        case "message":
                            if let row = frame.message { continuation.yield(.message(row)) }
                        case "delta":
                            if let id = frame.id, let text = frame.text {
                                continuation.yield(.delta(id: id, text: text))
                            }
                        case "state":
                            continuation.yield(.state(running: frame.running ?? false,
                                                      label: frame.label ?? ""))
                        case "offline":
                            continuation.yield(.offline)
                            continuation.finish()
                            return
                        default:
                            break
                        }
                    }
                    continuation.finish()
                } catch {
                    if Task.isCancelled {
                        continuation.finish()
                    } else {
                        continuation.finish(throwing: error)
                    }
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}
