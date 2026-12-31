"""Static contract gate for the iOS chatroom （聊天室） surface.

The server rooms API lands in parallel; this test pins the
client wiring that must not rot: GroupMode order
（主机|项目|Bot|聊天室|最近， matching Web), the explicit listSections
.room branch (never falling through into the project tree),
the API surface spellings, the spliced-canvas wiring
(currentRoom mutually exclusive with pane/chat, cold-start
restore), and the pure merge/mention logic cases. Where a
Swift toolchain exists (macOS CI, #614) the standalone cases
execute via test_ios_focus_logic's swiftc list; elsewhere
this still fails if the wiring disappears.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IOS = ROOT / "clients/ios/TmuxWeb"
ROOT_VIEW = IOS / "Views/RootView.swift"
ROOM_VIEW = IOS / "Views/RoomView.swift"
ROOM_API = IOS / "APIClient+Rooms.swift"
ROOM_LOGIC = IOS / "RoomLogic.swift"


def read(path):
    assert path.exists(), f"{path} missing"
    return path.read_text()


class GroupModeOrderTest(unittest.TestCase):
    def test_room_between_bot_and_recent(self):
        src = read(ROOT_VIEW)
        m = re.search(r"enum GroupMode: String, CaseIterable \{([^}]*)\}",
                      src)
        self.assertIsNotNone(m, "GroupMode declaration missing")
        cases = re.findall(r'(\w+) = "([^"]+)"', m.group(1))
        self.assertEqual(
            cases,
            [("host", "主机"), ("project", "项目"),
             ("bot", "Bot"), ("room", "聊天室"),
             ("recent", "最近")],
            "GroupMode order drifted; must match Web "
            "Host|Project|Bot|聊天室|Recent with persisted "
            "rawValue labels unchanged")

    def test_list_sections_explicit_room_branch(self):
        src = read(ROOT_VIEW)
        start = src.index("private var listSections")
        body = src[start:src.index("private var paneList", start)]
        self.assertIn("if groupMode == .room {", body)
        self.assertIn("roomSection", body)
        # The room branch must precede the project fallthrough.
        self.assertLess(body.index("groupMode == .room"),
                        body.index("projectSections"))

    def test_bottom_bar_accessibility_label(self):
        src = read(ROOT_VIEW)
        self.assertIn(
            '.accessibilityLabel("主机项目 Bot 聊天室最近分组")', src)

    def test_room_section_reuses_sidebar_primitives(self):
        src = read(ROOT_VIEW)
        for marker in ('collapseHeader(key: "rooms", title: "聊天室"',
                       'cappedCount(key: "rooms"',
                       'moreRowsButton(key: "rooms"',
                       '"room:\\(room.id)"',
                       '"room-row-" + room.id',
                       "func openRoom(_ room: Room)",
                       "func createRoom()",
                       "showNewRoom"):
            self.assertIn(marker, src, marker)

    def test_token_users_cannot_restore_cached_owner_rooms(self):
        src = read(ROOT_VIEW)
        restore = src.split('if lastSurfaceKind == "room",', 1)[1]
        self.assertIn("guard !client.config.usesToken", restore.split("OfflineCache.cachedRooms()", 1)[0])
        section = src.split("private var roomSection:", 1)[1].split("private func roomRow", 1)[0]
        for token in ("client.config.usesToken ? [] : filteredRooms", "改用密码登录",
                      ".disabled(client.config.usesToken)"):
            self.assertIn(token, section)

    def test_rooms_fetch_gated_and_compared(self):
        src = read(ROOT_VIEW)
        # Segment-entry fetch + loadAux gate + Equatable
        # compare before assignment (idle sweep, no render).
        self.assertIn("if groupMode == .room { await loadRooms() }",
                      src)
        self.assertIn("fresh != rooms", src)
        self.assertIn("OfflineCache.cachedRooms()", src)


class CanvasWiringTest(unittest.TestCase):
    def test_room_and_tab_drawer_initializer(self):
        src = read(ROOT_VIEW).split("struct PaneListView: View", 1)[1]
        init = src.split("init(client: APIClient,", 1)[1].split("\n    }", 1)[0]
        for arg in ("embeddedCurrentRoom", "onSelectRoomEmbedded"):
            self.assertIn(arg + ":", init)
            self.assertIn(f"self.{arg} = {arg}", init)
        self.assertIn("WorkspaceTabsSync.cachedTabs(for: client)", init)

    def test_current_room_surface(self):
        src = read(ROOT_VIEW)
        for marker in ("@State private var currentRoom: Room?",
                       "else if let room = currentRoom {",
                       "RoomChatView(api: client, room: room,",
                       "canvasEmbedded: true",
                       "func selectRoom(_ room: Room)",
                       'lastSurfaceKind = "room"',
                       "lastOpenedRoomId",
                       "onSelectRoom: { selectRoom($0) }",
                       "embeddedCurrentRoom: currentRoom",
                       "onSelectRoomEmbedded: onSelectRoom"):
            self.assertIn(marker, src, marker)

    def test_surfaces_mutually_exclusive(self):
        src = read(ROOT_VIEW)
        for fn in ("func select(_ pane: Pane",
                   "func selectChat(_ session: DSHSession)",
                   "func selectRoom(_ room: Room)"):
            start = src.index(fn)
            body = src[start:start + 700]
            others = [name for name in
                      ("currentPane = nil", "currentChat = nil",
                       "currentRoom = nil")
                      if name in body]
            self.assertEqual(
                len(others), 2,
                f"{fn} must clear the other two surfaces")

    def test_cold_start_restores_room(self):
        src = read(ROOT_VIEW)
        start = src.index("func restoreLastPane()")
        body = src[start:start + 2600]
        self.assertIn('lastSurfaceKind == "room"', body)
        self.assertIn("client.rooms()", body)
        self.assertIn("currentRoom = room", body)


class RoomAPISurfaceTest(unittest.TestCase):
    def test_endpoints(self):
        src = read(ROOM_API)
        for marker in ('"/api/rooms"',
                       '"/api/rooms/\\(roomSegment(id))"',
                       '"/api/rooms/\\(roomSegment(id))/members"',
                       '"/api/rooms/\\(roomSegment(id))/members/remove"',
                       '"/api/rooms/\\(roomSegment(id))/messages"',
                       '"/api/rooms/\\(roomSegment(id))/create-harness"',
                       '"/api/rooms/\\(roomSegment(id))/pause"',
                       '/deliveries/\\(seq)"',
                       '"/\\(roomSegment(memberRef))/resolve"',
                       '"/api/rooms/\\(roomSegment(id))/grants"',
                       '"/api/rooms/\\(roomSegment(id))/access"',
                       '"/api/rooms/\\(roomSegment(id))/uploads/\\(uploadToken)"',
                       '"/api/rooms/\\(roomSegment(id))/files"',
                       '"/api/rooms/\\(roomSegment(id))/avatar"',
                       '"active_only"', '"replace"', '"file_ids"',
                       '"offset"', '"total"', '"download"',
                       '"after_seq"', '"limit"',
                       '"client_msg_id"', '"mentions"',
                       '"reply_to"', '"target"',
                       '"paused"', '"action"', '"member_ref"',
                       '"project_name"', '"bot_name"',
                       '"bot_id"', '"idempotency_key"',
                       '"ops"', '"latest"', '"seqs"',
                       '"before_seq"', "/members/role",
                       "OfflineCache.saveRoomsData(data)"):
            self.assertIn(marker, src, marker)
        for method in ("func rooms()", "func createRoom(",
                       "func roomDetail(", "func updateRoom(",
                       "func deleteRoom(", "func addRoomMember(",
                       "func removeRoomMember(",
                       "func roomMessages(",
                       "func sendRoomMessage(",
                       "func createRoomHarness(",
                       "func pauseRoom(",
                       "func resolveRoomDelivery(",
                       "func updateRoomAccess(",
                       "func uploadRoomFile(",
                       "func roomFileData(",
                       "func downloadRoomFile(",
                       "func setRoomAvatar(",
                       "func roomGrants(",
                       "func revokeRoomGrant(",
                       "func setRoomMemberRole(",
                       "func roomLatestMessages(",
                       "func roomMessagesBySeqs(",
                       "func roomMessagesBefore("):
            self.assertIn(method, src, method)

    def test_methods(self):
        src = read(ROOM_API)
        self.assertIn('method: "PATCH"', src)
        self.assertGreaterEqual(src.count('method: "DELETE"'), 2)
        self.assertGreaterEqual(src.count('method: "POST"'), 8)

    def test_offline_cache_rooms_slot(self):
        src = read(IOS / "OfflineCache.swift")
        for marker in ('static let roomsKey = "rooms"',
                       "func saveRoomsData(",
                       "func cachedRooms()"):
            self.assertIn(marker, src, marker)


class RoomViewTest(unittest.TestCase):
    def test_group_surface_pieces(self):
        src = read(ROOM_VIEW)
        for marker in ("struct RoomChatView",
                       "struct RoomMembersView",
                       "struct RoomAddMemberView",
                       "struct RoomCreateHarnessView",
                       "struct RoomSettingsView",
                       "RoomLogic.mergeMessages",
                       "RoomLogic.mentions",
                       "client_msg_id",
                       "afterSeq: cursor",
                       "roomLatestMessages",
                       "roomMessagesBySeqs",
                       "advanceCursor",
                       "unsettledSeqs",
                       "RoomDraftStore",
                       "setRoomMemberRole",
                       "selectAccessTarget",
                       "grantAccess",
                       "updateAccess",
                       "uploadRoomFile",
                       "translateRoom",
                       "AvatarPickerView",
                       "聊天室附件目录",
                       "重新检查",
                       "去授权",
                       "打开 Chat",
                       "create_harness",
                       "idempotencyKey",
                       "confirmationDialog",
                       "deleteRoom",
                       "createRoomHarness",
                       "addRoomMember",
                       "removeRoomMember",
                       "ChatComposerModel",
                       "FocusCoverState",
                       ".equatable()",
                       # #413 revision: pause banner, delivery
                       # status + owner resolve, grants,
                       # explicit-mention composer.
                       "pausedBanner", "setPaused(false)",
                       "agentPaused", "deliveryLabel",
                       "onResolve", "updateRoomAccess",
                       "roomGrants", "revokeRoomGrant",
                       "@成员唤醒，无 @ 为静默记录",
                       "@all", "room.caps"):
            self.assertIn(marker, src, marker)

    def test_no_mention_only_switch(self):
        src = read(ROOM_VIEW)
        self.assertNotIn('Toggle("仅 @ 时唤醒', src)
        self.assertNotIn("每条唤醒全体", src)
        self.assertNotIn("每条消息唤醒全体", src)
        self.assertIn("服务端强制，不可关闭", src)
        root = read(ROOT_VIEW)
        # Room view identity is account-scoped, never the
        # bare room id (#413 item 2).
        self.assertNotIn(".id(room.id)", root)
        self.assertEqual(root.count("RoomLogic.roomScope("), 2)

    def test_poll_only_while_open_and_no_idle_writes(self):
        src = read(ROOM_VIEW)
        # .task lifecycle: polling dies with the surface.
        self.assertIn(".task { await runPoll() }", src)
        self.assertIn("while !Task.isCancelled", src)
        # Merge-nil means no @State write on an idle poll.
        self.assertIn("if let merged = RoomLogic.mergeMessages(",
                      src)


class ManagedAccessAndAlignTest(unittest.TestCase):
    def test_no_manual_grant_or_token_surface(self):
        for path in (ROOM_API, ROOM_VIEW, ROOM_LOGIC):
            src = read(path)
            self.assertNotIn("issueRoomGrant", src, str(path))
            self.assertNotIn("TMUXWEB_ROOM_GRANT", src, str(path))
            self.assertNotIn("issuedToken", src, str(path))
        # The only /grants POST spelling left would be the
        # manual legacy route; managed access is /access.
        self.assertNotIn('"/grants",\n            method: "POST"',
                         read(ROOM_API))

    def test_roster_retires_departed_members(self):
        logic = read(ROOM_LOGIC)
        for marker in ("isDeparted", "func roster(",
                       '"left", "removed"'):
            self.assertIn(marker, logic, marker)
        view = read(ROOM_VIEW)
        for marker in ("RoomLogic.roster(detail.members)",
                       "detailRevision", "reloadRevision",
                       "RoomLogic.roster(members)",
                       "displayMode: .always"):
            self.assertIn(marker, view, marker)
        bots = read(IOS / "Views/BotsView.swift")
        self.assertIn("loadGeneration", bots)
        self.assertIn("catalog.bots.removeAll", bots)

    def test_bot_avatar_and_room_translation(self):
        bots_api = read(IOS / "APIClient+Bots.swift")
        self.assertIn("func setBotAvatar(", bots_api)
        self.assertIn("/bots/", bots_api)
        self.assertIn("/avatar", bots_api)
        bots_view = read(IOS / "Views/BotsView.swift")
        self.assertIn("struct AvatarPickerView", bots_view)
        self.assertIn("setBotAvatar", bots_view)
        store = read(IOS / "TranslationStore.swift")
        self.assertIn("func translateRoom(", store)
        self.assertIn('"room:\\(roomId)"', store)
        root = read(ROOT_VIEW)
        self.assertIn("onOpenMemberChat", root)


class Phase1CandidatesTest(unittest.TestCase):
    def test_candidates_are_live_panes_only(self):
        src = read(ROOM_VIEW)
        # No catalog-bot / ext-bot candidates, no bot:<host>/<id>
        # target spelling anywhere in the room surface.
        self.assertNotIn("botTarget", src)
        self.assertNotIn("botTarget", read(ROOM_LOGIC))
        self.assertNotIn("filteredBots", src)
        for marker in ('!$0.id.hasPrefix("muse:")',
                       '!$0.id.hasPrefix("dsh:")',
                       "isMuseChatHost",
                       "RoomLogic.paneTarget("):
            self.assertIn(marker, src, marker)

    def test_share_surface_has_no_room_entry(self):
        for name in ("ShareGuestView.swift", "SharesView.swift"):
            src = read(IOS / "Views" / name)
            self.assertNotIn("RoomChatView", src, name)
            self.assertNotIn("/api/rooms", src, name)


class RoomLogicTest(unittest.TestCase):
    def test_logic_is_pure(self):
        src = read(ROOM_LOGIC)
        self.assertNotIn("import UIKit", src)
        self.assertNotIn("import SwiftUI", src)
        for name in ("struct Room:", "struct RoomMember:",
                     "struct RoomMessage:", "enum RoomLogic",
                     "mergeMessages", "messageRowCap"):
            self.assertIn(name, src, name)

    def test_cases_and_swiftc_lists(self):
        cases = read(ROOT / "clients/ios/Tests/main.swift")
        for marker in ("room: merge dedupes and sorts by seq",
                       "room: re-polled overlap is nil",
                       "room: mention by member_ref",
                       "room: @all is a whole-token mention",
                       "room: delivery label aggregates states",
                       "room: submitted renders as 已提交, not waiting",
                       "room: @%40 cannot wake %4, exact tokens only",
                       "room: cursor advances only across contiguous seqs",
                       "room: history over 500 caps to the newest 500",
                       "room: capabilities gate owner actions, agent room too",
                       "room: bare room defaults to explicit-mention wake",
                       "RoomLogic.swift"):
            self.assertIn(marker, cases, marker)
        for path in ("tests/test_ios_focus_logic.py",
                     "tests/test_ios_debug_server.py",
                     ".github/workflows/ios.yml"):
            self.assertIn("RoomLogic.swift", read(ROOT / path),
                          f"{path} swiftc list missing RoomLogic")

    def test_sidebar_parity_doc(self):
        doc = read(ROOT / "clients/ios/SIDEBAR_PARITY.md")
        self.assertIn("## 聊天室", doc)
        self.assertIn("Bot 与最近之间", doc)


class Review413Items234Test(unittest.TestCase):
    """#413 letter items 2/3/4: account isolation + send
    races, submitted-receipt refresh, attachment integrity
    and file-based import."""

    def test_scope_claims_and_cleanup(self):
        view = read(ROOM_VIEW)
        for marker in ("RoomLogic.roomScope(",
                       "RoomScopeStore.claim(scope)",
                       "RoomScopeStore.retire(scope",
                       "isClaimCurrent",
                       "isEpochCurrent",
                       "RoomDraftStore.drafts[scope]",
                       "RoomAttachmentDraftStore.byScope[scope]",
                       "clearScope(scopeKey)"):
            self.assertIn(marker, view, marker)
        # No bare room-id keying anywhere in the surface.
        self.assertNotIn("drafts[room.id]", view)
        self.assertNotIn("byRoom[room.id]", view)
        app = read(IOS / "App.swift")
        self.assertIn("RoomScopeStore.clearAll()", app)
        self.assertIn("RoomScopeStore.clearProfile(", app)

    def test_send_intent_and_upload_attempts(self):
        view = read(ROOM_VIEW)
        for marker in ("RoomLogic.SendIntent",
                       "RoomScopeStore.intents[scope]",
                       "shouldClearDraft",
                       "shouldClearReply",
                       "replyRevision",
                       "UploadAttemptGate",
                       "uploadGate.finish(item.id, attempt)",
                       "maxConcurrentUploads",
                       "watchIntent"):
            self.assertIn(marker, view, marker)
        # The unconditional attachment-only clear is gone.
        self.assertNotIn('|| text == "附件"', view)

    def test_retry_preserves_snapshot_and_reappearance_reconciles(self):
        view = read(ROOM_VIEW)
        retry = view.split("private func retryFailed(", 1)[1].split("private func ", 1)[0]
        self.assertIn("deliver(failed)", retry)
        self.assertNotIn("composer.draft", retry)
        self.assertNotIn("replyRevision =", retry)
        appear = view.split("private func appear()", 1)[1].split("private func disappear()", 1)[0]
        self.assertIn("composer.draft = RoomDraftStore.drafts[scope]", appear)
        self.assertIn("RoomAttachmentDraftStore.byScope[scope] ?? []", appear)
        self.assertIn("clearSentReply(completed)", appear)
        self.assertIn("inFlight = entry?.failed == false ? entry?.intent : nil", appear)
        self.assertIn("failedSend = entry?.failed == true ? entry?.intent : nil", appear)

    def test_receipt_tracking_and_initial_retry(self):
        view = read(ROOM_VIEW)
        for marker in ("SubmittedReceiptTracker",
                       "receiptTracker.dueSeqs",
                       "receiptTracker.markPolled",
                       "PollCoalescer",
                       "initialLoadBackoff",
                       "roomLatestMessages"):
            self.assertIn(marker, view, marker)
        logic = read(ROOM_LOGIC)
        for marker in ("struct SubmittedReceiptTracker",
                       "needsReceipt", "hasStarted",
                       "struct PollCoalescer"):
            self.assertIn(marker, logic, marker)

    def test_attachment_integrity_and_file_import(self):
        api = read(ROOM_API)
        for marker in ("validateReceipt",
                       "isValidRoomFileId",
                       "roomFileSHA256",
                       "fileURL: URL",
                       "downloadMatchesMetadata",
                       "sendableFileIds",
                       "import CryptoKit",
                       "replace` is the set of active"):
            self.assertIn(marker, api, marker)
        view = read(ROOM_VIEW)
        for marker in ("FileRepresentation(contentType: .movie",
                       "FileRepresentation(contentType: .image",
                       "RoomTempFiles.importFiles",
                       "expected: file"):
            self.assertIn(marker, view, marker)
        # No whole-Data photo/video load or UI-path file read.
        self.assertNotIn("loadTransferable(type: Data.self)",
                         view)
        self.assertNotIn("Data(contentsOf: item.fileURL)",
                         view)
        self.assertNotIn("onAttachData", view)

    def test_swift_cases_present(self):
        cases = read(ROOT / "clients/ios/Tests/main.swift")
        for marker in (
                "room scope: profile+canonical server+room",
                "room intent: delayed ACK keeps new draft",
                "room intent: same-key retry",
                "room upload: stale finish never clears",
                "room poll: overlapping polls coalesce",
                "room load: initial retry backoff capped",
                "room receipt: started_at stops tracking",
                "room receipt: old submitted rows not tracked",
                "room attachment: receipt id/size/sha",
                "room attachment: invalid ids never sent",
                "room attachment: empty ok, oversized"):
            self.assertIn(marker, cases, marker)


if __name__ == "__main__":
    unittest.main()
