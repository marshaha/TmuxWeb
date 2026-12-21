import Foundation

// Session sleep (0.95/0.98) + conversation snapshots (0.97),
// ported from the web hosts page panels.
//   GET  /api/hibernation                  sleep report
//   GET  /api/panes/{id}/hibernation       read-only diagnosis
//   POST /api/hosts/{host}/snapshots       {action, ...}
// All fields tolerant/optional: the server is stringly-typed
// and older servers 404 these routes (callers show the error).

struct SleepReport: Decodable {
    var enabled: Bool?
    var running: Bool?
    var idleSeconds: Int?
    var managed: Int?
    var asleep: Int?
    var panes: [SleepPaneRow]?
    var events: [SleepEventRow]?
    var lastScan: Double?
    var lastError: Double?
    var storageError: Bool?

    enum CodingKeys: String, CodingKey {
        case enabled, running, managed, asleep, panes, events
        case idleSeconds = "idle_seconds"
        case lastScan = "last_scan"
        case lastError = "last_error"
        case storageError = "storage_error"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        enabled = c.flexibleBool(forKey: .enabled)
        running = c.flexibleBool(forKey: .running)
        idleSeconds = c.flexibleInt(forKey: .idleSeconds)
        managed = c.flexibleInt(forKey: .managed)
        asleep = c.flexibleInt(forKey: .asleep)
        panes = try? c.decode([SleepPaneRow].self, forKey: .panes)
        events = try? c.decode([SleepEventRow].self, forKey: .events)
        lastScan = c.flexibleDouble(forKey: .lastScan)
        lastError = c.flexibleDouble(forKey: .lastError)
        storageError = c.flexibleBool(forKey: .storageError)
    }
}

struct SleepPaneRow: Decodable, Identifiable {
    var id: String
    var provider: String?
    var managed: Bool?
    var idle: Int?
    var checked: Double?
    var reasons: [String]?
    var state: String?
    var number: Int?
    var host: String?

    enum CodingKeys: String, CodingKey {
        case id, provider, managed, idle, checked, reasons, state
        case number, host
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        provider = c.flexibleString(forKey: .provider)
        managed = c.flexibleBool(forKey: .managed)
        idle = c.flexibleInt(forKey: .idle)
        checked = c.flexibleDouble(forKey: .checked)
        reasons = try? c.decode([String].self, forKey: .reasons)
        state = c.flexibleString(forKey: .state)
        number = c.flexibleInt(forKey: .number)
        host = c.flexibleString(forKey: .host)
    }
}

struct SleepEventRow: Decodable, Identifiable {
    var id: String
    var provider: String?
    var state: String?
    var reasons: [String]?
    var at: Double?
    var rssKib: Int?
    var number: Int?
    var host: String?
    var rowId: String { "\(id)-\(at ?? 0)-\(state ?? "")" }

    enum CodingKeys: String, CodingKey {
        case id, provider, state, reasons, at, number, host
        case rssKib = "rss_kib"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        provider = c.flexibleString(forKey: .provider)
        state = c.flexibleString(forKey: .state)
        reasons = try? c.decode([String].self, forKey: .reasons)
        at = c.flexibleDouble(forKey: .at)
        rssKib = c.flexibleInt(forKey: .rssKib)
        number = c.flexibleInt(forKey: .number)
        host = c.flexibleString(forKey: .host)
    }
}

struct SleepDiagnosis: Decodable {
    var managed: Bool?
    var eligible: Bool?
    var candidate: Bool?
    var status: String?
    var reasons: [String]?

    enum CodingKeys: String, CodingKey {
        case managed, eligible, candidate, status, reasons
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        managed = c.flexibleBool(forKey: .managed)
        eligible = c.flexibleBool(forKey: .eligible)
        candidate = c.flexibleBool(forKey: .candidate)
        status = c.flexibleString(forKey: .status)
        reasons = try? c.decode([String].self, forKey: .reasons)
    }
}

