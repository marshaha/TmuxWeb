import PhotosUI
import SwiftUI
import UIKit
import UniformTypeIdentifiers

// Chatroom （聊天室） group surface: same spliced-canvas slot
// as pane Chat / structured Chat — the sidebar tap swaps it
// in place and slides the canvas, never a sheet. Phase 1
// members are live harness panes only (Bot chats included)
// plus the user, sharing one message stream; the server
// fans messages out and each member perceives the others
// through the roster + sender attribution. Waking is
// explicit by default (no @ = silent note, @all = owner
// wakes everyone); agent_paused suspends waking behind a
// banner, and per-message delivery states render inline
// with owner retry/skip for uncertain/failed rows.
//
// Performance shape mirrors DSHChatView: the draft lives in
// a ChatComposerModel only the composer child observes, the
// row list is an Equatable child, and the incremental poll
// (after_seq, only while this surface is alive) writes
// @State only when RoomLogic.mergeMessages says something
// actually changed.

/// Unsent composer drafts, scoped by profile + canonical
/// server + room (RoomLogic.roomScope): the same room id
/// under another account must never surface this draft.
/// In-memory only.
enum RoomDraftStore {
    @MainActor static var drafts: [String: String] = [:]
}

/// One composer attachment. The bytes live in a temp copy
/// (bounded: at most 8 items, 32 MiB each, enforced on add
/// from file metadata before any bytes are read); `token`
/// is stable across retries so the server can resume from
/// its 409 offset, and `receipt` is the validated wrapped
/// upload receipt consumed by the send's file_ids.
struct RoomPendingAttachment: Identifiable, Equatable {
    let id: UUID
    var name: String
    var fileURL: URL
    var size: Int64
    var token: String
    var receipt: RoomAttachment?
    var progress: Double = 0
    var error: String?

    var isReady: Bool {
        receipt.map {
            RoomLogic.isValidRoomFileId($0.id)
        } ?? false
    }
    var isUploading: Bool { receipt == nil && error == nil }
    var isImage: Bool {
        ["png", "jpg", "jpeg", "gif", "webp", "heic", "heif"]
            .contains((name as NSString).pathExtension.lowercased())
    }
}

/// Unsent attachments per scope, like drafts: switching
/// rooms/accounts must not leak files across scopes, and
/// returning resumes the same tokens instead of
/// re-uploading from zero.
enum RoomAttachmentDraftStore {
    @MainActor static var byScope:
        [String: [RoomPendingAttachment]] = [:]
}

/// Per-scope ownership for room surfaces (#413 item 2):
/// claims retire a previous view instance's completions,
/// epochs invalidate store writes after discard/logout,
/// and the outstanding send intent (with its client_msg_id)
/// survives navigation and ambiguous failures. Discard /
/// logout / profile removal clear drafts, intents and
/// attachment temp files for the affected scopes.
enum RoomScopeStore {
    struct IntentEntry: Equatable {
        var intent: RoomLogic.SendIntent
        var failed: Bool
    }

    @MainActor static var claims: [String: UUID] = [:]
    @MainActor static var epochs: [String: Int] = [:]
    @MainActor static var intents: [String: IntentEntry] = [:]

    @MainActor static func claim(_ scope: String) -> UUID {
        let token = UUID()
        claims[scope] = token
        return token
    }

    @MainActor static func retire(_ scope: String,
                                  token: UUID?) {
        guard let token, claims[scope] == token else { return }
        claims.removeValue(forKey: scope)
    }

    @MainActor static func isClaimCurrent(
        _ scope: String, token: UUID?
    ) -> Bool {
        token != nil && claims[scope] == token
    }

    @MainActor static func epoch(_ scope: String) -> Int {
        epochs[scope] ?? 0
    }

    @MainActor static func isEpochCurrent(
        _ scope: String, epoch: Int
    ) -> Bool {
        self.epoch(scope) == epoch
    }

    /// Drop one scope entirely (room archived/deleted):
    /// draft, intent and attachment temp files go, the
    /// epoch bump makes any in-flight completion a no-op.
    @MainActor static func clearScope(_ scope: String) {
        epochs[scope] = epoch(scope) + 1
        claims.removeValue(forKey: scope)
        RoomDraftStore.drafts.removeValue(forKey: scope)
        intents.removeValue(forKey: scope)
        let items = RoomAttachmentDraftStore.byScope
            .removeValue(forKey: scope) ?? []
        for item in items {
            try? FileManager.default.removeItem(
                at: item.fileURL)
        }
    }

    @MainActor static func clearProfile(_ profileId: String) {
        let prefix = profileId + "|"
        let scopes = Set(RoomDraftStore.drafts.keys)
            .union(RoomAttachmentDraftStore.byScope.keys)
            .union(intents.keys)
            .union(claims.keys)
            .filter { $0.hasPrefix(prefix) }
        for scope in scopes { clearScope(scope) }
    }

    @MainActor static func clearAll() {
        let scopes = Set(RoomDraftStore.drafts.keys)
            .union(RoomAttachmentDraftStore.byScope.keys)
            .union(intents.keys)
            .union(claims.keys)
        for scope in scopes { clearScope(scope) }
    }
}

/// Temp-file handling for room attachments. All functions
/// are nonisolated: file copies and size checks run off the
/// main actor, sizes are decided from metadata before any
/// bytes move, and copies are verified byte-exact.
enum RoomTempFiles {
    struct Imported: Equatable, Sendable {
        var name: String
        var fileURL: URL
        var size: Int64
    }

    enum ImportError: LocalizedError {
        case oversized
        case copyMismatch
        var errorDescription: String? {
            switch self {
            case .oversized:
                return "聊天室单个附件最多 32 MiB"
            case .copyMismatch:
                return "附件复制不完整，请重试"
            }
        }
    }

    static func makeURL(name: String) throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("tmuxweb-room-uploads",
                                    isDirectory: true)
        try FileManager.default.createDirectory(
            at: dir, withIntermediateDirectories: true)
        let base = (name as NSString).lastPathComponent
        return dir.appendingPathComponent(
            UUID().uuidString + "-" + (base.isEmpty ? "file" : base))
    }

    static func fileSize(_ url: URL) -> Int64? {
        let attrs = try? FileManager.default
            .attributesOfItem(atPath: url.path)
        return (attrs?[.size] as? NSNumber)?.int64Value
    }

    /// Copy one picked file into the room temp dir. The
    /// size gate runs on metadata first, so an oversized
    /// file is rejected without reading its bytes.
    static func importFile(_ url: URL,
                           name: String? = nil) throws
        -> Imported {
        guard let size = fileSize(url) else {
            throw ImportError.copyMismatch
        }
        guard size <= RoomLogic.maxUploadBytes else {
            throw ImportError.oversized
        }
        let displayName = name ?? url.lastPathComponent
        let dest = try makeURL(name: displayName)
        do {
            try FileManager.default.copyItem(at: url, to: dest)
        } catch {
            try? FileManager.default.removeItem(at: dest)
            throw error
        }
        guard fileSize(dest) == size else {
            try? FileManager.default.removeItem(at: dest)
            throw ImportError.copyMismatch
        }
        let base = (displayName as NSString).lastPathComponent
        return Imported(name: base.isEmpty ? "file" : base,
                        fileURL: dest, size: size)
    }

    /// Sequential (bounded-concurrency) import of
    /// security-scoped file-picker URLs, off the main actor.
    static func importFiles(_ urls: [URL]) async
        -> (imported: [Imported], error: String?) {
        var imported: [Imported] = []
        var firstError: String?
        for url in urls {
            if Task.isCancelled { break }
            let scoped = url
                .startAccessingSecurityScopedResource()
            do {
                imported.append(try importFile(url))
            } catch {
                if firstError == nil {
                    firstError = error.localizedDescription
                }
            }
            if scoped {
                url.stopAccessingSecurityScopedResource()
            }
        }
        return (imported, firstError)
    }
}

/// Photo/video picker payload as a file, never Data: the
/// importing closure receives the picked file on disk,
/// size-gates it from metadata and copies it into the room
/// temp dir, so a huge video is rejected before its bytes
/// are ever loaded into memory.
private struct RoomPickedFile: Transferable, Sendable {
    var imported: RoomTempFiles.Imported

    static var transferRepresentation:
        some TransferRepresentation {
        FileRepresentation(contentType: .movie,
                           exporting: { picked in
            SentTransferredFile(picked.imported.fileURL)
        }, importing: { received in
            RoomPickedFile(imported: try RoomTempFiles
                .importFile(received.file))
        })
        FileRepresentation(contentType: .image,
                           exporting: { picked in
            SentTransferredFile(picked.imported.fileURL)
        }, importing: { received in
            RoomPickedFile(imported: try RoomTempFiles
                .importFile(received.file))
        })
    }
}

struct RoomChatView: View {
    let api: APIClient
    let initialRoom: Room
    var canvasEmbedded = false
    /// Archive/delete landed: the shell clears currentRoom
    /// and slides back to the sidebar.
    var onRoomGone: (() -> Void)? = nil
    /// Open a member's pane Chat (member_ref is the pane id).
    var onOpenMemberChat: ((String) -> Void)? = nil

    @Environment(\.horizontalSizeClass) private var sizeClass
    @Environment(\.scenePhase) private var scenePhase
    private var immersive: Bool { sizeClass == .compact }

    @State private var room: Room
    @State private var members: [RoomMember] = []
    @State private var detailRevision = 0
    @State private var messages: [RoomMessage] = []
    /// Contiguous read cursor: only advances across seqs
    /// actually present, independently of POST responses
    /// and delivery refresh.
    @State private var cursor = 0
    @State private var lastSeqHint = 0
    @State private var loaded = false
    @State private var error: String?
    @State private var inFlight: RoomLogic.SendIntent?
    private var sending: Bool { inFlight != nil }
    /// Failed send kept for retry with the SAME
    /// client_msg_id, so a lost response cannot double-post.
    /// Mirrored in RoomScopeStore so it (and an in-flight
    /// intent) survives navigation away and back.
    @State private var failedSend: RoomLogic.SendIntent?
    @State private var replyTo: RoomMessage?
    /// Bumped on every user reply selection/cancel, so a
    /// send completion can tell its own reply from a newer
    /// selection of even the same message.
    @State private var replyRevision = 0
    /// This appearance's claim on the scope; completions
    /// from a retired appearance never write view state.
    @State private var claimToken: UUID?
    @State private var receiptTracker =
        RoomLogic.SubmittedReceiptTracker()
    @State private var pollCoalescer = RoomLogic.PollCoalescer()
    @State private var intentWatcher: Task<Void, Never>?
    @State private var showMembers = false
    @State private var membersFocusRef: String?
    @State private var membersBriefRef: String?
    @State private var attachments: [RoomPendingAttachment] = []
    @State private var uploadTasks: [UUID: Task<Void, Never>] = [:]
    @State private var uploadGate = RoomLogic.UploadAttemptGate()
    @State private var uploadQueue: [UUID] = []
    @State private var translatingDraft = false
    /// Received-message translations by seq (inline bilingual,
    /// original preserved). Bounded; scoped to this room view.
    @State private var translations: [Int: String] = [:]
    @State private var translationBusy: Set<Int> = []
    @State private var translationHidden: Set<Int> = []
    @StateObject private var translateStore: TranslationStore
    @State private var showSettings = false
    @State private var pauseBusy = false
    // Plain reference, not @StateObject: keystrokes must
    // re-render the composer child alone, never the rows.
    @State private var composer = ChatComposerModel()

    init(api: APIClient, room: Room, canvasEmbedded: Bool = false,
         onRoomGone: (() -> Void)? = nil,
         onOpenMemberChat: ((String) -> Void)? = nil) {
        self.api = api
        self.initialRoom = room
        self.canvasEmbedded = canvasEmbedded
        self.onRoomGone = onRoomGone
        self.onOpenMemberChat = onOpenMemberChat
        _room = State(initialValue: room)
        _translateStore = StateObject(
            wrappedValue: TranslationStore(api: api))
    }

    /// Scope key for delayed completions: a result minted for
    /// another profile/server/room must never land here.
    private var scopeKey: String {
        RoomLogic.roomScope(profileId: api.config.profileId,
                            baseURL: api.config.baseURL,
                            roomId: room.id)
    }

