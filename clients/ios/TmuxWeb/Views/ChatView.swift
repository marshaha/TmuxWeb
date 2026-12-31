import SwiftUI
import PhotosUI
import UniformTypeIdentifiers
import UIKit

/// Tools forwarded between PaneDetail and Chat: search/outline/
/// answer/models are handled inside Chat; files/git/share are
/// raised by Chat's composer + menu and handled by PaneDetail,
/// which owns those sheets.
enum ChatToolAction {
    case search, outline, answer, models, files, git, share,
         actions, handoff, diff, agents, approvals
}

struct ChatToolRequest: Equatable {
    let id = UUID()
    let action: ChatToolAction
}

/// Global frame of the horizontal chip rows above the composer
/// (suggestions / quick phrases / tools / attachments / model).
/// PaneDetail reads it to keep drags starting on those rows
/// from triggering the Chat|终端 mode swipe — dragging there
/// must only scroll the chip row.
struct ChipRowFrameKey: PreferenceKey {
    /// Individual row frames, not their union: the mini
    /// terminal key row sits far above the composer rows, and
    /// a union would swallow the whole Chat mode-swipe area.
    static var defaultValue: [CGRect] = []
    static func reduce(value: inout [CGRect],
                       nextValue: () -> [CGRect]) {
        value.append(contentsOf: nextValue())
    }
}

/// Real scroll metrics from the UIScrollView backing the
/// SwiftUI ScrollView. Sentinel-geometry reporting proved
/// unreliable in the field: user log msgs=58 had dist=nil
/// through every stepped repin attempt 0-3 (the 1pt
/// sentinel inside the LazyVStack never materialized, so
/// its preference never fired and scrollTo(sentinel) was a
/// no-op landing on blank). contentOffset/contentSize are
/// always real, and setting the offset directly cannot
/// miss. ScrollPosition is iOS 18+; target is 17.
final class ChatScrollBox {
    weak var scrollView: UIScrollView?

    /// Distance from the visible bottom to the content
    /// bottom; nil only before the bridge attaches.
    var distanceToBottom: CGFloat? {
        guard let sv = scrollView else { return nil }
        return sv.contentSize.height
            - (sv.contentOffset.y + sv.bounds.height
               - sv.adjustedContentInset.bottom)
    }

    @discardableResult
    func scrollToBottom(animated: Bool = false) -> Bool {
        guard let sv = scrollView else { return false }
        let y = max(-sv.adjustedContentInset.top,
                    sv.contentSize.height - sv.bounds.height
                        + sv.adjustedContentInset.bottom)
        sv.setContentOffset(CGPoint(x: sv.contentOffset.x, y: y),
                            animated: animated)
        return true
    }
}

/// Attaches to the enclosing UIScrollView and reports
/// offset/content-size changes via KVO (delegate belongs
/// to SwiftUI; KVO does not disturb it).
struct ChatScrollBridge: UIViewRepresentable {
    let box: ChatScrollBox
    let onMetrics: (CGFloat) -> Void

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> UIView {
        let view = UIView()
        view.isUserInteractionEnabled = false
        context.coordinator.onMetrics = onMetrics
        DispatchQueue.main.async {
            context.coordinator.attach(from: view, box: box)
        }
        return view
    }

    func updateUIView(_ view: UIView, context: Context) {
        context.coordinator.onMetrics = onMetrics
        if box.scrollView == nil {
            DispatchQueue.main.async {
                context.coordinator.attach(from: view, box: box)
            }
        }
    }

    final class Coordinator {
        var onMetrics: ((CGFloat) -> Void)?
        private var observations: [NSKeyValueObservation] = []
        private weak var attached: UIScrollView?

        func attach(from view: UIView, box: ChatScrollBox) {
            var current: UIView? = view.superview
            while let v = current, !(v is UIScrollView) {
                current = v.superview
            }
            guard let sv = current as? UIScrollView,
                  attached !== sv else { return }
            attached = sv
            box.scrollView = sv
            observations = [
                sv.observe(\.contentOffset, options: [.new]) {
                    [weak self] sv, _ in self?.report(sv)
                },
                sv.observe(\.contentSize, options: [.new]) {
                    [weak self] sv, _ in self?.report(sv)
                },
            ]
            report(sv)
        }

        private func report(_ sv: UIScrollView) {
            let dist = sv.contentSize.height
                - (sv.contentOffset.y + sv.bounds.height
                   - sv.adjustedContentInset.bottom)
            DispatchQueue.main.async { [weak self] in
                self?.onMetrics?(dist)
            }
        }
    }
}

extension View {
    func reportChipRowFrame() -> some View {
        background {
            GeometryReader { geo in
                Color.clear.preference(
                    key: ChipRowFrameKey.self,
                    value: [geo.frame(in: .global)])
            }
        }
    }
}

final class VisibleMessageBox {
    var ids: Set<String> = []
    var draftSaveWork: DispatchWorkItem?
}

struct ChatView: View {
    let client: APIClient
    let pane: Pane
    /// Compact-width immersive mode: no own toolbar (tools live in
    /// PaneDetail's single … menu) and no model chip row.
    var immersive = false
    @Binding var toolRequest: ChatToolRequest?

    /// Cold start: seed the last cached transcript tail (7d TTL) so
    /// the chat paints before the first long-poll returns. The poll
    /// starts with no signature, so the server answers in full and
    /// replaces this wholesale.
    init(client: APIClient, pane: Pane, immersive: Bool = false,
         toolRequest: Binding<ChatToolRequest?> = .constant(nil)) {
        self.client = client
        self.pane = pane
        self.immersive = immersive
        _toolRequest = toolRequest
        let cached = OfflineCache.cachedTranscript(
            identity: Self.cacheIdentity(client: client,
                                         pane: pane,
                                         session: nil))
        _messages = State(initialValue: cached?.messages ?? [])
        _hasMore = State(initialValue: cached?.hasMore ?? false)
        _beforeCursor = State(initialValue: cached?.beforeCursor)
        _transcriptSessionId = State(initialValue: cached?.sessionId)
        _providerName = State(initialValue: cached?.provider)
        _modelName = State(initialValue: cached?.model)
        _skills = State(initialValue: OfflineCache.cachedSkills(paneId: pane.id)?.allSuggestions ?? [])
        _translateStore = StateObject(wrappedValue: TranslationStore(api: client))
    }

    /// Explicit cache identity: profile/server scope the
    /// file; host/pane/native-session + reuse fingerprint
    /// validate seeds and gate writes.
    static func cacheIdentity(
        client: APIClient, pane: Pane,
        session: String?) -> OfflineCache.TranscriptIdentity {
        OfflineCache.TranscriptIdentity(
            profileId: client.config.profileId,
            server: client.config.baseURL.absoluteString,
            hostId: pane.hostId ?? "",
            paneId: pane.id,
            sessionId: session,
            fingerprint: [
                "host": pane.hostId ?? "",
                "panePid": pane.panePid ?? "",
                "tmuxSession": pane.session ?? "",
                "window": pane.window ?? "",
                "command": pane.command ?? "",
                "provider": pane.provider ?? "",
                "nativeSession": session ?? "",
            ])
    }

    private func cacheIdentity(
        session: String?) -> OfflineCache.TranscriptIdentity {
        Self.cacheIdentity(client: client, pane: pane,
                           session: session)
    }

    @State private var messages: [ChatMessage] = []
    /// Bumped on session rotation and baseline resets:
    /// any poll/loadEarlier completion minted under an
    /// older generation is discarded before state writes.
    @State private var transcriptGeneration = 0
    @State private var liveTailLanded = false
    @State private var toolSteps: ToolSteps?
    @State private var toolStepsExpanded = false
    @State private var signature: String?
    @State private var waiting = false
    /// This pane's row from the shared status sweep; the
    /// activity judgement lives on PaneStatus (Models.swift)
    /// so sidebar and Chat can never disagree again.
    @State private var paneStatus: PaneStatus?
    private var activity: PaneActivity {
        paneStatus?.activity(transcriptWaiting: waiting,
                             provider: providerName)
            ?? .unresolved(transcriptWaiting: waiting)
    }
    private var agentWorking: Bool { activity.isWorking }
    @State private var draft = ""
    @State private var error: String?
    /// New harness session with no messages yet (web 0.104.0
    /// transcript notice): show the 开始提问 guide instead of
    /// a red 409 error. Read failures stay separate errors.
    @State private var emptySession = false
    @State private var sending = false
    @State private var queueItems: [QueueItem] = []
    @State private var showAnswer = false
    @State private var museApprovals: [MuseApproval] = []
    @State private var approvalBusy = false
    @StateObject private var translateStore: TranslationStore
    /// 0.118 direct-translate jobs live outside the view so a
    /// failed bubble survives pane switches for resend/remove
    /// (web pendingMessages); it publishes only on direct
    /// status transitions, never per keystroke.
    @ObservedObject private var directStore = DirectSendStore.shared
    @State private var showTranslateOptions = false
    @State private var translatePreview: TranslatePreviewItem?
    @State private var replyTranslations: [String: String] = [:]
    @State private var replyTranslationSources: [String: String] = [:]
    @State private var replyTranslationHidden: Set<String> = []
    @State private var translatingReplies: Set<String> = []
    @State private var originalsByMessage: [String: String] = [:]
    /// Revision/title of the last auto-presented question, so
    /// dismissing the sheet does not immediately reopen it; a new
    /// question (different key) presents again.
    @State private var presentedKey: String?

    // Composer attachments (uploaded at send time).
    @State private var attachments: [PendingAttachment] = []
    @State private var showFileImporter = false
    @State private var showPhotoPicker = false
    @State private var showComposerTools = false
    @State private var showPlusMenu = false
    @State private var photoItems: [PhotosPickerItem] = []
    @State private var showCamera = false
    @State private var showVideoPicker = false
    @State private var videoItems: [PhotosPickerItem] = []
    @State private var editItem: EditImageItem?

    // Skills / quick phrases / @-delegation.
    @State private var skills: [String] = []
    @State private var skillsLoaded = false
    @State private var showQuick = false
    @State private var delegatePanes: [Pane] = []
    @State private var delegateTarget: Pane?

    // In-chat search + outline.
    @State private var showSearch = false
    @State private var searchQuery = ""
    @State private var searchCursor = 0
    @State private var showOutline = false
    @State private var scrollRequest: String?

    // Optimistic bubbles + resend state machine.
    @State private var optimistic: [OptimisticMessage] = []
    @State private var consumedRealIds: Set<String> = []
    /// Widget-tap optimistic 生成中 override (0.178): bubble
    /// ids still holding it. Transcript `waiting` only flips
    /// once history sync sees the incomplete reply (seconds
    /// later, or never if it lands complete), and every poll
    /// overwrites it -- so the capsule needs this local
    /// bridge. Clears when a poll reports waiting (server
    /// owns it), a new assistant message lands, on failure,
    /// or at the safety expiry; never on waiting=false.
    @State private var widgetGenerating: Set<UUID> = []
    @State private var widgetGeneratingSince: Date?
    @State private var widgetBaselineAssistantIds: Set<String>?
    private var widgetOptimisticRunning: Bool {
        !widgetGenerating.isEmpty
    }

    /// Local optimistic bubbles merged with this pane's
    /// direct-translate bubbles in submission order (web's
    /// single pendingMessages map). Both lists are tiny.
    private var directBubbleCount: Int {
        directStore.bubblesByPane[pane.id]?.count ?? 0
    }
    private var displayedOptimistic: [OptimisticMessage] {
        let direct = directStore.bubbles(paneId: pane.id)
        if direct.isEmpty { return optimistic }
        if optimistic.isEmpty { return direct }
        return (optimistic + direct)
            .sorted { $0.createdAt < $1.createdAt }
    }

    // History paging / scroll anchoring. Live reads are
    // always the 40-row windowed tail; earlier pages use
    // the server before_cursor (0.231.2 contract).
    @State private var beforeCursor: String?
    @State private var hasMore = false
    @State private var loadingEarlier = false
    /// Anchor being restored after load-earlier; while set,
    /// count changes must not scroll to bottom.
    @State private var restoringAnchor: String?
    @State private var atBottom = true
    /// Intent to stay on the latest message, separate from
    /// the sentinel's momentary visibility: layout changes
    /// (keyboard, rotation, tail expansion, error banner)
    /// re-pin only while pinned; a user drag toward history
    /// unpins. Pill shows only when neither pinned nor
    /// geometrically at the bottom.
    @State private var pinnedToBottom = true
    /// Sentinel maxY minus viewport height (about -10 at
    /// rest on the bottom); nil while dematerialized.
    @State private var bottomDistance: CGFloat?
    @State private var repinGeneration = 0
    @State private var scrollBox = ChatScrollBox()
    /// Blank-screen self-check: message rows currently
    /// materialized/on screen. msgs>0 with zero visible
    /// sustained = the UI knows it shows nothing.
    // Plain box, not @State: onAppear/onDisappear writes during
    // scroll must not invalidate the whole Chat body; only the
    // blank watchdog reads it.
    @State private var visibleBox = VisibleMessageBox()
    @State private var blankSince: Date?
    @State private var blankRecoveries = 0
    @State private var renderGeneration = 0
    @State private var showBlankHint = false
    /// Non-lazy tail window: only the latest N messages
    /// render, in a plain VStack, so every rendered row
    /// is materialized and contentSize is real — no
    /// LazyVStack height estimation to land the offset
    /// past the content end on enter/switch/rotate
    /// (ui40/ui41 blank, manual swipe revealed content).
    /// 加载更早 expands the window; search shows all.
    @State private var tailWindow = 24
    private var displayedMessages: [ChatMessage] {
        if showSearch || tailWindow >= messages.count {
            return messages
        }
        return Array(messages.suffix(tailWindow))
    }
    // Bottom positioning: defaultScrollAnchor(.bottom)
    // materializes the bottom first; scrollTo(sentinel)
    // alone on an unmaterialized LazyVStack bottom is a
    // no-op (user log 0.108.10 dist=nil through every
    // repin). ScrollPosition(edge:) would be cleaner but
    // is iOS 18+; deployment target is 17.
    /// Tracked from keyboard notifications so refocus can
    /// tell "focused and keyboard up" (no-op) from "focused
    /// but keyboard resigned" (needs the toggle).
    @State private var keyboardVisible = false
    /// Focus ownership: composerFocused (FocusState) is the
    /// single truth. Nothing resigns the UIKit first
    /// responder behind its back (no global sendAction), and
    /// refocus never toggles false->true: toggling during
    /// the keyboard raise animation is what left the IME
    /// window allocated-but-blank (white keyboard area,
    /// cursor blinking, safe area reserved).
    @State private var focusState = FocusCoverState()
    @State private var wakeTiming = WakeTiming()
    /// Cover state, single truth (0.143, settings-over-
    /// sidebar log): depth of external surfaces currently
    /// covering this Chat (sidebar, page cover, plus
    /// sheet). resignComposerForCover is the only writer
    /// that raises it, restoreComposerAfterCover the only
    /// one that lowers it; while > 0 no path may focus
    /// the composer — entry onAppear used to bypass the
    /// cover state and raise the IME over the settings
    /// page. Depth, not a Bool: sidebar -> settings is
    /// two covers, and closing settings must not uncover
    /// the still-open sidebar.
    @State private var entryFocusGeneration = 0
    /// Entry auto-focus is scheduled but has not landed
    /// yet; a cover/background landing in that window
    /// inherits the intent instead of dropping it.
    @State private var lastViewportHeight: CGFloat = 0
    @State private var unseenCount = 0
    @State private var lastSeenCount = 0

    // Transcript metadata: progress line + model chip.
    @State private var providerName: String?
    @State private var modelName: String?
    @State private var waitingSince: Date?
    @State private var openQuestions: [OpenQuestion] = []
    @State private var catalog: ModelCatalog?
    @State private var showModels = false

    // Mini terminal preview (Web #live-tail): always present
    // in Chat, collapsed by default, polls only while expanded.
    @State private var tailText = ""
    @State private var tailExpanded = false
    @State private var tailError: String?
    @State private var tailKeyQueue: [String] = []
    @State private var tailKeySending = false

    // Shell-chat (Web 0.109.0): plain shell panes render the
    // capture as command/output chat; screenStatus mirrors
    // Web screenStatus （已同步/画面有更新/画面暂无变化/重连中…).
    @State private var shellCapture = ""
    @State private var shellCursor: ShellCursor?
    @State private var shellPasswordLocked = false
    @State private var screenStatus = ""
    @State private var screenChangedAt: Date?
    private var isShellChatPane: Bool {
        ShellChat.isCaptureCommand(pane.command)
            && (pane.provider ?? "").isEmpty && messages.isEmpty
    }

    // Native (Kimi screen) queue.
    @State private var nativeQueue: NativeQueue?

    // Relay sender ledger woven into the timeline.
    @State private var relayCalls: [RelayCall] = []
    /// Status-only outbound snapshot (Web outboundSnapshot),
    /// merged into the timeline by RelayTimeline.merge.
    @State private var outboundCalls: [RelayCall] = []
    @State private var unplacedExpanded = false
    @State private var relayRevision = ""
    @State private var transcriptSessionId: String?
    @State private var relayLedgerKey = ""
    /// Account+pane+native-session scope for relay state.
    /// A scope change invalidates calls and the disclosure
    /// and bumps the generation so delayed sweep/ledger
    /// responses from the old scope are discarded.
    @State private var relayGate = RelayScopeGate()
    private var relayScope: String {
        "\(client.config.profileId)|\(client.config.baseURL.absoluteString)"
            + "|\(pane.id)|\(transcriptSessionId ?? "")"
    }
    /// Combined visible rows (timeline + ledger + unplaced
    /// + pending) stay within RelayTimeline.visibleLimit.
    /// Computed outside `body`: the generic merge inside the
    /// view builder pushed ChatView past the compiler's
    /// type-check budget.
    private var relayMerged: (items: [ChatTimelineItem],
                              unplaced: [RelayCall],
                              pending: [OptimisticMessage]) {
        let pending = Array(displayedOptimistic.suffix(
            RelayTimeline.visibleLimit))
        let merged = RelayTimeline.merge(
            messages: displayedMessages, history: relayCalls,
            outbound: outboundCalls, pendingCount: pending.count)
        return (merged.items, merged.unplaced, pending)
    }
    private func syncRelayScope() {
        guard relayGate.enter(relayScope) else { return }
        if !relayCalls.isEmpty { relayCalls = [] }
        if !outboundCalls.isEmpty { outboundCalls = [] }
        if unplacedExpanded { unplacedExpanded = false }
        relayRevision = ""
        relayLedgerKey = ""
    }

    /// Frames of horizontal chip/key rows, so double-tap
    /// scroll zones never fire from those interactive rows.
    @State private var chipRowFrames: [CGRect] = []
    @FocusState private var composerFocused: Bool
    @Environment(\.scenePhase) private var scenePhase
    /// Muse-style background handling: leaving the
    /// foreground while editing resigns the composer first
    /// (remembering the cursor), returning re-raises the
    /// IME; leaving while not editing returns still not
    /// editing. Set only on the active->inactive edge.
    /// Single-restore state machine (0.108.15, foreground
    /// IME flash 必现): exactly one scheduled restore per
    /// backgrounding, identified by generation. Extra
    /// scenePhase flaps around foregrounding (keyboard
    /// window, app-switcher dismissal) must neither
    /// schedule a second restore nor resign the one that
    /// just raised — the old else-branch resigned on any
    /// later active transition, and refocusComposer's
    /// toggle could fire between focus=true and willShow.
    /// A restore closure is in flight. resumeComposerOn-
    /// Foreground itself is consumed only when the restore
    /// truly fires (0.143): consuming at schedule time
    /// lost it whenever the fire landed in the background.
    @State private var savedComposerCursor: Int?
    @State private var pasteboardHasImage = false

    private var draftKey: String { "draft-\(pane.id)" }

    /// Re-activate the composer. Setting an already-true
    /// FocusState is a no-op when the system resigned first
    /// responder (send tap, sheet, generation completing), so
    /// toggle through false on the next runloop turn.
    /// The live UIKit text input behind the SwiftUI
    /// composer, for cursor capture/restore across
    /// backgrounding (SwiftUI TextField on iOS 17 exposes
    /// no selection API).
    private func currentTextInput() -> UITextInput? {
        func search(_ view: UIView) -> UITextInput? {
            if view.isFirstResponder,
               let input = view as? UITextInput {
                return input
            }
            for sub in view.subviews {
                if let found = search(sub) { return found }
            }
            return nil
        }
        for scene in UIApplication.shared.connectedScenes {
            guard let windowScene = scene as? UIWindowScene
            else { continue }
            for window in windowScene.windows {
                if let found = search(window) { return found }
            }
        }
        return nil
    }

    private func captureComposerCursor() -> Int? {
        guard let input = currentTextInput(),
              let range = input.selectedTextRange
        else { return nil }
        return input.offset(from: input.beginningOfDocument,
                            to: range.start)
    }

    private func restoreComposerCursor() {
        guard let saved = savedComposerCursor,
              let input = currentTextInput() else { return }
        let clamped = min(max(saved, 0), draft.utf16.count)
        guard let pos = input.position(
            from: input.beginningOfDocument, offset: clamped),
              let range = input.textRange(from: pos, to: pos)
        else { return }
        input.selectedTextRange = range
        AppLog.log("keyboard", "cursor-restored pane=\(pane.id) "
                   + "offset=\(clamped) draftLen=\(draft.count)")
    }

    @discardableResult
    private func refocusComposer() -> Bool {
        // Transition rules live in FocusCoverState
        // (tested); applicationState is authoritative,
        // not the scenePhase closure (0.142 log).
        let decision = focusState.refocusDecision(
            focused: composerFocused,
            app: AppActivity(applicationStateRaw:
                UIApplication.shared.applicationState.rawValue))
        switch decision {
        case .alreadyFocused:
            return true
        case .blockedCovered:
            AppLog.log("keyboard", "covered-block pane=\(pane.id) "
                       + "depth=\(focusState.coverDepth)")
            return false
        case .blockedNotActive:
            AppLog.log("keyboard", "refocus-blocked pane=\(pane.id) "
                       + "appState="
                       + "\(UIApplication.shared.applicationState.rawValue) "
                       + "scenePhase=\(scenePhase)")
            return false
        case .blockedRestorePending:
            return false
        case .blockedKeyboardHiding:
            AppLog.log("keyboard", "refocus-blocked pane=\(pane.id) "
                       + "reason=keyboard-hiding")
            return false
        case .focus:
            composerFocused = true
            return true
        }
    }

