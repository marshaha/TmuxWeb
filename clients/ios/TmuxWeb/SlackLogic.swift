import Foundation

// Slack Bridge (0.238-0.240) models + pure logic. No
// UIKit/SwiftUI imports — exercised standalone in
// clients/ios/Tests/main.swift like RoomLogic.
//
// Wire contract (tmuxweb/bot_slack.py + slack_setup.py,
// Web settings.js openSlack):
//   GET    /api/ext-bots/{name}/slack
//          -> {enabled,team?,channel?,peer?,revision?,
//              authorized_at?,callback_at?,channel_type?,
//              webhook_conflict,recent:[...],probe?,
//              setup?:{id,phase,kind,app,team,channel,
//                      peer,callback,error}}
//   DELETE /api/ext-bots/{name}/slack?revision=
//   POST   /api/ext-bots/{name}/slack/test?revision=&probe=1
//
// Option (a): setup (manual/automatic/install) is Web
// settings only. Native never sees a credential: the
// status payload carries none and no native surface
// accepts one.

struct SlackRecentPost: Decodable, Equatable, Hashable,
                        Identifiable {
    var id: String
    var state: String?
    var error: String?
    var created: Double?
    var answered: Double?
    var handoff: String?

    enum CodingKeys: String, CodingKey {
        case id, state, error, created, answered, handoff
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.slackString(forKey: .id) ?? ""
        state = c.slackString(forKey: .state)
        error = c.slackString(forKey: .error)
        created = c.slackDouble(forKey: .created)
        answered = c.slackDouble(forKey: .answered)
        handoff = c.slackString(forKey: .handoff)
    }
}

struct SlackProbe: Decodable, Equatable, Hashable {
    var id: String?
    var state: String?
    var error: String?
    var matchedAt: Double?

    enum CodingKeys: String, CodingKey {
        case id, state, error
        case matchedAt = "matched_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.slackString(forKey: .id)
        state = c.slackString(forKey: .state)
        error = c.slackString(forKey: .error)
        matchedAt = c.slackDouble(forKey: .matchedAt)
    }
}

/// Background-create job (0.240). `id` is the public setup
/// id echoed back on lookup/confirm/cancel; no credential
/// field exists here by design.
struct SlackSetup: Decodable, Equatable, Hashable {
    var id: String
    var phase: String
    var kind: String?
    var app: String?
    var team: String?
    var channel: String?
    var peer: String?
    var callback: Bool?
    var error: String?

    enum CodingKeys: String, CodingKey {
        case id, phase, kind, app, team, channel, peer
        case callback, error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.slackString(forKey: .id) ?? ""
        phase = c.slackString(forKey: .phase) ?? ""
        kind = c.slackString(forKey: .kind)
        app = c.slackString(forKey: .app)
        team = c.slackString(forKey: .team)
        channel = c.slackString(forKey: .channel)
        peer = c.slackString(forKey: .peer)
        callback = c.slackBool(forKey: .callback)
        error = c.slackString(forKey: .error)
    }
}

struct SlackStatus: Decodable, Equatable {
    var enabled: Bool
    var team: String?
    var channel: String?
    var peer: String?
    var revision: String?
    var authorizedAt: Double?
    var callbackAt: Double?
    var channelType: String?
    var webhookConflict: Bool
    var recent: [SlackRecentPost]
    var probe: SlackProbe?
    var setup: SlackSetup?

    enum CodingKeys: String, CodingKey {
        case enabled, team, channel, peer, revision
        case authorizedAt = "authorized_at"
        case callbackAt = "callback_at"
        case channelType = "channel_type"
        case webhookConflict = "webhook_conflict"
        case recent, probe, setup
    }

