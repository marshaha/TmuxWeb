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

/// WorkBuddy plugin settings, embedded natively: login state,
/// headless authorization (open the auth URL, server polls and
/// stores the token), and cookie import as the fallback.
/// Credential values never reach the device.
struct WorkBuddySettingsView: View {
    let api: APIClient

    @Environment(\.openURL) private var openURL
    @State private var status: WorkBuddyStatus?
    @State private var login: WorkBuddyLoginSession?
    @State private var cookieText = ""
    @State private var busy = false
    @State private var error: String?
    @State private var notice: String?

    var body: some View {
        Form {
            Section("登录状态") {
                if let status {
                    LabeledContent("状态", value:
                        status.loggedIn == true ? "已登录" : "未登录")
                    if let mode = status.authMode {
                        LabeledContent("登录方式", value:
                            mode == "token" ? "Headless 授权（token）"
                                            : "Cookie 导入")
                    }
                    if let model = status.model {
                        LabeledContent("默认模型", value: model)
                    }
                    if status.hasToken == true,
                       let exp = status.tokenExpiresAt {
                        LabeledContent("Token 过期", value: dateText(exp))
                    }
                    if status.hasSession == true,
                       let exp = status.sessionExpiresAt {
                        LabeledContent("Cookie 过期", value: dateText(exp))
                    }
                    if let note = status.note, !note.isEmpty {
                        Text(note)
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                } else if error == nil {
                    HStack(spacing: 8) {
                        ProgressView()
                        Text("加载中…").foregroundStyle(.secondary)
                    }
                }
                Button("刷新状态") { Task { await load() } }
                    .disabled(busy)
            }
            Section {
                if let login, login.isWaiting {
                    Text(login.detail
                         ?? "请在浏览器完成授权，完成后自动生效。")
                        .font(.footnote).foregroundStyle(.secondary)
                    if let raw = login.authURL,
                       let url = URL(string: raw) {
                        Button {
                            openURL(url)
                        } label: {
                            Label("打开授权链接",
                                  systemImage: "safari")
                        }
                        Text(raw)
                            .font(.caption2.monospaced())
                            .textSelection(.enabled)
                            .foregroundStyle(.secondary)
                    }
                    HStack(spacing: 8) {
                        ProgressView()
                        Text("等待授权完成…")
                            .foregroundStyle(.secondary)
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
                    if let login, !login.isWaiting,
                       let detail = login.detail {
                        Text(detail)
                            .font(.footnote)
                            .foregroundStyle(
                                login.state == "done" ? .green
                                                      : .secondary)
                    }
                }
            } header: {
                Text("Headless 登录")
            } footer: {
                Text("生成授权链接，在浏览器用 Google / GitHub / X 等完成登录，服务器自动拿到 token 并保鲜，不用导出 cookie，也没有常驻浏览器。")
            }
            Section {
                TextEditor(text: $cookieText)
                    .font(.caption.monospaced())
                    .frame(minHeight: 90)
                Button {
                    Task { await importCookies() }
                } label: {
                    Label("导入 Cookie", systemImage: "square.and.arrow.down")
                }
                .disabled(busy || cookieText
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                    .isEmpty)
            } header: {
                Text("Cookie 导入（兜底）")
            } footer: {
                Text("粘贴 Cookie-Editor 导出的 workbuddy.ai JSON 数组。只存服务器（0600），不落本机。")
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
        .task(id: login?.id) { await pollLogin() }
    }

    private func dateText(_ epoch: Int) -> String {
        Date(timeIntervalSince1970: TimeInterval(epoch))
            .formatted(date: .abbreviated, time: .shortened)
    }

    private func load() async {
        do {
            status = try await api.workBuddyStatus()
            error = nil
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
            login = try await api.workBuddyLoginStart()
            AppLog.log("workbuddy", "headless login started")
            if let raw = login?.authURL, let url = URL(string: raw) {
                openURL(url)
            }
        } catch {
            self.error = error.localizedDescription
        }
    }

    /// Poll while a login is waiting; the server session is
    /// the truth, this only mirrors it into the page.
    private func pollLogin() async {
        guard let id = login?.id, login?.isWaiting == true else {
            return
        }
        while !Task.isCancelled {
            try? await Task.sleep(for: .seconds(3))
            if Task.isCancelled { return }
            guard let fresh = try? await api
                .workBuddyLoginStatus(id: id) else { continue }
            login = fresh
            if !fresh.isWaiting {
                AppLog.log("workbuddy",
                           "headless login \(fresh.state ?? "?")")
                if fresh.state == "done" {
                    notice = "登录成功"
                }
                await load()
                return
            }
        }
    }

    private func cancelLogin() async {
        guard let id = login?.id else { return }
        busy = true
        defer { busy = false }
        do {
            login = try await api.workBuddyLoginCancel(id: id)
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
            let result = try await api.workBuddyImportCookies(cookies)
            cookieText = ""
            notice = result.loggedIn == true
                ? "导入成功，已登录"
                : "已导入 \(result.imported ?? 0) 个 cookie"
                    + (result.note.map { "：\($0)" } ?? "")
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }
}
