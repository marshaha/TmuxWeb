import SwiftUI
import UIKit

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

/// Unsent composer drafts, scoped per room id: room A's
/// draft must never surface in room B. In-memory only.
enum RoomDraftStore {
    @MainActor static var drafts: [String: String] = [:]
}

struct RoomChatView: View {
    let api: APIClient
    let initialRoom: Room
    var canvasEmbedded = false
    /// Archive/delete landed: the shell clears currentRoom
    /// and slides back to the sidebar.
    var onRoomGone: (() -> Void)? = nil

    @Environment(\.horizontalSizeClass) private var sizeClass
    @Environment(\.scenePhase) private var scenePhase
    private var immersive: Bool { sizeClass == .compact }

    @State private var room: Room
    @State private var members: [RoomMember] = []
    @State private var messages: [RoomMessage] = []
    /// Contiguous read cursor: only advances across seqs
    /// actually present, independently of POST responses
    /// and delivery refresh.
    @State private var cursor = 0
    @State private var lastSeqHint = 0
    @State private var loaded = false
    @State private var error: String?
    @State private var sending = false
    /// Failed send kept for retry with the SAME
    /// client_msg_id, so a lost response cannot double-post.
    @State private var failedSend: (text: String, id: String,
                                    replyTo: Int?)?
    @State private var replyTo: RoomMessage?
    @State private var showMembers = false
    @State private var showSettings = false
    @State private var pauseBusy = false
    // Plain reference, not @StateObject: keystrokes must
    // re-render the composer child alone, never the rows.
    @State private var composer = ChatComposerModel()

    init(api: APIClient, room: Room, canvasEmbedded: Bool = false,
         onRoomGone: (() -> Void)? = nil) {
        self.api = api
        self.initialRoom = room
        self.canvasEmbedded = canvasEmbedded
        self.onRoomGone = onRoomGone
        _room = State(initialValue: room)
    }