    var body: some View {
        PerfProbe.body("room")
        return VStack(spacing: 0) {
            if immersive { topBar }
            if room.agentPaused { pausedBanner }
            ScrollViewReader { proxy in
                ScrollView {
                    RoomRowsView(
                        api: api, roomId: room.id,
                        scopeKey: scopeKey,
                        messages: messages, members: members,
                        isOwner: isOwner,
                        translations: translations,
                        translationBusy: translationBusy,
                        translationHidden: translationHidden,
                        onReply: { replyTo = $0
                            replyRevision += 1
                            composer.requestFocus() },
                        onMention: { mention($0) },
                        onResolve: { message, ref, action in
                            resolveDelivery(message: message,
                                            memberRef: ref,
                                            action: action)
                        },
                        onOpenMemberChat: { ref in
                            onOpenMemberChat?(ref)
                        },
                        onAuthorize: { ref in
                            membersFocusRef = ref
                            membersBriefRef = nil
                            showMembers = true
                        },
                        onAssignBrief: { ref in
                            membersFocusRef = ref
                            membersBriefRef = ref
                            showMembers = true
                        },
                        onResolveSeq: { seq, queued, ref, action in
                            await resolveDelivery(
                                seq: seq, queuedSeq: queued,
                                memberRef: ref, action: action)
                        },
                        onTranslate: { translateMessage($0) })
                        .equatable()
                        .padding(.horizontal, 14)
                        .padding(.vertical, 12)
                }
                .defaultScrollAnchor(.bottom)
                .onChange(of: messages.last?.seq) { _, seq in
                    guard let seq else { return }
                    withAnimation(.easeOut(duration: 0.2)) {
                        proxy.scrollTo(seq, anchor: .bottom)
                    }
                }
            }
            if let failedSend {
                HStack(spacing: 8) {
                    Text("发送失败").font(.caption)
                        .foregroundStyle(.red)
                    Button("重试") { retryFailed(failedSend) }
                        .font(.caption)
                        .disabled(sending)
                    Spacer()
                    Button {
                        // Discard: drop the retained intent
                        // too, or it would resurface on return.
                        if RoomScopeStore.intents[scopeKey]?
                            .intent.clientMsgId
                            == failedSend.clientMsgId {
                            RoomScopeStore.intents
                                .removeValue(forKey: scopeKey)
                        }
                        self.failedSend = nil
                    } label: {
                        Image(systemName: "xmark")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("关闭提示")
                }
                .padding(.horizontal, 16)
                .padding(.top, 4)
            } else if let error {
                Text(error).font(.caption).foregroundStyle(.red)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 16)
                    .padding(.top, 4)
            }
            if let replyTo {
                HStack(spacing: 6) {
                    Image(systemName: "arrowshape.turn.up.left")
                        .font(.caption2).foregroundStyle(.secondary)
                    Text("回复 \(replyTo.displaySender)：\(replyTo.body)")
                        .font(.caption).foregroundStyle(.secondary)
                        .lineLimit(1)
                    Spacer()
                    Button {
                        self.replyTo = nil
                        replyRevision += 1
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.caption)
                            .foregroundStyle(.tertiary)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("取消回复")
                }
                .padding(.horizontal, 16)
                .padding(.top, 4)
            }
            RoomComposerView(
                model: composer, sending: sending,
                members: members, isOwner: isOwner,
                attachments: attachments,
                translating: translatingDraft,
                onSend: { send() },
                onTranslateDraft: { translateDraft() },
                onAttachFiles: { addAttachmentFiles($0) },
                onAttachImported: { addImportedAttachments($0) },
                onImportError: { error = $0 },
                onRetryAttachment: { retryAttachment($0) },
                onRemoveAttachment: { removeAttachment($0) })
        }
        .background(Color.twSystemBackground)
        .navigationTitle(room.displayName)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar(immersive ? .hidden : .visible,
                 for: .navigationBar)
        .toolbar {
            if !immersive {
                twCompactItem(placement: .topBarTrailing) {
                    HStack(spacing: 2) {
                        membersButton
                        settingsButton
                    }
                }
            }
        }
        .sheet(isPresented: $showMembers) {
            RoomMembersView(api: api, room: room,
                            members: members,
                            focusRef: membersFocusRef,
                            briefRef: membersBriefRef,
                            onOpenMemberChat: { ref in
                                showMembers = false
                                onOpenMemberChat?(ref)
                            }) { fresh in
                if fresh != members { members = fresh }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showSettings) {
            RoomSettingsView(api: api, room: room,
                             onSaved: { saved in
                                 if saved != room { room = saved }
                             },
                             onArchived: {
                                 showSettings = false
                                 // Discard this scope's draft,
                                 // intent and temp files.
                                 RoomScopeStore
                                     .clearScope(scopeKey)
                                 onRoomGone?()
                             })
            .presentationDetents([.large])
        }
        .task { await runPoll() }
        .onAppear { appear() }
        .onDisappear { disappear() }
        .onChange(of: attachments) { _, items in
            // Only the claim owner mirrors into the store; a
            // retired appearance must not overwrite the new
            // owner's rows (or resurrect a cleared scope).
            guard RoomScopeStore.isClaimCurrent(
                scopeKey, token: claimToken) else { return }
            if items.isEmpty {
                RoomAttachmentDraftStore.byScope
                    .removeValue(forKey: scopeKey)
            } else {
                RoomAttachmentDraftStore.byScope[scopeKey] = items
            }
        }
        .onChange(of: composer.draft) { _, draft in
            guard RoomScopeStore.isClaimCurrent(
                scopeKey, token: claimToken) else { return }
            if draft.isEmpty {
                RoomDraftStore.drafts.removeValue(forKey: scopeKey)
            } else {
                RoomDraftStore.drafts[scopeKey] = draft
            }
        }
    }

    private func appear() {
        let scope = scopeKey
        claimToken = RoomScopeStore.claim(scope)
        // A prior claim can settle while this view is offscreen. The
        // scoped copies then supersede even non-empty retained @State.
        composer.draft = RoomDraftStore.drafts[scope] ?? ""
        attachments = Array((RoomAttachmentDraftStore.byScope[scope] ?? [])
            .prefix(RoomLogic.maxUploadFiles))
        // Restart unfinished uploads on every return, even
        // when this same view retained its rows across the
        // disappear (tasks were cancelled there). Stable
        // tokens resume from the server 409 offset.
        for item in attachments where item.isUploading {
            startUpload(item)
        }
        let entry = RoomScopeStore.intents[scope]
        if entry == nil, let completed = inFlight {
            clearSentReply(completed)
        }
        failedSend = entry?.failed == true ? entry?.intent : nil
        inFlight = entry?.failed == false ? entry?.intent : nil
        if let pending = inFlight {
            watchIntent(scope: scope, clientMsgId: pending.clientMsgId,
                        originalDraft: pending.originalDraft)
        }
    }

    private func disappear() {
        let scope = scopeKey
        let owner = RoomScopeStore.isClaimCurrent(
            scope, token: claimToken)
        if owner {
            if composer.draft.isEmpty {
                RoomDraftStore.drafts.removeValue(forKey: scope)
            } else {
                RoomDraftStore.drafts[scope] = composer.draft
            }
            if attachments.isEmpty {
                RoomAttachmentDraftStore.byScope
                    .removeValue(forKey: scope)
            } else {
                RoomAttachmentDraftStore.byScope[scope] = attachments
            }
        }
        // Cancel upload work; rows stay isUploading and
        // restart on return. The gate forgets attempts so a
        // late stale completion cannot clear a newer task.
        for task in uploadTasks.values { task.cancel() }
        uploadTasks = [:]
        uploadGate.cancelAll()
        uploadQueue = []
        intentWatcher?.cancel()
        intentWatcher = nil
        RoomScopeStore.retire(scope, token: claimToken)
        claimToken = nil
    }

    /// While a send minted before navigation is still in
    /// flight, watch the store for its completion: success
    /// clears the intent (and the consumed draft/attachments
    /// were settled in the store by the completion), failure
    /// surfaces the retry. Bounded by this appearance.
    private func watchIntent(scope: String,
                             clientMsgId: String,
                             originalDraft: String) {
        intentWatcher?.cancel()
        intentWatcher = Task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(400))
                if Task.isCancelled { return }
                guard RoomScopeStore.isClaimCurrent(
                    scope, token: claimToken) else { return }
                guard let entry = RoomScopeStore.intents[scope],
                      entry.intent.clientMsgId == clientMsgId
                else {
                    if let completed = inFlight {
                        clearSentReply(completed)
                    }
                    inFlight = nil
                    // Settled elsewhere: re-sync composer and
                    // attachments from the store, then poll
                    // so the landed message renders.
                    if let draft = RoomDraftStore.drafts[scope] {
                        if composer.draft != draft {
                            composer.draft = draft
                        }
                    } else if composer.draft == originalDraft {
                        composer.draft = ""
                    }
                    let saved = RoomAttachmentDraftStore
                        .byScope[scope] ?? []
                    if saved != attachments {
                        attachments = saved
                    }
                    await pollMessages()
                    return
                }
                if entry.failed {
                    failedSend = entry.intent
                    inFlight = nil
                    return
                }
            }
        }
    }

    private var topBar: some View {
        ChatTopBar(title: room.displayName) {
            Text(memberSubtitle)
                .font(.caption2).foregroundStyle(.secondary)
                .lineLimit(1)
        } trailing: {
            HStack(spacing: 2) {
                membersButton
                settingsButton
            }
        }
    }

    private var isOwner: Bool {
        RoomLogic.humanIsOwner(room: room, members: members)
    }

    private var pausedBanner: some View {
        HStack(spacing: 8) {
            Image(systemName: "pause.circle.fill")
                .foregroundStyle(.orange)
            Text("成员唤醒已暂停：消息仍会记录，但不会唤醒成员。")
                .font(.caption)
                .frame(maxWidth: .infinity, alignment: .leading)
            if room.caps.canPause {
                Button(pauseBusy ? "恢复中…" : "恢复") {
                    setPaused(false)
                }
                .font(.caption.weight(.semibold))
                .buttonStyle(.bordered)
                .controlSize(.small)
                .disabled(pauseBusy)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(Color.orange.opacity(0.12))
    }

    private func setPaused(_ paused: Bool) {
        guard !pauseBusy else { return }
        pauseBusy = true
        Task {
            defer { pauseBusy = false }
            do {
                if let fresh = try await api.pauseRoom(
                    id: room.id, paused: paused) {
                    if fresh != room { room = fresh }
                } else {
                    room.agentPaused = paused
                }
                error = nil
            } catch {
                self.error = (paused ? "暂停" : "恢复")
                    + "失败：" + error.localizedDescription
            }
        }
    }

    private func resolveDelivery(message: RoomMessage,
                                 memberRef: String,
                                 action: String) {
        Task {
            _ = await resolveDelivery(seq: message.seq,
                                      memberRef: memberRef,
                                      action: action)
        }
    }

    /// Resolve one delivery by seq (the blocked-by row
    /// resolves the OLD uncertain seq, not the queued
    /// message that surfaced it). Awaits the server
    /// acknowledgement and reports it, so the row only
    /// claims success after the server does and recovers
    /// its buttons on failure. Both the old seq and the
    /// queued row that surfaced it are re-read.
    private func resolveDelivery(seq: Int,
                                 queuedSeq: Int? = nil,
                                 memberRef: String,
                                 action: String) async -> Bool {
        let scope = scopeKey
        do {
            try await api.resolveRoomDelivery(
                id: room.id, seq: seq,
                memberRef: memberRef, action: action)
            guard scope == scopeKey else { return false }
            error = nil
            let seqs = Array(Set([seq, queuedSeq].compactMap { $0 }))
            if let page = try? await api.roomMessagesBySeqs(
                id: room.id, seqs: seqs),
               scope == scopeKey {
                apply(page, advance: false)
            }
            return true
        } catch {
            guard scope == scopeKey else { return false }
            self.error = "投递处理失败："
                + error.localizedDescription
            return false
        }
    }

    private var memberSubtitle: String {
        let count = members.isEmpty
            ? (room.memberCount ?? 0) : members.count
        var parts = ["\(count) 位成员"]
        if let topic = room.topic, !topic.isEmpty {
            parts.append(topic)
        }
        if room.agentPaused { parts.append("已暂停") }
        return parts.joined(separator: " · ")
    }

    private var membersButton: some View {
        Button { showMembers = true } label: {
            CompactBarIcon(systemName: "person.2", width: 32)
        }
        .accessibilityLabel("成员管理")
    }

    private var settingsButton: some View {
        Button { showSettings = true } label: {
            CompactBarIcon(systemName: "gearshape", width: 32)
        }
        .accessibilityLabel("房间设置")
    }

    private func mention(_ message: RoomMessage) {
        let name = message.displaySender
        if !composer.draft.contains("@" + name) {
            composer.draft += (composer.draft.isEmpty
                || composer.draft.hasSuffix(" ") ? "" : " ")
                + "@" + name + " "
        }
        composer.requestFocus()
    }

    // MARK: - loading / polling

    /// Initial load + incremental poll, alive only while
    /// this surface is on the canvas (.task cancels when
    /// another surface swaps in). Idle polls write nothing:
    /// mergeMessages returns nil and the roster refresh
    /// compares before assigning. A failed initial load
    /// retries the bounded latest page with foreground
    /// backoff instead of leaving loaded=false forever —
    /// never a walk from seq zero.
    private func runPoll() async {
        var attempt = 0
        while !loaded, !Task.isCancelled {
            if scenePhase == .active {
                if await loadInitial() { break }
                attempt += 1
                try? await Task.sleep(for: .seconds(
                    RoomLogic.initialLoadBackoff(
                        attempt: attempt - 1)))
            } else {
                try? await Task.sleep(for: .seconds(3))
            }
        }
        var tick = 0
        while !Task.isCancelled {
            try? await Task.sleep(for: .seconds(3))
            if Task.isCancelled { return }
            guard scenePhase == .active else { continue }
            tick += 1
            await pollMessages()
            // Roster/settings drift (a member joined from
            // another client) rides a slower cadence than
            // the message stream.
            if tick % 5 == 0 { await refreshDetail() }
        }
    }

    @discardableResult
    private func loadInitial() async -> Bool {
        await refreshDetail()
        do {
            // Bounded latest page first, never a walk from
            // seq 0 through the whole history.
            let page = try await api.roomLatestMessages(
                id: room.id, limit: 100)
            apply(page, advance: false)
            if let lastSeq = page.lastSeq {
                lastSeqHint = lastSeq
                // Cursor sits at the tail only when the
                // latest page actually reaches it.
                if page.messages.last?.seq == lastSeq {
                    cursor = lastSeq
                } else {
                    cursor = RoomLogic.advanceCursor(
                        0, messages: messages)
                }
            }
            loaded = true
            if error != nil { error = nil }
            return true
        } catch {
            if !loaded { self.error = error.localizedDescription }
            return loaded
        }
    }

    /// Coalesced poll entry: timer ticks and send
    /// completions overlapping an in-flight poll collapse
    /// into one extra run, never stacked requests.
    private func pollMessages() async {
        guard loaded else { return }
        guard pollCoalescer.begin() else { return }
        while true {
            await pollOnce()
            if Task.isCancelled {
                pollCoalescer.reset()
                return
            }
            if !pollCoalescer.finish() { return }
        }
    }

    private func pollOnce() async {
        do {
            // Tail: advance the contiguous cursor page by
            // page until the server has no more (concurrent
            // senders included).
            for _ in 0..<20 {
                let before = cursor
                let page = try await api.roomMessages(
                    id: room.id, afterSeq: cursor, limit: 100)
                apply(page)
                if !page.hasMore || page.messages.isEmpty {
                    break
                }
                if cursor == before { break }
            }
            // Delivery/receipt refresh by seq, independent of
            // the cursor: unsettled rows plus due submitted
            // rows awaiting started_at settle in place
            // without dragging the tail back. No due rows =
            // no seq request (no idle full pulls).
            let now = Date().timeIntervalSince1970
            let due = receiptTracker.dueSeqs(now: now)
            let seqs = Array(Set(
                RoomLogic.unsettledSeqs(messages) + due))
                .sorted()
            if !due.isEmpty {
                receiptTracker.markPolled(due, now: now)
            }
            for chunkStart in stride(from: 0, to: seqs.count,
                                     by: 100) {
                let chunk = Array(seqs[chunkStart
                    ..< min(chunkStart + 100, seqs.count)])
                let page = try await api.roomMessagesBySeqs(
                    id: room.id, seqs: chunk)
                apply(page, advance: false)
            }
        } catch {
            // Transient poll failures stay silent; the next
            // tick retries and the stream self-heals.
        }
    }

    private func apply(_ page: RoomMessagesResponse,
                       advance: Bool = true) {
        if let merged = RoomLogic.mergeMessages(
            current: messages, incoming: page.messages) {
            messages = merged
        }
        // Track submitted rows until started_at lands;
        // observe also stops tracking accepted/old rows.
        // Only write state when the tracker actually changed.
        if !page.messages.isEmpty || !receiptTracker.isEmpty {
            var tracker = receiptTracker
            tracker.observe(page.messages,
                            now: Date().timeIntervalSince1970)
            if tracker != receiptTracker {
                receiptTracker = tracker
            }
        }
        if let lastSeq = page.lastSeq {
            lastSeqHint = max(lastSeqHint, lastSeq)
        }
        if advance {
            cursor = RoomLogic.advanceCursor(
                cursor, messages: messages)
        }
    }

    private func refreshDetail() async {
        // Revision guard (Web 0.231.5 loadDetail): a slow
        // detail reply must not resurrect a departed member
        // over a newer roster.
        detailRevision += 1
        let revision = detailRevision
        guard let detail = try? await api.roomDetail(id: room.id),
              revision == detailRevision else { return }
        if let fresh = detail.room, fresh != room { room = fresh }
        let roster = RoomLogic.roster(detail.members)
        if roster != members { members = roster }
    }

    // MARK: - translation

    /// Draft -> editable English (Web roomText). The exact
    /// mention set must survive; otherwise the original draft
    /// is kept untouched. A draft edited mid-flight discards
    /// the result instead of overwriting newer typing.
    private func translateDraft() {
        let text = composer.draft
        guard !text.trimmingCharacters(
            in: .whitespacesAndNewlines).isEmpty,
            !translatingDraft else { return }
        let before = RoomLogic.mentions(in: text, members: members)
        let scope = scopeKey
        translatingDraft = true
        Task {
            defer { translatingDraft = false }
            do {
                let result = try await translateStore.translateRoom(
                    text: text, target: "en", roomId: room.id)
                guard scope == scopeKey,
                      composer.draft == text else { return }
                let after = RoomLogic.mentions(
                    in: result, members: members)
                guard RoomLogic.mentionsPreserved(
                    before: before, after: after) else {
                    error = "译文改变了提及对象，已保留原文"
                    return
                }
                composer.draft = result
                error = nil
                composer.requestFocus()
            } catch {
                if scope == scopeKey {
                    self.error = error.localizedDescription
                }
            }
        }
    }

    /// Received message -> inline Chinese, original preserved
    /// (tap again hides/shows the cached translation).
    private func translateMessage(_ message: RoomMessage) {
        if translations[message.seq] != nil {
            if translationHidden.contains(message.seq) {
                translationHidden.remove(message.seq)
            } else {
                translationHidden.insert(message.seq)
            }
            return
        }
        guard !message.body.isEmpty,
              !translationBusy.contains(message.seq) else { return }
        let scope = scopeKey
        let seq = message.seq
        let body = message.body
        translationBusy.insert(seq)
        Task {
            defer { translationBusy.remove(seq) }
            do {
                let result = try await translateStore.translateRoom(
                    text: body, target: "zh", roomId: room.id)
                guard scope == scopeKey,
                      messages.first(where: { $0.seq == seq })?.body
                        == body else { return }
                if translations.count >= 100,
                   let oldest = translations.keys.min() {
                    translations.removeValue(forKey: oldest)
                    translationHidden.remove(oldest)
                }
                translations[seq] = result
                translationHidden.remove(seq)
            } catch {
                if scope == scopeKey {
                    self.error = error.localizedDescription
                }
            }
        }
    }

    // MARK: - attachments

    /// File-picker import: copies run off the main actor,
    /// sequentially, size-gated from metadata before bytes
    /// move. A retired appearance (account switch, logout,
    /// room discarded) discards the copies instead of
    /// resurrecting them into a cleared scope.
    private func addAttachmentFiles(_ urls: [URL]) {
        let scope = scopeKey
        let claim = claimToken
        let epoch = RoomScopeStore.epoch(scope)
        Task {
            let result = await RoomTempFiles.importFiles(urls)
            guard RoomScopeStore.isClaimCurrent(
                    scope, token: claim),
                  RoomScopeStore.isEpochCurrent(
                    scope, epoch: epoch) else {
                for item in result.imported {
                    try? FileManager.default
                        .removeItem(at: item.fileURL)
                }
                return
            }
            if let importError = result.error {
                error = "添加附件失败：" + importError
            }
            addImportedAttachments(result.imported)
        }
    }

    /// Photo/video files already copied to temp by the
    /// picker's file representation; same claim/count
    /// discipline, excess temp files are deleted.
    private func addImportedAttachments(
        _ imported: [RoomTempFiles.Imported]
    ) {
        for item in imported {
            switch RoomLogic.importDecision(
                size: item.size,
                existingCount: attachments.count) {
            case .ok:
                appendAttachment(item)
            case .tooMany:
                try? FileManager.default
                    .removeItem(at: item.fileURL)
                error = "每条消息最多 "
                    + "\(RoomLogic.maxUploadFiles) 个附件"
            case .oversized:
                try? FileManager.default
                    .removeItem(at: item.fileURL)
                error = "聊天室单个附件最多 32 MiB"
            }
        }
    }

    private func appendAttachment(
        _ imported: RoomTempFiles.Imported
    ) {
        let item = RoomPendingAttachment(
            id: UUID(), name: imported.name,
            fileURL: imported.fileURL, size: imported.size,
            token: RoomLogic.newUploadToken())
        attachments.append(item)
        error = nil
        startUpload(item)
    }

    /// Bounded-concurrency upload queue: at most
    /// RoomLogic.maxConcurrentUploads run at once, the rest
    /// wait their turn. Each run is an attempt in the gate;
    /// a stale attempt's completion/progress/defer can never
    /// clear or overwrite a newer attempt.
    private func startUpload(_ item: RoomPendingAttachment) {
        guard uploadTasks[item.id] == nil,
              !uploadQueue.contains(item.id) else { return }
        uploadQueue.append(item.id)
        pumpUploadQueue()
    }

    private func pumpUploadQueue() {
        while uploadGate.activeCount
                < RoomLogic.maxConcurrentUploads,
              !uploadQueue.isEmpty {
            let id = uploadQueue.removeFirst()
            guard let item = attachments.first(
                    where: { $0.id == id }),
                  item.isUploading,
                  let attempt = uploadGate.begin(id)
            else { continue }
            runUpload(item, attempt: attempt)
        }
    }

    private func runUpload(_ item: RoomPendingAttachment,
                           attempt: UUID) {
        let scope = scopeKey
        let claim = claimToken
        let epoch = RoomScopeStore.epoch(scope)
        let roomId = room.id
        uploadTasks[item.id] = Task {
            defer {
                // Only the current attempt unregisters itself
                // and pumps the queue; a stale finish leaves
                // the newer task's registration untouched.
                if uploadGate.finish(item.id, attempt) {
                    uploadTasks[item.id] = nil
                    pumpUploadQueue()
                }
            }
            do {
                let receipt = try await api.uploadRoomFile(
                    id: roomId, name: item.name,
                    fileURL: item.fileURL,
                    token: item.token) { progress in
                    Task { @MainActor in
                        guard uploadGate.isCurrent(
                                item.id, attempt),
                              RoomScopeStore.isClaimCurrent(
                                scope, token: claim),
                              let idx = attachments.firstIndex(
                                where: { $0.id == item.id
                                    && $0.token == item.token }),
                              attachments[idx].receipt == nil,
                              attachments[idx].progress != progress
                        else { return }
                        attachments[idx].progress = progress
                    }
                }
                guard uploadGate.isCurrent(item.id, attempt),
                      RoomScopeStore.isClaimCurrent(
                        scope, token: claim),
                      RoomScopeStore.isEpochCurrent(
                        scope, epoch: epoch),
                      let idx = attachments.firstIndex(
                        where: { $0.id == item.id
                            && $0.token == item.token })
                else { return }
                attachments[idx].receipt = receipt
                attachments[idx].progress = 1
                attachments[idx].error = nil
            } catch {
                // Cancellation (disappear/remove) is not an
                // error row: it stays isUploading and restarts
                // on return with the same token.
                if error is CancellationError
                    || Task.isCancelled {
                    return
                }
                guard uploadGate.isCurrent(item.id, attempt),
                      RoomScopeStore.isClaimCurrent(
                        scope, token: claim),
                      let idx = attachments.firstIndex(
                        where: { $0.id == item.id
                            && $0.token == item.token })
                else { return }
                attachments[idx].error =
                    error.localizedDescription
            }
        }
    }

    private func retryAttachment(_ item: RoomPendingAttachment) {
        guard let idx = attachments.firstIndex(
            where: { $0.id == item.id }) else { return }
        attachments[idx].error = nil
        attachments[idx].progress = 0
        startUpload(attachments[idx])
    }

    private func removeAttachment(_ item: RoomPendingAttachment) {
        // Discard: cancel work, drop the queue slot and the
        // temp file; the gate forgets the attempt so its
        // late completion lands nowhere.
        uploadTasks[item.id]?.cancel()
        uploadTasks[item.id] = nil
        uploadGate.cancel(item.id)
        uploadQueue.removeAll { $0 == item.id }
        attachments.removeAll { $0.id == item.id }
        try? FileManager.default.removeItem(at: item.fileURL)
        pumpUploadQueue()
    }

    // MARK: - sending

    private func send() {
        let typed = composer.draft
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !sending, !translatingDraft else { return }
        if attachments.contains(where: { $0.isUploading }) {
            error = "请等待上传完成，或重试失败的附件"
            return
        }
        if attachments.contains(where: { $0.error != nil }) {
            error = "请重试失败的附件，或移除后再发送"
            return
        }
        let ready = attachments.filter(\.isReady)
        let text = typed.isEmpty && !ready.isEmpty ? "附件" : typed
        guard !text.isEmpty else { return }
        let mentions = RoomLogic.mentions(in: text,
                                          members: members)
        let fileIds = ready.compactMap { $0.receipt?.id }
        guard RoomLogic.sendableFileIds(fileIds) != nil else {
            error = "附件回执无效，请移除后重新添加"
            return
        }
        // One intent, one client_msg_id: reuse only when
        // text, mentions, reply and file_ids are all
        // unchanged from the retained failed intent.
        let reuse = failedSend.flatMap { failed -> String? in
            failed.matches(text: text, mentions: mentions,
                           replyToSeq: replyTo?.seq,
                           fileIds: fileIds)
                ? failed.clientMsgId : nil
        }
        deliver(RoomLogic.SendIntent(
            text: text,
            clientMsgId: reuse ?? UUID().uuidString,
            replyToSeq: replyTo?.seq, mentions: mentions,
            fileIds: fileIds,
            attachmentIds: ready.map(\.id),
            originalDraft: composer.draft,
            replyRevision: replyRevision))
    }

    private func retryFailed(_ failed: RoomLogic.SendIntent) {
        guard !sending else { return }
        // The retry belongs to the original send. A newer draft or
        // reply selection must survive its acknowledgement.
        deliver(failed)
    }

    private func clearSentReply(_ intent: RoomLogic.SendIntent) {
        if intent.shouldClearReply(currentSeq: replyTo?.seq,
                                   currentRevision: replyRevision) {
            replyTo = nil
        }
    }

    private func deliver(_ intent: RoomLogic.SendIntent) {
        let scope = scopeKey
        let claim = claimToken
        let epoch = RoomScopeStore.epoch(scope)
        // Retain the outstanding intent before the request:
        // navigation or a lost response keeps the same
        // client_msg_id for the retry.
        RoomScopeStore.intents[scope] =
            RoomScopeStore.IntentEntry(intent: intent,
                                       failed: false)
        inFlight = intent
        Task {
            defer {
                if RoomScopeStore.isClaimCurrent(
                    scope, token: claim) {
                    inFlight = nil
                }
            }
            do {
                let message = try await api.sendRoomMessage(
                    id: room.id, text: intent.text,
                    mentions: intent.mentions,
                    replyTo: intent.replyToSeq,
                    clientMsgId: intent.clientMsgId,
                    fileIds: intent.fileIds)
                settleSendSuccess(intent, scope: scope,
                                  claim: claim, epoch: epoch,
                                  message: message)
            } catch {
                settleSendFailure(intent, scope: scope,
                                  claim: claim, epoch: epoch,
                                  error: error)
            }
        }
    }

    /// Success settles the store first (even if this
    /// appearance retired while in flight, as long as the
    /// scope was not discarded/logged out), then the view
    /// when this appearance still owns the claim. Draft and
    /// reply clear only while they still match the intent's
    /// snapshot — newer typing/selection survives.
    private func settleSendSuccess(
        _ intent: RoomLogic.SendIntent, scope: String,
        claim: UUID?, epoch: Int, message: RoomMessage?
    ) {
        guard RoomScopeStore.isEpochCurrent(scope, epoch: epoch)
        else { return }
        if RoomScopeStore.intents[scope]?.intent.clientMsgId
            == intent.clientMsgId {
            RoomScopeStore.intents.removeValue(forKey: scope)
        }
        // Consume only the attachments this intent sent,
        // from the store copy (covers a retired appearance).
        if var saved = RoomAttachmentDraftStore.byScope[scope] {
            let consumed = saved.filter {
                intent.attachmentIds.contains($0.id)
            }
            saved.removeAll {
                intent.attachmentIds.contains($0.id)
            }
            if saved.isEmpty {
                RoomAttachmentDraftStore.byScope
                    .removeValue(forKey: scope)
            } else {
                RoomAttachmentDraftStore.byScope[scope] = saved
            }
            for item in consumed {
                try? FileManager.default
                    .removeItem(at: item.fileURL)
            }
        }
        if RoomDraftStore.drafts[scope] == intent.originalDraft {
            RoomDraftStore.drafts.removeValue(forKey: scope)
        }
        guard RoomScopeStore.isClaimCurrent(scope, token: claim)
        else { return }
        failedSend = nil
        if error != nil { error = nil }
        clearSentReply(intent)
        let consumedHere = attachments.filter {
            intent.attachmentIds.contains($0.id)
        }
        attachments.removeAll {
            intent.attachmentIds.contains($0.id)
        }
        for item in consumedHere {
            try? FileManager.default.removeItem(at: item.fileURL)
        }
        if intent.shouldClearDraft(
            currentDraft: composer.draft) {
            composer.draft = ""
        }
        if let message {
            // Merge only; the tail poll advances the
            // contiguous cursor across any gap.
            apply(RoomMessagesResponse(
                messages: [message], lastSeq: message.seq),
                advance: false)
        }
        Task { await pollMessages() }
    }

    private func settleSendFailure(
        _ intent: RoomLogic.SendIntent, scope: String,
        claim: UUID?, epoch: Int, error: Error
    ) {
        guard RoomScopeStore.isEpochCurrent(scope, epoch: epoch)
        else { return }
        // Ambiguous failure: retain the intent as failed so
        // the retry (here or after returning) reuses the
        // same client_msg_id.
        if RoomScopeStore.intents[scope]?.intent.clientMsgId
            == intent.clientMsgId {
            RoomScopeStore.intents[scope] =
                RoomScopeStore.IntentEntry(intent: intent,
                                           failed: true)
        }
        guard RoomScopeStore.isClaimCurrent(scope, token: claim)
        else { return }
        failedSend = intent
        self.error = error.localizedDescription
    }
}

extension RoomMessagesResponse {
    init(messages: [RoomMessage], lastSeq: Int?) {
        self.messages = messages
        self.lastSeq = lastSeq
    }
}

// MARK: - message rows

/// Equatable row list: parent passes that change no message
/// (composer keystrokes never reach here at all; sheet/
/// banner state does) skip row construction entirely.
private struct RoomRowsView: View, Equatable {
    static func == (lhs: RoomRowsView, rhs: RoomRowsView) -> Bool {
        lhs.roomId == rhs.roomId
            && lhs.scopeKey == rhs.scopeKey
            && lhs.messages == rhs.messages
            && lhs.members == rhs.members
            && lhs.isOwner == rhs.isOwner
            && lhs.translations == rhs.translations
            && lhs.translationBusy == rhs.translationBusy
            && lhs.translationHidden == rhs.translationHidden
    }

    let api: APIClient
    let roomId: String
    let scopeKey: String
    let messages: [RoomMessage]
    let members: [RoomMember]
    let isOwner: Bool
    let translations: [Int: String]
    let translationBusy: Set<Int>
    let translationHidden: Set<Int>
    var onReply: (RoomMessage) -> Void
    var onMention: (RoomMessage) -> Void
    var onResolve: (RoomMessage, String, String) -> Void
    var onOpenMemberChat: (String) -> Void
    var onAuthorize: (String) -> Void
    var onAssignBrief: (String) -> Void
    var onResolveSeq: (Int, Int, String, String) async -> Bool
    var onTranslate: (RoomMessage) -> Void

    var body: some View {
        PerfProbe.body("room-rows")
        let bySeq = Dictionary(messages.map { ($0.seq, $0) },
                               uniquingKeysWith: { first, _ in first })
        return LazyVStack(alignment: .leading, spacing: 10) {
            if messages.isEmpty {
                Text("还没有消息，发一条打个招呼吧")
                    .font(.caption).foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity)
                    .padding(.top, 24)
            }
            ForEach(messages) { message in
                RoomMessageRow(
                    api: api, roomId: roomId, scopeKey: scopeKey,
                    message: message,
                    quoted: message.replyTo.flatMap { bySeq[$0] },
                    members: members, isOwner: isOwner,
                    translation: translations[message.seq],
                    translationBusy:
                        translationBusy.contains(message.seq),
                    translationHidden:
                        translationHidden.contains(message.seq),
                    onReply: { onReply(message) },
                    onMention: { onMention(message) },
                    onResolve: { ref, action in
                        onResolve(message, ref, action)
                    },
                    onOpenMemberChat: onOpenMemberChat,
                    onAuthorize: onAuthorize,
                    onAssignBrief: onAssignBrief,
                    onResolveSeq: onResolveSeq,
                    onTranslate: { onTranslate(message) })
                    .equatable()
                    .id(message.seq)
            }
        }
    }
}

