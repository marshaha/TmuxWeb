import SwiftUI

/// Embedded native plugin settings: a plugin declares
/// `[settings] native = "<id>"` in plugin.toml, /api/plugins
/// surfaces it, and the plugins list shows a gear that pushes
/// the native page for that id here. Unknown ids (newer
/// server plugin, older app) render an explicit placeholder
/// naming the id — never a dead button.
struct PluginSettingsView: View {
    let api: APIClient
    let plugin: PluginRow

    var body: some View {
        Group {
            switch plugin.settings?.native {
            case "workbuddy":
                WorkBuddySettingsView(api: api)
            case "muse-accounts":
                MuseAccountsView(api: api)
            case "translate":
                TranslateSettingsView(
                    store: TranslationStore(api: api))
            default:
                Form {
                    Section {
                        Label(
                            "此插件声明了原生设置「\(plugin.settings?.native ?? "?")」，当前 App 版本还不支持，请升级 App 后再打开。",
                            systemImage: "puzzlepiece.extension")
                            .foregroundStyle(.secondary)
                    }
                }
                .appThemed()
            }
        }
        .navigationTitle(plugin.settings?.title
                         ?? plugin.displayName ?? plugin.name)
        .navigationBarTitleDisplayMode(.inline)
    }
}

/// WorkBuddy plugin settings, embedded natively: the account
/// list (one section per account -- login state, headless
/// authorization, cookie import, rename, delete) plus the
/// add-account entry. Accounts are independent server-side
/// (credentials / model / tasks); credential values never
/// reach the device.
///
/// Perf: each account section is its own view with its own
/// @State (login polling, cookie text, dialogs), so typing or
/// a poll tick in one account never re-renders the others or
/// the list; reloads only write state when the accounts
/// actually changed.
struct WorkBuddySettingsView: View {
    let api: APIClient

    @State private var accounts: [WorkBuddyAccount] = []
    @State private var loaded = false
    @State private var newAccountName = ""
    @State private var adding = false
    @State private var error: String?

    var body: some View {
        Form {
            if !loaded && error == nil {
                Section {
                    HStack(spacing: 8) {
                        ProgressView()
                        Text("加载中…").foregroundStyle(.secondary)
                    }
                }
            }
            ForEach(accounts) { account in
                WorkBuddyAccountSection(
                    api: api, account: account,
                    onChanged: {
                        await load()
                        // Account renamed/deleted/logged in:
                        // its sidebar host row follows at once.
                        NotificationCenter.default.post(
                            name: .hostsChanged, object: nil)
                    })
            }
            Section {
                TextField("新账户名称（可空）", text: $newAccountName)
                Button {
                    Task { await addAccount() }
                } label: {
                    Label(adding ? "添加中…" : "添加账户",
                          systemImage: "person.badge.plus")
                }
                .disabled(adding)
            } header: {
                Text("添加账户")
            } footer: {
                Text("每个账户独立登录、独立任务列表；凭据只存服务器（0600），不落本机。")
            }
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
        }
        .appThemed()
        .refreshable { await load() }
        .task { await load() }
    }

    private func load() async {
        do {
            let fresh = try await api.workBuddyAccounts()
            // No-change reloads write nothing: a poll/refresh
            // must not re-render every account section.
            if fresh.accounts != accounts {
                accounts = fresh.accounts
            }
            if error != nil { error = nil }
        } catch {
            let message = error.localizedDescription
            if self.error != message { self.error = message }
        }
        if !loaded { loaded = true }
    }

