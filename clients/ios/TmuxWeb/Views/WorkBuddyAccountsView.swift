import SwiftUI

/// WorkBuddy multi-account settings, shaped like the Muse
/// account page (MuseAccountsView): one compact「账号」
/// section of account rows (bold name + enable Toggle +
/// one footnote of state + 编辑/检测连接状态/删除 small
/// buttons), per-account operations
/// folded into an edit sheet, and an「添加账号」section
/// where adding *is* logging in (name + prominent Headless
/// login; cookie import is the folded fallback inside the
/// edit sheet). Accounts are independent server-side
/// (credentials / model / tasks); credential values never
/// reach the device.
///
/// Perf: the login/cookie sub-views own their @State (poll
/// tick, cookie text), so typing or polling never
/// re-renders the account list; reloads only write state
/// when the accounts actually changed.
struct WorkBuddySettingsView: View {
    let api: APIClient

    @State private var accounts: [WorkBuddyAccount] = []
    @State private var loaded = false
    @State private var name = ""
    @State private var busy = false
    @State private var notice: String?
    @State private var error: String?
    @State private var editing: WorkBuddyAccount?
    @State private var pendingDelete: WorkBuddyAccount?

    var body: some View {
        Form {
            Section("账号") {
                if !loaded && error == nil {
                    HStack(spacing: 8) {
                        ProgressView()
                        Text("加载中…").foregroundStyle(.secondary)
                    }
                } else if accounts.isEmpty {
                    Text("还没有账号。用下方 Headless 登录添加。")
                        .foregroundStyle(.secondary)
                }
                ForEach(accounts) { account in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Text(account.name).font(.headline)
                            if account.isDefault {
                                Text("默认")
                                    .font(.caption2)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 1)
                                    .background(.quaternary,
                                                in: Capsule())
                            }
                            Spacer()
                            Toggle("启用", isOn: Binding(
                                get: { account.enabled },
                                set: { value in
                                    Task {
                                        await setEnabled(
                                            account, value)
                                    }
                                }))
                                .labelsHidden()
                        }
                        Text(detailLine(account))
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                        HStack {
                            Button("编辑") { editing = account }
                            Button("检测连接状态") {
                                Task { await probe(account) }
                            }
                            Button("删除", role: .destructive) {
                                pendingDelete = account
                            }
                        }
                        .font(.footnote)
                    }
                }
            }
            Section {
                TextField("账号名字（可空）", text: $name)
                WorkBuddyHeadlessLogin(
                    api: api, accountId: nil,
                    label: "Headless 登录（推荐）",
                    createAccount: {
                        let made = try await api
                            .workBuddyAddAccount(
                                name: name.trimmingCharacters(
                                    in: .whitespacesAndNewlines))
                        name = ""
                        return made.id
                    },
                    onDone: { await changed("账号已登录") })
                Text("备选方式")
                    .font(.footnote).foregroundStyle(.secondary)
                Button(busy ? "添加中…" : "只添加账号（稍后登录）") {
                    Task { await addOnly() }
                }
                .disabled(busy)
            } header: {
                Text("添加账号")
            } footer: {
                Text("首选 Headless 登录：生成授权链接，在浏览器用 Google / GitHub / X 等完成登录，服务器自动拿到 token 并保鲜，不用导出 cookie，也没有常驻浏览器。每个账号独立登录、独立任务列表；凭据只存服务器（0600），不落本机。Cookie 导入在账号的编辑页里。")
            }
            if let notice {
                Section { Text(notice).foregroundStyle(.green) }
            }
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
        }
        .appThemed()
        .refreshable { await load() }
        .task { await load() }
        .sheet(item: $editing) { account in
            WorkBuddyAccountEditView(api: api, account: account) {
                Task { await changed(nil) }
            }
        }
        .confirmationDialog(
            "删除账号「\(pendingDelete?.name ?? "")」？",
            isPresented: Binding(
                get: { pendingDelete != nil },
                set: { if !$0 { pendingDelete = nil } }),
            titleVisibility: .visible
        ) {
            Button("删除", role: .destructive) {
                if let account = pendingDelete {
                    pendingDelete = nil
                    Task { await delete(account) }
                }
            }
            Button("取消", role: .cancel) { pendingDelete = nil }
        } message: {
            Text("该账号的登录凭据和 \(pendingDelete?.taskCount ?? 0) 个任务记录将从服务器删除，不可恢复。")
        }
    }

    private func detailLine(_ account: WorkBuddyAccount) -> String {
        var parts: [String] = [account.id]
        if let mode = account.authMode {
            parts.append(mode == "token"
                         ? "Headless 授权（token）" : "Cookie 导入")
        } else {
            parts.append("未登录")
        }
        parts.append("任务 \(account.taskCount)")
        parts.append("连接状态 "
                     + (account.lastProbeState
                        ?? (account.loggedIn ? "已登录" : "未登录")))
        if !account.enabled {
            parts.append("已停用")
        }
        if let model = account.model, !model.isEmpty {
            parts.append(model)
        }
        if account.hasToken, let exp = account.tokenExpiresAt {
            parts.append("Token 过期 \(dateText(exp))")
        }
        if account.hasSession, let exp = account.sessionExpiresAt {
            parts.append("Cookie 过期 \(dateText(exp))")
        }
        return parts.joined(separator: " · ")
    }

    private func load() async {
        do {
            let fresh = try await api.workBuddyAccounts()
            // No-change reloads write nothing: a refresh must
            // not re-render every account row.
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

    /// Reload + tell the sidebar at once: the account's host
    /// row follows a rename/delete/login immediately, like
    /// the Muse account rows do.
    private func changed(_ message: String?) async {
        if let message { notice = message }
        await load()
        NotificationCenter.default.post(
            name: .hostsChanged, object: nil)
    }

    /// Row Toggle: PATCH enabled, then reload + sidebar
    /// host row follows at once (disabled = row gone).
    private func setEnabled(_ account: WorkBuddyAccount,
                            _ value: Bool) async {
        do {
            _ = try await api.workBuddySetAccountEnabled(
                id: account.id, enabled: value)
            AppLog.log("workbuddy",
                       "account \(value ? "enabled" : "disabled")")
            await changed(value ? "账号已启用" : "账号已停用")
        } catch {
            self.error = error.localizedDescription
            await load()
        }
    }

    /// 检测连接状态: server probes for real; notice shows
    /// the verdict and the row's 连接状态 follows on reload.
    private func probe(_ account: WorkBuddyAccount) async {
        do {
            notice = try await api.workBuddyProbeAccount(
                id: account.id)
            error = nil
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func addOnly() async {
        busy = true
        defer { busy = false }
        do {
            let made = try await api.workBuddyAddAccount(
                name: name.trimmingCharacters(
                    in: .whitespacesAndNewlines))
            name = ""
            AppLog.log("workbuddy", "account added")
            await changed("账号已添加：\(made.name)，在它的编辑页里登录")
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func delete(_ account: WorkBuddyAccount) async {
        do {
            _ = try await api.workBuddyDeleteAccount(id: account.id)
            AppLog.log("workbuddy", "account deleted")
            await changed("账号已删除")
        } catch {
            self.error = error.localizedDescription
        }
    }
}

private func dateText(_ epoch: Int) -> String {
    Date(timeIntervalSince1970: TimeInterval(epoch))
        .formatted(date: .abbreviated, time: .shortened)
}

/// Shared account editor, mirroring MuseAccountEditView:
/// alias + state rows, prominent re-login, cookie import as
/// the folded fallback, delete behind a confirmation.
/// Save renames; login/cookie/delete report through
/// onChange so the list (and sidebar host row) refresh.
struct WorkBuddyAccountEditView: View {
    let api: APIClient
    let account: WorkBuddyAccount
    var onChange: () -> Void = {}

    @Environment(\.dismiss) private var dismiss
    @State private var name: String
    @State private var busy = false
    @State private var notice: String?
    @State private var error: String?
    @State private var confirmingDelete = false

    init(api: APIClient, account: WorkBuddyAccount,
         onChange: @escaping () -> Void = {}) {
        self.api = api
        self.account = account
        self.onChange = onChange
        _name = State(initialValue: account.name)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("账号") {
                    TextField("别名", text: $name)
                    LabeledContent("状态", value:
                        account.loggedIn ? "已登录" : "未登录")
                    if let mode = account.authMode {
                        LabeledContent("登录方式", value:
                            mode == "token"
                            ? "Headless 授权（token）"
                            : "Cookie 导入")
                    }
                    if let model = account.model, !model.isEmpty {
                        LabeledContent("默认模型", value: model)
                    }
                    LabeledContent("任务数",
                                   value: "\(account.taskCount)")
                    if account.hasToken,
                       let exp = account.tokenExpiresAt {
                        LabeledContent("Token 过期",
                                       value: dateText(exp))
                    }
                    if account.hasSession,
                       let exp = account.sessionExpiresAt {
                        LabeledContent("Cookie 过期",
                                       value: dateText(exp))
                    }
                }
                Section {
                    WorkBuddyHeadlessLogin(
                        api: api, accountId: account.id,
                        label: account.loggedIn
                            ? "重新登录（Headless，推荐）"
                            : "Headless 登录（推荐）",
                        createAccount: nil,
                        onDone: {
                            notice = "已登录，凭据已保存"
                            onChange()
                        })
                    WorkBuddyCookieImportRows(
                        api: api, accountId: account.id,
                        onDone: { message in
                            notice = message
                            onChange()
                        })
                } header: {
                    Text("登录")
                } footer: {
                    Text("Headless 登录在浏览器完成授权，服务器自动拿到 token 并保鲜；Cookie 导入是兜底，只存服务器（0600），不落本机。")
                }
                Section {
                    Button("删除账号", role: .destructive) {
                        confirmingDelete = true
                    }
                }
                if let notice {
                    Section { Text(notice).foregroundStyle(.green) }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("编辑账号")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("保存") { Task { await save() } }
                        .disabled(busy || name
                            .trimmingCharacters(
                                in: .whitespacesAndNewlines)
                            .isEmpty)
                }
            }
            .confirmationDialog(
                "删除账号「\(account.name)」？",
                isPresented: $confirmingDelete,
                titleVisibility: .visible
            ) {
                Button("删除", role: .destructive) {
                    Task { await delete() }
                }
                Button("取消", role: .cancel) {}
            } message: {
                Text("该账号的登录凭据和 \(account.taskCount) 个任务记录将从服务器删除，不可恢复。")
            }
        }
    }

    private func save() async {
        let trimmed = name.trimmingCharacters(
            in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if trimmed == account.name {
            dismiss()
            return
        }
        busy = true
        defer { busy = false }
        do {
            _ = try await api.workBuddyRenameAccount(
                id: account.id, name: trimmed)
            onChange()
            dismiss()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func delete() async {
        busy = true
        defer { busy = false }
        do {
            _ = try await api.workBuddyDeleteAccount(id: account.id)
            AppLog.log("workbuddy", "account deleted")
            onChange()
            dismiss()
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// Headless authorization rows shared by the add section
/// (accountId nil: createAccount mints the account first,
/// so adding *is* logging in, like the Muse page) and the
/// edit sheet (re-login in place). Opens the auth URL in
/// the system browser; the server polls the official
/// plugin-auth endpoint and stores the token. Poll state
/// is local: a 3s tick re-renders only these rows, and
/// unchanged polls write no state.
private struct WorkBuddyHeadlessLogin: View {
    let api: APIClient
    let accountId: String?
    let label: String
    let createAccount: (() async throws -> String)?
    let onDone: () async -> Void

    @Environment(\.openURL) private var openURL
    @State private var session: WorkBuddyLoginSession?
    @State private var activeAccountId: String?
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        if let session, session.isWaiting {
            Text(session.detail
                 ?? "请在浏览器完成授权，完成后自动生效。")
                .font(.footnote).foregroundStyle(.secondary)
            if let raw = session.authURL, let url = URL(string: raw) {
                Button {
                    openURL(url)
                } label: {
                    Label("打开授权链接", systemImage: "safari")
                }
            }
            HStack(spacing: 8) {
                ProgressView()
                Text("等待授权完成…").foregroundStyle(.secondary)
            }
            Button("取消登录", role: .destructive) {
                Task { await cancel() }
            }
            .disabled(busy)
        } else {
            Button(busy ? "发起中…" : label) {
                Task { await start() }
            }
            .buttonStyle(.borderedProminent)
            .disabled(busy)
            if let session, let detail = session.detail {
                Text(detail)
                    .font(.footnote)
                    .foregroundStyle(session.state == "done"
                                     ? .green : .secondary)
            }
        }
        if let error {
            Text(error).font(.footnote).foregroundStyle(.red)
        }
    }

    private func start() async {
        busy = true
        error = nil
        defer { busy = false }
        do {
            var target = accountId
            if target == nil, let createAccount {
                target = try await createAccount()
                AppLog.log("workbuddy", "account added")
            }
            guard let target else { return }
            activeAccountId = target
            let fresh = try await api.workBuddyLoginStart(
                accountId: target)
            session = fresh
            AppLog.log("workbuddy",
                       "headless login started account=\(target)")
            if let raw = fresh.authURL, let url = URL(string: raw) {
                openURL(url)
            }
            await poll(accountId: target, session: fresh)
        } catch {
            self.error = error.localizedDescription
        }
    }

    /// Poll while waiting; the server session is the truth,
    /// this only mirrors it.
    private func poll(accountId: String,
                      session initial: WorkBuddyLoginSession) async {
        var current = initial
        while current.isWaiting, let id = current.id {
            try? await Task.sleep(for: .seconds(3))
            if Task.isCancelled { return }
            guard let fresh = try? await api.workBuddyLoginStatus(
                accountId: accountId, id: id) else { continue }
            if fresh != current {
                current = fresh
                session = fresh
            }
            if !fresh.isWaiting {
                AppLog.log("workbuddy",
                           "headless login \(fresh.state ?? "?")"
                           + " account=\(accountId)")
                if fresh.state == "done" {
                    await onDone()
                }
                return
            }
        }
    }

    private func cancel() async {
        guard let id = session?.id,
              let target = activeAccountId ?? accountId else {
            return
        }
        busy = true
        defer { busy = false }
        do {
            let fresh = try await api.workBuddyLoginCancel(
                accountId: target, id: id)
            if fresh != session { session = fresh }
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// Cookie import fallback, folded like the Muse page's
/// alternative login ways. Local state only.
private struct WorkBuddyCookieImportRows: View {
    let api: APIClient
    let accountId: String
    let onDone: (String) -> Void

    @State private var cookieText = ""
    @State private var expanded = false
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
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
            if let error {
                Text(error).font(.footnote).foregroundStyle(.red)
            }
        } label: {
            Label("Cookie 导入（兜底）",
                  systemImage: "square.and.arrow.down")
        }
    }

    private func importCookies() async {
        busy = true
        error = nil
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
                accountId: accountId, cookies)
            cookieText = ""
            onDone(result.loggedIn == true
                   ? "导入成功，已登录"
                   : "已导入 \(result.imported ?? 0) 个 cookie"
                       + (result.note.map { "：\($0)" } ?? ""))
        } catch {
            self.error = error.localizedDescription
        }
    }
}