/// One group message: system events as a centered capsule,
/// the user's own messages right in a solid accent bubble,
/// everyone else left in a solid secondary bubble under
/// their sender name (members perceive each other by name).
private struct RoomMessageRow: View, Equatable {
    static func == (lhs: RoomMessageRow, rhs: RoomMessageRow) -> Bool {
        lhs.roomId == rhs.roomId
            && lhs.scopeKey == rhs.scopeKey
            && lhs.message == rhs.message && lhs.quoted == rhs.quoted
            && lhs.members == rhs.members
            && lhs.isOwner == rhs.isOwner
            && lhs.translation == rhs.translation
            && lhs.translationBusy == rhs.translationBusy
            && lhs.translationHidden == rhs.translationHidden
    }

    let api: APIClient
    let roomId: String
    let scopeKey: String
    let message: RoomMessage
    var quoted: RoomMessage?
    let members: [RoomMember]
    let isOwner: Bool
    var translation: String?
    var translationBusy = false
    var translationHidden = false
    var onReply: () -> Void
    var onMention: () -> Void
    var onResolve: (String, String) -> Void
    var onOpenMemberChat: (String) -> Void
    var onAuthorize: (String) -> Void
    var onAssignBrief: (String) -> Void
    var onResolveSeq: (Int, Int, String, String) async -> Bool
    var onTranslate: () -> Void

