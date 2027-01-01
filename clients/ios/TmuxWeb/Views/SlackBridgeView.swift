import SwiftUI
import UIKit

/// Slack Bridge for one external bot (0.238-0.240).
/// Agreed option (a): setup happens in Web settings only —
/// no native credential entry, no in-app web view, no
/// cookies/tokens/secret parameters. This page shows the
/// read-only status/checks, links out to the verified
/// HTTPS Web settings entry in the system browser, and
/// keeps the credential-free test/disconnect actions.
struct SlackBridgeView: View {
    let api: APIClient
    let botName: String
    var webhookUrl: String?

    @State private var status: SlackStatus?
    @State private var loaded = false
    @State private var busy = false
    @State private var error: String?
    @State private var notice: String?
    @State private var confirmTest = false
    @State private var confirmRemove = false
    @State private var generation = 0
    @State private var pollTask: Task<Void, Never>?

    private var settingsURL: URL? {
        SlackLogic.webSettingsURL(api.config.baseURL)
    }

    private var scopeKey: String {
        api.config.profileId + "|"
            + RoomLogic.canonicalServer(api.config.baseURL)
            + "|slack|" + botName
    }

    var body: some View {
        List {
            Section {
                Text("每个机器人使用独立的 Slack 应用。选专用频道，频道成员可见主聊新消息。分聊和文件保持原通路。")
                    .font(.callout).foregroundStyle(.secondary)
                if let status {
                    checksGrid(status)
                    Text(statusLine(status))
                        .font(.callout)
                    if let setup = status.setup,
                       let target = SlackLogic.targetLine(
                        botName: botName, setup: setup) {
                        Text(target).font(.callout)
                    }
                } else if !loaded {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("读取 Slack 状态…")
                            .foregroundStyle(.secondary)
                    }
                }
                Button("刷新状态") {
                    Task { await refresh() }
                }
                .disabled(busy)
            }
            if let error {
                Section {
                    Text(error).foregroundStyle(.red)
                        .font(.callout)
                }
            }
            if let notice {
                Section {
                    Text(notice).foregroundStyle(.green)
                        .font(.callout)
                }
            }
            if webhookConflict {
                Section {
                    Text(SlackLogic.webhookWarning)
                        .foregroundStyle(.orange)
                }
            }
            Section("在 Web 设置中配置") {
                Text("创建、安装和更换 Slack 连接在 Web 设置中完成，本页不输入任何令牌或密钥。")
                    .font(.caption).foregroundStyle(.secondary)
                if let settingsURL {
                    Link("打开 Web 设置 ↗",
                         destination: settingsURL)
                    Text("打开后进入设置 → 插件与 Bot → 外部机器人 → \(botName) → Slack。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else {
                    Text("当前服务器不是 Slack 可访问的 HTTPS 地址，请从 HTTPS 地址打开 TmuxWeb 后再配置。")
                        .font(.caption)
                        .foregroundStyle(.orange)
                }
            }
            if let status, status.enabled {
                connectedSection(status)
            }
        }
        .navigationTitle(botName + " · Slack")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await refresh() }
        .task { await refresh() }
        .onDisappear {
            generation += 1
            pollTask?.cancel()
        }
        .confirmationDialog(
            "向已保存的频道 \(status?.channel ?? "") 发送一条固定测试消息？",
            isPresented: $confirmTest,
            titleVisibility: .visible) {
            Button("发送测试") {
                Task { await runTest() }
            }
            Button("取消", role: .cancel) {}
        }
        .confirmationDialog(
            "更改连接会让待答问题回到信箱。原 Slack 线程将停止接收回复。继续？",
            isPresented: $confirmRemove,
            titleVisibility: .visible) {
            Button("断开 Slack", role: .destructive) {
                Task { await disconnect() }
            }
            Button("取消", role: .cancel) {}
        }
    }

    private var webhookConflict: Bool {
        status?.webhookConflict == true
            || !(webhookUrl ?? "").isEmpty
    }

    private func checksGrid(_ status: SlackStatus) -> some View {
        let checks = SlackLogic.checks(status)
        return Grid(horizontalSpacing: 12, verticalSpacing: 6) {
            GridRow {
                checkCell("Slack 授权", checks.auth)
                checkCell("回调验证", checks.callback)
            }
            GridRow {
                checkCell("测试发布", checks.post)
                checkCell("原线程答复", checks.reply)
            }
        }
    }

    private func checkCell(_ label: String,
                           _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(.caption2)
                .foregroundStyle(.secondary)
            Text(value).font(.caption.weight(.semibold))
                .foregroundStyle(
                    ["已验证", "已授权", "已响应验证",
                     "已发布", "已答复"].contains(value)
                    ? Color.green : Color.primary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(8)
        .background(Color.twTertiaryFill,
                    in: RoundedRectangle(cornerRadius: 10))
    }

    private func statusLine(_ status: SlackStatus) -> String {
        if let setup = status.setup {
            return SlackLogic.phaseHint(botName: botName,
                                        setup: setup)
        }
        if status.enabled {
            return "已配置 · \(status.team ?? "") · "
                + "\(status.channel ?? "")"
        }
        return "尚未连接 Slack"
    }

    private func connectedSection(_ status: SlackStatus)
        -> some View {
        Group {
            Section("测试原线程回复") {
                Text("仅发送固定测试，不读取聊天，不关联窗格。请让目标成员在原线程回复 OK。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Text(SlackLogic.probeLine(status))
                    .font(.callout)
                Button(status.probe == nil ? "发送测试"
                       : "重新测试") {
                    confirmTest = true
                }
                .disabled(busy
                          || ["queued", "sending"].contains(
                            status.probe?.state ?? ""))
                Button("查看答复") {
                    Task { await refresh() }
                }
                .disabled(busy)
                ForEach(status.recent) { row in
                    Text(SlackLogic.recentLine(row))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            Section {
                Button("断开 Slack", role: .destructive) {
                    confirmRemove = true
                }
                .disabled(busy)
            }
        }
    }

    // MARK: - actions

    private func apply(_ fresh: SlackStatus) {
        status = fresh
        loaded = true
        schedulePoll()
    }

    private func schedulePoll() {
        pollTask?.cancel()
        guard let delay = SlackLogic.pollDelay(
            phase: status?.setup?.phase) else { return }
        let scope = scopeKey
        let gen = generation
        pollTask = Task {
            try? await Task.sleep(for: .seconds(delay))
            guard !Task.isCancelled, gen == generation,
                  scope == scopeKey else { return }
            await refresh()
        }
    }

    private func refresh() async {
        let scope = scopeKey
        let gen = generation
        do {
            let fresh = try await api.slackStatus(
                botName: botName)
            guard gen == generation, scope == scopeKey
            else { return }
            apply(fresh)
        } catch {
            guard gen == generation, scope == scopeKey
            else { return }
            loaded = true
            self.error = "读取 Slack 状态失败："
                + error.localizedDescription
        }
    }

    private func disconnect() async {
        guard !busy else { return }
        busy = true
        error = nil
        notice = nil
        let scope = scopeKey
        let gen = generation
        let revision = status?.revision ?? ""
        defer { busy = false }
        do {
            let fresh = try await api.disconnectSlack(
                botName: botName, revision: revision)
            guard gen == generation, scope == scopeKey
            else { return }
            apply(fresh)
        } catch {
            guard gen == generation, scope == scopeKey
            else { return }
            self.error = error.localizedDescription
        }
    }

    private func runTest() async {
        guard !busy else { return }
        busy = true
        error = nil
        let scope = scopeKey
        let gen = generation
        let revision = status?.revision ?? ""
        defer { busy = false }
        do {
            try await api.testSlack(botName: botName,
                                    revision: revision)
            guard gen == generation, scope == scopeKey
            else { return }
            notice = "测试已入队，请刷新状态"
            await refresh()
        } catch {
            guard gen == generation, scope == scopeKey
            else { return }
            self.error = error.localizedDescription
        }
    }
}
