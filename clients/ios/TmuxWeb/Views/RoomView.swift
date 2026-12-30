import SwiftUI
import UIKit

// Chatroom （聊天室） group surface: same spliced-canvas slot
// as pane Chat / structured Chat — the sidebar tap swaps it
// in place and slides the canvas, never a sheet. Members
// (harness panes, bots, the user) share one message stream;
// the server fans messages out and each member perceives
// the others through the roster + sender attribution.
//
// Performance shape mirrors DSHChatView: the draft lives in
// a ChatComposerModel only the composer child observes, the
// row list is an Equatable child, and the incremental poll
// (after_seq, only while this surface is alive) writes
// @State only when RoomLogic.mergeMessages says something
// actually changed.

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
    /// after_seq cursor: highest seq rendered (or the
    /// server's last_seq once an empty page confirms it).
    @State private var cursor = 0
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
            ScrollViewReader { proxy in
                ScrollView {
                    RoomRowsView(messages: messages,
                                 onReply: { replyTo = $0
                                     composer.requestFocus() },
                                 onMention: { mention($0) })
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
                             mentionOnly: room.mentionOnly,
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

    private var memberSubtitle: String {
        let count = members.isEmpty
            ? (room.memberCount ?? 0) : members.count
        var parts = ["\(count) 位成员"]
        if let topic = room.topic, !topic.isEmpty {
            parts.append(topic)
        }
        if room.mentionOnly { parts.append("仅 @ 响应") }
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
            // another client, mention_only flipped) rides a
            // slower cadence than the message stream.
            if tick % 5 == 0 { await refreshDetail() }
        }
    }

    private func loadInitial() async {
        await refreshDetail()
        do {
            var page = try await api.roomMessages(
                id: room.id, afterSeq: 0, limit: 100)
            apply(page)
            // after_seq=0 may page from the head; walk
            // forward (bounded) until the tail is reached,
            // the merge cap keeps only the rendered tail.
            var hops = 0
            while let lastSeq = page.lastSeq, cursor < lastSeq,
                  !page.messages.isEmpty, hops < 10,
                  !Task.isCancelled {
                hops += 1
                page = try await api.roomMessages(
                    id: room.id, afterSeq: cursor, limit: 100)
                apply(page)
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
            let page = try await api.roomMessages(
                id: room.id, afterSeq: cursor, limit: 100)
            apply(page)
        } catch {
            // Transient poll failures stay silent; the next
            // tick retries and the stream self-heals.
        }
    }

    private func apply(_ page: RoomMessagesResponse) {
        if let merged = RoomLogic.mergeMessages(
            current: messages, incoming: page.messages) {
            messages = merged
        }
        let seen = RoomLogic.lastSeq(of: page.messages)
        if seen > cursor {
            cursor = seen
        } else if page.messages.isEmpty,
                  let lastSeq = page.lastSeq, lastSeq > cursor {
            cursor = lastSeq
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
                    apply(RoomMessagesResponse(
                        messages: [message], lastSeq: message.seq))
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
    }

    let messages: [RoomMessage]
    var onReply: (RoomMessage) -> Void
    var onMention: (RoomMessage) -> Void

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
                    onReply: { onReply(message) },
                    onMention: { onMention(message) })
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
    }

    let message: RoomMessage
    var quoted: RoomMessage?
    var onReply: () -> Void
    var onMention: () -> Void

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
    let mentionOnly: Bool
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

    var body: some View {
        PerfProbe.body("room-composer")
        return ComposerShell(
            status: ComposerStatus(
                label: mentionOnly ? "聊天室 · 仅 @ 响应" : "聊天室"),
            onTap: { refocusComposer() }) {
            HStack(alignment: .bottom, spacing: 4) {
                TextField("发送消息，@成员 提及", text: $model.draft,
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
/// others), manual add of an existing pane/bot, create a new
/// harness straight into the room, and removal. Roster state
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
                        Label("添加成员（窗格 / Bot）",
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
            .task { await reload() }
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
            if busyRefs.contains(member.memberRef) {
                ProgressView().controlSize(.small)
            } else if !isSelf(member) {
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

    private func isSelf(_ member: RoomMember) -> Bool {
        ["user", "human", "owner"].contains(
            (member.kind ?? "").lowercased())
            || member.memberRef == room.ownerRef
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

/// Manual add: search-filtered picker over existing panes
/// and catalog bots (the sidebar search language: multi-term
/// AND). Candidates load only when the sheet opens — hosts
/// once, bot catalog per host — never on the chat surface.
struct RoomAddMemberView: View {
    let api: APIClient
    let room: Room
    let members: [RoomMember]
    var onRosterChange: ([RoomMember]) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var search = ""
    @State private var hosts: [Host] = []
    @State private var bots: [(host: Host, bot: BotInfo)] = []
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
                let botRows = filteredBots
                if !botRows.isEmpty {
                    Section("Bot") {
                        ForEach(Array(botRows.prefix(rowCap)
                                        .enumerated()),
                                id: \.offset) { _, row in
                            candidateRow(
                                title: row.bot.displayName,
                                meta: [row.host.displayName,
                                       row.bot.agent]
                                    .compactMap { $0 }
                                    .joined(separator: " · "),
                                target: row.target)
                        }
                        if botRows.count > rowCap {
                            Text("还有 \(botRows.count - rowCap) 个，搜索缩小范围")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                let paneRows = filteredPanes
                if !paneRows.isEmpty {
                    Section("窗格") {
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
                if loaded && botRows.isEmpty && paneRows.isEmpty {
                    Text(search.isEmpty ? "暂无可添加的成员"
                         : "没有匹配的成员")
                        .foregroundStyle(.secondary)
                }
            }
            .searchable(text: $search,
                        prompt: "搜索窗格 / Bot")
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
        if pane.isBot { parts.append("Bot") }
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

    private var filteredBots: [(host: Host, bot: BotInfo,
                                 target: String)] {
        bots.compactMap { entry in
            let target = RoomLogic.botTarget(
                host: entry.host.id, botId: entry.bot.id)
            let haystack = [entry.bot.displayName, entry.bot.id,
                            entry.bot.agent ?? "",
                            entry.host.displayName]
                .joined(separator: " ")
            return matches(haystack)
                ? (host: entry.host, bot: entry.bot, target: target)
                : nil
        }
    }

    private var filteredPanes: [(host: Host, pane: Pane)] {
        hosts.flatMap { host in
            (host.panes ?? []).compactMap {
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
            var found: [(host: Host, bot: BotInfo)] = []
            for host in hosts where !host.isMuseChatHost {
                if let catalog = try? await api.hostAgents(
                    host: host.id) {
                    found += catalog.bots.map {
                        (host: host, bot: $0)
                    }
                }
            }
            bots = found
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
                        in: .whitespaces))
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

/// Room settings: rename, topic, mention_only, and archive
/// (DELETE) behind a second confirmation. Saving PATCHes
/// name/topic plus the whole settings object with only
/// mention_only flipped, so unknown settings survive.
struct RoomSettingsView: View {
    let api: APIClient
    let room: Room
    var onSaved: (Room) -> Void
    var onArchived: () -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var name: String
    @State private var topic: String
    @State private var mentionOnly: Bool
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
        _mentionOnly = State(initialValue: room.mentionOnly)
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
                    Toggle("仅 @ 时响应", isOn: $mentionOnly)
                } footer: {
                    Text("开启后，成员只在被 @ 提及时才响应群消息；关闭则每条消息都会送达全体成员。")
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
        var settings = room.settings
        settings["mention_only"] = .bool(mentionOnly)
        let newName = name.trimmingCharacters(in: .whitespaces)
        let newTopic = topic.trimmingCharacters(in: .whitespaces)
        Task {
            defer { busy = false }
            do {
                try await api.updateRoom(
                    id: room.id, name: newName, topic: newTopic,
                    settings: settings)
                var saved = room
                saved.name = newName
                saved.topic = newTopic.isEmpty ? nil : newTopic
                saved.settings = settings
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
