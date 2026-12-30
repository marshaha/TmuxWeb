import SwiftUI
import UIKit

/// Muse 直连管理 (0.221.0 Web parity, muse-accounts.js links
/// panel): issue an independent key per deployment, optionally
/// bound to an external bot; rotate / re-issue / revoke with
/// revision guard. The secret shows exactly once (copy, then
/// 完成 clears it and unblocks further changes, same as Web).
/// Embedded at the top of MuseAccountsView, where Web puts it.
struct MuseLinksSection: View {
    let api: APIClient

    @State private var items: [MuseLinkRow] = []
    @State private var bots: [MuseLinkBot] = []
    @State private var loaded = false
    @State private var deployId = ""
    @State private var bindBot = ""
    /// Per revoked-row rebind choice, keyed by link id.
    @State private var rebind: [String: String] = [:]
    @State private var secret: (id: String, value: String)?
    @State private var note: String?
    @State private var error: String?
    @State private var busy = false
    @State private var pending: (row: MuseLinkRow, action: String)?

    var body: some View {
        Section {
            DisclosureGroup("Muse 直连 · 添加 Muse / 管理密钥") {
                Text("虚拟会话使用出站 WSS。账号登录无需密钥。仅可绑定未配置 Webhook 的机器人，离线时可继续长轮询。")
                    .font(.footnote).foregroundStyle(.secondary)
                TextField("部署 ID（如 mars）", text: $deployId)
                    .autocapitalization(.none).autocorrectionDisabled()
                Picker("外部机器人（可选）", selection: $bindBot) {
                    Text("仅虚拟会话").tag("")
                    ForEach(bots) { bot in
                        Text(bot.label).tag(bot.name)
                    }
                }
                HStack {
                    Button("添加并签发") {
                        Task { await issue() }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(busy || secret != nil)
                    Button("刷新") { Task { await load() } }
                        .disabled(busy)
                }
                if let secret {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("\(secret.id) · 密钥仅显示一次")
                            .font(.headline)
                        Text(secret.value)
                            .font(.footnote.monospaced())
                            .textSelection(.enabled)
                        HStack {
                            Button("复制密钥") {
                                UIPasteboard.general.string = secret.value
                                note = "已复制，请妥善保管"
                            }
                            Button("完成") {
                                self.secret = nil
                                note = nil
                            }
                        }
                        .font(.footnote)
                    }
                }
                if let note {
                    Text(note).font(.footnote).foregroundStyle(.green)
                }
                if let error {
                    Text(error).font(.footnote).foregroundStyle(.red)
                }
                Text("在该 Muse 机器运行 python3 daemon.py --install-token，按提示粘贴。密钥保存在 ~/.muse-link-token（0600）。设置 MUSE_LINK_ID 为部署 ID，MUSE_LINK_URL 为 wss://<服务器>/api/muse/link，再启动 daemon。")
                    .font(.footnote).foregroundStyle(.secondary)
                ForEach(items) { row in
                    VStack(alignment: .leading, spacing: 4) {
                        Text("\(row.id) · \(row.active ? (row.online ? "在线" : "离线") : "已撤销")")
                            .font(.headline)
                        if row.active {
                            Text(row.bot.map { "外部机器人 · \($0)" }
                                 ?? "仅虚拟会话")
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        } else {
                            Picker("重新绑定外部机器人", selection: Binding(
                                get: { rebind[row.id] ?? "" },
                                set: { rebind[row.id] = $0 })) {
                                Text("仅虚拟会话").tag("")
                                ForEach(bots) { bot in
                                    Text(bot.label).tag(bot.name)
                                }
                            }
                            .font(.footnote)
                        }
                        HStack {
                            Button(row.active ? "轮换密钥" : "重新签发") {
                                pending = (row, "rotate")
                            }
                            if row.active {
                                Button("撤销", role: .destructive) {
                                    pending = (row, "revoke")
                                }
                            }
                        }
                        .font(.footnote)
                        .disabled(busy || secret != nil)
                    }
                }
            }
            .onAppear {
                if !loaded { Task { await load() } }
            }
        }
        .confirmationDialog(
            pending.map {
                "\($0.action == "revoke" ? "撤销" : ($0.row.active ? "轮换密钥" : "重新签发")) · \($0.row.id)？现有连接会断开，旧密钥立即失效。"
            } ?? "",
            isPresented: Binding(
                get: { pending != nil },
                set: { if !$0 { pending = nil } }),
            titleVisibility: .visible
        ) {
            Button(pending?.action == "revoke" ? "撤销" : "确认",
                   role: pending?.action == "revoke"
                       ? .destructive : nil) {
                if let pending {
                    self.pending = nil
                    Task { await change(pending.row, pending.action) }
                }
            }
            Button("取消", role: .cancel) { pending = nil }
        }
    }

    private func load() async {
        do {
            let listing = try await api.museLinks()
            items = listing.items
            bots = listing.bots
            loaded = true
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func validId(_ value: String) -> Bool {
        value.range(
            of: "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$",
            options: .regularExpression) != nil
    }

    private func issue() async {
        let id = deployId.trimmingCharacters(in: .whitespaces)
        guard validId(id) else {
            error = "部署 ID 请使用字母、数字、下划线或连字符，以字母或数字开头"
            return
        }
        await run {
            let result = try await api.changeMuseLink(
                action: "issue", museId: id, bot: bindBot)
            if let token = result.token {
                secret = (result.id, token)
            }
            deployId = ""
            note = "密钥已签发"
        }
    }

    private func change(_ row: MuseLinkRow, _ action: String) async {
        await run {
            let result = try await api.changeMuseLink(
                action: action, museId: row.id,
                bot: row.active ? "" : (rebind[row.id] ?? ""),
                revision: row.revision)
            if let token = result.token {
                secret = (result.id, token)
                note = "密钥已签发"
            } else {
                note = "已撤销直连"
            }
        }
    }

    private func run(_ work: () async throws -> Void) async {
        guard !busy, secret == nil else {
            if secret != nil { note = "请先保存密钥并点击完成" }
            return
        }
        busy = true
        error = nil
        do {
            try await work()
            await load()
        } catch {
            self.error = error.localizedDescription
            await load()
        }
        busy = false
    }
}