    private func cancelPendingRestore(reason: String) {
        guard focusState.cancelPendingRestore() else { return }
        AppLog.log("keyboard", "restore-cancelled pane=\(pane.id) "
                   + "gen=\(focusState.restoreGeneration) reason=\(reason) "
                   + "appState="
                   + "\(UIApplication.shared.applicationState.rawValue)")
    }

    /// External surfaces ask the owner to resign instead
    /// of broadcasting resignFirstResponder.
    private func resignComposerForCover(surface: String? = nil) {
        entryFocusGeneration += 1
        if let surface {
            focusState.coverResign(surface: surface,
                                   focused: composerFocused)
        } else {
            focusState.coverResign(focused: composerFocused)
        }
        if composerFocused { composerFocused = false }
        AppLog.log("keyboard", "cover-resign pane=\(pane.id) "
                   + "resume=\(focusState.resumeAfterCover) "
                   + "depth=\(focusState.coverDepth)")
    }

    private func restoreComposerAfterCover(surface: String? = nil) {
        let decision = surface.map {
            focusState.coverRestore(surface: $0)
        } ?? focusState.coverRestore()
        switch decision {
        case .deferredStillCovered:
            AppLog.log("keyboard", "covered-block pane=\(pane.id) "
                       + "depth=\(focusState.coverDepth) restore-deferred")
        case .nothingToRestore:
            return
        case .restoreNow:
            AppLog.log("keyboard", "cover-restore pane=\(pane.id)")
            if refocusComposer() {
                focusState.consumeCoverResume()
            }
        }
    }

    /// Sentinel within this many points of the viewport
    /// bottom counts as at the bottom (bottom padding is
    /// 10; the slack absorbs tail-card height settling).
    private static let bottomThreshold: CGFloat = 48

    /// Programmatic return to the latest message: pin
    /// intent first (pill hides immediately), then set the
    /// backing UIScrollView's contentOffset to the real
    /// content bottom after each layout settle. Direct
    /// offset cannot miss the way scrollTo(sentinel) did
    /// when the sentinel never materialized (msgs=58 log:
    /// dist=nil through every stepped attempt). As lazy
    /// rows materialize near the bottom contentSize grows,
    /// so each delayed pass re-reads it and re-seats.
    private func repinToLatest(proxy: ScrollViewProxy,
                               delays: [Double]) {
        AppLog.log("scroll", "repin pane=\(pane.id) msgs=\(messages.count) "
                   + "dist=\(scrollBox.distanceToBottom.map { String(Int($0)) } ?? "nil") "
                   + "delays=\(delays)")
        pinnedToBottom = true
        atBottom = true
        unseenCount = 0
        repinGeneration += 1
        let generation = repinGeneration
        for delay in delays {
            DispatchQueue.main.asyncAfter(
                deadline: .now() + delay) {
                guard generation == repinGeneration,
                      pinnedToBottom else { return }
                if !scrollBox.scrollToBottom() {
                    // Bridge not attached yet (first frames):
                    // fall back to the last message id.
                    if let last = messages.last?.id {
                        proxy.scrollTo(last, anchor: .bottom)
                    }
                }
            }
        }
        verifyRepin(proxy: proxy, generation: generation,
                    attempt: 0,
                    after: (delays.max() ?? 0) + 0.6)
    }