    init(enabled: Bool = false, team: String? = nil,
         channel: String? = nil, peer: String? = nil,
         revision: String? = nil,
         authorizedAt: Double? = nil,
         callbackAt: Double? = nil,
         channelType: String? = nil,
         webhookConflict: Bool = false,
         recent: [SlackRecentPost] = [],
         probe: SlackProbe? = nil,
         setup: SlackSetup? = nil) {
        self.enabled = enabled
        self.team = team
        self.channel = channel
        self.peer = peer
        self.revision = revision
        self.authorizedAt = authorizedAt
        self.callbackAt = callbackAt
        self.channelType = channelType
        self.webhookConflict = webhookConflict
        self.recent = recent
        self.probe = probe
        self.setup = setup
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        enabled = c.slackBool(forKey: .enabled) ?? false
        team = c.slackString(forKey: .team)
        channel = c.slackString(forKey: .channel)
        peer = c.slackString(forKey: .peer)
        revision = c.slackString(forKey: .revision)
        authorizedAt = c.slackDouble(forKey: .authorizedAt)
        callbackAt = c.slackDouble(forKey: .callbackAt)
        channelType = c.slackString(forKey: .channelType)
        webhookConflict =
            c.slackBool(forKey: .webhookConflict) ?? false
        recent = (try? c.decode([SlackRecentPost].self,
                                forKey: .recent)) ?? []
        probe = try? c.decode(SlackProbe.self, forKey: .probe)
        setup = try? c.decode(SlackSetup.self, forKey: .setup)
    }
}

fileprivate extension KeyedDecodingContainer {
    func slackString(forKey key: Key) -> String? {
        if let s = try? decode(String.self, forKey: key) {
            return s.isEmpty ? nil : s
        }
        if let n = try? decode(Int.self, forKey: key) {
            return String(n)
        }
        return nil
    }

    func slackBool(forKey key: Key) -> Bool? {
        if let b = try? decode(Bool.self, forKey: key) {
            return b
        }
        if let n = try? decode(Double.self, forKey: key) {
            return n != 0
        }
        return nil
    }

    func slackDouble(forKey key: Key) -> Double? {
        if let d = try? decode(Double.self, forKey: key) {
            return d.isFinite ? d : nil
        }
        if let s = try? decode(String.self, forKey: key),
           let d = Double(s), d.isFinite {
            return d
        }
        return nil
    }
}

enum SlackLogic {
    /// HTTPS origin of the configured server, or nil when
    /// it is not an HTTPS address Slack could call back.
    static func httpsOrigin(_ baseURL: URL) -> String? {
        guard baseURL.scheme?.lowercased() == "https",
              let host = baseURL.host, !host.isEmpty
        else { return nil }
        var origin = "https://" + host.lowercased()
        if let port = baseURL.port, port != 443 {
            origin += ":\(port)"
        }
        return origin
    }

    /// Verified Web settings entry for link-out setup:
    /// the console opens settings on ?settings=1 (and
    /// strips the parameter). Nil unless the server is on
    /// an HTTPS origin — never carries cookies, tokens or
    /// secret parameters.
    static func webSettingsURL(_ baseURL: URL) -> URL? {
        httpsOrigin(baseURL).flatMap {
            URL(string: $0 + "/?settings=1")
        }
    }

    // MARK: - status presentation (Web paint)

    struct Checks: Equatable {
        var auth: String
        var callback: String
        var post: String
        var reply: String
    }

    static func checks(_ status: SlackStatus) -> Checks {
        let probe = status.probe
        let post: String
        switch probe?.state {
        case "posted": post = "已发布"
        case "queued": post = "已排队"
        case "sending": post = "发送中"
        case "failed": post = "发布失败"
        default: post = "待测试"
        }
        let reply: String
        if (probe?.matchedAt ?? 0) > 0 {
            reply = "已答复"
        } else if probe?.state == "posted" {
            reply = "等待答复"
        } else {
            reply = "待测试"
        }
        if let setup = status.setup {
            return Checks(
                auth: setup.team != nil ? "已授权" : "待授权",
                callback: setup.callback == true
                    ? "已响应验证" : "待验证",
                post: post, reply: reply)
        }
        return Checks(
            auth: status.enabled ? "已验证" : "待授权",
            callback: (status.callbackAt ?? 0) > 0
                ? "已响应验证" : "待验证",
            post: post, reply: reply)
    }

