"""Static contract for iOS workspace tabs (0.225.0, #413).

One accessible Web-style toggle immediately left of the
handoff button folds the workspace tab strip, which sits
below the pane toolbar/title row in both orientations
(the chevron handle below the old landscape-only strip is
gone). Strip and sidebar chips share one oldest->newest
order (recent rightmost, cap 10); only user activation
updates recency (never onAppear); one shared serialized
sync owner sends stable-key intents in order, retains
failures for retry, acknowledges only the submitted
batch, replays later intents, accepts empty membership,
and distinguishes first-run seed from an authoritative
clear; no new polling. DSH chats
render no toggle/strip: their sessions are not pane tabs.

SwiftUI cannot run on the Linux regression host, so this
pins the wiring textually; the pure ordering rules execute
in clients/ios/Tests/main.swift.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROOT_VIEW = ROOT / "clients/ios/TmuxWeb/Views/RootView.swift"
SHARED = ROOT / "clients/ios/TmuxWeb/Views/ChatSharedUI.swift"
DSH = ROOT / "clients/ios/TmuxWeb/Views/DSHChatView.swift"
LOGIC = ROOT / "clients/ios/TmuxWeb/WorkspaceTabsLogic.swift"
CASES = ROOT / "clients/ios/Tests/main.swift"


def between(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


class WorkspaceTabsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = ROOT_VIEW.read_text()
        cls.shared = SHARED.read_text()
        cls.dsh = DSH.read_text()
        cls.logic = LOGIC.read_text()
        cls.cases = CASES.read_text()

    def test_no_chevron_handle(self):
        self.assertNotIn("landscapeTabsToggle", self.root)
        self.assertNotIn("landscapeTabsToggle", self.shared)
        self.assertNotIn("removeLandscapeTab", self.root)

    def test_shared_toggle_component(self):
        toggle = between(self.shared,
                         "struct WorkspaceTabsToggleButton",
                         "// MARK: - Composer")
        # One saved key across orientations/rotations.
        self.assertIn('@AppStorage("landscapeTabsHidden")',
                      toggle)
        self.assertIn("landscapeTabsHidden.toggle()", toggle)
        # Web icon: rounded rect + top divider + short
        # vertical divider in the top strip.
        self.assertIn("RoundedRectangle(cornerRadius: 2.5)",
                      toggle)
        self.assertIn("Top divider", toggle)
        self.assertIn("Short vertical", toggle)
        # Accessible name/state mirrors Web aria-expanded.
        self.assertIn('"显示分页栏"', toggle)
        self.assertIn('"隐藏分页栏"', toggle)
        self.assertIn(".accessibilityValue(", toggle)
        self.assertIn(".isSelected", toggle)

    def test_toggle_immediately_left_of_handoff(self):
        immersive = between(self.root,
                            "private var immersiveTopBar",
                            "private var handoffButton")
        self.assertLess(
            immersive.index("WorkspaceTabsToggleButton()"),
            immersive.index("handoffButton"))
        toolbar = between(
            self.root,
            "twCompactItem(placement: .topBarTrailing) {\n"
            "                HStack(spacing: 2) {",
            ".onChange(of: tab)")
        self.assertLess(
            toolbar.index("WorkspaceTabsToggleButton()"),
            toolbar.index("handoffButton"))
        self.assertLess(toolbar.index("handoffButton"),
                        toolbar.index("toolsMenu"))
        # Exactly the two pane top bars render the toggle.
        self.assertEqual(
            self.root.count("WorkspaceTabsToggleButton()"), 2)

    def test_dsh_excluded(self):
        self.assertNotIn("WorkspaceTabsToggleButton", self.dsh)
        self.assertNotIn("WorkspaceTabStrip", self.dsh)

    def test_strip_both_orientations_below_title_row(self):
        main = between(self.root, "private var mainContent",
                       "private func activateWorkspaceTab")
        # No orientation gate on the shell surface.
        self.assertNotIn("geo.size.width > geo.size.height",
                         main)
        self.assertNotIn("GeometryReader", main)
        self.assertIn("workspaceTabIds: tabIds", main)
        self.assertIn("workspaceTabPanesById: tabPaneById",
                      main)
        self.assertNotIn("WorkspaceTabsToggleButton", main)
        body = between(self.root, "struct PaneDetailView",
                       "private var immersiveTopBar")
        # Title row, then strip, then Chat.
        self.assertLess(body.index("immersiveTopBar.zIndex(1)"),
                        body.index("WorkspaceTabStrip("))
        self.assertLess(body.index("WorkspaceTabStrip("),
                        body.index("ChatView("))
        self.assertIn(
            "onOpenWorkspaceTab != nil "
            "&& !workspaceTabIds.isEmpty", body)
        self.assertIn("showsWorkspaceTabs, "
                      "!landscapeTabsHidden", body)
        self.assertIn('@AppStorage("landscapeTabsHidden")',
                      body)

    def test_strip_reveal_only_on_selection_or_expansion(self):
        strip = between(self.root, "struct WorkspaceTabStrip",
                        "struct PaneDetailView")
        self.assertIn("ScrollViewReader", strip)
        self.assertIn(".onAppear { reveal(proxy", strip)
        self.assertIn(".onChange(of: activeId)", strip)
        self.assertIn("proxy.scrollTo(activeId", strip)
        # No scroll on redraw/reorder.
        self.assertNotIn(".onChange(of: tabIds)", strip)
        self.assertIn("revealedActiveId != activeId", strip)
        # Precomputed lookup, no per-row scan.
        self.assertIn("let pane = panesById[paneId]", strip)
        self.assertNotIn(".first", strip)
        self.assertIn("Dictionary(tabPanes.map", self.root)

    def test_sidebar_chips_same_order_and_reveal(self):
        chips = between(self.root, "private var tabStrip",
                        "private enum TabCloseSide")
        self.assertIn("let paneById = Dictionary(", chips)
        self.assertIn("let pane = paneById[paneId]", chips)
        self.assertNotIn("allPanes.first", chips)
        self.assertIn(".onChange(of: activeTabId)", chips)
        self.assertIn(".onChange(of: sidebarVisible)", chips)
        self.assertNotIn(".onChange(of: tabs)", chips)

    def test_pure_logic_and_cases(self):
        self.assertIn("static let cap = 10", self.logic)
        self.assertIn("static func ordered(members: [String],",
                      self.logic)
        self.assertIn("static func visit(", self.logic)
        self.assertIn("static func replaying(", self.logic)
        self.assertIn("enum PendingChange", self.logic)
        self.assertIn("WorkspaceTabsLogic.swift", self.cases)
        for marker in (
                "tabs: A B C visit A -> B C A",
                "tabs: ordered dedupes recent",
                "tabs: ordered filters non-members",
                "tabs: missing members prepend",
                "tabs: visit past cap evicts oldest",
                "tabs: ordered caps at 10",
                "tabs: pending visit/remove replay",
                "tabs sync: delayed request serializes later intent",
                "tabs sync: ack only submitted, later intent replays",
                "tabs sync: A then B delayed still ends C,A,B",
                "tabs sync: duplicate observers send intent once",
                "tabs sync: failed change retained, not acknowledged",
                "tabs sync: retry reuses the stable key",
                "tabs sync: empty membership accepted",
                "tabs sync: authoritative clear sends no seed",
                "tabs sync: first-run seed materializes",
                "tabs sync: seed does not resurrect a clear",
                "tabs sync: delayed load serializes patch",
                "tabs sync: restored pending keeps its key"):
            self.assertIn(marker, self.cases)

    def test_only_user_activation_updates_recency(self):
        self.assertIn(
            "tabs = WorkspaceTabsLogic.visit(tabs, paneId)",
            self.root)
        activate = between(self.root,
                           "private func activateWorkspaceTab",
                           "private func removeWorkspaceTab")
        self.assertIn("WorkspaceTabsLogic.visit(tabIds, paneId)",
                      activate)
        self.assertIn(".enqueue(", activate)
        self.assertIn(".visit(paneId))", activate)
        self.assertNotIn('"visit":', activate)
        remove = between(self.root,
                         "private func removeWorkspaceTab",
                         "private func persistTabIds")
        self.assertIn(".remove([paneId]))", remove)
        self.assertNotIn('"remove":', remove)
        select = between(self.root,
                         "private func select(_ pane: Pane",
                         "private func selectChat")
        self.assertIn("if tabIds.last != pane.id", select)
        self.assertIn(
            "WorkspaceTabsLogic.visit(tabIds, pane.id)", select)
        restore = between(self.root,
                          "private func restoreLastPane",
                          "private func consume")
        self.assertNotIn("recordTab", restore)
        self.assertNotIn("WorkspaceTabsLogic.visit", restore)
        # Appearance alone never records a visit (#413).
        self.assertNotIn("recordTab(pane.id) }", self.root)
        self.assertIn(".onAppear { markSeen(pane.id) }",
                      self.root)

    def test_shared_serialized_sync_owner(self):
        # One owner per profile, shared by every view
        # instance; observers only mirror the list.
        self.assertIn("enum WorkspaceTabsSync", self.root)
        self.assertIn("WorkspaceTabsLogic.SyncOwner(",
                      self.root)
        self.assertIn("final class SyncOwner", self.logic)
        self.assertNotIn("syncTabs(", self.root)
        self.assertNotIn("pendingTabChanges", self.root)
        self.assertNotIn("tabsSyncGeneration", self.root)
        self.assertNotIn("applyServerTabs", self.root)
        self.assertNotIn('note.userInfo?["visit"]', self.root)
        self.assertNotIn('note.userInfo?["remove"]', self.root)
        # Stable key per intent, deduped in the owner;
        # serialized single-flight batches in intent order.
        self.assertIn("struct Intent", self.logic)
        self.assertIn("seenKeys.contains(intent.key)",
                      self.logic)
        self.assertIn("queue.removeFirst(", self.logic)
        self.assertIn("pending: queue.map", self.logic)
        self.assertIn("operationFailed()", self.logic)
        self.assertIn("awaitingRetry", self.logic)
        # Empty membership is valid; seed only until the
        # first successful response.
        self.assertNotIn("!members.isEmpty", self.root)
        self.assertNotIn("!response.tabs.isEmpty", self.logic)
        self.assertIn("seedFlushWanted", self.logic)
        self.assertIn('"workspaceTabsSeeded:" + scope', self.root)
        self.assertIn('"workspaceTabsPending:" + scope', self.root)
        # Applying server order never touches the active
        # conversation: the wiring only persists/mirrors.
        wiring = between(self.root, "enum WorkspaceTabsSync",
                         "struct RootView")
        self.assertIn("onApply:", wiring)
        self.assertNotIn("currentPane", wiring)
        self.assertIn('method: "PATCH"', wiring)
        self.assertIn('"/api/workspace/tabs"', wiring)

    def test_load_once_no_new_polling(self):
        load_aux = between(self.root, "private func loadAux()",
                           "private func load(refresh:")
        self.assertIn("tabSync.loadIfNeeded()", load_aux)
        self.assertIn("tabSync.retryNow()", load_aux)
        self.assertNotIn('"/api/workspace/tabs"', load_aux)
        # PATCH + one-time GET live in the owner wiring;
        # nothing else touches the tabs endpoint.
        self.assertEqual(self.root.count('"/api/workspace/tabs"'), 2)


if __name__ == "__main__":
    unittest.main()