    private var isOwn: Bool {
        ["user", "human", "owner"].contains(
            (message.kind ?? "").lowercased())
            || message.senderRef == "human:owner"
            || message.senderRef == "me"
    }

    private var senderMember: RoomMember? {
        members.first { $0.memberRef == message.senderRef }
    }

    var body: some View {
        Group {
            if message.isSystem {
                VStack(spacing: 2) {
                    Text(message.body)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4)
                        .background(Color.twTertiaryFill,
                                    in: Capsule())
                    // Role-setup turns carry deliveries;
                    // plain system notices do not (Web).
                    if message.setup == true {
                        deliveryLine
                    }
                }
                .frame(maxWidth: .infinity)
            } else if isOwn {
                HStack {
                    Spacer(minLength: 48)
                    VStack(alignment: .trailing, spacing: 2) {
                        quoteLine
                        bubble(own: true)
                        attachmentCards
                        translationLine(own: true)
                        timeLine
                        deliveryLine
                    }
                }
            } else {
                HStack(alignment: .top, spacing: 8) {
                    RoomAvatar(
                        name: message.displaySender,
                        seed: message.senderRef
                            ?? message.displaySender,
                        avatar: senderMember?.avatar,
                        memberIndex: members.firstIndex {
                            $0.memberRef == message.senderRef
                        })
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(message.displaySender)
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(
                                    RoomAvatar.color(
                                        seed: message.senderRef
                                            ?? message.displaySender,
                                        memberIndex: members
                                            .firstIndex {
                                                $0.memberRef
                                                    == message.senderRef
                                            }))
                                .lineLimit(1)
                            if let provider = senderMember?.provider,
                               !provider.isEmpty {
                                Text(RoomLogic.harnessName(provider: provider))
                                    .font(.caption2)
                                    .foregroundStyle(.tertiary)
                                    .lineLimit(1)
                            }
                            timeText
                        }
                        quoteLine
                        bubble(own: false)
                        attachmentCards
                        translationLine(own: false)
                        deliveryLine
                    }
                    Spacer(minLength: 32)
                }
            }
        }
        .contextMenu {
            if !message.isSystem {
                Button { onReply() } label: {
                    Label("回复", systemImage: "arrowshape.turn.up.left")
                }
                Button { onMention() } label: {
                    Label("@\(message.displaySender)",
                          systemImage: "at")
                }
                if !message.body.isEmpty {
                    Button { onTranslate() } label: {
                        Label("翻译", systemImage: "character.bubble")
                    }
                }
            }
            Button {
                UIPasteboard.general.string = message.body
            } label: {
                Label("复制", systemImage: "doc.on.doc")
            }
        }
    }

    @ViewBuilder
    private func bubble(own: Bool) -> some View {
        if own {
            Text(message.body)
                .font(.system(size: 15.5))
                .foregroundStyle(.white)
                .textSelection(.enabled)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(Color.accentColor,
                            in: RoundedRectangle(cornerRadius: 18))
        } else {
            MarkdownView(text: message.body)
                .textSelection(.enabled)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(Color.twSecondaryBackground,
                            in: RoundedRectangle(cornerRadius: 18))
        }
    }

    @ViewBuilder
    private var attachmentCards: some View {
        ForEach(message.attachments) { file in
            RoomAttachmentChip(api: api, roomId: roomId,
                               scopeKey: scopeKey, file: file)
        }
    }

    /// Inline bilingual translation: original stays in the
    /// bubble above; the button toggles the cached译文.
    @ViewBuilder
    private func translationLine(own: Bool) -> some View {
        if !message.body.isEmpty {
            HStack(spacing: 6) {
                if translationBusy {
                    ProgressView().controlSize(.small)
                    Text("翻译中…").font(.caption2)
                        .foregroundStyle(.secondary)
                } else {
                    Button(translation == nil ? "翻译"
                           : translationHidden ? "显示译文" : "隐藏译文") {
                        onTranslate()
                    }
                    .font(.caption2)
                    .accessibilityLabel("翻译成中文")
                }
            }
        }
        if let translation, !translationHidden {
            Text(translation)
                .font(.system(size: 14.5))
                .textSelection(.enabled)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(Color.twTertiaryFill,
                            in: RoundedRectangle(cornerRadius: 14))
                .frame(maxWidth: .infinity,
                       alignment: own ? .trailing : .leading)
        }
    }

    /// Aggregated delivery state under the bubble, blocker
    /// reasons with 打开 Chat / 去授权 / 重新检查, and owner
    /// retry/skip for uncertain/failed members. Only a
    /// started_at receipt counts as接单 (in the label);
    /// submitted alone never does.
    @ViewBuilder
    private var deliveryLine: some View {
        if message.isSystem, message.setup != true {
            EmptyView()
        } else if message.deliveries.isEmpty,
                  message.wake == false,
           !message.isSystem {
            Text("仅记录 · 未唤醒").font(.caption2)
                .foregroundStyle(.tertiary)
        }
        if let label = RoomLogic.deliveryLabel(
            message.deliveries) {
            Text(label).font(.caption2)
                .foregroundStyle(.tertiary)
        }
        if isOwner {
            ForEach(message.deliveries, id: \.memberRef) { delivery in
                blockerLine(delivery)
            }
        }
    }

    @ViewBuilder
    private func blockerLine(_ delivery: RoomDelivery) -> some View {
        if let blocked = RoomLogic.blockedSeq(delivery) {
            // Queued behind an uncertain older delivery:
            // expandable in place, retry/skip the old seq.
            RoomBlockedDeliveryRow(
                api: api, roomId: roomId, scopeKey: scopeKey,
                memberRef: delivery.memberRef,
                memberLabel: memberLabel(delivery.memberRef),
                blockedSeq: blocked,
                onResolve: { action in
                    await onResolveSeq(blocked, message.seq,
                                       delivery.memberRef,
                                       action)
                })
            .id(RoomLogic.blockedRowKey(
                scope: scopeKey,
                memberRef: delivery.memberRef,
                blockedSeq: blocked))
        } else {
            blockerDetail(delivery)
        }
    }

    @ViewBuilder
    private func blockerDetail(_ delivery: RoomDelivery)
        -> some View {
        let kind = RoomLogic.deliveryKind(delivery.state)
        let reason = RoomLogic.deliveryExplanation(delivery.error) ?? ""
        let member = members.first {
            $0.memberRef == delivery.memberRef
        }
        if !reason.isEmpty,
           delivery.state == "pending" || kind == .failed {
            VStack(alignment: .leading, spacing: 2) {
                Text(blockerText(delivery, member: member,
                                 reason: reason))
                    .font(.caption2).foregroundStyle(.orange)
                HStack(spacing: 8) {
                    if member?.kind == "pane" {
                        if message.setup != true,
                           RoomLogic.waitingForNativeConversation(
                               delivery) {
                            Button("分配角色") {
                                onAssignBrief(delivery.memberRef)
                            }
                            .font(.caption2)
                        }
                        Button("打开 Chat") {
                            onOpenMemberChat(delivery.memberRef)
                        }
                        .font(.caption2)
                        if member?.hasReadGrant == false {
                            Button("去授权") {
                                onAuthorize(delivery.memberRef)
                            }
                            .font(.caption2)
                        }
                    }
                    if delivery.state == "pending" {
                        Button("重新检查") {
                            onResolve(delivery.memberRef, "recheck")
                        }
                        .font(.caption2)
                    }
                }
            }
        }
        if kind == .uncertain || kind == .failed {
            HStack(spacing: 6) {
                Text(memberLabel(delivery.memberRef)
                     + (kind == .uncertain
                        ? " 投递不确定" : " 投递失败"))
                    .font(.caption2).foregroundStyle(.orange)
                Button("重试投递") {
                    onResolve(delivery.memberRef, "retry")
                }
                .font(.caption2)
                Button("跳过") {
                    onResolve(delivery.memberRef, "skip")
                }
                .font(.caption2)
            }
        }
    }

    private func blockerText(_ delivery: RoomDelivery,
                             member: RoomMember?,
                             reason: String) -> String {
        let shown = RoomLogic.isKimiFirstConversation(
            member: member, delivery: delivery)
            ? "等待 Kimi 首次对话，可直接分配角色启动。"
            : reason
        var parts = [memberLabel(delivery.memberRef), shown]
        if member?.hasReadGrant == false,
           !(delivery.error ?? "").contains("room read grant") {
            parts.append("需授权读取")
        }
        return parts.joined(separator: " · ")
    }

    private func memberLabel(_ ref: String) -> String {
        members.first { $0.memberRef == ref }?.displayName
            ?? ref
    }

    @ViewBuilder
    private var quoteLine: some View {
        if let quoted {
            Text("\(quoted.displaySender)：\(quoted.body)")
                .font(.caption2).foregroundStyle(.secondary)
                .lineLimit(1)
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Color.twTertiaryFill,
                            in: RoundedRectangle(cornerRadius: 8))
        } else if let replyTo = message.replyTo {
            Text("回复 #\(replyTo)")
                .font(.caption2).foregroundStyle(.secondary)
        }
    }

    @ViewBuilder
    private var timeLine: some View {
        HStack(spacing: 6) {
            if let hop = message.hop, hop > 0 {
                Text("hop \(hop)").font(.caption2)
                    .foregroundStyle(.tertiary)
            }
            timeText
        }
    }

    @ViewBuilder
    private var timeText: some View {
        if let label = RoomLogic.relativeLabel(
            message.createdAt,
            now: Date().timeIntervalSince1970) {
            Text(label).font(.caption2)
                .foregroundStyle(.tertiary)
        }
    }
}

/// Room attachment card: tap opens the shared
/// FilePreviewView fed by the authenticated room file
/// endpoint (never a local host path); long-press shares
/// the ?download=1 bytes. Image thumbs are bounded by a
/// small shared cache keyed by profile/server/room/file.
private struct RoomAttachmentChip: View {
    let api: APIClient
    let roomId: String
    let scopeKey: String
    let file: RoomAttachment

    @State private var thumb: UIImage?
    @State private var sheetItem: SheetItem?
    @State private var error: String?

    private enum SheetItem: Identifiable {
        case preview
        case share(URL)
        var id: String {
            switch self {
            case .preview: return "preview"
            case .share(let url): return "share:" + url.path
            }
        }
    }

    private static let thumbCache: NSCache<NSString, UIImage> = {
        let cache = NSCache<NSString, UIImage>()
        cache.countLimit = 32
        cache.totalCostLimit = 16 * 1024 * 1024
        return cache
    }()

    private var isImage: Bool {
        ["png", "jpg", "jpeg", "gif", "webp", "heic", "heif"]
            .contains((file.name as NSString)
                .pathExtension.lowercased())
    }