    /// Background-create phase hint (Web automatic()).
    static func phaseHint(botName: String,
                          setup: SlackSetup) -> String {
        let hint: String
        switch setup.phase {
        case "creating":
            hint = "正在创建应用并配置签名回调…"
        case "failed":
            hint = "请先在 Slack 应用页检查创建结果，"
                + "以免重复创建。可在 Web 设置中取消，"
                + "再手动接入已有应用。"
        case "install":
            hint = "已创建应用。请在 Web 设置中前往 Slack "
                + "授权安装，完成后返回本页刷新。"
        case "exchanging":
            hint = "正在验证 Slack 授权…"
        case "channel":
            hint = "请邀请 tw-" + botName
                + " 和目标成员加入专用频道，"
                + "再在 Web 设置中粘贴该成员的"
                + "一条顶层消息链接。"
        case "lookup":
            hint = "正在识别目标…"
        case "confirm":
            hint = "请在 Web 设置中核对目标并确认启用。"
        case "saving":
            hint = "正在验证并启用…"
        default:
            hint = setup.phase
        }
        return [setup.app, setup.error, hint]
            .compactMap { $0 }
            .filter { !$0.isEmpty }
            .joined(separator: " · ")
    }

    /// Phases the client polls while the job runs
    /// server-side (Web schedule: install slower).
    static func pollDelay(phase: String?) -> Double? {
        switch phase {
        case "creating", "exchanging", "saving", "lookup":
            return 1.4
        case "install":
            return 3.5
        default:
            return nil
        }
    }

    /// Confirm-target line shown before enabling forwarding.
    static func targetLine(botName: String,
                           setup: SlackSetup) -> String? {
        guard setup.phase == "confirm",
              let team = setup.team,
              let channel = setup.channel,
              let peer = setup.peer else { return nil }
        return "ext:" + botName + " → " + team + " / "
            + channel + " / " + peer
            + "。频道成员可见后续主聊消息。"
    }

    /// Human failure text for a probe/recent error code.
    static func failureText(_ code: String) -> String {
        switch code {
        case "not_in_channel": return "请邀请桥接应用加入频道"
        case "channel_not_found":
            return "请检查频道 ID 和成员资格"
        case "missing_scope": return "请核对权限并重新安装应用"
        case "invalid_auth": return "请更新 Bot Token"
        case "rate_limited": return "Slack 限流，请稍后重试"
        case "transport_uncertain":
            return "发布结果未知，请先查看频道"
        default: return code
        }
    }

    static func recentLine(_ row: SlackRecentPost) -> String {
        let state: String
        if (row.answered ?? 0) > 0 {
            state = row.handoff == "failed"
                ? "已答复，转发失败" : "已答复"
        } else {
            switch row.state {
            case "posted": state = "已发布"
            case "queued": state = "排队中"
            case "sending": state = "发送中"
            case "uncertain": state = "发送结果未知"
            case "failed": state = "失败"
            case "fallback": state = "回到信箱"
            default: state = row.state ?? ""
            }
        }
        var line = row.id + " · " + state
        if let error = row.error, !error.isEmpty {
            line += " · " + failureText(error)
        }
        return line
    }

    static func probeLine(_ status: SlackStatus) -> String {
        guard let probe = status.probe else {
            return status.enabled
                ? "仅已保存的频道会收到测试。"
                : "请先完成连接。"
        }
        let id = probe.id ?? ""
        if (probe.matchedAt ?? 0) > 0 {
            return "测试 " + id + " · 已收到指定成员的原线程答复"
        }
        if let error = probe.error, !error.isEmpty {
            return "测试 " + id + " · " + failureText(error)
        }
        if probe.state == "posted" {
            return "测试 " + id
                + " · 尚未收到原线程答复，"
                + "请检查事件订阅和目标成员 ID"
        }
        return "测试 " + id + " · 请稍后刷新状态"
    }

    static let webhookWarning =
        "此机器人已配置通用 Webhook，无法同时启用 Slack。"
        + "原设置保持不变。"
}
