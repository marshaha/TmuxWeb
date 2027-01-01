"""Static contract: iOS alignment with Web 0.233-0.240.

Pins the API paths/fields and UI wiring for blocked
deliveries, role briefs + Bot-dedicated chats, child-node
harness creation + YOLO, harness restart permission modes,
and the Slack Bridge link-out. Behaviour cases live in
clients/ios/Tests/main.swift (align0240: markers) and run
where a Swift toolchain exists.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IOS = ROOT / "clients/ios/TmuxWeb"


def read(rel):
    path = IOS / rel
    assert path.exists(), f"{path} missing"
    return path.read_text()


class BlockedDeliveryTest(unittest.TestCase):
    def test_decode_and_expand(self):
        logic = read("RoomLogic.swift")
        for marker in ('"blocked_by_seq"', "blockedBySeq",
                       "blockedStillUncertain", "blockedPreview",
                       "isKimiFirstConversation",
                       "等待成员输入框清空"):
            self.assertIn(marker, logic, marker)
        view = read("Views/RoomView.swift")
        for marker in ("RoomBlockedDeliveryRow",
                       "等待核对第", "重试此条", "跳过此条",
                       "未收到才重试。已收到或不再需要时可跳过。",
                       "roomMessagesBySeqs(\n                    id: roomId, seqs: [seq])",
                       "onResolveSeq(blocked",
                       "等待 Kimi 首次对话，可直接分配角色启动。",
                       'Button("分配角色")'):
            self.assertIn(marker, view, marker)
        # Setup system messages render deliveries; plain
        # system notices do not.
        self.assertIn("message.setup == true", view)
        self.assertIn('"setup"', logic)


class RoleBriefBotTest(unittest.TestCase):
    def test_api_fields(self):
        api = read("APIClient+Rooms.swift")
        for marker in ('"expected_bot_id"', '"full_access"',
                       '"child_once"', '"role_prompt"',
                       "/members/brief", '"member_ref"',
                       '"client_msg_id"', '"authorize"',
                       '"dedicated_chat"', '"setup_error"'):
            self.assertIn(marker, api, marker)

    def test_member_fields_and_candidates(self):
        logic = read("RoomLogic.swift")
        for marker in ('"bot_host"', '"bot_id"',
                       '"dedicated_chat"', "mergeCandidates",
                       "joinedBotKeys", "房间专属", "旧会话",
                       "briefPresets", "joinPrompt"):
            self.assertIn(marker, logic, marker)
        view = read("Views/RoomView.swift")
        for marker in ("加入时分配角色", "发送角色和名册",
                       "Bot 使用本房间专属 Chat",
                       "搜索窗格或 Bot", "已加入房间专属 Chat",
                       "RoomBriefSheet", "分配角色给"):
            self.assertIn(marker, view, marker)
        models = read("Models.swift")
        self.assertIn('"bot_name"', models)


class ChildHarnessYoloTest(unittest.TestCase):
    def test_room_launch_options(self):
        logic = read("RoomLogic.swift")
        for marker in ("fullAccessAgents", "childOnceNeeded",
                       "harnessLimitHosts", '"harness_limits"'):
            self.assertIn(marker, logic, marker)
        view = read("Views/RoomView.swift")
        for marker in ("新会话默认完整授权（YOLO）",
                       "仅本次允许在子节点",
                       "聊天室的主机授权列表保持不变",
                       "Bot 专属 Chat（可选）", "新建角色",
                       "创建角色并加入", "房间权限"):
            self.assertIn(marker, view, marker)
        # YOLO default on in both join and create flows.
        self.assertEqual(
            view.count("@State private var fullAccess = true"),
            2)

    def test_harness_restart_modes(self):
        parity = read("APIClient+Parity.swift")
        self.assertIn("harnesses/restart-batch", parity)
        self.assertIn('"full_access"', parity)
        deep = read("Views/AdminDeepView.swift")
        for marker in ("restart-resume", '"full_access"',
                       "默认续聊", "YOLO 完整授权",
                       "不加 YOLO 参数", '"room_warning"'):
            self.assertIn(marker, deep, marker)
        admin = read("Views/AdminView.swift")
        for marker in ("harnessRestartControls", "重启续聊",
                       "全部重启续聊", "accessWarning",
                       "restartSingle"):
            self.assertIn(marker, admin, marker)


class SlackBridgeTest(unittest.TestCase):
    def test_link_out_only(self):
        # Option (a): setup in Web settings only. No native
        # credential entry, no WKWebView cookie injection,
        # no manual Origin, no automatic/manual routes.
        api = read("APIClient+Slack.swift")
        for marker in ('"/api/ext-bots/', '/slack"',
                       '"/test"', '"probe"', '"revision"'):
            self.assertIn(marker, api, marker)
        for banned in ('"/automatic"', '"Origin"',
                       "func connectSlack", "slackInstallURL",
                       "startSlackSetup"):
            self.assertNotIn(banned, api, banned)
        view = read("Views/SlackBridgeView.swift")
        for marker in ("打开 Web 设置 ↗", "webSettingsURL",
                       "发送测试", "断开 Slack",
                       "插件与 Bot → 外部机器人"):
            self.assertIn(marker, view, marker)
        for banned in ("SecureField", "WKWebView",
                       "SlackInstallWebView", "configToken",
                       "botToken", "signingSecret",
                       "后台创建 Slack Bridge", "验证并保存"):
            self.assertNotIn(banned, view, banned)
        logic = read("SlackLogic.swift")
        self.assertIn("webSettingsURL", logic)
        for banned in ("manifestJSON", "isValidConfigToken",
                       "createAppURL", "callbackURL"):
            self.assertNotIn(banned, logic, banned)
        detail = read("Views/ExtBotDetailView.swift")
        self.assertIn("SlackBridgeView", detail)
        self.assertIn("Slack 通信", detail)

    def test_credentials_never_persisted(self):
        for rel in ("SlackLogic.swift", "APIClient+Slack.swift",
                    "Views/SlackBridgeView.swift"):
            src = read(rel)
            for banned in ("UserDefaults", "Keychain",
                           "AppLog", "print("):
                self.assertNotIn(banned, src, f"{rel}: {banned}")
        logic = read("SlackLogic.swift")
        # Status model carries no credential fields.
        status = logic.split("struct SlackStatus")[1].split(
            "fileprivate extension")[0]
        for banned in ("token", "secret", "config"):
            self.assertNotIn(banned, status.lower(), banned)


class Review229Test(unittest.TestCase):
    def test_blocked_row_identity_and_ack(self):
        logic = read("RoomLogic.swift")
        for marker in ("blockedRowKey", "BlockedRowState",
                       "finishResolve", "BriefRetryState"):
            self.assertIn(marker, logic, marker)
        view = read("Views/RoomView.swift")
        for marker in ("blockedRowKey(", "row.retarget",
                       "await onResolveSeq(blocked",
                       "queuedSeq", "briefRetry",
                       "onSetupError", "retryBrief()",
                       "assignRoomBrief"):
            self.assertIn(marker, view, marker)

    def test_expected_bot_id_and_candidate_name(self):
        api = read("APIClient+Rooms.swift")
        self.assertIn('"expected_bot_id": expectedBotId ?? ""',
                      api)
        logic = read("RoomLogic.swift")
        self.assertIn("rows[index].name = profileName", logic)

    def test_harness_choice_binding(self):
        logic = read("HarnessRestartLogic.swift")
        for marker in ("choiceKey", "identitiesChanged",
                       "isCurrent", "fullAccess"):
            self.assertIn(marker, logic, marker)
        admin = read("Views/AdminView.swift")
        for marker in ("accessChoices", "loadedHost",
                       "clearChoices()", "batchTarget",
                       "HarnessRestartLogic.isCurrent"):
            self.assertIn(marker, admin, marker)
        self.assertNotIn("accessByProvider", admin)

    def test_compile_lists_in_sync(self):
        for path in (".github/workflows/ios.yml",
                     "tests/test_ios_focus_logic.py",
                     "tests/test_ios_debug_server.py"):
            text = (ROOT / path).read_text()
            self.assertIn("SlackLogic.swift", text, path)
            self.assertIn("HarnessRestartLogic.swift",
                          text, path)


class BehaviourCasesTest(unittest.TestCase):
    def test_swift_cases_present(self):
        cases = (ROOT / "clients/ios/Tests/main.swift").read_text()
        self.assertGreaterEqual(cases.count("align0240:"), 30)
        focus = (ROOT / "tests/test_ios_focus_logic.py").read_text()
        self.assertIn("SlackLogic.swift", focus)
        self.assertGreaterEqual(cases.count("review229:"), 20)


if __name__ == "__main__":
    unittest.main()