    private func addAccount() async {
        adding = true
        defer { adding = false }
        let name = newAccountName.trimmingCharacters(
            in: .whitespacesAndNewlines)
        do {
            _ = try await api.workBuddyAddAccount(name: name)
            newAccountName = ""
            AppLog.log("workbuddy", "account added")
            await load()
            NotificationCenter.default.post(
                name: .hostsChanged, object: nil)
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// One WorkBuddy account: status rows + rename, headless
/// login (open the auth URL, server polls and stores the
/// token), cookie import as the fallback, and delete behind
/// a second confirmation. All state is local to this section.
private struct WorkBuddyAccountSection: View {
    let api: APIClient
    let account: WorkBuddyAccount
    /// Reload the parent account list after a change that
    /// alters the summary rows (login done, rename, delete…).
    let onChanged: () async -> Void

    @Environment(\.openURL) private var openURL
    @State private var login: WorkBuddyLoginSession?
    @State private var cookieText = ""
    @State private var showCookies = false
    @State private var busy = false
    @State private var error: String?
    @State private var notice: String?
    @State private var renameText = ""
    @State private var showRename = false
    @State private var showDelete = false

    var body: some View {
        Section {
            LabeledContent("状态", value:
                account.loggedIn ? "已登录" : "未登录")
            if let mode = account.authMode {
                LabeledContent("登录方式", value:
                    mode == "token" ? "Headless 授权（token）"
                                    : "Cookie 导入")
            }
            if let model = account.model, !model.isEmpty {
                LabeledContent("默认模型", value: model)
            }
            LabeledContent("任务数", value: "\(account.taskCount)")
            if account.hasToken, let exp = account.tokenExpiresAt {
                LabeledContent("Token 过期", value: dateText(exp))
            }
            if account.hasSession,
               let exp = account.sessionExpiresAt {
                LabeledContent("Cookie 过期", value: dateText(exp))
            }
            Button {
                renameText = account.name
                showRename = true
            } label: {
                Label("改名", systemImage: "pencil")
            }
            .disabled(busy)
            loginRows
            DisclosureGroup(isExpanded: $showCookies) {
                TextEditor(text: $cookieText)
                    .font(.caption.monospaced())
                    .frame(minHeight: 90)
                Button {
                    Task { await importCookies() }
                } label: {
                    Label("导入 Cookie",
                          systemImage: "square.and.arrow.down")
                }
                .disabled(busy || cookieText
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                    .isEmpty)
                Text("粘贴 Cookie-Editor 导出的 workbuddy.ai JSON 数组。只存服务器（0600），不落本机。")
                    .font(.footnote).foregroundStyle(.secondary)
            } label: {
                Label("Cookie 导入（兜底）",
                      systemImage: "square.and.arrow.down")
            }
            Button(role: .destructive) {
                showDelete = true
            } label: {
                Label("删除账户", systemImage: "trash")
            }
            .disabled(busy)
            if let notice {
                Text(notice).foregroundStyle(.green)
            }
            if let error {
                Text(error).foregroundStyle(.red)
            }
        } header: {
            HStack(spacing: 6) {
                Text(account.name)
                if account.isDefault {
                    Text("默认")
                        .font(.caption2)
                        .padding(.horizontal, 6).padding(.vertical, 1)
                        .background(.quaternary, in: Capsule())
                }
            }
        }
        .alert("改账户名", isPresented: $showRename) {
            TextField("新名称", text: $renameText)
            Button("取消", role: .cancel) {}
            Button("保存") { Task { await rename() } }
                .disabled(renameText
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                    .isEmpty)
        }
        .confirmationDialog(
            "删除账户「\(account.name)」？",
            isPresented: $showDelete, titleVisibility: .visible) {
            Button("删除账户", role: .destructive) {
                Task { await deleteAccount() }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("该账户的登录凭据和 \(account.taskCount) 个任务记录将从服务器删除，不可恢复。")
        }
        .task(id: login?.id) { await pollLogin() }
    }

    @ViewBuilder
    private var loginRows: some View {
        if let login, login.isWaiting {
            Text(login.detail
                 ?? "请在浏览器完成授权，完成后自动生效。")
                .font(.footnote).foregroundStyle(.secondary)
            if let raw = login.authURL, let url = URL(string: raw) {
                Button {
                    openURL(url)
                } label: {
                    Label("打开授权链接", systemImage: "safari")
                }
                Text(raw)
                    .font(.caption2.monospaced())
                    .textSelection(.enabled)
                    .foregroundStyle(.secondary)
            }
            HStack(spacing: 8) {
                ProgressView()
                Text("等待授权完成…").foregroundStyle(.secondary)
            }
            Button("取消登录", role: .destructive) {
                Task { await cancelLogin() }
            }
            .disabled(busy)
        } else {
            Button {
                Task { await startLogin() }
            } label: {
                Label(busy ? "发起中…" : "Headless 登录",
                      systemImage: "person.badge.key")
            }
            .disabled(busy)
            if let login, !login.isWaiting, let detail = login.detail {
                Text(detail)
                    .font(.footnote)
                    .foregroundStyle(login.state == "done"
                                     ? .green : .secondary)
            }
            Text("生成授权链接，在浏览器用 Google / GitHub / X 等完成登录，服务器自动拿到 token 并保鲜，不用导出 cookie，也没有常驻浏览器。")
                .font(.footnote).foregroundStyle(.secondary)
        }
    }

    private func dateText(_ epoch: Int) -> String {
        Date(timeIntervalSince1970: TimeInterval(epoch))
            .formatted(date: .abbreviated, time: .shortened)
    }

    private func rename() async {
        let name = renameText.trimmingCharacters(
            in: .whitespacesAndNewlines)
        guard !name.isEmpty, name != account.name else { return }
        busy = true
        error = nil
        defer { busy = false }
        do {
            _ = try await api.workBuddyRenameAccount(
                id: account.id, name: name)
            await onChanged()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func deleteAccount() async {
        busy = true
        error = nil
        defer { busy = false }
        do {
            _ = try await api.workBuddyDeleteAccount(id: account.id)
            AppLog.log("workbuddy", "account deleted")
            await onChanged()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func startLogin() async {
        busy = true
        error = nil
        notice = nil
        defer { busy = false }
        do {
            login = try await api.workBuddyLoginStart(
                accountId: account.id)
            AppLog.log("workbuddy",
                       "headless login started account=\(account.id)")
            if let raw = login?.authURL, let url = URL(string: raw) {
                openURL(url)
            }
        } catch {
            self.error = error.localizedDescription
        }
    }

    /// Poll this account's login while it is waiting; the
    /// server session is the truth, this only mirrors it.
    /// Unchanged polls write no state.
    private func pollLogin() async {
        guard let id = login?.id, login?.isWaiting == true else {
            return
        }
        while !Task.isCancelled {
            try? await Task.sleep(for: .seconds(3))
            if Task.isCancelled { return }
            guard let fresh = try? await api.workBuddyLoginStatus(
                accountId: account.id, id: id) else { continue }
            if fresh != login { login = fresh }
            if !fresh.isWaiting {
                AppLog.log("workbuddy",
                           "headless login \(fresh.state ?? "?")"
                           + " account=\(account.id)")
                if fresh.state == "done" {
                    notice = "登录成功"
                }
                await onChanged()
                return
            }
        }
    }

    private func cancelLogin() async {
        guard let id = login?.id else { return }
        busy = true
        defer { busy = false }
        do {
            let fresh = try await api.workBuddyLoginCancel(
                accountId: account.id, id: id)
            if fresh != login { login = fresh }
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func importCookies() async {
        busy = true
        error = nil
        notice = nil
        defer { busy = false }
        let raw = cookieText.trimmingCharacters(
            in: .whitespacesAndNewlines)
        guard let data = raw.data(using: .utf8),
              let parsed = try? JSONSerialization
                .jsonObject(with: data),
              let cookies = parsed as? [[String: Any]] else {
            error = "不是 Cookie-Editor 导出的 JSON 数组"
            return
        }
        do {
            let result = try await api.workBuddyImportCookies(
                accountId: account.id, cookies)
            cookieText = ""
            notice = result.loggedIn == true
                ? "导入成功，已登录"
                : "已导入 \(result.imported ?? 0) 个 cookie"
                    + (result.note.map { "：\($0)" } ?? "")
            await onChanged()
        } catch {
            self.error = error.localizedDescription
        }
    }
}