    /// Verify with measured distance, not sentinel
    /// geometry. Still far: re-seat the offset (content
    /// may have grown as rows materialized). Only after
    /// retries give up and unpin so 回到最新 reappears.
    private func verifyRepin(proxy: ScrollViewProxy,
                             generation: Int, attempt: Int,
                             after delay: Double) {
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
            guard pinnedToBottom, generation == repinGeneration
            else { return }
            let dist = scrollBox.distanceToBottom
            AppLog.log("scroll", "repin-sample pane=\(pane.id) "
                       + "msgs=\(messages.count) attempt=\(attempt) "
                       + "dist=\(dist.map { String(Int($0)) } ?? "nil")")
            // Negative-large dist = offset past the real
            // content end (LazyVStack estimated contentSize
            // overshoot): blank viewport, not success.
            if let dist, dist >= -80, dist <= 240 { return }
            if attempt >= 3 {
                AppLog.log("scroll", "repin-verify-fail pane=\(pane.id) "
                           + "msgs=\(messages.count) dist="
                           + "\(dist.map { String(Int($0)) } ?? "nil")"
                           + " -> unpin, pill shows")
                pinnedToBottom = false
                return
            }
            if !scrollBox.scrollToBottom(),
               let last = messages.last?.id {
                proxy.scrollTo(last, anchor: .bottom)
            }
            verifyRepin(proxy: proxy, generation: generation,
                        attempt: attempt + 1, after: 0.5)
        }
    }

    /// Measured distance from the scroll bridge. Updates
    /// atBottom/pill state; while pinned, content growth
    /// (streaming, tail expansion, keyboard inset) that
    /// leaves us short of the bottom re-seats the offset
    /// directly instead of scheduling another repin storm.
    private func handleScrollMetrics(_ distance: CGFloat) {
        if bottomDistance == nil {
            AppLog.log("scroll", "dist nil->\(Int(distance)) "
                       + "pane=\(pane.id) msgs=\(messages.count) "
                       + "pinned=\(pinnedToBottom)")
        }
        if bottomDistance == nil
            || abs(distance - (bottomDistance ?? 0)) > 8 {
            bottomDistance = distance
        }
        let nowAtBottom = distance <= Self.bottomThreshold
        if nowAtBottom != atBottom {
            AppLog.log("scroll", "atBottom=\(nowAtBottom) "
                       + "pane=\(pane.id) msgs=\(messages.count) "
                       + "dist=\(Int(distance)) pinned=\(pinnedToBottom)")
            if nowAtBottom {
                unseenCount = 0
                pinnedToBottom = true
            }
            atBottom = nowAtBottom
        }
        if distance < -80,
           scrollBox.scrollView?.isDragging != true {
            // Offset sits past the real content end:
            // estimated contentSize shrank after tail rows
            // materialized, leaving a blank viewport
            // (carryseed ui40: enter chat black, swipe
            // reveals latest). Clamp back to the true
            // bottom immediately, pinned or not.
            AppLog.log("scroll", "clamp-past-bottom "
                       + "pane=\(pane.id) dist=\(Int(distance)) "
                       + "msgs=\(messages.count)")
            scrollBox.scrollToBottom()
        } else if pinnedToBottom,
                  distance > Self.bottomThreshold,
                  !showSearch, restoringAnchor == nil,
                  scrollBox.scrollView?.isDragging != true {
            scrollBox.scrollToBottom()
        }
    }

    /// Self-check loop: messages exist but none visible
    /// for >1.2s while foregrounded = blank screen.
    /// Escalate recovery: clamp offset to true bottom,
    /// scrollTo last message, then force re-render of
    /// the stack. Every step logged for one-tap feedback.
    private func blankWatchdog(proxy: ScrollViewProxy) async {
        while !Task.isCancelled {
            try? await Task.sleep(for: .milliseconds(500))
            guard scenePhase == .active, !messages.isEmpty,
                  lastViewportHeight >= 80 || lastViewportHeight == 0
            else { blankSince = nil; continue }
            if !visibleBox.ids.isEmpty {
                if blankSince != nil {
                    AppLog.log("blank", "recovered pane=\(pane.id) "
                               + "visible=\(visibleBox.ids.count) "
                               + "msgs=\(messages.count) "
                               + "recoveries=\(blankRecoveries)")
                }
                blankSince = nil
                blankRecoveries = 0
                continue
            }
            if blankSince == nil {
                blankSince = Date()
                continue
            }
            guard Date().timeIntervalSince(blankSince!) > 1.2
            else { continue }
            blankRecoveries += 1
            AppLog.log("blank", "detected pane=\(pane.id) "
                       + "msgs=\(messages.count) visible=0 "
                       + "dist=\(scrollBox.distanceToBottom.map { String(Int($0)) } ?? "nil") "
                       + "attempt=\(blankRecoveries)")
            showBlankHint = true
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) {
                showBlankHint = false
            }
            switch blankRecoveries {
            case 1:
                if !scrollBox.scrollToBottom(),
                   let last = messages.last?.id {
                    proxy.scrollTo(last, anchor: .bottom)
                }
            case 2:
                if let last = messages.last?.id {
                    proxy.scrollTo(last, anchor: .bottom)
                }
                scrollBox.scrollToBottom()
            default:
                renderGeneration += 1
                blankRecoveries = 0
                DispatchQueue.main.asyncAfter(
                    deadline: .now() + 0.3) {
                    scrollBox.scrollToBottom()
                }
            }
            blankSince = Date()
        }
    }

    /// Transcript rows (messages + relay ledger + unplaced
    /// receipts + pending bubbles). Split out of `body`:
    /// the whole-body expression exceeded the compiler's
    /// type-check budget once the relay merge joined it.
    @ViewBuilder
    private var timelineRows: some View {
        let hitIds = searchHitIds
        let pieces = searchPieces
        let currentHit = currentSearchHitId
        let relayMerged = self.relayMerged
        ForEach(relayMerged.items) { item in
            switch item {
            case .message(let message):
                MessageRow(client: client, pane: pane, message: message,
                           highlighted: hitIds.contains(message.id),
                           highlightPieces: hitIds.contains(message.id)
                               ? pieces : [],
                           highlightStrong: message.id == currentHit,
                           onEdit: { draft = $0 },
                           onQuote: { insertQuote($0) },
                           translation: replyTranslations[message.id],
                           translationSource: replyTranslationSources[message.id],
                           translationHidden: replyTranslationHidden.contains(message.id),
                           translationBusy: translatingReplies.contains(message.id),
                           translationView: translateEffective.view,
                           sentOriginal: originalsByMessage[message.id],
                           sentView: translateEffective.sentView,
                           showTranslateButton: translateStore.isEnabled && isTranslatablePane && !translateEffective.incomingDisabled,
                           onTranslate: { toggleReplyTranslation(message) },
                           onWidgetTap: { widgetTap(text: $0) },
                           onWidgetSuccess: {
                               widgetTapSucceeded(token: $0)
                           },
                           onWidgetFailure: {
                               widgetTapFailed(token: $0,
                                               message: $1)
                           })
                    // Typing mutates `draft` on this
                    // view, re-running body per
                    // keystroke; equatable rows skip
                    // re-rendering unchanged messages
                    // (Markdown + UITextView blocks).
                    .equatable()
                    .id(message.id)
                    .onAppear {
                        visibleBox.ids.insert(message.id)
                    }
                    .onDisappear {
                        visibleBox.ids.remove(message.id)
                    }
            case .relay(let call):
                RelayLedgerCard(client: client, pane: pane, call: call)
                    .id(item.id)
            }
        }
        if !relayMerged.unplaced.isEmpty {
            let waiting = relayMerged.unplaced
                .filter(RelayTimeline.awaiting).count
            DisclosureGroup(
                isExpanded: $unplacedExpanded) {
                ForEach(relayMerged.unplaced) { call in
                    RelayLedgerCard(client: client,
                                    pane: pane, call: call)
                        .id("unplaced:\(call.id)")
                }
            } label: {
                Text("其他协作记录 · \(relayMerged.unplaced.count)"
                     + (waiting > 0 ? " · \(waiting) 待处理" : ""))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
            }
            .padding(.horizontal, 12)
        }
        ForEach(relayMerged.pending) { bubble in
            OptimisticRow(
                bubble: bubble,
                onResend: { resendBubble(bubble) },
                onRemove: bubble.direct == nil ? nil : {
                    directStore.remove(
                        paneId: pane.id, id: bubble.id)
                })
            .id(bubble.id.uuidString)
        }
    }

    /// Scroll content split from `body` modifier chain:
    /// one expression for both exceeded the compiler
    /// type-check budget (also on main).
    private var chatScroll: some View {
        ScrollViewReader { proxy in
            VStack(spacing: 0) {
                if showSearch { searchBar(proxy: proxy) }
                GeometryReader { geo in
                ZStack(alignment: .bottomTrailing) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        Color.clear.frame(height: 1)
                            .id("chat-top")
                        if hasMore || tailWindow < messages.count {
                            Button(loadingEarlier ? "加载中…"
                                   : (messages.count >= TailSwitchLogic.maxLimit
                                      && tailWindow >= messages.count
                                      ? "只保留最近 \(TailSwitchLogic.maxLimit) 条"
                                      : "加载更早消息")) {
                                if tailWindow < messages.count {
                                    // Reveal already-loaded
                                    // history first, anchored
                                    // on the current first row.
                                    let anchor = displayedMessages.first?.id
                                    restoringAnchor = anchor
                                    tailWindow += 40
                                    if let anchor {
                                        DispatchQueue.main.asyncAfter(
                                            deadline: .now() + 0.1) {
                                            proxy.scrollTo(anchor,
                                                           anchor: .top)
                                            restoringAnchor = nil
                                        }
                                    } else {
                                        restoringAnchor = nil
                                    }
                                } else {
                                    Task { await loadEarlier(proxy: proxy) }
                                }
                            }
                            .font(.caption)
                            .disabled(loadingEarlier
                                      || (messages.count >= TailSwitchLogic.maxLimit
                                          && tailWindow >= messages.count))
                            .frame(maxWidth: .infinity)
                        }
                        timelineRows
                        ForEach(openQuestions) { question in
                            HStack(alignment: .top, spacing: 6) {
                                Image(systemName: "questionmark.circle")
                                    .foregroundStyle(.orange)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("待回答").font(.caption2.weight(.semibold))
                                        .foregroundStyle(.orange)
                                    Text(question.text ?? "").font(.caption)
                                }
                                Spacer()
                            }
                            .padding(10)
                            .background(Color.orange.opacity(0.08),
                                        in: RoundedRectangle(cornerRadius: 10))
                        }
                        // 0.102.0: one activity card at the tail of
                        // the latest turn only; sending the next
                        // message (optimistic) removes it at once.
                        if displayedOptimistic.isEmpty, let steps = toolSteps,
                           let items = steps.items, !items.isEmpty,
                           steps.anchor == messages.last(where: {
                               $0.role == "user" })?.id {
                            toolStepsCard(steps)
                        }
                        if isShellChatPane {
                            ShellChatView(
                                command: pane.command,
                                capture: shellCapture,
                                cursor: shellCursor,
                                onAnswer: { question, answer in
                                    try await client.shellAnswer(
                                        pane: pane,
                                        observed: question.id,
                                        answer: answer)
                                },
                                onQuote: { insertQuote($0) })
                            .equatable()
                        }
                        if pane.hasTerminal {
                            LiveTailView(
                                text: tailText,
                                expanded: $tailExpanded,
                                sending: tailKeySending,
                                error: tailError,
                                onKey: { enqueueTailKey($0) })
                        }
                        Color.clear.frame(height: 1)
                            .id("chat-bottom")
                    }
                    .padding(.horizontal, 18)
                    .padding(.top, 14)
                    .padding(.bottom, 2)
                    // Inside the scroll content so the
                    // bridge's superview chain reaches the
                    // backing UIScrollView.
                    .background {
                        ChatScrollBridge(box: scrollBox) { distance in
                            handleScrollMetrics(distance)
                        }
                    }
                    .id(renderGeneration)
                }
                .defaultScrollAnchor(.bottom)
                // Entering any chat lands on the latest
                // message; distance/atBottom and re-seating
                // come from the backing UIScrollView's real
                // contentOffset/contentSize via the bridge,
                // not sentinel geometry (msgs=58 log: dist
                // nil through every repin attempt).
                .onAppear {
                    AppLog.log("chat", "appear pane=\(pane.id) "
                               + "msgs=\(messages.count) pinned=\(pinnedToBottom) "
                               + "viewportH=\(Int(geo.size.height))")
                    if pinnedToBottom {
                        repinToLatest(proxy: proxy,
                                      delays: [0.0, 0.15, 0.45])
                    }
                }
                .task { await blankWatchdog(proxy: proxy) }
                .onReceive(NotificationCenter.default.publisher(
                    for: UIResponder.keyboardWillShowNotification)) { note in
                    let h = (note.userInfo?[
                        UIResponder.keyboardFrameEndUserInfoKey]
                        as? CGRect)?.height ?? -1
                    keyboardVisible = true
                    wakeTiming.markWillShow(CFAbsoluteTimeGetCurrent())
                    AppLog.log("keyboard", "willShow pane=\(pane.id) fr=\(currentTextInput() != nil) focused=\(composerFocused) "
                               + "kbH=\(Int(h)) msgs=\(messages.count) "
                               + "pinned=\(pinnedToBottom) "
                               + "dist=\(bottomDistance.map { String(Int($0)) } ?? "nil")")
                }
                .onReceive(NotificationCenter.default.publisher(
                    for: UIResponder.keyboardDidShowNotification)) { note in
                    let h = (note.userInfo?[
                        UIResponder.keyboardFrameEndUserInfoKey]
                        as? CGRect)?.height ?? -1
                    AppLog.log("keyboard", "didShow pane=\(pane.id) kbH=\(Int(h)) fr=\(currentTextInput() != nil) focused=\(composerFocused)")
                    if let wake = wakeTiming.summary(
                        didShowAt: CFAbsoluteTimeGetCurrent()) {
                        AppLog.log("keyboard",
                                   "wake pane=\(pane.id) \(wake)")
                    }
                }
                .onReceive(NotificationCenter.default.publisher(
                    for: UIResponder.keyboardWillHideNotification)) { _ in
                    keyboardVisible = false
                    focusState.keyboardHiding = true
                    AppLog.log("keyboard", "willHide pane=\(pane.id) fr=\(currentTextInput() != nil) focused=\(composerFocused) "
                               + "msgs=\(messages.count) pinned=\(pinnedToBottom)")
                }
                .onReceive(NotificationCenter.default.publisher(
                    for: UIResponder.keyboardDidHideNotification)) { _ in
                    focusState.keyboardHiding = false
                    AppLog.log("keyboard", "didHide pane=\(pane.id) "
                               + "focused=\(composerFocused) "
                               + "resume=\(focusState.resumeOnForeground)")
                    // Restore deferred by the hide animation
                    // lands now that it settled (20261226 log).
                    if focusState.resumeOnForeground,
                       focusState.coverDepth == 0,
                       UIApplication.shared.applicationState == .active {
                        refocusComposer()
                        if composerFocused {
                            focusState.resumeOnForeground = false
                        }
                    }
                }
                .onChange(of: composerFocused) { _, focused in
                    AppLog.log("keyboard", "focus=\(focused) pane=\(pane.id) "
                               + "msgs=\(messages.count) pinned=\(pinnedToBottom)")
                    // Tap-input blank screen: keyboard inset
                    // shrinks the viewport and the lazy stack
                    // can be left showing empty space past the
                    // content. Re-pin to the latest message
                    // once the keyboard animation settles;
                    // pinning first hides 回到最新 at once
                    // instead of leaving it over the tail
                    // until the sentinel reappears.
                    if focused {
                        repinToLatest(proxy: proxy,
                                      delays: [0.35, 0.7])
                    }
                }
                .onChange(of: geo.size.height) { _, newHeight in
                    // Rotation / keyboard already up: viewport
                    // height changed under a pinned chat
                    // (landscape ui37 sat at the cached tail
                    // top, 加载更早消息 over blank space).
                    // Re-pin only on pinned intent, so reading
                    // history survives rotation. Threshold
                    // debounces the per-frame height values
                    // during the keyboard animation.
                    // Transient collapse frames (46pt in the
                    // %566 log) come from keyboard/safe-area
                    // animation churn; repinning into a
                    // collapsed viewport strands the stack.
                    // Log and wait for a real height.
                    if newHeight < 80 {
                        AppLog.log("scroll", "viewport-collapse "
                                   + "\(Int(lastViewportHeight))->\(Int(newHeight)) "
                                   + "pane=\(pane.id) msgs=\(messages.count) "
                                   + "pinned=\(pinnedToBottom) dist="
                                   + "\(bottomDistance.map { String(Int($0)) } ?? "nil")")
                        return
                    }
                    guard abs(newHeight - lastViewportHeight) > 40
                    else { return }
                    AppLog.log("scroll", "viewportH \(Int(lastViewportHeight))"
                               + "->\(Int(newHeight)) pane=\(pane.id) "
                               + "msgs=\(messages.count) pinned=\(pinnedToBottom) "
                               + "dist=\(bottomDistance.map { String(Int($0)) } ?? "nil")")
                    lastViewportHeight = newHeight
                    if pinnedToBottom && !showSearch
                        && restoringAnchor == nil {
                        repinToLatest(proxy: proxy,
                                      delays: [0.1, 0.4])
                    }
                }
                .onChange(of: tailExpanded) { _, _ in
                    // Expanding the live tail grows content
                    // below the latest message; stay pinned
                    // to the true bottom instead of stranding
                    // the sentinel under the composer with
                    // 回到最新 covering the tail.
                    if pinnedToBottom {
                        repinToLatest(proxy: proxy,
                                      delays: [0.1, 0.35])
                    }
                }
                .onChange(of: shellCapture) {
                    if pinnedToBottom && !showSearch {
                        if !scrollBox.scrollToBottom() {
                            proxy.scrollTo("chat-bottom", anchor: .bottom)
                        }
                    }
                }
                .onChange(of: messages.count) { oldCount, newCount in
                    AppLog.log("chat", "msgs \(oldCount)->\(newCount) "
                               + "pane=\(pane.id) atBottom=\(atBottom) "
                               + "pinned=\(pinnedToBottom)")
                    if restoringAnchor != nil {
                        lastSeenCount = newCount
                    } else if atBottom || pinnedToBottom {
                        if !showSearch {
                            if !scrollBox.scrollToBottom(animated: true) { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                        }
                    } else if newCount > lastSeenCount {
                        unseenCount += newCount - lastSeenCount
                    }
                    lastSeenCount = newCount
                }
                .onChange(of: messages.last?.text?.count) {
                    // Streaming growth of the last message.
                    if (atBottom || pinnedToBottom) && !showSearch
                        && restoringAnchor == nil {
                        if !scrollBox.scrollToBottom() { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                    }
                }
                .onChange(of: optimistic.count) {
                    pinnedToBottom = true
                    atBottom = true
                    unseenCount = 0
                    if !scrollBox.scrollToBottom(animated: true) { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                }
                .onChange(of: directBubbleCount) {
                    pinnedToBottom = true
                    atBottom = true
                    unseenCount = 0
                    if !scrollBox.scrollToBottom(animated: true) { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                }
                if !atBottom && !pinnedToBottom {
                    Button {
                        repinToLatest(proxy: proxy,
                                      delays: [0.0, 0.35])
                    } label: {
                        Label(unseenCount > 0 ? "回到最新 · \(unseenCount) 条新消息" : "回到最新",
                              systemImage: "arrow.down.circle.fill")
                            .font(.caption.weight(.semibold))
                            .padding(.horizontal, 12).padding(.vertical, 7)
                            .background(Color.twSecondaryBackground.opacity(0.92), in: Capsule())
                            .shadow(radius: 3)
                    }
                    .padding(12)
                }
                if showBlankHint {
                    Text("检测到空白，正在恢复…")
                        .font(.caption2.weight(.semibold))
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(Color.twSecondaryBackground.opacity(0.92), in: Capsule())
                        .shadow(radius: 3)
                        .frame(maxWidth: .infinity,
                               maxHeight: .infinity,
                               alignment: .top)
                        .padding(.top, 8)
                        .allowsHitTesting(false)
                }
                if let error {
                    // Overlay, not a VStack row: an in-flow
                    // error line shrank the scroll viewport
                    // (landscape + keyboard left ~one line of
                    // chat, ui37) and its appearing/disappearing
                    // on each 3s poll retry shifted content.
                    // Messages are never cleared on fetch
                    // failure; say so when they are on screen.
                    Text(messages.isEmpty
                         ? error
                         : "已保留当前消息 · \(error)")
                        .font(.caption2)
                        .foregroundStyle(messages.isEmpty
                                         ? Color.red : Color.orange)
                        .lineLimit(2)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(Color.twSecondaryBackground.opacity(0.92),
                                    in: Capsule())
                        .shadow(radius: 3)
                        .frame(maxWidth: 280, alignment: .leading)
                        .frame(maxWidth: .infinity,
                               maxHeight: .infinity,
                               alignment: .bottomLeading)
                        .padding(.leading, 12)
                        .padding(.bottom, 12)
                        .allowsHitTesting(false)
                }
                }
                // User drag toward history unpins; layout
                // changes alone never do. Simultaneous so
                // scrolling itself is untouched.
                .simultaneousGesture(
                    DragGesture(minimumDistance: 12)
                        .onChanged { value in
                            if value.translation.height > 24,
                               pinnedToBottom {
                                pinnedToBottom = false
                            }
                        })
                // Double-tap plain-text zones: top strip returns
                // to the first message, bottom strip (just above
                // the composer) jumps to the latest. Simultaneous
                // so single taps, scrolling, text selection and
                // controls keep working; drags starting on chip /
                // mini-terminal key rows are excluded by frame.
                .simultaneousGesture(
                    SpatialTapGesture(count: 2).onEnded { value in
                        let global = CGPoint(
                            x: geo.frame(in: .global).minX + value.location.x,
                            y: geo.frame(in: .global).minY + value.location.y)
                        guard !chipRowFrames.contains(where: {
                            $0.insetBy(dx: -4, dy: -4).contains(global)
                        }) else { return }
                        if value.location.y <= 52 {
                            pinnedToBottom = false
                            scrollChat(to: "chat-top",
                                       anchor: .top, proxy: proxy)
                        } else if value.location.y >= geo.size.height - 64 {
                            repinToLatest(proxy: proxy,
                                          delays: [0.0, 0.35])
                        }
                    })
                .onPreferenceChange(ChipRowFrameKey.self) {
                    chipRowFrames = $0
                }
                .onChange(of: scrollRequest) {
                    if let target = scrollRequest {
                        pinnedToBottom = false
                        withAnimation { proxy.scrollTo(target, anchor: .center) }
                        scrollRequest = nil
                    }
                }
                }
                if emptySession && messages.isEmpty
                    && displayedOptimistic.isEmpty
                    && !isShellChatPane {
                    emptySessionNotice
                }
                if showAnswer {
                    ScrollView {
                        PromptCardView(client: client, pane: pane, embedded: true,
                                       onAnswered: { Task { await refreshQueue() } },
                                       onTimeout: { showAnswer = false })
                    }
                    .frame(maxHeight: 340)
                    .padding(.horizontal, 10).padding(.top, 6)
                }
                if !queueItems.isEmpty || nativeQueue?.hasContent == true { queueBar }
                museApprovalsBar
                suggestionBar
                if !attachments.isEmpty { attachmentBar }
                if let delegateTarget { delegateBar(delegateTarget) }
                if showQuick { quickBar }
                if showComposerTools { composerToolsRow }
                if !immersive { modelChip }
                composer
            }
        }
    }

    var body: some View {
        PerfProbe.body("chat")
        return chatScroll
        .background(Color.twSystemBackground)
        // Keep the trailing bar to two items: this view's toolbar
        // merges with PaneDetailView's … menu, and three loose icons
        // plus that menu overlapped the title/back button on iOS 26.
        .toolbar {
            if !immersive {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button { showSearch.toggle() } label: {
                    Image(systemName: "magnifyingglass")
                }
                .accessibilityLabel("在对话中搜索")
                Menu {
                    Button { showOutline = true } label: {
                        Label("用户轮次大纲", systemImage: "list.bullet.indent")
                    }
                    Button { showAnswer = true } label: {
                        Label("检查待作答提问", systemImage: "questionmark.bubble")
                    }
                } label: {
                    Image(systemName: "list.bullet")
                }
                .accessibilityLabel("对话工具")
            }
            }
        }
        .onChange(of: toolRequest) { _, request in
            guard let request else { return }
            switch request.action {
            case .search: showSearch = true
            case .outline: showOutline = true
            case .answer: showAnswer = true
            case .models: showModels = true
            // PaneDetail owns the files/git/share sheets and
            // consumes these itself; leave the request for it.
            case .files, .git, .share, .actions, .handoff,
                 .diff, .agents, .approvals: return
            }
            toolRequest = nil
        }
        .sheet(isPresented: $showTranslateOptions) {
            TranslateChatOptionsView(store: translateStore, chatKey: translateChatKey,
                                     onNotice: { error = $0 })
        }
        .sheet(item: $translatePreview) { item in
            TranslatePreviewView(original: item.original, sourceLabel: item.sourceLabel, translated: item.translated,
                                 onConfirm: { performSend(typed: item.original, content: $0) },
                                 onCancel: { error = "已取消，草稿已保留" })
        }
        .sheet(isPresented: $showOutline) {
            outlineSheet
                .presentationDetents([.large])
        }
        .sheet(isPresented: $showModels, onDismiss: { restoreComposerAfterCover() }) {
            NavigationStack {
                ModelPickerView(client: client, pane: pane) { _ in
                    Task { await loadCatalog() }
                }
                .navigationTitle("模型")
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) {
                        Button("关闭") { showModels = false }
                    }
                }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showPlusMenu, onDismiss: { restoreComposerAfterCover() }) {
            plusMenuSheet
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .photosPicker(isPresented: $showPhotoPicker,
                      selection: $photoItems, matching: .images)
        .photosPicker(isPresented: $showVideoPicker,
                      selection: $videoItems, matching: .videos)
        .sheet(isPresented: $showCamera) {
            CameraPicker(onImage: { img in
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) {
                    editItem = EditImageItem(image: img)
                }
            }, onVideo: { url in addVideoFile(url) })
            .ignoresSafeArea()
        }
        .sheet(item: $editItem) { item in
            ImageEditorView(source: item.image) { edited in
                addEditedImage(edited)
            }
        }
        .fileImporter(isPresented: $showFileImporter,
                      allowedContentTypes: [.item],
                      allowsMultipleSelection: true) { result in
            if case .success(let urls) = result {
                for url in urls { addAttachment(fileURL: url) }
            }
        }
        .onChange(of: photoItems) {
            let items = photoItems
            photoItems = []
            Task { await addPhotos(items) }
        }
        .onChange(of: videoItems) {
            let items = videoItems
            videoItems = []
            Task { await addVideos(items) }
        }
        .onChange(of: draft) {
            PerfProbe.input("chatDraft")
            // Debounce persistence: a synchronous UserDefaults
            // write per keystroke is needless main-thread work;
            // 300ms trailing; the scenePhase resign path
            // flushes immediately so backgrounding loses nothing.
            visibleBox.draftSaveWork?.cancel()
            let snapshot = draft
            let key = draftKey
            let work = DispatchWorkItem {
                UserDefaults.standard.set(snapshot, forKey: key)
            }
            visibleBox.draftSaveWork = work
            DispatchQueue.main.asyncAfter(
                deadline: .now() + 0.3, execute: work)
            maybeLoadSuggestions()
        }
        .task {
            if draft.isEmpty {
                draft = UserDefaults.standard.string(forKey: draftKey) ?? ""
            }
        }
        .onAppear {
            // Entry auto-focus waits out the canvas slide
            // (spring 0.35): becoming first responder while
            // the chat is still translating blanks the IME
            // window. Generation guard cancels on cover
            // resign / scene change.
            entryFocusGeneration += 1
            focusState.entryFocusPending = true
            let generation = entryFocusGeneration
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.45) {
                guard generation == entryFocusGeneration else { return }
                focusState.entryFocusPending = false
                refocusComposer()
            }
        }
        .onChange(of: scenePhase) { oldPhase, phase in
            AppLog.log("scene", "phase=\(oldPhase)->\(phase) "
                       + "pane=\(pane.id) "
                       + "focused=\(composerFocused) "
                       + "kbVisible=\(keyboardVisible) "
                       + "resume=\(focusState.resumeOnForeground)")
            if oldPhase == .active, phase == .inactive {
                // Muse-style: on the way to the background,
                // leave the composer first and remember the
                // cursor, instead of holding first responder
                // across suspension — the held keyboard
                // window came back blank (third-party IME
                // white area). Draft text already persists
                // per keystroke.
                // Flap guard: an inactive edge landing while
                // a restore is still pending (focused is
                // false only because we resigned on the way
                // out) must not overwrite resume=true with
                // false and lose the restore.
                cancelPendingRestore(reason: "inactive")
                if focusState.resumeOnForeground {
                    AppLog.log("keyboard", "background-resign-skipped-pending "
                               + "pane=\(pane.id)")
                } else {
                    focusState.resumeOnForeground = composerFocused
                    savedComposerCursor = composerFocused
                        ? captureComposerCursor() : nil
                }
                // Transient .inactive (notification shade,
                // control center, Face ID) must not tear the
                // keyboard down; only record intent here and
                // resign on .background below.
                visibleBox.draftSaveWork?.cancel()
                UserDefaults.standard.set(draft, forKey: draftKey)
                AppLog.log("keyboard", "background-capture "
                           + "pane=\(pane.id) "
                           + "resume=\(focusState.resumeOnForeground) "
                           + "cursor="
                           + "\(savedComposerCursor.map(String.init) ?? "nil") "
                           + "draftLen=\(draft.count)")
            } else if phase == .background {
                // Real suspension: resign through FocusState
                // so the IME window is not held across it.
                // A restore scheduled on a flap active edge
                // must not fire back here in the background.
                cancelPendingRestore(reason: "background")
                entryFocusGeneration += 1
                if focusState.entryFocusPending {
                    focusState.entryFocusPending = false
                    focusState.resumeOnForeground = true
                }
                if composerFocused { composerFocused = false }
                focusState.keyboardHiding = false
                keyboardVisible = false
            } else if phase == .active {
                if focusState.resumeOnForeground, !focusState.restoreScheduled {
                    // Was editing when leaving: raise the
                    // IME exactly once and put the cursor
                    // back. The resume flag is consumed
                    // only when the restore truly fires;
                    // focusState.restoreScheduled + generation keep
                    // flap active edges from scheduling a
                    // second restore, and the pending flag
                    // blocks refocus until willShow lands.
                    guard let generation =
                        focusState.scheduleRestore() else { return }
                    // Wake fast: focus on the active edge,
                    // no fixed 350ms wait. Guards still
                    // block hiding/covered/not-active; a
                    // not-yet-active appState retries one
                    // runloop hop via didBecomeActive.
                    wakeTiming.markActive(CFAbsoluteTimeGetCurrent())
                    AppLog.log("keyboard", "restore-scheduled "
                               + "pane=\(pane.id) gen=\(generation)")
                    DispatchQueue.main.async {
                        switch focusState.restoreFireDecision(
                            generation: generation,
                            app: AppActivity(applicationStateRaw:
                                UIApplication.shared
                                    .applicationState.rawValue)) {
                        case .staleGeneration:
                            return
                        case .cancelledNotActive:
                            AppLog.log(
                                "keyboard",
                                "restore-cancelled pane=\(pane.id) "
                                + "gen=\(generation) "
                                + "reason=fire-not-active "
                                + "appState="
                                + "\(UIApplication.shared.applicationState.rawValue) "
                                + "scenePhase=\(scenePhase)")
                        case .transferredToCover:
                            AppLog.log(
                                "keyboard",
                                "covered-block pane=\(pane.id) "
                                + "depth=\(focusState.coverDepth) "
                                + "restore-transferred")
                        case .deferredKeyboardHiding:
                            AppLog.log(
                                "keyboard",
                                "restore-deferred pane=\(pane.id) "
                                + "gen=\(generation) "
                                + "reason=keyboard-hiding")
                        case .focus:
                            AppLog.log("keyboard", "restore-fired "
                                       + "pane=\(pane.id) gen=\(generation) "
                                       + "focused=\(composerFocused)")
                            wakeTiming.markFocus(
                                CFAbsoluteTimeGetCurrent())
                            composerFocused = true
                            for delay in [0.05, 0.3] {
                                DispatchQueue.main.asyncAfter(
                                    deadline: .now() + delay) {
                                    guard generation
                                        == focusState.restoreGeneration,
                                          UIApplication.shared
                                            .applicationState == .active
                                    else { return }
                                    restoreComposerCursor()
                                }
                            }
                        }
                    }
                } else if focusState.resumeOnForeground {
                    AppLog.log("keyboard",
                               "restore-already-scheduled "
                               + "pane=\(pane.id)")
                } else if focusState.resumeAfterCover, focusState.coverDepth == 0 {
                    // Cover closed while the app was not
                    // active, so its restore was blocked
                    // without consuming the intent; this
                    // true active edge is its trigger.
                    restoreComposerAfterCover()
                } else {
                    // Was not editing when leaving (or this
                    // is a flap active edge after the single
                    // restore already fired): do NOT resign
                    // here. FocusState already reflects
                    // not-editing; the old unconditional
                    // composerFocused=false on every active
                    // transition is what raised-then-exited
                    // the IME 必现 on return.
                    AppLog.log("keyboard", "active-no-resume "
                               + "pane=\(pane.id) "
                               + "focused=\(composerFocused) "
                               + "kbVisible=\(keyboardVisible)")
                }
            }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: .refocusComposer)) { note in
            restoreComposerAfterCover(
                surface: note.userInfo?["surface"] as? String)
        }
        .onReceive(NotificationCenter.default.publisher(
            for: .resignComposer)) { note in
            resignComposerForCover(
                surface: note.userInfo?["surface"] as? String)
        }
        .onChange(of: waiting) { _, nowWaiting in
            // No refocus on generation end: async moments
            // (sheet up, sidebar open, user dismissed the
            // keyboard) must not raise the IME uninvited.
            directStore.noteWaiting(paneId: pane.id,
                                    waiting: nowWaiting)
        }
        // Direct-translate jobs may only deliver while this
        // pane's Chat is on screen (web active()): leaving
        // stops an undelivered job, its bubble stays in the
        // store for resend/remove on return.
        .onAppear {
            directStore.activate(paneId: pane.id,
                                 chatKey: translateChatKey,
                                 waiting: waiting)
        }
        .onDisappear {
            AppLog.log("chat", "disappear pane=\(pane.id) focused=\(composerFocused)")
            directStore.deactivate(paneId: pane.id)
            PerfProbe.context(mode: "other", activity: "-")
        }
        .onChange(of: activity, initial: true) { PerfProbe.context(mode: immersive ? "chatImm" : "chat", activity: activity.label) }
        .onChange(of: transcriptSessionId) {
            syncRelayScope()
            directStore.updateChatKey(paneId: pane.id,
                                      chatKey: translateChatKey)
        }
        .task { await pollLoop() }
        .task { await pollRelayLedger() }
        .task { await pollQueue() }
        .task { await pollAnswerState() }
        .task { await pollMuseApprovals() }
        .task { await pollTranslation() }
        .task { await pollTail() }
        .task { await streamShellCapture() }
        .task { await loadCatalog() }
        // Elapsed-seconds ticks inside ComposerShell's capsule
        // (TimelineView), never this body. Pasteboard state is
        // only read by the + menu, so it is
        // sampled when that menu opens instead of polled.
        .onChange(of: showModels) { _, open in
            AppLog.log("sheet", "showModels=\(open) pane=\(pane.id) focused=\(composerFocused)")
        }
        .onChange(of: showOutline) { _, open in
            AppLog.log("sheet", "showOutline=\(open) pane=\(pane.id) focused=\(composerFocused)")
        }
        .onChange(of: showPlusMenu) { _, open in
            AppLog.log("sheet", "showPlusMenu=\(open) pane=\(pane.id) focused=\(composerFocused)")
            if open {
                pasteboardHasImage = UIPasteboard.general.hasImages
            }
        }
    }

    // MARK: - Search & outline

    /// 0.96 shared syntax: multi-word / phrase / wildcard
    /// terms must all hit within one message; jumps go
    /// message by message (single word also lands per message,
    /// the bubble outline marks the hit).
    private var searchHits: [ChatMessage] {
        let terms = PaneContentSearch.terms(from: searchQuery)
        guard !terms.isEmpty else { return [] }
        return messages.filter {
            PaneContentSearch.matches($0.text ?? "", terms: terms)
        }
    }

    private var searchHitIds: Set<String> {
        showSearch ? Set(searchHits.map(\.id)) : []
    }

    /// Pieces to mark inline in hit messages (phrase/wildcard
    /// split, same syntax the hit test used).
    private var searchPieces: [String] {
        showSearch ? PaneContentSearch.highlightPieces(from: searchQuery) : []
    }

    /// The hit the ↑/↓ cursor sits on; marked stronger inline.
    private var currentSearchHitId: String? {
        let hits = searchHits
        guard showSearch, !hits.isEmpty else { return nil }
        return hits[min(searchCursor, hits.count - 1)].id
    }

    private func searchBar(proxy: ScrollViewProxy) -> some View {
        HStack(spacing: 8) {
            TextField("搜索对话…", text: $searchQuery)
                .textFieldStyle(.roundedBorder)
                .autocorrectionDisabled()
                .onChange(of: searchQuery) {
                    searchCursor = 0
                    // Typing must land on the first hit, not just
                    // count it: previously only the chevrons
                    // scrolled, so a 1/1 hit stayed off-screen.
                    if let first = searchHits.first {
                        scrollToHit(first.id, proxy: proxy)
                    }
                }
            if !searchQuery.isEmpty {
                Button { searchQuery = "" } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundStyle(.tertiary)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("清除搜索")
            }
            Text(searchHits.isEmpty ? "0" : "\(min(searchCursor + 1, searchHits.count))/\(searchHits.count)")
                .font(.caption.monospaced())
                .foregroundStyle(.secondary)
            Button { jumpSearch(by: -1, proxy: proxy) } label: {
                Image(systemName: "chevron.up")
            }
            .disabled(searchHits.isEmpty)
            Button { jumpSearch(by: 1, proxy: proxy) } label: {
                Image(systemName: "chevron.down")
            }
            .disabled(searchHits.isEmpty)
            Button("完成") { showSearch = false; searchQuery = "" }
                .font(.caption)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(Color.twSecondaryBackground.opacity(0.92))
    }

    private func jumpSearch(by delta: Int, proxy: ScrollViewProxy) {
        let hits = searchHits
        guard !hits.isEmpty else { return }
        searchCursor = (searchCursor + delta + hits.count) % hits.count
        scrollToHit(hits[searchCursor].id, proxy: proxy)
    }

    /// LazyVStack only materializes near-viewport rows, so a
    /// single scrollTo a far hit can land nowhere; repeat once
    /// after layout settles (same race loadEarlier anchors for).
    private func scrollToHit(_ id: String, proxy: ScrollViewProxy) {
        pinnedToBottom = false
        withAnimation { proxy.scrollTo(id, anchor: .center) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) {
            withAnimation { proxy.scrollTo(id, anchor: .center) }
        }
    }

    /// Double-tap zone jump; repeat after LazyVStack layout
    /// settles (same race as search/load-earlier anchors).
    private func scrollChat(to id: String, anchor: UnitPoint,
                            proxy: ScrollViewProxy) {
        withAnimation(.easeInOut(duration: 0.25)) {
            proxy.scrollTo(id, anchor: anchor)
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
            withAnimation(.easeInOut(duration: 0.2)) {
                proxy.scrollTo(id, anchor: anchor)
            }
        }
    }

    private var outlineSheet: some View {
        NavigationStack {
            List(messages.filter { $0.role == "user" }) { message in
                Button {
                    showOutline = false
                    scrollRequest = message.id
                } label: {
                    Text((message.text ?? "").replacingOccurrences(of: "\n", with: " "))
                        .lineLimit(2)
                        .foregroundStyle(.primary)
                }
            }
            .navigationTitle("我的消息")
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("关闭") { showOutline = false }
                }
            }
        }
    }

    // MARK: - Suggestions (skills / @-delegation)

    /// Draft starts with / or $ → skill/command completions.
    /// Draft starts with @ → pane picker for delegation.
    /// Muse egress approval cards above the composer (0.173.0).
    @ViewBuilder
    private var museApprovalsBar: some View {
        if !museApprovals.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(museApprovals) { approval in
                    VStack(alignment: .leading, spacing: 6) {
                        Text("授权请求")
                            .font(.subheadline.weight(.semibold))
                        if let purpose = approval.purpose,
                           !purpose.isEmpty {
                            Text(purpose).font(.footnote)
                        }
                        let meta = [approval.method, approval.host,
                                    approval.path]
                            .compactMap { $0 }
                            .filter { !$0.isEmpty }
                            .joined(separator: " ")
                        if !meta.isEmpty {
                            Text(meta)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        HStack(spacing: 8) {
                            ForEach(approval.decisionOptions ?? [],
                                    id: \.self) { decision in
                                let deny = decision.contains("deny")
                                    || decision == "reject"
                                Button(approval.label(decision)) {
                                    Task {
                                        await decideApproval(
                                            approval, decision)
                                    }
                                }
                                .buttonStyle(.borderedProminent)
                                .tint(deny ? .red : .accentColor)
                                .disabled(approvalBusy)
                            }
                        }
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.twSecondaryBackground,
                                in: RoundedRectangle(cornerRadius: 16))
                    .overlay(
                        RoundedRectangle(cornerRadius: 16)
                            .strokeBorder(Color.secondary.opacity(0.35)))
                }
            }
            .padding(.horizontal, 10).padding(.top, 6)
        }
    }

    private func pollMuseApprovals() async {
        guard pane.id.hasPrefix("muse:") else { return }
        while !Task.isCancelled {
            if let rows = try? await client.museApprovals(pane: pane) {
                museApprovals = rows
            }
            try? await Task.sleep(nanoseconds: 15_000_000_000)
        }
    }

    private func decideApproval(_ approval: MuseApproval,
                                _ decision: String) async {
        guard !approvalBusy else { return }
        approvalBusy = true
        do {
            try await client.decideMuseApproval(
                pane: pane, approvalId: approval.approvalId,
                decision: decision)
            museApprovals.removeAll { $0.id == approval.id }
        } catch let failure {
            error = failure.localizedDescription
        }
        approvalBusy = false
    }

    @ViewBuilder
    private var suggestionBar: some View {
        if draft.hasPrefix("@"), delegateTarget == nil {
            let query = String(draft.dropFirst())
                .trimmingCharacters(in: .whitespaces)
            let terms = PaneContentSearch.terms(from: query)
            let candidates = delegatePanes.filter {
                $0.id != pane.id &&
                (terms.isEmpty || PaneContentSearch.matches(
                    [$0.displayTitle, $0.session ?? "",
                     $0.windowName ?? "", $0.path ?? "",
                     $0.number.map { "#\($0)" } ?? ""]
                        .joined(separator: " "),
                    terms: terms))
            }
            if !candidates.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(candidates.prefix(20)) { target in
                            Button {
                                delegateTarget = target
                                draft = ""
                            } label: {
                                Label(target.number.map { "#\($0) \(target.displayTitle)" }
                                      ?? target.displayTitle,
                                      systemImage: "arrowshape.turn.up.right")
                                    .font(.caption)
                                    .lineLimit(1)
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                }
                .background(Color.twSecondaryBackground.opacity(0.92))
                .reportChipRowFrame()
            }
        } else if draft.hasPrefix("/") || draft.hasPrefix("$") {
            let query = String(draft.dropFirst())
            let terms = PaneContentSearch.terms(from: query)
            let matches = skills.filter {
                terms.isEmpty || PaneContentSearch.matches($0, terms: terms)
            }
            if !matches.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(matches.prefix(30), id: \.self) { skill in
                            Button {
                                draft = skill.hasPrefix("/") || skill.hasPrefix("$")
                                    ? skill + " "
                                    : String(draft.prefix(1)) + skill + " "
                            } label: {
                                Text(skill).font(.caption.monospaced()).lineLimit(1)
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                }
                .background(Color.twSecondaryBackground.opacity(0.92))
                .reportChipRowFrame()
            }
        }
    }

    private func maybeLoadSuggestions() {
        if (draft.hasPrefix("/") || draft.hasPrefix("$")), !skillsLoaded {
            skillsLoaded = true
            // Cached suggestions already seeded the list; refresh
            // in the background and keep the cache on failure.
            Task {
                if let fresh = try? await client.skillSuggestionsRefreshingCache(pane: pane),
                   !fresh.isEmpty {
                    skills = fresh
                }
            }
        }
        if draft.hasPrefix("@"), delegatePanes.isEmpty {
            Task {
                if let hosts = try? await client.hosts(refresh: false) {
                    delegatePanes = hosts.flatMap { $0.panes ?? [] }
                }
            }
        }
    }

    private func delegateBar(_ target: Pane) -> some View {
        HStack(spacing: 6) {
            Image(systemName: "arrowshape.turn.up.right.fill")
                .foregroundStyle(.purple)
            Text("委派给 \(target.number.map { "#\($0) " } ?? "")\(target.displayTitle)")
                .font(.caption)
                .lineLimit(1)
            Spacer()
            Button("取消") { delegateTarget = nil }
                .font(.caption)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(Color.purple.opacity(0.08))
    }

    private var quickBar: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(["继续", "总结", "检查", "修报错", "解释", "自查"], id: \.self) { phrase in
                    Button(phrase) {
                        draft = draft.isEmpty ? phrase : draft + " " + phrase
                    }
                    .font(.caption)
                    .buttonStyle(.bordered)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
        }
        .background(Color.twSecondaryBackground.opacity(0.92))
        .reportChipRowFrame()
    }

    // MARK: - Attachments

    private var attachmentBar: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(attachments) { item in
                    HStack(spacing: 4) {
                        switch item.state {
                        case .uploading(let progress):
                            ProgressView(value: progress)
                                .progressViewStyle(.circular)
                                .controlSize(.small)
                            Text("\(Int(progress * 100))%").font(.caption2.monospaced())
                        case .uploaded:
                            Image(systemName: "checkmark.circle.fill")
                                .foregroundStyle(.green)
                        case .failed:
                            Button { retryAttachment(item) } label: {
                                Image(systemName: "arrow.clockwise.circle.fill")
                                    .foregroundStyle(.red)
                            }
                            .accessibilityLabel("重试上传")
                        }
                        Image(systemName: item.isImage ? "photo" : "doc")
                        Text(item.name).font(.caption).lineLimit(1)
                        if case .failed(let reason) = item.state {
                            Text(reason).font(.caption2).foregroundStyle(.red).lineLimit(1)
                        }
                        Button {
                            removeAttachment(item)
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 5)
                    .background(.quaternary, in: Capsule())
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
        }
        .background(Color.twSecondaryBackground.opacity(0.92))
        .reportChipRowFrame()
    }

    private func addPhotos(_ items: [PhotosPickerItem]) async {
        // First picked image goes through the editor
        // (crop/rotate/annotate); extras attach directly.
        if let first = items.first,
           let data = try? await first.loadTransferable(type: Data.self),
           let img = ImageDecode.downsampled(data) {
            editItem = EditImageItem(image: img)
            for item in items.dropFirst() { await addPhotoDirect(item) }
            return
        }
        for item in items { await addPhotoDirect(item) }
    }

    private func addPhotoDirect(_ item: PhotosPickerItem) async {
            guard let data = try? await item.loadTransferable(type: Data.self) else { return }
            let ext = item.supportedContentTypes.first?.preferredFilenameExtension ?? "jpg"
            let stamp = Self.photoStamp()
            let name = "pasted-\(stamp).\(ext)"
            let url = FileManager.default.temporaryDirectory.appendingPathComponent(name)
            if (try? data.write(to: url)) != nil {
                addAttachment(fileURL: url, preferredName: name)
            }
    }

    private func addVideos(_ items: [PhotosPickerItem]) async {
        for item in items {
            guard let data = try? await item.loadTransferable(type: Data.self)
            else { continue }
            let ext = item.supportedContentTypes.first?
                .preferredFilenameExtension ?? "mov"
            let name = "video-\(Self.photoStamp()).\(ext)"
            let url = FileManager.default.temporaryDirectory
                .appendingPathComponent(name)
            if (try? data.write(to: url)) != nil {
                addAttachment(fileURL: url, preferredName: name)
            }
        }
    }

    private func addVideoFile(_ url: URL) {
        let ext = url.pathExtension.isEmpty ? "mov" : url.pathExtension
        let name = "video-\(Self.photoStamp()).\(ext)"
        let dest = FileManager.default.temporaryDirectory
            .appendingPathComponent(name)
        if (try? FileManager.default.copyItem(at: url, to: dest)) != nil {
            addAttachment(fileURL: dest, preferredName: name)
        }
    }

    private func addEditedImage(_ image: UIImage) {
        guard let data = image.jpegData(compressionQuality: 0.9) else { return }
        let name = "edited-\(Self.photoStamp()).jpg"
        let url = FileManager.default.temporaryDirectory
            .appendingPathComponent(name)
        if (try? data.write(to: url)) != nil {
            addAttachment(fileURL: url, preferredName: name)
        }
    }

    private static func photoStamp() -> String {
        SharedFormat.photoStamp.string(from: Date())
    }

    // MARK: - Queue

    private var queueBar: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let nativeQueue, nativeQueue.hasContent {
                // Background terminals summary (web qs-item
                // native): count (+ when paged) and the first
                // command; the rest ride the accessibility
                // label instead of widening the bar.
                if let jobs = nativeQueue.jobs, !jobs.isEmpty {
                    HStack(spacing: 8) {
                        Image(systemName: "terminal").foregroundStyle(.purple)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(jobs[0].command).lineLimit(1)
                            Text("后台 \(jobs.count)\(nativeQueue.moreJobs ? "+" : "")")
                                .font(.caption2).foregroundStyle(.secondary)
                        }
                        Spacer()
                    }
                    .font(.caption)
                    .accessibilityElement(children: .combine)
                    .accessibilityLabel(
                        "后台 \(jobs.count)\(nativeQueue.moreJobs ? " 个以上" : " 个")："
                        + jobs.map(\.command).joined(separator: "；"))
                }
                ForEach(Array(nativeQueue.items.enumerated()), id: \.offset) { index, text in
                    HStack(spacing: 8) {
                        Image(systemName: "tray.full").foregroundStyle(.purple)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(text).lineLimit(2)
                            Text(nativeQueueCaption(nativeQueue, isLast: index == nativeQueue.items.count - 1))
                                .font(.caption2).foregroundStyle(.secondary)
                        }
                        Spacer()
                    }
                    .font(.caption)
                }
                // Native steer is Kimi's Ctrl+S only; a shared
                // Codex queue reports steer=false and its items
                // are steered per queue item instead.
                if nativeQueue.steer, nativeQueue.provider != "codex" {
                    Button("立刻送入当前回合 (Ctrl+S)") {
                        Task {
                            do {
                                try await client.steerNativeQueue(pane: pane)
                                await refreshQueue()
                            } catch {
                                self.error = error.localizedDescription
                            }
                        }
                    }
                    .font(.caption.weight(.semibold))
                }
            }
            ForEach(queueItems) { item in
                HStack(spacing: 8) {
                    Image(systemName: item.uncertain == true
                          ? "exclamationmark.triangle"
                          : item.mode == "steer" ? "bolt.fill" : "clock")
                        .foregroundStyle(item.uncertain == true
                                         || item.state == "failed" ? Color.red
                                         : item.mode == "steer" ? Color.orange
                                         : Color.secondary)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(item.text ?? "").lineLimit(2)
                        Text(queueCaption(item))
                            .font(.caption2).foregroundStyle(.secondary)
                    }
                    Spacer()
                    // Web gating: only a pending item can be
                    // switched to steer; sending/failed items
                    // show their state in the caption instead.
                    if item.state == "pending", item.mode != "steer" {
                        Button("立刻发") { steer(item) }
                            .font(.caption)
                            .accessibilityLabel("改成\(steerNowLabel)")
                    }
                    if item.state != "sending" {
                        Button(role: .destructive) {
                            delete(item)
                        } label: {
                            Image(systemName: "trash")
                        }
                        .accessibilityLabel(item.state == "failed"
                                            ? "移除记录" : "删除排队消息")
                    }
                }
                .font(.caption)
            }
        }
        .padding(.horizontal)
        .padding(.vertical, 8)
        .background(Color.secondary.opacity(0.06))
    }

    /// What switching a queued item to steer does here (web
    /// steerNow): a shared Codex session steers into the
    /// running turn, Kimi takes Ctrl+S without interrupting,
    /// everything else interrupts first. The shared-Codex
    /// signal is the native queue's provider — the pane
    /// capabilities' steer field is not decoded on iOS.
    private var steerNowLabel: String {
        if nativeQueue?.provider == "codex" {
            return "发送到当前回合（不打断）"
        }
        let provider = (pane.provider ?? providerName
                        ?? pane.command ?? "").lowercased()
        return provider == "kimi"
            ? "立刻送进当前这一轮（Kimi Ctrl+S，不打断）"
            : "打断并立刻发"
    }

    private func nativeQueueCaption(_ native: NativeQueue,
                                    isLast: Bool) -> String {
        let codex = native.provider == "codex"
        var parts = [codex ? "Codex 原生队列" : "Kimi 自带队列"]
        // Web labels only the last native row with what
        // happens next; earlier rows are plainly waiting.
        if isLast, !native.steer {
            parts.append(codex ? "Codex 排队中" : "这一轮结束后发出")
        }
        if native.more { parts.append("还有更多") }
        return parts.joined(separator: " · ")
    }

    private func queueCaption(_ item: QueueItem) -> String {
        var parts: [String]
        if item.uncertain == true {
            // Dispatch may already have landed; never imply a
            // plain failure that invites a resend.
            parts = ["发送未确认"]
        } else if item.state == "failed" {
            parts = ["发送失败"]
        } else if item.state == "sending" {
            parts = ["发送中"]
        } else if item.mode == "steer" {
            parts = [steerNowLabel]
        } else {
            parts = ["排队中"]
            if let state = item.state, state != "pending" {
                parts.append(state)
            }
        }
        if let error = item.error, !error.isEmpty { parts.append(error) }
        return parts.joined(separator: " · ")
    }

    /// Display label for a provider id (web emptyTranscript
    /// map); unknown ids pass through, so an already-labelled
    /// catalog value is untouched.
    private static func providerLabel(_ provider: String?) -> String? {
        guard let provider, !provider.isEmpty else { return nil }
        let labels = ["codex": "Codex", "claude": "Claude Code",
                      "claude-code": "Claude Code", "hermes": "Hermes",
                      "kimi": "Kimi", "agy": "Antigravity"]
        return labels[provider.lowercased()] ?? provider
    }

    // MARK: - Composer & send

    /// Composer + menu as a scrollable sheet. The old SwiftUI
    /// Menu held ~15 items anchored at the bottom composer;
    /// iOS kept it scrolled to the bottom, top items could not
    /// be reached (dragging up bounced back). A List sheet
    /// scrolls freely and every row is tappable.
    private var plusMenuSheet: some View {
        var rows: [ChatPlusRow] = [
            ChatPlusRow(title: "相机", icon: "camera") {
                showCamera = true
            },
            ChatPlusRow(title: "添加照片", icon: "photo") {
                showPhotoPicker = true
            },
            ChatPlusRow(title: "添加视频", icon: "video") {
                showVideoPicker = true
            },
            ChatPlusRow(title: "添加文件", icon: "doc") {
                showFileImporter = true
            },
        ]
        if pasteboardHasImage {
            rows.append(ChatPlusRow(
                title: "粘贴图片", icon: "doc.on.clipboard") {
                pasteImage()
            })
        }
        rows.append(ChatPlusRow(
            title: "模型管理 · \(chipText)", icon: "cpu") {
            showModels = true
        })
        if translateStore.isEnabled && isTranslatablePane {
            // Immersive has no model/译 chip row; this is
            // where direct mode gets switched on.
            rows.append(ChatPlusRow(
                title: "聊天翻译设置", icon: "character.bubble") {
                Task {
                    do {
                        try await translateStore.refresh()
                        showTranslateOptions = true
                    } catch {
                        self.error = error.localizedDescription
                    }
                }
            })
        }
        rows.append(ChatPlusRow(
            title: showComposerTools ? "收起工具行" : "快捷语 / 命令",
            icon: "slider.horizontal.3") {
            showComposerTools.toggle()
        })
        return ChatPlusSheet(
            title: "附件与模型", showRecentPhotos: true,
            onPickImage: { img in
                editItem = EditImageItem(image: img)
            },
            sections: [ChatPlusSection(rows: rows)])
    }

    /// Expanded tool row behind the composer's + button: model,
    /// quick phrases, skills/delegation shortcuts, interrupt.
    private var composerToolsRow: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                Button { showModels = true } label: {
                    Label(chipText, systemImage: "cpu").lineLimit(1)
                }
                Button { showQuick.toggle() } label: {
                    Label("快捷语", systemImage: "text.bubble")
                }
                Button {
                    draft = "/"
                    refocusComposer()
                } label: {
                    Label("/ 命令", systemImage: "slash.circle")
                }
                Button {
                    draft = "@"
                    refocusComposer()
                } label: {
                    Label("@ 委派", systemImage: "arrowshape.turn.up.right")
                }
                Button(role: .destructive) {
                    Task { try? await client.interrupt(pane: pane) }
                } label: {
                    Label("中断当前回合", systemImage: "stop.circle")
                }
            }
            .font(.caption)
            .buttonStyle(.bordered)
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
        }
        .background(Color.twSecondaryBackground.opacity(0.92))
        .reportChipRowFrame()
    }

    /// Immersive composer: one row — + (attachments/tools),
    /// input, send/stop, inside the shared ComposerShell whose
    /// top edge carries the activity capsule.
    private var composer: some View {
        ComposerShell(
            status: ComposerStatus(
                label: statusFrameText,
                kind: agentWorking || widgetOptimisticRunning
                    ? .busy
                    : activity == .needsAnswer ? .needsAnswer
                    : .idle,
                since: widgetGeneratingSince
                    ?? (agentWorking ? waitingSince : nil)),
            onTap: nil) {
            HStack(alignment: .bottom, spacing: 4) {
                Button { resignComposerForCover(); showPlusMenu = true } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 17, weight: .medium))
                        .foregroundStyle(.secondary)
                        .frame(width: 32, height: 32)
                }
                .accessibilityLabel("附件与工具")
                TextField(shellPasswordLocked
                          ? "密码请在终端输入"
                          : delegateTarget == nil
                          ? "发消息到 #\(pane.number.map(String.init) ?? pane.id)…（@ 委派，/ 命令）"
                          : "委派任务内容…",
                          text: $draft, axis: .vertical)
                    .lineLimit(1...5)
                    .textFieldStyle(.plain)
                    .font(.system(size: 15.5))
                    .padding(.vertical, 6)
                    .focused($composerFocused)
                    .disabled(shellPasswordLocked)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                    .onKeyPress(keys: [.return], phases: .down) { press in
                        if press.modifiers.contains(.command) {
                            send()
                            return .handled
                        }
                        return .ignored
                    }
                    .onKeyPress(.escape) {
                        Task { try? await client.interrupt(pane: pane) }
                        return .handled
                    }
                if agentWorking && draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    && attachments.isEmpty {
                    // Busy + empty composer: the send slot becomes Stop.
                    Button {
                        Task { try? await client.interrupt(pane: pane) }
                    } label: {
                        Image(systemName: "stop.fill")
                            .font(.system(size: 12, weight: .bold))
                            .foregroundStyle(.white)
                            .frame(width: 32, height: 32)
                            .background(Color.red, in: Circle())
                    }
                    .accessibilityLabel("停止当前回合")
                } else {
                    Button {
                        send()
                    } label: {
                        if sending {
                            ProgressView().controlSize(.small)
                        } else {
                            Image(systemName: "arrow.up")
                                .font(.system(size: 15, weight: .bold))
                                .foregroundStyle(.white)
                                .frame(width: 32, height: 32)
                                .background(canSend ? Color.accentColor : Color.secondary.opacity(0.35),
                                            in: Circle())
                        }
                    }
                    .disabled(!canSend)
                    .accessibilityLabel("发送")
                }
            }
        }
        .reportChipRowFrame()
    }

    private var canSend: Bool {
        if shellPasswordLocked { return false }
        if sending { return false }
        if attachments.contains(where: { if case .uploading = $0.state { return true }; return false }) {
            return false
        }
        if attachments.contains(where: { if case .failed = $0.state { return true }; return false }) {
            return false
        }
        return !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !attachments.isEmpty
    }

    private var translateChatKey: String {
        APIClient.translateChatKey(paneId: pane.id, session: transcriptSessionId,
                                   panePid: pane.panePid)
    }
    private var translateEffective: TranslateEffective {
        translateStore.effective(chatKey: translateChatKey)
    }
    private var isTranslatablePane: Bool {
        let provider = (pane.provider ?? providerName ?? pane.command ?? "").lowercased()
        let translatable = ["codex","claude","claude-code","hermes","kimi",
                            "agy","opencode","gemini","workbuddy","qwen"]
        return translatable.contains(provider) || provider.hasSuffix(".exe") &&
            translatable.contains(String(provider.dropLast(4)))
    }
    private func pollTranslation() async {
        while !Task.isCancelled {
            await translateStore.poll()
            refreshOriginals()
            maybeAutoTranslate()
            try? await Task.sleep(for: .seconds(30))
        }
    }
    private func refreshOriginals() {
        guard translateStore.isEnabled, let session = transcriptSessionId else { return }
        let map = translateStore.matchOriginals(pane: pane.id, session: session, messages: messages)
        if map != originalsByMessage { originalsByMessage = map }
    }
    private func maybeAutoTranslate() {
        guard translateStore.isEnabled, isTranslatablePane,
              translateEffective.autoIncoming, !waiting,
              let last = messages.last, last.role == "assistant",
              replyTranslations[last.id] == nil,
              !translatingReplies.contains(last.id) else { return }
        Task {
            try? await Task.sleep(for: .milliseconds(950))
            guard !waiting, messages.last?.id == last.id else { return }
            toggleReplyTranslation(last)
        }
    }
    private func toggleReplyTranslation(_ message: ChatMessage) {
        if replyTranslations[message.id] != nil {
            if replyTranslationHidden.contains(message.id) {
                replyTranslationHidden.remove(message.id)
            } else { replyTranslationHidden.insert(message.id) }
            return
        }
        guard let text = message.text, !text.isEmpty,
              !translatingReplies.contains(message.id) else { return }
        translatingReplies.insert(message.id)
        Task {
            do {
                let result = try await translateStore.translateReply(messageId: message.id, text: text)
                replyTranslations[message.id] = result
                replyTranslationSources[message.id] = translateStore.lastSourceLabel
                replyTranslationHidden.remove(message.id)
            } catch { self.error = error.localizedDescription }
            translatingReplies.remove(message.id)
        }
    }

    private func send() {
        guard canSend else { return }
        // Translation stage first: draft/bubble untouched until
        // preview confirms (web sendInput) — except direct
        // mode (0.118), which shows the original at once,
        // clears the composer and translates in the bubble.
        if delegateTarget == nil, isTranslatablePane, translateStore.isEnabled,
           !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            let typed = draft
            if translateStore.isDirectMode(text: typed,
                                           chatKey: translateChatKey) {
                startDirect(typed: typed)
                return
            }
            sending = true
            Task {
                do {
                    if let content = try await translateStore.outgoingText(typed, chatKey: translateChatKey) {
                        guard draft == typed else { error = "内容或会话已变化，未发送"; sending = false; return }
                        if content != typed, translateEffective.previewBeforeSend {
                            sending = false
                            translatePreview = TranslatePreviewItem(original: typed, translated: content, sourceLabel: translateStore.lastSourceLabel)
                            return
                        }
                        sending = false
                        performSend(typed: typed, content: content)
                        return
                    }
                } catch {
                    self.error = error.localizedDescription
                    sending = false
                    return
                }
                sending = false
                performSend(typed: typed, content: typed)
            }
            return
        }
        performSend(typed: draft, content: draft)
    }

    /// 0.118 direct send (web startDirect): the original
    /// bubble and its translation status appear immediately,
    /// the composer (and attachment strip) clear for the
    /// next message, and the job serializes behind earlier
    /// direct sends to this pane. `sending` stays false —
    /// the composer is never blocked by a translating bubble.
    private func startDirect(typed: String) {
        guard typed.count <= 16000 else {
            error = "单条翻译最多 16000 字"
            return
        }
        // Handoff drafts never queue or ride along with an
        // attachment announcement (web sendInput): the grant
        // text must land alone in an idle target. Draft and
        // attachments stay put so the user can retry as-is.
        if typed.hasPrefix("[TmuxWeb handoff v1 "),
           waiting || directStore.isBusy(paneId: pane.id)
            || !attachments.isEmpty {
            error = waiting || directStore.isBusy(paneId: pane.id)
                ? "请等目标空闲后再发送交接" : "交接草稿请单独发送"
            return
        }
        // Attachments are already uploaded; the job owns the
        // announcement line, never the live composer (web
        // prompt). Their presence also means direct input
        // even while busy, like performSend.
        let names = attachments.compactMap { item -> String? in
            if case .uploaded(let serverName) = item.state {
                return serverName
            }
            return nil
        }
        let prompt = names.isEmpty ? ""
            : "user uploaded file \u{201C}\(names.joined(separator: " & "))\u{201D}"
        attachments = []
        draft = ""
        error = nil
        directStore.submit(
            client: client, pane: pane,
            translateStore: translateStore,
            typed: typed, prompt: prompt,
            chatKey: translateChatKey,
            session: transcriptSessionId,
            messageIds: messages.map(\.id),
            anchorId: messages.last?.id,
            waiting: waiting)
        refocusComposer()
    }

    private func resendBubble(_ bubble: OptimisticMessage) {
        guard bubble.direct != nil else {
            resendOptimistic(bubble)
            return
        }
        // Fresh snapshot + this view's translation store; a
        // delivery failure reuses its exact translation, a
        // translation failure retranslates (web scheduleDirect).
        directStore.resend(
            paneId: pane.id, id: bubble.id,
            client: client, pane: pane,
            translateStore: translateStore,
            chatKey: translateChatKey,
            session: transcriptSessionId,
            messageIds: messages.map(\.id),
            anchorId: messages.last?.id,
            waiting: waiting)
    }

    private func performSend(typed: String, content: String) {
        guard canSend || !typed.isEmpty else { return }
        // Same handoff guard as startDirect (web sendInput),
        // checked on the typed text before the draft clears;
        // delegation to another pane is exempt, like web.
        if delegateTarget == nil,
           typed.hasPrefix("[TmuxWeb handoff v1 "),
           waiting || directStore.isBusy(paneId: pane.id)
            || !attachments.isEmpty {
            error = waiting || directStore.isBusy(paneId: pane.id)
                ? "请等目标空闲后再发送交接" : "交接草稿请单独发送"
            return
        }
        let pending = attachments
        let target = delegateTarget
        sending = true
        draft = ""
        refocusComposer()
        // Optimistic bubble appears immediately; reconciled against
        // the real user message when the transcript catches up.
        let bubbleId = UUID()
        var originalToken: UUID?
        if target == nil {
            optimistic.append(OptimisticMessage(id: bubbleId, text: typed,
                                                state: .sending, createdAt: Date()))
            if content != typed {
                originalToken = translateStore.rememberOriginal(
                    pane: pane.id, session: transcriptSessionId,
                    messageIds: messages.map(\.id), anchorId: messages.last?.id,
                    sentText: content, original: typed)
            }
        }
        Task {
            do {
                if let target {
                    guard pending.isEmpty else {
                        throw APIError.http(0, "附件属于当前 Chat，请先移除附件")
                    }
                    try await client.delegateMessage(caller: pane.id,
                                                     target: target.id,
                                                     text: typed)
                    delegateTarget = nil
                } else if !pending.isEmpty {
                    // Attachments already uploaded on add; reference
                    // the server names. Always direct-send, even busy.
                    let names = pending.compactMap { item -> String? in
                        if case .uploaded(let serverName) = item.state { return serverName }
                        return nil
                    }
                    let line = "user uploaded file \u{201C}\(names.joined(separator: " & "))\u{201D}"
                    let text = typed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        ? line : line + "\n\n" + content
                    setOptimistic(bubbleId, text: text)
                    let resp = try await client.sendInput(pane: pane, text: text)
                    applySubmitResult(bubbleId, resp: resp)
                    attachments = []
                } else if waiting || directStore.isBusy(paneId: pane.id) {
                    // isBusy bridges the poll lag after a direct
                    // delivery (web sets waiting synchronously).
                    try await client.enqueue(pane: pane, text: content)
                    optimistic.removeAll { $0.id == bubbleId }
                    await refreshQueue()
                } else {
                    let resp = try await client.sendInput(pane: pane, text: content)
                    applySubmitResult(bubbleId, resp: resp)
                }
                error = nil
            } catch {
                translateStore.forgetOriginal(token: originalToken)
                if target == nil {
                    setOptimistic(bubbleId, state: .failed(error.localizedDescription))
                } else {
                    self.error = error.localizedDescription
                    draft = typed
                }
            }
            sending = false
            refocusComposer()
        }
    }

    /// submitted==false splits by cause: retrying (background Enter
    /// retry owns it — never resend) vs pasted_not_submitted.
    private func applySubmitResult(_ id: UUID, resp: InputResponse) {
        if resp.submitted == false {
            if resp.retrying == true || resp.status == "retrying" {
                setOptimistic(id, state: .retrying(presses: 0))
            } else {
                setOptimistic(id, state: .failed("已粘贴但未提交（\(resp.status ?? "pasted_not_submitted")），点重发"))
            }
        } else {
            setOptimistic(id, state: .submitted)
        }
    }

    private func setOptimistic(_ id: UUID, state: OptimisticMessage.State? = nil,
                               text: String? = nil) {
        guard let idx = optimistic.firstIndex(where: { $0.id == id }) else { return }
        if let state { optimistic[idx].state = state }
        if let text { optimistic[idx].text = text }
    }

    private func resendOptimistic(_ bubble: OptimisticMessage) {
        setOptimistic(bubble.id, state: .sending)
        Task {
            do {
                let resp = try await client.sendInput(pane: pane, text: bubble.text)
                applySubmitResult(bubble.id, resp: resp)
            } catch {
                setOptimistic(bubble.id, state: .failed(error.localizedDescription))
            }
        }
    }

    // MARK: - Widget tap optimistic bubble + 生成中 (0.178)

    /// Same-frame user bubble + generating override; returns
    /// the bubble id as the rollback token. The server user
    /// row echoes the option text, so reconcileOptimistic
    /// retires the bubble exactly like a typed send.
    private func widgetTap(text: String) -> String {
        let bubbleId = UUID()
        if widgetGenerating.isEmpty {
            widgetGeneratingSince = Date()
            widgetBaselineAssistantIds = Set(
                messages.filter { $0.role == "assistant" }
                    .map(\.id))
        }
        widgetGenerating.insert(bubbleId)
        optimistic.append(OptimisticMessage(
            id: bubbleId, text: text, state: .sending,
            createdAt: Date()))
        error = nil
        // Safety expiry: server reply sync gives up after
        // ~2min; never strand the capsule on 生成中 if the
        // reply/waiting never lands.
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(150))
            widgetGenerating.remove(bubbleId)
            if widgetGenerating.isEmpty {
                widgetGeneratingSince = nil
                widgetBaselineAssistantIds = nil
            }
        }
        return bubbleId.uuidString
    }

    private func widgetTapSucceeded(token: String) {
        guard let bubbleId = UUID(uuidString: token) else {
            return
        }
        // Bubble flips to 已提交; the 生成中 override stays
        // until waiting/reply takes over (pollLoop).
        setOptimistic(bubbleId, state: .submitted)
    }

    /// Respond failed: remove the bubble and the generating
    /// override, surface the error (overlay here, plus under
    /// the re-enabled options in the widget view).
    private func widgetTapFailed(token: String,
                                 message: String) {
        if let bubbleId = UUID(uuidString: token) {
            optimistic.removeAll { $0.id == bubbleId }
            widgetGenerating.remove(bubbleId)
            if widgetGenerating.isEmpty {
                widgetGeneratingSince = nil
                widgetBaselineAssistantIds = nil
            }
        }
        error = message
    }

    private func clearWidgetGenerating() {
        guard !widgetGenerating.isEmpty else { return }
        widgetGenerating = []
        widgetGeneratingSince = nil
        widgetBaselineAssistantIds = nil
    }

    /// Drop optimistic bubbles whose real user message arrived
    /// (trimmed-text match, each real id consumed once, 10-minute
    /// window so an identical old message cannot eat a new bubble).
    private func reconcileOptimistic() {
        refreshOriginals()
        directStore.reconcile(paneId: pane.id, messages: messages)
        guard !optimistic.isEmpty else { return }
        let cutoff = Date().addingTimeInterval(-600)
        optimistic.removeAll { bubble in
            guard bubble.createdAt > cutoff else { return false }
            let wanted = bubble.text.trimmingCharacters(in: .whitespacesAndNewlines)
            guard let match = messages.first(where: { msg in
                msg.role == "user" && !consumedRealIds.contains(msg.id)
                    && (msg.text ?? "").trimmingCharacters(in: .whitespacesAndNewlines) == wanted
            }) else { return false }
            consumedRealIds.insert(match.id)
            return true
        }
    }

    // MARK: - Progress / model chip / tail / paging

    /// Capsule label for ComposerShell's top edge.
    private var statusFrameText: String {
        if !museApprovals.isEmpty { return "等待授权" }
        if agentWorking { return progressText }
        // Widget tap bridge until transcript waiting catches
        // up; the stop button stays on server agentWorking.
        if widgetOptimisticRunning { return "生成中…" }
        if activity == .needsAnswer { return "等待作答" }
        if isShellChatPane && !screenStatus.isEmpty {
            return screenStatus
        }
        return "idle"
    }

    private var progressText: String {
        let who = [Self.providerLabel(providerName), modelName]
            .compactMap { $0 }.filter { !$0.isEmpty }
            .joined(separator: " · ")
        return who.isEmpty ? "thinking…" : "thinking… \(who)"
    }

    private var modelChip: some View {
        HStack(spacing: 6) {
            Button { showModels = true } label: {
                HStack(spacing: 4) {
                    Image(systemName: "cpu")
                    Text(chipText).lineLimit(1)
                    Image(systemName: "chevron.up.chevron.down").font(.caption2)
                }
                .font(.caption)
                .padding(.horizontal, 9).padding(.vertical, 4)
                .background(.quaternary, in: Capsule())
            }
            .buttonStyle(.plain)
            if translateStore.isEnabled && isTranslatablePane {
                Button {
                    Task {
                        do { try await translateStore.refresh(); showTranslateOptions = true }
                        catch { self.error = error.localizedDescription }
                    }
                } label: {
                    // 0.118: rounded tint, background about a
                    // third shorter, tap area kept (frame).
                    Text("译").font(.caption.weight(.semibold))
                        .padding(.horizontal, 9).padding(.vertical, 2)
                        .background(translateEffective.outgoing || translateEffective.autoIncoming
                                    ? Color.accentColor.opacity(0.18) : Color.secondary.opacity(0.12),
                                    in: Capsule())
                        .foregroundStyle(translateEffective.outgoing || translateEffective.autoIncoming
                                         ? Color.accentColor : Color.secondary)
                        .frame(minWidth: 34, minHeight: 28)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("聊天翻译设置")
            }
            Spacer()
            if agentWorking {
                Text("忙碌 · 无附件发送入队").font(.caption2).foregroundStyle(.blue)
            }
        }
        .padding(.horizontal, 10)
        .padding(.top, 6)
        .reportChipRowFrame()
    }

    private var chipText: String {
        var parts: [String] = []
        if let provider = Self.providerLabel(
            catalog?.providerLabel ?? catalog?.provider ?? providerName) {
            parts.append(provider)
        }
        if let model = modelName ?? catalog?.currentPreset ?? catalog?.current,
           !model.isEmpty { parts.append(model) }
        if let effort = catalog?.currentEffort, !effort.isEmpty { parts.append(effort) }
        return parts.isEmpty ? "模型" : parts.joined(separator: " · ")
    }

    private func loadCatalog() async {
        catalog = try? await client.modelCatalog(pane: pane)
    }

    /// Mini preview polling: only while expanded (Web cancels
    /// its tail loop on collapse / mode switch; switching to
    /// the full-screen terminal destroys this view and cancels
    /// the task, so the two never poll or input at once).
    /// Quote a partial selection into the composer as a
    /// Markdown blockquote, appended (never overwriting the
    /// draft like 编辑重发), cursor after the quote.
    private func insertQuote(_ selected: String) {
        let quoted = selected.components(separatedBy: "\n")
            .map { $0.isEmpty ? ">" : "> " + $0 }
            .joined(separator: "\n")
        draft = draft.isEmpty ? quoted + "\n\n"
            : draft + (draft.hasSuffix("\n") ? "" : "\n")
                + quoted + "\n\n"
        refocusComposer()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
            savedComposerCursor = draft.utf16.count
            restoreComposerCursor()
        }
    }

    /// Shell-chat capture over the WebSocket (Web openCapture):
    /// server digest/backoff means idle panes send nothing,
    /// replacing 1.5s REST tail polling; frames carry the
    /// cursor/question. Reconnects with cookie re-mint.
    private func streamShellCapture() async {
        while !Task.isCancelled {
            guard isShellChatPane, pane.hasTerminal else {
                try? await Task.sleep(for: .milliseconds(400))
                continue
            }
            do {
                try await client.establishSession()
                let socket = try client.captureSocket(pane: pane)
                socket.resume()
                var first = shellCapture.isEmpty
                while !Task.isCancelled, isShellChatPane {
                    let message = try await socket.receive()
                    guard case .string(let text) = message,
                          let data = text.data(using: .utf8),
                          let frame = try? JSONDecoder().decode(
                            CaptureFrame.self, from: data),
                          frame.type == "capture",
                          let content = frame.content else { continue }
                    if frame.cursor != shellCursor {
                        shellCursor = frame.cursor
                    }
                    // Unchanged frame: skip plain/interaction
                    // scan over the whole capture.
                    if content == shellCapture, !first {
                        continue
                    }
                    let plain = ShellChat.plain(content)
                    let hint = frame.cursor?.sensitive == true
                        ? "password"
                        : ShellChat.interaction(plain)
                    let questionKind = frame.cursor?.question?.kind
                    if shellPasswordLocked != (hint == "password") {
                        shellPasswordLocked = hint == "password"
                    }
                    if content != shellCapture {
                        shellCapture = content
                        screenChangedAt = Date()
                    }
                    let label: String? =
                        hint == "password" ? "等待密码 · 请在终端输入"
                        : hint == "confirm" ? "可能在等待确认 · Y/N"
                        : hint == "continue" ? "可能在等待按键"
                        : questionKind == "text" ? "等待输入"
                        : questionKind == "confirm" ? "等待确认 · Y/N"
                        : questionKind == "continue" ? "等待按键"
                        : nil
                    let status = label
                        ?? (first ? "已同步"
                            : (screenChangedAt.map {
                                Date().timeIntervalSince($0) > 4.5
                               } == true ? "画面暂无变化" : "画面有更新"))
                    if status != screenStatus {
                        screenStatus = status
                    }
                    first = false
                }
                socket.cancel(with: .normalClosure, reason: nil)
            } catch {
                if !Task.isCancelled {
                    screenStatus = "重连中…"
                    shellPasswordLocked = false
                    try? await Task.sleep(for: .milliseconds(1500))
                }
            }
        }
    }

    private struct CaptureFrame: Decodable {
        var type: String?
        var content: String?
        var cursor: ShellCursor?
    }

    private func pollTail() async {
        while !Task.isCancelled {
            if isShellChatPane && pane.hasTerminal {
                // Capture arrives via streamShellCapture (WS);
                // just nap so mode switches cancel promptly.
                try? await Task.sleep(for: .milliseconds(500))
            } else if tailExpanded && pane.hasTerminal {
                do {
                    let fresh = try await client.tail(
                        pane: pane, lines: 12)
                    if fresh != tailText { tailText = fresh }
                    if tailError != nil { tailError = nil }
                } catch {
                    if tailText.isEmpty {
                        tailText = "暂时无法读取终端，稍后重试"
                    }
                    tailError = error.localizedDescription
                }
                try? await Task.sleep(for: .milliseconds(1500))
            } else {
                try? await Task.sleep(for: .milliseconds(300))
            }
        }
    }

    /// Web queueTailInput: keys are sent strictly in tap order
    /// through REST /key; a failure drops the rest of the queue
    /// and surfaces instead of silently swallowing input.
    private func enqueueTailKey(_ key: String) {
        tailKeyQueue.append(key)
        guard !tailKeySending else { return }
        tailKeySending = true
        Task {
            while !tailKeyQueue.isEmpty {
                let next = tailKeyQueue.removeFirst()
                do {
                    try await client.sendKey(pane: pane, key: next)
                    tailError = nil
                } catch {
                    tailKeyQueue.removeAll()
                    tailError = error.localizedDescription
                }
            }
            tailKeySending = false
            // Refresh immediately so the key's effect is visible
            // without waiting for the next poll tick.
            if tailExpanded,
               let text = try? await client.tail(pane: pane, lines: 12) {
                tailText = text
            }
        }
    }

    /// Explicit earlier only, cursor-paged (0.231.2):
    /// one `before` page of at most 40 rows, 500 expanded
    /// max. State commits only on a validated page; a
    /// 409/422 cursor means the baseline moved — drop
    /// cursor+signature so the next poll re-reads the
    /// live tail as the new baseline, keeping what is on
    /// screen until it lands. The previously-first
    /// message keeps its place so the user can keep
    /// scrolling up from where they were.
    private func loadEarlier(proxy: ScrollViewProxy) async {
        guard hasMore, !loadingEarlier else { return }
        let perfSpan = PerfProbe.begin("loadEarlier"); defer { PerfProbe.end(perfSpan) }
        guard let cursor = beforeCursor,
              let session = transcriptSessionId, !session.isEmpty,
              let pageLimit = TailSwitchLogic.earlierPageLimit(
                loadedCount: messages.count) else {
            if liveTailLanded, beforeCursor == nil,
               messages.count < TailSwitchLogic.maxLimit {
                // Live tail landed but carried no cursor:
                // a pre-0.231.2 (legacy) host. Actionable
                // upgrade hint, never a wider limit guess.
                error = "服务器未提供历史游标，请将服务器升级到 0.231.2 后重试。"
            } else if messages.count < TailSwitchLogic.maxLimit {
                // No cursor yet (first poll still in
                // flight, or a pre-contract cache seed):
                // the live tail supplies one.
                error = "请刷新最近消息后重试。"
            }
            return
        }
        let generation = transcriptGeneration
        loadingEarlier = true
        let anchorMessage = messages.first
        let anchor = anchorMessage?.id
        restoringAnchor = anchor
        atBottom = false
        pinnedToBottom = false
        defer {
            restoringAnchor = nil
            loadingEarlier = false
        }
        do {
            let resp = try await client.transcriptWindowed(
                pane: pane, signature: nil, since: nil, wait: 0,
                limit: pageLimit, before: cursor,
                cachedSession: session)
            // Generation gate BEFORE any state write,
            // success path included: a stale page (session
            // B already loaded) writes nothing, not even
            // an error.
            guard !Task.isCancelled,
                  transcriptGeneration == generation,
                  beforeCursor == cursor,
                  transcriptSessionId == session else {
                return
            }
            guard resp.sessionId == session,
                  let older = resp.messages,
                  let mergedIds = TailSwitchLogic.mergedEarlierIds(
                    currentIds: messages.map(\.id),
                    olderIds: older.map(\.id),
                    requestedLimit: pageLimit) else {
                error = "历史记录已变化，请刷新后重试。"
                return
            }
            let known = Set(messages.map(\.id))
            var seen = Set<String>()
            let fresh = older.filter {
                !known.contains($0.id) && seen.insert($0.id).inserted
            }
            let merged = fresh + messages
            _ = mergedIds
            messages = merged
            tailWindow = max(tailWindow, merged.count)
            beforeCursor = resp.beforeCursor
            hasMore = resp.hasMore ?? false
            error = nil
            AppLog.log("transcript", "earlier pane=\(pane.id) "
                       + "msgs ->\(merged.count) "
                       + "hasMore=\(hasMore)")
            let target = anchorMessage.flatMap { old in
                merged.first { $0.id == old.id }?.id
            } ?? anchor
            if let target {
                // One scroll after layout settles: repeated
                // early scrolls drift as lazy rows above the
                // anchor render and grow.
                try? await Task.sleep(for: .milliseconds(600))
                guard !Task.isCancelled,
                      transcriptGeneration == generation
                else { return }
                var t = Transaction()
                t.disablesAnimations = true
                withTransaction(t) {
                    proxy.scrollTo(target, anchor: .top)
                }
            }
        } catch is CancellationError {
            return
        } catch {
            // Failure path is generation-gated too: a late
            // error for session A must not clear session
            // B's cursor/signature or set B's error.
            guard !Task.isCancelled,
                  transcriptGeneration == generation,
                  beforeCursor == cursor,
                  transcriptSessionId == session else {
                return
            }
            if case let APIError.http(code, _) = error,
               code == 409 || code == 422 {
                // Cursor stale / session changed / invalid:
                // contract requires a new baseline. Keep the
                // displayed rows; bump the generation so an
                // in-flight older poll cannot undo the
                // reset, and let the next poll (signature
                // cleared) replace them with the live tail.
                transcriptGeneration += 1
                beforeCursor = nil
                signature = nil
                self.error = "历史记录已变化，请刷新后重试。"
            } else {
                self.error = error.localizedDescription
            }
            AppLog.log("transcript", "earlier-error pane=\(pane.id) "
                       + "detail=\(error.localizedDescription)")
        }
    }

    // MARK: - Attachment upload-on-add

    private func addAttachment(fileURL: URL, preferredName: String? = nil) {
        let name = uniqueAttachmentName(preferredName ?? fileURL.lastPathComponent)
        let item = PendingAttachment(name: name, fileURL: fileURL,
                                     state: .uploading(0))
        attachments.append(item)
        startUpload(item)
    }

    private func uniqueAttachmentName(_ name: String) -> String {
        let taken = Set(attachments.map(\.name))
        guard taken.contains(name) else { return name }
        let ns = name as NSString
        let ext = ns.pathExtension
        let stem = ext.isEmpty ? name : ns.deletingPathExtension
        var n = 1
        while true {
            let candidate = ext.isEmpty ? "\(stem)-\(n)" : "\(stem)-\(n).\(ext)"
            if !taken.contains(candidate) { return candidate }
            n += 1
        }
    }

    private func startUpload(_ item: PendingAttachment) {
        Task {
            do {
                let scoped = item.fileURL.startAccessingSecurityScopedResource()
                defer { if scoped { item.fileURL.stopAccessingSecurityScopedResource() } }
                let data = try Data(contentsOf: item.fileURL)
                let serverName = try await client.uploadAttachmentWithProgress(
                    pane: pane, data: data, name: item.name) { progress in
                    Task { @MainActor in
                        if let idx = attachments.firstIndex(where: { $0.id == item.id }),
                           case .uploading = attachments[idx].state {
                            attachments[idx].state = .uploading(progress)
                        }
                    }
                }
                if let idx = attachments.firstIndex(where: { $0.id == item.id }) {
                    attachments[idx].state = .uploaded(serverName)
                }
            } catch {
                if let idx = attachments.firstIndex(where: { $0.id == item.id }) {
                    attachments[idx].state = .failed(error.localizedDescription)
                }
            }
        }
    }

    private func retryAttachment(_ item: PendingAttachment) {
        if let idx = attachments.firstIndex(where: { $0.id == item.id }) {
            attachments[idx].state = .uploading(0)
        }
        startUpload(item)
    }

    private func removeAttachment(_ item: PendingAttachment) {
        attachments.removeAll { $0.id == item.id }
        if case .uploaded(let serverName) = item.state {
            Task { try? await client.deleteUpload(pane: pane, name: serverName) }
        }
    }

    private func pasteImage() {
        guard let image = UIPasteboard.general.image,
              let data = image.pngData() else { return }
        let name = "pasted-\(Self.photoStamp()).png"
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(name)
        if (try? data.write(to: url)) != nil {
            addAttachment(fileURL: url, preferredName: name)
        }
    }

    private func refreshQueue() async {
        if let resp = try? await client.queueFull(pane: pane) {
            // Guarded assignment: @State set to an equal value
            // still invalidates the whole Chat body (4s poll).
            let items = resp.items ?? []
            if items != queueItems { queueItems = items }
            if resp.native != nativeQueue {
                nativeQueue = resp.native
            }
        }
    }

    private func pollQueue() async {
        while !Task.isCancelled {
            await refreshQueue()
            try? await Task.sleep(for: .seconds(4))
        }
    }

    private func delete(_ item: QueueItem) {
        Task {
            do {
                try await client.deleteQueueItem(pane: pane, item: item)
                await refreshQueue()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func steer(_ item: QueueItem) {
        Task {
            do {
                try await client.steerQueueItem(pane: pane, item: item)
                await refreshQueue()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    /// Watch the status sweep for this pane; when it flips to
    /// needs-input / a pending prompt, present the answer sheet
    /// (once per distinct question).
    private func pollAnswerState() async {
        while !Task.isCancelled {
            syncRelayScope()
            let scope = relayGate.scope
            let generation = relayGate.generation
            if let sweep = try? await client.paneStatusSweep(sender: pane.id),
               !Task.isCancelled,
               relayGate.accepts(generation: generation, scope: scope),
               relayScope == scope {
                // Sender updates apply even when the sweep
                // omits this pane's own row; only the
                // activity/answer state needs `mine`.
                var outbound = (sweep.outbound ?? [])
                    .filter { $0.parent == pane.id }
                for index in outbound.indices {
                    outbound[index].duration = nil
                }
                if outbound != outboundCalls { outboundCalls = outbound }
                if let mine = (sweep.panes ?? [])
                    .first(where: { $0.id == pane.id }) {
                if mine.activity != paneStatus?.activity
                    || mine.wantsAnswer != paneStatus?.wantsAnswer {
                    paneStatus = mine
                }
                if mine.wantsAnswer {
                    let key = mine.prompt?.revision ?? mine.prompt?.title ?? "needs-input"
                    if key != presentedKey && !showAnswer {
                        presentedKey = key
                        showAnswer = true
                    }
                } else {
                    // Resolved: the next question may reuse the key,
                    // and a stale inline card must not linger.
                    if presentedKey != nil, showAnswer { showAnswer = false }
                    presentedKey = nil
                }
                }
            }
            try? await Task.sleep(for: .seconds(9))
        }
    }

    /// Server resend record drives the newest retrying bubble.
    private func applyResend(_ resend: ResendState?) {
        guard let resend, let status = resend.status else { return }
        guard let idx = optimistic.lastIndex(where: {
            if case .retrying = $0.state { return true }
            if case .sending = $0.state { return true }
            return false
        }) else { return }
        switch status {
        case "retrying":
            optimistic[idx].state = .retrying(presses: resend.presses ?? 0)
        case "submitted":
            optimistic[idx].state = .submitted
        case "failed", "superseded":
            optimistic[idx].state = .failed("重试发送失败（\(resend.reason ?? status)），点重发")
        default:
            break
        }
    }

    private static var timestampCache: [String: Date] = [:]
    private static let timestampLock = NSLock()

    private static func parseTimestamp(_ raw: String?) -> Date? {
        guard let raw, !raw.isEmpty else { return nil }
        if let epoch = Double(raw) {
            return Date(timeIntervalSince1970: epoch > 1e12 ? epoch / 1000 : epoch)
        }
        timestampLock.lock()
        let hit = timestampCache[raw]
        timestampLock.unlock()
        if let hit { return hit }
        var parsed = SharedFormat.parseISO(raw)
        if let parsed {
            timestampLock.lock()
            if timestampCache.count > 1000 { timestampCache.removeAll() }
            timestampCache[raw] = parsed
            timestampLock.unlock()
        }
        return parsed
    }

    /// Sender ledger refresh at the web cadence (9s). The key
    /// mirrors web refreshSenderLedger: pane + session + first
    /// visible timestamp + has_more; a changed key resets the
    /// revision so the server resends the full call list.
    private func pollRelayLedger() async {
        while !Task.isCancelled {
            syncRelayScope()
            if let session = transcriptSessionId, !session.isEmpty {
                let first = messages.lazy
                    .compactMap { RelayTimeline.epoch($0.timestamp) }
                    .first ?? 0
                let key = "\(pane.id)|\(session)|\(first)|\(hasMore)"
                if key != relayLedgerKey {
                    relayLedgerKey = key
                    relayRevision = ""
                }
                let scope = relayGate.scope
                let generation = relayGate.generation
                let requestedHasMore = hasMore
                if let result = try? await client.relayHistory(
                    pane: pane, session: session, first: first,
                    hasMore: requestedHasMore, revision: relayRevision),
                   !Task.isCancelled,
                   relayGate.accepts(generation: generation,
                                     scope: scope),
                   relayScope == scope,
                   transcriptSessionId == session,
                   hasMore == requestedHasMore,
                   relayLedgerKey == key,
                   (messages.lazy
                       .compactMap { RelayTimeline.epoch($0.timestamp) }
                       .first ?? 0) == first {
                    // Late results for a previous account /
                    // pane / native session (or a moved
                    // history window) are discarded above.
                    if let revision = result.revision { relayRevision = revision }
                    if let calls = result.calls, calls != relayCalls {
                        relayCalls = calls
                    }
                }
            }
            try? await Task.sleep(for: .seconds(9))
        }
    }

    /// Compact native tool steps (0.101.0 Web parity): summary
    /// row, tap expands the last 32 calls with status and time.
    @ViewBuilder
    private func toolStepsCard(_ steps: ToolSteps) -> some View {
        let items = Array((steps.items ?? []).suffix(32))
        // Latest actual event; concurrent calls return out of order.
        let last = items.max {
            (Self.parseTimestamp($0.returnedAt ?? $0.timestamp) ?? .distantPast)
                < (Self.parseTimestamp($1.returnedAt ?? $1.timestamp)
                   ?? .distantPast)
        }
        if let last {
            let failed = items.filter { $0.status == "failed" }.count
            let pending = items.filter { $0.status == "called" }.count
            let lastAt = Self.parseTimestamp(last.returnedAt ?? last.timestamp)
            let age = lastAt.map { Int(Date().timeIntervalSince($0)) }
            let busy = agentWorking && messages.last?.turnFinal != true
            let quiet = busy && (age ?? 0) >= 90
            let state = quiet ? "等待更新" : busy ? "工作中" : "最近活动"
            VStack(alignment: .leading, spacing: 0) {
                Button {
                    withAnimation(.easeInOut(duration: 0.18)) {
                        toolStepsExpanded.toggle()
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: toolStepsExpanded
                              ? "chevron.down" : "chevron.right")
                            .font(.caption2.weight(.semibold))
                        Text(state)
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(quiet ? Color.orange
                                             : busy ? Color.green
                                             : Color.secondary)
                        Text(Self.toolStepLabel(last))
                            .font(.caption)
                            .lineLimit(1)
                        Spacer()
                        if let age {
                            Text(Self.toolStepAge(age))
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }
                        Text("\(steps.truncated == true ? "最近 " : "")\(items.count) 步 · \(Self.toolStepStatus(last.status))\(pending > 0 && last.status != "called" ? " · \(pending) 项未返回" : "")\(failed > 0 ? " · \(failed) 项失败" : "")")
                            .font(.caption2)
                            .foregroundStyle(failed > 0 ? Color.red
                                             : Color.secondary)
                            .lineLimit(1)
                    }
                    .foregroundStyle(.primary)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                if toolStepsExpanded {
                    Divider().padding(.vertical, 6)
                    ForEach(Array(items.enumerated()), id: \.offset) { _, step in
                        HStack(spacing: 6) {
                            Image(systemName: step.status == "failed"
                                  ? "xmark" : step.status == "returned"
                                  ? "checkmark" : "arrow.right")
                                .font(.caption2)
                                .foregroundStyle(step.status == "failed"
                                                 ? Color.red : Color.secondary)
                            Text(Self.toolStepLabel(step))
                                .font(.caption)
                                .lineLimit(1)
                            Spacer()
                            Text(Self.toolStepStatus(step.status)
                                 + Self.toolStepDuration(step))
                                .font(.caption2)
                                .foregroundStyle(step.status == "failed"
                                                 ? Color.red : Color.secondary)
                            if let at = Self.toolStepTime(step.returnedAt ?? step.timestamp) {
                                Text(at).font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .padding(.vertical, 2)
                    }
                }
            }
            .padding(10)
            .background(Color.secondary.opacity(0.08),
                        in: RoundedRectangle(cornerRadius: 10))
        }
    }

    private static func toolStepStatus(_ status: String?) -> String {
        status == "failed" ? "失败" : status == "returned" ? "已返回" : "已调用"
    }

    private static func toolStepTime(_ raw: String?) -> String? {
        guard let raw, let date = parseTimestamp(raw) else { return nil }
        return (Calendar.current.isDateInToday(date)
            ? SharedFormat.hourMinute
            : SharedFormat.monthDayHourMinute).string(from: date)
    }

    private static func toolStepAge(_ age: Int) -> String {
        if age < 3 { return "刚刚" }
        if age < 60 { return "\(age) 秒前" }
        if age < 3600 { return "\(age / 60) 分钟前" }
        return toolStepTime(SharedFormat.isoPlain.string(
            from: Date().addingTimeInterval(-Double(age)))) ?? ""
    }

    private static func toolStepDuration(_ step: ToolStep) -> String {
        guard let start = parseTimestamp(step.timestamp),
              let end = parseTimestamp(step.returnedAt) else { return "" }
        let seconds = Int(end.timeIntervalSince(start).rounded())
        return seconds >= 1 ? " · \(seconds)s" : ""
    }

    /// Same label maps as Web console-app.js stepLabel (0.102.0).
    private static func toolStepLabel(_ step: ToolStep) -> String {
        var short = step.name
        for prefix in ["functions.", "collaboration."] {
            if short.hasPrefix(prefix) {
                short = String(short.dropFirst(prefix.count))
            }
        }
        if let program = step.program {
            let programs: [String: String] = [
                "python": "运行 Python", "python3": "运行 Python",
                "node": "运行脚本", "ruby": "运行脚本", "perl": "运行脚本",
                "bash": "运行脚本", "sh": "运行脚本", "zsh": "运行脚本",
                "ps": "查看进程", "top": "查看进程", "sleep": "等待",
                "ls": "列出目录", "head": "读取文件", "cat": "读取文件",
                "tail": "读取文件", "rg": "搜索内容", "grep": "搜索内容",
                "find": "查找文件", "make": "构建项目", "cmake": "构建项目",
                "ninja": "构建项目", "pytest": "运行测试",
                "curl": "访问网络", "wget": "访问网络",
                "ssh": "远程连接", "scp": "传输文件",
            ]
            return (programs[program] ?? "运行命令") + " · " + (step.preview ?? program)
        }
        if short.lowercased() == "process_manage", let action = step.action {
            let processes: [String: String] = [
                "wait": "等待进程", "poll": "检查进程", "status": "检查进程",
                "list": "列出进程", "log": "读取进程日志",
                "logs": "读取进程日志", "kill": "终止进程",
                "stop": "停止进程", "read": "读取进程输出",
                "send": "发送进程输入", "write": "写入进程输入",
                "submit": "提交进程输入",
            ]
            if let label = processes[action] {
                return label + " · " + action
            }
        }
        if short.lowercased() == "tool_call" {
            return (step.batch ?? 0) > 1
                ? "批量调用 \(step.batch ?? 0) 个工具" : "调用工具"
        }
        if short.hasPrefix("mcp__") {
            return "MCP · " + short.dropFirst(5)
                .replacingOccurrences(of: "__", with: " / ")
        }
        let actions: [String: String] = [
            "bash": "运行命令", "shell": "运行命令", "terminal": "运行命令",
            "exec": "运行命令",
            "exec_command": "运行命令", "shell_command": "运行命令",
            "run_command": "运行命令", "execute_command": "运行命令",
            "read": "读取文件", "readfile": "读取文件", "read_file": "读取文件",
            "readmediafile": "读取文件", "view_image": "读取文件",
            "edit": "编辑文件", "editfile": "编辑文件", "edit_file": "编辑文件",
            "multi_edit": "编辑文件", "multiedit": "编辑文件",
            "apply_patch": "编辑文件", "patch": "编辑文件",
            "str_replace_file": "编辑文件", "strreplacefile": "编辑文件",
            "write": "写入文件", "write_file": "写入文件", "writefile": "写入文件",
            "glob": "查找文件", "ls": "查找文件",
            "list_directory": "查找文件", "globdirectory": "查找文件",
            "grep": "搜索内容", "search": "搜索内容",
            "search_files": "搜索内容", "file_search": "搜索内容",
            "websearch": "搜索网页", "web_search": "搜索网页",
            "searchweb": "搜索网页",
            "webfetch": "读取网页", "web_fetch": "读取网页",
            "web_extract": "读取网页", "fetchurl": "读取网页",
            "todowrite": "更新计划", "todo_write": "更新计划",
            "update_plan": "更新计划", "todo": "更新计划",
            "task": "派出子 Agent", "agent": "派出子 Agent",
            "spawn_agent": "派出子 Agent", "delegate_task": "派出子 Agent",
            "subagent": "派出子 Agent", "launch_agent": "派出子 Agent",
            "createagent": "派出子 Agent", "runagent": "派出子 Agent",
            "wait_agent": "等待子 Agent", "waitagent": "等待子 Agent",
            "taskoutput": "等待子 Agent",
            "send_input": "通知子 Agent", "send_message": "通知子 Agent",
            "sendmessage": "通知子 Agent", "followup_task": "通知子 Agent",
            "resume_agent": "恢复子 Agent",
            "close_agent": "停止子 Agent", "interrupt_agent": "停止子 Agent",
            "taskstop": "停止子 Agent",
            "process_manage": "管理后台进程",
            "wait": "检查进度", "write_stdin": "检查进度",
            "job_output": "检查进度",
            "multi_tool_use.parallel": "批量调用",
            "image_generation": "生成图片",
        ]
        let suffix = (step.agents ?? 0) > 1 ? " × \(step.agents ?? 0)" : ""
        let hint = step.preview ?? short
        if let action = actions[short.lowercased()] {
            return action + suffix + " · " + hint
        }
        return "调用工具" + suffix + " · " + hint
    }

    /// Long-poll loop per CONTRACT.md (0.231.2 windowed):
    /// live reads are the 40-row tail with sig + since +
    /// wait. Unchanged stubs cost a few dozen bytes;
    /// incremental responses append (cursor/has_more of
    /// the tail page must not overwrite the expanded
    /// history state); a fresh tail retains paged prefix
    /// rows only on same-session overlap (acceptTail),
    /// otherwise it replaces the list wholesale.
    private func pollLoop() async {
        // First read is an authoritative tail only (limit=40,
        // wait=0, no sig/since): a cached bare last ID can be
        // stale/shifted, and a 200-row full read made switching
        // to remote panes stall. No automatic widening; earlier
        // history is explicit cursor paging (loadEarlier).
        var firstRead = true
        while !Task.isCancelled {
            let pollGeneration = transcriptGeneration
            do {
                let resp = try await client.transcriptWindowed(
                    pane: pane,
                    signature: firstRead ? nil : signature,
                    since: firstRead ? nil : messages.last?.id,
                    wait: firstRead ? 0 : 20,
                    limit: TailSwitchLogic.initialLimit)
                // A→B→A: this view's task is cancelled on
                // switch; a late response must not write
                // state or cache for the new entry. A
                // baseline reset (loadEarlier 409/422) or
                // session rotation during the flight also
                // discards it whole: it must not undo the
                // reset. The next poll is the new baseline.
                if Task.isCancelled { return }
                if transcriptGeneration != pollGeneration {
                    continue
                }
                firstRead = false
                var adoptedChange = false
                let priorSession = transcriptSessionId
                let priorCursor = beforeCursor
                let priorHasMore = hasMore
                PerfProbe.mark(resp.unchanged == true ? "pollSame" : "pollNew", value: resp.messages?.count ?? 0)
                // Guard every assignment: equal-value @State
                // writes still re-render the whole chat, and
                // long-poll returns are frequent while streaming.
                if let sig = resp.signature, sig != signature {
                    signature = sig
                }
                if let sessionId = resp.sessionId,
                   sessionId != transcriptSessionId {
                    if transcriptSessionId != nil {
                        // Rotation: in-flight older work
                        // (loadEarlier) is now stale.
                        transcriptGeneration += 1
                    }
                    transcriptSessionId = sessionId
                }
                if let w = resp.waiting, w != waiting { waiting = w }
                // has_more/before_cursor commit with the tail
                // below, never from an unchanged stub or an
                // incremental slice (both describe the tail
                // page, not the expanded history).
                if let provider = resp.provider,
                   provider != providerName { providerName = provider }
                if let model = resp.model, model != modelName {
                    modelName = model
                }
                if let questions = resp.openQuestions,
                   questions != openQuestions {
                    openQuestions = questions
                }
                if let steps = resp.toolSteps, steps != toolSteps {
                    toolSteps = steps
                }
                waitingSince = waiting ? Self.parseTimestamp(resp.waitingSince) ?? waitingSince : nil
                applyResend(resp.resend)
                if resp.unchanged == true {
                    // Held server-side (long_poll) or instant stub for
                    // a remote pane — throttle the latter.
                    if resp.longPoll != true {
                        try? await Task.sleep(for: .seconds(2))
                    }
                } else if resp.incremental == true, let new = resp.messages {
                    // Known rows are replaced in place, not
                    // dropped: widgets added/selected on an
                    // existing row ride this slice (0.176).
                    if let merged = WidgetLogic.mergeIncremental(
                        current: messages, incoming: new) {
                        let capped = merged.count > TailSwitchLogic.maxLimit
                            ? Array(merged.suffix(TailSwitchLogic.maxLimit))
                            : merged
                        AppLog.log("transcript", "incremental pane=\(pane.id) "
                                   + "msgs \(messages.count)->\(capped.count)")
                        if capped != messages {
                            messages = capped
                            adoptedChange = true
                        }
                        if capped.count >= TailSwitchLogic.maxLimit,
                           !hasMore {
                            hasMore = true
                        }
                    }
                } else if let full = resp.messages {
                    if full.isEmpty, !messages.isEmpty,
                       resp.hasMore == true {
                        AppLog.log("transcript", "empty-page-ignored "
                                   + "pane=\(pane.id) keeping=\(messages.count)")
                        // Inconsistent empty page (has_more
                        // with no messages): keep what is on
                        // screen instead of blanking the chat;
                        // the next poll retries. A genuinely
                        // empty session arrives as 409 below or
                        // as empty with has_more false.
                    } else {
                        let retain = TailSwitchLogic.retainedPrefixCount(
                            priorIds: messages.map(\.id),
                            tailIds: full.map(\.id),
                            sameSession: resp.sessionId != nil
                                && resp.sessionId == priorSession,
                            hasCursor: priorCursor != nil,
                            tailHasMore: resp.hasMore == true)
                        let accepted = retain > 0
                            ? Array(messages.prefix(retain)) + full
                            : full
                        if accepted.count != messages.count {
                            AppLog.log("transcript", "full pane=\(pane.id) "
                                       + "msgs \(messages.count)->\(accepted.count) "
                                       + "retain=\(retain) "
                                       + "hasMore=\(resp.hasMore ?? false)")
                        }
                        if accepted != messages {
                            messages = accepted
                            adoptedChange = true
                        }
                        liveTailLanded = true
                        if retain > 0 {
                            // Paged prefix kept: cursor and
                            // has_more still describe its
                            // first row, not the tail's.
                            if beforeCursor != priorCursor {
                                beforeCursor = priorCursor
                            }
                            if hasMore != priorHasMore {
                                hasMore = priorHasMore
                            }
                        } else {
                            if beforeCursor != resp.beforeCursor {
                                beforeCursor = resp.beforeCursor
                            }
                            let more = resp.hasMore ?? false
                            if hasMore != more { hasMore = more }
                        }
                        emptySession = full.isEmpty
                    }
                }
                if !messages.isEmpty { emptySession = false }
                if adoptedChange, !messages.isEmpty {
                    // Single serialized, generation-checked
                    // writer, after validation/merge only:
                    // unchanged and ignored responses never
                    // rewrite the cache, and only the last
                    // 40 rows are captured.
                    let identity = cacheIdentity(
                        session: transcriptSessionId)
                    let generation = OfflineCache
                        .nextTranscriptGeneration(
                            identity: identity)
                    OfflineCache.saveTranscriptTail(
                        identity: identity,
                        tail: Array(messages.suffix(
                            TailSwitchLogic.initialLimit)),
                        totalCount: messages.count,
                        provider: providerName,
                        model: modelName,
                        hasMore: hasMore,
                        beforeCursor: beforeCursor,
                        generation: generation)
                }
                reconcileOptimistic()
                // Widget 生成中 handoff: waiting=true means the
                // server owns the status; a new assistant
                // message past the tap baseline is the reply
                // landing complete. waiting=false alone must
                // not clear it -- that is the gap it bridges.
                // Guarded on a live token, so idle polls pay
                // nothing.
                if !widgetGenerating.isEmpty {
                    if waiting {
                        clearWidgetGenerating()
                    } else if let baseline =
                                widgetBaselineAssistantIds,
                              messages.contains(where: {
                                  $0.role == "assistant"
                                      && !baseline.contains($0.id)
                              }) {
                        clearWidgetGenerating()
                    }
                }
                error = nil
            } catch is CancellationError {
                return
            } catch {
                // A late failure from before a baseline
                // reset/rotation writes nothing.
                if transcriptGeneration != pollGeneration {
                    continue
                }
                // Fetch failure (500/network) never clears
                // displayed messages. If nothing is on screen
                // yet, fall back to the cached tail (it may
                // have been seeded empty by a poisoned cache
                // write before this fix, or landed after init)
                // so a failing server still shows the last
                // known transcript under a small error hint
                // (ui37). The one exception is the authoritative
                // empty-session 409 below.
                AppLog.log("transcript", "error pane=\(pane.id) "
                           + "msgs=\(messages.count) "
                           + "detail=\(error.localizedDescription)")
                if Self.isAuthoritativeEmptySessionError(error) {
                    // Server says this session has no messages
                    // yet (web dropStaleTranscript): whatever is
                    // on screen or in the offline cache belongs
                    // to another session (pane id reused, fresh
                    // Codex chat) and must not keep posing as
                    // this conversation. Optimistic bubbles
                    // stay — a just-sent first message is not
                    // stale. Poll again in 5s, like web.
                    if !messages.isEmpty { messages = [] }
                    if signature != nil { signature = nil }
                    if transcriptSessionId != nil {
                        transcriptSessionId = nil
                    }
                    if hasMore { hasMore = false }
                    if beforeCursor != nil { beforeCursor = nil }
                    if toolSteps != nil { toolSteps = nil }
                    if waiting { waiting = false }
                    if waitingSince != nil { waitingSince = nil }
                    if providerName != nil { providerName = nil }
                    if modelName != nil { modelName = nil }
                    transcriptGeneration += 1
                    OfflineCache.purgeTranscript(
                        identity: cacheIdentity(
                            session: transcriptSessionId))
                    if !emptySession { emptySession = true }
                    if self.error != nil { self.error = nil }
                    try? await Task.sleep(for: .seconds(5))
                    continue
                }
                if Self.isEmptySessionError(error) {
                    // Other 409 new-session details keep the
                    // grey guide and whatever is on screen;
                    // no cache reseed (the cache may belong
                    // to the pane's previous session). Web
                    // retries the empty state every 5s.
                    if !emptySession { emptySession = true }
                    if self.error != nil { self.error = nil }
                    try? await Task.sleep(for: .seconds(5))
                    continue
                } else {
                    if messages.isEmpty,
                       let cached = OfflineCache.cachedTranscript(
                           identity: cacheIdentity(
                               session: transcriptSessionId)),
                       let cachedMessages = cached.messages,
                       !cachedMessages.isEmpty {
                        messages = cachedMessages
                        hasMore = cached.hasMore ?? hasMore
                        if transcriptSessionId == nil {
                            transcriptSessionId = cached.sessionId
                        }
                        if beforeCursor == nil {
                            beforeCursor = cached.beforeCursor
                        }
                        if providerName == nil {
                            providerName = cached.provider
                        }
                        if modelName == nil {
                            modelName = cached.model
                        }
                    }
                    self.error = error.localizedDescription
                }
                try? await Task.sleep(for: .seconds(3))
            }
        }
    }

    /// Web EMPTY_SESSION: the server's authoritative "this
    /// session is empty" 409, preserved across federation hops
    /// precisely so clients drop the stale cache. Only this
    /// exact detail clears messages/cache; the looser
    /// start-up details below do not.
    private static func isAuthoritativeEmptySessionError(
        _ error: Error) -> Bool {
        guard case let APIError.http(code, detail) = error else {
            return false
        }
        return code == 409
            && detail == "this session has no messages yet"
    }

    /// Web emptyTranscript: 409 with a not-yet-started message
    /// (or the EMPTY_SESSION detail) is a new session, not a
    /// read failure.
    private static func isEmptySessionError(_ error: Error) -> Bool {
        guard case let APIError.http(code, detail) = error,
              code == 409 else { return false }
        let startMessages: Set<String> = [
            "this session has no messages yet",
            "Codex transcript not found",
            "could not determine Claude session id",
            "Hermes session not found",
            "could not determine Kimi session id",
            "structured transcript is not supported for this pane",
        ]
        return startMessages.contains(detail)
    }

    private var emptySessionNotice: some View {
        let label = Self.providerLabel(
            providerName ?? pane.provider ?? pane.command)
        return VStack(spacing: 8) {
            Image(systemName: "bubble.left.and.bubble.right")
                .font(.largeTitle).foregroundStyle(.tertiary)
            Text(label.map { "新的 \($0) 对话" } ?? "新对话")
                .font(.headline)
            Text("这是一个新会话。在下方提问，或告诉我你想完成什么。")
                .font(.subheadline).foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
            Button("开始提问") { refocusComposer() }
                .buttonStyle(.borderedProminent)
        }
        .frame(maxWidth: .infinity)
        .padding(.horizontal, 24)
        .padding(.vertical, 16)
    }
}

struct PendingAttachment: Identifiable {
    enum State {
        case uploading(Double)
        case uploaded(String)
        case failed(String)
    }

    let id = UUID()
    let name: String
    let fileURL: URL
    var state: State = .uploading(0)

    var isImage: Bool {
        ["png", "jpg", "jpeg", "gif", "webp", "heic", "heif"]
            .contains((name as NSString).pathExtension.lowercased())
    }
}

extension APIClient {
    /// @-delegation to another pane (web sendDelegation).
    func delegateMessage(caller: String, target: String, text: String) async throws {
        try await extSendVoid(try extRequest(
            "/api/relay/message", method: "POST",
            jsonBody: ["caller": caller, "target": target, "text": text,
                       "submit": true, "delegate": true,
                       "agent_only": true, "return_result": true]))
    }

    /// Attachment bytes: GET /api/panes/{id}/uploads/{name}
    /// (`thumb` asks for the 320px sidecar preview).
    func uploadData(pane: Pane, name: String, thumb: Bool = false) async throws -> Data {
        let encoded = name.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? name
        return try await extSendData(try extRequest(
            "/api/panes/\(pane.encodedId)/uploads/\(encoded)",
            query: thumb ? [URLQueryItem(name: "thumb", value: "1")] : []))
    }

    func uploadThumb(pane: Pane, name: String) async throws -> Data {
        try await uploadData(pane: pane, name: name, thumb: true)
    }

    /// Download an uploaded attachment to a temp file for
    /// ShareLink (share / save to Files or Photos).
    func downloadUpload(pane: Pane, name: String) async throws -> URL {
        // Direct-first like other file chips; uploads live in
        // <pane cwd>/upload_files, fall back to uploads endpoint.
        let data: Data
        if let cwd = pane.path, !cwd.isEmpty,
           let routed = try? await rawFileDataRouted(
               pane: pane, path: cwd + "/upload_files/" + name) {
            data = routed.0
        } else {
            data = try await uploadData(pane: pane, name: name)
        }
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("tmuxweb-downloads", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let dest = dir.appendingPathComponent(name.isEmpty ? "file" : name)
        try data.write(to: dest, options: .atomic)
        return dest
    }
}

struct TranslatePreviewItem: Identifiable {
    let id = UUID()
    let original: String
    let translated: String
    var sourceLabel: String? = nil
}

struct MessageRow: View, Equatable {
    // Closures/client are not render inputs; everything that
    // changes pixels is compared. Without this, every composer
    // keystroke re-rendered all ~40 tail rows (inline Markdown
    // parse + UITextView attributed rebuild per block). The
    // widget optimistic callbacks are excluded on the same
    // basis: they only mutate parent @State storage (shared
    // across view copies), so a retained closure stays correct.
    static func == (lhs: MessageRow, rhs: MessageRow) -> Bool {
        lhs.pane.id == rhs.pane.id
            && lhs.message == rhs.message
            && lhs.highlighted == rhs.highlighted
            && lhs.highlightPieces == rhs.highlightPieces
            && lhs.highlightStrong == rhs.highlightStrong
            && lhs.themeRaw == rhs.themeRaw
            && lhs.translation == rhs.translation
            && lhs.translationSource == rhs.translationSource
            && lhs.translationHidden == rhs.translationHidden
            && lhs.translationBusy == rhs.translationBusy
            && lhs.translationView == rhs.translationView
            && lhs.sentOriginal == rhs.sentOriginal
            && lhs.sentView == rhs.sentView
            && lhs.showTranslateButton == rhs.showTranslateButton
    }

    let client: APIClient
    let pane: Pane
    let message: ChatMessage
    var highlighted = false
    /// Search pieces to mark inline; non-empty only on hits.
    var highlightPieces: [String] = []
    var highlightStrong = false
    var onEdit: ((String) -> Void)?
    var onQuote: ((String) -> Void)?
    var translation: String?
    var translationSource: String?
    var translationHidden = false
    var translationBusy = false
    var translationView = "both"
    var sentOriginal: String?
    var sentView = "both"
    var showTranslateButton = false
    var onTranslate: (() -> Void)?
    var onWidgetTap: ((String) -> String)?
    var onWidgetSuccess: ((String) -> Void)?
    var onWidgetFailure: ((String, String) -> Void)?
    /// 「复制全部」success feedback, reverts after 1.4s (web
    /// copyFeedback timer).
    // Compared in == so a theme change re-renders the footer
    // icon (ChatTimestampLabel reads the same storage itself).
    @AppStorage("appTheme") private var themeRaw = AppTheme.warm.rawValue

    var body: some View {
        if let wire = RelayWire.parse(message) {
            RelayWireRow(wire: wire)
        } else if message.role == "activity" || message.role == "audit" {
            HStack(alignment: .top, spacing: 6) {
                Image(systemName: message.role == "audit" ? "checkmark.shield" : "bolt")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                Text(plainHighlighted(message.text ?? ""))
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                Spacer()
                timestampLabel
            }
            .padding(.horizontal, 4)
        } else if message.role == "delivery" {
            HStack(alignment: .top, spacing: 6) {
                Image(systemName: "paperplane.fill")
                    .font(.caption)
                    .foregroundStyle(.green)
                VStack(alignment: .leading, spacing: 2) {
                    Text("已交付").font(.caption2.weight(.semibold)).foregroundStyle(.green)
                    if let text = message.text, !text.isEmpty {
                        MarkdownView(text: text,
                                     highlightPieces: highlightPieces,
                                     highlightStrong: highlightStrong,                                     imageResolver: resolveChatImage,

                                     onQuote: onQuote)
                    }
                }
                Spacer()
                timestampLabel
            }
            .padding(10)
            .background(Color.green.opacity(0.07),
                        in: RoundedRectangle(cornerRadius: 10))
        } else if message.isSystemNotice {
            // status / interaction rows: centered system capsule.
            HStack {
                Spacer()
                Text(plainHighlighted(message.text ?? message.kind ?? ""))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 10).padding(.vertical, 4)
                    .background(.quaternary, in: Capsule())
                Spacer()
            }
        } else {
            // User: right-aligned tinted glass bubble.
            // Assistant: left-aligned soft neutral bubble.
            // Tool rows stay plain (label + text).
            Group {
                if isUser {
                    HStack(alignment: .bottom, spacing: 0) {
                        Spacer(minLength: 56)
                        VStack(alignment: .trailing, spacing: 3) {
                            userBubble
                            if message.failed == true { failedLabel }
                            messageActions(expand: false)
                        }
                    }
                } else {
                    VStack(alignment: .leading, spacing: 3) {
                        if message.role == "tool" || message.failed == true {
                            HStack(spacing: 6) {
                                if message.role == "tool" {
                                    Text(roleLabel)
                                        .font(.caption2.weight(.semibold))
                                        .foregroundStyle(.tertiary)
                                }
                                if message.failed == true { failedLabel }
                            }
                        }
                        if message.role == "assistant" {
                            if !bodyText.isEmpty
                                || !(message.widgets ?? []).isEmpty {
                                assistantBubble
                            }
                        } else {
                            if !bodyText.isEmpty {
                                MarkdownView(text: bodyText,
                                             highlightPieces: highlightPieces,
                                             highlightStrong: highlightStrong,                                             imageResolver: resolveChatImage,

                                             onQuote: onQuote)
                                    .foregroundStyle(Color.twLabel)
                                    .padding(highlighted ? 8 : 0)
                                    .background(highlighted ? Color.yellow.opacity(0.14) : Color.clear,
                                                in: RoundedRectangle(cornerRadius: 12))
                            }
                            if !bodyText.isEmpty {
                                RelatedFilesView(client: client, pane: pane, text: bodyText)
                            }
                        }
                        // Web .msg-actions: time at the left,
                        // copy-all pushed to the bottom-right
                        // corner. The assistant bubble leaves a
                        // 28pt trailing spacer, so the footer
                        // stops at the bubble's trailing edge.
                        messageActions(expand: true)
                            .padding(.trailing,
                                     message.role == "assistant" ? 28 : 0)
                        if message.turnFinal == true {
                            Divider().padding(.top, 6)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            // No contextMenu on the bubble/row: it wins the
            // long press over partial text selection (真机
            // 选不中). Body text is a selectable UITextView
            // (copy/quote edit menu); whole-message actions
            // live in the footer (复制全部/编辑 + footer menu).
        }
    }

    @ViewBuilder
    private var museWidgets: some View {
        if let widgets = message.widgets, !widgets.isEmpty,
           pane.id.hasPrefix("muse:") {
            MuseWidgetsView(
                api: client,
                sid: String(pane.id.dropFirst(5)),
                widgets: widgets,
                assistantMessageId: message.remoteId,
                onOptimisticTap: onWidgetTap,
                onOptimisticSuccess: onWidgetSuccess,
                onOptimisticFailure: onWidgetFailure)
        }
    }

    /// Markdown local image: absolute / ~/ paths go to the raw
    /// endpoint as-is (server expands ~ against the pane host),
    /// relative paths join the pane cwd; a bare file name falls
    /// back to the uploads endpoint.
    private func resolveChatImage(_ source: String) async -> UIImage? {
        let candidates: [String]
        if source.hasPrefix("/") || source.hasPrefix("~/") {
            candidates = [source]
        } else if let base = pane.path, !base.isEmpty {
            candidates = [base + "/" + source, source]
        } else {
            candidates = [source]
        }
        for path in candidates {
            if let data = try? await client.rawFileData(pane: pane, path: path),
               let image = ImageDecode.downsampled(data) {
                return image
            }
        }
        let name = (source as NSString).lastPathComponent
        if let data = try? await client.uploadData(pane: pane, name: name) {
            return ImageDecode.downsampled(data)
        }
        return nil
    }

    private func plainHighlighted(_ text: String) -> AttributedString {
        InlineMarkdown.applyingHighlight(
            to: AttributedString(text),
            pieces: highlightPieces, strong: highlightStrong)
    }

    private var failedLabel: some View {
        Label("失败", systemImage: "exclamationmark.triangle.fill")
            .font(.caption2)
            .foregroundStyle(.red)
    }

    private var userBubble: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let sentOriginal, sentView != "only" {
                Text(sentOriginal).textSelection(.enabled)
                Divider()
            }
            if !attachmentNames.isEmpty {
                attachmentChips
            }
            if !bodyText.isEmpty {
                MarkdownView(text: bodyText,
                             highlightPieces: highlightPieces,
                             highlightStrong: highlightStrong,                             imageResolver: resolveChatImage,

                             onQuote: onQuote)
            }
        }
        .foregroundStyle(Color.twLabel)
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
        .glassUserBubble(highlighted: highlighted,
                         failed: message.failed == true)
    }

    /// Left-aligned soft bubble; trailing spacer keeps it
    /// from spanning the full row like the old plain text.
    /// File chips live inside the bubble under the reply.
    private var assistantBubble: some View {
        HStack(alignment: .bottom, spacing: 0) {
            VStack(alignment: .leading, spacing: 6) {
                if !bodyText.isEmpty
                    && !(translationView == "only" && translation != nil && !translationHidden) {
                    MarkdownView(text: bodyText,
                                 highlightPieces: highlightPieces,
                                 highlightStrong: highlightStrong, imageResolver: resolveChatImage,
                                 onQuote: onQuote)
                }
                if let translation, !translationHidden {
                    Divider()
                    MarkdownView(text: translation, onQuote: onQuote)
                    if let translationSource {
                        Text(translationSource)
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                }
                museWidgets
                RelatedFilesView(client: client, pane: pane,
                                 text: bodyText)
            }
            .foregroundStyle(Color.twLabel)
            .padding(.horizontal, 13)
            .padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .assistantBubble(highlighted: highlighted,
                             failed: message.failed == true)
            Spacer(minLength: 28)
        }
    }

    /// Parse the leading `user uploaded file “a & b”` line (web
    /// composer format) back into attachment names.
    private var attachmentNames: [String] {
        guard message.role == "user",
              let first = (message.text ?? "").components(separatedBy: "\n").first,
              first.hasPrefix("user uploaded file \u{201C}"),
              first.hasSuffix("\u{201D}") else { return [] }
        let inner = first.dropFirst("user uploaded file \u{201C}".count).dropLast()
        return inner.components(separatedBy: " & ")
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
    }

    /// Message text minus the attachment announcement line.
    private var bodyText: String {
        let text = WidgetLogic.stripTokens(message.text ?? "")
        guard !attachmentNames.isEmpty else { return text }
        let lines = text.components(separatedBy: "\n")
        return lines.dropFirst()
            .joined(separator: "\n")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var attachmentChips: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(attachmentNames, id: \.self) { name in
                    AttachmentChip(client: client, pane: pane, name: name)
                }
            }
        }
    }

    // MARK: - Message actions (shared ChatMessageFooter)

    /// Footer under the bubble (web .msg-actions): shared with
    /// structured Chat; whole-message actions live here, never
    /// in a bubble context menu that would steal selection.
    private func messageActions(expand: Bool) -> some View {
        ChatMessageFooter(
            timestamp: ChatTimestamp.parse(message.timestamp),
            expand: expand,
            isUser: isUser,
            text: message.text ?? "",
            onEdit: onEdit.map { edit in
                { edit(message.text ?? "") }
            },
            onQuote: onQuote.map { quote in
                { quote(message.text ?? "") }
            },
            translateTitle: showTranslateButton
                && message.role == "assistant"
                ? translationBusy ? "翻译中…"
                : translation == nil ? "翻译"
                : translationHidden ? "显示译文"
                : translationView == "only" ? "查看原文"
                : "收起译文"
                : nil,
            onTranslate: onTranslate)
    }

    private var timestampLabel: some View {
        ChatTimestampLabel(
            date: ChatTimestamp.parse(message.timestamp))
    }

    private var roleLabel: String {
        switch message.role {
        case "user": return "你"
        case "assistant": return "助手"
        case "tool": return "工具"
        default: return message.role ?? "—"
        }
    }

    private var isUser: Bool { message.role == "user" }
}

/// Pane Chat upload chip: tap opens the shared
/// FilePreviewView (image/md/html/pdf/video/text preview +
/// download in its toolbar, same as Files/RelatedFiles);
/// long-press shares directly.
struct AttachmentChip: View {
    let client: APIClient
    let pane: Pane
    let name: String
    @State private var thumb: UIImage?
    @State private var sheetItem: SheetItem?
    @State private var loading = false
    @State private var error: String?

    // One sheet only: two .sheet modifiers on one view
    // conflict and one silently never presents.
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

    private var isImage: Bool {
        ["png", "jpg", "jpeg", "gif", "webp", "heic", "heif"]
            .contains((name as NSString).pathExtension.lowercased())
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
                } else if loading {
                    ProgressView().frame(width: 44, height: 44)
                } else {
                    Image(systemName: isImage ? "photo" : "doc")
                        .foregroundStyle(.secondary)
                        .frame(width: 44, height: 44)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(name).font(.caption).lineLimit(1)
                    Text("点击预览")
                        .font(.caption2).foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(.quaternary, in: RoundedRectangle(cornerRadius: 8))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("附件 \(name)，点击预览")
        .contextMenu {
            Button {
                Task { await share() }
            } label: {
                Label("分享 / 保存", systemImage: "square.and.arrow.up")
            }
        }
        .task {
            guard isImage, thumb == nil,
                  let data = try? await client.uploadThumb(pane: pane, name: name) else { return }
            thumb = ImageDecode.downsampled(data)
        }
        .sheet(item: $sheetItem) { item in
            switch item {
            case .preview:
                FilePreviewView(
                    client: client,
                    entry: FileEntry(name: name, path: name),
                    dataLoader: {
                        try await client.uploadData(pane: pane, name: name)
                    },
                    downloadLoader: {
                        try await client.downloadUpload(pane: pane, name: name)
                    })
            case .share(let url):
                ShareSheet(url: url)
                    .presentationDetents([.large])
            }
        }
        .alert("无法打开", isPresented: Binding(get: { error != nil }, set: { if !$0 { error = nil } })) {
            Button("好") { error = nil }
        } message: {
            Text(error ?? "")
        }
    }

    private func share() async {
        loading = true
        defer { loading = false }
        do {
            sheetItem = .share(
                try await client.downloadUpload(pane: pane, name: name))
        } catch {
            self.error = error.localizedDescription
        }
    }
}

private struct ShareSheet: UIViewControllerRepresentable {
    let url: URL
    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [url], applicationActivities: nil)
    }
    func updateUIViewController(_ vc: UIActivityViewController, context: Context) {}
}


// MARK: - Optimistic bubbles

/// Everything a 0.118 direct-translate job owns, snapshotted
/// at submit (web direct object): the typed original, the
/// attachment announcement line, and the chat identity the
/// delivery must still match. `translated` is filled once
/// and reused verbatim by an explicit resend after a
/// delivery failure — only the translation request is safe
/// to replay, never a guessed retranslation.
struct DirectSendPayload {
    var typed: String
    var prompt: String
    var chatKey: String
    var session: String?
    var messageIds: [String]
    var anchorId: String?
    var waitingAtSubmit: Bool
    var translated: String?

    /// What the bubble shows before translation lands.
    var display: String {
        prompt.isEmpty ? typed : prompt + "\n\n" + typed
    }
}

struct OptimisticMessage: Identifiable {
    enum State {
        case sending
        case submitted
        case retrying(presses: Int)
        case failed(String)
        /// Direct only: queued behind an earlier direct send
        /// to the same pane, translating, or retrying the
        /// translation (retry = extra attempt, 1...3).
        case translating(queued: Bool, retry: Int)
        /// Direct only: translation never delivered; the
        /// original was not sent. Resend or remove.
        case translateFailed(String)
    }

    let id: UUID
    var text: String
    var state: State
    let createdAt: Date
    var direct: DirectSendPayload? = nil
    /// Original shown above the translation once delivered
    /// (web tr-original; only when the original cache is on).
    var originalText: String? = nil
}

struct OptimisticRow: View {
    let bubble: OptimisticMessage
    var onResend: () -> Void
    var onRemove: (() -> Void)? = nil

    var body: some View {
        // Same iMessage bubble as a landed user message.
        HStack(alignment: .bottom, spacing: 0) {
            Spacer(minLength: 56)
            VStack(alignment: .trailing, spacing: 3) {
                if !bubble.text.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        if let original = bubble.originalText,
                           original != bubble.text {
                            Text(original).textSelection(.enabled)
                            Divider()
                        }
                        MarkdownView(text: bubble.text)
                    }
                    .foregroundStyle(Color.twLabel)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 9)
                    .glassUserBubble(failed: isFailed)
                }
                HStack(spacing: 6) {
                    statusLabel
                    Text(bubble.createdAt, format: .dateTime.hour().minute())
                        .font(.caption2.monospaced()).foregroundStyle(.tertiary)
                    if isResendable {
                        Button("重发", action: onResend)
                            .font(.caption.weight(.semibold))
                    }
                    if isResendable, let onRemove {
                        Button("移除", action: onRemove)
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                    }
                }
            }
        }
        .opacity(isPending ? 0.75 : 1)
    }

    private var isFailed: Bool {
        switch bubble.state {
        case .failed, .translateFailed: return true
        default: return false
        }
    }

    private var isResendable: Bool {
        switch bubble.state {
        case .failed, .translateFailed: return true
        default: return false
        }
    }

    private var isPending: Bool {
        switch bubble.state {
        case .sending, .retrying, .translating: return true
        case .submitted, .failed, .translateFailed: return false
        }
    }

    @ViewBuilder
    private var statusLabel: some View {
        switch bubble.state {
        case .translating(let queued, let retry):
            HStack(spacing: 3) {
                ProgressView().controlSize(.mini)
                Text(retry > 0 ? "翻译重试 \(retry)/3"
                     : queued ? "等待翻译" : "翻译中…")
            }
            .font(.caption2).foregroundStyle(.secondary)
            .accessibilityLabel(retry > 0 ? "翻译重试 \(retry)/3"
                                : queued ? "等待翻译" : "翻译中")
        case .sending:
            HStack(spacing: 3) {
                ProgressView().controlSize(.mini)
                Text("发送中…")
            }
            .font(.caption2).foregroundStyle(.secondary)
        case .submitted:
            Label("已提交", systemImage: "checkmark")
                .font(.caption2).foregroundStyle(.secondary)
        case .retrying(let presses):
            HStack(spacing: 3) {
                ProgressView().controlSize(.mini)
                Text(presses > 0 ? "服务器重试发送中（第 \(presses) 次）…" : "服务器重试发送中…")
            }
            .font(.caption2).foregroundStyle(.orange)
        case .failed(let reason), .translateFailed(let reason):
            Label(reason, systemImage: "exclamationmark.triangle.fill")
                .font(.caption2).foregroundStyle(.red)
                .lineLimit(2)
        }
    }
}

/// 0.118 direct-translate sends, mirroring web directSends +
/// pendingMessages: one serial chain per pane (translation
/// and the handoff to input/queue both inside the chain, so
/// same-pane order is submission order), bubbles kept in
/// app-session memory so leaving the pane stops an
/// undelivered job but keeps it resendable on return, and
/// nothing persisted — an app restart drops pending direct
/// sends like a web page refresh. Main-actor only; it
/// publishes solely on bubble transitions (submit, retry
/// label, delivery, failure), so typing never pays for it.
@MainActor
final class DirectSendStore: ObservableObject {
    static let shared = DirectSendStore()

    @Published private(set) var bubblesByPane:
        [String: [OptimisticMessage]] = [:]

    private var tails: [String: Task<Void, Never>] = [:]
    private var tailTokens: [String: UUID] = [:]
    /// The pane whose Chat is on screen and its chat key;
    /// a job may deliver only while both still match.
    private var activePaneId: String?
    private var activeChatKey: String?
    /// Panes a direct delivery just made busy, bridging the
    /// transcript poll lag (web sets waiting synchronously).
    /// Expiry only matters when waiting was never observed:
    /// by then the view's own waiting flag owns the decision.
    private var busyUntil: [String: Date] = [:]
    private var consumedRealIds: [String: Set<String>] = [:]

    func bubbles(paneId: String) -> [OptimisticMessage] {
        bubblesByPane[paneId] ?? []
    }

    func isBusy(paneId: String) -> Bool {
        (busyUntil[paneId] ?? .distantPast) > Date()
    }

    func activate(paneId: String, chatKey: String, waiting: Bool) {
        activePaneId = paneId
        activeChatKey = chatKey
        if !waiting { busyUntil[paneId] = nil }
    }

    func deactivate(paneId: String) {
        // A pane swap activates the new pane before the old
        // view disappears; only clear our own activation.
        guard activePaneId == paneId else { return }
        activePaneId = nil
        activeChatKey = nil
    }

    func updateChatKey(paneId: String, chatKey: String) {
        if activePaneId == paneId { activeChatKey = chatKey }
    }

    func noteWaiting(paneId: String, waiting: Bool) {
        if !waiting { busyUntil[paneId] = nil }
    }

    /// Web dismiss: only a failed direct bubble can be
    /// removed, never one still translating or delivering.
    func remove(paneId: String, id: UUID) {
        guard let bubble = bubbles(paneId: paneId)
            .first(where: { $0.id == id }),
              bubble.direct != nil else { return }
        switch bubble.state {
        case .failed, .translateFailed:
            bubblesByPane[paneId]?.removeAll { $0.id == id }
            if bubblesByPane[paneId]?.isEmpty == true {
                bubblesByPane[paneId] = nil
            }
        default:
            return
        }
    }

    func submit(client: APIClient, pane: Pane,
                translateStore: TranslationStore,
                typed: String, prompt: String,
                chatKey: String, session: String?,
                messageIds: [String], anchorId: String?,
                waiting: Bool) {
        let payload = DirectSendPayload(
            typed: typed, prompt: prompt, chatKey: chatKey,
            session: session, messageIds: messageIds,
            anchorId: anchorId, waitingAtSubmit: waiting,
            translated: nil)
        let bubble = OptimisticMessage(
            id: UUID(), text: payload.display,
            state: .translating(queued: tails[pane.id] != nil,
                                retry: 0),
            createdAt: Date(), direct: payload)
        bubblesByPane[pane.id, default: []].append(bubble)
        schedule(paneId: pane.id, id: bubble.id, client: client,
                 pane: pane, translateStore: translateStore)
    }

    /// Explicit resend of a failed direct bubble: refresh the
    /// snapshot from the live view, keep any translation a
    /// delivery failure already produced, rejoin the pane's
    /// serial chain at the back.
    func resend(paneId: String, id: UUID,
                client: APIClient, pane: Pane,
                translateStore: TranslationStore,
                chatKey: String, session: String?,
                messageIds: [String], anchorId: String?,
                waiting: Bool) {
        guard var bubble = bubbles(paneId: paneId)
            .first(where: { $0.id == id }),
              var payload = bubble.direct else { return }
        switch bubble.state {
        case .failed, .translateFailed: break
        default: return
        }
        payload.chatKey = chatKey
        payload.session = session
        payload.messageIds = messageIds
        payload.anchorId = anchorId
        payload.waitingAtSubmit = waiting
        bubble.direct = payload
        bubble.text = payload.display
        bubble.originalText = nil
        bubble.state = .translating(queued: tails[paneId] != nil,
                                    retry: 0)
        replace(paneId: paneId, bubble: bubble)
        schedule(paneId: paneId, id: id, client: client,
                 pane: pane, translateStore: translateStore)
    }

    /// Drop delivered direct bubbles whose real user message
    /// arrived. Translating / failed bubbles never reconcile
    /// (web reconcilePending exclusions): a failure stays
    /// until the user resends or removes it.
    func reconcile(paneId: String, messages: [ChatMessage]) {
        guard var rows = bubblesByPane[paneId], !rows.isEmpty
        else { return }
        let cutoff = Date().addingTimeInterval(-600)
        var consumed = consumedRealIds[paneId] ?? []
        let before = rows.count
        rows.removeAll { bubble in
            switch bubble.state {
            case .sending, .submitted, .retrying: break
            default: return false
            }
            guard bubble.createdAt > cutoff else { return false }
            let wanted = bubble.text.trimmingCharacters(
                in: .whitespacesAndNewlines)
            guard let match = messages.first(where: { msg in
                msg.role == "user" && !consumed.contains(msg.id)
                    && (msg.text ?? "").trimmingCharacters(
                        in: .whitespacesAndNewlines) == wanted
            }) else { return false }
            consumed.insert(match.id)
            return true
        }
        guard rows.count != before else { return }
        consumedRealIds[paneId] = consumed
        bubblesByPane[paneId] = rows.isEmpty ? nil : rows
    }

    private func schedule(paneId: String, id: UUID,
                          client: APIClient, pane: Pane,
                          translateStore: TranslationStore) {
        let previous = tails[paneId]
        let token = UUID()
        tailTokens[paneId] = token
        tails[paneId] = Task { @MainActor in
            await previous?.value
            await self.run(paneId: paneId, id: id, client: client,
                           pane: pane,
                           translateStore: translateStore)
            if self.tailTokens[paneId] == token {
                self.tails[paneId] = nil
                self.tailTokens[paneId] = nil
            }
        }
    }

    private func replace(paneId: String, bubble: OptimisticMessage) {
        guard let idx = bubblesByPane[paneId]?
            .firstIndex(where: { $0.id == bubble.id }) else { return }
        bubblesByPane[paneId]?[idx] = bubble
    }

    private func update(paneId: String, id: UUID,
                        _ mutate: (inout OptimisticMessage) -> Void) {
        guard var bubble = bubblesByPane[paneId]?
            .first(where: { $0.id == id }) else { return }
        mutate(&bubble)
        replace(paneId: paneId, bubble: bubble)
    }

    private func run(paneId: String, id: UUID,
                     client: APIClient, pane: Pane,
                     translateStore: TranslationStore) async {
        guard let bubble = bubbles(paneId: paneId)
            .first(where: { $0.id == id }),
              let payload = bubble.direct else { return }
        // No longer queued once the chain reaches this job.
        update(paneId: paneId, id: id) {
            $0.state = .translating(queued: false, retry: 0)
        }
        // Web active(): same pane still selected, same chat
        // key, direct mode still in effect. A payload sent
        // before the session id was known (pid key) matches
        // on pane alone until delivery pins the session.
        let isActive: @MainActor () -> Bool = { [weak self] in
            guard let self, self.activePaneId == paneId else {
                return false
            }
            if payload.session != nil,
               self.activeChatKey != payload.chatKey {
                return false
            }
            return translateStore.isDirectMode(
                text: payload.typed,
                chatKey: self.activeChatKey ?? payload.chatKey)
        }
        var delivering = false
        var originalToken: UUID?
        do {
            let content: String
            if let translated = payload.translated {
                // Explicit delivery retries reuse the exact
                // translation (web runDirect).
                content = translated
            } else {
                content = try await translateStore.translateDirect(
                    text: payload.typed, isActive: isActive,
                    onRetry: { [weak self] retry in
                        self?.update(paneId: paneId, id: id) {
                            $0.state = .translating(queued: false,
                                                    retry: retry)
                        }
                    })
                update(paneId: paneId, id: id) {
                    $0.direct?.translated = content
                }
            }
            guard isActive() else {
                throw TranslationError.message("对话或翻译设置已变化")
            }
            let text = payload.prompt.isEmpty
                ? content : payload.prompt + "\n\n" + content
            originalToken = translateStore.rememberOriginal(
                pane: paneId, session: payload.session,
                messageIds: payload.messageIds,
                anchorId: payload.anchorId,
                sentText: text, original: payload.typed)
            update(paneId: paneId, id: id) {
                $0.text = text
                $0.originalText = originalToken == nil
                    ? nil : payload.typed
                $0.state = .sending
            }
            delivering = true
            if payload.prompt.isEmpty,
               payload.waitingAtSubmit || isBusy(paneId: paneId) {
                // Busy: the existing server queue owns it from
                // here; the bubble leaves like web's 已排队.
                try await client.enqueue(pane: pane, text: text)
                busyUntil[paneId] = Date().addingTimeInterval(90)
                bubblesByPane[paneId]?.removeAll { $0.id == id }
                if bubblesByPane[paneId]?.isEmpty == true {
                    bubblesByPane[paneId] = nil
                }
            } else {
                busyUntil[paneId] = Date().addingTimeInterval(90)
                let resp = try await client.sendInput(
                    pane: pane, text: text)
                update(paneId: paneId, id: id) {
                    if resp.submitted == false {
                        $0.state = (resp.retrying == true
                                    || resp.status == "retrying")
                            ? .retrying(presses: 0)
                            : .failed("已粘贴但未提交（\(resp.status ?? "pasted_not_submitted")），点重发")
                    } else {
                        $0.state = .submitted
                    }
                }
            }
        } catch {
            translateStore.forgetOriginal(token: originalToken)
            if delivering {
                // The outcome is unknown; never auto-retry a
                // delivery (web 发送未确认，请核对后重发).
                update(paneId: paneId, id: id) {
                    $0.state = .failed("发送未确认，请核对后重发")
                }
            } else {
                let status = (error as? APIError)?.statusCode
                let reason = !isActive()
                    ? "会话或设置已变化，未发送"
                    : (status.map { (400..<500).contains($0) } == true
                       ? error.localizedDescription
                       : "翻译失败，未发送")
                update(paneId: paneId, id: id) {
                    $0.state = .translateFailed(reason)
                }
            }
        }
    }
}

// MARK: - Attachment upload with progress

/// URLSession delegate reporting upload byte progress; the task is
/// driven through a continuation so callers stay async.
private final class UploadProgressDelegate: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    var onProgress: ((Double) -> Void)?
    var continuation: CheckedContinuation<(Data, URLResponse), Error>?
    private var received = Data()

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    didSendBodyData bytesSent: Int64,
                    totalBytesSent: Int64,
                    totalBytesExpectedToSend: Int64) {
        guard totalBytesExpectedToSend > 0 else { return }
        onProgress?(Double(totalBytesSent) / Double(totalBytesExpectedToSend))
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask,
                    didReceive data: Data) {
        received.append(data)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    didCompleteWithError error: Error?) {
        if let error {
            continuation?.resume(throwing: error)
        } else if let response = task.response {
            continuation?.resume(returning: (received, response))
        } else {
            continuation?.resume(throwing: APIError.http(0, "上传无响应"))
        }
        continuation = nil
    }
}

extension APIClient {
    /// Upload into `<pane cwd>/upload_files/` reporting 0...1
    /// progress. Files over the single-shot cap fall back to the
    /// chunked uploader with coarse per-chunk progress.
    func uploadAttachmentWithProgress(
        pane: Pane, data: Data, name: String,
        onProgress: @escaping @Sendable (Double) -> Void
    ) async throws -> String {
        var cwd = pane.path ?? ""
        if cwd.isEmpty {
            cwd = try await listFiles(pane: pane).path
        }
        let directory = cwd.hasSuffix("/") ? cwd + "upload_files" : cwd + "/upload_files"
        if data.count > 16 * 1024 * 1024 {
            _ = try await uploadData(pane: pane, data: data, name: name, directory: directory)
            onProgress(1)
            return name
        }
        var req = try extRequest(
            "/api/panes/\(pane.encodedId)/files/upload", method: "PUT",
            query: [URLQueryItem(name: "name", value: name),
                    URLQueryItem(name: "dir", value: directory),
                    URLQueryItem(name: "offset", value: "0"),
                    URLQueryItem(name: "total", value: String(data.count))])
        req.httpBody = data
        let delegate = UploadProgressDelegate()
        delegate.onProgress = onProgress
        let cfg = URLSessionConfiguration.default
        cfg.httpCookieStorage = .shared
        cfg.timeoutIntervalForRequest = 300
        let session = URLSession(configuration: cfg, delegate: delegate, delegateQueue: nil)
        defer { session.finishTasksAndInvalidate() }
        let (body, response) = try await withCheckedThrowingContinuation {
            (cont: CheckedContinuation<(Data, URLResponse), Error>) in
            delegate.continuation = cont
            session.dataTask(with: req).resume()
        }
        try extCheck(response, data: body)
        onProgress(1)
        return name
    }

    /// Remove an uploaded attachment (server only allows
    /// upload_files/ single-level names here).
    func deleteUpload(pane: Pane, name: String) async throws {
        var cwd = pane.path ?? ""
        if cwd.isEmpty {
            cwd = try await listFiles(pane: pane).path
        }
        let directory = cwd.hasSuffix("/") ? cwd + "upload_files" : cwd + "/upload_files"
        try await extSendVoid(try extRequest(
            "/api/panes/\(pane.encodedId)/files/upload", method: "DELETE",
            query: [URLQueryItem(name: "name", value: name),
                    URLQueryItem(name: "dir", value: directory)]))
    }
}