/// Web sleepLabels (hosts.html), shared by report + diagnosis.
enum SleepLabels {
    static let table: [String: String] = [
        // 0.104.0-0.105.0 adoption/preflight diagnostics (web
        // hosts sleepLabels), so reasons render as text, not keys.
        "profile_mismatch": "无法核对 Bot 目录或托管版本过旧",
        "kimi_connecting": "未找到 Kimi 活跃登记，请等连接完成后重试",
        "privileged": "无法接管提权或容器进程",
        "hermes_identity": "Hermes 缺少可核对的终端登记或对话记录",
        "process_unverified": "无法确认独占前台、无子任务及配置目录",
        "launch_unknown": "无法安全复用启动参数或程序",
        "already_managed": "已托管，请刷新",
        "stale_preview": "预检已过期或会话已变化，请重新预检",
        "hermes_ambiguous": "目录中没有唯一可恢复的 Hermes 对话",
        "hermes_directory": "启动目录与会话记录不一致",
        "hermes_conflict": "终端登记与当前 Hermes 进程或数据库不一致",
        "not_native_cli": "未确认前台进程为原生 Hermes CLI",
        "kimi_incomplete": "Kimi 上一轮未确认正常结束，请检查中断或未完成的任务",
        "hermes_workers_unknown": "此版本的 Hermes 缺少后台任务记录，暂不接管或休眠",
        "hermes_text_only": "仅匹配到聊天内容，未确认当前 Hermes 进程",
        "unmanaged": "未托管", "unsupported": "暂不支持",
        "disabled": "已关闭", "warming": "尚未观察满空闲期",
        "pending": "等待轮询", "idle_window": "空闲时间不足",
        "checkpoint": "已保存，等待确认",
        "activity_unknown": "活动时间未知",
        "blocked": "保留运行", "error": "检查失败",
        "parking": "正在休眠", "asleep": "已休眠",
        "restoring": "正在恢复", "awake": "已恢复",
        "wake_failed": "唤醒失败", "foreground": "近期查看过 Chat",
        "foreground_unknown": "查看历史不足",
        "attached": "终端已连接", "attached_unknown": "连接状态未知",
        "waiting": "有待答请求", "waiting_unknown": "待答状态未知",
        "queued": "有排队消息", "delegated": "有未完成委派",
        "children": "有后台任务", "children_unknown": "后台任务未知",
        "draft": "有未发送草稿", "draft_unknown": "草稿状态未知",
        "session_unverified": "无法核实原会话",
        "kimi_no_session": "Kimi 尚未生成会话 ID",
        "completion_or_activity_unverified": "无法确认上一轮正常结束或活动时间",
        "transcript_unavailable": "原会话记录不可读",
        "pane_changed": "窗格进程已变更",
        "unsupported_harness": "暂不支持",
        "owner_unavailable": "无法连接托管进程",
        "owner_refused": "托管进程未放行",
        "remote_unverified": "远端未确认休眠条件",
        "unsupported_transport": "当前连接不支持",
        "probe_failed": "读取状态失败", "restarting": "正在重启",
    ]

    static func label(_ key: String?) -> String {
        guard let key else { return "" }
        return table[key] ?? key
    }

    static func reasons(_ keys: [String]?) -> String {
        (keys ?? []).map { label($0) }.joined(separator: "、")
    }
}

// MARK: - snapshots

struct SnapshotList: Decodable {
    var items: [SnapshotItem]?
    var policy: SnapshotPolicy?
}

struct SnapshotItem: Decodable, Identifiable {
    var id: String
    var label: String?
    var auto: Bool?
    var at: Double?
    var backup: Bool?
    var sessions: Int?
    var panes: Int?
    var bound: Int?
    var uncertain: Int?

    enum CodingKeys: String, CodingKey {
        case id, label, auto, at, backup, sessions, panes, bound
        case uncertain
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        label = c.flexibleString(forKey: .label)
        auto = c.flexibleBool(forKey: .auto)
        at = c.flexibleDouble(forKey: .at)
        backup = c.flexibleBool(forKey: .backup)
        sessions = c.flexibleInt(forKey: .sessions)
        panes = c.flexibleInt(forKey: .panes)
        bound = c.flexibleInt(forKey: .bound)
        uncertain = c.flexibleInt(forKey: .uncertain)
    }

    var displayLabel: String {
        if let label, !label.isEmpty { return label }
        return auto == true ? "定时快照" : "手动快照"
    }
}

struct SnapshotPolicy: Decodable {
    var interval: Int?
    var recover: Bool?
    var lastSave: Double?
    var lastBoot: Double?
    var lastError: Double?
    var beforeBoot: String?
    var restored: [SnapshotResult]?

    enum CodingKeys: String, CodingKey {
        case interval, recover, restored
        case lastSave = "last_save"
        case lastBoot = "last_boot"
        case lastError = "last_error"
        case beforeBoot = "before_boot"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        interval = c.flexibleInt(forKey: .interval)
        recover = c.flexibleBool(forKey: .recover)
        lastSave = c.flexibleDouble(forKey: .lastSave)
        lastBoot = c.flexibleDouble(forKey: .lastBoot)
        lastError = c.flexibleDouble(forKey: .lastError)
        beforeBoot = c.flexibleString(forKey: .beforeBoot)
        restored = try? c.decode([SnapshotResult].self, forKey: .restored)
    }
}

struct SnapshotSaved: Decodable {
    var panes: Int?
    var bound: Int?

