import SwiftUI

/// Touches starting on horizontal scrollers inside the
/// sidebar (workspace chips, group segment) must not move
/// the spliced canvas. Those rows set this on touch-down
/// (minimumDistance 0, before the canvas gesture's 12pt
/// takeover threshold); the canvas gesture rejects the
/// touch when it sees it.
/// Sidebar list density (Settings, live preview there).
enum ListDensity: String, CaseIterable, Identifiable {
    case compact = "紧凑"
    case standard = "标准"
    case comfortable = "宽松"
    var id: String { rawValue }
    var rowHeight: CGFloat {
        switch self {
        case .compact: return 30
        case .standard: return 36
        case .comfortable: return 44
        }
    }
    var sectionSpacing: CGFloat {
        switch self {
        case .compact: return 3
        case .standard: return 6
        case .comfortable: return 10
        }
    }
    var rowVerticalPadding: CGFloat {
        switch self {
        case .compact: return 3
        case .standard: return 6
        case .comfortable: return 9
        }
    }
}

enum CanvasGestureExclusion {
    /// Which surface's drag a registered scroller rejects:
    /// the spliced sidebar/chat canvas, or a full-screen
    /// page cover (settings and its sub-pages). Scoped so a
    /// page scroller's stale frame can never block the
    /// canvas after the cover dismisses, and vice versa.
    enum Scope: String { case canvas, page }

    static var suppressed = false
    static func suppress() { suppressed = true }
    static func releaseSoon() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) {
            suppressed = false
        }
    }

    // Deterministic half of the exclusion: horizontal
    // scrollers register their global frame, and the canvas
    // gesture rejects any touch whose startLocation lands
    // inside one. The suppress flag alone raced the canvas
    // gesture (both simultaneous, order unspecified): on a
    // fast drag the canvas engaged past its 12pt threshold
    // before the chips row set the flag, and even after the
    // flag landed, onEnded still flipped sidebar/chat from
    // the predicted translation. Start-point geometry has
    // no race — the touch is rejected from its first event.
    private static var frames: [String: CGRect] = [:]
    static func register(_ id: String, frame: CGRect,
                         scope: Scope = .canvas) {
        frames[scope.rawValue + "/" + id] = frame
    }
    static func unregister(_ id: String, scope: Scope = .canvas) {
        frames.removeValue(forKey: scope.rawValue + "/" + id)
    }
    static func contains(_ point: CGPoint,
                         panelW: CGFloat,
                         sidebarOpen: Bool,
                         scope: Scope = .canvas) -> Bool {
        frames.filter { $0.key.hasPrefix(scope.rawValue + "/") }
            .values.contains { frame in
            let rect = frame.insetBy(dx: -2, dy: -6)
            if rect.contains(point) { return true }
            // The registered frame goes stale in x: the
            // canvas slide is a render offset, so the
            // preference does not re-emit when the sidebar
            // opens and the frame keeps its closed-state x
            // (carryseed drag on the chips row still flipped
            // to Chat). The y band is offset-invariant, and
            // a touch starting in that band on the sidebar
            // surface (x <= panelW) is on the chips row /
            // segment, so reject by band + surface.
            return scope == .canvas && sidebarOpen
                && point.x <= panelW
                && point.y >= rect.minY
                && point.y <= rect.maxY
        }
    }
}

private struct ExcludedFrameKey: PreferenceKey {
    static let defaultValue: [String: CGRect] = [:]
    static func reduce(value: inout [String: CGRect],
                       nextValue: () -> [String: CGRect]) {
        value.merge(nextValue()) { _, new in new }
    }
}

extension View {
    /// Marks a horizontal scroller (workspace chips row,
    /// group segment) as canvas-gesture-excluded: touches
    /// starting inside it scroll/switch locally and never
    /// move the spliced sidebar/chat canvas.
    func canvasGestureExcluded(
        _ id: String,
        scope: CanvasGestureExclusion.Scope = .canvas
    ) -> some View {
        background(
            GeometryReader { geo in
                Color.clear.preference(
                    key: ExcludedFrameKey.self,
                    value: [id: geo.frame(in: .global)])
            })
        .onPreferenceChange(ExcludedFrameKey.self) { frames in
            for (key, frame) in frames {
                CanvasGestureExclusion.register(
                    key, frame: frame, scope: scope)
            }
        }
        // A dismissed page's scroller must not keep rejecting
        // drags on the next page at its stale frame.
        .onDisappear {
            CanvasGestureExclusion.unregister(id, scope: scope)
        }
    }
}
import UIKit

extension Notification.Name {
    /// Posted when the canvas slides back to the conversation
    /// so Chat can re-activate its composer (the keyboard is
    /// resigned while the sidebar is open).
    static let refocusComposer = Notification.Name("refocusComposer")
    /// Ask the composer owner to resign through its
    /// FocusState (never a global resignFirstResponder
    /// broadcast, which desyncs SwiftUI focus belief from
    /// UIKit and forced the toggle that blanked the IME).
    static let resignComposer = Notification.Name("resignComposer")
    /// Workspace tab ids changed (sidebar chips row or the
    /// workspace tab strip below the pane title row);
    /// userInfo["tabs"] mirrors the shared list only.
    /// Sync intents go straight to the one shared
    /// WorkspaceTabsLogic.SyncOwner, never through
    /// observers -- separate observers are not idempotent.
    static let workspaceTabsChanged =
        Notification.Name("workspaceTabsChanged")
    /// Host inventory changed out of band (plugin toggled,
    /// plugin account added/renamed/deleted/logged in):
    /// the sidebar reloads /api/hosts at once instead of
    /// waiting out the 20s poll.
    static let hostsChanged = Notification.Name("hostsChanged")
}

/// Wiring for the one shared workspace-tab sync owner
/// (#413): one SyncOwner per server profile, shared by the
/// shell strip, sidebar chips and list page. Views create
/// an intent once (stable key) and enqueue it here; the
/// owner serializes requests, retains failures for retry
/// with the same keys, and publishes every transition
/// atomically (tabs + queue + seeded, monotonic revision)
/// under its lock. This wiring persists each publication
/// synchronously under the owner's profile scope and
/// mirrors it by scoped, generation-tagged notification;
/// applying never touches the active conversation.
///
/// Profile isolation: every tab read/seed/write and the
/// notification carry the scope ("profileId|baseURL").
/// The legacy unscoped "workspaceTabs" default is never
/// read -- its owner profile is unknowable, and a fresh
/// profile must not seed from another profile's tabs.
/// Switching profiles, signing out or replacing the
/// credential retires the stale owner (late completions
/// publish nothing; the persisted queue keeps its keys
/// for the next owner), and deleting a profile clears
/// its scoped tab data.
enum WorkspaceTabsSync {
    private static let lock = NSLock()

    private final class OwnerBox {
        let owner: WorkspaceTabsLogic.SyncOwner
        weak var client: APIClient?
        init(owner: WorkspaceTabsLogic.SyncOwner,
             client: APIClient) {
            self.owner = owner
            self.client = client
        }
    }

    private static var owners: [String: OwnerBox] = [:]

    private struct Response: Decodable {
        var tabs: [String]?
        var recent: [String]?
    }

    static func scope(for client: APIClient) -> String {
        client.config.profileId + "|"
            + client.config.baseURL.absoluteString
    }

    /// Scoped cold-start list for one profile: explicit-
    /// scope cache first, then the scoped default. Never
    /// the legacy unscoped key.
    static func cachedTabs(for client: APIClient) -> [String] {
        let scope = scope(for: client)
        return OfflineCache.cachedTabs(scope: scope)
            ?? UserDefaults.standard.stringArray(
                forKey: "workspaceTabs:" + scope)
            ?? []
    }

    /// Main-thread mirror gate: a publication applies
    /// only while its owner generation is still the
    /// registered one for the scope and its revision is
    /// newer than what this receiver already applied.
    /// Queued publications from a retired owner (switch,
    /// logout, credential change) fail the generation
    /// check; an older revision queued behind a newer
    /// local activation fails the revision check.
    static func mirroredTabs(
        from note: Notification, scope: String,
        lastGeneration: String, lastRevision: Int
    ) -> (tabs: [String], generation: String,
          revision: Int)? {
        guard let tabs = note.userInfo?["tabs"] as? [String],
              note.userInfo?["scope"] as? String == scope,
              let generation = note.userInfo?["generation"]
                as? String,
              let revision = note.userInfo?["revision"] as? Int
        else { return nil }
        lock.lock()
        let current = owners[scope]?.owner.generation
        lock.unlock()
        // A new generation (credential replacement) restarts
        // revisions; a retired generation never matches the
        // registry, so its queued publications are dropped.
        let floor = generation == lastGeneration
            ? lastRevision : -1
        guard current == generation, revision > floor
        else { return nil }
        return (tabs, generation, revision)
    }

    static func owner(for client: APIClient)
        -> WorkspaceTabsLogic.SyncOwner {
        let scope = scope(for: client)
        // Retire every other profile's owner and a
        // same-scope owner bound to a replaced client
        // (credential change): the registry never retains
        // a stale APIClient. Invalidate outside the
        // registry lock -- publication takes it (mirror
        // gate) while holding the owner lock.
        lock.lock()
        var stale: [WorkspaceTabsLogic.SyncOwner] = []
        for (key, box) in owners
        where key != scope || box.client !== client
            || box.owner.isRetired {
            stale.append(box.owner)
            owners[key] = nil
        }
        let existing = owners[scope]?.owner
        lock.unlock()
        for owner in stale { owner.invalidate() }
        if let existing { return existing }

        let defaults = UserDefaults.standard
        let owner = WorkspaceTabsLogic.SyncOwner(
            tabs: cachedTabs(for: client),
            seeded: defaults.bool(
                forKey: "workspaceTabsSeeded:" + scope),
            pending: restoredPending(scope: scope),
            transport: { seed, changes in
                let body: [String: Any] = [
                    "seed": seed,
                    "changes": changes.map { intent in
                        var change: [String: Any] =
                            ["key": intent.key]
                        switch intent.change {
                        case .visit(let paneId):
                            change["visit"] = paneId
                        case .remove(let paneIds):
                            change["remove"] = paneIds
                        }
                        return change
                    },
                ]
                let response: Response = try await client.twSend(
                    try client.twRequest(
                        "/api/workspace/tabs", method: "PATCH",
                        jsonBody: body))
                guard let tabs = response.tabs else {
                    throw APIError.http(0, "invalid tabs")
                }
                return WorkspaceTabsLogic.ServerState(
                    tabs: tabs, recent: response.recent ?? [])
            },
            loader: {
                let data = try await client.extSendData(
                    try client.extRequest("/api/workspace/tabs"))
                let response = try JSONDecoder().decode(
                    Response.self, from: data)
                guard let tabs = response.tabs else {
                    throw APIError.http(0, "invalid tabs")
                }
                return WorkspaceTabsLogic.ServerState(
                    tabs: tabs, recent: response.recent ?? [])
            },
            onPublish: { publication in
                publish(publication, scope: scope)
            })
        lock.lock()
        if let raced = owners[scope], raced.client === client,
           !raced.owner.isRetired {
            lock.unlock()
            owner.invalidate()
            return raced.owner
        }
        owners[scope] = OwnerBox(owner: owner, client: client)
        lock.unlock()
        return owner
    }

    /// Retire owners that do not belong to the activating
    /// client (profile switch / credential replacement),
    /// before the shell swaps: a delayed completion from
    /// the previous profile then publishes nothing.
    static func retireStale(for client: APIClient) {
        let scope = scope(for: client)
        lock.lock()
        var stale: [WorkspaceTabsLogic.SyncOwner] = []
        for (key, box) in owners
        where key != scope || box.client !== client {
            stale.append(box.owner)
            owners[key] = nil
        }
        lock.unlock()
        for owner in stale { owner.invalidate() }
    }

    /// Sign-out: retire every owner; persisted per-profile
    /// state stays for the next sign-in of that profile.
    static func retireAll() {
        lock.lock()
        let stale = owners.values.map { $0.owner }
        owners.removeAll()
        lock.unlock()
        for owner in stale { owner.invalidate() }
    }

    /// Profile deletion: retire its owner first (late
    /// completions publish nothing), then clear every
    /// scoped tab key for the profile id -- tabs, seeded
    /// and pending, in defaults and the offline cache.
    static func clearProfile(id: String, url: String) {
        lock.lock()
        var stale: [WorkspaceTabsLogic.SyncOwner] = []
        var scopes: Set<String> = [id + "|" + url]
        if let parsed = URL(string: url) {
            scopes.insert(id + "|" + parsed.absoluteString)
        }
        for (key, box) in owners
        where key.hasPrefix(id + "|") {
            stale.append(box.owner)
            scopes.insert(key)
            owners[key] = nil
        }
        lock.unlock()
        for owner in stale { owner.invalidate() }
        let defaults = UserDefaults.standard
        for key in defaults.dictionaryRepresentation().keys
        where key.hasPrefix("workspaceTabs")
            && scopes.contains(where: { key.hasSuffix($0) }) {
            defaults.removeObject(forKey: key)
        }
        for scope in scopes {
            OfflineCache.removeTabs(scope: scope)
        }
    }

    /// Persist one publication under its scope, in
    /// transition order (the owner calls this under its
    /// lock), then mirror it. Persistence is synchronous
    /// and scope-explicit -- never through the global
    /// cache scope of whichever profile is current when
    /// an async completion lands. The notification hops
    /// to the main thread only when needed; receivers
    /// gate on scope + generation + revision.
    private static func publish(
        _ publication: WorkspaceTabsLogic.SyncOwner.Publication,
        scope: String) {
        let defaults = UserDefaults.standard
        defaults.set(publication.tabs,
                     forKey: "workspaceTabs:" + scope)
        OfflineCache.saveTabs(publication.tabs, scope: scope)
        persistPending(publication.queue, scope: scope)
        if publication.seeded {
            defaults.set(true,
                         forKey: "workspaceTabsSeeded:" + scope)
        }
        let userInfo: [String: Any] = [
            "tabs": publication.tabs,
            "scope": scope,
            "generation": publication.generation,
            "revision": publication.revision,
        ]
        if Thread.isMainThread {
            NotificationCenter.default.post(
                name: .workspaceTabsChanged, object: nil,
                userInfo: userInfo)
        } else {
            DispatchQueue.main.async {
                NotificationCenter.default.post(
                    name: .workspaceTabsChanged, object: nil,
                    userInfo: userInfo)
            }
        }
    }

    /// Unconfirmed intents persist with their keys so a
    /// failed or interrupted sync retries the same intent
    /// after relaunch instead of minting a new one.
    private static func restoredPending(scope: String)
        -> [WorkspaceTabsLogic.Intent] {
        guard let data = UserDefaults.standard.data(
                forKey: "workspaceTabsPending:" + scope),
              let raw = try? JSONSerialization.jsonObject(
                with: data) as? [[String: Any]]
        else { return [] }
        return raw.compactMap { entry in
            guard let key = entry["key"] as? String,
                  !key.isEmpty else { return nil }
            if let visit = entry["visit"] as? String {
                return WorkspaceTabsLogic.Intent(
                    key: key, change: .visit(visit))
            }
            if let remove = entry["remove"] as? [String] {
                return WorkspaceTabsLogic.Intent(
                    key: key, change: .remove(remove))
            }
            return nil
        }
    }

    private static func persistPending(
        _ queue: [WorkspaceTabsLogic.Intent], scope: String) {
        let raw: [[String: Any]] = queue.map { intent in
            var entry: [String: Any] = ["key": intent.key]
            switch intent.change {
            case .visit(let paneId): entry["visit"] = paneId
            case .remove(let paneIds): entry["remove"] = paneIds
            }
            return entry
        }
        if let data = try? JSONSerialization.data(
            withJSONObject: raw) {
            UserDefaults.standard.set(
                data, forKey: "workspaceTabsPending:" + scope)
        }
    }
}

struct RootView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        Group {
            if let client = model.client {
                // Identity keyed by account: switching accounts
                // must rebuild the whole shell (sidebar hosts,
                // polls, current pane/chat, tabs). Without this
                // SwiftUI reuses @State and the old client's
                // poll task, so the server list never switches.
                MainTabView(client: client)
                    .id(client.config.profileId.isEmpty
                        ? client.config.baseURL.absoluteString
                        : client.config.profileId)
            } else {
                ServerSetupView()
            }
        }
        .appThemed()
    }
}

/// Muse-style shell: sidebar and chat are spliced side by
/// side on one canvas that translates as a whole — drag right
/// (left edge) reveals the sidebar, drag/tap left returns to
/// the conversation. No tab bar, no sidebar button: the
/// gesture is the navigation. Settings/search/needs/home sit
/// in the sidebar bottom bar. Cold start goes straight to
/// the last conversation, or shows the sidebar when there is
/// none. Wide layouts pin the sidebar open (workbench).
struct MainTabView: View {
    @Environment(AppModel.self) private var model
    let client: APIClient