    var body: some View {
        PerfProbe.body("room")
        return VStack(spacing: 0) {
            if immersive { topBar }
            if room.agentPaused { pausedBanner }
            ScrollViewReader { proxy in
                ScrollView {
                    RoomRowsView(
                        messages: messages, members: members,
                        isOwner: isOwner,
                        onReply: { replyTo = $0
                            composer.requestFocus() },
                        onMention: { mention($0) },
                        onResolve: { message, ref, action in
                            resolveDelivery(message: message,
                                            memberRef: ref,
                                            action: action)
                        })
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
                    Button { self.replyTo = nil } label: {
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
            RoomComposerView(model: composer, sending: sending,
                             members: members, isOwner: isOwner,
                             onSend: { send() })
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
                            members: members) { fresh in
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
                                 onRoomGone?()
                             })
            .presentationDetents([.large])
        }
        .task { await runPoll() }
        .onAppear {
            if composer.draft.isEmpty,
               let draft = RoomDraftStore.drafts[room.id] {
                composer.draft = draft
            }
        }
        .onDisappear {
            if composer.draft.isEmpty {
                RoomDraftStore.drafts.removeValue(forKey: room.id)
            } else {
                RoomDraftStore.drafts[room.id] = composer.draft
            }
        }
        .onChange(of: composer.draft) { _, draft in
            if draft.isEmpty {
                RoomDraftStore.drafts.removeValue(forKey: room.id)
            } else {
                RoomDraftStore.drafts[room.id] = draft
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
            do {
                try await api.resolveRoomDelivery(
                    id: room.id, seq: message.seq,
                    memberRef: memberRef, action: action)
                error = nil
                // Re-read the row by seq so its delivery
                // state settles in place; the cursor is
                // not dragged back.
                if let page = try? await api.roomMessagesBySeqs(
                    id: room.id, seqs: [message.seq]) {
                    apply(page, advance: false)
                }
            } catch {
                self.error = "投递处理失败："
                    + error.localizedDescription
            }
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
    /// compares before assigning.
    private func runPoll() async {
        await loadInitial()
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

    private func loadInitial() async {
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
        } catch {
            if !loaded { self.error = error.localizedDescription }
        }
    }

    private func pollMessages() async {
        guard loaded else { return }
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
            // Delivery refresh by seq, independent of the
            // cursor: old failed/uncertain rows settle in
            // place without dragging the tail back.
            let seqs = RoomLogic.unsettledSeqs(messages)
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
        if let lastSeq = page.lastSeq {
            lastSeqHint = max(lastSeqHint, lastSeq)
        }
        if advance {
            cursor = RoomLogic.advanceCursor(
                cursor, messages: messages)
        }
    }

    private func refreshDetail() async {
        guard let detail = try? await api.roomDetail(id: room.id)
        else { return }
        if let fresh = detail.room, fresh != room { room = fresh }
        if detail.members != members { members = detail.members }
    }

    // MARK: - sending

    private func send() {
        let text = composer.draft
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !sending else { return }
        // Same text as the failed attempt reuses its
        // client_msg_id (server dedupes); new text mints one.
        let clientMsgId = failedSend?.text == text
            ? (failedSend?.id ?? UUID().uuidString)
            : UUID().uuidString
        deliver(text: text, clientMsgId: clientMsgId,
                replyToSeq: replyTo?.seq)
    }

    private func retryFailed(
        _ failed: (text: String, id: String, replyTo: Int?)
    ) {
        guard !sending else { return }
        deliver(text: failed.text, clientMsgId: failed.id,
                replyToSeq: failed.replyTo)
    }

    private func deliver(text: String, clientMsgId: String,
                         replyToSeq: Int?) {
        sending = true
        let mentions = RoomLogic.mentions(in: text,
                                          members: members)
        Task {
            defer { sending = false }
            do {
                let message = try await api.sendRoomMessage(
                    id: room.id, text: text, mentions: mentions,
                    replyTo: replyToSeq,
                    clientMsgId: clientMsgId)
                failedSend = nil
                if error != nil { error = nil }
                replyTo = nil
                // Clear only if the draft is still the sent
                // text (the user may already be typing next).
                if composer.draft.trimmingCharacters(
                    in: .whitespacesAndNewlines) == text {
                    composer.draft = ""
                }
                if let message {
                    // Merge only; the tail poll advances the
                    // contiguous cursor across any gap.
                    apply(RoomMessagesResponse(
                        messages: [message], lastSeq: message.seq),
                        advance: false)
                    await pollMessages()
                } else {
                    await pollMessages()
                }
            } catch {
                failedSend = (text: text, id: clientMsgId,
                              replyTo: replyToSeq)
                self.error = error.localizedDescription
            }
        }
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
        lhs.messages == rhs.messages
            && lhs.members == rhs.members
            && lhs.isOwner == rhs.isOwner
    }

    let messages: [RoomMessage]
    let members: [RoomMember]
    let isOwner: Bool
    var onReply: (RoomMessage) -> Void
    var onMention: (RoomMessage) -> Void
    var onResolve: (RoomMessage, String, String) -> Void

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
                    message: message,
                    quoted: message.replyTo.flatMap { bySeq[$0] },
                    members: members, isOwner: isOwner,
                    onReply: { onReply(message) },
                    onMention: { onMention(message) },
                    onResolve: { ref, action in
                        onResolve(message, ref, action)
                    })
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
        lhs.message == rhs.message && lhs.quoted == rhs.quoted
            && lhs.members == rhs.members
            && lhs.isOwner == rhs.isOwner
    }

    let message: RoomMessage
    var quoted: RoomMessage?
    let members: [RoomMember]
    let isOwner: Bool
    var onReply: () -> Void
    var onMention: () -> Void
    var onResolve: (String, String) -> Void

    private var isOwn: Bool {
        ["user", "human", "owner"].contains(
            (message.kind ?? "").lowercased())
    }

    var body: some View {
        Group {
            if message.isSystem {
                Text(message.body)
                    .font(.caption2).foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Color.twTertiaryFill, in: Capsule())
                    .frame(maxWidth: .infinity)
            } else if isOwn {
                HStack {
                    Spacer(minLength: 48)
                    VStack(alignment: .trailing, spacing: 2) {
                        quoteLine
                        Text(message.body)
                            .font(.system(size: 15.5))
                            .foregroundStyle(.white)
                            .textSelection(.enabled)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 8)
                            .background(Color.accentColor,
                                        in: RoundedRectangle(
                                            cornerRadius: 18))
                        timeLine
                        deliveryLine
                    }
                }
            } else {
                HStack(alignment: .top, spacing: 8) {
                    RoomAvatar(name: message.displaySender,
                               seed: message.senderRef
                                   ?? message.displaySender)
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(message.displaySender)
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(
                                    RoomAvatar.color(
                                        seed: message.senderRef
                                            ?? message.displaySender))
                                .lineLimit(1)
                            timeText
                        }
                        quoteLine
                        MarkdownView(text: message.body)
                            .textSelection(.enabled)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 8)
                            .background(Color.twSecondaryBackground,
                                        in: RoundedRectangle(
                                            cornerRadius: 18))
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
            }
            Button {
                UIPasteboard.general.string = message.body
            } label: {
                Label("复制", systemImage: "doc.on.doc")
            }
        }
    }

    /// Aggregated delivery state under the bubble, with
    /// owner retry/skip for uncertain/failed members.
    @ViewBuilder
    private var deliveryLine: some View {
        if let label = RoomLogic.deliveryLabel(
            message.deliveries) {
            Text(label).font(.caption2)
                .foregroundStyle(.tertiary)
        }
        if isOwner {
            ForEach(message.deliveries.filter {
                [.uncertain, .failed].contains(
                    RoomLogic.deliveryKind($0.state))
            }, id: \.memberRef) { delivery in
                HStack(spacing: 6) {
                    Text(memberLabel(delivery.memberRef)
                         + (RoomLogic.deliveryKind(delivery.state)
                                == .uncertain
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

/// Initial-letter avatar, hue from a stable seed — same
/// language as the sidebar bot avatar.
struct RoomAvatar: View {
    let name: String
    let seed: String
    var size: CGFloat = 30

    static func color(seed: String) -> Color {
        let hue = seed.unicodeScalars.reduce(0) {
            ($0 * 31 + Int($1.value)) % 360
        }
        return Color(hue: Double(hue) / 360, saturation: 0.45,
                     brightness: 0.72)
    }

    var body: some View {
        Text(String(name.prefix(1)))
            .font(.system(size: size * 0.42, weight: .medium))
            .foregroundStyle(.white)
            .frame(width: size, height: size)
            .background(
                Color(hue: Double(seed.unicodeScalars.reduce(0) {
                    ($0 * 31 + Int($1.value)) % 360
                }) / 360, saturation: 0.26, brightness: 0.78),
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
    var onSend: () -> Void

    @FocusState private var focused: Bool
    @Environment(\.scenePhase) private var scenePhase
    @State private var focusState = FocusCoverState()
    @State private var restored = false

    private var canSend: Bool {
        !model.draft.trimmingCharacters(
            in: .whitespacesAndNewlines).isEmpty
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
        }.map { ("@" + $0.displayName, "@" + $0.displayName) }
        return rows.filter {
            query.isEmpty
                || $0.0.lowercased().contains(query.lowercased())
        }.prefix(8).map { (label: $0.0, insert: $0.1) }
    }

    var body: some View {
        PerfProbe.body("room-composer")
        return VStack(spacing: 0) {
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

// MARK: - members

/// Roster management: who is in the room (and perceives the
/// others), manual add of an existing live pane (Bot chats
/// included), create a new harness straight into the room,
/// removal, and owner grant issue/list/revoke. Roster state
/// is local to the sheet; every mutation re-reads the detail
/// and hands the fresh roster back to the chat surface.
struct RoomMembersView: View {
    let api: APIClient
    let room: Room
    var onRosterChange: ([RoomMember]) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var members: [RoomMember]
    @State private var error: String?
    @State private var busyRefs: Set<String> = []
    @State private var showAdd = false
    @State private var showCreateHarness = false
    @State private var removing: RoomMember?
    @State private var grants: [RoomGrant] = []
    @State private var grantsError: String?
    @State private var issuingRef: String?
    /// Member whose grant ops are being chosen (explicit
    /// ops, create_room/create_harness opt-in).
    @State private var grantTarget: RoomMember?
    @State private var grantOps: Set<String> = []
    /// One-time token from the last issue; cleared when its
    /// sheet closes, never persisted.
    @State private var issuedToken: String?
    @State private var revokingId: String?
    @State private var roleBusyRef: String?

    init(api: APIClient, room: Room, members: [RoomMember],
         onRosterChange: @escaping ([RoomMember]) -> Void) {
        self.api = api
        self.room = room
        self.onRosterChange = onRosterChange
        _members = State(initialValue: members)
    }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Button {
                        showAdd = true
                    } label: {
                        Label("添加成员（窗格 / Bot Chat）",
                              systemImage: "person.badge.plus")
                    }
                    Button {
                        showCreateHarness = true
                    } label: {
                        Label("新建 harness 加入",
                              systemImage: "plus.circle")
                    }
                }
                Section("成员（\(members.count)）") {
                    if members.isEmpty {
                        Text("暂无成员").foregroundStyle(.secondary)
                    }
                    ForEach(members) { member in
                        memberRow(member)
                    }
                }
                if room.caps.canIssueGrants {
                    Section {
                        if let grantsError {
                            Text("Grant 列表读取失败：\(grantsError)")
                                .foregroundStyle(.red)
                        }
                        if grants.isEmpty && grantsError == nil {
                            Text("暂无 grant，在成员行点「签发 grant」。")
                                .foregroundStyle(.secondary)
                        }
                        ForEach(grants) { grant in
                            grantRow(grant)
                        }
                    } header: {
                        Text("成员 Grant")
                    } footer: {
                        Text("签发后把 token 配置到该成员 harness 的 MCP 环境变量 TMUXWEB_ROOM_GRANT 并重连 MCP；不要把 token 粘进聊天。token 只显示一次。")
                    }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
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
                RoomCreateHarnessView(api: api, room: room) { fresh in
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
            .sheet(isPresented: Binding(
                get: { issuedToken != nil },
                set: { if !$0 { issuedToken = nil } })) {
                tokenSheet
                    .presentationDetents([.medium])
            }
            .sheet(item: $grantTarget) { member in
                grantOpsSheet(member)
                    .presentationDetents([.medium, .large])
            }
            .task { await reload(); await loadGrants() }
        }
    }

    private var isOwner: Bool {
        RoomLogic.humanIsOwner(room: room, members: members)
    }

    private var tokenSheet: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 14) {
                Text("把 token 配置到该成员 harness 的 MCP 环境变量 TMUXWEB_ROOM_GRANT，并重连 MCP。不要把 token 粘进聊天；关闭后不再显示。")
                    .font(.callout)
                Text(issuedToken ?? "")
                    .font(.footnote.monospaced())
                    .textSelection(.enabled)
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.twTertiaryFill,
                                in: RoundedRectangle(cornerRadius: 10))
                Button("复制 token") {
                    UIPasteboard.general.string = issuedToken
                }
                .buttonStyle(.borderedProminent)
                Spacer()
            }
            .padding(16)
            .navigationTitle("Grant token（仅显示一次）")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("关闭（清除）") { issuedToken = nil }
                }
            }
            .onDisappear { issuedToken = nil }
        }
    }

    private func grantRow(_ grant: RoomGrant) -> some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 1) {
                Text(members.first {
                    $0.memberRef == grant.memberRef
                }?.displayName ?? grant.memberRef ?? "成员")
                    .font(.system(size: 15))
                    .lineLimit(1)
                Text([grant.id, grant.state,
                      grant.ops.joined(separator: " ")]
                    .compactMap { $0 }
                    .filter { !$0.isEmpty }
                    .joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            Spacer()
            if revokingId == grant.id {
                ProgressView().controlSize(.small)
            } else if !grant.isRevoked
                        && room.caps.canRevokeGrants {
                Button("吊销", role: .destructive) {
                    revoke(grant)
                }
                .font(.caption)
                .buttonStyle(.bordered)
                .controlSize(.small)
            }
        }
    }

    private func loadGrants() async {
        guard room.caps.canIssueGrants else { return }
        do {
            grants = try await api.roomGrants(id: room.id)
            grantsError = nil
        } catch {
            // Endpoint may not be ready server-side yet:
            // surface it, never crash the roster.
            grants = []
            grantsError = error.localizedDescription
        }
    }

    private func selectGrantTarget(_ member: RoomMember) {
        let privileged = ["owner", "coordinator"]
            .contains(member.role ?? "")
        grantOps = Set(["read", "join", "leave"]
            + (member.role == "observer" ? [] : ["send"])
            + (privileged
               ? ["invite", "remove", "resolve"] : []))
        grantTarget = member
    }

    private func grantOpsSheet(
        _ member: RoomMember
    ) -> some View {
        let privileged = ["owner", "coordinator"]
            .contains(member.role ?? "")
        let labels = [
            "read": "read 读取", "send": "send 发言",
            "join": "join 加入", "leave": "leave 离开",
            "invite": "invite 邀请", "remove": "remove 移出",
            "resolve": "resolve 处理投递",
            "create_room": "create_room 建房",
            "create_harness": "create_harness 建 harness",
        ]
        return NavigationStack {
            List {
                Section {
                    ForEach(room.caps.grantOps, id: \.self) { op in
                        let needsRole = ["invite", "remove",
                                         "resolve",
                                         "create_harness"]
                            .contains(op) && !privileged
                        Toggle(isOn: Binding(
                            get: { grantOps.contains(op) },
                            set: { on in
                                if on { grantOps.insert(op) }
                                else { grantOps.remove(op) }
                            })) {
                            Text((labels[op] ?? op)
                                 + (needsRole
                                    ? "（需 coordinator）" : ""))
                        }
                        .disabled(needsRole)
                    }
                } header: {
                    Text("为 \(member.displayName) 签发 grant")
                } footer: {
                    Text("create_room / create_harness 必须显式勾选；token 只显示一次，配置到该成员的 TMUXWEB_ROOM_GRANT 并重连 MCP。")
                }
            }
            .navigationTitle("选择 grant ops")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { grantTarget = nil }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("确认签发") {
                        grantTarget = nil
                        issue(member, ops: Array(grantOps)
                            .sorted())
                    }
                    .disabled(grantOps.isEmpty)
                }
            }
        }
    }

    private func issue(_ member: RoomMember, ops: [String]) {
        issuingRef = member.memberRef
        Task {
            defer { issuingRef = nil }
            do {
                let grant = try await api.issueRoomGrant(
                    id: room.id, memberRef: member.memberRef,
                    ops: ops)
                error = nil
                if let token = grant?.token, !token.isEmpty {
                    issuedToken = token
                } else {
                    error = "grant 已签发，但响应里没有 token，请看 grant 列表。"
                }
                await loadGrants()
            } catch {
                self.error = "签发 grant 失败："
                    + error.localizedDescription
            }
        }
    }

    private func revoke(_ grant: RoomGrant) {
        revokingId = grant.id
        Task {
            defer { revokingId = nil }
            do {
                try await api.revokeRoomGrant(
                    id: room.id, grantId: grant.id)
                error = nil
                await loadGrants()
            } catch {
                self.error = "吊销 grant 失败："
                    + error.localizedDescription
            }
        }
    }

    private func memberRow(_ member: RoomMember) -> some View {
        HStack(spacing: 10) {
            RoomAvatar(name: member.displayName,
                       seed: member.memberRef, size: 34)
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
                .accessibilityLabel(member.isOnline ? "在线" : "离线")
            if room.caps.canSetRoles && !isHuman(member)
                && member.role != "owner" {
                if roleBusyRef == member.memberRef {
                    ProgressView().controlSize(.small)
                } else {
                    Menu(member.role ?? "member") {
                        ForEach(room.caps.roles, id: \.self) {
                            role in
                            Button(role) {
                                setRole(member, role: role)
                            }
                        }
                    }
                    .font(.caption)
                    .accessibilityLabel(
                        "设置 \(member.displayName) 的角色")
                }
            }
            if issuingRef == member.memberRef {
                ProgressView().controlSize(.small)
            } else if room.caps.canIssueGrants
                        && !isHuman(member) {
                // Creator/owner pane included: the human
                // issues its grant in agent-created rooms.
                Button("签发 grant") {
                    selectGrantTarget(member)
                }
                .font(.caption)
                .buttonStyle(.bordered)
                .controlSize(.small)
                .accessibilityLabel(
                    "为 \(member.displayName) 签发 grant")
            }
            if busyRefs.contains(member.memberRef) {
                ProgressView().controlSize(.small)
            } else if !isHuman(member)
                        && member.role != "owner" {
                Button(role: .destructive) {
                    removing = member
                } label: {
                    Image(systemName: "minus.circle")
                        .foregroundStyle(.red)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("移出 \(member.displayName)")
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
        Task {
            defer { roleBusyRef = nil }
            do {
                try await api.setRoomMemberRole(
                    id: room.id, target: member.memberRef,
                    role: role)
                error = nil
                await reload()
            } catch {
                self.error = "设置角色失败："
                    + error.localizedDescription
            }
        }
    }

    private func memberMeta(_ member: RoomMember) -> String {
        var parts: [String] = []
        if let kind = member.kind, !kind.isEmpty { parts.append(kind) }
        if let role = member.role, !role.isEmpty { parts.append(role) }
        if let state = member.state, !state.isEmpty {
            parts.append(state)
        }
        return parts.isEmpty ? member.memberRef
            : parts.joined(separator: " · ")
    }

    private func adopt(_ fresh: [RoomMember]) {
        if fresh != members { members = fresh }
        onRosterChange(fresh)
    }

    private func reload() async {
        if let detail = try? await api.roomDetail(id: room.id) {
            adopt(detail.members)
        }
    }

    private func remove(_ member: RoomMember) {
        removing = nil
        busyRefs.insert(member.memberRef)
        Task {
            defer { busyRefs.remove(member.memberRef) }
            do {
                // Removal echoes the server's member_ref
                // verbatim — never a locally built target.
                try await api.removeRoomMember(
                    id: room.id, target: member.memberRef)
                error = nil
                await reload()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

/// Manual add: search-filtered picker over live harness
/// panes only, Bot chats included (target = pane id;
/// external bots and muse/dsh chats are deferred). The
/// sidebar search language: multi-term AND. Candidates load
/// only when the sheet opens, never on the chat surface.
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
    @State private var adding: Set<String> = []
    @State private var added: Set<String> = []

    /// Render cap per section; search narrows past it.
    private let rowCap = 60

    var body: some View {
        NavigationStack {
            List {
                if !loaded {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("加载候选成员…")
                            .foregroundStyle(.secondary)
                    }
                }
                if let error {
                    Text(error).foregroundStyle(.red)
                }
                let paneRows = filteredPanes
                if !paneRows.isEmpty {
                    Section("窗格 / Bot Chat") {
                        ForEach(Array(paneRows.prefix(rowCap)
                                        .enumerated()),
                                id: \.offset) { _, row in
                            candidateRow(
                                title: row.pane.displayTitle,
                                meta: paneMeta(row.host, row.pane),
                                target: RoomLogic.paneTarget(
                                    paneId: row.pane.id))
                        }
                        if paneRows.count > rowCap {
                            Text("还有 \(paneRows.count - rowCap) 个，搜索缩小范围")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                if loaded && paneRows.isEmpty {
                    Text(search.isEmpty ? "暂无可添加的成员"
                         : "没有匹配的成员")
                        .foregroundStyle(.secondary)
                }
            }
            .searchable(text: $search,
                        prompt: "搜索窗格 / Bot Chat")
            .navigationTitle("添加成员")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("关闭") { dismiss() }
                }
            }
            .task { await loadCandidates() }
        }
    }

    private func candidateRow(title: String, meta: String,
                              target: String) -> some View {
        let already = added.contains(target) || isMember(target)
        return HStack(spacing: 10) {
            RoomAvatar(name: title, seed: target, size: 32)
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.system(size: 15)).lineLimit(1)
                if !meta.isEmpty {
                    Text(meta).font(.caption)
                        .foregroundStyle(.secondary).lineLimit(1)
                }
            }
            Spacer()
            if adding.contains(target) {
                ProgressView().controlSize(.small)
            } else if already {
                Text("已在群内").font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                Button("添加") { add(target) }
                    .font(.caption.weight(.medium))
                    .buttonStyle(.bordered)
                    .controlSize(.small)
            }
        }
    }

    /// Already-member heuristic: the server's member_ref
    /// equals our add target, or embeds the pane id.
    private func isMember(_ target: String) -> Bool {
        members.contains {
            $0.memberRef == target
                || $0.memberRef.hasSuffix(":" + target)
                || $0.memberRef.hasSuffix("/" + target)
        }
    }

    private func paneMeta(_ host: Host, _ pane: Pane) -> String {
        var parts = [host.displayName]
        if let number = pane.number { parts.append("#\(number)") }
        if let provider = pane.provider, !provider.isEmpty {
            parts.append(provider)
        }
        if pane.isBot { parts.append("Bot Chat") }
        return parts.joined(separator: " · ")
    }

    private var terms: [String] {
        PaneContentSearch.terms(from: search)
    }

    private func matches(_ haystack: String) -> Bool {
        let terms = terms
        guard !terms.isEmpty else { return true }
        let lowered = haystack.lowercased()
        return terms.allSatisfy { lowered.contains($0) }
    }

    private var filteredPanes: [(host: Host, pane: Pane)] {
        hosts.filter {
            !$0.isMuseChatHost && !$0.isWorkBuddyAccountHost
                && $0.id != "dsh-gateway" && $0.kind != "chat"
        }.flatMap { host in
            (host.panes ?? []).filter {
                // muse/dsh/workbuddy chats are not live
                // harness panes (Phase 1 deferred).
                !$0.id.hasPrefix("muse:")
                    && !$0.id.hasPrefix("dsh:")
                    && !$0.id.hasPrefix("workbuddy:")
            }.compactMap {
                pane -> (host: Host, pane: Pane)? in
                let haystack = [pane.displayTitle, pane.id,
                                pane.session ?? "",
                                pane.windowName ?? "",
                                pane.provider ?? "",
                                pane.path ?? "",
                                host.displayName,
                                pane.number.map { "#\($0)" } ?? ""]
                    .joined(separator: " ")
                return matches(haystack) ? (host, pane) : nil
            }
        }
    }

    private func loadCandidates() async {
        do {
            hosts = try await api.hosts(refresh: false)
            loaded = true
        } catch {
            loaded = true
            self.error = error.localizedDescription
        }
    }

    private func add(_ target: String) {
        guard !adding.contains(target) else { return }
        adding.insert(target)
        Task {
            defer { adding.remove(target) }
            do {
                try await api.addRoomMember(id: room.id,
                                            target: target)
                added.insert(target)
                error = nil
                if let detail = try? await api.roomDetail(
                    id: room.id) {
                    onRosterChange(detail.members)
                }
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

/// New harness straight into the room: host + agent pickers
/// reuse the new-session catalog (api.agents per host, tmux
/// hosts only), name/path/bot_name optional.
struct RoomCreateHarnessView: View {
    let api: APIClient
    let room: Room
    var onRosterChange: ([RoomMember]) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var hosts: [Host] = []
    @State private var hostId = "localhost"
    @State private var agents: [AgentInfo] = []
    @State private var agent = ""
    @State private var name = ""
    @State private var path = ""
    @State private var botName = ""
    @State private var role = "member"
    /// One idempotency key per create intent: retry with
    /// the same fields reuses it, changed fields mint new.
    @State private var intentKey = UUID().uuidString
    @State private var intentFingerprint = ""
    @State private var busy = false
    @State private var error: String?
    /// Generation guard: a slow catalog fetch for a
    /// previously picked host must not overwrite the
    /// current host's agent list (NewSessionView discipline).
    @State private var agentsGeneration = 0

    var body: some View {
        NavigationStack {
            Form {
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
                Section("Harness") {
                    Picker("Agent", selection: $agent) {
                        if agents.isEmpty {
                            Text("加载中…").tag("")
                        }
                        ForEach(agents) { info in
                            Text(info.displayName).tag(info.name)
                        }
                    }
                    TextField("名称（可选）", text: $name)
                        .autocorrectionDisabled()
                    TextField("工作目录（留空为默认）", text: $path)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    TextField("Bot 名（可选，建为 Bot）", text: $botName)
                        .autocorrectionDisabled()
                    Picker("角色", selection: $role) {
                        Text("member").tag("member")
                        Text("coordinator").tag("coordinator")
                        Text("observer").tag("observer")
                    }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("新建 harness 加入")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "创建中…" : "创建并加入") {
                        create()
                    }
                    .disabled(busy || agent.isEmpty)
                }
            }
            .task { await loadHosts() }
            .task(id: hostId) { await loadAgents() }
        }
    }

    private func loadHosts() async {
        let all = (try? await api.hosts(refresh: false)) ?? []
        hosts = all.filter {
            !$0.isMuseChatHost && $0.id != "dsh-gateway"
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
        agents = []
        agent = ""
        let resp = try? await api.agents(host: requested)
        guard generation == agentsGeneration,
              requested == hostId, !Task.isCancelled else { return }
        agents = resp?.agents ?? []
        agent = agents.first?.name ?? ""
        if resp == nil {
            error = "无法加载该主机的 agent 列表"
        }
    }

    private func create() {
        busy = true
        error = nil
        let fingerprint = [hostId, agent, name, path, botName,
                           role].joined(separator: "\u{1f}")
        if fingerprint != intentFingerprint {
            intentFingerprint = fingerprint
            intentKey = UUID().uuidString
        }
        let key = intentKey
        Task {
            defer { busy = false }
            do {
                _ = try await api.createRoomHarness(
                    id: room.id, agent: agent,
                    name: name.trimmingCharacters(
                        in: .whitespaces),
                    path: path.trimmingCharacters(
                        in: .whitespaces),
                    host: hostId,
                    botName: botName.trimmingCharacters(
                        in: .whitespaces),
                    role: role,
                    idempotencyKey: key)
                if let detail = try? await api.roomDetail(
                    id: room.id) {
                    onRosterChange(detail.members)
                }
                dismiss()
            } catch {
                self.error = error.localizedDescription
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
