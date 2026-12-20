import SwiftUI

/// 会话休眠 panel (web hosts page, 0.95/0.98): managed scope,
/// check times, blocking reasons, last 256 state changes.
/// Local managed panes get a read-only 诊断 button.
struct SleepAdminView: View {
    let api: APIClient
    @State private var report: SleepReport?
    @State private var error: String?
    @State private var diagnoses: [String: String] = [:]
    @State private var diagnosing: Set<String> = []

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red).font(.footnote)
            }
            Section {
                statusLine
            }
            if let report {
                let managed = (report.panes ?? []).filter { $0.managed == true }
                let other = (report.panes ?? []).filter { $0.managed != true }
                Section("已托管会话（\(managed.count)）") {
                    if managed.isEmpty {
                        Text("暂无托管会话").foregroundStyle(.secondary)
                    }
                    ForEach(managed) { row in sleepRow(row) }
                }
                Section("未托管会话（\(other.count)）") {
                    Text("在 TmuxWeb 新建或使用「重启续聊」可接入支持的启动方式。")
                        .font(.footnote).foregroundStyle(.secondary)
                    ForEach(other) { row in sleepRow(row) }
                }
                Section("休眠与唤醒记录") {
                    Text("仅显示状态变化，最近 256 条。休眠前 RSS 是进程组占用的估计值，包含共享内存。")
                        .font(.footnote).foregroundStyle(.secondary)
                    ForEach(report.events ?? [], id: \.rowId) { event in
                        eventRow(event)
                    }
                }
            }
        }
        .refreshable { await load() }
        .task { await load() }
    }

    @ViewBuilder
    private var statusLine: some View {
        HStack {
            if let report {
                VStack(alignment: .leading, spacing: 2) {
                    Text(report.enabled == true
                         ? "休眠已启用 · 托管 \(report.managed ?? 0) · 已休眠 \(report.asleep ?? 0)"
                         : "休眠未启用")
                        .font(.subheadline.weight(.semibold))
                    Text(scanText(report))
                        .font(.caption).foregroundStyle(.secondary)
                }
            } else if error == nil {
                Text("正在读取…").foregroundStyle(.secondary)
            }
            Spacer()
            Button("刷新") { Task { await load() } }
                .font(.caption)
        }
    }

    private func scanText(_ report: SleepReport) -> String {
        var parts: [String] = []
        if let idle = report.idleSeconds {
            parts.append("空闲 \(idle / 3600) 小时后休眠")
        }
        if let scan = report.lastScan, scan > 0 {
            parts.append("检查于 \(Self.time(scan))")
        }
        if report.running == false { parts.append("检查任务未运行") }
        if report.storageError == true { parts.append("记录存储异常") }
        return parts.joined(separator: " · ")
    }

    @ViewBuilder
    private func sleepRow(_ row: SleepPaneRow) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 6) {
                Text(title(row)).font(.subheadline.weight(.semibold))
                Spacer()
                if canDiagnose(row) {
                    Button(diagnosing.contains(row.id) ? "检查中…" : "诊断") {
                        diagnose(row)
                    }
                    .font(.caption)
                    .disabled(diagnosing.contains(row.id))
                }
            }
            let note = noteText(row)
            if !note.isEmpty {
                Text(note).font(.caption).foregroundStyle(.secondary)
            }
            if let verdict = diagnoses[row.id] {
                Text(verdict).font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func title(_ row: SleepPaneRow) -> String {
        let host = row.host == "localhost" || row.host == nil
            ? "" : "\(row.host ?? "") "
        let num = row.number.map { "#\($0)" } ?? row.id
        return "\(host)\(num) · \(row.provider ?? "") · \(SleepLabels.label(row.state))"
    }

    private func noteText(_ row: SleepPaneRow) -> String {
        var parts: [String] = []
        if let idle = row.idle {
            parts.append(idle < 3600
                         ? "窗格空闲 \(idle / 60) 分钟"
                         : "窗格空闲 \(idle / 3600) 小时")
        }
        let reasons = SleepLabels.reasons(row.reasons)
        if !reasons.isEmpty { parts.append(reasons) }
        if let checked = row.checked, checked > 0 {
            parts.append("检查于 \(Self.time(checked))")
        }
        if row.provider == "hermes" && row.state == "unmanaged" {
            parts.append("标准会话可在空闲时通过「重启续聊」接入托管")
        }
        return parts.joined(separator: " · ")
    }

    private func canDiagnose(_ row: SleepPaneRow) -> Bool {
        row.host == "localhost" && row.managed == true
            && ["pending", "blocked", "error", "foreground",
                "idle_window", "warming"].contains(row.state ?? "")
    }

    private func diagnose(_ row: SleepPaneRow) {
        diagnosing.insert(row.id)
        Task {
            do {
                let verdict = try await api.sleepDiagnosis(paneId: row.id)
                diagnoses[row.id] = "本次检查 · " + (verdict.managed != true
                    ? "已退出托管"
                    : (verdict.eligible == true
                       ? "符合休眠条件"
                       : SleepLabels.reasons(verdict.reasons)))
            } catch {
                diagnoses[row.id] = error.localizedDescription
            }
            diagnosing.remove(row.id)
        }
    }

    @ViewBuilder
    private func eventRow(_ event: SleepEventRow) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text("\(event.number.map { "#\($0)" } ?? event.id) · \(event.provider ?? "") · \(SleepLabels.label(event.state))")
                .font(.subheadline)
            Text(eventNote(event))
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private func eventNote(_ event: SleepEventRow) -> String {
        var parts = [Self.time(event.at ?? 0)]
        let reasons = SleepLabels.reasons(event.reasons)
        if !reasons.isEmpty { parts.append(reasons) }
        if let rss = event.rssKib {
            parts.append("休眠前 RSS 约 \(rss / 1024) MiB")
        }
        return parts.filter { !$0.isEmpty }.joined(separator: " · ")
    }

    static func time(_ epoch: Double) -> String {
        guard epoch > 0 else { return "" }
        return Date(timeIntervalSince1970: epoch)
            .formatted(date: .omitted, time: .standard)
    }

    private func load() async {
        do {
            report = try await api.sleepReport()
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// 对话快照与恢复 panel (web hosts page, 0.97): per-host
/// snapshots with save / preview-restore (matching basis) /
/// delete, plus scheduled save + reboot recovery settings.
struct SnapshotsAdminView: View {
    let api: APIClient
    @State private var hostOptions: [(id: String, label: String)] = [("localhost", "本机")]
    @State private var host = "localhost"
    @State private var list: SnapshotList?
    @State private var label = ""
    @State private var backup = false
    @State private var interval = 0
    @State private var recover = false
    @State private var status: String?
    @State private var busy = false
    @State private var plan: SnapshotPlan?
    @State private var planItem: SnapshotItem?
    @State private var selectedSessions: Set<String> = []
    @State private var confirmDelete: SnapshotItem?
    @State private var confirmRestore = false
    @State private var confirmConfigure = false

    var body: some View {
        List {
            if let status {
                Section {
                    Text(status).font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
            Section("保存快照") {
                Picker("保存位置", selection: $host) {
                    ForEach(hostOptions, id: \.id) { option in
                        Text(option.label).tag(option.id)
                    }
                }
                .onChange(of: host) { _, _ in
                    plan = nil
                    Task { await refresh() }
                }
                TextField("快照名称（可选，例如系统升级前）", text: $label)
                Toggle("额外保存聊天记录副本（含 Hermes 整库）",
                       isOn: $backup)
                Text("保存时自动核对最近对话，无需退出。若已手动退出 CLI，请保留退出提示再保存。快照留在所选主机，副本仅供手动找回，可能包含敏感内容。")
                    .font(.footnote).foregroundStyle(.secondary)
                Button("保存快照") { save() }
                    .disabled(busy)
            }
            if let plan, let planItem {
                planSection(plan: plan, item: planItem)
            }
            Section("定时保存与开机恢复") {
                Picker("保存间隔", selection: $interval) {
                    Text("关闭").tag(0)
                    Text("每 5 分钟").tag(5)
                    Text("每 15 分钟").tag(15)
                    Text("每 30 分钟").tag(30)
                    Text("每小时").tag(60)
                }
                .onChange(of: interval) { _, value in
                    if value == 0 { recover = false }
                }
                Toggle("重启后自动恢复上次定时快照", isOn: $recover)
                    .disabled(interval == 0)
                Text("macOS 登录后或 Linux 用户服务启动时尝试一次。只恢复身份明确的会话。保留最近 12 份定时快照及上次重启前的一份，不定时复制正文。")
                    .font(.footnote).foregroundStyle(.secondary)
                if let log = policyLog {
                    Text(log).font(.footnote)
                        .foregroundStyle(.secondary)
                }
                Button("应用设置") { confirmConfigure = true }
                    .disabled(busy)
            }
            Section("快照（\(list?.items?.count ?? 0) 份）") {
                if (list?.items ?? []).isEmpty {
                    Text("尚无快照。系统升级前可先手动保存一份。")
                        .foregroundStyle(.secondary)
                }
                ForEach(list?.items ?? []) { item in
                    snapshotRow(item)
                }
            }
        }
        .refreshable { await refresh() }
        .task { await loadHosts(); await refresh() }
        .confirmationDialog("删除快照", isPresented: Binding(
            get: { confirmDelete != nil },
            set: { if !$0 { confirmDelete = nil } })) {
            Button("删除", role: .destructive) {
                if let item = confirmDelete { delete(item) }
                confirmDelete = nil
            }
            Button("取消", role: .cancel) { confirmDelete = nil }
        } message: {
            Text("\(confirmDelete?.displayLabel ?? "") · 将一并删除该快照的记录副本。删除最新定时快照会暂停开机恢复，直到下次保存。")
        }
        .confirmationDialog("恢复所选会话", isPresented: $confirmRestore) {
            Button("恢复") { restore() }
            Button("取消", role: .cancel) {}
        } message: {
            Text("将启动 \(selectedSessions.sorted().joined(separator: "、"))。不会重放之前的命令。")
        }
        .confirmationDialog("更新定时任务", isPresented: $confirmConfigure) {
            Button("应用") { configure() }
            Button("取消", role: .cancel) {}
        } message: {
            Text(interval > 0
                 ? "每 \(interval) 分钟保存一次，\(recover ? "在重启后启动可恢复的会话。" : "重启后由你手动恢复。")"
                 : "移除用户定时任务，保留已有快照。")
        }
    }

    @ViewBuilder
    private func snapshotRow(_ item: SnapshotItem) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(item.displayLabel).font(.subheadline.weight(.semibold))
            Text(detailText(item))
                .font(.caption).foregroundStyle(.secondary)
            HStack(spacing: 16) {
                Button("预览恢复") { preview(item) }
                    .font(.caption)
                Button("删除", role: .destructive) {
                    confirmDelete = item
                }
                .font(.caption)
            }
            .disabled(busy)
        }
    }

    private func detailText(_ item: SnapshotItem) -> String {
        var parts: [String] = []
        if let at = item.at, at > 0 {
            parts.append(Date(timeIntervalSince1970: at)
                .formatted(date: .abbreviated, time: .shortened))
        }
        if item.id == list?.policy?.beforeBoot { parts.append("重启前") }
        if item.backup == true { parts.append("含副本") }
        parts.append("\(item.sessions ?? 0) 会话 · \(item.panes ?? 0) 窗格 · \(item.bound ?? 0) 个对话")
        if let uncertain = item.uncertain, uncertain > 0 {
            parts.append("\(uncertain) 待核对")
        }
        return parts.joined(separator: " · ")
    }

    @ViewBuilder
    private func planSection(plan: SnapshotPlan,
                             item: SnapshotItem) -> some View {
        Section("预览恢复 · \(item.displayLabel)") {
            Text("按会话恢复，已有会话不会覆盖。SSH 只打开本地 Shell。请核对对话 ID 和路径。")
                .font(.footnote).foregroundStyle(.secondary)
            ForEach(plan.groups ?? []) { group in
                VStack(alignment: .leading, spacing: 3) {
                    Toggle(isOn: Binding(
                        get: { selectedSessions.contains(group.name) },
                        set: { on in
                            if on {
                                selectedSessions.insert(group.name)
                            } else {
                                selectedSessions.remove(group.name)
                            }
                        })) {
                        Text("\(group.name) · \(groupStatus(group))")
                            .font(.subheadline)
                    }
                    .disabled(group.problem != nil)
                    ForEach(group.panes ?? []) { pane in
                        Text(pane.detailLine)
                            .font(.caption2.monospaced())
                            .foregroundStyle(.secondary)
                    }
                }
            }
            HStack(spacing: 16) {
                Button("恢复所选") {
                    if selectedSessions.isEmpty {
                        status = "请先勾选可恢复的会话"
                    } else {
                        confirmRestore = true
                    }
                }
                .disabled(busy)
                Button("收起") { self.plan = nil; planItem = nil }
            }
        }
    }

    private func groupStatus(_ group: SnapshotGroup) -> String {
        if let problem = group.problem, !problem.isEmpty {
            return problem
        }
        return group.review == true ? "需手动核对" : "可恢复"
    }

    private var policyLog: String? {
        guard let policy = list?.policy else { return nil }
        var parts: [String] = []
        if let at = policy.lastSave, at > 0 {
            parts.append("定时保存于 \(SleepAdminView.time(at))")
        }
        if let at = policy.lastBoot, at > 0 {
            parts.append("重启检查于 \(SleepAdminView.time(at))")
        }
        parts.append(contentsOf: (policy.restored ?? []).map(\.line))
        if let at = policy.lastError, at > 0 {
            parts.append("上次失败于 \(SleepAdminView.time(at))")
        }
        return parts.isEmpty ? nil : parts.joined(separator: "\n")
    }

    private func loadHosts() async {
        var options: [(id: String, label: String)] = [("localhost", "本机")]
        if let hosts = try? await api.hosts() {
            for host in hosts where host.id != "localhost" {
                options.append((host.id, host.displayName))
            }
        }
        if let nodes = try? await api.fedNodes() {
            for node in nodes {
                options.append((node.id, node.label ?? node.id))
            }
        }
        hostOptions = options
    }

    private func refresh() async {
        do {
            let result = try await api.snapshotList(host: host)
            list = result
            interval = result.policy?.interval ?? 0
            recover = result.policy?.recover ?? false
        } catch {
            status = error.localizedDescription
        }
    }

    private func run(_ work: @escaping () async throws -> String) {
        guard !busy else { return }
        busy = true
        status = "正在处理…"
        Task {
            do {
                status = try await work()
            } catch {
                status = error.localizedDescription
            }
            busy = false
        }
    }

    private func save() {
        let name = label.trimmingCharacters(in: .whitespaces)
        let withBackup = backup
        run {
            let saved = try await api.snapshotSave(
                host: host, label: name, backup: withBackup)
            label = ""
            backup = false
            await refresh()
            return "已保存 \(saved.panes ?? 0) 个窗格，识别到 \(saved.bound ?? 0) 个对话。请预览核对。"
        }
    }

    private func preview(_ item: SnapshotItem) {
        run {
            let result = try await api.snapshotPlan(host: host, id: item.id)
            plan = result
            planItem = item
            selectedSessions = []
            return "请选择要恢复的会话"
        }
    }

    private func restore() {
        guard let item = planItem else { return }
        let sessions = Array(selectedSessions)
        run {
            let response = try await api.snapshotRestore(
                host: host, id: item.id, sessions: sessions)
            plan = nil
            planItem = nil
            await refresh()
            return (response.results ?? []).map(\.line)
                .joined(separator: "\n")
        }
    }

    private func delete(_ item: SnapshotItem) {
        run {
            try await api.snapshotDelete(host: host, id: item.id)
            await refresh()
            return "已删除快照"
        }
    }

    private func configure() {
        let minutes = interval
        let withRecover = recover
        run {
            try await api.snapshotConfigure(
                host: host, interval: minutes, recover: withRecover)
            await refresh()
            return "定时任务已更新"
        }
    }
}