    /// Seed the strip from this profile's scoped cache
    /// only -- never another profile's tabs.
    init(client: APIClient) {
        self.client = client
        _tabIds = State(initialValue:
            WorkspaceTabsSync.cachedTabs(for: client))
    }
    @State private var currentPane: Pane?
    /// Structured chat (muse / dsh) on the same spliced
    /// canvas as pane Chat: sidebar tap swaps it in place
    /// and slides the canvas, never a sheet/cover popup.
    /// Mutually exclusive with currentPane; the only
    /// difference from a hermes pane is no terminal surface.
    @State private var currentChat: DSHSession?
    /// Chatroom group surface on the same spliced canvas:
    /// sidebar 聊天室 tap swaps it in place, edge slide back
    /// to the sidebar exactly like pane/structured Chat.
    /// Mutually exclusive with currentPane/currentChat.
    @State private var currentRoom: Room?
    @State private var sidebarOpen = false
    @AppStorage("sidebarSegmentVisible") private var segmentVisible = false
    /// Landscape sidebar width (pt), Settings slider with
    /// live preview; portrait keeps its proportion.
    @AppStorage("sidebarWidthLandscape") private var sidebarWidthLandscape = 300.0
    @State private var dragX: CGFloat = 0
    /// Manual keyboard lift for the chat surface; the canvas
    /// itself ignores the keyboard safe area (see below).
    @State private var keyboardOverlap: CGFloat = 0
    /// GestureState resets on end AND on cancellation
    /// (keyboard/layout change stealing the touch): a
    /// cancelled slide used to strand dragX half-open with
    /// the keyboard safe area still reserved below.
    @GestureState private var slideTouchActive = false
    @State private var orientationTick = 0
    /// Direction lock for the open-canvas slide: once a touch
    /// reads vertical it is rejected for its whole lifetime;
    /// horizontal takeover needs |dx| > 2|dy|.
    @State private var slideRejected = false
    @State private var slideEngaged = false
    @State private var shareSlug: String?
    @State private var importShareURL: String?
    @State private var needsBadge = 0
    @State private var page: ShellPage?
    @State private var pageDragX: CGFloat = 0
    @State private var restored = false
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.horizontalSizeClass) private var sizeClass
    @AppStorage("lastPaneId") private var lastPaneId = ""
    /// Which surface cold start restores:
    /// "pane" | "chat" | "room".
    @AppStorage("lastSurfaceKind") private var lastSurfaceKind = "pane"
    @AppStorage("lastOpenedChatId") private var lastOpenedChatId = ""
    @AppStorage("lastOpenedRoomId") private var lastOpenedRoomId = ""
    /// Workspace tab strip (Web-style horizontal tabs below
    /// the pane title row, both orientations); ids mirror
    /// the sidebar chips row in the same order, kept in
    /// sync by notification. The strip itself renders in
    /// PaneDetailView so it sits under its top bar, never
    /// above it; the folded state is the shared
    /// landscapeTabsHidden AppStorage the toggle owns.
    @State private var tabIds: [String] = []
    /// Mirror gate state for scoped tab publications.
    @State private var tabMirrorGeneration = ""
    @State private var tabMirrorRevision = -1
    @State private var tabPanes: [Pane] =
        (OfflineCache.cachedHosts() ?? [])
        .flatMap { $0.panes ?? [] }

    /// Pane lookup for the tab strip, built once per shell
    /// render instead of a first{} scan per tab row.
    private var tabPaneById: [String: Pane] {
        Dictionary(tabPanes.map { ($0.id, $0) },
                   uniquingKeysWith: { _, last in last })
    }

    enum ShellPage: String, Identifiable {
        case home, search, grid, needs, settings
        var id: String { rawValue }
        var title: String {
            switch self {
            case .home: return "主页"
            case .search: return "搜索"
            case .grid: return "网格"
            case .needs: return "待处理"
            case .settings: return "设置"
            }
        }
    }

    var body: some View {
        GeometryReader { geo in
            let landscape = geo.size.width > geo.size.height
            // Landscape: narrower Web-PC-like sidebar, and it
            // still collapses with the same slide logic as
            // portrait (pinning it open in landscape left no
            // way to reclaim the width). Only wide portrait
            // (iPad) pins.
            let panelW = landscape
                ? min(max(CGFloat(sidebarWidthLandscape), 200),
                      geo.size.width * 0.65)
                : min(geo.size.width * 0.86, 360)
            let pinned = !landscape && geo.size.width > 700
            // Muse splice: sidebar and chat sit side by side
            // on one canvas (panelW + mainW wide) and the whole
            // canvas translates as one piece — no overlay, no
            // dim, no card shadow. Closed: canvas shifted left
            // by panelW so only chat shows. Open: shifted to 0
            // so the sidebar shows with chat's left slice beside
            // it. Pinned (wide): both fully visible, no slide.
            let base = (pinned || sidebarOpen) ? panelW : 0
            // Bounded rubber-band (CanvasLogic, tested):
            // past either end at most 28pt of white edge.
            let offset = CGFloat(CanvasLogic.canvasOffset(
                base: Double(base), dragX: Double(dragX),
                panelW: Double(panelW)))
            // Landscape is Web-PC split view: sidebar and
            // the right Chat (with its workspace tab
            // strip below the title row) coexist — as the sidebar
            // reveals, Chat takes exactly the remaining
            // width instead of sliding off the right edge
            // clipped, so tabs stay fully visible and
            // tappable while the sidebar is open.
            // Portrait keeps the full-width splice.
            let mainW = pinned
                ? geo.size.width - panelW
                : landscape
                    ? geo.size.width - min(max(offset, 0), panelW)
                    : geo.size.width
            HStack(spacing: 0) {
                sidebarColumn(panelW: panelW)
                    .frame(width: panelW, height: geo.size.height)
                mainSurface
                    .padding(.bottom, max(0, keyboardOverlap
                        - geo.safeAreaInsets.bottom))
                    .frame(width: mainW, height: geo.size.height)
                    .background(Color.twSystemBackground)
                    .overlay(alignment: .leading) {
                        // Hairline seam where the two surfaces
                        // splice; fades in as the sidebar opens.
                        Rectangle()
                            .fill(Color.primary.opacity(
                                0.10 * min(max(offset / panelW, 0), 1)))
                            .frame(width: 0.5)
                    }
                    .overlay {
                        if sidebarOpen && !pinned && !landscape {
                            // Portrait open: tap the exposed
                            // chat slice to slide back; drag
                            // it too (below). Landscape split
                            // view has no tap shield — Chat and
                            // its tab strip stay interactive
                            // beside the sidebar.
                            Color.clear
                                .contentShape(Rectangle())
                                .onTapGesture { setSidebar(false) }
                                .gesture(slideGesture(panelW: panelW))
                        }
                    }
                    .overlay(alignment: .leading) {
                        if !sidebarOpen && !pinned {
                            edgeHandle(panelW: panelW)
                        }
                    }
            }
            .frame(width: panelW + mainW, height: geo.size.height,
                   alignment: .leading)
            .offset(x: pinned ? 0 : offset - panelW)
            // Open state: a horizontal drag starting on the
            // sidebar itself moves the canvas too (Muse lets
            // you grab either surface). Simultaneous + direction
            // lock inside the gesture keeps list scrolling and
            // row swipes intact.
            // Landscape closed: the 28pt edge strip alone did
            // not reliably start the slide on device (nav
            // stack + tab strip over Chat), so the whole
            // surface also accepts a direction-locked
            // rightward drag in landscape. Excluded rows
            // (tabs/chips) still reject by start point.
            .simultaneousGesture(
                !pinned && (sidebarOpen || landscape)
                    ? slideGesture(panelW: panelW, lockDirection: true)
                    : nil)
        }
        // Canvas height must never depend on the keyboard
        // safe area: backgrounding with the keyboard up left
        // a stuck inset on return — sidebar/chat occupied
        // only the top ~60%, blank below (log
        // 20261227-175337-6091fa). Chat lifts manually via
        // keyboardOverlap; sidebar stays full height.
        .ignoresSafeArea(.keyboard, edges: .bottom)
        .onReceive(NotificationCenter.default.publisher(
            for: UIResponder.keyboardWillChangeFrameNotification)
        ) { note in
            guard let frame = note.userInfo?[
                UIResponder.keyboardFrameEndUserInfoKey]
                as? CGRect,
                let window = UIApplication.shared.connectedScenes
                    .compactMap({ $0 as? UIWindowScene })
                    .first?.windows.first
            else { return }
            let overlap = CGFloat(CanvasLogic.keyboardOverlap(
                windowHeight: Double(window.bounds.height),
                keyboardMinY: Double(frame.minY)))
            if overlap != keyboardOverlap {
                let duration = note.userInfo?[
                    UIResponder.keyboardAnimationDurationUserInfoKey]
                    as? Double ?? 0.25
                withAnimation(.easeOut(duration: duration)) {
                    keyboardOverlap = overlap
                }
                AppLog.log("canvas",
                    "keyboard-overlap=\(Int(overlap))")
            }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: UIResponder.keyboardWillHideNotification)
        ) { _ in
            if keyboardOverlap != 0 { keyboardOverlap = 0 }
        }
        // Full-screen pages, not sheets: a .large sheet still
        // leaves the dimmed strip + rounded top (ui30-settings
        // proved it after being reported as 全屏). Gesture back
        // is the iOS basic: a rightward drag starting at the
        // left edge slides the page away (the grid page relies
        // on it and drops the × entirely); a clear leftward
        // drag anywhere also dismisses, as before.
        .fullScreenCover(item: $page) { page in
            NavigationStack {
                pageContent(page)
                    .navigationTitle(page.title)
                    .navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        if page != .grid {
                            twCompactItem(placement: .topBarLeading) {
                                Button { self.page = nil } label: {
                                    CompactBarIcon(systemName: "xmark",
                                                   secondary: true)
                                }
                                .accessibilityLabel("关闭")
                            }
                        }
                    }
            }
            .background(Color.twGroupedBackground)
            .offset(x: pageDragX)
            .simultaneousGesture(
                DragGesture(minimumDistance: 12,
                            coordinateSpace: .global)
                    .onChanged { value in
                        // Arbitration (CanvasLogic, tested):
                        // a touch starting on a horizontal
                        // scroller inside the page (主机与系统
                        // tab strip) scrolls it only and never
                        // slides the page; elsewhere leftward
                        // anywhere / rightward from the left
                        // edge, clearly-horizontal only.
                        let excluded = CanvasGestureExclusion
                            .contains(value.startLocation,
                                      panelW: 0, sidebarOpen: false,
                                      scope: .page)
                        guard let offset = CanvasLogic
                            .pageDragOffset(
                                dx: Double(value.translation.width),
                                dy: Double(value.translation.height),
                                startX: Double(value.startLocation.x),
                                startExcluded: excluded)
                        else { return }
                        pageDragX = CGFloat(offset)
                    }
                    .onEnded { value in
                        if CanvasLogic.pageDragShouldDismiss(
                            offset: Double(pageDragX)) {
                            self.page = nil
                        }
                        withAnimation(.spring(response: 0.3,
                                              dampingFraction: 0.85)) {
                            pageDragX = 0
                        }
                    })
            .onAppear {
                AppLog.log("canvas", "page-cover appear page=\(page.rawValue)")
                NotificationCenter.default.post(
                    name: .resignComposer, object: nil,
                    userInfo: ["surface": "page:\(page.rawValue)"])
            }
            .onDisappear {
                NotificationCenter.default.post(
                    name: .refocusComposer, object: nil,
                    userInfo: ["surface": "page:\(page.rawValue)"])
            }
        }
        .sheet(isPresented: Binding(
            get: { shareSlug != nil },
            set: { if !$0 { shareSlug = nil } })) {
            NavigationStack {
                ShareGuestView(serverURL: client.config.baseURL,
                               initialSlug: shareSlug)
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("关闭") { shareSlug = nil }
                        }
                    }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: Binding(
            get: { importShareURL != nil },
            set: { if !$0 { importShareURL = nil } })) {
            ImportChatFormView(api: client,
                               initialURL: importShareURL ?? "") {}
            .presentationDetents([.large])
        }
        .onChange(of: model.pendingDeepLink) { _, link in
            if let link { consume(link) }
        }
        .onReceive(NotificationCenter.default.publisher(for: .openPaneFromPush)) { note in
            if let paneId = note.userInfo?["pane_id"] as? String {
                PushManager.shared.pendingPaneId = nil
                open(paneId)
            }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: .workspaceTabsChanged)) { note in
            if let mirror = WorkspaceTabsSync.mirroredTabs(
                from: note,
                scope: WorkspaceTabsSync.scope(for: client),
                lastGeneration: tabMirrorGeneration,
                lastRevision: tabMirrorRevision) {
                tabMirrorGeneration = mirror.generation
                tabMirrorRevision = mirror.revision
                if mirror.tabs != tabIds { tabIds = mirror.tabs }
            }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: UIDevice.orientationDidChangeNotification)) { _ in
            orientationTick += 1
            AppLog.log("rotation", "tick=\(orientationTick) dragX=\(Int(dragX)) pageDragX=\(Int(pageDragX)) sidebar=\(sidebarOpen) page=\(page?.rawValue ?? "-")")
        }
        .onChange(of: orientationTick) { _, _ in
            // Rotation: panelW/mainW/safe-area/keyboard frame
            // all change under the canvas; transient drag
            // offsets from the old geometry must not carry
            // over (log page overlapping Chat, half-open
            // canvas over reserved keyboard area). Settled
            // state (sidebarOpen/page) is the single source.
            let reset = CanvasLogic.rotationReset(
                dragX: Double(dragX),
                pageDragX: Double(pageDragX))
            dragX = CGFloat(reset.dragX)
            pageDragX = CGFloat(reset.pageDragX)
            slideEngaged = false
            slideRejected = false
        }
        .onChange(of: slideTouchActive) { _, active in
            // Touch cancelled (no onEnded): snap the canvas
            // back to its settled state instead of stranding
            // it half-open over the keyboard safe area.
            if !active, dragX != 0 {
                withAnimation(.spring(response: 0.35,
                                      dampingFraction: 0.85)) {
                    dragX = CGFloat(CanvasLogic
                        .snapAfterGestureCancel(
                            dragX: Double(dragX)))
                }
                slideEngaged = false
                slideRejected = false
            }
        }
        .onChange(of: currentPane?.id) { _, _ in
            // Sidebar may have recorded a tab while closed;
            // the shared owner is the authoritative list.
            let ids = WorkspaceTabsSync.owner(for: client).tabs
            if ids != tabIds { tabIds = ids }
            Task {
                if let hosts = try? await client.hosts(
                    refresh: false) {
                    tabPanes = hosts.flatMap { $0.panes ?? [] }
                }
            }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active {
                PushManager.shared.clearBadge()
                // Return from background: a keyboard that was
                // up may be gone; never keep its lift (the
                // stuck-inset blank-bottom bug). Refocus
                // re-raises it via the frame notification.
                if keyboardOverlap != 0 {
                    AppLog.log("canvas",
                        "scene-active clear keyboard-overlap=\(Int(keyboardOverlap))")
                    keyboardOverlap = 0
                }
            }
            DebugState.update("scene_phase", "\(phase)")
        }
        // Debug-server surface snapshot: change-only
        // hooks (ids/labels, never message text).
        .onChange(of: sidebarOpen) { _, open in
            DebugState.update("sidebar_open", open ? "1" : "0")
        }
        .onChange(of: page) { _, page in
            DebugState.update("cover_page", page?.rawValue)
        }
        .onChange(of: currentPane?.id) { _, id in
            DebugState.update("pane_id", id)
            DebugState.update("surface",
                              id == nil ? nil : "pane")
        }
        .onChange(of: dragX) { _, x in
            // Per-frame while dragging: only pay when the
            // debug server is actually on.
            if DebugServer.enabledFlag {
                DebugState.update("canvas_drag_x",
                                  String(Int(x)))
            }
        }
        .onChange(of: pageDragX) { _, x in
            if DebugServer.enabledFlag {
                DebugState.update("page_drag_x",
                                  String(Int(x)))
            }
        }
        .onChange(of: currentChat?.id) { _, id in
            DebugState.update("chat_id", id)
            if id != nil {
                DebugState.update("surface", "chat")
            }
        }
        .onChange(of: currentRoom?.id) { _, id in
            DebugState.update("room_id", id)
            if id != nil {
                DebugState.update("surface", "room")
            }
        }
        .task {
            await ExtensionActionsStore.shared.refresh(api: client)
            PushManager.shared.clearBadge()
            await restoreLastPane()
            if let link = model.pendingDeepLink { consume(link) }
            if let paneId = PushManager.shared.pendingPaneId {
                PushManager.shared.pendingPaneId = nil
                open(paneId)
            }
            await pollWidgetData()
        }
    }

    // MARK: - surfaces

    private func sidebarColumn(panelW: CGFloat) -> some View {
        VStack(spacing: 0) {
            SessionSwitcherView(client: client, current: currentPane,
                                currentChat: currentChat,
                                currentRoom: currentRoom,
                                panes: [], sidebarVisible: sidebarOpen,
                                onClose: { setSidebar(false) },
                                onSelectChat: { selectChat($0) },
                                onSelectRoom: { selectRoom($0) }) { pane in
                select(pane)
            }
            Divider()
            sidebarBottomBar
        }
        .frame(width: panelW)
        .frame(maxHeight: .infinity)
        .background(Color.twGroupedBackground)
    }

    /// Muse-style bottom bar: home / search / needs / settings
    /// live in the sidebar, not a tab bar.
    private var sidebarBottomBar: some View {
        HStack(spacing: 0) {
            bottomItem(.home, icon: "house", badge: 0)
            // Search page entry retired (sidebar search field
            // covers it): this button toggles the
            // 主机|项目|Bot|聊天室|最近 segment row above it.
            Button {
                withAnimation(.spring(response: 0.32,
                                      dampingFraction: 0.85)) {
                    segmentVisible.toggle()
                }
            } label: {
                VStack(spacing: 2) {
                    // rectangle.stack: layered groups, same
                    // outline weight as house / bell /
                    // gearshape beside it (rectangle.3.group
                    // read as three clunky boxes); filled
                    // while the segment row is showing.
                    Image(systemName: segmentVisible
                          ? "rectangle.stack.fill"
                          : "rectangle.stack")
                        .font(.system(size: 19))
                    Text("分组").font(.caption2)
                }
                .foregroundStyle(segmentVisible
                                 ? Color.accentColor : .secondary)
                .frame(maxWidth: .infinity)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("主机项目 Bot 聊天室最近分组")
            .accessibilityAddTraits(segmentVisible ? [.isSelected] : [])
            bottomItem(.grid, icon: "square.grid.2x2", badge: 0)
            bottomItem(.needs, icon: "bell", badge: needsBadge)
            bottomItem(.settings, icon: "gearshape", badge: 0)
        }
        .padding(.horizontal, 8)
        .padding(.top, 6)
        .padding(.bottom, 10)
    }

    private func bottomItem(_ target: ShellPage, icon: String,
                            badge: Int) -> some View {
        Button { page = target } label: {
            VStack(spacing: 2) {
                Image(systemName: icon)
                    .font(.system(size: 19))
                    .overlay(alignment: .topTrailing) {
                        if badge > 0 {
                            Text("\(badge)")
                                .font(.system(size: 9, weight: .bold))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 4)
                                .padding(.vertical, 1)
                                .background(.red, in: Capsule())
                                .offset(x: 10, y: -6)
                        }
                    }
                Text(target.title).font(.caption2)
            }
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(target.title)
    }

    @ViewBuilder
    private var mainSurface: some View {
        // Compact: no NavigationStack — PaneDetail hides the
        // nav bar there, and the hidden bar still swallowed
        // touches on the floating top row (ui17 taps dead).
        // Regular width keeps the stack + native bar.
        if sizeClass == .compact {
            mainContent
        } else {
            NavigationStack { mainContent }
        }
    }

    @ViewBuilder
    private var mainContent: some View {
        VStack(spacing: 0) {
            if let pane = currentPane {
                // The workspace tab strip renders inside
                // PaneDetailView, below its title row /
                // nav bar and above Chat, in portrait and
                // landscape alike (0.225.0); the shell only
                // owns the shared tab list and activation.
                PaneDetailView(
                    client: client, pane: pane,
                    onPaneChange: { select($0, close: false) },
                    workspaceTabIds: tabIds,
                    workspaceTabPanesById: tabPaneById,
                    onOpenWorkspaceTab: {
                        activateWorkspaceTab($0)
                    },
                    onRemoveWorkspaceTab: {
                        removeWorkspaceTab($0)
                    })
                    .id(pane.id)
            } else if let chat = currentChat {
                // Same canvas slot as pane Chat: edge
                // slide back to the sidebar, tap/drag
                // the exposed slice, landscape split --
                // all inherited from the shell, no
                // presentation of its own. Structured
                // chats carry no workspace tab strip:
                // their sessions are not pane tabs.
                DSHChatView(api: client, session: chat,
                            canvasEmbedded: true)
                    .id(chat.id)
            } else if let room = currentRoom {
                // Chatroom group surface, same canvas
                // slot and slide-back as Chat above —
                // never a sheet. Archiving the room
                // clears the surface and reopens the
                // sidebar on the 聊天室 segment.
                RoomChatView(api: client, room: room,
                             canvasEmbedded: true,
                             onRoomGone: {
                                 currentRoom = nil
                                 lastSurfaceKind = "pane"
                                 setSidebar(true)
                             },
                             onOpenMemberChat: { paneId in
                                 open(paneId, fromRoomId: room.id)
                             })
                    .id(RoomLogic.roomScope(
                        profileId: client.config.profileId,
                        baseURL: client.config.baseURL,
                        roomId: room.id))
            } else {
                // No conversation yet: the sidebar is showing;
                // behind it a quiet placeholder (Muse empty).
                // Empty canvas (incl. the first seconds while
                // cold-start restore runs): daily quote, not a
                // "pick a chat" prompt.
                QuoteView(showSpinner: false)
                    .frame(maxWidth: .infinity,
                           maxHeight: .infinity)
            }
        }
    }

    /// Strip tap = user activation: the tab moves to the
    /// rightmost (newest) end locally at once, and one
    /// intent (stable key) goes to the shared serialized
    /// sync owner. The notification only mirrors the list.
    private func activateWorkspaceTab(_ paneId: String) {
        tabIds = WorkspaceTabsLogic.visit(tabIds, paneId)
        // Enqueue publishes (persist + scoped mirror)
        // atomically under the owner's lock.
        WorkspaceTabsSync.owner(for: client).enqueue(
            .visit(paneId))
        open(paneId)
    }

    /// Strip x: drop the tab locally at once; the shared
    /// sync owner sends the remove intent. The pane on
    /// screen stays -- removing its tab never switches
    /// the active conversation or its mode.
    private func removeWorkspaceTab(_ paneId: String) {
        tabIds = WorkspaceTabsLogic.removing(tabIds, [paneId])
        WorkspaceTabsSync.owner(for: client).enqueue(
            .remove([paneId]))
    }

    @ViewBuilder
    private func pageContent(_ page: ShellPage) -> some View {
        switch page {
        case .home:
            HomeView(api: client, onOpenPane: { id in
                self.page = nil
                open(id)
            })
        case .search:
            SearchView(api: client, onOpenPane: { id in
                self.page = nil
                open(id)
            })
        case .grid:
            GridPageView(client: client) { pane in
                self.page = nil
                select(pane)
            }
        case .needs:
            NeedsYouView(client: client, onOpenPane: { id, _ in
                self.page = nil
                open(id)
            })
        case .settings:
            SettingsView(api: client, onSignOut: { model.signOut() },
                             onOpenPane: { id in
                                 self.page = nil
                                 open(id)
                             })
        }
    }

    // MARK: - slide gesture

    private func setSidebar(_ open: Bool) {
        AppLog.log("canvas", "setSidebar open=\(open) dragX=\(Int(dragX)) page=\(page?.rawValue ?? "-")")
        // The spliced canvas keeps Chat alive under the
        // sidebar, so its keyboard would stay up and squeeze
        // the sidebar into the top half (ui30-sidebar).
        // Resign through the composer owner on open; restore
        // only after the slide animation completes, never
        // mid-translation (becoming first responder during
        // the canvas move blanks the IME window).
        if open {
            NotificationCenter.default.post(
                name: .resignComposer, object: nil,
                userInfo: ["surface": "sidebar"])
            withAnimation(.spring(response: 0.35,
                                  dampingFraction: 0.85)) {
                sidebarOpen = true
                dragX = 0
            }
        } else {
            withAnimation(.spring(response: 0.35,
                                  dampingFraction: 0.85)) {
                sidebarOpen = false
                dragX = 0
            } completion: {
                NotificationCenter.default.post(
                    name: .refocusComposer, object: nil,
                    userInfo: ["surface": "sidebar"])
            }
        }
    }

    /// Spliced-canvas slide: the drag moves sidebar+chat as
    /// one piece, 1:1 with the finger from the first pixel
    /// (minimumDistance 0 on the edge strip, so there is no
    /// dead zone), and release springs to the nearer state
    /// using the flick velocity, not just travel.
    ///
    /// lockDirection (grabbing the sidebar / open canvas):
    /// engage only once the drag is clearly horizontal, so
    /// vertical list scrolling never fights the canvas.
    private func slideGesture(panelW: CGFloat,
                              lockDirection: Bool = false)
        -> some Gesture {
        DragGesture(minimumDistance: lockDirection ? 6 : 0,
                    coordinateSpace: .global)
            .updating($slideTouchActive) { _, state, _ in
                state = true
            }
            .onChanged { value in
                if CanvasGestureExclusion.suppressed
                    || CanvasGestureExclusion.contains(
                        value.startLocation, panelW: panelW,
                        sidebarOpen: sidebarOpen) {
                    // Reject the whole touch and disengage:
                    // leaving slideEngaged set let onEnded
                    // flip sidebar/chat on release even
                    // though the drag itself was suppressed
                    // (workspace chips row on device).
                    slideRejected = true
                    slideEngaged = false
                    if dragX != 0 { dragX = 0 }
                    return
                }
                if lockDirection {
                    if slideRejected { return }
                    if !slideEngaged {
                        let dx = abs(value.translation.width)
                        let dy = abs(value.translation.height)
                        // Vertical intent first: reject this
                        // touch entirely, never take over later
                        // in the same drag (sidebar list scroll
                        // kept flipping to Chat).
                        if dy > 8, dy >= dx {
                            slideRejected = true
                            if dragX != 0 { dragX = 0 }
                            return
                        }
                        // Horizontal takeover only on a clearly
                        // near-horizontal start.
                        guard dx > 12, dx > dy * 2 else { return }
                        slideEngaged = true
                    }
                }
                // Direct assignment, no animation transaction:
                // the canvas is glued to the finger.
                var t = Transaction()
                t.disablesAnimations = true
                withTransaction(t) {
                    dragX = value.translation.width
                }
            }
            .onEnded { value in
                if slideRejected {
                    // Excluded / vertical touch: never flip
                    // state from its predicted translation.
                    slideEngaged = false
                    slideRejected = false
                    if dragX != 0 { dragX = 0 }
                    return
                }
                if lockDirection {
                    let engaged = slideEngaged
                    slideEngaged = false
                    if !engaged {
                        if dragX != 0 { dragX = 0 }
                        return
                    }
                }
                let base = sidebarOpen ? panelW : 0
                // Project with flick velocity: a short fast
                // swipe still flips state, a slow drag past
                // ~40% settles open (Muse thresholds).
                let projected = base
                    + value.predictedEndTranslation.width
                // Flick estimate from the prediction gap
                // (predictedEndTranslation - translation).
                let flick = value.predictedEndTranslation.width
                    - value.translation.width
                let open: Bool
                if flick > 90 {
                    open = true
                } else if flick < -90 {
                    open = false
                } else {
                    open = projected > panelW * 0.4
                }
                setSidebar(open)
            }
    }

    /// Closed state: the left edge strip starts the slide
    /// (Muse edge-first), so chat scrolling, text selection,
    /// row swipes and the Chat|终端 swipe keep their
    /// gestures. 28pt wide, zero dead zone.
    private func edgeHandle(panelW: CGFloat) -> some View {
        Color.clear
            .frame(width: 28)
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .gesture(slideGesture(panelW: panelW))
            .accessibilityHidden(true)
    }

    // MARK: - selection / startup

    private func select(_ pane: Pane, close: Bool = true) {
        currentPane = pane
        currentChat = nil
        currentRoom = nil
        lastPaneId = pane.id
        lastSurfaceKind = "pane"
        // User activation updates recency (Web
        // trackWorkspaceTab on select): home/search/grid/
        // deep-link opens join the strip rightmost, like
        // sidebar and strip taps. Those two already
        // visited before select() runs -- the guard keeps
        // this from enqueueing the same visit twice. Cold
        // restore assigns currentPane directly and never
        // visits.
        if tabIds.last != pane.id {
            tabIds = WorkspaceTabsLogic.visit(tabIds, pane.id)
            WorkspaceTabsSync.owner(for: client).enqueue(
                .visit(pane.id))
        }
        // Landscape split view: picking a conversation
        // keeps the sidebar beside Chat (Web PC); only
        // portrait slides back to the conversation.
        let landscape = UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
            .first?.windows.first
            .map { $0.bounds.width > $0.bounds.height }
            ?? false
        if close && !landscape { setSidebar(false) }
    }

    /// Structured-chat twin of select(): same canvas swap
    /// and slide-back, landscape keeps the sidebar beside
    /// Chat. No terminal is the only difference.
    private func selectChat(_ session: DSHSession) {
        currentChat = session
        currentPane = nil
        currentRoom = nil
        lastOpenedChatId = session.id
        lastSurfaceKind = "chat"
        let landscape = UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
            .first?.windows.first
            .map { $0.bounds.width > $0.bounds.height }
            ?? false
        if !landscape { setSidebar(false) }
    }

    /// Chatroom twin of selectChat(): same canvas swap and
    /// slide-back, landscape keeps the sidebar beside it.
    private func selectRoom(_ room: Room) {
        currentRoom = room
        currentPane = nil
        currentChat = nil
        lastOpenedRoomId = room.id
        lastSurfaceKind = "room"
        let landscape = UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
            .first?.windows.first
            .map { $0.bounds.width > $0.bounds.height }
            ?? false
        if !landscape { setSidebar(false) }
    }

    /// Cold start: straight to the last conversation (pane,
    /// structured chat, or chatroom, whichever was open
    /// last); with none (or it vanished) show the sidebar.
    private func restoreLastPane() async {
        guard !restored else { return }
        restored = true
        guard lastPaneId.isEmpty == false
            || (lastSurfaceKind == "chat"
                && !lastOpenedChatId.isEmpty)
            || (lastSurfaceKind == "room"
                && !lastOpenedRoomId.isEmpty) else {
            sidebarOpen = true
            return
        }
        if lastSurfaceKind == "room", !lastOpenedRoomId.isEmpty {
            guard !client.config.usesToken else {
                sidebarOpen = true
                return
            }
            // Cached list paints the restore even before the
            // network answers; a vanished room (archived on
            // another client) falls through to the sidebar.
            let rooms = (try? await client.rooms())
                ?? OfflineCache.cachedRooms() ?? []
            if let room = rooms.first(
                where: { $0.id == lastOpenedRoomId }) {
                currentRoom = room
                sidebarOpen = false
                return
            }
            sidebarOpen = true
            return
        }
        let hosts = try? await client.hosts(refresh: false)
        if lastSurfaceKind == "chat", !lastOpenedChatId.isEmpty,
           let chat = hosts?.flatMap({ $0.chatSessions ?? [] })
               .first(where: { $0.id == lastOpenedChatId }) {
            currentChat = chat
            sidebarOpen = false
            return
        }
        guard !lastPaneId.isEmpty else {
            sidebarOpen = true
            return
        }
        if let pane = hosts?.flatMap({ $0.panes ?? [] })
               .first(where: { $0.id == lastPaneId }) {
            currentPane = pane
            sidebarOpen = false
        } else {
            sidebarOpen = true
        }
    }

    private func consume(_ link: DeepLink) {
        model.pendingDeepLink = nil
        switch link {
        case .pane(let paneId):
            open(paneId)
        case .share(let slug):
            shareSlug = slug
        case .importShare(let url):
            importShareURL = url
        case .needs:
            page = .needs
        }
    }

    private func pollWidgetData() async {
        while !Task.isCancelled {
            if let count = try? await client.needsYouCount() {
                if count != needsBadge { needsBadge = count }
                let recent = (try? await client.recentList(limit: 1))?.first
                let label = (recent?.label ?? "")
                    .trimmingCharacters(in: .whitespaces)
                AppGroup.writeWidgetData(
                    needsCount: count,
                    recentTitle: label.isEmpty ? recent?.title : label,
                    recentPaneId: recent?.pane)
            }
            try? await Task.sleep(for: .seconds(30))
        }
    }

    /// Open a pane by id on the canvas: select() clears any
    /// room/chat surface. fromRoomId (chatroom member tap)
    /// guards the async fetch — if the user already left
    /// that room, the late completion must not yank them
    /// into the member pane.
    private func open(_ paneId: String, fromRoomId: String? = nil) {
        Task {
            let hosts = try? await client.hosts(refresh: false)
            if let fromRoomId, currentRoom?.id != fromRoomId {
                return
            }
            if let pane = hosts?.flatMap({ $0.panes ?? [] })
                .first(where: { $0.id == paneId }) {
                select(pane)
            } else {
                select(Pane(id: paneId))
            }
        }
    }
}

/// Bottom-bar 网格 tab: fetch panes fresh on open (the shell
/// keeps no host list), cells default to chat mode, opening a
/// pane closes the sheet and selects it in the shell.
struct GridPageView: View {
    let client: APIClient
    let onOpenPane: (Pane) -> Void
    @State private var panes: [Pane] =
        (OfflineCache.cachedHosts() ?? []).flatMap { $0.panes ?? [] }

    var body: some View {
        GridWorkspaceView(client: client, panes: panes,
                          onOpenPane: onOpenPane)
            .task {
                if let hosts = try? await client.hosts(refresh: false) {
                    panes = hosts.flatMap { $0.panes ?? [] }
                }
            }
    }
}

struct ServerSetupView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        NavigationStack {
            if model.profiles.isEmpty {
                // First launch: straight into the login form.
                AccountFormView()
                    .navigationTitle("TmuxWeb")
            } else {
                Form {
                    AccountsSection()
                    Section("新账号登录") {
                        NavigationLink("添加账号…") {
                            AccountFormView()
                                .navigationTitle("添加账号")
                        }
                    }
                }
                .navigationTitle("TmuxWeb")
            }
        }
    }
}

/// The one sidebar tree, shown in the session drawer
/// (web: the same sidebar DOM slides in on mobile).
/// Embedded mode is the drawer form: a clean Muse-style column
/// (own header + search field + segments, NO NavigationStack,
/// large title, searchable or toolbar of its own — stacking a
/// second nav bar inside the drawer overlay was the garbled
/// overlap in the 2026-12-20 screenshot), and tapping a pane
/// calls onSelectEmbedded (swap in place and close the drawer)
/// instead of pushing / presenting. Search,
/// 主机/项目/Bot/聊天室/最近 segments, recents/favorites, workspace tabs and
/// the 20s poll are the same code in both forms; the drawer only
/// instantiates this view while presented, so its .task polls
/// start on open (immediate load) and cancel on close.
struct PaneListView: View {
    @Environment(AppModel.self) private var model
    let client: APIClient
    /// Drawer only: the pane currently on screen behind the
    /// drawer; highlighted with a checkmark in the tree and as
    /// the active workspace tab.
    var embeddedCurrent: Pane? = nil
    /// Drawer only: structured chat currently on the canvas;
    /// its row carries the selection wash and reveal-on-open
    /// expands/locates it exactly like the current pane.
    var embeddedCurrentChat: DSHSession? = nil
    /// Drawer only: chatroom currently on the canvas; its
    /// row carries the selection wash like the current pane.
    var embeddedCurrentRoom: Room? = nil
    /// Drawer visibility from the shell canvas: opening the
    /// sidebar from Chat reveals the current pane (web
    /// inheritance — expand its session/window and locate it).
    var sidebarVisible = false
    /// Drawer only: pane tap handler. Non-nil selects embedded
    /// mode.
    var onSelectEmbedded: ((Pane) -> Void)? = nil
    /// Drawer only: structured-chat tap handler. The shell
    /// swaps it onto the spliced canvas and slides back —
    /// same as a pane, never a sheet/cover popup.
    var onSelectChatEmbedded: ((DSHSession) -> Void)? = nil
    /// Drawer only: chatroom tap handler. The shell swaps
    /// the group surface onto the spliced canvas and slides
    /// back — same as a pane, never a sheet/cover popup.
    var onSelectRoomEmbedded: ((Room) -> Void)? = nil
    /// Drawer only: the 关闭 toolbar button.
    var onCloseEmbedded: (() -> Void)? = nil

    /// Seed chips from this profile's scoped cache only.
    init(client: APIClient,
         embeddedCurrent: Pane? = nil,
         embeddedCurrentChat: DSHSession? = nil,
         embeddedCurrentRoom: Room? = nil,
         sidebarVisible: Bool = false,
         onSelectEmbedded: ((Pane) -> Void)? = nil,
         onSelectChatEmbedded: ((DSHSession) -> Void)? = nil,
         onSelectRoomEmbedded: ((Room) -> Void)? = nil,
         onCloseEmbedded: (() -> Void)? = nil) {
        self.client = client
        self.embeddedCurrent = embeddedCurrent
        self.embeddedCurrentChat = embeddedCurrentChat
        self.embeddedCurrentRoom = embeddedCurrentRoom
        self.sidebarVisible = sidebarVisible
        self.onSelectEmbedded = onSelectEmbedded
        self.onSelectChatEmbedded = onSelectChatEmbedded
        self.onSelectRoomEmbedded = onSelectRoomEmbedded
        self.onCloseEmbedded = onCloseEmbedded
        _tabs = State(initialValue:
            WorkspaceTabsSync.cachedTabs(for: client))
    }