    var body: some View {
        Button {
            sheetItem = .preview
        } label: {
            HStack(spacing: 6) {
                if let thumb {
                    Image(uiImage: thumb)
                        .resizable()
                        .scaledToFill()
                        .frame(width: 44, height: 44)
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                } else {
                    Image(systemName: isImage ? "photo" : "doc")
                        .foregroundStyle(.secondary)
                        .frame(width: 44, height: 44)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(file.name).font(.caption).lineLimit(1)
                    Text(sizeText.isEmpty
                         ? "点击预览" : sizeText + " · 点击预览")
                        .font(.caption2).foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(.quaternary,
                        in: RoundedRectangle(cornerRadius: 8))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("附件 \(file.name)，点击预览")
        .contextMenu {
            Button {
                Task { await share() }
            } label: {
                Label("下载 / 分享",
                      systemImage: "square.and.arrow.up")
            }
        }
        .task(id: scopeKey + "|" + file.id) {
            guard isImage, thumb == nil else { return }
            let key = (scopeKey + "|" + file.id) as NSString
            if let cached = Self.thumbCache.object(forKey: key) {
                thumb = cached
                return
            }
            // Bound thumb fetches: huge images preview on tap
            // instead of downloading for a 44pt chip.
            if let size = file.size,
               size > 8 * 1024 * 1024 { return }
            guard let data = try? await api.roomFileData(
                id: roomId, fileId: file.id, expected: file),
                  let image = ImageDecode.downsampled(
                    data, maxPixel: 256)
            else { return }
            Self.thumbCache.setObject(
                image, forKey: key, cost: data.count)
            thumb = image
        }
        .sheet(item: $sheetItem) { item in
            switch item {
            case .preview:
                FilePreviewView(
                    client: api,
                    entry: FileEntry(name: file.name, path: file.name),
                    dataLoader: {
                        try await api.roomFileData(
                            id: roomId, fileId: file.id,
                            expected: file)
                    },
                    downloadLoader: {
                        try await api.downloadRoomFile(
                            id: roomId, attachment: file)
                    })
            case .share(let url):
                RoomShareSheet(url: url)
                    .presentationDetents([.large])
            }
        }
        .alert("无法打开", isPresented: Binding(
            get: { error != nil },
            set: { if !$0 { error = nil } })) {
            Button("好") { error = nil }
        } message: {
            Text(error ?? "")
        }
    }

    private var sizeText: String {
        guard let size = file.size, size > 0 else { return "" }
        return SharedFormat.byteCount.string(fromByteCount: size)
    }

    private func share() async {
        do {
            sheetItem = .share(try await api.downloadRoomFile(
                id: roomId, attachment: file))
        } catch {
            self.error = error.localizedDescription
        }
    }
}

private struct RoomShareSheet: UIViewControllerRepresentable {
    let url: URL
    func makeUIViewController(
        context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [url],
                                 applicationActivities: nil)
    }
    func updateUIViewController(
        _ vc: UIActivityViewController, context: Context) {}
}

/// Preset emoji avatar when set, else initial-letter on a
/// hue from the member index (Web 212 + index*137) or a
/// stable seed — same language as the sidebar bot avatar.
struct RoomAvatar: View {
    let name: String
    let seed: String
    var avatar: String? = nil
    var memberIndex: Int? = nil
    var size: CGFloat = 30

    static func color(seed: String,
                      memberIndex: Int? = nil) -> Color {
        let hue: Int
        if let memberIndex {
            hue = (212 + max(memberIndex, 0) * 137) % 360
        } else {
            hue = seed.unicodeScalars.reduce(0) {
                ($0 * 31 + Int($1.value)) % 360
            }
        }
        return Color(hue: Double(hue) / 360, saturation: 0.45,
                     brightness: 0.72)
    }

    var body: some View {
        Text(RoomLogic.avatarIcon(avatar, fallbackName: name))
            .font(.system(size: size * 0.42, weight: .medium))
            .foregroundStyle(.white)
            .frame(width: size, height: size)
            .background(
                Self.color(seed: seed, memberIndex: memberIndex)
                    .opacity(0.55),
                in: Circle())
    }
}

// MARK: - composer

/// Composer child: owns the FocusState and the focus/cover
/// state machine (same FocusCoverState discipline as pane /
/// structured Chat — sidebar open resigns through the
/// .resignComposer notification, slide-back restores), and
/// is the only view observing the draft model.
private struct RoomComposerView: View {
    @ObservedObject var model: ChatComposerModel
    let sending: Bool
    let members: [RoomMember]
    let isOwner: Bool
    let attachments: [RoomPendingAttachment]
    let translating: Bool
    var onSend: () -> Void
    var onTranslateDraft: () -> Void
    var onAttachFiles: ([URL]) -> Void
    var onAttachImported: ([RoomTempFiles.Imported]) -> Void
    var onImportError: (String) -> Void
    var onRetryAttachment: (RoomPendingAttachment) -> Void
    var onRemoveAttachment: (RoomPendingAttachment) -> Void

    @State private var showPhotoPicker = false
    @State private var showFileImporter = false
    @State private var photoItems: [PhotosPickerItem] = []

    @FocusState private var focused: Bool
    @Environment(\.scenePhase) private var scenePhase
    @State private var focusState = FocusCoverState()
    @State private var restored = false

    private var canSend: Bool {
        let hasText = !model.draft.trimmingCharacters(
            in: .whitespacesAndNewlines).isEmpty
        let blocked = attachments.contains {
            $0.isUploading || $0.error != nil
        }
        return !blocked && !translating
            && (hasText || attachments.contains(where: \.isReady))
    }

    private var canAttach: Bool {
        attachments.count < RoomLogic.maxUploadFiles
    }

    @discardableResult
    private func refocusComposer() -> Bool {
        let decision = focusState.refocusDecision(
            focused: focused,
            app: AppActivity(applicationStateRaw:
                UIApplication.shared.applicationState.rawValue))
        switch decision {
        case .alreadyFocused:
            return true
        case .blockedCovered, .blockedNotActive,
             .blockedRestorePending, .blockedKeyboardHiding:
            return false
        case .focus:
            focused = true
            return true
        }
    }

    /// Explicit-mention wake, stated where the human types:
    /// no @ is a silent note, @ wakes. Server-enforced;
    /// there is no mention-only switch.
    private var statusLabel: String {
        let mentions = RoomLogic.mentions(in: model.draft,
                                          members: members)
        if !mentions.isEmpty {
            let names = mentions.map { ref in
                ref == "all" ? "@all 全体"
                    : "@" + (members.first {
                        $0.memberRef == ref
                    }?.displayName ?? ref)
            }
            return "将唤醒 " + names.joined(separator: "、")
        }
        if attachments.contains(where: { $0.isUploading }) {
            return "附件上传中…"
        }
        if attachments.contains(where: { $0.error != nil }) {
            return "附件上传失败，可重试"
        }
        if !attachments.isEmpty {
            return "聊天室 · \(attachments.count) 个附件 · @成员唤醒"
        }
        return "聊天室 · @成员唤醒，无 @ 为静默记录"
    }

    /// Trailing @token being typed, for candidate chips.
    private var mentionQuery: String? {
        guard let at = model.draft.lastIndex(of: "@")
        else { return nil }
        let tail = model.draft[model.draft.index(after: at)...]
        guard !tail.contains(where: { $0.isWhitespace })
        else { return nil }
        if at > model.draft.startIndex,
           !model.draft[model.draft.index(before: at)]
               .isWhitespace {
            return nil
        }
        return String(tail)
    }

    private var mentionCandidates: [(label: String,
                                     insert: String)] {
        guard let query = mentionQuery else { return [] }
        var rows: [(String, String)] = []
        if isOwner { rows.append(("@all", "@all")) }
        rows += members.filter {
            !["user", "human"].contains(
                ($0.kind ?? "").lowercased())
        }.map { member in
            let token = RoomLogic.uniqueMentionToken(
                member, members: members)
            var label = "@" + member.displayName
            if let provider = member.provider, !provider.isEmpty {
                let harness = RoomLogic.harnessName(provider: provider)
                if !label.lowercased()
                    .contains(harness.lowercased()) {
                    label += " · " + harness
                }
            }
            return (label, "@" + token)
        }
        return rows.filter {
            query.isEmpty
                || $0.0.lowercased().contains(query.lowercased())
        }.prefix(8).map { (label: $0.0, insert: $0.1) }
    }

    var body: some View {
        PerfProbe.body("room-composer")
        return VStack(spacing: 0) {
            if !attachments.isEmpty {
                attachmentStrip
            }
            if !mentionCandidates.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(Array(mentionCandidates
                                        .enumerated()),
                                id: \.offset) { _, row in
                            Button(row.label) {
                                insertMention(row.insert)
                            }
                            .font(.caption)
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 4)
                }
            }
            composerShell
        }
        .photosPicker(isPresented: $showPhotoPicker,
                      selection: $photoItems,
                      maxSelectionCount: max(
                        1, RoomLogic.maxUploadFiles
                            - attachments.count),
                      matching: .any(of: [.images, .videos]))
        .onChange(of: photoItems) { _, items in
            guard !items.isEmpty else { return }
            photoItems = []
            Task {
                // File-based, sequential: each pick lands on
                // disk and is size-gated from metadata inside
                // RoomPickedFile's importing closure — photo/
                // video bytes are never loaded as Data, and
                // an oversized video is rejected before any
                // copy. Failures surface instead of vanishing.
                var imported: [RoomTempFiles.Imported] = []
                var firstError: String?
                for item in items {
                    if Task.isCancelled { break }
                    do {
                        guard let picked = try await item
                            .loadTransferable(
                                type: RoomPickedFile.self)
                        else { continue }
                        var file = picked.imported
                        let ext = (file.name as NSString)
                            .pathExtension
                        let stamp = Int(
                            Date().timeIntervalSince1970)
                        file.name = "photo-\(stamp)"
                            + (ext.isEmpty ? ".jpg" : ".\(ext)")
                        imported.append(file)
                    } catch {
                        if firstError == nil {
                            firstError =
                                error.localizedDescription
                        }
                    }
                }
                if let firstError {
                    onImportError("添加附件失败：" + firstError)
                }
                if !imported.isEmpty {
                    onAttachImported(imported)
                }
            }
        }
        .fileImporter(isPresented: $showFileImporter,
                      allowedContentTypes: [.item],
                      allowsMultipleSelection: true) { result in
            if case .success(let urls) = result {
                onAttachFiles(urls)
            }
        }
    }

    private var attachmentStrip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach(attachments) { item in
                    HStack(spacing: 6) {
                        Image(systemName: item.isImage
                              ? "photo" : "doc")
                            .foregroundStyle(.secondary)
                        VStack(alignment: .leading, spacing: 0) {
                            Text(item.name).font(.caption)
                                .lineLimit(1)
                            Text(attachmentStatus(item))
                                .font(.caption2)
                                .foregroundStyle(
                                    item.error == nil
                                        ? Color.secondary : Color.red)
                                .lineLimit(1)
                        }
                        if item.isUploading {
                            ProgressView(value: item.progress)
                                .frame(width: 36)
                        }
                        if item.error != nil {
                            Button("重试") {
                                onRetryAttachment(item)
                            }
                            .font(.caption2)
                        }
                        Button {
                            onRemoveAttachment(item)
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.tertiary)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("移除附件 \(item.name)")
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .background(.quaternary,
                                in: RoundedRectangle(cornerRadius: 8))
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 4)
        }
    }

    private func attachmentStatus(
        _ item: RoomPendingAttachment) -> String {
        if let error = item.error { return error }
        if item.isReady {
            return SharedFormat.byteCount
                .string(fromByteCount: item.size)
        }
        return "上传中 \(Int(item.progress * 100))%"
    }

    private func insertMention(_ insert: String) {
        if let at = model.draft.lastIndex(of: "@") {
            model.draft = String(model.draft[..<at])
                + insert + " "
        }
        refocusComposer()
    }

    private var composerShell: some View {
        ComposerShell(
            status: ComposerStatus(label: statusLabel),
            onTap: { refocusComposer() }) {
            HStack(alignment: .bottom, spacing: 4) {
                Menu {
                    Button {
                        showPhotoPicker = true
                    } label: {
                        Label("照片 / 视频", systemImage: "photo")
                    }
                    Button {
                        showFileImporter = true
                    } label: {
                        Label("文件", systemImage: "doc")
                    }
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 15, weight: .semibold))
                        .frame(width: 32, height: 32)
                }
                .disabled(!canAttach || sending)
                .accessibilityLabel("添加附件")
                TextField("@成员唤醒，无 @ 为静默记录", text: $model.draft,
                          axis: .vertical)
                    .lineLimit(1...5)
                    .textFieldStyle(.plain)
                    .font(.system(size: 15.5))
                    .padding(.vertical, 6)
                    .padding(.leading, 8)
                    .focused($focused)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                    .onKeyPress(keys: [.return], phases: .down) {
                        press in
                        if press.modifiers.contains(.command) {
                            onSend()
                            return .handled
                        }
                        return .ignored
                    }
                Button {
                    onTranslateDraft()
                } label: {
                    if translating {
                        ProgressView().controlSize(.small)
                            .frame(width: 32, height: 32)
                    } else {
                        Text("译")
                            .font(.system(size: 14, weight: .semibold))
                            .frame(width: 32, height: 32)
                    }
                }
                .disabled(translating || sending
                          || model.draft.trimmingCharacters(
                            in: .whitespacesAndNewlines).isEmpty)
                .accessibilityLabel("翻译成英文后编辑")
                Button {
                    onSend()
                    refocusComposer()
                } label: {
                    if sending {
                        ProgressView().controlSize(.small)
                            .frame(width: 32, height: 32)
                    } else {
                        Image(systemName: "arrow.up")
                            .font(.system(size: 15, weight: .bold))
                            .foregroundStyle(.white)
                            .frame(width: 32, height: 32)
                            .background(
                                canSend ? Color.accentColor
                                    : Color.secondary.opacity(0.35),
                                in: Circle())
                    }
                }
                .disabled(sending || !canSend)
                .accessibilityLabel("发送")
            }
        }
        .onAppear {
            if !restored {
                restored = true
                DispatchQueue.main.asyncAfter(
                    deadline: .now() + 0.35) {
                    refocusComposer()
                }
            }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: .resignComposer)) { note in
            if let surface = note.userInfo?["surface"] as? String {
                focusState.coverResign(surface: surface,
                                       focused: focused)
            } else {
                focusState.coverResign(focused: focused)
            }
            if focused { focused = false }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: .refocusComposer)) { note in
            let decision = (note.userInfo?["surface"] as? String)
                .map { focusState.coverRestore(surface: $0) }
                ?? focusState.coverRestore()
            if decision == .restoreNow, refocusComposer() {
                focusState.consumeCoverResume()
            }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: UIResponder.keyboardWillHideNotification)) { _ in
            focusState.keyboardHiding = true
        }
        .onReceive(NotificationCenter.default.publisher(
            for: UIResponder.keyboardDidHideNotification)) { _ in
            focusState.keyboardHiding = false
            if focusState.resumeOnForeground,
               focusState.coverDepth == 0,
               UIApplication.shared.applicationState == .active {
                refocusComposer()
                if focused { focusState.resumeOnForeground = false }
            }
        }
        .onChange(of: scenePhase) { oldPhase, phase in
            if oldPhase == .active, phase == .inactive {
                _ = focusState.cancelPendingRestore()
                if !focusState.resumeOnForeground {
                    focusState.resumeOnForeground = focused
                }
            } else if phase == .background {
                _ = focusState.cancelPendingRestore()
                if focused { focused = false }
            } else if phase == .active,
                      focusState.resumeOnForeground,
                      !focusState.restoreScheduled {
                guard let generation =
                    focusState.scheduleRestore() else { return }
                DispatchQueue.main.async {
                    if focusState.restoreFireDecision(
                        generation: generation,
                        app: AppActivity(applicationStateRaw:
                            UIApplication.shared
                                .applicationState.rawValue))
                        == .focus {
                        focused = true
                    }
                }
            } else if phase == .active, focusState.resumeAfterCover,
                      focusState.coverDepth == 0 {
                if refocusComposer() {
                    focusState.consumeCoverResume()
                }
            }
        }
        .onChange(of: model.focusTick) {
            DispatchQueue.main.asyncAfter(
                deadline: .now() + 0.35) {
                refocusComposer()
            }
        }
    }
}


/// One queued delivery blocked behind an older uncertain
/// seq (0.233, Web blockedDelivery): collapsed summary,
/// expand to preview the old message (single bounded seq
/// read, only on expand), then retry/skip that old row in
/// place. State is retained while the row identity lasts;
/// a stale fetch (scope/seq moved on) never lands.
private struct RoomBlockedDeliveryRow: View {
    let api: APIClient
    let roomId: String
    let scopeKey: String
    let memberRef: String
    let memberLabel: String
    let blockedSeq: Int
    var onResolve: (String) async -> Bool

    @State private var row = RoomLogic.BlockedRowState()
    @State private var generation = 0

    private var rowKey: String {
        RoomLogic.blockedRowKey(scope: scopeKey,
                                memberRef: memberRef,
                                blockedSeq: blockedSeq)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Button {
                if row.toggleExpanded() { loadPreview() }
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: row.expanded
                          ? "chevron.down" : "chevron.right")
                        .font(.caption2)
                    Text(memberLabel + " · 等待核对第 "
                         + "\(blockedSeq) 条投递")
                        .font(.caption2)
                }
                .foregroundStyle(.orange)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(
                memberLabel + "等待核对第\(blockedSeq)条投递")
            if row.expanded {
                if row.loading {
                    Text("正在读取…").font(.caption2)
                        .foregroundStyle(.secondary)
                } else if let preview = row.preview {
                    Text(preview).font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(3)
                    Text("未收到才重试。已收到或不再需要时可跳过。")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        Button("重试此条") { resolve("retry") }
                            .font(.caption2)
                            .disabled(row.busy)
                        Button("跳过此条") { resolve("skip") }
                            .font(.caption2)
                            .disabled(row.busy)
                    }
                }
                if let note = row.note {
                    Text(note).font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
        }
        .onAppear { row.retarget(key: rowKey) }
        .onChange(of: rowKey) { _, key in
            // Blocker moved N→M under the same member:
            // drop the old preview/busy, reject late work.
            generation += 1
            row.retarget(key: key)
        }
        .onDisappear {
            generation += 1
            row.disappear()
        }
    }

    private func loadPreview() {
        row.retarget(key: rowKey)
        guard row.beginLoad() else { return }
        generation += 1
        let gen = generation
        let key = rowKey
        let seq = blockedSeq
        let ref = memberRef
        Task {
            do {
                let page = try await api.roomMessagesBySeqs(
                    id: roomId, seqs: [seq])
                guard gen == generation, key == rowKey
                else { return }
                let old = page.messages.first { $0.seq == seq }
                guard RoomLogic.blockedStillUncertain(
                    old, memberRef: ref), let old else {
                    _ = row.finishLoad(key: key, preview: nil)
                    return
                }
                let time = RoomLogic.relativeLabel(
                    old.createdAt,
                    now: Date().timeIntervalSince1970)
                _ = row.finishLoad(
                    key: key,
                    preview: [time,
                              RoomLogic.blockedPreview(old.body)]
                        .compactMap { $0 }
                        .joined(separator: " · "))
            } catch {
                guard gen == generation, key == rowKey
                else { return }
                _ = row.failLoad(key: key)
            }
        }
    }

    private func resolve(_ action: String) {
        row.retarget(key: rowKey)
        guard row.beginResolve() else { return }
        let key = rowKey
        Task {
            // Success is claimed only after the server
            // acknowledgement; failure recovers the
            // buttons with the preview kept.
            let ok = await onResolve(action)
            _ = row.finishResolve(key: key, action: action,
                                  success: ok)
        }
    }
}


