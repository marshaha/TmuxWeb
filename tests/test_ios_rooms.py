"""Static contract gate for the iOS chatroom （聊天室） surface.

The server rooms API lands in parallel; this test pins the
client wiring that must not rot: GroupMode order （聊天室
right of Bot, i.e. the last case), the explicit listSections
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
    def test_room_is_last_case_right_of_bot(self):
        src = read(ROOT_VIEW)
        m = re.search(r"enum GroupMode: String, CaseIterable \{([^}]*)\}",
                      src)
        self.assertIsNotNone(m, "GroupMode declaration missing")
        cases = re.findall(r'(\w+) = "([^"]+)"', m.group(1))
        self.assertEqual(
            cases,
            [("host", "主机"), ("project", "项目"),
             ("recent", "最近"), ("bot", "Bot"),
             ("room", "聊天室")],
            "GroupMode order/rawValues drifted; 聊天室 must "
            "stay the last case right of Bot (persisted "
            "rawValue labels)")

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
            '.accessibilityLabel("主机项目最近 Bot 聊天室分组")', src)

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

    def test_rooms_fetch_gated_and_compared(self):
        src = read(ROOT_VIEW)
        # Segment-entry fetch + loadAux gate + Equatable
        # compare before assignment (idle sweep, no render).
        self.assertIn("if groupMode == .room { await loadRooms() }",
                      src)
        self.assertIn("fresh != rooms", src)
        self.assertIn("OfflineCache.cachedRooms()", src)


class CanvasWiringTest(unittest.TestCase):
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
                       '"after_seq"', '"limit"',
                       '"client_msg_id"', '"mentions"',
                       '"reply_to"', '"target"',
                       '"project_name"', '"bot_name"',
                       "OfflineCache.saveRoomsData(data)"):
            self.assertIn(marker, src, marker)
        for method in ("func rooms()", "func createRoom(",
                       "func roomDetail(", "func updateRoom(",
                       "func deleteRoom(", "func addRoomMember(",
                       "func removeRoomMember(",
                       "func roomMessages(",
                       "func sendRoomMessage(",
                       "func createRoomHarness("):
            self.assertIn(method, src, method)

    def test_methods(self):
        src = read(ROOM_API)
        self.assertIn('method: "PATCH"', src)
        self.assertIn('method: "DELETE"', src)
        self.assertGreaterEqual(src.count('method: "POST"'), 5)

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
                       "mention_only",
                       "confirmationDialog",
                       "deleteRoom",
                       "createRoomHarness",
                       "addRoomMember",
                       "removeRoomMember",
                       "ChatComposerModel",
                       "FocusCoverState",
                       ".equatable()"):
            self.assertIn(marker, src, marker)

    def test_poll_only_while_open_and_no_idle_writes(self):
        src = read(ROOM_VIEW)
        # .task lifecycle: polling dies with the surface.
        self.assertIn(".task { await runPoll() }", src)
        self.assertIn("while !Task.isCancelled", src)
        # Merge-nil means no @State write on an idle poll.
        self.assertIn("if let merged = RoomLogic.mergeMessages(",
                      src)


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
        self.assertIn("Bot 右边", doc)


if __name__ == "__main__":
    unittest.main()