    /// Cold start: paint the cached hosts list (6h TTL) immediately;
    /// the first poll replaces it and re-saves the raw body.
    @State private var hosts: [Host] = OfflineCache.cachedHosts() ?? []
    /// True while the tree is painting cached sidebar data that
    /// no successful refresh has replaced yet (cold start /
    /// offline). Cleared by the first successful hosts load.
    @State private var showingCachedData =
        OfflineCache.sidebarSavedAt() != nil
    @State private var statuses: [String: PaneStatus] = [:]
    @State private var statusSig = ""
    @State private var needsCount = 0
    @State private var error: String?
    @State private var search = ""
    /// New-session/conversation form seed (Web session dialog):
    /// host-header + carries the host and "$HOME/workspace";
    /// session-row + carries an anchor pane + the session's
    /// current path; the … menu carries neither.
    struct NewSessionSeed: Identifiable {
        let id = UUID()
        var hostId: String?
        var path = ""
        var anchorPane: Pane?
        var anchorSession: String?
    }
    @State private var newSessionSeed: NewSessionSeed?
    @State private var gridPane: Pane?
    /// Shared between the list page and the drawer instance:
    /// switching 主机/项目/Bot/聊天室/最近 happens in the drawer (Muse
    /// logic), the main list just renders the chosen grouping.
    @AppStorage("sidebarGroupMode") private var groupModeRaw = GroupMode.host.rawValue
    @AppStorage("sidebarSegmentVisible") private var segmentVisible = false
    @AppStorage("listDensity") private var densityRaw = ListDensity.compact.rawValue
    private var density: ListDensity {
        ListDensity(rawValue: densityRaw) ?? .compact
    }
    private var groupMode: GroupMode {
        get { GroupMode(rawValue: groupModeRaw) ?? .host }
        nonmutating set { groupModeRaw = newValue.rawValue }
    }
    @State private var recents: [HomeRecent] = OfflineCache.cachedRecents() ?? []
    @State private var botTopics: [String: String] = [:]
    @State private var botLimits: [String: Int] = [:]
    /// Bot catalog from /api/hosts/{host}/agents (web sidebar-bots):
    /// friendly name + agent per bot id. Pane payloads only carry
    /// bot_chat="<botId>/<chatId>" and a raw bot-xxx session name.
    @State private var botCatalog: [String: BotInfo] = OfflineCache.cachedBotCatalog()
    @State private var botActivity: BotActivityTarget?
    @State private var sessionRename: (host: String, session: String)?
    @State private var sessionRenameText = ""
    @State private var windowRenamePane: Pane?
    @State private var windowRenameText = ""
    @State private var newPaneAnchor: Pane?
    @State private var newPaneAgent = ""
    @State private var recentRename: HomeRecent?
    @State private var recentRenameText = ""
    @State private var newProjectText = ""
    @State private var showNewProject = false
    @State private var editingProject: ProjectEditorTarget?
    @State private var previewPane: Pane?
    @State private var projects = OfflineCache.cachedProjects() ?? PaneProjects()
    @State private var favoriteIds: Set<String> = OfflineCache.cachedFavorites() ?? []
    @State private var expanded: Set<String> = PaneListView.loadExpanded()
    @State private var tabs: [String] = []
    /// Mirror gate state for scoped tab publications.
    @State private var tabMirrorGeneration = ""
    @State private var tabMirrorRevision = -1
    /// Sync state (queue, seed, load-once) lives in the
    /// one shared WorkspaceTabsLogic.SyncOwner, not per
    /// view instance: drawer and list page are separate
    /// instances and must not PATCH independently.
    @State private var lastSeenCompletion: [String: Int] =
        (UserDefaults.standard.dictionary(forKey: "lastSeenCompletion") as? [String: Int]) ?? [:]
    @State private var sheetPane: Pane?
    @State private var sheetKind: SheetKind?
    @State private var renamePane: Pane?
    @State private var renameText = ""
    @State private var closeCandidate: Pane?
    @State private var jumpText = ""
    @State private var showJump = false
    @State private var contentHits: [String: PaneContentHit] = [:]
    @State private var contentProgress: PaneContentProgress?
    @State private var showSidebar = false
    @State private var recentsExpanded = false
    /// Extra rows granted per tree section by 展开更多 taps
    /// (row-budget paging, web treePage). Session-only, like
    /// web's treePages map; expand/collapse memory is separate
    /// (sidebarExpanded) and untouched by paging.
    @State private var treeLimits: [String: Int] = [:]
    /// New bot chat retry state (web sidebar-bots newChat: the
    /// plus button keeps its chat_id in dataset across a failed
    /// attempt, so a retry after a lost response reuses the id
    /// and the server dedupes instead of creating a second
    /// chat). Single slot: cleared on success, and replaced
    /// (fresh id) when a different bot is tapped.
    @State private var pendingBotChat: PendingBotChat?
    @State private var botChatFailure: BotChatFailure?
    @State private var creatingBotChats: Set<String> = []
    /// Harness sidebar management (web harnessManage): one prompt /
    /// confirmation at a time, mirroring the web dialogs.
    @State private var dshNewWorkspacePath: String?
    @State private var dshRenameWorkspace: DSHWorkspace?
    @State private var dshRenameText = ""
    @State private var dshRemoveWorkspace: DSHWorkspaceGroup?
    @State private var dshRenameChat: DSHSession?
    @State private var dshArchiveChat: DSHSession?
    @State private var dshStopArchiveChat: DSHSession?
    @State private var openedDSH: DSHSession?
    /// Last opened structured chat; its sidebar row carries
    /// the same accent wash as the current pane row. (Chat ids
    /// stay out of workspace tabs: the strip is pane-shaped.)
    @AppStorage("lastOpenedChatId") private var lastOpenedChatId = ""
    /// Muse new-chat mode choice (plugin virtual vs account
    /// native side chat): the host awaiting the pick, the hosts
    /// whose creation is in flight (their + stays disabled so a
    /// slow create is not duplicated), and the account list for
    /// the pick. Accounts are fetched only when the dialog is
    /// opened and read only by the dialog -- never by sidebar
    /// rows, which carry their account attribution on the
    /// session value itself (state isolation / perf).
    @State private var museNewChatHost: Host?
    @State private var creatingMuseChatHostIds: Set<String> = []
    /// WorkBuddy new task: the account host awaiting its first
    /// prompt (the server creates the task from that prompt --
    /// no empty-task create) and hosts with a create in flight.
    /// Read only by the alert / host + button, never by rows.
    @State private var workBuddyNewChatHost: Host?
    @State private var workBuddyNewChatPrompt = ""
    @State private var creatingWorkBuddyChatHostIds: Set<String> = []
    @State private var refreshingHostIds: Set<String> = []
    @State private var museAccounts: [MuseAccount] = []
    @State private var museAccountsLoading = false
    @State private var museAccountsError: String?
    /// Sidebar account-group edit: fetched on tap, presented in
    /// the shared editor sheet (never read by sidebar rows).
    @State private var editingMuseAccount: MuseAccount?
    /// Sidebar first-account add: pure headless OTP login sheet,
    /// presented from the new-chat dialog when no account exists
    /// yet (state read only by the dialog/sheet, never rows).
    @State private var showMuseHeadlessLogin = false
    /// Chatroom segment rows. Cached list paints first;
    /// refreshed only while the 聊天室 segment is showing
    /// (loadAux gate + segment-entry task), never on the
    /// hosts poll cadence for other segments.
    @State private var rooms: [Room] =
        OfflineCache.cachedRooms() ?? []
    @State private var showNewRoom = false
    @State private var newRoomName = ""
    @State private var newRoomTopic = ""
    @State private var creatingRoom = false
    /// Standalone list page: room push target (the drawer
    /// swaps on the canvas instead).
    @State private var openedRoom: Room?
    @State private var importedChats: [ImportedChat] = []
    @State private var showImportShare = false
    @State private var removingImport: ImportedChat?
    /// Embedded-only presentations (no nav stack to push on):
    /// bot 管理 / imported-share message page.
    @State private var showBotsManage = false
    @State private var presentedImport: ImportedChat?
    /// Drawer … menu destinations (the old 窗格 tab toolbar
    /// menu, now presented as sheets from the drawer).
    @State private var drawerSheet: DrawerSheet?
    @State private var segmentDragX: CGFloat = 0

    enum DrawerSheet: String, Identifiable {
        case shares, bots, projects
        var id: String { rawValue }
        var title: String {
            switch self {
            case .shares: return "分享链接"
            case .bots: return "Bots"
            case .projects: return "项目"
            }
        }
    }

    struct PendingBotChat {
        var key: String
        var chatId: String
    }

    struct BotChatFailure {
        var key: String
        var host: Host
        var group: BotGroup
        var message: String
    }

    enum GroupMode: String, CaseIterable { case host = "主机", project = "项目", bot = "Bot", room = "聊天室", recent = "最近" }
    struct BotActivityTarget: Identifiable {
        var host: Host
        var group: BotGroup
        var id: String { host.id + "/" + group.botId }
    }

    enum SheetKind: String, Identifiable {
        case files, git, models, shares
        var id: String { rawValue }
    }

    private var allPanes: [Pane] { hosts.flatMap { $0.panes ?? [] } }

    private var isEmbedded: Bool { onSelectEmbedded != nil }

    private var isSearching: Bool {
        !search.trimmingCharacters(in: .whitespaces).isEmpty
    }

    /// Workspace-tab highlight (web .workspace-tab[aria-current]):
    /// the drawer's current pane, else the most recently opened
    /// tab (recordTab moves the opened pane to the end).
    private var activeTabId: String? { embeddedCurrent?.id ?? tabs.last }

    // MARK: - row-budget paging (web treePage, 120-row budget)
    //
    // Web divides a global 120-row budget down the tree and pages
    // each level. Mobile equivalent, kept simple: when the tree
    // would render over budget, every expanded section caps at
    // 30 rows and grows by 30 per 展开更多 tap. Searching never
    // truncates (web force-expands search hits). The estimate
    // counts pane rows plus the duplicated favorites/recents
    // rows; section headers ride along uncounted, so the real
    // row count can exceed 120 somewhat — the cap is a render
    // bound, not an exact budget.

    private var overRowBudget: Bool {
        // Recents render pinned rows in full plus at most 8
        // unpinned (web MAX_ROWS), unless expanded.
        let pinned = recents.filter { $0.pinned == true }.count
        let recentRows = recentsExpanded ? recents.count
            : pinned + min(recents.count - pinned, 8)
        return allPanes.count + favoriteIds.count + recentRows > 120
    }

    /// Recent alias per pane (web TmuxRecents.nameFor: the pin
    /// label, else the favorite title the server sends along).
    private var recentAliases: [String: String] {
        var aliases: [String: String] = [:]
        for entry in recents {
            let label = (entry.label ?? "").trimmingCharacters(in: .whitespaces)
            let title = (entry.title ?? "").trimmingCharacters(in: .whitespaces)
            let alias = label.isEmpty ? title : label
            if !alias.isEmpty { aliases[entry.pane] = alias }
        }
        return aliases
    }

    /// Pane row title (web paneDisplayName): custom_name, else
    /// the recent alias, else title, else window_name. Used by
    /// the tree, favorites and the workspace tab strip alike.
    private func paneTitle(_ pane: Pane) -> String {
        if let custom = pane.customName, !custom.isEmpty { return custom }
        if let alias = recentAliases[pane.id] { return alias }
        if let title = pane.title, !title.isEmpty,
           title.trimmingCharacters(in: .whitespaces) != "Greeting" {
            return title
        }
        return pane.windowName ?? pane.session ?? pane.id
    }

    /// Rows of a section to render now.
    private func cappedCount(key: String, total: Int) -> Int {
        guard !isSearching, overRowBudget else { return total }
        return min(total, 30 + (treeLimits[key] ?? 0))
    }