    enum CodingKeys: String, CodingKey { case panes, bound }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        panes = c.flexibleInt(forKey: .panes)
        bound = c.flexibleInt(forKey: .bound)
    }
}

struct SnapshotPlan: Decodable {
    var groups: [SnapshotGroup]?
}

struct SnapshotGroup: Decodable, Identifiable {
    var name: String
    var problem: String?
    var review: Bool?
    var panes: [SnapshotPlanPane]?
    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name, problem, review, panes
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.flexibleString(forKey: .name) ?? ""
        problem = c.flexibleString(forKey: .problem)
        review = c.flexibleBool(forKey: .review)
        panes = try? c.decode([SnapshotPlanPane].self, forKey: .panes)
    }
}

struct SnapshotPlanPane: Decodable, Identifiable {
    var pane: String?
    var label: String?
    var agent: String?
    var evidence: String?
    var sid: String?
    var cwd: String?
    var id: String { (pane ?? "") + (sid ?? "") + (cwd ?? "") }

    /// Web evidence labels: how the original conversation was
    /// matched (0.97.1 preview shows the matching basis).
    var evidenceLabel: String? {
        switch evidence {
        case "screen": return "最近对话匹配"
        case "exit": return "退出提示匹配"
        case "argument": return "启动参数"
        case "terminal": return "终端记录"
        case "welcome": return "欢迎页"
        case "checkpoint": return "休眠记录"
        case "registry": return "原生登记"
        case "rollout": return "正在写入的记录"
        case "conflict": return "对话 ID 冲突"
        case "ambiguous": return "多段对话同时匹配"
        default: return evidence
        }
    }

    var detailLine: String {
        [pane, label, agent, evidenceLabel, sid, cwd]
            .compactMap { $0 }.filter { !$0.isEmpty }
            .joined(separator: " · ")
    }
}

struct SnapshotRestoreResult: Decodable {
    var results: [SnapshotResult]?
}

struct SnapshotResult: Decodable, Identifiable {
    var name: String?
    var status: String?
    var detail: String?
    var mapping: [SnapshotMapping]?
    var id: String { (name ?? "") + (status ?? "") }

    var line: String {
        let statusText: String
        switch status {
        case "created": statusText = "已创建，请核对续聊"
        case "skipped": statusText = "已跳过"
        case "failed": statusText = "失败"
        default: statusText = status ?? ""
        }
        var parts = ["\(name ?? "") · \(statusText)"]
        if let detail, !detail.isEmpty { parts.append(detail) }
        let maps = (mapping ?? []).map { "\($0.old ?? "") → \($0.new ?? "")" }
        if !maps.isEmpty { parts.append(maps.joined(separator: " ")) }
        return parts.joined(separator: " · ")
    }
}

struct SnapshotMapping: Decodable {
    var old: String?
    var new: String?
}

extension APIClient {
    func sleepReport() async throws -> SleepReport {
        try await twSend(twRequest("/api/hibernation"))
    }

    func sleepDiagnosis(paneId: String) async throws -> SleepDiagnosis {
        try await twSend(twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/hibernation"))
    }

    private func snapshotRequest<T: Decodable>(
        host: String, body: [String: Any]) async throws -> T {
        let encoded = host.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? host
        return try await twSend(twRequest(
            "/api/hosts/\(encoded)/snapshots",
            method: "POST", jsonBody: body))
    }

    func snapshotList(host: String) async throws -> SnapshotList {
        try await snapshotRequest(host: host, body: ["action": "list"])
    }

    func snapshotSave(host: String, label: String,
                      backup: Bool) async throws -> SnapshotSaved {
        try await snapshotRequest(host: host, body: [
            "action": "save", "label": label, "backup": backup])
    }

    func snapshotPlan(host: String, id: String) async throws -> SnapshotPlan {
        try await snapshotRequest(host: host, body: [
            "action": "plan", "id": id])
    }

    func snapshotRestore(host: String, id: String,
                         sessions: [String]) async throws -> SnapshotRestoreResult {
        try await snapshotRequest(host: host, body: [
            "action": "restore", "id": id, "sessions": sessions,
            "confirm": true])
    }

    func snapshotDelete(host: String, id: String) async throws {
        struct Ack: Decodable {}
        let _: Ack = try await snapshotRequest(host: host, body: [
            "action": "delete", "id": id, "confirm": true])
    }

    func snapshotConfigure(host: String, interval: Int,
                           recover: Bool) async throws {
        struct Ack: Decodable {}
        let _: Ack = try await snapshotRequest(host: host, body: [
            "action": "configure", "interval": interval,
            "recover": recover, "confirm": true])
    }
}