/// Role-brief editor shared by join/create/member flows
/// (0.235): preset picker + editable prompt (800 cap).
/// The join/create sheets embed the fields; the member
/// sheet below wraps them with the brief request.
struct RoomBriefFields: View {
    @Binding var autoBrief: Bool
    @Binding var preset: String
    @Binding var prompt: String
    var showToggle = true

    var body: some View {
        if showToggle {
            Toggle("加入时发送提示词和名册", isOn: $autoBrief)
        }
        if autoBrief || !showToggle {
            Picker("角色模板", selection: $preset) {
                ForEach(RoomLogic.briefPresets,
                        id: \.name) { item in
                    Text(item.name).tag(item.name)
                }
            }
            .onChange(of: preset) { _, name in
                if let item = RoomLogic.briefPresets.first(
                    where: { $0.name == name }) {
                    prompt = item.prompt
                }
            }
            TextEditor(text: $prompt)
                .frame(minHeight: 72)
                .accessibilityLabel("角色提示词")
                .onChange(of: prompt) { _, value in
                    if value.count > 800 {
                        prompt = String(value.prefix(800))
                    }
                }
            Text("首次加入自动授权读取和发言，观察员只读。保留已有授权。")
                .font(.caption).foregroundStyle(.secondary)
        }
    }
}

/// Assign a role to an existing joined member: brief +
/// current roster, basic access installed when missing
/// (Web editBrief). One client_msg_id per prompt intent.
struct RoomBriefSheet: View {
    let api: APIClient
    let room: Room
    let member: RoomMember
    var onDone: () -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var preset = RoomLogic.briefPresets[0].name
    @State private var prompt: String
    @State private var busy = false
    @State private var error: String?
    @State private var intentPrompt = ""
    @State private var intentId = ""

    init(api: APIClient, room: Room, member: RoomMember,
         onDone: @escaping () -> Void) {
        self.api = api
        self.room = room
        self.member = member
        self.onDone = onDone
        _prompt = State(initialValue:
            RoomLogic.defaultBriefPrompt(role: member.role))
        _preset = State(initialValue:
            member.role?.lowercased() == "coordinator"
            ? RoomLogic.briefPresets[1].name
            : RoomLogic.briefPresets[0].name)
    }

    private var scopeKey: String {
        RoomLogic.roomScope(profileId: api.config.profileId,
                            baseURL: api.config.baseURL,
                            roomId: room.id)
            + "|" + member.memberRef
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("分配角色给 \(member.displayName)") {
                    RoomBriefFields(
                        autoBrief: .constant(true),
                        preset: $preset, prompt: $prompt,
                        showToggle: false)
                    Text("附带当前名册。首次授权读取和发言，观察员只读。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                if let error {
                    Section {
                        Text(error).foregroundStyle(.red)
                    }
                }
            }
            .navigationTitle("分配角色")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                        .disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "分配中…" : "发送角色和名册") {
                        submit()
                    }
                    .disabled(busy || prompt.trimmingCharacters(
                        in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
    }

    private func submit() {
        let text = prompt.trimmingCharacters(
            in: .whitespacesAndNewlines)
        guard !text.isEmpty, !busy else { return }
        if intentPrompt != text {
            intentPrompt = text
            intentId = "ios-" + UUID().uuidString
        }
        let id = intentId
        let scope = scopeKey
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                _ = try await api.assignRoomBrief(
                    id: room.id,
                    memberRef: member.memberRef,
                    prompt: text, clientMsgId: id,
                    authorize: true)
                guard scope == scopeKey else { return }
                onDone()
                dismiss()
            } catch {
                guard scope == scopeKey else { return }
                self.error = error.localizedDescription
            }
        }
    }
}

// MARK: - members

/// Roster management: who is in the room (and perceives the
/// others), manual add of an existing live pane (Bot chats
/// included), create a new harness straight into the room,
/// removal, avatars, and managed member access (Web
/// 0.231.4): one-tap 授权 installs server-side, 权限 adjusts
/// ops, manual grants show 替换授权 and are replaced only
/// after explicit confirmation with the exact active grant
/// ids. No token ever reaches this UI, storage, or logs;
/// legacy hosts get no manual-grant fallback. Roster state
/// is local to the sheet; every mutation re-reads the detail
/// and hands the fresh roster back to the chat surface.
/// Delayed completions are scoped by profile/server/room/
/// member and dropped when stale.
struct RoomMembersView: View {
    let api: APIClient
    let room: Room
    var focusRef: String? = nil
    /// Open straight into this member's brief editor
    /// (Kimi first-conversation 分配角色 entry).
    var briefRef: String? = nil
    var onOpenMemberChat: ((String) -> Void)? = nil
    var onRosterChange: ([RoomMember]) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var members: [RoomMember]
    @State private var error: String?
    @State private var notice: String?
    @State private var busyRefs: Set<String> = []
    @State private var showAdd = false
    @State private var showCreateHarness = false
    /// setup_error from a just-created harness, preserved
    /// here after the create sheet dismisses (even when
    /// the roster reload failed) with a brief retry.
    @State private var briefRetry: RoomLogic.BriefRetryState?
    @State private var removing: RoomMember?
    @State private var grants: [RoomGrant] = []
    @State private var grantsError: String?
    @State private var accessReady = false
    @State private var accessBusyRef: String?
    @State private var accessGeneration = 0
    @State private var reloadRevision = 0
    /// Member whose access ops are being chosen in the
    /// advanced sheet, with the exact active grant ids the
    /// replace must name.
    @State private var accessTarget: RoomMember?
    @State private var accessOps: Set<String> = []
    @State private var replacingIds: [String] = []
    @State private var revokingId: String?
    @State private var roleBusyRef: String?
    @State private var avatarTarget: RoomMember?
    @State private var briefTarget: RoomMember?
    @State private var briefOpened = false

    init(api: APIClient, room: Room, members: [RoomMember],
         focusRef: String? = nil, briefRef: String? = nil,
         onOpenMemberChat: ((String) -> Void)? = nil,
         onRosterChange: @escaping ([RoomMember]) -> Void) {
        self.api = api
        self.room = room
        self.focusRef = focusRef
        self.briefRef = briefRef
        self.onOpenMemberChat = onOpenMemberChat
        self.onRosterChange = onRosterChange
        _members = State(initialValue: RoomLogic.roster(members))
    }

    private var scopeKey: String {
        RoomLogic.roomScope(profileId: api.config.profileId,
                            baseURL: api.config.baseURL,
                            roomId: room.id)
    }

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
                List {
                    Section {
                        Button {
                            showAdd = true
                        } label: {
                            Label("添加成员（窗格 / Bot）",
                                  systemImage: "person.badge.plus")
                        }
                        Button {
                            showCreateHarness = true
                        } label: {
                            Label("新建角色",
                                  systemImage: "plus.circle")
                        }
                    }
                    Section("成员（\(members.count)）") {
                        if members.isEmpty {
                            Text("暂无成员").foregroundStyle(.secondary)
                        }
                        ForEach(members) { member in
                            memberRow(member)
                                .id(member.memberRef)
                                .listRowBackground(
                                    member.memberRef == focusRef
                                        ? Color.accentColor.opacity(0.12)
                                        : nil)
                        }
                    }
                    if room.caps.canIssueGrants {
                        Section {
                            if let grantsError {
                                Text("授权状态读取失败：\(grantsError)")
                                    .foregroundStyle(.red)
                            } else if !accessReady {
                                Text("正在读取授权状态…")
                                    .foregroundStyle(.secondary)
                            }
                        } header: {
                            Text("成员授权")
                        } footer: {
                            Text("点「授权」即可，服务端自动安装读取权限，无需复制凭证。旧手动授权点「替换授权」并确认后，旧凭证失效。")
                        }
                    }
                    if let notice {
                        Section {
                            Text(notice).foregroundStyle(.secondary)
                        }
                    }
                    if let error {
                        Section { Text(error).foregroundStyle(.red) }
                    }
                    if let retry = briefRetry {
                        Section("角色未发送") {
                            Text(retry.memberName
                                 + " 已加入聊天室，但角色提示词发送失败："
                                 + retry.error)
                                .font(.callout)
                                .foregroundStyle(.orange)
                            Button(retry.busy ? "重试中…"
                                   : "重试发送角色") {
                                retryBrief()
                            }
                            .disabled(retry.busy)
                            Button("忽略", role: .cancel) {
                                briefRetry = nil
                            }
                            .disabled(retry.busy)
                        }
                    }
                }
                .onAppear {
                    if let focusRef {
                        DispatchQueue.main.async {
                            withAnimation {
                                proxy.scrollTo(focusRef, anchor: .center)
                            }
                        }
                    }
                }
            }
            .navigationTitle("成员管理")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("关闭") { dismiss() }
                }
            }
            .sheet(isPresented: $showAdd) {
                RoomAddMemberView(api: api, room: room,
                                  members: members) { fresh in
                    adopt(fresh)
                }
                .presentationDetents([.large])
            }
            .sheet(isPresented: $showCreateHarness) {
                RoomCreateHarnessView(
                    api: api, room: room,
                    onSetupError: { state in
                        briefRetry = state
                    }) { fresh in
                    adopt(fresh)
                }
                .presentationDetents([.large])
            }
            .confirmationDialog(
                "将 \(removing?.displayName ?? "该成员") 移出聊天室？",
                isPresented: Binding(
                    get: { removing != nil },
                    set: { if !$0 { removing = nil } }),
                titleVisibility: .visible) {
                Button("移出", role: .destructive) {
                    if let removing { remove(removing) }
                }
                Button("取消", role: .cancel) { removing = nil }
            }
            .sheet(item: $accessTarget) { member in
                accessSheet(member)
                    .presentationDetents([.medium, .large])
            }
            .sheet(item: $briefTarget) { member in
                RoomBriefSheet(api: api, room: room,
                               member: member) {
                    notice = member.displayName
                        + " · 角色已排队，可在消息中查看投递状态"
                    error = nil
                    Task {
                        await reload()
                        await loadGrants()
                    }
                }
                .presentationDetents([.medium, .large])
            }
            .sheet(item: $avatarTarget) { member in
                AvatarPickerView(
                    title: member.displayName,
                    current: member.avatar) { picked in
                    try await saveAvatar(member, avatar: picked)
                }
            }
            .task {
                await reload()
                await loadGrants()
                if !briefOpened, let briefRef,
                   let target = members.first(where: {
                       $0.memberRef == briefRef
                   }), !isHuman(target),
                   target.state == "joined" {
                    briefOpened = true
                    briefTarget = target
                }
            }
        }
    }

    private var isOwner: Bool {
        RoomLogic.humanIsOwner(room: room, members: members)
    }

    // MARK: - managed access

    private func activeGrants(
        _ member: RoomMember) -> [RoomGrant] {
        RoomLogic.activeGrants(grants, memberRef: member.memberRef)
    }

    private func loadGrants() async {
        guard room.caps.canIssueGrants else {
            accessReady = false
            return
        }
        accessGeneration += 1
        let generation = accessGeneration
        let scope = scopeKey
        do {
            let fresh = try await api.roomGrants(
                id: room.id, activeOnly: true)
            guard generation == accessGeneration,
                  scope == scopeKey else { return }
            if fresh != grants { grants = fresh }
            grantsError = nil
            accessReady = true
        } catch {
            guard generation == accessGeneration,
                  scope == scopeKey else { return }
            accessReady = false
            grantsError = error.localizedDescription
        }
    }

    /// One-tap: no active grant -> basic ops, replace [].
    /// Any active grant -> advanced sheet (managed shows
    /// 已授权, manual shows 替换授权; both confirm there).
    private func grantAccess(_ member: RoomMember) {
        guard accessReady, accessBusyRef == nil else { return }
        if !activeGrants(member).isEmpty {
            selectAccessTarget(member)
            return
        }
        updateAccess(member, ops: RoomLogic.basicOps(for: member),
                     replace: [])
    }

    private func selectAccessTarget(_ member: RoomMember) {
        guard accessReady, accessBusyRef == nil else { return }
        let active = activeGrants(member)
        replacingIds = active.map(\.id)
        accessOps = Set(RoomLogic.defaultGrantOps(
            active: active, member: member))
        accessTarget = member
    }

    private func accessSheet(_ member: RoomMember) -> some View {
        let labels = [
            "read": "读取", "send": "发言", "join": "加入",
            "leave": "退出", "invite": "邀请", "remove": "移出",
            "resolve": "处理投递", "create_room": "创建聊天室",
            "create_harness": "新建会话",
        ]
        let active = activeGrants(member)
        let choices = RoomLogic.grantOpsChoices(
            capsOps: room.caps.grantOps, member: member)
        let locked = RoomLogic.lockedGrantOps(for: member)
        return NavigationStack {
            List {
                Section {
                    ForEach(choices, id: \.self) { op in
                        Toggle(isOn: Binding(
                            get: { locked.contains(op)
                                || accessOps.contains(op) },
                            set: { on in
                                if on { accessOps.insert(op) }
                                else { accessOps.remove(op) }
                            })) {
                            Text(labels[op] ?? op)
                        }
                        .disabled(locked.contains(op))
                    }
                } header: {
                    Text("\(member.displayName) · 本房间权限")
                } footer: {
                    Text(active.isEmpty
                         ? "保存后服务端自动安装，无需复制凭证。"
                         : "应用并替换后，旧凭证失效；安装失败会保留原授权。")
                }
                if !active.isEmpty {
                    Section("当前授权") {
                        ForEach(active) { grant in
                            HStack {
                                Text(grant.managed
                                     ? "自动管理"
                                     : "手动授权 · 替换后旧凭证失效")
                                    .font(.callout)
                                Spacer()
                                if revokingId == grant.id {
                                    ProgressView().controlSize(.small)
                                } else if room.caps.canRevokeGrants {
                                    Button("撤销", role: .destructive) {
                                        revoke(grant, member: member)
                                    }
                                    .font(.caption)
                                    .disabled(accessBusyRef != nil)
                                }
                            }
                        }
                    }
                }
            }
            .navigationTitle("权限设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { accessTarget = nil }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(active.isEmpty ? "保存授权" : "应用并替换") {
                        let ops = choices.filter {
                            locked.contains($0)
                                || accessOps.contains($0)
                        }
                        let replace = replacingIds
                        accessTarget = nil
                        updateAccess(member, ops: ops,
                                     replace: replace)
                    }
                    .disabled(accessBusyRef != nil)
                }
            }
        }
    }

    private func updateAccess(_ member: RoomMember,
                              ops: [String],
                              replace: [String]) {
        guard accessReady, accessBusyRef == nil else { return }
        accessBusyRef = member.memberRef
        error = nil
        notice = nil
        let scope = scopeKey
        Task {
            defer { accessBusyRef = nil }
            do {
                _ = try await api.updateRoomAccess(
                    id: room.id, memberRef: member.memberRef,
                    ops: ops, replace: replace)
                guard scope == scopeKey else { return }
                notice = member.displayName + " · 已授权"
            } catch {
                guard scope == scopeKey else { return }
                // 409 (grant set moved) and install failures
                // keep the old access server-side; refresh so
                // the next confirm names the exact current ids.
                self.error = "授权失败：" + error.localizedDescription
            }
            guard scope == scopeKey else { return }
            await loadGrants()
            await reload()
        }
    }

    private func revoke(_ grant: RoomGrant,
                        member: RoomMember) {
        guard accessBusyRef == nil else { return }
        revokingId = grant.id
        accessBusyRef = member.memberRef
        let scope = scopeKey
        Task {
            defer {
                revokingId = nil
                accessBusyRef = nil
            }
            do {
                try await api.revokeRoomGrant(
                    id: room.id, grantId: grant.id)
                guard scope == scopeKey else { return }
                notice = member.displayName + " · 已撤销"
                error = nil
            } catch {
                guard scope == scopeKey else { return }
                self.error = "撤销失败：" + error.localizedDescription
            }
            guard scope == scopeKey else { return }
            await loadGrants()
            await reload()
        }
    }

    private func saveAvatar(_ member: RoomMember,
                            avatar: String) async throws {
        let scope = scopeKey
        try await api.setRoomAvatar(
            id: room.id, memberRef: member.memberRef,
            avatar: avatar)
        guard scope == scopeKey else { return }
        await reload()
    }

    // MARK: - member rows

    private func memberRow(_ member: RoomMember) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                Button {
                    avatarTarget = member
                } label: {
                    RoomAvatar(name: member.displayName,
                               seed: member.memberRef,
                               avatar: member.avatar,
                               memberIndex: members.firstIndex {
                                   $0.memberRef == member.memberRef
                               },
                               size: 34)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(
                    "更换头像 \(member.displayName)")
                VStack(alignment: .leading, spacing: 1) {
                    Text(member.displayName)
                        .font(.system(size: 15, weight: .medium))
                        .lineLimit(1)
                    Text(memberMeta(member))
                        .font(.caption).foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer()
                Circle()
                    .fill(member.isOnline
                          ? Color.green.opacity(0.7)
                          : Color.gray.opacity(0.45))
                    .frame(width: 7, height: 7)
                    .accessibilityLabel(
                        member.isOnline ? "在线" : "离线")
                if room.caps.canSetRoles && !isHuman(member)
                    && member.role != "owner" {
                    if roleBusyRef == member.memberRef {
                        ProgressView().controlSize(.small)
                    } else {
                        Menu(RoomLogic.roleLabel(member.role)) {
                            ForEach(room.caps.roles, id: \.self) {
                                role in
                                Button(RoomLogic.roleLabel(role)) {
                                    setRole(member, role: role)
                                }
                            }
                        }
                        .font(.caption)
                        .accessibilityLabel(
                            "设置 \(member.displayName) 的角色")
                    }
                }
            }
            if !isHuman(member) {
                HStack(spacing: 8) {
                    if member.kind == "pane",
                       onOpenMemberChat != nil {
                        Button("打开 Chat") {
                            onOpenMemberChat?(member.memberRef)
                        }
                        .font(.caption)
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    }
                    if isOwner, member.state == "joined" {
                        Button("分配角色") {
                            briefTarget = member
                        }
                        .font(.caption)
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .accessibilityLabel(
                            "分配角色 \(member.displayName)")
                    }
                    if room.caps.canIssueGrants {
                        accessButtons(member)
                    }
                    Spacer()
                    if busyRefs.contains(member.memberRef) {
                        ProgressView().controlSize(.small)
                    } else if member.role != "owner" {
                        Button(role: .destructive) {
                            removing = member
                        } label: {
                            Image(systemName: "minus.circle")
                                .foregroundStyle(.red)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(
                            "移出 \(member.displayName)")
                    }
                }
            }
        }
        .padding(.vertical, 2)
    }

    @ViewBuilder
    private func accessButtons(_ member: RoomMember) -> some View {
        let active = activeGrants(member)
        let managed = active.contains(where: \.managed)
        if accessBusyRef == member.memberRef {
            HStack(spacing: 4) {
                ProgressView().controlSize(.small)
                Text("处理中…").font(.caption)
            }
        } else {
            Button(RoomLogic.accessLabel(grants: grants, memberRef: member.memberRef)) {
                grantAccess(member)
            }
            .font(.caption)
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(!accessReady || accessBusyRef != nil)
            .accessibilityLabel(
                RoomLogic.accessLabel(grants: grants, memberRef: member.memberRef)
                    + " " + member.displayName)
            if !managed {
                Button("权限") {
                    selectAccessTarget(member)
                }
                .font(.caption)
                .buttonStyle(.bordered)
                .controlSize(.small)
                .disabled(!accessReady || accessBusyRef != nil)
                .accessibilityLabel(
                    "权限设置 \(member.displayName)")
            }
        }
    }

    private func isHuman(_ member: RoomMember) -> Bool {
        ["user", "human"].contains(
            (member.kind ?? "").lowercased())
            || member.memberRef == "human:owner"
    }

    private func setRole(_ member: RoomMember, role: String) {
        roleBusyRef = member.memberRef
        let scope = scopeKey
        Task {
            defer { roleBusyRef = nil }
            do {
                try await api.setRoomMemberRole(
                    id: room.id, target: member.memberRef,
                    role: role)
                guard scope == scopeKey else { return }
                error = nil
                await reload()
            } catch {
                guard scope == scopeKey else { return }
                self.error = "设置角色失败："
                    + error.localizedDescription
            }
        }
    }

    private func memberMeta(_ member: RoomMember) -> String {
        var parts: [String] = []
        if let provider = member.provider, !provider.isEmpty {
            parts.append(RoomLogic.harnessName(provider: provider))
        }
        if isHuman(member) {
            parts.append("房主")
        } else if let role = member.role, !role.isEmpty {
            parts.append(RoomLogic.roleLabel(role))
        }
        if !isHuman(member) {
            parts.append(member.memberRef)
        }
        if member.dedicatedChat == true {
            parts.append("房间专属")
        } else if member.botId != nil {
            parts.append("旧会话")
        }
        if member.hasReadGrant == false {
            parts.append("未授权读取")
        }
        return parts.joined(separator: " · ")
    }

    /// Retry the preserved role brief for the existing
    /// member via /members/brief — never a second create.
    private func retryBrief() {
        guard var state = briefRetry, state.beginRetry()
        else { return }
        briefRetry = state
        let scope = scopeKey
        Task {
            do {
                _ = try await api.assignRoomBrief(
                    id: room.id, memberRef: state.memberRef,
                    prompt: state.prompt,
                    clientMsgId: state.clientMsgId)
                guard scope == scopeKey,
                      briefRetry?.clientMsgId
                        == state.clientMsgId else { return }
                if state.finishRetry(success: true,
                                     error: nil) {
                    briefRetry = nil
                    notice = state.memberName
                        + " · 角色已排队，可在消息中查看投递状态"
                    error = nil
                }
            } catch {
                guard scope == scopeKey,
                      briefRetry?.clientMsgId
                        == state.clientMsgId else { return }
                _ = state.finishRetry(
                    success: false,
                    error: error.localizedDescription)
                briefRetry = state
            }
        }
    }

    private func adopt(_ fresh: [RoomMember]) {
        let roster = RoomLogic.roster(fresh)
        if roster != members { members = roster }
        onRosterChange(roster)
    }

    private func reload() async {
        let scope = scopeKey
        reloadRevision += 1
        let revision = reloadRevision
        guard let detail = try? await api.roomDetail(id: room.id),
              scope == scopeKey,
              revision == reloadRevision else { return }
        adopt(detail.members)
    }

    private func remove(_ member: RoomMember) {
        removing = nil
        busyRefs.insert(member.memberRef)
        let scope = scopeKey
        Task {
            defer { busyRefs.remove(member.memberRef) }
            do {
                // Removal echoes the server's member_ref
                // verbatim — never a locally built target.
                try await api.removeRoomMember(
                    id: room.id, target: member.memberRef)
                guard scope == scopeKey else { return }
                error = nil
                await reload()
                await loadGrants()
            } catch {
                guard scope == scopeKey else { return }
                self.error = error.localizedDescription
            }
        }
    }
}