    @ViewBuilder
    private func moreRowsButton(key: String, total: Int, shown: Int,
                                leading: CGFloat = 16) -> some View {
        if shown < total {
            Button {
                treeLimits[key, default: 0] += 30
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: "chevron.down")
                        .font(.caption2.weight(.semibold))
                    Text("展开更多（还有 \(total - shown)）")
                }
                .font(.caption)
                .foregroundStyle(.secondary)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .listRowInsets(EdgeInsets(top: 5, leading: leading,
                                      bottom: 5, trailing: 16))
        }
    }

    /// Drawer current-pane marker (web .pane.selected): accent
    /// row background + checkmark. Only embedded mode has a
    /// current pane; the list page has no selection concept.
    private func isCurrent(_ paneId: String) -> Bool {
        isEmbedded && paneId == embeddedCurrent?.id
    }

    // Current pane reads from the accent row wash alone
    // (Muse-style selection), no checkmark badge.

    private func openPaneById(_ paneId: String) {
        openPane(allPanes.first(where: { $0.id == paneId }) ?? Pane(id: paneId))
    }

    /// Open a structured chat: embedded (sidebar canvas)
    /// swaps in place via the shell; the standalone list
    /// page keeps its navigation push. Every entry —
    /// row tap, new chat, # jump — goes through here so
    /// no path can resurrect the popup presentation.
    private func openChat(_ session: DSHSession) {
        lastOpenedChatId = session.id
        if let onSelectChatEmbedded {
            onSelectChatEmbedded(session)
        } else {
            openedDSH = session
        }
    }

    private func openPane(_ pane: Pane) {
        markSeen(pane.id)
        recordTab(pane.id)
        if let onSelectEmbedded {
            // Drawer: swap in place; the owner closes the drawer.
            onSelectEmbedded(pane)
        } else {
            gridPane = pane
        }
    }

    /// Compact two-row header (list page + drawer share it):
    /// row 1 = search field + expand/collapse-all, row 2 =
    /// 主机|项目|Bot|聊天室|最近 segmented + workspace tabs scrolling in
    /// the remaining width. Replaces the old stack of large
    /// title + searchable + segmented + tab strip (five layers
    /// ate half the screen, leaving two list rows visible).
    private var headerBar: some View {
        VStack(spacing: 8) {
            searchField
            // Muse logic: 主机/项目/Bot/聊天室/最近 switching lives in the
            // left drawer only; the main list page has no segment
            // tab row, just search (+ workspace tabs when open).
            // 主机|项目|Bot|聊天室|最近 segment lives in the drawer bottom
            // controls (lower half), not up here.
            if !tabs.isEmpty {
                tabStrip
            }
        }
        .padding(.horizontal, 16)
        .padding(.top, 4)
        .padding(.bottom, 10)
        .background(Color.twGroupedBackground)
    }

    private var searchField: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass")
                .font(.caption).foregroundStyle(.tertiary)
            TextField("编号 / 标题 / 路径", text: $search)
                .font(.subheadline)
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
                .submitLabel(.search)
            if !search.isEmpty {
                Button { search = "" } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundStyle(.tertiary)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("清除搜索")
            }
        }
        .padding(.horizontal, 12)
        .frame(height: 36)
        .background(Color.twTertiaryFill,
                    in: RoundedRectangle(cornerRadius: 12))
    }

    @ViewBuilder
    private var listHeaderRows: some View {
        if showingCachedData, !hosts.isEmpty {
            HStack(spacing: 4) {
                Image(systemName: "clock.arrow.circlepath")
                Text(OfflineCache.sidebarSavedAt().map {
                    "离线缓存 · \($0.formatted(date: .omitted, time: .shortened))"
                } ?? "离线缓存")
                Spacer()
            }
            .font(.caption2).foregroundStyle(.tertiary)
            .listRowInsets(EdgeInsets(top: 2, leading: 16,
                                      bottom: 2, trailing: 16))
            .listRowSeparator(.hidden)
            .listRowBackground(Color.twGroupedBackground)
        }
        if let failure = botChatFailure {
            HStack(spacing: 8) {
                Text(failure.message).foregroundStyle(.red)
                Spacer()
                Button("重试") {
                    newBotChat(host: failure.host, group: failure.group)
                }
                .disabled(creatingBotChats.contains(failure.key))
                Button {
                    // Dismissing keeps the pending chat_id:
                    // tapping ＋ on the same bot still retries
                    // with the same id.
                    botChatFailure = nil
                } label: {
                    Image(systemName: "xmark")
                        .font(.caption2).foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("关闭提示")
            }
        }
        if !creatingMuseChatHostIds.isEmpty {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("正在创建 Muse 对话…")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        if let error {
            Text(error).foregroundStyle(.red)
        }
        if let progress = contentProgress,
           !search.trimmingCharacters(in: .whitespaces).isEmpty {
            HStack(spacing: 8) {
                if !progress.finished { ProgressView() }
                VStack(alignment: .leading, spacing: 1) {
                    Text("\(progress.stage) · 正文 \(progress.done)/\(progress.total)")
                        .font(.caption).foregroundStyle(.secondary)
                    if !progress.routeSummary.isEmpty {
                        Text(progress.routeSummary)
                            .font(.caption2).foregroundStyle(.secondary)
                    }
                }
            }
        }
        if !search.trimmingCharacters(in: .whitespaces).isEmpty {
            // Web counts imported-share hits in the same total.
            let importHits = groupMode == .host
                ? importedChats.filter { chat in
                    PaneContentSearch.matches(
                        chat.displayName + " " + (chat.url ?? ""),
                        terms: PaneContentSearch.terms(from: search))
                }.count
                : 0
            Text("命中 \(filteredPanes.count + importHits) 个")
                .font(.caption).foregroundStyle(.secondary)
                .listRowInsets(EdgeInsets(top: 2, leading: 16,
                                          bottom: 2, trailing: 16))
                .listRowSeparator(.hidden)
                .listRowBackground(Color.twGroupedBackground)
            if filteredPanes.isEmpty && contentProgress?.finished != false {
                Text("没有匹配的会话").foregroundStyle(.secondary)
            }
        }
    }

    @ViewBuilder
    private var listSections: some View {
        // Web order: the tree first (hosts + imported shares,
        // projects, or the bot panel), 最近 below the tree.
        // No favorites section — web favorites are the per-row
        // star and the home board.
        if groupMode == .room {
            // Explicit branch: 聊天室 sits right of Bot and
            // must never fall through into the project tree.
            roomSection
        } else if groupMode == .bot {
            botSection
        } else if groupMode == .host {
            hostSections
            importedSection
        } else if groupMode == .recent {
            // 最近 is its own tab (right of 聊天室, matching
            // Web Host|Project|Bot|聊天室|Recent); pinned-first
            // logic inside recentsSection is unchanged.
            recentsSection
        } else {
            projectSections
        }
    }

    private var paneList: some View {
        ScrollViewReader { proxy in
        List {
            listHeaderRows
            listSections
        }
        .onChange(of: sidebarVisible) { _, visible in
            if visible { revealCurrent(proxy: proxy) }
        }
        .onChange(of: embeddedCurrent?.id) { _, _ in
            if sidebarVisible { revealCurrent(proxy: proxy) }
        }
        .onChange(of: embeddedCurrentChat?.id) { _, _ in
            if sidebarVisible { revealCurrent(proxy: proxy) }
        }
        .onChange(of: embeddedCurrentRoom?.id) { _, _ in
            if sidebarVisible { revealCurrent(proxy: proxy) }
        }
        }
        // Orca/Muse language: grouped rounded cards on a
        // grouped background, sections separated by whitespace
        // and faint inset separators instead of full-width
        // rules on white.
        .listStyle(.insetGrouped)
        .scrollContentBackground(.hidden)
        .background(Color.twGroupedBackground)
        .environment(\.defaultMinListRowHeight, density.rowHeight)
        .listSectionSpacing(density.sectionSpacing)
        .contentMargins(.top, 2, for: .scrollContent)
        // Clear the floating tab bar so the last rows are
        // never half-covered.
        .contentMargins(.bottom, 16, for: .scrollContent)
    }

    @ToolbarContentBuilder
    private var listToolbar: some ToolbarContent {
        twCompactItem(placement: .topBarLeading) {
            // List page only; the drawer has its own header.
            HStack(spacing: 0) {
                Button { showJump = true } label: {
                    CompactBarIcon(systemName: "number", secondary: true)
                }
                .accessibilityLabel("按编号跳转")
            }
        }
        twCompactItem(placement: .topBarTrailing) {
            // Slim …: high-frequency only. 主机与系统/系统深度/
            // 会话休眠/对话快照/导入的分享/Agent 调用/打开分享链接
            // live in Settings 功能; 待处理/网格 are bottom-bar
            // tabs; DSH chats are already in the host tree.
            Menu {
                Button {
                    newSessionSeed = NewSessionSeed()
                } label: {
                    Label("新建会话", systemImage: "plus")
                }
                NavigationLink {
                    SharesView(api: client)
                } label: {
                    Label("分享链接", systemImage: "link")
                }
                NavigationLink {
                    BotsView(api: client, hosts: hosts, onOpenPane: openPaneById)
                } label: {
                    Label("Bots", systemImage: "person.2")
                }
                NavigationLink {
                    ProjectsView(api: client, panes: allPanes, onOpenPane: openPaneById)
                } label: {
                    Label("项目", systemImage: "folder.badge.gearshape")
                }
                Divider()
                Button { setAllExpanded(true) } label: {
                    Label("展开全部", systemImage: "chevron.down.circle")
                }
                Button { setAllExpanded(false) } label: {
                    Label("折叠全部", systemImage: "chevron.right.circle")
                }
            } label: {
                CompactBarIcon(systemName: "ellipsis")
                    .badge(needsCount)
            }
        }
    }

    /// Drawer header: title + counts only. # jump, … menu and
    /// the 主机|项目|Bot|聊天室|最近 segment live in the bottom controls
    /// (lower half); new session is the host-header +.
    private var drawerHeader: some View {
        HStack(spacing: 6) {
            Text("会话").font(.headline)
            Button { setAllExpanded(true) } label: {
                Image(systemName: "chevron.down.circle")
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain).foregroundStyle(.secondary)
            .accessibilityLabel("展开全部")
            Button { setAllExpanded(false) } label: {
                Image(systemName: "chevron.right.circle")
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain).foregroundStyle(.secondary)
            .accessibilityLabel("折叠全部")
            Spacer()
            Text("\(hosts.count) hosts · \(allPanes.count) panes")
                .font(.caption2.monospaced())
                .foregroundStyle(.tertiary)
                .lineLimit(1)
        }
        .padding(.horizontal, 12)
        .padding(.top, 6)
        .padding(.bottom, 4)
    }

    @ViewBuilder
    private var drawerMenuItems: some View {
        // High-frequency only; the rest moved to Settings 功能,
        // the bottom bar (待处理/网格) or the host tree (dsh).
        Button { drawerSheet = .shares } label: {
            Label("分享链接", systemImage: "link")
        }
        Button { drawerSheet = .bots } label: {
            Label("Bots", systemImage: "person.2")
        }
        Button { drawerSheet = .projects } label: {
            Label("项目", systemImage: "folder.badge.gearshape")
        }
        Divider()
        Button { setAllExpanded(true) } label: {
            Label("展开全部", systemImage: "chevron.down.circle")
        }
        Button { setAllExpanded(false) } label: {
            Label("折叠全部", systemImage: "chevron.right.circle")
        }
    }

    @ViewBuilder
    private func drawerSheetContent(_ sheet: DrawerSheet) -> some View {
        switch sheet {
        case .shares: SharesView(api: client)
        case .bots:
            BotsView(api: client, hosts: hosts,
                     onOpenPane: openPaneById)
        case .projects:
            ProjectsView(api: client, panes: allPanes,
                         onOpenPane: openPaneById)
        }
    }

    /// Drawer column: header + compact header bar + tree on a
    /// solid system background. No NavigationStack, title,
    /// searchable or toolbar — the drawer cover owns chrome.
    private var embeddedColumn: some View {
        VStack(spacing: 0) {
            drawerHeader
            headerBar
            paneList
            if segmentVisible {
                Divider()
                drawerBottomControls
                    .transition(.move(edge: .bottom)
                        .combined(with: .opacity))
            }
        }
        .background(Color.twSystemBackground)
    }

    /// Bottom controls: 主机|项目|Bot|聊天室|最近 segment with a sliding
    /// indicator; swipe left/right on this bottom area switches
    /// mode (drag follows the indicator, release snaps), tap
    /// also works. Expand/collapse-all on its right. # jump
    /// and 更多 are gone (search replaces jump; share/bots
    /// live in Settings 功能). The drag is local to this row
    /// so it never fights the sidebar canvas slide.
    private var drawerBottomControls: some View {
        groupSegment
            .padding(.horizontal, 16)
            .padding(.top, 8)
            .padding(.bottom, 6)
            .background(Color.twGroupedBackground)
    }

    private var groupSegment: some View {
        GeometryReader { geo in
            let modes = GroupMode.allCases
            let cellW = geo.size.width / CGFloat(modes.count)
            let index = modes.firstIndex(of: groupMode) ?? 0
            ZStack(alignment: .leading) {
                RoundedRectangle(cornerRadius: 9)
                    .fill(Color.twSecondaryBackground)
                RoundedRectangle(cornerRadius: 7)
                    .fill(Color.twSystemBackground)
                    .shadow(color: .black.opacity(0.12),
                            radius: 3, y: 1)
                    .frame(width: cellW - 4, height: 28)
                    .offset(x: CGFloat(index) * cellW + 2
                            + segmentDragX)
                HStack(spacing: 0) {
                    ForEach(modes, id: \.self) { mode in
                        Button {
                            withAnimation(.spring(
                                response: 0.32,
                                dampingFraction: 0.82)) {
                                groupMode = mode
                                segmentDragX = 0
                            }
                        } label: {
                            Text(mode.rawValue)
                                .font(.subheadline.weight(
                                    mode == groupMode
                                        ? .semibold : .regular))
                                .foregroundStyle(
                                    mode == groupMode
                                        ? Color.primary
                                        : Color.secondary)
                                .scaleEffect(
                                    mode == groupMode ? 1.06 : 0.96)
                                .frame(width: cellW, height: 32)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(mode.rawValue)
                        .accessibilityAddTraits(
                            mode == groupMode
                                ? [.isSelected] : [])
                    }
                }
            }
            .simultaneousGesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { _ in CanvasGestureExclusion.suppress() }
                    .onEnded { _ in CanvasGestureExclusion.releaseSoon() })
            .gesture(
                DragGesture(minimumDistance: 12)
                    .onChanged { value in
                        let dx = value.translation.width
                        // Indicator follows, clamped to one cell.
                        segmentDragX = min(max(dx, -cellW), cellW)
                    }
                    .onEnded { value in
                        let dx = value.translation.width
                        var next = index
                        if dx < -28, index < modes.count - 1 {
                            next = index + 1
                        } else if dx > 28, index > 0 {
                            next = index - 1
                        }
                        withAnimation(.spring(
                            response: 0.32,
                            dampingFraction: 0.82)) {
                            groupMode = modes[next]
                            segmentDragX = 0
                        }
                    })
        }
        .frame(height: 32)
        .canvasGestureExcluded("groupSegment")
    }

    /// Push targets the list page reaches by navigation are
    /// presented from the drawer instead (no stack to push on).
    private func embeddedPresentations<V: View>(_ view: V) -> some View {
        view
            .sheet(isPresented: $showBotsManage) {
                NavigationStack {
                    BotsView(api: client, hosts: hosts,
                             onOpenPane: openPaneById)
                        .toolbar {
                            ToolbarItem(placement: .topBarLeading) {
                                Button("关闭") { showBotsManage = false }
                            }
                        }
                }
                .presentationDetents([.large])
            }
            .sheet(item: $drawerSheet) { sheet in
                NavigationStack {
                    drawerSheetContent(sheet)
                        .navigationTitle(sheet.title)
                        .navigationBarTitleDisplayMode(.inline)
                        .toolbar {
                            ToolbarItem(placement: .topBarLeading) {
                                Button("关闭") { drawerSheet = nil }
                            }
                        }
                }
                .presentationDetents([.large])
            }
            .sheet(item: $presentedImport) { chat in
                NavigationStack {
                    ImportedMessagesView(api: client, chat: chat)
                        .toolbar {
                            ToolbarItem(placement: .topBarLeading) {
                                Button("关闭") { presentedImport = nil }
                            }
                        }
                }
                .presentationDetents([.large])
            }
    }

    private var mainColumn: some View {
        VStack(spacing: 0) {
            headerBar
            paneList
        }
        .overlay(alignment: .leading) { edgeDrawerHandle }
        .navigationTitle("TmuxWeb")
        .navigationBarTitleDisplayMode(.inline)
        .navigationDestination(for: Pane.self) { pane in
            // No visit from onAppear: openPane already
            // recorded the user activation that pushed
            // here; appearance alone never bumps recency.
            PaneDetailView(client: client, pane: pane)
                .onAppear { markSeen(pane.id) }
        }
        .navigationDestination(item: $openedDSH) { session in
            DSHChatView(api: client, session: session)
                .onAppear { lastOpenedChatId = session.id }
        }
        .navigationDestination(item: $openedRoom) { room in
            RoomChatView(api: client, room: room,
                         onRoomGone: {
                             openedRoom = nil
                             Task { await loadRooms() }
                         },
                         onOpenMemberChat: { paneId in
                             openPaneById(paneId)
                             openedRoom = nil
                         })
                .id(RoomLogic.roomScope(
                    profileId: client.config.profileId,
                    baseURL: client.config.baseURL,
                    roomId: room.id))
        }
        .toolbar { listToolbar }
    }

    /// Left-edge strip: swipe right opens the sidebar drawer
    /// (Muse logic). Narrow + travel required so list
    /// scrolling and row swipes keep working.
    private var edgeDrawerHandle: some View {
        Color.clear
            .frame(width: 24)
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 24)
                    .onEnded { value in
                        if value.translation.width > 48,
                           abs(value.translation.height) < 60 {
                            withAnimation(.easeInOut(duration: 0.25)) {
                                showSidebar = true
                            }
                        }
                    })
            .accessibilityHidden(true)
    }

    // Modifier chain split into generic wrappers: each chunk
    // type-checks as its own expression (the full chain on one
    // expression timed out the solver).
    private func presentationsA<V: View>(_ view: V) -> some View {
        view
            .alert("按编号跳转", isPresented: $showJump) {
                TextField("编号，如 12", text: $jumpText)
                    .keyboardType(.numberPad)
                Button("取消", role: .cancel) { jumpText = "" }
                Button("打开") { jumpToNumber() }
            }
            .alert("改对话名", isPresented: Binding(
                get: { renamePane != nil },
                set: { if !$0 { renamePane = nil } })) {
                TextField("名称", text: $renameText)
                Button("取消", role: .cancel) { renamePane = nil }
                Button("保存") { saveRename() }
            }
            .alert("改会话名", isPresented: Binding(
                get: { sessionRename != nil },
                set: { if !$0 { sessionRename = nil } })) {
                TextField("会话名", text: $sessionRenameText)
                Button("取消", role: .cancel) { sessionRename = nil }
                Button("保存") { saveSessionRename() }
            }
            .alert("改窗口名", isPresented: Binding(
                get: { windowRenamePane != nil },
                set: { if !$0 { windowRenamePane = nil } })) {
                TextField("窗口名", text: $windowRenameText)
                Button("取消", role: .cancel) { windowRenamePane = nil }
                Button("保存") { saveWindowRename() }
            }
            .alert("在此会话新建窗格", isPresented: Binding(
                get: { newPaneAnchor != nil },
                set: { if !$0 { newPaneAnchor = nil } })) {
                TextField("agent（留空为 shell）", text: $newPaneAgent)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                Button("取消", role: .cancel) { newPaneAnchor = nil }
                Button("创建") { createPaneInSession() }
            }
            .alert("改置顶名", isPresented: Binding(
                get: { recentRename != nil },
                set: { if !$0 { recentRename = nil } })) {
                TextField("名称（留空恢复默认）", text: $recentRenameText)
                Button("取消", role: .cancel) { recentRename = nil }
                Button("保存") { saveRecentRename() }
            }
            .alert("新建项目", isPresented: $showNewProject) {
                TextField("项目名", text: $newProjectText)
                Button("取消", role: .cancel) { newProjectText = "" }
                Button("创建") { createProject() }
            }
            .sheet(item: $editingProject) { target in
                ProjectMembersEditorView(
                    api: client, name: target.name, panes: allPanes,
                    projects: projects,
                    titleFor: { paneTitle($0) }) {
                    Task {
                        if let p = try? await client.paneProjects() {
                            projects = p
                        }
                    }
                }
                .presentationDetents([.large])
            }
    }

    private func presentationsB<V: View>(_ view: V) -> some View {
        view
            .alert("添加 dsh 工作区", isPresented: Binding(
                get: { dshNewWorkspacePath != nil },
                set: { if !$0 { dshNewWorkspacePath = nil } })) {
                TextField("服务器上的文件夹路径",
                          text: Binding(
                            get: { dshNewWorkspacePath ?? "" },
                            set: { dshNewWorkspacePath = $0 }))
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                Button("取消", role: .cancel) { dshNewWorkspacePath = nil }
                Button("添加") {
                    let path = (dshNewWorkspacePath ?? "")
                        .trimmingCharacters(in: .whitespaces)
                    dshNewWorkspacePath = nil
                    if !path.isEmpty {
                        Task {
                            do {
                                try await client.dshCreateWorkspace(path: path)
                                await load(refresh: true)
                            } catch {
                                self.error = "dsh 操作失败：\(error.localizedDescription)"
                            }
                        }
                    }
                }
            } message: {
                Text("dsh 所在服务器上的文件夹路径。文件夹不存在时会创建。")
            }
            .alert("改工作区名", isPresented: Binding(
                get: { dshRenameWorkspace != nil },
                set: { if !$0 { dshRenameWorkspace = nil } })) {
                TextField("新名称（最长 120 字）", text: $dshRenameText)
                Button("取消", role: .cancel) { dshRenameWorkspace = nil }
                Button("改名") {
                    if let ws = dshRenameWorkspace {
                        let title = dshRenameText
                            .trimmingCharacters(in: .whitespaces)
                        dshRenameWorkspace = nil
                        if !title.isEmpty {
                            Task {
                                do {
                                    try await client.dshRenameWorkspace(
                                        id: ws.id, title: title)
                                    await load(refresh: true)
                                } catch {
                                    self.error = "dsh 操作失败：\(error.localizedDescription)"
                                }
                            }
                        }
                    }
                }
            }
            .alert("改对话名", isPresented: Binding(
                get: { dshRenameChat != nil },
                set: { if !$0 { dshRenameChat = nil } })) {
                TextField("新名称（最长 120 字）", text: $dshRenameText)
                Button("取消", role: .cancel) { dshRenameChat = nil }
                Button("改名") {
                    if let chat = dshRenameChat {
                        let title = dshRenameText
                            .trimmingCharacters(in: .whitespaces)
                        dshRenameChat = nil
                        if !title.isEmpty {
                            Task {
                                do {
                                    try await client.chatRenameSession(
                                        provider: chat.chatProvider,
                                        sid: chat.sid, title: title)
                                    await load(refresh: true)
                                } catch {
                                    self.error = "\(chat.chatProvider.displayName) 操作失败：\(error.localizedDescription)"
                                }
                            }
                        }
                    }
                }
            }
            .confirmationDialog("移除 dsh 工作区",
                                isPresented: Binding(
                                    get: { dshRemoveWorkspace != nil },
                                    set: { if !$0 { dshRemoveWorkspace = nil } }),
                                titleVisibility: .visible) {
                Button("移除", role: .destructive) {
                    if let group = dshRemoveWorkspace {
                        dshRemoveWorkspace = nil
                        Task {
                            do {
                                try await client.dshDeleteWorkspace(id: group.id)
                                await load(refresh: true)
                            } catch {
                                self.error = "dsh 操作失败：\(error.localizedDescription)"
                            }
                        }
                    }
                }
                Button("取消", role: .cancel) { dshRemoveWorkspace = nil }
            } message: {
                let count = dshRemoveWorkspace?.chats.count ?? 0
                Text("「\(dshRemoveWorkspace?.label ?? "")」只从列表移除：文件夹、文件和对话记录都会保留。"
                     + (count > 0 ? "其中 \(count) 个对话会回到「未指定工作区」。" : ""))
            }
            .confirmationDialog("归档对话",
                                isPresented: Binding(
                                    get: { dshArchiveChat != nil },
                                    set: { if !$0 { dshArchiveChat = nil } }),
                                titleVisibility: .visible) {
                Button("归档", role: .destructive) {
                    if let chat = dshArchiveChat {
                        dshArchiveChat = nil
                        dshArchive(chat, stop: false)
                    }
                }
                Button("取消", role: .cancel) { dshArchiveChat = nil }
            } message: {
                // WorkBuddy archive drops the task row
                // server-side; dsh/Muse archive only hides it.
                if dshArchiveChat?.chatProvider == .workbuddy {
                    Text("「\(dshArchiveChat?.displayTitle ?? "")」将从列表移除，任务记录随之删除。")
                } else {
                    Text("「\(dshArchiveChat?.displayTitle ?? "")」从列表隐藏，记录保留，可在 \(dshArchiveChat?.chatProvider.displayName ?? "dsh") 里恢复。")
                }
            }
            .confirmationDialog("对话还在运行",
                                isPresented: Binding(
                                    get: { dshStopArchiveChat != nil },
                                    set: { if !$0 { dshStopArchiveChat = nil } }),
                                titleVisibility: .visible) {
                Button("停止并归档", role: .destructive) {
                    if let chat = dshStopArchiveChat {
                        dshStopArchiveChat = nil
                        dshArchive(chat, stop: true)
                    }
                }
                Button("取消", role: .cancel) { dshStopArchiveChat = nil }
            } message: {
                Text("这个对话有正在进行的任务。归档会先停止它。")
            }
            .alert("新建 WorkBuddy 对话", isPresented: Binding(
                get: { workBuddyNewChatHost != nil },
                set: { if !$0 { workBuddyNewChatHost = nil } })) {
                TextField("首条消息", text: $workBuddyNewChatPrompt)
                Button("取消", role: .cancel) {
                    workBuddyNewChatHost = nil
                }
                Button("创建") {
                    if let host = workBuddyNewChatHost {
                        let prompt = workBuddyNewChatPrompt
                            .trimmingCharacters(
                                in: .whitespacesAndNewlines)
                        workBuddyNewChatHost = nil
                        if !prompt.isEmpty {
                            workBuddyCreateChat(host: host,
                                                prompt: prompt)
                        }
                    }
                }
                .disabled(workBuddyNewChatPrompt
                    .trimmingCharacters(
                        in: .whitespacesAndNewlines).isEmpty)
            } message: {
                Text("在「\(workBuddyNewChatHost?.displayName ?? "")」账号下新建任务，首条消息即创建并发送。")
            }
            .confirmationDialog("新建 Muse 对话",
                                isPresented: Binding(
                                    get: { museNewChatHost != nil },
                                    set: { if !$0 { museNewChatHost = nil } }),
                                titleVisibility: .visible) {
                if let host = museNewChatHost {
                    if host.isMuseAccountHost {
                        Button("账号原生 Side Chat · \(host.displayName)") {
                            museNewChatHost = nil
                            museCreateAccountChat(
                                host: host,
                                accountId: host.museAccountId,
                                accountName: host.name)
                        }
                        Button("插件虚拟会话") {
                            museNewChatHost = nil
                            museCreateVirtualChat(host: host)
                        }
                    } else {
                        Button("插件虚拟会话") {
                            museNewChatHost = nil
                            museCreateVirtualChat(host: host)
                        }
                        if museAccounts.isEmpty {
                            Button(museAccountsLoading
                                   ? "账号原生 Side Chat（加载账号中…）"
                                   : "账号原生 Side Chat（暂无账号）") {}
                                .disabled(true)
                            if !museAccountsLoading {
                                Button("验证码登录添加账号…") {
                                    museNewChatHost = nil
                                    // Present after the dialog's
                                    // dismiss animation, or SwiftUI
                                    // drops the sheet.
                                    Task {
                                        try? await Task.sleep(
                                            for: .milliseconds(400))
                                        showMuseHeadlessLogin = true
                                    }
                                }
                            }
                        } else {
                            ForEach(museAccounts) { account in
                                Button("账号原生 Side Chat · \(account.name)") {
                                    museNewChatHost = nil
                                    museCreateAccountChat(
                                        host: host,
                                        accountId: account.id,
                                        accountName: account.name)
                                }
                            }
                        }
                    }
                }
                Button("取消", role: .cancel) { museNewChatHost = nil }
            } message: {
                if museNewChatHost?.isMuseAccountHost == true {
                    Text("账号原生 Side Chat：在「\(museNewChatHost?.displayName ?? "")」账号下创建真实对话\n"
                         + "插件虚拟会话：Muse app 不可见，由主聊处理")
                } else if let museAccountsError, museAccounts.isEmpty {
                    Text("插件虚拟会话：Muse app 不可见，由主聊处理（默认）\n"
                         + "账号列表加载失败：\(museAccountsError)")
                } else if !museAccountsLoading && museAccounts.isEmpty {
                    Text("插件虚拟会话：Muse app 不可见，由主聊处理（默认）\n"
                         + "暂无 Muse 账号，验证码登录添加后"
                         + "可创建账号原生 Side Chat")
                } else {
                    Text("插件虚拟会话：Muse app 不可见，由主聊处理（默认）\n"
                         + "账号原生 Side Chat：在所选账号下创建真实对话")
                }
            }
    }

    private func presentationsC<V: View>(_ view: V) -> some View {
        view
            .sheet(isPresented: $showMuseHeadlessLogin) {
                MuseHeadlessLoginView(api: client) { _ in
                    Task {
                        await loadMuseAccounts()
                        if let fresh = try? await client.hosts(
                            refresh: true) {
                            hosts = fresh
                        }
                    }
                }
            }
            .sheet(item: $editingMuseAccount) { account in
                MuseAccountEditView(api: client, account: account) {
                    Task {
                        if let fresh = try? await client.hosts(
                            refresh: true) {
                            hosts = fresh
                        }
                    }
                }
            }
            .sheet(isPresented: $showImportShare) {
                ImportChatFormView(api: client) {
                    if let imported = try? await client.importedChats() {
                        importedChats = imported.chats ?? []
                    }
                }
                .presentationDetents([.large])
            }
            .confirmationDialog("移除「\(removingImport?.displayName ?? "")」？",
                                isPresented: Binding(
                                    get: { removingImport != nil },
                                    set: { if !$0 { removingImport = nil } }),
                                titleVisibility: .visible) {
                Button("移除", role: .destructive) {
                    if let chat = removingImport {
                        removingImport = nil
                        Task {
                            do {
                                try await client.deleteImportedChat(id: chat.id)
                                importedChats.removeAll { $0.id == chat.id }
                            } catch {
                                self.error = error.localizedDescription
                            }
                        }
                    }
                }
                Button("取消", role: .cancel) { removingImport = nil }
            } message: {
                Text("只移除本机保存的导入记录，不影响原分享。")
            }
            .sheet(item: $previewPane) { pane in
                NavigationStack {
                    PanePreviewView(client: client, pane: pane)
                        .navigationTitle(pane.displayTitle)
                        .navigationBarTitleDisplayMode(.inline)
                        .toolbar {
                            ToolbarItem(placement: .topBarLeading) {
                                Button("关闭") { previewPane = nil }
                            }
                            ToolbarItem(placement: .topBarTrailing) {
                                Button("打开") {
                                    previewPane = nil
                                    openPane(pane)
                                }
                            }
                        }
                }
                .presentationDetents([.large])
            }
            .confirmationDialog("关闭窗格？", isPresented: Binding(
                get: { closeCandidate != nil },
                set: { if !$0 { closeCandidate = nil } }),
                titleVisibility: .visible) {
                Button("关闭窗格", role: .destructive) { closePane() }
                Button("取消", role: .cancel) { closeCandidate = nil }
            } message: {
                Text(closeCandidate?.displayTitle ?? "")
            }
            .sheet(item: $newSessionSeed) { seed in
                // NewSessionView owns its NavigationStack +
                // 取消/创建; wrapping it again showed two 取消.
                NewSessionView(api: client, hosts: hosts,
                               initialHostId: seed.hostId,
                               initialPath: seed.path,
                               anchorPane: seed.anchorPane,
                               anchorSession: seed.anchorSession) { _ in
                    newSessionSeed = nil
                    Task { await load(refresh: true) }
                }
                .presentationDetents([.large])
            }
            .fullScreenCover(item: $gridPane) { pane in
                NavigationStack {
                    PaneDetailView(client: client, pane: pane)
                }
            }
            .sheet(item: $sheetKind) { kind in
                sheetContent(kind)
                .presentationDetents([.large])
            }
    }

    private func presentationsD<V: View>(_ view: V) -> some View {
        view
            .refreshable { await load(refresh: true) }
            .task { await poll() }
            .task { await pollStatuses() }
            .task { await loadAux() }
            .task(id: groupMode) {
                if groupMode == .bot { await loadBotCatalog() }
                // Rooms fetch on segment entry only; other
                // segments never pay for the room list.
                if groupMode == .room { await loadRooms() }
            }
            .sheet(item: $botActivity) { target in
                botActivityContent(target)
                .presentationDetents([.large])
            }
            .sheet(isPresented: $showNewRoom) {
                newRoomSheet
                    .presentationDetents([.medium])
            }
            .task(id: search) { await sidebarContentSearch() }
            .onChange(of: search) { _, _ in
                // Web clears treePages when the query changes.
                treeLimits = [:]
            }
            .sessionDrawer(isPresented: $showSidebar) {
                sidebarContent
            }
            .onReceive(NotificationCenter.default.publisher(
                for: .workspaceTabsChanged)) { note in
                // Mirror only: strip/sync-owner edits land
                // here so a removed tab does not resurrect
                // in chips, in the same order the strip
                // shows. Observers never PATCH -- separate
                // observers are not idempotent; intents go
                // straight to the shared sync owner.
                if let mirror = WorkspaceTabsSync.mirroredTabs(
                    from: note,
                    scope: WorkspaceTabsSync.scope(for: client),
                    lastGeneration: tabMirrorGeneration,
                    lastRevision: tabMirrorRevision) {
                    tabMirrorGeneration = mirror.generation
                    tabMirrorRevision = mirror.revision
                    if mirror.tabs != tabs { tabs = mirror.tabs }
                }
            }
            .onReceive(NotificationCenter.default.publisher(
                for: .hostsChanged)) { _ in
                // Plugin toggled / plugin account changed:
                // reload now so its host rows appear or
                // vanish immediately, not at the next poll.
                Task { await load() }
            }
    }

    var body: some View {
        if isEmbedded {
            // Drawer: no NavigationStack of its own (the cover
            // provides the panel); presentations still attach.
            embeddedPresentations(presentationsD(presentationsC(
                presentationsB(presentationsA(embeddedColumn)))))
        } else {
            NavigationStack {
                presentationsD(presentationsC(
                    presentationsB(presentationsA(mainColumn))))
            }
        }
    }

    @ViewBuilder
    private func sheetContent(_ kind: SheetKind) -> some View {
        if let pane = sheetPane {
            NavigationStack {
                Group {
                    switch kind {
                    case .files: FilesView(client: client, pane: pane)
                    case .git: GitView(client: client, pane: pane)
                    case .models: ModelPickerView(client: client, pane: pane)
                    case .shares: SharesView(api: client, paneId: pane.id)
                    }
                }
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) {
                        Button("关闭") { sheetKind = nil }
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func botActivityContent(_ target: BotActivityTarget) -> some View {
        BotActivityView(client: client, host: target.host,
                        group: target.group, statuses: statuses,
                        topics: botTopics) { pane in
            botActivity = nil
            openPane(pane)
        }
    }

    @ViewBuilder
    private var sidebarContent: some View {
        // Same tree, embedded; current = most recently
        // opened pane so it highlights with a checkmark.
        SessionSwitcherView(
            client: client,
            current: allPanes.first(where: { $0.id == tabs.last }),
            panes: allPanes,
            onClose: { showSidebar = false },
            onSelectChat: { session in
                // List-page drawer (no canvas): close and
                // push via navigationDestination, no cover.
                showSidebar = false
                openedDSH = session
            },
            onSelectRoom: { room in
                showSidebar = false
                openedRoom = room
            }) { pane in
            showSidebar = false
            openPane(pane)
        }
    }

    // MARK: - workspace tabs strip

    private var tabStrip: some View {
        // Precomputed once per render, never a first{}
        // scan per chip row. Chips render the same shared
        // order as the strip below the pane title row.
        let paneById = Dictionary(
            allPanes.map { ($0.id, $0) },
            uniquingKeysWith: { _, last in last })
        return ScrollViewReader { proxy in
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(tabs, id: \.self) { paneId in
                    let pane = paneById[paneId]
                    // Web .workspace-tab[aria-current]: accent
                    // marker + full-ink label on the active tab.
                    let isActive = paneId == activeTabId
                    HStack(spacing: 4) {
                        Button {
                            openPaneById(paneId)
                        } label: {
                            HStack(spacing: 4) {
                                if let n = pane?.number {
                                    Text("#\(n)").font(.caption2.monospaced())
                                        .foregroundStyle(.tertiary)
                                }
                                Text(pane.map { paneTitle($0) } ?? paneId)
                                    .font(.caption.weight(isActive ? .semibold : .regular))
                                    .lineLimit(1)
                                    .frame(maxWidth: 104, alignment: .leading)
                                if isUnread(paneId) {
                                    Circle().fill(.blue).frame(width: 6, height: 6)
                                }
                            }
                            .foregroundStyle(isActive ? Color.accentColor
                                             : Color.primary)
                        }
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(isActive ? .isSelected : [])
                        Button {
                            removeTab(paneId)
                        } label: {
                            Image(systemName: "xmark")
                                .font(.caption2).foregroundStyle(.tertiary)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("关闭标签")
                    }
                    .padding(.horizontal, 9).padding(.vertical, 4)
                    .background(isActive ? Color.accentColor.opacity(0.14)
                                : Color.twTertiaryFill,
                                in: Capsule())
                    .id(paneId)
                    .contextMenu {
                        Button {
                            closeTabs(keeping: paneId, side: .left)
                        } label: {
                            Label("关闭左侧标签", systemImage: "arrow.left.to.line")
                        }
                        Button {
                            closeTabs(keeping: paneId, side: .right)
                        } label: {
                            Label("关闭右侧标签", systemImage: "arrow.right.to.line")
                        }
                        Button {
                            closeTabs(keeping: paneId, side: .others)
                        } label: {
                            Label("关闭其他标签", systemImage: "rectangle.on.rectangle")
                        }
                        Button(role: .destructive) {
                            removeTab(paneId)
                        } label: {
                            Label("关闭标签", systemImage: "xmark")
                        }
                    }
                }
            }
            .padding(.leading, 16)
            .padding(.trailing, 16)
            .padding(.vertical, 1)
        }
        // Dragging the chips row scrolls chips only; it must
        // never flip sidebar/chat.
        .simultaneousGesture(
            DragGesture(minimumDistance: 0)
                .onChanged { _ in CanvasGestureExclusion.suppress() }
                .onEnded { _ in CanvasGestureExclusion.releaseSoon() })
        // Start-point exclusion (see CanvasGestureExclusion):
        // the flag above alone raced the canvas gesture.
        .canvasGestureExcluded("workspaceChips")
        .onAppear {
            // Keep the active tab in view (drawer opens on the
            // current pane's tab, which may sit off-screen).
            if let activeTabId, tabs.contains(activeTabId) {
                proxy.scrollTo(activeTabId, anchor: .leading)
            }
        }
        .onChange(of: activeTabId) { _, newValue in
            if let newValue, tabs.contains(newValue) {
                withAnimation(.easeInOut(duration: 0.2)) {
                    proxy.scrollTo(newValue, anchor: .leading)
                }
            }
        }
        // Sidebar expansion reveals the active chip; a
        // plain redraw/reorder (sync response, poll) never
        // scrolls the row.
        .onChange(of: sidebarVisible) { _, visible in
            if visible, let activeTabId,
               tabs.contains(activeTabId) {
                proxy.scrollTo(activeTabId, anchor: .leading)
            }
        }
        }
    }

    private enum TabCloseSide { case left, right, others }

    private func closeTabs(keeping paneId: String, side: TabCloseSide) {
        guard let index = tabs.firstIndex(of: paneId) else { return }
        let removed: [String]
        switch side {
        case .left: removed = Array(tabs[..<index])
        case .right: removed = Array(tabs[(index + 1)...])
        case .others: removed = tabs.filter { $0 != paneId }
        }
        guard !removed.isEmpty else { return }
        tabs = WorkspaceTabsLogic.removing(tabs, removed)
        WorkspaceTabsSync.owner(for: client).enqueue(
            .remove(removed))
    }

    // MARK: - sections

    @ViewBuilder
    private var recentsSection: some View {
        if !recents.isEmpty {
            // Web recents block: pinned rows first in their own
            // tinted group (all of them), then plain recents
            // capped at 8 (MAX_ROWS) until expanded.
            let pinned = recents.filter { $0.pinned == true }
            let rest = recents.filter { $0.pinned != true }
            Section {
                if isExpanded("recents", default: true) {
                    ForEach(pinned) { entry in recentRow(entry) }
                    ForEach(recentsExpanded ? rest
                            : Array(rest.prefix(8))) { entry in
                        recentRow(entry)
                    }
                    if rest.count > 8 {
                        Button(recentsExpanded ? "收起" : "展开全部 \(recents.count) 条") {
                            recentsExpanded.toggle()
                        }
                        .font(.caption).foregroundStyle(.secondary)
                            .listRowInsets(EdgeInsets(top: 5, leading: 16,
                                                      bottom: 5, trailing: 16))
                    }
                }
            } header: {
                HStack {
                    collapseHeader(key: "recents", title: "最近",
                                   count: recents.count,
                                   panes: recents.compactMap { e in
                                       allPanes.first(where: { $0.id == e.pane })
                                   },
                                   defaultExpanded: true)
                    Spacer()
                    Button("清空") { clearRecents() }
                        .font(.caption).foregroundStyle(.secondary)
                        .buttonStyle(.plain)
                }
            }
        }
    }

    private func recentRow(_ entry: HomeRecent) -> some View {
        let pane = allPanes.first(where: { $0.id == entry.pane })
        return Button {
            openPaneById(entry.pane)
        } label: {
            HStack(spacing: 10) {
                statusDot(entry.pane)
                Text(entry.displayTitle == entry.pane
                     ? (pane.map { paneTitle($0) } ?? entry.pane)
                     : entry.displayTitle)
                    .font(.system(size: 15, weight: .medium))
                    .lineLimit(1)
                Spacer(minLength: 8)
                if statuses[entry.pane]?.needsInput == true {
                    Text("待作答").font(.caption2.weight(.medium))
                        .foregroundStyle(.orange)
                }
                if entry.pinned == true {
                    Image(systemName: "pin.fill")
                        .font(.system(size: 9)).foregroundStyle(.tertiary)
                }
                Text(recentMeta(entry, pane: pane))
                    .font(.caption2).foregroundStyle(.tertiary)
                    .lineLimit(1)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .listRowInsets(EdgeInsets(top: density.rowVerticalPadding, leading: 16, bottom: density.rowVerticalPadding, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .listRowBackground(
            isCurrent(entry.pane)
                ? Color.accentColor.opacity(0.12)
                : Color.twSecondaryGroupedBackground)
        .contextMenu {
            Button {
                togglePin(entry)
            } label: {
                Label(entry.pinned == true ? "取消置顶" : "置顶",
                      systemImage: entry.pinned == true ? "pin.slash" : "pin")
            }
            if entry.pinned == true {
                Button {
                    recentRenameText = entry.label ?? ""
                    recentRename = entry
                } label: {
                    Label("改名", systemImage: "pencil")
                }
            }
            if let pane {
                Button { previewPane = pane } label: {
                    Label("预览", systemImage: "eye")
                }
                Button { toggleFavorite(pane) } label: {
                    Label(favoriteIds.contains(pane.id) ? "取消收藏" : "收藏",
                          systemImage: "star")
                }
            }
            Button(role: .destructive) {
                deleteRecent(entry)
            } label: {
                Label("移出最近", systemImage: "trash")
            }
        }
    }

    /// Web recents relativeTime: 刚刚 / N 分钟 / N 小时 / N 天.
    /// Nil (no label) for a missing stamp or a visit in the
    /// future / this very second, matching web's empty string.
    private static func relativeTime(_ visitedAt: Double?) -> String? {
        guard let visitedAt, visitedAt > 0 else { return nil }
        let seconds = max(0, Int((Date().timeIntervalSince1970 - visitedAt).rounded()))
        if seconds == 0 { return nil }
        if seconds < 60 { return "刚刚" }
        if seconds < 3600 { return "\(seconds / 60) 分钟" }
        if seconds < 86400 { return "\(seconds / 3600) 小时" }
        return "\(seconds / 86400) 天"
    }

    /// Trailing meta for a recent row: "#126 · 32 分钟".
    /// Pinned rows carry no timestamp (web), just the number.
    private func recentMeta(_ entry: HomeRecent, pane: Pane?) -> String {
        var parts: [String] = []
        if let n = entry.number ?? pane?.number { parts.append("#\(n)") }
        if entry.pinned != true,
           let when = Self.relativeTime(entry.visitedAt) {
            parts.append(when)
        }
        return parts.joined(separator: " · ")
    }

    @ViewBuilder
    private func statusDot(_ paneId: String) -> some View {
        let st = statuses[paneId]
        Circle()
            .fill(st?.activity == .needsAnswer ? Color.orange
                  : (st?.activity == .busy ? Color.blue
                     : (st?.activity == .idle ? Color.green.opacity(0.7)
                        : Color.gray.opacity(0.5))))
            .frame(width: 7, height: 7)
    }

    private func togglePin(_ entry: HomeRecent) {
        Task {
            do {
                try await client.pinRecent(pane: entry.pane,
                                           label: entry.label ?? "",
                                           pinned: entry.pinned != true)
                recents = (try? await client.recentList()) ?? recents
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func deleteRecent(_ entry: HomeRecent) {
        recents.removeAll { $0.pane == entry.pane }
        Task { try? await client.deleteRecent(paneId: entry.pane) }
    }

    private func clearRecents() {
        // Web 清空 drops plain recents only; pinned rows stay.
        let entries = recents.filter { $0.pinned != true }
        recents = recents.filter { $0.pinned == true }
        Task {
            for entry in entries {
                try? await client.deleteRecent(paneId: entry.pane)
            }
        }
    }

    @ViewBuilder
    private var favoritesSection: some View {
        let favs = filteredPanes.filter { favoriteIds.contains($0.id) }
        if !favs.isEmpty {
            Section {
                if isExpanded("favorites", default: true) {
                    let shown = cappedCount(key: "favorites", total: favs.count)
                    ForEach(Array(favs.prefix(shown))) { pane in paneLink(pane) }
                    moreRowsButton(key: "favorites", total: favs.count,
                                   shown: shown)
                }
            } header: {
                collapseHeader(key: "favorites", title: "收藏", count: favs.count,
                               panes: favs, defaultExpanded: true)
            }
        }
    }

    /// Bot chats always get their own top-level section, in both
    /// grouping modes and regardless of host expand state — they
    /// used to hide inside a collapsed host section (or vanish
    /// into 未分组 in project mode).
    private var botSectionGroups: [(host: Host, group: BotGroup)] {
    var groups: [(host: Host, group: BotGroup)] = hosts.flatMap { host in
        botGroups(host: host, panes: filteredPanes(in: host)).map { (host: host, group: $0) }
    }
    // Catalog bots with no chats yet still list (web panel
    // renders from the catalog, not from panes).
    if search.isEmpty {
        let known = Set(groups.map { $0.host.id + "/" + $0.group.botId })
        for host in hosts {
            for (key, info) in botCatalog where key.hasPrefix(host.id + "/")
                && !known.contains(key) {
                groups.append((host: host, group: BotGroup(
                    botId: info.id, label: info.displayName,
                    agent: info.agent, avatar: info.avatar,
                    panes: [], needsCount: 0, busyCount: 0)))
            }
        }
    }
        return groups
    }

    @ViewBuilder
    private var botSection: some View {
        let groups: [(host: Host, group: BotGroup)] = botSectionGroups
        if groups.isEmpty && groupMode == .bot {
            Section {
                Text(search.isEmpty ? "暂无 Bot 会话" : "没有匹配的 Bot 会话")
                    .foregroundStyle(.secondary)
            }
        }
        if !groups.isEmpty {
            Section {
                if isExpanded("bots", default: true) {
                    // Bot chats inside each group already page
                    // 8/+24; this caps the group rows themselves.
                    let shown = cappedCount(key: "bots", total: groups.count)
                    ForEach(Array(groups.prefix(shown).enumerated()),
                            id: \.offset) { _, entry in
                        botRow(host: entry.host, group: entry.group)
                    }
                    moreRowsButton(key: "bots", total: groups.count,
                                   shown: shown)
                }
            } header: {
                HStack {
                    collapseHeader(key: "bots", title: "Bot",
                               count: groups.reduce(0) { $0 + $1.group.panes.count },
                               panes: groups.flatMap { $0.group.panes },
                               defaultExpanded: true)
                    if isEmbedded {
                        Button("管理") { showBotsManage = true }
                            .font(.caption).buttonStyle(.plain)
                    } else {
                        NavigationLink {
                            BotsView(api: client, hosts: hosts,
                                     onOpenPane: openPaneById)
                        } label: {
                            Text("管理").font(.caption)
                        }
                    }
                }
            }
        }
    }

    // MARK: - chatroom segment

    /// Rooms matching the sidebar search (name / topic /
    /// project, multi-term AND like the pane tree).
    private var filteredRooms: [Room] {
        let terms = PaneContentSearch.terms(from: search)
        guard !terms.isEmpty else { return rooms }
        return rooms.filter { room in
            let haystack = [room.displayName, room.topic ?? "",
                            room.projectName ?? ""]
                .joined(separator: " ").lowercased()
            return terms.allSatisfy { haystack.contains($0) }
        }
    }

    @ViewBuilder
    private var roomSection: some View {
        let list = client.config.usesToken ? [] : filteredRooms
        Section {
            if client.config.usesToken {
                Text("聊天室需要宿主权限。请在服务器设置中改用密码登录。")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else if list.isEmpty {
                Text(search.isEmpty
                     ? "暂无聊天室，点右上角新建"
                     : "没有匹配的聊天室")
                    .foregroundStyle(.secondary)
            } else if isExpanded("rooms", default: true) {
                let shown = cappedCount(key: "rooms",
                                        total: list.count)
                ForEach(Array(list.prefix(shown))) { room in
                    roomRow(room)
                }
                moreRowsButton(key: "rooms", total: list.count,
                               shown: shown)
            }
        } header: {
            HStack {
                collapseHeader(key: "rooms", title: "聊天室",
                               count: list.count, panes: [],
                               defaultExpanded: true)
                Button {
                    newRoomName = ""
                    newRoomTopic = ""
                    showNewRoom = true
                } label: {
                    Label("新建", systemImage: "plus")
                        .font(.caption)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("新建聊天室")
                .disabled(client.config.usesToken)
            }
        }
    }

    /// One room row: tap opens the group surface on the
    /// canvas; the chevron expands detail (topic / project /
    /// roster / last activity) under expand key room:<id>,
    /// bot-row style.
    @ViewBuilder
    private func roomRow(_ room: Room) -> some View {
        let key = "room:\(room.id)"
        let isCurrentRoom = isEmbedded
            && room.id == embeddedCurrentRoom?.id
        HStack(spacing: 10) {
            RoomAvatar(name: room.displayName, seed: room.id,
                       size: 36)
            VStack(alignment: .leading, spacing: 1) {
                Text(room.displayName)
                    .font(.system(size: 15, weight: .medium))
                    .lineLimit(1)
                Text(roomMeta(room))
                    .font(.caption).foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            Spacer()
            if let label = RoomLogic.relativeLabel(
                room.lastMessageAt,
                now: Date().timeIntervalSince1970) {
                Text(label).font(.caption2)
                    .foregroundStyle(.tertiary)
            }
            Button {
                toggle(key, default: false)
            } label: {
                Image(systemName: isExpanded(key, default: false)
                      ? "chevron.down" : "chevron.right")
                    .font(.caption2).foregroundStyle(.tertiary)
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(isExpanded(key, default: false)
                                ? "折叠 \(room.displayName) 详情"
                                : "展开 \(room.displayName) 详情")
        }
        .contentShape(Rectangle())
        .onTapGesture { openRoom(room) }
        .accessibilityAddTraits(.isButton)
        .accessibilityLabel("打开聊天室 \(room.displayName)")
        .listRowInsets(EdgeInsets(top: 7, leading: 16,
                                  bottom: 7, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .listRowBackground(isCurrentRoom
                           ? Color.accentColor.opacity(0.12)
                           : Color.clear)
        .id("room-row-" + room.id)
        if isExpanded(key, default: false) {
            roomDetailRow(room)
        }
    }

    private func roomMeta(_ room: Room) -> String {
        var parts: [String] = []
        if let count = room.memberCount {
            parts.append("\(count) 位成员")
        }
        if let topic = room.topic, !topic.isEmpty {
            parts.append(topic)
        }
        if room.agentPaused { parts.append("已暂停") }
        else if !room.mentionOnly { parts.append("每条唤醒全体") }
        return parts.isEmpty ? "聊天室"
            : parts.joined(separator: " · ")
    }

    @ViewBuilder
    private func roomDetailRow(_ room: Room) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            if let topic = room.topic, !topic.isEmpty {
                Label(topic, systemImage: "text.quote")
            }
            if let project = room.projectName, !project.isEmpty {
                Label("项目 \(project)", systemImage: "folder")
            }
            Label("\(room.memberCount ?? 0) 位成员 · "
                  + "消息至 #\(room.lastSeq ?? 0)",
                  systemImage: "person.2")
            Button {
                openRoom(room)
            } label: {
                Label("进入聊天室",
                      systemImage: "bubble.left.and.bubble.right")
                    .font(.caption.weight(.medium))
            }
            .buttonStyle(.plain)
            .foregroundStyle(Color.accentColor)
        }
        .font(.caption).foregroundStyle(.secondary)
        .listRowInsets(EdgeInsets(top: 5, leading: 62,
                                  bottom: 5, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
    }

    /// Open a chatroom: embedded (sidebar canvas) swaps in
    /// place via the shell; the standalone list page pushes.
    /// Every entry — row tap, detail button, new room —
    /// goes through here so no path can resurrect a popup.
    private func openRoom(_ room: Room) {
        if let onSelectRoomEmbedded {
            onSelectRoomEmbedded(room)
        } else {
            openedRoom = room
        }
    }

    private var newRoomSheet: some View {
        NavigationStack {
            Form {
                Section("聊天室") {
                    TextField("名称", text: $newRoomName)
                        .autocorrectionDisabled()
                    TextField("主题（可选）", text: $newRoomTopic)
                        .autocorrectionDisabled()
                }
                Section {
                    Text("创建后在房间内添加成员：手动选窗格 / Bot Chat，或新建 harness 直接加入。默认仅 @ 唤醒，无 @ 为静默记录。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .navigationTitle("新建聊天室")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { showNewRoom = false }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(creatingRoom ? "创建中…" : "创建") {
                        createRoom()
                    }
                    .disabled(creatingRoom
                              || newRoomName.trimmingCharacters(
                                  in: .whitespaces).isEmpty)
                }
            }
        }
    }

    private func createRoom() {
        let name = newRoomName.trimmingCharacters(
            in: .whitespaces)
        guard !name.isEmpty, !creatingRoom else { return }
        creatingRoom = true
        Task {
            defer { creatingRoom = false }
            do {
                let detail = try await client.createRoom(
                    name: name,
                    topic: newRoomTopic.trimmingCharacters(
                        in: .whitespaces))
                showNewRoom = false
                error = nil
                await loadRooms()
                if let room = detail.room {
                    if !rooms.contains(where: { $0.id == room.id }) {
                        rooms.insert(room, at: 0)
                    }
                    openRoom(room)
                }
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    @ViewBuilder
    private var hostSections: some View {
        let shownHosts = cappedCount(key: "hosts", total: hosts.count)
        ForEach(Array(hosts.prefix(shownHosts))) { host in
            let panes = filteredPanes(in: host)
            let dsh = filteredDSHSessions(host)
            let muse = filteredMuseSessions(host)
            let workBuddy = filteredWorkBuddySessions(host)
            let hasDSH = !dsh.isEmpty
                || (!isSearching && !(host.dshWorkspaces ?? []).isEmpty)
            // A WorkBuddy account host lists even with zero
            // tasks (outside search) so its group + new-task
            // entry exist right after login.
            let hasWorkBuddy = !workBuddy.isEmpty
                || (!isSearching && host.isWorkBuddyAccountHost)
            if !isSearching || !panes.isEmpty || hasDSH
                || !muse.isEmpty || hasWorkBuddy {
                Section {
                    if isExpanded("host:\(host.id)", default: false) {
                        // Muse sessions sit flat under their own
                        // host row; dsh chats render before the
                        // tmux sessions inside the host (web).
                        museGroups(host: host, sessions: muse)
                        if hasWorkBuddy {
                            workBuddyGroup(host: host,
                                           sessions: workBuddy)
                        }
                        if hasDSH {
                            dshGroup(host: host, sessions: dsh)
                        }
                        let groups = sessionGroups(panes)
                        let shown = cappedCount(key: "host:\(host.id)",
                                                total: groups.count)
                        ForEach(Array(groups.prefix(shown)), id: \.name) { group in
                            sessionRow(host: host, group: group)
                        }
                        moreRowsButton(key: "host:\(host.id)",
                                       total: groups.count, shown: shown)
                    }
                } header: {
                    HStack(spacing: 6) {
                        Group {
                            if host.isMuseChatHost
                                || host.icon == "muse" {
                                MuseLogoIcon(size: 16).equatable()
                            } else if host.id == "dsh-gateway"
                                        || host.icon == "dsh" {
                                DSHLogoIcon(size: 16).equatable()
                            } else if host.isWorkBuddyAccountHost {
                                Image(systemName: "briefcase")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            } else {
                                Image(systemName: host.kind == "fed"
                                      ? "point.3.connected.trianglepath.dotted"
                                      : host.kind == "chat"
                                      ? "bubble.left.and.bubble.right"
                                      : "server.rack")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .frame(width: 22, height: 22)
                        .background(Color.twTertiaryFill,
                                    in: RoundedRectangle(cornerRadius: 7))
                        Circle()
                            .fill(host.isOnline ? Color.green.opacity(0.8)
                                  : Color.red.opacity(0.8))
                            .frame(width: 6, height: 6)
                            .accessibilityLabel(host.isOnline
                                                ? "连接可达" : "连接不可达")
                        collapseHeader(key: "host:\(host.id)", title: host.displayName,
                                       count: (host.panes ?? []).count
                                           + ((host.kind == "chat"
                                               || host.isMuseChatHost)
                                              ? (host.chatSessions ?? []).count
                                              : 0),
                                       countText: host.listingState == "unavailable"
                                           ? "待获取" : nil,
                                       panes: panes,
                                       defaultExpanded: false)
                        if let badge = host.statusBadge {
                            Text(badge).font(.caption)
                                .foregroundStyle(host.isOnline
                                                 ? Color.secondary : Color.orange)
                        }
                        Spacer()
                        Button {
                            if host.isMuseChatHost {
                                museNewChat(host: host)
                            } else if host.isWorkBuddyAccountHost {
                                workBuddyNewChat(host: host)
                            } else {
                                // Server-row +: new session on
                                // this host, defaulting to its
                                // $HOME/workspace (server expands
                                // $HOME on that host; editable).
                                newSessionSeed = NewSessionSeed(
                                    hostId: host.id,
                                    path: "$HOME/workspace")
                            }
                        } label: {
                            Group {
                                if creatingMuseChatHostIds.contains(host.id)
                                    || creatingWorkBuddyChatHostIds
                                        .contains(host.id) {
                                    ProgressView().controlSize(.small)
                                } else {
                                    Image(systemName: "plus").font(.caption)
                                }
                            }
                            .frame(width: 28, height: 28)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .disabled(creatingMuseChatHostIds.contains(host.id)
                                  || creatingWorkBuddyChatHostIds
                                      .contains(host.id))
                        .accessibilityLabel(
                            host.isMuseChatHost
                                || host.isWorkBuddyAccountHost
                                ? "在 \(host.displayName) 新建对话"
                                : "在 \(host.displayName) 新建会话")
                        if host.isMuseAccountHost,
                           let accountId = host.museAccountId {
                            Button {
                                Task {
                                    editingMuseAccount =
                                        try? await client.museAccounts()
                                        .first { $0.id == accountId }
                                }
                            } label: {
                                Image(systemName: "pencil")
                                    .font(.caption)
                                    .frame(width: 28, height: 28)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel(
                                "编辑账号 \(host.displayName)")
                        }
                        Button {
                            Task { await refreshHost(host) }
                        } label: {
                            Group {
                                if refreshingHostIds.contains(host.id) {
                                    ProgressView().controlSize(.small)
                                } else {
                                    Image(systemName: "arrow.clockwise")
                                        .font(.caption)
                                }
                            }
                            .frame(width: 28, height: 28)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .disabled(refreshingHostIds.contains(host.id))
                        .accessibilityLabel(host.isMuseAccountHost
                            ? "刷新 \(host.displayName) 的 Side Chat 列表"
                            : "刷新 \(host.displayName)")
                    }
                }
            }
        }
        moreRowsButton(key: "hosts", total: hosts.count, shown: shownHosts)
    }

    @ViewBuilder
    private func sessionRow(host: Host, group: SessionGroup) -> some View {
        let key = "session:\(host.id)/\(group.name)"
        // Session-row + (Web data-new-pane): new conversation
        // inside this session, path prefilled with the session's
        // current path (active pane first) and editable. Bot
        // sessions keep their own Bot-section + (the server
        // rejects plain windows in a bot session).
        let anchor = group.panes.first(where: {
            $0.active == true && !$0.isBot
        }) ?? group.panes.first(where: { !$0.isBot })
        HStack(spacing: 6) {
            Button {
                toggle(key, default: false)
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: isExpanded(key, default: false)
                          ? "chevron.down" : "chevron.right")
                        .font(.caption2).foregroundStyle(.secondary)
                        .frame(width: 12)
                    Text(group.name)
                        .font(.system(size: 15, weight: .medium)).lineLimit(1)
                    Spacer()
                    Text("\(windowGroups(group.panes).count)")
                        .font(.caption2.monospaced()).foregroundStyle(.tertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if let anchor {
                Button {
                    newSessionSeed = NewSessionSeed(
                        hostId: host.id, path: anchor.path ?? "",
                        anchorPane: anchor, anchorSession: group.name)
                } label: {
                    Image(systemName: "plus").font(.caption)
                        .foregroundStyle(.secondary)
                        .frame(width: 28, height: 28)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("在 \(group.name) 新建对话")
            }
        }
        .listRowInsets(EdgeInsets(top: 6, leading: 16, bottom: 6, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .contextMenu {
            Button {
                sessionRenameText = group.name
                sessionRename = (host: host.id, session: group.name)
            } label: {
                Label("改会话名", systemImage: "pencil")
            }
            Button {
                newPaneAgent = ""
                newPaneAnchor = group.panes.first
            } label: {
                Label("在此会话新建窗格", systemImage: "plus.rectangle")
            }
        }
        if isExpanded(key, default: false) {
            let windows = windowGroups(group.panes)
            let shown = cappedCount(key: key, total: windows.count)
            ForEach(Array(windows.prefix(shown)), id: \.key) { win in
                if win.panes.count == 1, let pane = win.panes.first {
                    paneLink(pane).padding(.leading, 10)
                } else {
                    windowRow(host: host, session: group.name, win: win)
                }
            }
            moreRowsButton(key: key, total: windows.count, shown: shown,
                           leading: 22)
        }
    }

    @ViewBuilder
    private func windowRow(host: Host, session: String, win: WindowGroup) -> some View {
        let key = "window:\(host.id)/\(session)/\(win.key):\(win.name)"
        Button {
            toggle(key, default: false)
        } label: {
            HStack(spacing: 6) {
                Image(systemName: isExpanded(key, default: false)
                      ? "chevron.down" : "chevron.right")
                    .font(.caption2).foregroundStyle(.secondary)
                    .frame(width: 12)
                Text(win.label).font(.footnote).foregroundStyle(.secondary)
                    .lineLimit(1)
                Spacer()
                Text("\(win.panes.count)")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .buttonStyle(.plain)
        .listRowInsets(EdgeInsets(top: 5, leading: 32, bottom: 5, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .contextMenu {
            Button {
                windowRenameText = win.name
                windowRenamePane = win.panes.first
            } label: {
                Label("改窗口名", systemImage: "pencil")
            }
        }
        if isExpanded(key, default: false) {
            let shown = cappedCount(key: key, total: win.panes.count)
            ForEach(Array(win.panes.prefix(shown))) { pane in
                paneLink(pane).padding(.leading, 16)
            }
            moreRowsButton(key: key, total: win.panes.count, shown: shown,
                           leading: 32)
        }
    }

    // MARK: - bot groups

    struct BotGroup {
        var botId: String
        /// Friendly name from the bot catalog (web: bots[].name);
        /// falls back to provider, never the raw bot-xxx session.
        var label: String
        var agent: String?
        /// Preset avatar id from the bot catalog; nil/empty
        /// renders the label initial.
        var avatar: String? = nil
        var panes: [Pane]
        var needsCount: Int
        var busyCount: Int

        /// Web activity-count label: N 待答 / N 运行 / N Chat.
        var activityLabel: String {
            if needsCount > 0 { return "\(needsCount) 待答" }
            if busyCount > 0 { return "\(busyCount) 运行" }
            return "\(panes.count) Chat"
        }
    }

    /// bot_chat is "<botId>/<chatDir>"; group chats per bot, needs-
    /// input first, topic titles lazy-loaded per chat row. Display
    /// name/agent come from the catalog, matching web sidebar-bots
    /// (avatar initial + name, subtitle "host · agent").
    private func botGroups(host: Host, panes: [Pane]) -> [BotGroup] {
        var order: [String] = []
        var byId: [String: [Pane]] = [:]
        for pane in panes where pane.isBot {
            let botId = (pane.botChat ?? "").split(separator: "/").first.map(String.init) ?? ""
            if byId[botId] == nil { order.append(botId) }
            byId[botId, default: []].append(pane)
        }
        return order.map { botId in
            let rows = sortedNeedsFirst(byId[botId] ?? [])
            let info = botCatalog[host.id + "/" + botId]
            let fallback = rows.first?.provider
            return BotGroup(
                botId: botId,
                label: info?.displayName ?? fallback ?? "Bot",
                agent: info?.agent ?? fallback,
                avatar: info?.avatar,
                panes: rows,
                needsCount: rows.filter { statuses[$0.id]?.needsInput == true }.count,
                busyCount: rows.filter { statuses[$0.id]?.isBusy == true }.count)
        }
    }

    /// Web bot avatar: preset emoji when set, else the first
    /// character, on a hue derived from host/botId (same
    /// hash as sidebar-bots.js).
    private func botAvatar(host: Host, group: BotGroup) -> some View {
        let seed = host.id + "/" + group.botId
        let hue = seed.unicodeScalars.reduce(0) { ($0 * 31 + Int($1.value)) % 360 }
        let isPreset = RoomLogic.avatarPresets.contains {
            $0.id == group.avatar
        }
        return Text(RoomLogic.avatarIcon(group.avatar,
                                         fallbackName: group.label))
            .font(isPreset ? .system(size: 20)
                           : .subheadline.weight(.medium))
            .foregroundStyle(.white)
            .frame(width: 36, height: 36)
            .background(Color(hue: Double(hue) / 360, saturation: 0.26,
                              brightness: 0.78),
                        in: Circle())
    }

    @ViewBuilder
    private func botRow(host: Host, group: BotGroup) -> some View {
        let key = "bot:\(host.id)/\(group.botId)"
        HStack(spacing: 8) {
            Button {
                toggle(key, default: true)
            } label: {
                HStack(spacing: 10) {
                    botAvatar(host: host, group: group)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(group.label)
                            .font(.system(size: 15, weight: .medium)).lineLimit(1)
                        Text([host.displayName, group.agent]
                            .compactMap { $0 }.joined(separator: " · "))
                            .font(.caption).foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                    Image(systemName: isExpanded(key, default: true)
                          ? "chevron.down" : "chevron.right")
                        .font(.caption2).foregroundStyle(.tertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            Spacer()
            Button {
                botActivity = BotActivityTarget(host: host, group: group)
            } label: {
                Text(group.activityLabel)
                    .font(.caption2.weight(.medium))
                    .foregroundStyle(group.needsCount > 0 ? Color.white
                                     : (group.busyCount > 0 ? Color.blue
                                        : Color.secondary))
                    .padding(.horizontal, 5).padding(.vertical, 2)
                    .background(group.needsCount > 0 ? Color.orange
                                : Color.twTertiaryFill,
                                in: Capsule())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("\(group.label) · 查看会话状态")
            Button {
                newBotChat(host: host, group: group)
            } label: {
                Image(systemName: "plus")
                    .font(.caption.weight(.medium))
                    .foregroundStyle(.secondary)
                    .frame(width: 28, height: 28)
                    .background(Color.twTertiaryFill,
                                in: RoundedRectangle(cornerRadius: 8))
            }
            .buttonStyle(.plain)
            .disabled(creatingBotChats.contains(host.id + "/" + group.botId))
            .accessibilityLabel("为 \(group.label) 新建 Chat")
        }
        .listRowInsets(EdgeInsets(top: 7, leading: 16, bottom: 7, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        if isExpanded(key, default: true) {
            // Web: 8 chats initially, +24 per "再显示" tap.
            let limit = botLimits[key] ?? 8
            let visible = Array(group.panes.prefix(limit))
            ForEach(visible) { pane in
                botChatLink(pane)
            }
            if group.panes.count > 8 {
                Button(limit < group.panes.count
                       ? "再显示 \(min(24, group.panes.count - limit)) 个 Chat"
                       : "收起其他 Chat") {
                    botLimits[key] = limit < group.panes.count
                        ? limit + 24 : 8
                }
                .font(.caption)
                .foregroundStyle(.secondary)
                .listRowInsets(EdgeInsets(top: 5, leading: 62,
                                          bottom: 5, trailing: 16))
            }
        }
    }

    private func botChatLabel(_ pane: Pane) -> some View {
        HStack(spacing: 10) {
            statusDot(pane.id)
            Text(botChatTitle(pane))
                .font(.system(size: 15)).lineLimit(1)
            Spacer()
            if statuses[pane.id]?.needsInput == true {
                Text("等你").font(.caption2.weight(.medium))
                    .foregroundStyle(.orange)
            }
            if isUnread(pane.id) {
                Circle().fill(.blue).frame(width: 6, height: 6)
            }
        }
        .contentShape(Rectangle())
    }

    @ViewBuilder
    private func botChatLink(_ pane: Pane) -> some View {
        Group {
            if isEmbedded {
                botChatLabel(pane)
                    .onTapGesture { openPane(pane) }
                    .accessibilityAddTraits(.isButton)
            } else {
                NavigationLink(value: pane) { botChatLabel(pane) }
            }
        }
        .listRowInsets(EdgeInsets(top: 6, leading: 62, bottom: 6, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .listRowBackground(paneRowBackground(pane))
        .contextMenu { paneMenu(pane) }
        .task { await loadBotTopic(pane) }
    }

    /// Web topic naming: custom_name, else fetched topic when the
    /// window name is a generic agent word, else window_name/title.
    private func botChatTitle(_ pane: Pane) -> String {
        if let custom = pane.customName, !custom.isEmpty { return custom }
        let generic = ["", "chat", "hermes", "kimi", "claude", "codex",
                       pane.provider?.lowercased() ?? ""]
        if generic.contains((pane.windowName ?? "").lowercased()),
           let topic = botTopics[pane.id], !topic.isEmpty {
            return topic
        }
        return pane.windowName ?? pane.title ?? pane.id
    }

    private func loadBotTopic(_ pane: Pane) async {
        guard botTopics[pane.id] == nil,
              let topic = try? await client.botTopic(paneId: pane.id),
              !topic.isEmpty else { return }
        botTopics[pane.id] = topic
    }

    private func newBotChat(host: Host, group: BotGroup) {
        let key = host.id + "/" + group.botId
        guard !creatingBotChats.contains(key) else { return }
        // First attempt mints the chat_id; a retry of the same
        // bot reuses it (server dedupes), tapping a different
        // bot drops the pending id and mints a fresh one.
        if pendingBotChat?.key != key {
            pendingBotChat = PendingBotChat(key: key,
                                            chatId: APIClient.newChatId())
            if botChatFailure?.key != key { botChatFailure = nil }
        }
        guard let chatId = pendingBotChat?.chatId else { return }
        creatingBotChats.insert(key)
        Task {
            defer { creatingBotChats.remove(key) }
            do {
                let result = try await client.createBotChat(
                    host: host.id, botId: group.botId,
                    agent: group.agent ?? group.panes.first?.provider ?? "",
                    name: "chat", chatId: chatId)
                guard let paneId = result.paneId else {
                    // Web treats a pane-less response as a failed
                    // attempt and keeps the chat_id for the retry.
                    if pendingBotChat?.key == key {
                        botChatFailure = BotChatFailure(
                            key: key, host: host, group: group,
                            message: "尚未收到窗格信息，请重试")
                    }
                    return
                }
                if pendingBotChat?.key == key { pendingBotChat = nil }
                if botChatFailure?.key == key { botChatFailure = nil }
                await load(refresh: true)
                openPaneById(paneId)
            } catch {
                if pendingBotChat?.key == key {
                    botChatFailure = BotChatFailure(
                        key: key, host: host, group: group,
                        message: error.localizedDescription)
                }
            }
        }
    }

    /// One dsh workspace group in the sidebar tree (web
    /// TmuxSidebar.dshGroups): harness workspaces first in
    /// server order and listed while empty, then chats whose
    /// workspace is unmanaged grouped by workspace_id / label.
    struct DSHWorkspaceGroup: Identifiable {
        var key: String
        var label: String
        var id: String
        var path: String?
        var managed: Bool
        var chats: [DSHSession]
    }

    private func dshGroups(host: Host, sessions: [DSHSession]) -> [DSHWorkspaceGroup] {
        let root = "dsh-groups:\(host.id)"
        var order: [String] = []
        var byId: [String: DSHWorkspaceGroup] = [:]
        var labels: [String: Int] = [:]
        for ws in host.dshWorkspaces ?? [] {
            let label = ws.title ?? ws.path ?? ws.id
            if byId[ws.id] == nil { order.append(ws.id) }
            byId[ws.id] = DSHWorkspaceGroup(
                key: root + "/" + ws.id, label: label, id: ws.id,
                path: ws.path, managed: true, chats: [])
            labels[label, default: 0] += 1
        }
        for chat in sessions {
            let label = chat.workspace ?? "未指定工作区"
            let id = chat.workspaceId ?? label
            if byId[id] == nil {
                order.append(id)
                byId[id] = DSHWorkspaceGroup(
                    key: root + "/" + id, label: label, id: id,
                    path: nil, managed: false, chats: [])
                labels[label, default: 0] += 1
            }
            byId[id]?.chats.append(chat)
        }
        return order.compactMap { byId[$0] }.map { group in
            var group = group
            if (labels[group.label] ?? 0) > 1 {
                group.label += " · " + String(group.id.prefix(6))
            }
            return group
        }
    }

    /// Search filter for harness chats (web filters them as
    /// panes); empty workspace groups only list outside search.
    private func filteredDSHSessions(_ host: Host) -> [DSHSession] {
        filteredChatSessions(host, provider: .dsh)
    }

    private func filteredMuseSessions(_ host: Host) -> [DSHSession] {
        filteredChatSessions(host, provider: .muse)
    }

    private func filteredWorkBuddySessions(_ host: Host)
        -> [DSHSession] {
        filteredChatSessions(host, provider: .workbuddy)
    }

    private func filteredChatSessions(_ host: Host,
                                      provider: ChatProvider)
        -> [DSHSession] {
        let sessions = (host.chatSessions ?? []).filter {
            $0.chatProvider == provider
        }
        let terms = PaneContentSearch.terms(from: search)
        if terms.isEmpty { return sessions }
        return sessions.filter { session in
            let hay = [session.displayTitle, session.baseTitle,
                       session.workspace ?? "",
                       session.provider ?? "",
                       session.museId ?? "", session.museName ?? "",
                       session.mode ?? "",
                       session.accountId ?? "",
                       session.accountName ?? "",
                       session.isAccountSession ? "账号原生" : "",
                       host.id, host.displayName,
                       session.number.map { "#\($0)" } ?? ""]
                .joined(separator: " ").lowercased()
            return PaneContentSearch.matches(hay, terms: terms)
        }
    }

    /// host -> DSH -> workspace -> chat (web dshTree's root
    /// "dsh" branch): the DSH node lives inside its owner
    /// host's section — no extra top-level section — but the
    /// node level itself is kept, collapsible on the same
    /// "dsh-groups:<host>" key expand/collapse-all already
    /// drives, leading with the DeepSeek whale and carrying
    /// the 添加工作区 action (web tools.root). Dropping this
    /// row flattened workspace groups into the host's tmux
    /// sessions with nothing marking them as dsh.
    @ViewBuilder
    private func dshGroup(host: Host, sessions: [DSHSession]) -> some View {
        let key = "dsh-groups:\(host.id)"
        let groups = dshGroups(host: host, sessions: sessions)
            .filter { !isSearching || !$0.chats.isEmpty }
        HStack(spacing: 6) {
            Button {
                toggle(key, default: true)
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: isExpanded(key, default: true)
                          ? "chevron.down" : "chevron.right")
                        .font(.caption2).foregroundStyle(.secondary)
                        .frame(width: 12)
                    DSHLogoIcon(size: 18).equatable()
                    Text("DSH")
                        .font(.system(size: 15, weight: .medium))
                        .lineLimit(1)
                    Spacer()
                    Text("\(sessions.count)")
                        .font(.caption2.monospaced())
                        .foregroundStyle(.tertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("DSH，\(sessions.count) 个对话")
            Button {
                addDSHWorkspace(host: host)
            } label: {
                Image(systemName: "plus").font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("添加 dsh 工作区")
        }
        .listRowInsets(EdgeInsets(top: 6, leading: 16,
                                  bottom: 6, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .contextMenu {
            Button {
                addDSHWorkspace(host: host)
            } label: {
                Label("添加 dsh 工作区…", systemImage: "folder.badge.plus")
            }
        }
        if isExpanded(key, default: true) {
            let shown = cappedCount(key: key, total: groups.count)
            ForEach(Array(groups.prefix(shown))) { group in
                dshWorkspaceRow(host: host, group: group)
            }
            moreRowsButton(key: key, total: groups.count, shown: shown,
                           leading: 32)
        }
    }

    private func addDSHWorkspace(host: Host) {
        // Web prefills the parent of a known workspace path.
        let near = (host.dshWorkspaces ?? [])
            .compactMap { $0.path }
            .first { $0.hasPrefix("/") } ?? ""
        if let slash = near.lastIndex(of: "/") {
            dshNewWorkspacePath = String(near[...slash])
        } else {
            dshNewWorkspacePath = "/"
        }
    }

    @ViewBuilder
    private func dshWorkspaceRow(host: Host,
                                 group: DSHWorkspaceGroup) -> some View {
        HStack(spacing: 6) {
            Button {
                toggle(group.key, default: true)
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: isExpanded(group.key, default: true)
                          ? "chevron.down" : "chevron.right")
                        .font(.caption2).foregroundStyle(.secondary)
                        .frame(width: 12)
                    Image(systemName: "folder")
                        .font(.caption).foregroundStyle(.secondary)
                    Text(group.label).font(.subheadline).lineLimit(1)
                    Spacer()
                    Text("\(group.chats.count)").font(.caption)
                        .foregroundStyle(.secondary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            // Rename/remove/new chat: long-press menu below.
        }
        // One level under the DSH node (host 16 -> DSH 16 ->
        // workspace 32 -> chat 48).
        .listRowInsets(EdgeInsets(top: 6, leading: 32,
                                  bottom: 6, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .contextMenu {
            Button {
                addDSHWorkspace(host: host)
            } label: {
                Label("添加 dsh 工作区…", systemImage: "folder.badge.plus")
            }
            if group.managed {
                Button {
                    dshNewChat(workspaceId: group.id)
                } label: {
                    Label("新建对话", systemImage: "plus")
                }
                Button {
                    dshRenameText = group.label
                    dshRenameWorkspace = DSHWorkspace(id: group.id,
                                                      title: group.label,
                                                      path: group.path)
                } label: {
                    Label("改工作区名", systemImage: "pencil")
                }
                Button(role: .destructive) {
                    dshRemoveWorkspace = group
                } label: {
                    Label("移除工作区", systemImage: "trash")
                }
            }
        }
        if isExpanded(group.key, default: true) {
            let shown = cappedCount(key: group.key, total: group.chats.count)
            ForEach(Array(group.chats.prefix(shown))) { session in
                dshChatRow(session)
            }
            moreRowsButton(key: group.key, total: group.chats.count,
                           shown: shown, leading: 48)
        }
    }

    /// Structured-chat sidebar row: the same ChatSidebarRow
    /// shape as PaneRow (status dot, title, #N · meta line),
    /// same insets and selection wash. Status judgement is
    /// shared: running = busy, Muse offline = offline, else
    /// idle. Rename/archive ride the long-press menu, gated
    /// on caps (dsh managed rows only; Muse always).
    private func chatRowLabel(_ session: DSHSession,
                              online: Bool?) -> some View {
        let kind: ChatActivityKind =
            online == false ? .offline
            : session.active == true ? .busy : .idle
        var parts: [String] = []
        if let n = session.number { parts.append("#\(n)") }
        if session.chatProvider == .muse {
            if session.isAccountSession {
                parts.append("账号原生")
                if let name = session.accountName, !name.isEmpty,
                   !session.displayTitle.contains(name) {
                    parts.append(name)
                }
            } else if let name = session.museName, !name.isEmpty,
                      !session.displayTitle.contains(name) {
                parts.append(name)
            }
            if online == false { parts.append("离线") }
        } else if session.chatProvider == .workbuddy {
            if online == false { parts.append("未登录") }
        } else if let ws = session.workspace, !ws.isEmpty {
            parts.append(ws)
        }
        if session.active == true { parts.append("运行中") }
        if let model = session.model?.text {
            parts.append(model)
        }
        return ChatSidebarRow(
            kind: kind,
            statusLabel: kind == .busy ? "运行中"
                : kind == .offline ? "离线" : "空闲",
            title: session.displayTitle,
            meta: parts.joined(separator: " · "),
            museLogo: session.chatProvider == .muse,
            dshLogo: session.chatProvider == .dsh)
    }

    @ViewBuilder
    private func chatRow(_ session: DSHSession,
                         online: Bool? = nil,
                         leadingInset: CGFloat = 16) -> some View {
        Group {
            if isEmbedded {
                Button { openChat(session) } label: {
                    chatRowLabel(session, online: online)
                }
                .buttonStyle(.plain)
            } else {
                NavigationLink {
                    DSHChatView(api: client, session: session)
                        .onAppear {
                            lastOpenedChatId = session.id
                        }
                } label: {
                    chatRowLabel(session, online: online)
                }
            }
        }
        .listRowInsets(EdgeInsets(top: 6, leading: leadingInset,
                                  bottom: 6, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .listRowBackground(
            session.id == (isEmbedded
                           ? embeddedCurrentChat?.id
                           : lastOpenedChatId)
                ? Color.accentColor.opacity(0.12)
                : Color.twSecondaryGroupedBackground)
        .id("chat-row-" + session.id)
        .contextMenu {
            // dsh unmanaged rows are read-only in the tree
            // even though the provider carries rename/archive;
            // Muse / WorkBuddy rows are always manageable.
            let manageable = session.chatProvider != .dsh
                || session.managed == true
            if manageable, session.chatCapabilities.rename {
                Button {
                    dshRenameText = session.baseTitle
                    dshRenameChat = session
                } label: {
                    Label("改对话名", systemImage: "pencil")
                }
            }
            if manageable, session.chatCapabilities.archive {
                Button(role: .destructive) {
                    dshArchiveChat = session
                } label: {
                    Label("归档对话", systemImage: "archivebox")
                }
            }
        }
    }

    @ViewBuilder
    private func dshChatRow(_ session: DSHSession) -> some View {
        // Under host -> DSH -> workspace: deepest indent.
        chatRow(session, leadingInset: 48)
    }

    /// Muse hierarchy: account hosts split 主聊 / Side Chat,
    /// daemon hosts group as 直连 · <账号>; server group_kind/
    /// group_label drives it, order preserved, collapsible.
    @ViewBuilder
    private func museGroups(host: Host,
                            sessions: [DSHSession]) -> some View {
        let groups = Dictionary(grouping: sessions) {
            $0.groupLabel ?? "Muse"
        }
        let order = ["主聊", "Side Chat", "直连模式"]
        let labels = groups.keys.sorted {
            (order.firstIndex(of: $0) ?? 99, $0)
                < (order.firstIndex(of: $1) ?? 99, $1)
        }
        ForEach(labels, id: \.self) { label in
            // Official list position first within the group,
            // exactly as the web client shows it; last-used
            // stamp breaks ties / orders rows without one.
            let rows = (groups[label] ?? []).enumerated().sorted {
                let ao = $0.element.remoteOrder
                let bo = $1.element.remoteOrder
                if let ao, let bo, ao != bo { return ao < bo }
                if (ao == nil) != (bo == nil) { return ao != nil }
                let a = $0.element.remoteUpdatedAt ?? 0
                let b = $1.element.remoteUpdatedAt ?? 0
                return a != b ? a > b : $0.offset < $1.offset
            }.map(\.element)
            let key = "muse-group:\(host.id):\(label)"
            HStack(spacing: 6) {
                Button { toggle(key, default: true) } label: {
                    HStack(spacing: 6) {
                        Image(systemName: isExpanded(key, default: true)
                              ? "chevron.down" : "chevron.right")
                            .font(.caption2).foregroundStyle(.secondary)
                            .frame(width: 12)
                        Text(label).font(.subheadline).lineLimit(1)
                        Spacer()
                        Text("\(rows.count)").font(.caption)
                            .foregroundStyle(.secondary)
                    }.contentShape(Rectangle())
                }.buttonStyle(.plain)
            }
            .listRowInsets(EdgeInsets(top: 6, leading: 32,
                                      bottom: 6, trailing: 16))
            if isExpanded(key, default: true) {
                ForEach(rows) { session in
                    museChatRow(host: host, session: session)
                }
            }
        }
    }

    private func museChatRow(host: Host,
                             session: DSHSession) -> some View {
        chatRow(session, online: host.isOnline)
    }

    /// WorkBuddy account group: the account host's task
    /// sessions flat under a group titled with the account
    /// name (host name) -- never the dsh workspace tree, whose
    /// hardcoded DSH node these tasks used to fall into. The
    /// group + starts a new task under this account.
    @ViewBuilder
    private func workBuddyGroup(host: Host,
                                sessions: [DSHSession]) -> some View {
        let key = "workbuddy-group:\(host.id)"
        HStack(spacing: 6) {
            Button { toggle(key, default: true) } label: {
                HStack(spacing: 6) {
                    Image(systemName: isExpanded(key, default: true)
                          ? "chevron.down" : "chevron.right")
                        .font(.caption2).foregroundStyle(.secondary)
                        .frame(width: 12)
                    Image(systemName: "briefcase")
                        .font(.caption).foregroundStyle(.secondary)
                    Text(host.displayName)
                        .font(.system(size: 15, weight: .medium))
                        .lineLimit(1)
                    Spacer()
                    Text("\(sessions.count)")
                        .font(.caption2.monospaced())
                        .foregroundStyle(.tertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(
                "\(host.displayName)，\(sessions.count) 个对话")
            Button {
                workBuddyNewChat(host: host)
            } label: {
                Group {
                    if creatingWorkBuddyChatHostIds.contains(host.id) {
                        ProgressView().controlSize(.small)
                    } else {
                        Image(systemName: "plus").font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                .frame(width: 28, height: 28)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(creatingWorkBuddyChatHostIds.contains(host.id))
            .accessibilityLabel("在 \(host.displayName) 新建对话")
        }
        .listRowInsets(EdgeInsets(top: 6, leading: 16,
                                  bottom: 6, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .contextMenu {
            Button {
                workBuddyNewChat(host: host)
            } label: {
                Label("新建对话", systemImage: "plus")
            }
        }
        if isExpanded(key, default: true) {
            if sessions.isEmpty {
                Text(host.isOnline
                     ? "暂无任务，点 + 新建对话"
                     : "未登录，在插件设置里登录后新建任务")
                    .font(.caption).foregroundStyle(.secondary)
                    .listRowInsets(EdgeInsets(
                        top: 6, leading: 32, bottom: 6, trailing: 16))
            }
            let shown = cappedCount(key: key, total: sessions.count)
            ForEach(Array(sessions.prefix(shown))) { session in
                chatRow(session, online: host.isOnline,
                        leadingInset: 32)
            }
            moreRowsButton(key: key, total: sessions.count,
                           shown: shown, leading: 32)
        }
    }

    /// WorkBuddy +: collect the first prompt first (the
    /// create call sends it); cancel creates nothing.
    private func workBuddyNewChat(host: Host) {
        guard !creatingWorkBuddyChatHostIds.contains(host.id)
        else { return }
        workBuddyNewChatPrompt = ""
        workBuddyNewChatHost = host
    }

    private func workBuddyCreateChat(host: Host, prompt: String) {
        guard !creatingWorkBuddyChatHostIds.contains(host.id)
        else { return }
        creatingWorkBuddyChatHostIds.insert(host.id)
        error = nil
        Task {
            defer { creatingWorkBuddyChatHostIds.remove(host.id) }
            do {
                let sid = try await client.workBuddyCreateTask(
                    accountId: host.workBuddyAccountId,
                    prompt: prompt)
                await load(refresh: true)
                if let sid, !sid.isEmpty {
                    var fresh = DSHSession(
                        id: "workbuddy:" + sid,
                        title: String(prompt.prefix(60)),
                        managed: true)
                    fresh.provider = "workbuddy"
                    fresh.accountId = host.workBuddyAccountId
                    fresh.accountName = host.name
                    openChat(fresh)
                } else {
                    self.error = "创建 WorkBuddy 任务失败：服务器未返回任务"
                }
            } catch {
                self.error =
                    "WorkBuddy 操作失败：\(error.localizedDescription)"
            }
        }
    }

    /// Muse group +: pick the mode first (plugin virtual is
    /// the default, listed first on a plugin group; an account
    /// group leads with its own account); cancel creates
    /// nothing. The account list is fetched before presenting
    /// when nothing is cached -- a confirmation dialog does
    /// not reliably grow buttons while it is on screen -- and
    /// refreshed in the background when a cached list lets the
    /// dialog open at once.
    private func museNewChat(host: Host) {
        guard !creatingMuseChatHostIds.contains(host.id) else { return }
        if host.isMuseAccountHost || !museAccounts.isEmpty {
            museNewChatHost = host
            if !host.isMuseAccountHost {
                Task { await loadMuseAccounts() }
            }
        } else if !museAccountsLoading {
            Task {
                await loadMuseAccounts()
                // Another group may have opened the dialog
                // while the account list was in flight.
                if museNewChatHost == nil { museNewChatHost = host }
            }
        }
    }

    /// GET /api/muse/accounts for the new-chat pick only.
    /// Equal results do not touch state, so a background
    /// refresh never re-renders the sidebar rows.
    private func loadMuseAccounts() async {
        guard !museAccountsLoading else { return }
        museAccountsLoading = true
        defer { museAccountsLoading = false }
        do {
            let fetched = try await client.museAccounts()
            if fetched != museAccounts { museAccounts = fetched }
            if museAccountsError != nil { museAccountsError = nil }
        } catch {
            let message = error.localizedDescription
            if museAccountsError != message {
                museAccountsError = message
            }
        }
    }

    /// Open a just-created Muse chat through the one shared
    /// muse chat path (openChat -> DSHChatView), whichever
    /// mode created it; attribution rides the session value.
    private func openFreshMuseChat(host: Host, sid: String,
                                   accountId: String? = nil,
                                   accountName: String? = nil) {
        var fresh = DSHSession(id: "muse:" + sid,
                               title: "新对话",
                               managed: true)
        fresh.provider = "muse"
        fresh.mode = accountId == nil ? "virtual" : "account"
        fresh.accountId = accountId
        fresh.accountName = accountName
        fresh.workspace = accountName ?? host.displayName
        fresh.museId = accountId == nil ? host.museId : nil
        fresh.museName = (accountId == nil && host.isMuseHost)
            ? host.name : nil
        openChat(fresh)
    }

    private func museCreateVirtualChat(host: Host) {
        guard !creatingMuseChatHostIds.contains(host.id) else { return }
        creatingMuseChatHostIds.insert(host.id)
        error = nil
        Task {
            defer { creatingMuseChatHostIds.remove(host.id) }
            do {
                let sid = try await client.museCreateSession(
                    museId: host.museId)
                await load(refresh: true)
                if let sid, !sid.isEmpty {
                    openFreshMuseChat(host: host, sid: sid)
                } else {
                    self.error = "创建虚拟会话失败：服务器未返回会话"
                }
            } catch {
                self.error = "Muse 操作失败：\(error.localizedDescription)"
            }
        }
    }

    /// Account native side chat: creation can take a while
    /// (the account backend spins the real conversation up),
    /// so the + stays disabled with a progress row until the
    /// chat opens or creation fails with its detail.
    private func museCreateAccountChat(host: Host,
                                       accountId: String?,
                                       accountName: String?) {
        guard let accountId, !accountId.isEmpty else {
            error = "创建账号原生 Side Chat 失败：缺少账号"
            return
        }
        guard !creatingMuseChatHostIds.contains(host.id) else { return }
        creatingMuseChatHostIds.insert(host.id)
        error = nil
        Task {
            defer { creatingMuseChatHostIds.remove(host.id) }
            do {
                let sid = try await client.museCreateAccountSession(
                    accountId: accountId)
                await load(refresh: true)
                if let sid, !sid.isEmpty {
                    openFreshMuseChat(host: host, sid: sid,
                                      accountId: accountId,
                                      accountName: accountName)
                } else {
                    self.error =
                        "创建账号原生 Side Chat 失败：服务器未返回会话"
                }
            } catch {
                self.error =
                    "创建账号原生 Side Chat 失败：\(error.localizedDescription)"
            }
        }
    }

    private func dshNewChat(workspaceId: String) {
        Task {
            do {
                let sid = try await client.dshCreateSession(
                    workspaceId: workspaceId)
                await load(refresh: true)
                // Web opens the fresh chat right away.
                if let sid, !sid.isEmpty {
                    openChat(DSHSession(id: "dsh:" + sid, title: "新对话",
                                        workspaceId: workspaceId,
                                        managed: true))
                }
            } catch {
                self.error = "dsh 操作失败：\(error.localizedDescription)"
            }
        }
    }

    private func dshArchive(_ session: DSHSession, stop: Bool) {
        Task {
            do {
                try await client.chatArchiveSession(
                    provider: session.chatProvider,
                    sid: session.sid, stop: stop)
                await load(refresh: true)
            } catch {
                // 423: still running — web asks before stopping
                // (dsh only; Muse archive has no stop contract).
                if session.chatProvider == .dsh,
                   case let APIError.http(code, _) = error, code == 423, !stop {
                    dshStopArchiveChat = session
                } else {
                    self.error = "\(session.chatProvider.displayName) 操作失败：\(error.localizedDescription)"
                }
            }
        }
    }

    /// Imported shares in the tree (web: 导入的分享 under the host
    /// tree, host view only, search-filtered by name + url, rows
    /// are plain links). Relay imports (scope r/w) open the
    /// in-app message page instead of the browser; removal and
    /// the import entry live here too (web keeps those on the
    /// hosts page). Shown even when empty so the paste-import
    /// entry is discoverable — web hides the empty section.
    @ViewBuilder
    private var importedSection: some View {
        let terms = PaneContentSearch.terms(from: search)
        let chats = importedChats.filter { chat in
            PaneContentSearch.matches(
                chat.displayName + " " + (chat.url ?? ""), terms: terms)
        }
        if !chats.isEmpty {
            Section {
                if isExpanded("imported-chats", default: false) {
                    if chats.isEmpty {
                        Text("暂无导入的分享，点 + 粘贴链接导入")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    let shown = cappedCount(key: "imported-chats",
                                            total: chats.count)
                    ForEach(Array(chats.prefix(shown))) { chat in
                        importedRow(chat)
                    }
                    moreRowsButton(key: "imported-chats",
                                   total: chats.count, shown: shown)
                }
            } header: {
                HStack(spacing: 6) {
                    collapseHeader(key: "imported-chats", title: "导入的分享",
                                   count: chats.count, panes: [],
                                   defaultExpanded: false)
                    Button {
                        showImportShare = true
                    } label: {
                        Image(systemName: "plus").font(.caption)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("导入分享")
                }
            }
        }
    }

    @ViewBuilder
    private func importedRow(_ chat: ImportedChat) -> some View {
        let label = HStack(spacing: 10) {
            Image(systemName: "link").font(.caption2)
                .foregroundStyle(.tertiary)
            Text(chat.displayName)
                .font(.system(size: 15, weight: .medium)).lineLimit(1)
            Spacer()
            Text(chat.isWritable ? "可发言"
                 : (chat.scope == "r" ? "只读" : "浏览器"))
                .font(.caption2)
                .padding(.horizontal, 6).padding(.vertical, 2)
                .background(chat.isWritable ? Color.green.opacity(0.18)
                            : Color.secondary.opacity(0.18),
                            in: Capsule())
                .foregroundStyle(chat.isWritable ? Color.green
                                 : Color.secondary)
        }
        Group {
            if chat.scope == "r" || chat.scope == "w" {
                if isEmbedded {
                    Button { presentedImport = chat } label: { label }
                        .buttonStyle(.plain)
                } else {
                    NavigationLink {
                        ImportedMessagesView(api: client, chat: chat)
                    } label: {
                        label
                    }
                }
            } else if let urlText = chat.url, let url = URL(string: urlText) {
                Link(destination: url) { label }
            } else {
                label
            }
        }
        .listRowInsets(EdgeInsets(top: 6, leading: 16,
                                  bottom: 6, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .contextMenu {
            if chat.scope == "r" || chat.scope == "w" {
                if isEmbedded {
                    Button { presentedImport = chat } label: {
                        Label("打开", systemImage: "bubble.left.and.bubble.right")
                    }
                } else {
                    NavigationLink {
                        ImportedMessagesView(api: client, chat: chat)
                    } label: {
                        Label("打开", systemImage: "bubble.left.and.bubble.right")
                    }
                }
            }
            if let urlText = chat.url, let url = URL(string: urlText) {
                Link(destination: url) {
                    Label("在浏览器打开", systemImage: "safari")
                }
            }
            Button {
                showImportShare = true
            } label: {
                Label("导入分享…", systemImage: "plus")
            }
            Button(role: .destructive) {
                removingImport = chat
            } label: {
                Label("移除", systemImage: "trash")
            }
        }
        .swipeActions(edge: .trailing) {
            Button(role: .destructive) {
                removingImport = chat
            } label: {
                Label("移除", systemImage: "trash")
            }
        }
    }

    @ViewBuilder
    private var projectSections: some View {
        let shownProjects = cappedCount(key: "projects",
                                        total: projects.names.count)
        ForEach(Array(projects.names.prefix(shownProjects)),
                id: \.self) { name in
            let panes = sortedNeedsFirst(
                filteredPanes.filter { !$0.isBot && projects.projects(of: $0.id).contains(name) })
            Section {
                if isExpanded("project:\(name)", default: true) {
                    if panes.isEmpty {
                        Text("空项目").font(.caption).foregroundStyle(.secondary)
                    }
                    let shown = cappedCount(key: "project:\(name)",
                                            total: panes.count)
                    ForEach(Array(panes.prefix(shown))) { pane in
                        paneLink(pane)
                    }
                    moreRowsButton(key: "project:\(name)",
                                   total: panes.count, shown: shown)
                }
            } header: {
                projectHeader(name: name, panes: panes)
            }
        }
        moreRowsButton(key: "projects", total: projects.names.count,
                       shown: shownProjects)
        let ungrouped = sortedNeedsFirst(
            filteredPanes.filter { !$0.isBot && projects.projects(of: $0.id).isEmpty })
        if !ungrouped.isEmpty {
            Section {
                if isExpanded("project:__none", default: true) {
                    let shown = cappedCount(key: "project:__none",
                                            total: ungrouped.count)
                    ForEach(Array(ungrouped.prefix(shown))) { pane in
                        paneLink(pane)
                    }
                    moreRowsButton(key: "project:__none",
                                   total: ungrouped.count, shown: shown)
                }
            } header: {
                collapseHeader(key: "project:__none", title: "未分组",
                               count: ungrouped.count, panes: ungrouped, defaultExpanded: true)
            }
        }
        Button {
            newProjectText = ""
            showNewProject = true
        } label: {
            Label("新建项目", systemImage: "plus")
                .font(.subheadline)
                .foregroundStyle(.secondary)
        }
        .buttonStyle(.plain)
        .listRowBackground(Color.clear)
        .listRowSeparator(.hidden)
    }

    private func projectHeader(name: String, panes: [Pane]) -> some View {
        let needs = panes.filter { statuses[$0.id]?.needsInput == true }
        let running = panes.filter { statuses[$0.id]?.isBusy == true }
        return HStack(spacing: 6) {
            collapseHeader(key: "project:\(name)", title: name,
                           count: panes.count, panes: panes, defaultExpanded: true)
            if !needs.isEmpty {
                Button("\(needs.count) 等你") {
                    if let first = needs.first { openPane(first) }
                }
                .font(.caption2.weight(.semibold))
                .foregroundStyle(.orange)
                .buttonStyle(.plain)
            }
            if !running.isEmpty {
                Button("\(running.count) 运行") {
                    if let first = running.first { openPane(first) }
                }
                .font(.caption2)
                .foregroundStyle(.blue)
                .buttonStyle(.plain)
            }
            Button {
                editingProject = ProjectEditorTarget(name: name)
            } label: {
                Image(systemName: "person.2").font(.caption2)
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("管理 \(name) 的成员")
        }
        .contextMenu {
            Button {
                editingProject = ProjectEditorTarget(name: name)
            } label: {
                Label("管理成员 / 改名 / 删除", systemImage: "person.2")
            }
        }
    }

    /// Selection / needs-input wash as an inset rounded rect
    /// (Muse-style), not a full-bleed row fill.
    private func paneRowBackground(_ pane: Pane) -> Color {
        if isCurrent(pane.id) {
            return Color.accentColor.opacity(0.12)
        }
        if statuses[pane.id]?.needsInput == true {
            return Color.orange.opacity(0.08)
        }
        return Color.twSecondaryGroupedBackground
    }

    private func paneLinkLabel(_ pane: Pane) -> some View {
        HStack(spacing: 6) {
            VStack(alignment: .leading, spacing: 2) {
                PaneRow(pane: pane, status: statuses[pane.id],
                        titleOverride: paneTitle(pane),
                        isFavorite: favoriteIds.contains(pane.id),
                        compact: isEmbedded)
                if let hit = contentHits[pane.id],
                   let snippet = hit.snippet {
                    HStack(alignment: .top, spacing: 4) {
                        Text(hit.sourceLabel)
                            .font(.caption2)
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(.quaternary, in: Capsule())
                        HighlightedSnippet(
                            snippet: snippet,
                            terms: PaneContentSearch.terms(from: search))
                    }
                }
            }
            Spacer()
            if isUnread(pane.id) {
                Circle().fill(.blue).frame(width: 8, height: 8)
                    .accessibilityLabel("未读")
            }
            if isEmbedded {
                // Drawer rows stay clean: the star only shows
                // on favorites (toggle via long-press menu);
                // tap gesture, not a Button, so it cannot
                // double-fire with the row's open gesture.
                if favoriteIds.contains(pane.id) {
                    Image(systemName: "star.fill")
                        .foregroundStyle(Color.accentColor.opacity(0.8))
                        .font(.caption2)
                        .contentShape(Rectangle())
                        .onTapGesture { toggleFavorite(pane) }
                        .accessibilityLabel("取消收藏")
                        .accessibilityAddTraits(.isButton)
                }
            } else {
                Button {
                    toggleFavorite(pane)
                } label: {
                    Image(systemName: favoriteIds.contains(pane.id) ? "star.fill" : "star")
                        .foregroundStyle(favoriteIds.contains(pane.id)
                                         ? Color.accentColor.opacity(0.8)
                                         : Color.secondary.opacity(0.35))
                        .font(.caption2)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(favoriteIds.contains(pane.id) ? "取消收藏" : "收藏")
            }
        }
    }

    @ViewBuilder
    private func paneLink(_ pane: Pane) -> some View {
        Group {
            if isEmbedded {
                // Tap swaps in place via onSelectEmbedded; a
                // gesture (not a Button) keeps the nested star
                // button tappable.
                paneLinkLabel(pane)
                    .contentShape(Rectangle())
                    .onTapGesture { openPane(pane) }
                    .accessibilityAddTraits(.isButton)
            } else {
                NavigationLink(value: pane) { paneLinkLabel(pane) }
            }
        }
        .listRowInsets(EdgeInsets(top: 6, leading: 16, bottom: 6, trailing: 16))
        .listRowSeparatorTint(Color.twSeparator.opacity(0.45))
        .listRowBackground(paneRowBackground(pane))
        .contextMenu { paneMenu(pane) }
        .id("pane-row-" + pane.id)
    }

    /// Web inheritance: opening the sidebar from Chat expands
    /// the current pane's host/session/window (and its project /
    /// bot group in those modes) and scrolls it into view,
    /// instead of landing wherever the tree was left.
    private func revealCurrent(proxy: ScrollViewProxy) {
        guard isEmbedded else { return }
        if embeddedCurrent == nil, embeddedCurrentChat == nil,
           let room = embeddedCurrentRoom {
            // Chatroom: expand the rooms section + the room
            // row and locate it, same inheritance as a pane.
            for key in ["rooms", "room:\(room.id)"] {
                expanded.remove(key + "=0")
                expanded.insert(key + "=1")
                treeLimits[key] = 10000
            }
            UserDefaults.standard.set(Array(expanded),
                                      forKey: "sidebarExpanded")
            for delay in [0.4, 0.9] {
                DispatchQueue.main.asyncAfter(
                    deadline: .now() + delay) {
                    withAnimation(.easeInOut(duration: 0.3)) {
                        proxy.scrollTo("room-row-" + room.id,
                                       anchor: .center)
                    }
                }
            }
            return
        }
        if embeddedCurrent == nil, let chat = embeddedCurrentChat {
            // Structured chat: expand its host and locate
            // the row, same inheritance as a pane.
            if let host = hosts.first(where: {
                ($0.chatSessions ?? []).contains { $0.id == chat.id }
            }) {
                // Expand the whole path: host, then for a dsh
                // chat the DSH node and its workspace group,
                // so the located row is actually rendered.
                var keys = ["host:\(host.id)"]
                if chat.chatProvider == .workbuddy {
                    keys.append("workbuddy-group:\(host.id)")
                }
                if chat.chatProvider == .dsh {
                    keys.append("dsh-groups:\(host.id)")
                    for group in dshGroups(
                        host: host,
                        sessions: (host.chatSessions ?? []).filter {
                            $0.chatProvider == .dsh
                        }) where group.chats.contains(
                            where: { $0.id == chat.id }) {
                        keys.append(group.key)
                    }
                }
                for key in keys {
                    expanded.remove(key + "=0")
                    expanded.insert(key + "=1")
                    treeLimits[key] = 10000
                }
                treeLimits["hosts"] = 10000
                UserDefaults.standard.set(Array(expanded),
                                          forKey: "sidebarExpanded")
            }
            for delay in [0.4, 0.9] {
                DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
                    withAnimation(.easeInOut(duration: 0.3)) {
                        proxy.scrollTo("chat-row-" + chat.id,
                                       anchor: .center)
                    }
                }
            }
            return
        }
        guard let current = embeddedCurrent else { return }
        expandPath(to: current)
        // Let the expansion render + the canvas slide settle,
        // then locate; a second pass covers row-budget paging
        // materializing late.
        for delay in [0.4, 0.9] {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
                withAnimation(.easeInOut(duration: 0.3)) {
                    proxy.scrollTo("pane-row-" + current.id,
                                   anchor: .center)
                }
            }
        }
    }

    private func expandPath(to pane: Pane) {
        guard let host = hosts.first(where: {
            ($0.panes ?? []).contains { $0.id == pane.id }
        }) else { return }
        var keys = ["host:\(host.id)"]
        let session = ownerSession(pane)
        keys.append("session:\(host.id)/\(session)")
        keys.append("window:\(host.id)/\(session)/\(pane.window ?? "?"):\(pane.windowName ?? "")")
        if pane.isBot {
            let botId = (pane.botChat ?? "").split(separator: "/")
                .first.map(String.init) ?? ""
            keys.append("bot:\(host.id)/\(botId)")
            let limitKey = "bot:\(host.id)/\(botId)"
            if (botLimits[limitKey] ?? 8) < 1000 {
                botLimits[limitKey] = 1000
            }
        }
        for name in projects.projects(of: pane.id) {
            keys.append("project:\(name)")
        }
        if projects.projects(of: pane.id).isEmpty {
            keys.append("project:__none")
        }
        keys.append("recents")
        for key in keys {
            expanded.remove(key + "=0")
            expanded.insert(key + "=1")
            // Row-budget paging must not cap the located row out.
            treeLimits[key] = 10000
        }
        treeLimits["hosts"] = 10000
        UserDefaults.standard.set(Array(expanded),
                                  forKey: "sidebarExpanded")
    }

    @ViewBuilder
    private func paneMenu(_ pane: Pane) -> some View {
        Button { openPane(pane) } label: {
            Label("打开", systemImage: "arrow.up.forward.app")
        }
        Button { toggleFavorite(pane) } label: {
            Label(favoriteIds.contains(pane.id) ? "取消收藏" : "收藏",
                  systemImage: favoriteIds.contains(pane.id) ? "star.slash" : "star")
        }
        Button {
            renameText = pane.customName ?? ""
            renamePane = pane
        } label: {
            Label("改对话名", systemImage: "pencil")
        }
        Button { sheetPane = pane; sheetKind = .files } label: {
            Label("文件", systemImage: "folder")
        }
        Button { sheetPane = pane; sheetKind = .git } label: {
            Label("Git", systemImage: "arrow.triangle.branch")
        }
        Button { sheetPane = pane; sheetKind = .models } label: {
            Label("模型", systemImage: "cpu")
        }
        Button { sheetPane = pane; sheetKind = .shares } label: {
            Label("分享", systemImage: "link")
        }
        Menu {
            ForEach(projects.names, id: \.self) { name in
                let member = projects.projects(of: pane.id).contains(name)
                Button {
                    toggleProject(pane, name: name, member: member)
                } label: {
                    Label(member ? "移出 \(name)" : "加入 \(name)",
                          systemImage: member ? "folder.badge.minus" : "folder.badge.plus")
                }
            }
            Button {
                newProjectText = ""
                showNewProject = true
            } label: {
                Label("新建项目…", systemImage: "plus")
            }
        } label: {
            Label("项目", systemImage: "folder")
        }
        Button { pinToRecents(pane) } label: {
            Label("置顶到最近", systemImage: "pin")
        }
        Button { previewPane = pane } label: {
            Label("预览", systemImage: "eye")
        }
        Button(role: .destructive) { closeCandidate = pane } label: {
            Label("关闭窗格", systemImage: "xmark.circle")
        }
    }

    private func collapseHeader(key: String, title: String, count: Int,
                                countText: String? = nil,
                                panes: [Pane], defaultExpanded: Bool) -> some View {
        Button {
            toggle(key, default: defaultExpanded)
        } label: {
            HStack(spacing: 5) {
                Image(systemName: isExpanded(key, default: defaultExpanded)
                      ? "chevron.down" : "chevron.right")
                    .font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(.tertiary)
                    .frame(width: 10)
                Text(title).font(.footnote.weight(.semibold))
                    .foregroundStyle(.secondary).lineLimit(1)
                Spacer()
                Text(countText ?? "\(count)").font(.caption2.monospaced())
                    .foregroundStyle(.tertiary)
            }
            .contentShape(Rectangle())
            .frame(minHeight: 24)
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder
    private func aggregateDot(_ panes: [Pane]) -> some View {
        let rows = panes.compactMap { statuses[$0.id] }
        if rows.contains(where: { $0.activity == .needsAnswer }) {
            Circle().fill(.orange).frame(width: 6, height: 6)
                .accessibilityLabel("有窗格待作答")
        } else if rows.contains(where: { $0.activity == .busy }) {
            Circle().fill(.blue).frame(width: 8, height: 8)
                .accessibilityLabel("有窗格忙碌")
        }
    }

    // MARK: - grouping / filtering

    struct SessionGroup {
        var name: String
        var panes: [Pane]
        var isBotGroup: Bool
    }

    /// Web host tree: every pane groups by owner session in API
    /// order (bot sessions included; only dsh chats render
    /// separately, before the sessions). Needs-input panes sort
    /// to the top of their window only (windowGroups).
    private func sessionGroups(_ panes: [Pane]) -> [SessionGroup] {
        var order: [String] = []
        var byName: [String: [Pane]] = [:]
        for pane in panes {
            let name = ownerSession(pane)
            if byName[name] == nil { order.append(name) }
            byName[name, default: []].append(pane)
        }
        return order.map {
            SessionGroup(name: $0, panes: byName[$0] ?? [],
                         isBotGroup: false)
        }
    }

    /// Web ownerSession: a federated pane id (host~node~%N)
    /// prefixes the session with the node segment.
    private func ownerSession(_ pane: Pane) -> String {
        let parts = pane.id.split(separator: "~")
        let session = pane.session ?? "默认"
        return parts.count == 3 ? "\(parts[1])/\(session)" : session
    }

    struct WindowGroup {
        var label: String {
            name.isEmpty ? key : "\(key): \(name)"
        }
        var key: String
        var name: String
        var panes: [Pane]
    }

    private func windowGroups(_ panes: [Pane]) -> [WindowGroup] {
        var order: [String] = []
        var byKey: [String: [Pane]] = [:]
        for pane in panes {
            // Web key: window index + window name, so same-index
            // windows with different names stay separate groups.
            let key = "\(pane.window ?? "?"):\(pane.windowName ?? "")"
            if byKey[key] == nil { order.append(key) }
            byKey[key, default: []].append(pane)
        }
        return order.map { key in
            let rows = sortedNeedsFirst(byKey[key] ?? [])
            let index = rows.first?.window ?? "?"
            let name = rows.first?.windowName ?? ""
            return WindowGroup(key: index, name: name, panes: rows)
        }
    }

    /// Web leaf order: needs-input first, otherwise API order
    /// (stable — no renumbering sort).
    private func sortedNeedsFirst(_ panes: [Pane]) -> [Pane] {
        panes.enumerated().sorted { a, b in
            let na = statuses[a.element.id]?.needsInput == true
            let nb = statuses[b.element.id]?.needsInput == true
            if na != nb { return na }
            return a.offset < b.offset
        }.map(\.element)
    }

    private var filteredPanes: [Pane] {
        allPanes.filter(matchesSearch)
    }

    private func filteredPanes(in host: Host) -> [Pane] {
        (host.panes ?? []).filter(matchesSearch)
    }

    private func matchesSearch(_ pane: Pane) -> Bool {
        let terms = PaneContentSearch.terms(from: search)
        guard !terms.isEmpty else { return true }
        // Pure-number search matches the pane number exactly —
        // the web sidebar's quick-jump semantics.
        if terms.count == 1 {
            let digits = terms[0].hasPrefix("#")
                ? String(terms[0].dropFirst()) : terms[0]
            if !digits.isEmpty, digits.allSatisfy({ $0.isNumber }) {
                return pane.number == Int(digits)
            }
        }
        // Multi-term AND over metadata (web paneMatchesSearch),
        // or a pane-content hit from the 正文 search below.
        if contentHits[pane.id] != nil { return true }
        let host = hosts.first { $0.id == pane.hostId }
            ?? hosts.first { ($0.panes ?? []).contains { $0.id == pane.id } }
        guard let host else { return false }
        return PaneContentSearch.metadataMatches(pane: pane, host: host, terms: terms)
    }

    /// Sidebar 正文 search: 400ms debounce, stale runs cancelled
    /// by .task(id:), hits merge into matchesSearch and force
    /// their groups open via isExpanded's search override.
    private func sidebarContentSearch() async {
        let q = search.trimmingCharacters(in: .whitespaces)
        let terms = PaneContentSearch.terms(from: q)
        guard !terms.isEmpty else {
            contentHits = [:]
            contentProgress = nil
            return
        }
        try? await Task.sleep(for: .milliseconds(400))
        if Task.isCancelled { return }
        contentHits = [:]
        contentProgress = nil
        let candidates = PaneContentSearch.candidates(hosts: hosts, terms: terms)
        guard !candidates.isEmpty else { return }
        await client.runPaneContentSearch(candidates: candidates) { progress, hits in
            guard q == search.trimmingCharacters(in: .whitespaces) else { return }
            contentProgress = progress
            contentHits = hits
        }
    }

    // MARK: - expand state (persisted)

    private static func loadExpanded() -> Set<String> {
        Set(UserDefaults.standard.stringArray(forKey: "sidebarExpanded") ?? [])
    }

    /// Stored set holds explicit overrides as "key=1"/"key=0" so a
    /// default-expanded group can still be collapsed persistently.
    private func isExpanded(_ key: String, default fallback: Bool) -> Bool {
        if !search.trimmingCharacters(in: .whitespaces).isEmpty { return true }
        if expanded.contains(key + "=1") { return true }
        if expanded.contains(key + "=0") { return false }
        return fallback
    }

    private func toggle(_ key: String, default fallback: Bool) {
        let now = isExpanded(key, default: fallback)
        expanded.remove(key + "=1")
        expanded.remove(key + "=0")
        expanded.insert(key + (now ? "=0" : "=1"))
        UserDefaults.standard.set(Array(expanded), forKey: "sidebarExpanded")
    }

    // MARK: - favorites / unread / tabs

    private func toggleFavorite(_ pane: Pane) {
        let was = favoriteIds.contains(pane.id)
        if was { favoriteIds.remove(pane.id) } else { favoriteIds.insert(pane.id) }
        OfflineCache.saveFavorites(favoriteIds)
        Task {
            do {
                if was { try await client.removeFavorite(pane: pane.id) }
                else { try await client.addFavorite(pane: pane.id) }
            } catch {
                if was { favoriteIds.insert(pane.id) } else { favoriteIds.remove(pane.id) }
                OfflineCache.saveFavorites(favoriteIds)
                self.error = error.localizedDescription
            }
        }
    }

    private func isUnread(_ paneId: String) -> Bool {
        guard let cid = statuses[paneId]?.completionId else { return false }
        return cid > (lastSeenCompletion[paneId] ?? 0)
    }

    private func markSeen(_ paneId: String) {
        guard let cid = statuses[paneId]?.completionId else { return }
        if cid > (lastSeenCompletion[paneId] ?? 0) {
            Task { await client.markCompletionRead(cid) }
        }
        lastSeenCompletion[paneId] = cid
        UserDefaults.standard.set(lastSeenCompletion, forKey: "lastSeenCompletion")
    }

    /// User activation (sidebar row/chip tap): the tab
    /// moves to the rightmost (newest) end and one intent
    /// goes to the shared serialized sync owner. User
    /// activation is the only recency update -- load,
    /// sync responses, restore, redraws and onAppear
    /// never visit.
    private func recordTab(_ paneId: String) {
        tabs = WorkspaceTabsLogic.visit(tabs, paneId)
        // Enqueue publishes (persist + scoped mirror)
        // atomically under the owner's lock.
        WorkspaceTabsSync.owner(for: client).enqueue(
            .visit(paneId))
    }

    private func removeTab(_ paneId: String) {
        tabs = WorkspaceTabsLogic.removing(tabs, [paneId])
        WorkspaceTabsSync.owner(for: client).enqueue(
            .remove([paneId]))
    }

    private func jumpToNumber() {
        let digits = jumpText.trimmingCharacters(in: .whitespaces)
        jumpText = ""
        guard let n = Int(digits) else {
            error = "没有编号 \(digits) 的窗格"
            return
        }
        if let pane = allPanes.first(where: { $0.number == n }) {
            openPane(pane)
            return
        }
        // Harness chats carry #N too (dsh / Muse).
        if let chat = hosts.flatMap({ $0.chatSessions ?? [] })
            .first(where: { $0.number == n }) {
            openChat(chat)
            return
        }
        error = "没有编号 \(digits) 的窗格"
    }

    private func saveSessionRename() {
        guard let target = sessionRename else { return }
        let name = sessionRenameText.trimmingCharacters(in: .whitespaces)
        sessionRename = nil
        guard !name.isEmpty else { return }
        Task {
            do {
                try await client.renameSession(host: target.host,
                                               session: target.session, name: name)
                await load(refresh: true)
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func saveWindowRename() {
        guard let pane = windowRenamePane else { return }
        let name = windowRenameText.trimmingCharacters(in: .whitespaces)
        windowRenamePane = nil
        guard !name.isEmpty else { return }
        Task {
            do {
                try await client.renameWindow(paneId: pane.id, name: name)
                await load(refresh: true)
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func createPaneInSession() {
        guard let anchor = newPaneAnchor else { return }
        let agent = newPaneAgent.trimmingCharacters(in: .whitespaces)
        newPaneAnchor = nil
        Task {
            do {
                try await client.newPaneInSession(anchor: anchor, name: "", agent: agent)
                await load(refresh: true)
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func saveRecentRename() {
        guard let entry = recentRename else { return }
        let label = recentRenameText.trimmingCharacters(in: .whitespaces)
        recentRename = nil
        Task {
            do {
                try await client.renamePin(paneId: entry.pane, label: label)
                recents = (try? await client.recentList()) ?? recents
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func createProject() {
        let name = newProjectText.trimmingCharacters(in: .whitespaces)
        newProjectText = ""
        guard !name.isEmpty else { return }
        Task {
            do {
                try await client.createProject(name)
                projects = (try? await client.paneProjects()) ?? projects
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func saveRename() {
        guard let pane = renamePane else { return }
        let name = renameText.trimmingCharacters(in: .whitespaces)
        renamePane = nil
        Task {
            do {
                try await client.renameConversation(paneId: pane.id, name: name)
                await load(refresh: true)
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func closePane() {
        guard let pane = closeCandidate else { return }
        closeCandidate = nil
        Task {
            do {
                try await client.closePane(paneId: pane.id)
                removeTab(pane.id)
                await load(refresh: true)
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    // MARK: - loading

    private func setAllExpanded(_ value: Bool) {
        var keys: [String] = ["favorites", "recents", "bots",
                              "rooms", "project:__none",
                              "imported-chats"]
        for room in rooms { keys.append("room:\(room.id)") }
        for host in hosts {
            keys.append("host:\(host.id)")
            if host.isWorkBuddyAccountHost {
                keys.append("workbuddy-group:\(host.id)")
            }
            keys.append("dsh-groups:\(host.id)")
            for group in dshGroups(host: host,
                                   sessions: (host.chatSessions ?? []).filter {
                                       $0.chatProvider == .dsh
                                   }) {
                keys.append(group.key)
            }
            let panes = host.panes ?? []
            for group in sessionGroups(panes) {
                keys.append("session:\(host.id)/\(group.name)")
                for win in windowGroups(group.panes) {
                    keys.append("window:\(host.id)/\(group.name)/\(win.key)")
                }
            }
            for group in botGroups(host: host, panes: panes) {
                keys.append("bot:\(host.id)/\(group.botId)")
            }
        }
        for name in projects.names { keys.append("project:\(name)") }
        for key in keys {
            expanded.remove(key + "=1")
            expanded.remove(key + "=0")
            expanded.insert(key + (value ? "=1" : "=0"))
        }
        UserDefaults.standard.set(Array(expanded), forKey: "sidebarExpanded")
    }

    private func refreshHost(_ host: Host) async {
        guard !refreshingHostIds.contains(host.id) else { return }
        refreshingHostIds.insert(host.id)
        defer { refreshingHostIds.remove(host.id) }
        do {
            // Muse account rows: force a list-sync first (the
            // background sync is throttled 60s/account, so a side
            // chat created elsewhere can be missing); plain hosts
            // refresh below is not enough for account hosts.
            if host.isMuseAccountHost, let accountId = host.museAccountId {
                _ = try await client.syncMuseAccount(id: accountId)
            }
            let fresh = try await client.hosts(refresh: true, host: host.id)
            if let updated = fresh.first(where: { $0.id == host.id }),
               let idx = hosts.firstIndex(where: { $0.id == host.id }) {
                hosts[idx] = updated
            } else {
                hosts = fresh
            }
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func toggleProject(_ pane: Pane, name: String, member: Bool) {
        Task {
            do {
                try await client.updatePaneProjects(
                    paneId: pane.id,
                    add: member ? [] : [name],
                    remove: member ? [name] : [])
                projects = (try? await client.paneProjects()) ?? projects
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func pinToRecents(_ pane: Pane) {
        Task {
            do {
                try await client.pinRecent(pane: pane.id, label: "", pinned: true)
                recents = (try? await client.recentList()) ?? recents
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    /// Web loads the bot catalog per host (localhost + fed nodes)
    /// from /api/hosts/{host}/agents; names/agents live only there.
    private func loadBotCatalog() async {
        for host in hosts {
            if let catalog = try? await client.hostAgents(host: host.id) {
                for bot in catalog.bots {
                    botCatalog[host.id + "/" + bot.id] = bot
                }
            }
        }
    }

    /// Room list refresh: assignment only on an actual
    /// change (Room is Equatable), so an idle 20s sweep
    /// never re-renders the sidebar.
    private func loadRooms() async {
        guard !client.config.usesToken else { return }
        if let fresh = try? await client.rooms(), fresh != rooms {
            rooms = fresh
        }
    }

    private func loadAux() async {
        await loadBotCatalog()
        // Rooms ride loadAux only while their segment is
        // showing; entry fetch is the .task(id: groupMode).
        if groupMode == .room { await loadRooms() }
        if let p = try? await client.paneProjects() { projects = p }
        if let imported = try? await client.importedChats() {
            importedChats = imported.chats ?? []
        }
        if let r = try? await client.recentList() { recents = r }
        struct FavList: Decodable { var favorites: [String]? }
        if let data = try? await client.extSendData(
            try client.extRequest("/api/home/favorites")),
           let favs = try? JSONDecoder().decode(FavList.self, from: data) {
            OfflineCache.saveFavoritesData(data)
            favoriteIds = Set(favs.favorites ?? [])
        }
        // Workspace tabs: the shared sync owner loads the
        // server order once (never polled; later updates
        // ride sync responses) and retries retained
        // failures. loadAux repeats on the poll and from
        // duplicate view instances -- the owner dedupes.
        let tabSync = WorkspaceTabsSync.owner(for: client)
        tabSync.loadIfNeeded()
        tabSync.retryNow()
    }

    private func load(refresh: Bool = false) async {
        // Drawer and list page are two instances of this view;
        // persisted expand/group/tab state is the shared source,
        // re-read each sweep so a change in one form shows in
        // the other within one poll cycle.
        expanded = PaneListView.loadExpanded()
        tabs = WorkspaceTabsSync.owner(for: client).tabs
        let savedMode = GroupMode(
            rawValue: UserDefaults.standard.string(forKey: "sidebarGroupMode") ?? "") ?? .host
        if savedMode != groupMode { groupMode = savedMode }
        do {
            hosts = try await client.hostsRefreshingCache(refresh: refresh)
            needsCount = (try? await client.needsYouCount()) ?? needsCount
            showingCachedData = false
            error = nil
        } catch APIError.unauthorized {
            model.signOut()
        } catch {
            // Refresh failed: whatever is on screen is cache.
            if !hosts.isEmpty { showingCachedData = true }
            self.error = error.localizedDescription
        }
    }

    /// Sidebar refresh cadence mirrors the web console (20s sweep);
    /// needs-you count rides along. Push replaces this once the
    /// server grows a device-token endpoint (CONTRACT.md).
    private func poll() async {
        await load()
        while !Task.isCancelled {
            try? await Task.sleep(for: .seconds(20))
            await load()
            await loadAux()
        }
    }

    /// Status sweep is cache-backed server-side, so 9s is cheap and
    /// keeps busy / needs-input dots fresher than the 20s host sweep.
    private func pollStatuses() async {
        while !Task.isCancelled {
            if let rows = try? await client.paneStatuses() {
                // Guard: unchanged sweep must not re-render the
                // whole sidebar every 9s.
                let sig = rows.map {
                    "\($0.id)|\($0.status ?? "")|\($0.needsInput ?? false)|\($0.completionId ?? 0)|\($0.title ?? "")"
                }.joined(separator: ";")
                if sig != statusSig {
                    statusSig = sig
                    statuses = Dictionary(rows.map { ($0.id, $0) },
                                          uniquingKeysWith: { _, last in last })
                }
            }
            try? await Task.sleep(for: .seconds(9))
        }
    }
}

/// Long-press 预览: same Markdown rendering as Chat / grid
/// chat cells — structured transcript messages through
/// MarkdownView, never raw `**`/``` source. Panes without a
/// structured transcript fall back to the terminal tail, also
/// through MarkdownView so the preview is unified.
struct PanePreviewView: View {
    let client: APIClient
    let pane: Pane
    @State private var messages: [ChatMessage] = []
    @State private var tail = ""
    @State private var error: String?
    @State private var loaded = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                if !messages.isEmpty {
                    ForEach(Array(messages.enumerated()),
                            id: \.offset) { pair in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(roleLabel(pair.element.role))
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(
                                    pair.element.role == "user"
                                        ? Color.accentColor
                                        : Color.secondary)
                            MarkdownView(
                                text: pair.element.text ?? "",
                                imageResolver: resolveImage)
                        }
                    }
                } else if !tail.isEmpty {
                    MarkdownView(text: tail,
                                 imageResolver: resolveImage)
                } else {
                    Text(error ?? (loaded ? "（无输出）" : "加载中…"))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding()
        }
        .task {
            // Structured first (wait 0: preview must not hang on
            // the long poll); empty/error falls back to tail.
            if let resp = try? await client.transcript(
                pane: pane, signature: nil, since: nil,
                wait: 0, limit: 20) {
                let all = (resp.messages ?? []).filter {
                    !($0.text ?? "").trimmingCharacters(
                        in: .whitespacesAndNewlines).isEmpty
                }
                messages = Array(all.suffix(12))
            }
            if messages.isEmpty {
                do {
                    tail = try await client.tailPreview(
                        paneId: pane.id)
                } catch {
                    self.error = error.localizedDescription
                }
            }
            loaded = true
        }
    }

    private func roleLabel(_ role: String?) -> String {
        switch role {
        case "user": return "用户"
        case "assistant": return "助手"
        case "system": return "系统"
        default: return role ?? "消息"
        }
    }

    /// Same local-image resolution as Chat / grid cells.
    private func resolveImage(_ source: String) async -> UIImage? {
        let candidates: [String]
        if source.hasPrefix("/") || source.hasPrefix("~/") {
            candidates = [source]
        } else if let base = pane.path, !base.isEmpty {
            candidates = [base + "/" + source, source]
        } else {
            candidates = [source]
        }
        for path in candidates {
            if let data = try? await client.rawFileData(
                pane: pane, path: path),
               let image = ImageDecode.downsampled(data) {
                return image
            }
        }
        let name = (source as NSString).lastPathComponent
        if let data = try? await client.uploadData(
            pane: pane, name: name) {
            return ImageDecode.downsampled(data)
        }
        return nil
    }
}

struct PaneRow: View {
    let pane: Pane
    var status: PaneStatus?
    /// Title resolved by the sidebar (custom > recent alias >
    /// title > window_name); nil falls back to displayTitle.
    var titleOverride: String?
    /// Web pane-target: single-pane window shows "window: name",
    /// multi-pane shows "pane <index> · <command>".
    var targetLabel: String?
    var isFavorite = false
    /// Drawer form: Muse-style two lines — status dot, title,
    /// one meta line (#number · target). No badge stack.
    var compact = false

    var body: some View {
        ChatSidebarRow(kind: activityKind,
                       statusLabel: statusLabel,
                       title: titleOverride ?? pane.displayTitle,
                       meta: metaLine) {
            if status?.needsInput == true {
                Text("等你").font(.caption2.weight(.medium))
                    .foregroundStyle(.orange)
            }
        }
    }

    /// PaneActivity mapped onto the shared row judgement.
    private var activityKind: ChatActivityKind {
        switch status?.activity {
        case .needsAnswer: return .needsAnswer
        case .busy: return .busy
        case .idle: return .idle
        default: return .offline
        }
    }

    /// One secondary meta line: "#126 · 0: python3 · ~/path".
    private var metaLine: String {
        var parts: [String] = []
        if let n = pane.number { parts.append("#\(n)") }
        let target = targetLabel ?? defaultTarget
        if !target.isEmpty { parts.append(target) }
        if let path = pane.path, !path.isEmpty { parts.append(path) }
        return parts.joined(separator: " · ")
    }

    private var defaultTarget: String {
        let window = pane.window ?? ""
        let name = pane.windowName ?? ""
        if !window.isEmpty {
            return name.isEmpty ? window : "\(window): \(name)"
        }
        return pane.command ?? pane.provider ?? ""
    }

    private var statusLabel: String {
        status?.activity.label ?? PaneActivity.unknown.label
    }
}

/// Workspace tab strip below the pane title row (Web
/// #workspace-strip), both orientations: same ids, order
/// (oldest -> newest, recent rightmost) and active
/// marking as the sidebar chips row. Value-driven only --
/// the shell owns the list, activation and removal; the
/// pane lookup arrives precomputed, never a first{} scan
/// per row. Reveal scrolls the active tab into view on
/// selection change and on (re)appearance -- which covers
/// expanding the folded strip -- and never on a plain
/// redraw/reorder, so sync responses and rotations do
/// not yank the strip under the user's finger.
struct WorkspaceTabStrip: View {
    let tabIds: [String]
    let panesById: [String: Pane]
    let activeId: String
    let onOpen: (String) -> Void
    let onRemove: (String) -> Void
    /// Last active tab this strip instance revealed; a
    /// re-appearance with the same active tab (rotation,
    /// redraw) does not scroll again. Folding destroys
    /// the strip, so expansion reveals afresh.
    @State private var revealedActiveId: String?

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(tabIds, id: \.self) { paneId in
                        let pane = panesById[paneId]
                        let isActive = paneId == activeId
                        HStack(spacing: 4) {
                            Button { onOpen(paneId) } label: {
                                HStack(spacing: 4) {
                                    if let n = pane?.number {
                                        Text("#\(n)")
                                            .font(.caption2
                                                .monospaced())
                                            .foregroundStyle(
                                                .tertiary)
                                    }
                                    Text(pane?.displayTitle
                                         ?? paneId)
                                        .font(.caption.weight(
                                            isActive ? .semibold
                                                     : .regular))
                                        .lineLimit(1)
                                        .frame(maxWidth: 140,
                                               alignment: .leading)
                                }
                                .foregroundStyle(
                                    isActive ? Color.accentColor
                                             : Color.primary)
                            }
                            .buttonStyle(.plain)
                            .accessibilityAddTraits(
                                isActive ? [.isSelected] : [])
                            Button { onRemove(paneId) } label: {
                                Image(systemName: "xmark")
                                    .font(.caption2)
                                    .foregroundStyle(.tertiary)
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("关闭标签")
                        }
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4)
                        .background(
                            isActive
                                ? Color.accentColor.opacity(0.14)
                                : Color.twTertiaryFill,
                            in: Capsule())
                        .id(paneId)
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
            }
            .background(Color.twGroupedBackground)
            // Dragging the tab strip scrolls tabs only; it
            // must never slide the sidebar canvas (same
            // exclusion as the sidebar chips row).
            .simultaneousGesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { _ in
                        CanvasGestureExclusion.suppress()
                    }
                    .onEnded { _ in
                        CanvasGestureExclusion.releaseSoon()
                    })
            .canvasGestureExcluded("workspaceTabs")
            .onAppear { reveal(proxy, animated: false) }
            .onChange(of: activeId) { _, _ in
                reveal(proxy, animated: true)
            }
        }
    }

    private func reveal(_ proxy: ScrollViewProxy,
                        animated: Bool) {
        guard tabIds.contains(activeId),
              revealedActiveId != activeId else { return }
        revealedActiveId = activeId
        // Next runloop: on (re)appearance the scroll view
        // has not laid its content out yet, and an
        // immediate scrollTo lands at the leading edge.
        DispatchQueue.main.async {
            if animated {
                withAnimation(.easeInOut(duration: 0.2)) {
                    proxy.scrollTo(activeId, anchor: .center)
                }
            } else {
                proxy.scrollTo(activeId, anchor: .center)
            }
        }
    }
}

struct PaneDetailView: View {
    let client: APIClient
    /// Shell sync: pane swaps (switcher) report back so the
    /// shell persists it as the last conversation.
    var onPaneChange: ((Pane) -> Void)? = nil
    /// Workspace tabs from the shell (MainTabView only;
    /// secondary presentations pass none and render no
    /// strip or toggle -- a toggle with nothing to fold
    /// would be a dead control). Order is the shared
    /// oldest -> newest list, identical to the sidebar
    /// chips row.
    var workspaceTabIds: [String] = []
    var workspaceTabPanesById: [String: Pane] = [:]
    var onOpenWorkspaceTab: ((String) -> Void)? = nil
    var onRemoveWorkspaceTab: ((String) -> Void)? = nil
    /// Strip folded away (Web tabs-toggle / localStorage
    /// tmux-tabs-hidden): Chat/terminal gets the full
    /// height. One saved value across portrait, landscape
    /// and rotations -- the shared toggle writes it, this
    /// reads it, nothing resets it on rotation.
    @AppStorage("landscapeTabsHidden")
    private var landscapeTabsHidden = false
    /// The pane on screen; the session switcher swaps it in place
    /// instead of popping back to the list (web tab, mobile form).
    @State private var currentPane: Pane
    @State private var tab: Tab
    @State private var suppressModePersist = false
    @State private var showFiles = false
    @State private var showModels = false
    @State private var showShares = false
    @State private var showActions = false
    @State private var showGit = false
    @State private var showHandoff = false
    @State private var showDiffReview = false
    @State private var showAgents = false
    @State private var showApprovals = false
    @State private var titleAlias: String?
    @State private var showTitleRename = false
    @State private var titleRenameText = ""
    @State private var detailPanes: [Pane] = []
    @State private var chatTool: ChatToolRequest?
    @Environment(\.horizontalSizeClass) private var sizeClass
    @Environment(\.dismiss) private var dismiss

    enum Tab { case chat, terminal }

    /// Web defaultPaneMode (0.110.1): no structured Chat ->
    /// terminal on first open; a manual choice is remembered
    /// per pane and wins. Chat stays manually openable for
    /// shell capture conversations.
    static func defaultTab(for pane: Pane) -> Tab {
        if let saved = UserDefaults.standard.string(
            forKey: "pane-mode-\(pane.id)") {
            return saved == "terminal" && pane.hasTerminal
                ? .terminal : .chat
        }
        if pane.isBot || pane.hasChat || !pane.hasTerminal {
            return .chat
        }
        return .terminal
    }

    /// Detail title (web paneDisplayName): custom name, else the
    /// recent alias, else title/window. Alias loads with recents.
    private var detailTitle: String {
        if let custom = currentPane.customName, !custom.isEmpty {
            return custom
        }
        if let titleAlias, !titleAlias.isEmpty { return titleAlias }
        return currentPane.displayTitle
    }

    /// Compact width = immersive: no tab bar, no segmented row,
    /// chrome collapses to back + title + one … menu, tools come
    /// out by gesture. Regular width (workbench/iPad) is unchanged.
    private var immersive: Bool { sizeClass == .compact }

    init(client: APIClient, pane: Pane,
         onPaneChange: ((Pane) -> Void)? = nil,
         workspaceTabIds: [String] = [],
         workspaceTabPanesById: [String: Pane] = [:],
         onOpenWorkspaceTab: ((String) -> Void)? = nil,
         onRemoveWorkspaceTab: ((String) -> Void)? = nil) {
        self.client = client
        self.onPaneChange = onPaneChange
        self.workspaceTabIds = workspaceTabIds
        self.workspaceTabPanesById = workspaceTabPanesById
        self.onOpenWorkspaceTab = onOpenWorkspaceTab
        self.onRemoveWorkspaceTab = onRemoveWorkspaceTab
        _currentPane = State(initialValue: pane)
        _tab = State(initialValue: Self.defaultTab(for: pane))
    }

    /// Toggle + strip exist only where the shell shares
    /// its workspace tab list and that list is non-empty
    /// (Web hides #tabs-toggle when there are no tabs).
    private var showsWorkspaceTabs: Bool {
        onOpenWorkspaceTab != nil && !workspaceTabIds.isEmpty
    }

    var body: some View {
        // Immersive top row is in the layout flow, not an
        // overlay/inset: Chat's ScrollView extends under both
        // and swallowed the row's touches (ui17-ui20 taps dead
        // in Chat, alive in Terminal). In flow, content sits
        // below the row and buttons receive touches.
        VStack(spacing: 0) {
            // zIndex: the row's fade gradient must paint over
            // Chat text scrolling under it (ui28 title row had
            // a message line colliding with the title); the
            // gradient itself ignores touches.
            if immersive { immersiveTopBar.zIndex(1) }
            // Workspace strip below the toolbar/title row
            // and above Chat, both orientations. Regular
            // width: the nav bar (and its segmented row in
            // the top safe-area inset) sit above this
            // VStack, so the strip lands under them too.
            if showsWorkspaceTabs, !landscapeTabsHidden,
               let onOpenWorkspaceTab,
               let onRemoveWorkspaceTab {
                WorkspaceTabStrip(
                    tabIds: workspaceTabIds,
                    panesById: workspaceTabPanesById,
                    activeId: currentPane.id,
                    onOpen: onOpenWorkspaceTab,
                    onRemove: onRemoveWorkspaceTab)
                    .transition(.move(edge: .top)
                        .combined(with: .opacity))
                Divider()
            }
            Group {
            switch tab {
            case .chat:
                ChatView(client: client, pane: currentPane,
                         immersive: immersive, toolRequest: $chatTool)
            case .terminal:
                TerminalScreen(client: client, pane: currentPane)
            }
            }
        }
        // Rebuild chat/terminal state wholesale on switcher swap.
        .id(currentPane.id)
        .navigationTitle(currentPane.number.map {
            "#\($0) \(detailTitle)"
        } ?? detailTitle)
        .navigationBarTitleDisplayMode(.inline)
        .navigationBarBackButtonHidden(true)
        // Immersive: no native nav bar at all. Its 44pt row sits
        // a fixed distance under the Dynamic Island and the
        // theme's ultraThinMaterial band survived
        // toolbarBackground(.hidden) on device (grey strip in
        // ui16). A custom 30pt row (immersiveTopBar) hugs the
        // island with no full-width background instead.
        .toolbar(immersive ? .hidden : .visible, for: .navigationBar)
        .toolbar(immersive ? .hidden : .visible, for: .tabBar)
        // Regular width keeps the segmented row (its own row below
        // the nav bar; as .principal it overlapped on iOS 26).
        // Immersive uses the top Chat|终端 buttons only.
        .safeAreaInset(edge: .top, spacing: 0) {
            if !immersive {
                Picker("", selection: $tab) {
                    Text("Chat").tag(Tab.chat)
                    Text("终端").tag(Tab.terminal)
                }
                .pickerStyle(.segmented)
                .frame(maxWidth: 280)
                .disabled(!currentPane.canOpenChat && tab == .terminal)
                .frame(maxWidth: .infinity)
                .padding(.horizontal)
                .padding(.vertical, 4)
            }
        }
        .toolbar {
            if !immersive {
            twCompactItem(placement: .topBarTrailing) {
                HStack(spacing: 2) {
                    if showsWorkspaceTabs {
                        WorkspaceTabsToggleButton()
                    }
                    agentsButton
                    handoffButton
                    toolsMenu
                }
            }
            }
        }
        .onChange(of: tab) { _, newTab in
            guard !suppressModePersist else { return }
            UserDefaults.standard.set(
                newTab == .terminal ? "terminal" : "chat",
                forKey: "pane-mode-\(currentPane.id)")
        }
        .onChange(of: chatTool) { _, request in
            // Composer + menu raises files/git/share; the sheets
            // live here. Chat-owned actions pass through.
            guard let request else { return }
            switch request.action {
            case .files: showFiles = true
            case .git: showGit = true
            case .share: showShares = true
            case .actions: showActions = true
            case .handoff: showHandoff = true
            case .diff: showDiffReview = true
            case .agents: showAgents = true
            case .approvals: showApprovals = true
            case .search, .outline, .answer, .models: return
            }
            chatTool = nil
        }
        .alert("改对话名", isPresented: $showTitleRename) {
            TextField("对话名称", text: $titleRenameText)
            Button("取消", role: .cancel) {}
            Button("保存") {
                let name = titleRenameText.trimmingCharacters(
                    in: .whitespaces)
                Task {
                    if (try? await client.renameConversation(
                        paneId: currentPane.id, name: name)) != nil {
                        currentPane.customName = name.isEmpty
                            ? nil : name
                        titleAlias = nil
                    }
                }
            }
        } message: {
            Text("留空恢复默认名称。")
        }
        .sheet(isPresented: $showFiles) {
            NavigationStack {
                FilesView(client: client, pane: currentPane)
                    .navigationTitle("文件")
                    .toolbar { closeButton { showFiles = false } }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showModels) {
            NavigationStack {
                ModelPickerView(client: client, pane: currentPane)
                    .navigationTitle("模型")
                    .toolbar { closeButton { showModels = false } }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showShares) {
            NavigationStack {
                SharesView(api: client, paneId: currentPane.id)
                    .navigationTitle("分享链接")
                    .toolbar { closeButton { showShares = false } }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showActions) {
            NavigationStack {
                PaneActionsView(api: client, pane: currentPane) { showActions = false }
                    .navigationTitle("窗格管理")
                    .toolbar { closeButton { showActions = false } }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showGit) {
            NavigationStack {
                GitView(client: client, pane: currentPane)
                    .navigationTitle("Git")
                    .toolbar { closeButton { showGit = false } }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showHandoff) {
            NavigationStack {
                HandoffView(api: client, sourcePane: currentPane, panes: detailPanes)
                    .navigationTitle("交接会话")
                    .toolbar { closeButton { showHandoff = false } }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showDiffReview) {
            NavigationStack {
                DiffReviewView(client: client, pane: currentPane, panes: detailPanes)
                    .navigationTitle("Diff 审查")
                    .toolbar { closeButton { showDiffReview = false } }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showApprovals) {
            NavigationStack {
                ApprovalsView(api: client, pane: currentPane)
                    .navigationTitle("授权管理")
                    .toolbar { closeButton { showApprovals = false } }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showAgents) {
            NavigationStack {
                AgentsView(api: client, paneId: currentPane.id,
                           panes: detailPanes + [currentPane],
                           onOpenPane: { paneId in
                               showAgents = false
                               // Let the sheet finish dismissing
                               // before swapping the pane under it.
                               // 打开对方 Chat always lands in
                               // Chat, even when the peer's saved
                               // mode is Terminal (#413).
                               DispatchQueue.main.async {
                                   if let pane = (detailPanes
                                       + [currentPane]).first(
                                       where: { $0.id == paneId }) {
                                       switchTo(pane, forceChat: true)
                                   }
                               }
                           })
                    .navigationTitle("协作记录")
                    .toolbar { closeButton { showAgents = false } }
            }
            .presentationDetents([.large])
        }
        .task {
            if let recents = try? await client.recentList(limit: 50) {
                let entry = recents.first { $0.pane == currentPane.id }
                let label = (entry?.label ?? "")
                    .trimmingCharacters(in: .whitespaces)
                let title = (entry?.title ?? "")
                    .trimmingCharacters(in: .whitespaces)
                titleAlias = label.isEmpty ? title : label
            }
            try? await client.reportRecent(pane: currentPane.id)
            if let hosts = try? await client.hosts(refresh: false) {
                detailPanes = hosts.flatMap { $0.panes ?? [] }
            }
        }
    }

    /// Slim floating top row for immersive (compact) width:
    /// shared ChatTopBar (#N + title + Chat|终端 pill +
    /// handoff + …), same chrome structured Chat renders
    /// without the pill (no terminal there).
    private var immersiveTopBar: some View {
        ChatTopBar(number: currentPane.number,
                   title: detailTitle,
                   onRename: {
                       titleRenameText = currentPane.customName
                           ?? detailTitle
                       showTitleRename = true
                   }) {
            modeSwitch
        } trailing: {
            // 0.225.0: the workspace-strip toggle sits
            // immediately left of the handoff button (the
            // chevron handle below the strip is gone).
            if showsWorkspaceTabs {
                WorkspaceTabsToggleButton()
            }
            agentsButton
            // 0.119: 🤝🏻 handoff sits in the top bar (web:
            // right of share, which lives in … here); the
            // same entry stays in … for compact 更多操作.
            handoffButton
            toolsMenu
        }
    }

    /// Web #agents-button: one-tap collaboration panel
    /// （往来记录/协作对象/操作） from the top bar.
    private var agentsButton: some View {
        Button { showAgents = true } label: {
            CompactBarIcon(
                systemName: "point.3.connected.trianglepath.dotted",
                width: 24, height: 30, glyph: 15)
        }
        .accessibilityLabel("协作记录")
    }

    /// 0.119 top-bar handoff entry; disabled for non-agent
    /// panes exactly like web's #handoff-open.
    private var handoffButton: some View {
        ChatHandoffButton(enabled: currentPane.isHandoffAgent) {
            showHandoff = true
        }
    }

    private var toolsMenu: some View {
        Menu {
            if tab == .chat {
                Button { chatTool = ChatToolRequest(action: .search) } label: {
                    Label("在对话中搜索", systemImage: "magnifyingglass")
                }
                Button { chatTool = ChatToolRequest(action: .outline) } label: {
                    Label("用户轮次大纲", systemImage: "list.bullet.indent")
                }
                Button { chatTool = ChatToolRequest(action: .answer) } label: {
                    Label("检查待作答提问", systemImage: "questionmark.bubble")
                }
                Divider()
            }
            Button { showFiles = true } label: {
                Label("文件", systemImage: "folder")
            }
            Button { showModels = true } label: {
                Label("模型", systemImage: "cpu")
            }
            Button { showShares = true } label: {
                Label("分享", systemImage: "link")
            }
            Button { showHandoff = true } label: {
                Label("🤝🏻 交接到其他会话",
                      systemImage: "arrowshape.turn.up.right")
            }
            .disabled(!currentPane.isHandoffAgent)
            Button { showActions = true } label: {
                Label("窗格管理", systemImage: "slider.horizontal.3")
            }
            Button { showGit = true } label: {
                Label("Git", systemImage: "arrow.triangle.branch")
            }
            Button { showDiffReview = true } label: {
                Label("Diff 审查", systemImage: "doc.text.magnifyingglass")
            }
            Button { showAgents = true } label: {
                Label("协作记录", systemImage: "point.3.connected.trianglepath.dotted")
            }
            Button { showApprovals = true } label: {
                Label("授权管理", systemImage: "checkmark.shield")
            }
        } label: {
            CompactBarIcon(systemName: "ellipsis", width: 24,
                           height: 30, glyph: 15)
        }
        .accessibilityLabel("工具")
    }

    /// Compact Chat|终端 switch beside the title in the nav bar
    /// (immersive mode; replaces the floating pill).
    private var modeSwitch: some View {
        HStack(spacing: 2) {
            pillButton("Chat", .chat, enabled: currentPane.canOpenChat)
            pillButton("终端", .terminal, enabled: true)
        }
        .padding(2)
        .background(.quaternary.opacity(0.6), in: Capsule())
        .fixedSize()
    }

    private func pillButton(_ title: String, _ target: Tab,
                            enabled: Bool) -> some View {
        Button {
            withAnimation(.easeInOut(duration: 0.18)) { tab = target }
        } label: {
            Text(title)
                .font(.caption2.weight(.semibold))
                .padding(.horizontal, 5).padding(.vertical, 2)
                .foregroundStyle(tab == target
                                 ? Color.white : Color.primary.opacity(0.75))
                .background(tab == target
                            ? Color.accentColor : Color.clear,
                            in: Capsule())
        }
        .buttonStyle(.plain)
        .disabled(!enabled)
        .opacity(enabled ? 1 : 0.35)
    }

    private func switchTo(_ pane: Pane, forceChat: Bool = false) {
        if pane.id == currentPane.id {
            // Already here: 打开对方 Chat still switches
            // the face, without rewriting the saved mode.
            if forceChat, tab != .chat {
                suppressModePersist = true
                tab = .chat
                DispatchQueue.main.async {
                    suppressModePersist = false
                }
            }
            return
        }
        currentPane = pane
        onPaneChange?(pane)
        titleAlias = nil
        suppressModePersist = true
        tab = forceChat ? .chat : Self.defaultTab(for: pane)
        DispatchQueue.main.async { suppressModePersist = false }
        Task {
            if let recents = try? await client.recentList(limit: 50),
               currentPane.id == pane.id {
                let entry = recents.first { $0.pane == pane.id }
                let label = (entry?.label ?? "")
                    .trimmingCharacters(in: .whitespaces)
                let title = (entry?.title ?? "")
                    .trimmingCharacters(in: .whitespaces)
                titleAlias = label.isEmpty ? title : label
            }
            try? await client.reportRecent(pane: pane.id)
            if let hosts = try? await client.hosts(refresh: false) {
                detailPanes = hosts.flatMap { $0.panes ?? [] }
                // Refresh the swapped-in pane's capabilities etc.
                if let fresh = detailPanes.first(where: { $0.id == pane.id }),
                   currentPane.id == pane.id,
                   fresh.hasChat != pane.hasChat {
                    currentPane = fresh
                    if !forceChat,
                       UserDefaults.standard.string(
                        forKey: "pane-mode-\(pane.id)") == nil {
                        tab = Self.defaultTab(for: fresh)
                    }
                }
            }
        }
    }

    @ToolbarContentBuilder
    private func closeButton(_ action: @escaping () -> Void) -> some ToolbarContent {
        ToolbarItem(placement: .topBarLeading) {
            Button("关闭", action: action)
        }
    }
}

/// Session sidebar — the web session tab in mobile form,
/// presented as a left drawer (see sessionDrawer). This is the
/// same tree (PaneListView embedded mode), not a
/// separate flat list: search, 主机/项目/Bot/聊天室/最近 segments,
/// recents/favorites and workspace tabs all come from there,
/// the current pane highlights with a checkmark, and tapping a
/// pane calls onSelect so the owner swaps in place and closes
/// the drawer. The drawer only instantiates this view while
/// presented, so PaneListView's polls (immediate load, then
/// 20s hosts / 9s statuses, same cadence as the list page)
/// start on open and cancel on close.
struct SessionSwitcherView: View {
    let client: APIClient
    let current: Pane?
    var currentChat: DSHSession? = nil
    var currentRoom: Room? = nil
    /// Kept for call-site compatibility; the embedded tree loads
    /// its own hosts (OfflineCache paints first, poll refreshes),
    /// so the caller's pane snapshot is no longer rendered.
    let panes: [Pane]
    var sidebarVisible = false
    var onClose: (() -> Void)?
    var onSelectChat: ((DSHSession) -> Void)? = nil
    var onSelectRoom: ((Room) -> Void)? = nil
    let onSelect: (Pane) -> Void

    var body: some View {
        PaneListView(client: client, embeddedCurrent: current,
                     embeddedCurrentChat: currentChat,
                     embeddedCurrentRoom: currentRoom,
                     sidebarVisible: sidebarVisible,
                     onSelectEmbedded: onSelect,
                     onSelectChatEmbedded: onSelectChat,
                     onSelectRoomEmbedded: onSelectRoom,
                     onCloseEmbedded: onClose)
    }
}

extension View {
    /// Left slide-in sidebar, Muse-style: an 86% solid panel
    /// over a dimmed scrim, tapping the scrim closes.
    ///
    /// Presented as a fullScreenCover with a clear background,
    /// NOT an overlay: the overlay form lived inside the
    /// navigation stack, so it could not cover the nav/tab
    /// bars, the underlying large title and search field showed
    /// through the translucent panel edges, and both nav bars
    /// rendered on top of each other (2026-12-20 screenshot).
    /// The cover sits above everything, blocks interaction
    /// with the page behind, and the panel geometry is plain
    /// GeometryReader fractions — no containerRelativeFrame.
    func sessionDrawer<Content: View>(
        isPresented: Binding<Bool>,
        @ViewBuilder content: @escaping () -> Content
    ) -> some View {
        fullScreenCover(isPresented: isPresented) {
            SessionDrawerCover(isPresented: isPresented,
                               content: content)
                .presentationBackground(.clear)
                .transaction { $0.disablesAnimations = true }
        }
    }
}

/// Drawer panel + scrim with its own slide animation (the
/// cover's own presentation animation is disabled above).
/// Selecting a pane (or the header ×, routed through the
/// owner's onCloseEmbedded) flips isPresented and the cover
/// dismisses immediately; scrim tap animates out first.
private struct SessionDrawerCover<Content: View>: View {
    @Binding var isPresented: Bool
    let content: () -> Content
    @State private var shown = false

    var body: some View {
        GeometryReader { geo in
            let panelWidth = geo.size.width * 0.86
            ZStack(alignment: .leading) {
                Color.black.opacity(shown ? 0.4 : 0)
                    .ignoresSafeArea()
                    .onTapGesture { close() }
                content()
                    .frame(width: panelWidth)
                    .frame(maxHeight: .infinity)
                    .safeAreaPadding(.top, geo.safeAreaInsets.top)
                    .safeAreaPadding(.bottom, geo.safeAreaInsets.bottom)
                    .background(Color.twSystemBackground)
                    .clipShape(UnevenRoundedRectangle(
                        topLeadingRadius: 0, bottomLeadingRadius: 0,
                        bottomTrailingRadius: 20,
                        topTrailingRadius: 20))
                    .shadow(color: .black.opacity(0.3),
                            radius: 18, x: 6)
                    .offset(x: shown ? 0 : -(panelWidth + 24))
                    .gesture(
                        DragGesture(minimumDistance: 32)
                            .onEnded { value in
                                if value.translation.width < -64,
                                   abs(value.translation.height) < 80 {
                                    close()
                                }
                            })
            }
            .ignoresSafeArea()
        }
        .onAppear {
            withAnimation(.easeOut(duration: 0.28)) { shown = true }
        }
    }

    private func close() {
        withAnimation(.easeIn(duration: 0.22)) { shown = false }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.22) {
            isPresented = false
        }
    }
}

/// Web bot activity view: chats grouped by phase
/// (等你回答 / 运行中 / 空闲 / 状态未知), 16 per page.
struct BotActivityView: View {
    let client: APIClient
    let host: Host
    let group: PaneListView.BotGroup
    let statuses: [String: PaneStatus]
    let topics: [String: String]
    let onSelect: (Pane) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var pages: [String: Int] = [:]

    private enum Phase: String, CaseIterable {
        case needs = "等你回答"
        case busy = "运行中"
        case idle = "空闲"
        case unknown = "状态未知"
    }

    private func phase(of pane: Pane) -> Phase {
        switch statuses[pane.id]?.activity {
        case .needsAnswer: return .needs
        case .busy: return .busy
        case .idle: return .idle
        default: return .unknown
        }
    }

    var body: some View {
        NavigationStack {
            List {
                ForEach(Phase.allCases, id: \.self) { phase in
                    let panes = group.panes.filter { self.phase(of: $0) == phase }
                    if !panes.isEmpty {
                        Section {
                            let page = min(pages[phase.rawValue] ?? 0,
                                           max(0, (panes.count - 1) / 16))
                            ForEach(Array(panes.dropFirst(page * 16).prefix(16))) { pane in
                                Button { onSelect(pane) } label: {
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text(pane.customName ?? topics[pane.id]
                                             ?? pane.windowName ?? pane.title ?? pane.id)
                                            .font(.subheadline).lineLimit(1)
                                        if phase == .needs,
                                           let question = statuses[pane.id]?.prompt?.title,
                                           !question.isEmpty {
                                            Text(question).font(.caption)
                                                .foregroundStyle(.orange).lineLimit(1)
                                        }
                                    }
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                                .listRowInsets(EdgeInsets(top: 2, leading: 12,
                                                          bottom: 2, trailing: 12))
                            }
                            if panes.count > 16 {
                                HStack {
                                    Button("上一页") {
                                        pages[phase.rawValue] = max(0, page - 1)
                                    }
                                    .disabled(page == 0)
                                    Spacer()
                                    Text("\(page + 1) / \((panes.count + 15) / 16)")
                                        .font(.caption).foregroundStyle(.secondary)
                                    Spacer()
                                    Button("下一页") {
                                        pages[phase.rawValue] = page + 1
                                    }
                                    .disabled((page + 1) * 16 >= panes.count)
                                }
                                .font(.caption)
                            }
                        } header: {
                            HStack {
                                Text(phase.rawValue)
                                Spacer()
                                Text("\(panes.count)")
                                    .font(.caption2.monospaced())
                                    .foregroundStyle(.tertiary)
                            }
                        }
                    }
                }
                if group.panes.isEmpty {
                    Text("还没有 Chat").foregroundStyle(.secondary)
                }
            }
            .listStyle(.plain)
            .navigationTitle("\(group.label) · \(host.displayName)")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("关闭") { dismiss() }
                }
            }
        }
    }
}