/// Manual add: search-filtered picker over live harness
/// panes; a Bot's many panes merge into one profile row
/// and joining allocates the room-dedicated Chat (0.236,
/// never the private chat). Join-time role brief + YOLO
/// default ride along (0.235/0.237); a federation child
/// outside the room limits needs one explicit approval.
/// Candidates load only when the sheet opens.
struct RoomAddMemberView: View {
    let api: APIClient
    let room: Room
    let members: [RoomMember]
    var onRosterChange: ([RoomMember]) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var search = ""
    @State private var hosts: [Host] = []
    @State private var loaded = false
    @State private var error: String?
    @State private var notice: String?
    @State private var adding: String?
    @State private var added: Set<String> = []
    @State private var autoBrief = true
    @State private var preset = RoomLogic.briefPresets[0].name
    @State private var prompt = RoomLogic.briefPresets[0].prompt
    @State private var fullAccess = true
    @State private var childConfirm: RoomLogic.Candidate?
    @State private var generation = 0

    /// Render cap; search narrows past it (Web slice 40).
    private let rowCap = 40

    private var scopeKey: String {
        RoomLogic.roomScope(profileId: api.config.profileId,
                            baseURL: api.config.baseURL,
                            roomId: room.id)
    }

    var body: some View {
        NavigationStack {
            List {
                Section("加入时分配角色") {
                    RoomBriefFields(autoBrief: $autoBrief,
                                    preset: $preset,
                                    prompt: $prompt)
                    Toggle("新会话默认完整授权（YOLO）",
                           isOn: $fullAccess)
                    Text("工具可直接执行命令。仅影响新建的会话，已有对话权限不变。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                if let notice {
                    Section {
                        Text(notice).foregroundStyle(.secondary)
                    }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
                if !loaded {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("加载候选成员…")
                            .foregroundStyle(.secondary)
                    }
                }
                let rows = filteredCandidates
                if !rows.isEmpty {
                    Section {
                        ForEach(Array(rows.prefix(rowCap))) {
                            row in
                            candidateRow(row)
                        }
                        if rows.count > rowCap {
                            Text("还有 \(rows.count - rowCap) 个，搜索缩小范围")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    } header: {
                        Text("添加成员")
                    } footer: {
                        Text("Bot 使用本房间专属 Chat，共用配置和记忆。普通窗格沿用当前对话。")
                    }
                }
                if loaded && rows.isEmpty {
                    Text(search.isEmpty ? "暂无可添加的成员"
                         : "没有匹配的成员")
                        .foregroundStyle(.secondary)
                }
            }
            .searchable(text: $search,
                        placement: .navigationBarDrawer(
                            displayMode: .always),
                        prompt: "搜索窗格或 Bot")
            .navigationTitle("添加成员")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("关闭") { dismiss() }
                }
            }
            .task { await loadCandidates() }
            .onDisappear { generation += 1 }
            .confirmationDialog(
                childConfirmTitle,
                isPresented: Binding(
                    get: { childConfirm != nil },
                    set: { if !$0 { childConfirm = nil } }),
                titleVisibility: .visible) {
                Button("仅本次允许") {
                    if let row = childConfirm {
                        childConfirm = nil
                        add(row, childOnce: true)
                    }
                }
                Button("取消", role: .cancel) {
                    childConfirm = nil
                }
            } message: {
                Text("聊天室的主机授权列表保持不变，协调员配额照常计算。")
            }
        }
    }

    private var childConfirmTitle: String {
        guard let row = childConfirm else { return "" }
        let yolo = RoomLogic.fullAccess(
            toggle: fullAccess, agent: row.agent)
        return "仅本次允许在子节点 \(row.hostName) 创建会话"
            + (yolo ? "（YOLO 完整授权）" : "") + "？"
    }

    private func candidateRow(
        _ row: RoomLogic.Candidate
    ) -> some View {
        let already = added.contains(row.target)
            || (!row.isBot && isMember(row.target))
        return HStack(spacing: 10) {
            RoomAvatar(name: row.name, seed: row.target,
                       size: 32)
            VStack(alignment: .leading, spacing: 1) {
                Text(row.name).font(.system(size: 15))
                    .lineLimit(1)
                if !row.meta.isEmpty {
                    Text(row.meta).font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
            }
            Spacer()
            if adding == row.target {
                ProgressView().controlSize(.small)
            } else if already {
                Text("已在群内").font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                Button("添加") { beginAdd(row) }
                    .font(.caption.weight(.medium))
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(adding != nil)
            }
        }
    }

    /// Already-member heuristic for plain panes: the
    /// server's member_ref equals our add target, or
    /// embeds the pane id. Bot profiles already in the
    /// room never reach the candidate list at all.
    private func isMember(_ target: String) -> Bool {
        RoomLogic.roster(members).contains {
            $0.memberRef == target
                || $0.memberRef.hasSuffix(":" + target)
                || $0.memberRef.hasSuffix("/" + target)
        }
    }

    private var terms: [String] {
        PaneContentSearch.terms(from: search)
    }

    private var filteredCandidates: [RoomLogic.Candidate] {
        let inputs: [RoomLogic.CandidateInput] = hosts.filter {
            !$0.isMuseChatHost && !$0.isWorkBuddyAccountHost
                && $0.id != "dsh-gateway" && $0.kind != "chat"
        }.flatMap { host in
            (host.panes ?? []).filter {
                !$0.id.hasPrefix("muse:")
                    && !$0.id.hasPrefix("dsh:")
                    && !$0.id.hasPrefix("workbuddy:")
            }.map { pane in
                RoomLogic.CandidateInput(
                    target: RoomLogic.paneTarget(paneId: pane.id),
                    hostId: host.id,
                    hostName: host.displayName,
                    hostKind: host.kind,
                    paneNumber: pane.number,
                    name: pane.displayTitle,
                    botChat: pane.botChat,
                    botName: pane.botName,
                    provider: pane.provider,
                    agent: pane.provider ?? pane.command,
                    searchText: [pane.id, pane.session ?? "",
                                 pane.windowName ?? "",
                                 pane.path ?? "",
                                 pane.target ?? ""]
                        .joined(separator: " "))
            }
        }
        let merged = RoomLogic.mergeCandidates(
            inputs,
            joinedBotKeys: RoomLogic.joinedBotKeys(members))
        let terms = terms
        guard !terms.isEmpty else { return merged }
        return merged.filter { row in
            terms.allSatisfy { row.haystack.contains($0) }
        }
    }

    private func loadCandidates() async {
        generation += 1
        let gen = generation
        let scope = scopeKey
        do {
            let fresh = try await api.hosts(refresh: false)
            guard gen == generation, scope == scopeKey
            else { return }
            hosts = fresh
            loaded = true
        } catch {
            guard gen == generation, scope == scopeKey
            else { return }
            loaded = true
            self.error = error.localizedDescription
        }
    }

    private func beginAdd(_ row: RoomLogic.Candidate) {
        guard adding == nil else { return }
        if case .empty = RoomLogic.joinPrompt(
            autoBrief: autoBrief, prompt: prompt) {
            error = "请填写角色提示词或取消自动发送"
            return
        }
        if row.isBot, RoomLogic.childOnceNeeded(
            hostKind: row.hostKind, hostId: row.hostId,
            hostName: row.hostName,
            limitHosts: RoomLogic.harnessLimitHosts(room)) {
            childConfirm = row
            return
        }
        add(row, childOnce: false)
    }

    private func add(_ row: RoomLogic.Candidate,
                     childOnce: Bool) {
        guard adding == nil else { return }
        let rolePrompt: String?
        switch RoomLogic.joinPrompt(autoBrief: autoBrief,
                                    prompt: prompt) {
        case .none: rolePrompt = nil
        case .prompt(let value): rolePrompt = value
        case .empty:
            error = "请填写角色提示词或取消自动发送"
            return
        }
        adding = row.target
        error = nil
        notice = "正在添加 " + row.name + "…"
        let scope = scopeKey
        let gen = generation
        Task {
            defer { if gen == generation { adding = nil } }
            do {
                let result = try await api.addRoomMember(
                    id: room.id, target: row.target,
                    expectedBotId: row.isBot ? row.botId : nil,
                    fullAccess: RoomLogic.fullAccess(
                        toggle: fullAccess, agent: row.agent),
                    childOnce: childOnce,
                    rolePrompt: rolePrompt)
                guard gen == generation, scope == scopeKey
                else { return }
                added.insert(row.target)
                let name = result.member?.displayName ?? row.name
                notice = (result.dedicatedChat == true
                          ? "已加入房间专属 Chat " : "已添加 ")
                    + name
                    + RoomLogic.setupStatus(
                        setup: result.setup,
                        setupError: result.setupError)
                if let detail = try? await api.roomDetail(
                    id: room.id),
                   gen == generation, scope == scopeKey {
                    onRosterChange(
                        RoomLogic.roster(detail.members))
                }
            } catch {
                guard gen == generation, scope == scopeKey
                else { return }
                notice = nil
                self.error = "添加失败："
                    + error.localizedDescription
            }
        }
    }
}

/// New role straight into the room (0.237): host +
/// harness pickers reuse the agents catalog (installed
/// harnesses only, incl. federation children with
/// whole-machine management), optional Bot profile for a
/// room-dedicated Chat, join-time brief, YOLO default on,
/// one-time child approval outside the room limits.
struct RoomCreateHarnessView: View {
    let api: APIClient
    let room: Room
    /// setup_error handoff: the parent preserves the
    /// notice + brief retry after this sheet dismisses.
    var onSetupError: (RoomLogic.BriefRetryState) -> Void
        = { _ in }
    var onRosterChange: ([RoomMember]) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var hosts: [Host] = []
    @State private var hostId = "localhost"
    @State private var agents: [BotAgentInfo] = []
    @State private var bots: [BotInfo] = []
    @State private var agent = ""
    @State private var name = ""
    @State private var path = ""
    @State private var botId = ""
    @State private var role = "member"
    @State private var autoBrief = true
    @State private var preset = RoomLogic.briefPresets[0].name
    @State private var prompt = RoomLogic.briefPresets[0].prompt
    @State private var fullAccess = true
    @State private var childConfirm = false
    @State private var notice: String?
    /// One idempotency key per create intent: retry with
    /// the same fields reuses it, changed fields mint new.
    @State private var intentKey = UUID().uuidString
    @State private var intentFingerprint = ""
    @State private var busy = false
    @State private var error: String?
    /// Generation guard: a slow catalog fetch for a
    /// previously picked host must not overwrite the
    /// current host's agent list.
    @State private var agentsGeneration = 0

    private var scopeKey: String {
        RoomLogic.roomScope(profileId: api.config.profileId,
                            baseURL: api.config.baseURL,
                            roomId: room.id)
    }

    private var selectedHost: Host? {
        hosts.first { $0.id == hostId }
    }

    private var selectedBot: BotInfo? {
        bots.first { $0.id == botId }
    }

    /// A chosen Bot profile pins the harness (Web
    /// syncProfile) and the working directory.
    private var effectiveAgent: String {
        selectedBot?.agent ?? agent
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("加入时分配角色") {
                    RoomBriefFields(autoBrief: $autoBrief,
                                    preset: $preset,
                                    prompt: $prompt)
                    Toggle("新会话默认完整授权（YOLO）",
                           isOn: $fullAccess)
                    Text("工具可直接执行命令。仅影响新建的会话，已有对话权限不变。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Section("主机") {
                    Picker("主机", selection: $hostId) {
                        ForEach(hosts) { host in
                            Text(host.displayName).tag(host.id)
                        }
                        if hosts.isEmpty {
                            Text("localhost").tag("localhost")
                        }
                    }
                }
                Section("新建角色") {
                    Picker("Bot 专属 Chat（可选）",
                           selection: $botId) {
                        Text("不绑定").tag("")
                        ForEach(bots) { bot in
                            Text(bot.displayName + " · "
                                 + (bot.agent ?? ""))
                                .tag(bot.id)
                        }
                    }
                    Picker("Harness", selection: $agent) {
                        if agents.isEmpty, selectedBot == nil {
                            Text("加载中…").tag("")
                        }
                        if let bot = selectedBot {
                            Text(RoomLogic.harnessName(
                                provider: bot.agent))
                                .tag(bot.agent ?? "")
                        } else {
                            ForEach(agents) { info in
                                Text(info.displayName)
                                    .tag(info.name)
                            }
                        }
                    }
                    .disabled(selectedBot != nil)
                    .onChange(of: botId) { _, _ in
                        if let bot = selectedBot {
                            agent = bot.agent ?? agent
                        }
                    }
                    TextField("名称（可选）", text: $name)
                        .autocorrectionDisabled()
                    TextField("工作目录（留空为默认）", text: $path)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                        .disabled(selectedBot != nil)
                    Picker("房间权限", selection: $role) {
                        Text("成员").tag("member")
                        Text("协调员").tag("coordinator")
                        Text("观察员").tag("observer")
                    }
                }
                if let notice {
                    Section {
                        Text(notice).foregroundStyle(.secondary)
                    }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("新建角色")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "创建中…" : "创建角色并加入") {
                        beginCreate()
                    }
                    .disabled(busy || effectiveAgent.isEmpty)
                }
            }
            .task { await loadHosts() }
            .task(id: hostId) { await loadAgents() }
            .confirmationDialog(
                childConfirmTitle,
                isPresented: $childConfirm,
                titleVisibility: .visible) {
                Button("仅本次允许") {
                    childConfirm = false
                    create(childOnce: true)
                }
                Button("取消", role: .cancel) {
                    childConfirm = false
                }
            } message: {
                Text("聊天室的主机授权列表保持不变，协调员配额照常计算。")
            }
        }
    }

    private var childConfirmTitle: String {
        let hostName = selectedHost?.displayName ?? hostId
        let yolo = RoomLogic.fullAccess(
            toggle: fullAccess, agent: effectiveAgent)
        return "仅本次允许在子节点 \(hostName) 创建会话"
            + (yolo ? "（YOLO 完整授权）" : "") + "？"
    }

    private func loadHosts() async {
        let all = (try? await api.hosts(refresh: false)) ?? []
        hosts = all.filter {
            !$0.isMuseChatHost && !$0.isWorkBuddyAccountHost
                && $0.id != "dsh-gateway" && $0.kind != "chat"
        }
        if !hosts.contains(where: { $0.id == hostId }) {
            hostId = hosts.first(where: { $0.id == "localhost" })?.id
                ?? hosts.first?.id ?? "localhost"
        }
    }

    private func loadAgents() async {
        agentsGeneration += 1
        let generation = agentsGeneration
        let requested = hostId
        let scope = scopeKey
        agents = []
        bots = []
        botId = ""
        agent = ""
        do {
            let resp = try await api.hostAgents(host: requested)
            guard generation == agentsGeneration,
                  requested == hostId, scope == scopeKey,
                  !Task.isCancelled else { return }
            agents = resp.agents
            bots = resp.bots
            agent = agents.first?.name ?? ""
            error = agents.isEmpty && bots.isEmpty
                ? "这台主机没检测到 harness" : nil
        } catch {
            guard generation == agentsGeneration,
                  requested == hostId, scope == scopeKey
            else { return }
            self.error = "无法加载该主机的 harness 列表："
                + error.localizedDescription
        }
    }

    private func beginCreate() {
        guard !busy, !effectiveAgent.isEmpty else { return }
        if case .empty = RoomLogic.joinPrompt(
            autoBrief: autoBrief, prompt: prompt, role: role) {
            error = "请填写角色提示词或取消自动发送"
            return
        }
        if RoomLogic.childOnceNeeded(
            hostKind: selectedHost?.kind, hostId: hostId,
            hostName: selectedHost?.name,
            limitHosts: RoomLogic.harnessLimitHosts(room)) {
            childConfirm = true
            return
        }
        create(childOnce: false)
    }

    private func create(childOnce: Bool) {
        let rolePrompt: String?
        switch RoomLogic.joinPrompt(autoBrief: autoBrief,
                                    prompt: prompt, role: role) {
        case .none: rolePrompt = nil
        case .prompt(let value): rolePrompt = value
        case .empty:
            error = "请填写角色提示词或取消自动发送"
            return
        }
        let yolo = RoomLogic.fullAccess(
            toggle: fullAccess, agent: effectiveAgent)
        busy = true
        error = nil
        notice = "正在新建角色…"
        let fingerprint = [hostId, effectiveAgent, name,
                           selectedBot == nil ? path : "",
                           botId, role, String(yolo),
                           String(childOnce),
                           rolePrompt ?? ""]
            .joined(separator: "\u{1f}")
        if fingerprint != intentFingerprint {
            intentFingerprint = fingerprint
            intentKey = UUID().uuidString
        }
        let key = intentKey
        let scope = scopeKey
        Task {
            defer { busy = false }
            do {
                let result = try await api.createRoomHarness(
                    id: room.id, agent: effectiveAgent,
                    name: name.trimmingCharacters(
                        in: .whitespaces),
                    path: selectedBot == nil
                        ? path.trimmingCharacters(
                            in: .whitespaces) : nil,
                    host: hostId,
                    botId: botId.isEmpty ? nil : botId,
                    role: role,
                    fullAccess: yolo,
                    childOnce: childOnce,
                    rolePrompt: rolePrompt,
                    idempotencyKey: key)
                guard scope == scopeKey else { return }
                notice = (result.dedicatedChat == true
                          ? "已加入房间专属 Chat"
                          : "角色已新建并加入聊天室")
                    + RoomLogic.setupStatus(
                        setup: result.setup,
                        setupError: result.setupError)
                // Preserve setup_error in the parent with a
                // brief retry for the existing member —
                // independent of the roster reload below,
                // which may fail. No second create.
                let retry = RoomLogic.BriefRetryState.make(
                    memberRef: result.member?.memberRef,
                    memberName: result.member?.displayName
                        ?? name,
                    prompt: rolePrompt,
                    setupError: result.setupError,
                    clientMsgId: UUID().uuidString)
                if let retry { onSetupError(retry) }
                if let detail = try? await api.roomDetail(
                    id: room.id), scope == scopeKey {
                    onRosterChange(
                        RoomLogic.roster(detail.members))
                }
                if result.setupError != nil, retry == nil {
                    // No member/prompt to retry against:
                    // keep the sheet open so the notice is
                    // not dismissed into the void.
                    error = "角色未发送："
                        + (result.setupError ?? "")
                    return
                }
                dismiss()
            } catch {
                guard scope == scopeKey else { return }
                notice = nil
                self.error = "新建失败："
                    + error.localizedDescription
            }
        }
    }
}

// MARK: - settings

/// Room settings: rename, topic, pause/resume member
/// waking, and archive (DELETE) behind a second
/// confirmation. Mention-only wake is server-enforced
/// true; there is no switch. Saving PATCHes name/topic
/// only.
struct RoomSettingsView: View {
    let api: APIClient
    let room: Room
    var onSaved: (Room) -> Void
    var onArchived: () -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var name: String
    @State private var topic: String
    @State private var paused: Bool
    @State private var pauseBusy = false
    @State private var busy = false
    @State private var error: String?
    @State private var confirmArchive = false
    @State private var directory: String?

    init(api: APIClient, room: Room,
         onSaved: @escaping (Room) -> Void,
         onArchived: @escaping () -> Void) {
        self.api = api
        self.room = room
        self.onSaved = onSaved
        self.onArchived = onArchived
        _name = State(initialValue: room.name)
        _topic = State(initialValue: room.topic ?? "")
        _paused = State(initialValue: room.agentPaused)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("房间") {
                    TextField("名称", text: $name)
                        .autocorrectionDisabled()
                    TextField("主题（可选）", text: $topic)
                        .autocorrectionDisabled()
                    if let project = room.projectName,
                       !project.isEmpty {
                        LabeledContent("项目", value: project)
                    }
                }
                if let directory, !directory.isEmpty {
                    Section("聊天室附件目录") {
                        Text(directory)
                            .font(.caption.monospaced())
                            .textSelection(.enabled)
                        Button("复制目录") {
                            UIPasteboard.general.string = directory
                        }
                    }
                }
                Section {
                    Text("仅 @ 时唤醒成员，无 @ 为静默记录（note）；@all 唤醒全体（owner）。服务端强制，不可关闭。")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
                Section {
                    HStack {
                        Text(paused ? "成员唤醒已暂停"
                             : "成员唤醒正常")
                        Spacer()
                        Button(paused ? "恢复唤醒" : "暂停唤醒") {
                            togglePause()
                        }
                        .disabled(pauseBusy)
                    }
                } footer: {
                    Text("暂停期间消息仍会记录，但不会唤醒成员；群聊面顶部也会显示暂停横幅。")
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
                Section {
                    Button("归档房间", role: .destructive) {
                        confirmArchive = true
                    }
                    .disabled(busy)
                } footer: {
                    Text("归档后房间从列表消失，成员会话本身不受影响。")
                }
            }
            .navigationTitle("房间设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "保存中…" : "保存") { save() }
                        .disabled(busy || name.trimmingCharacters(
                            in: .whitespaces).isEmpty)
                }
            }
            .task {
                // Directory rides the detail payload only;
                // list rows may not carry it.
                if directory == nil {
                    directory = room.directory
                }
                if let detail = try? await api.roomDetail(
                    id: room.id),
                   let fresh = detail.room?.directory,
                   !fresh.isEmpty {
                    directory = fresh
                }
            }
            .confirmationDialog(
                "归档聊天室「\(room.displayName)」？",
                isPresented: $confirmArchive,
                titleVisibility: .visible) {
                Button("归档", role: .destructive) { archive() }
                Button("取消", role: .cancel) {}
            } message: {
                Text("房间将从聊天室列表移除，此操作不可撤销。")
            }
        }
    }

    private func save() {
        busy = true
        error = nil
        let newName = name.trimmingCharacters(in: .whitespaces)
        let newTopic = topic.trimmingCharacters(in: .whitespaces)
        Task {
            defer { busy = false }
            do {
                try await api.updateRoom(
                    id: room.id, name: newName, topic: newTopic)
                var saved = room
                saved.name = newName
                saved.topic = newTopic.isEmpty ? nil : newTopic
                // Prefer the server's copy when it answers.
                if let detail = try? await api.roomDetail(
                    id: room.id), let fresh = detail.room {
                    saved = fresh
                }
                onSaved(saved)
                dismiss()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func togglePause() {
        pauseBusy = true
        error = nil
        let target = !paused
        Task {
            defer { pauseBusy = false }
            do {
                if let fresh = try await api.pauseRoom(
                    id: room.id, paused: target) {
                    paused = fresh.agentPaused
                    onSaved(fresh)
                } else {
                    paused = target
                    var saved = room
                    saved.agentPaused = target
                    onSaved(saved)
                }
            } catch {
                self.error = (target ? "暂停" : "恢复")
                    + "失败：" + error.localizedDescription
            }
        }
    }

    private func archive() {
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                try await api.deleteRoom(id: room.id)
                onArchived()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}
