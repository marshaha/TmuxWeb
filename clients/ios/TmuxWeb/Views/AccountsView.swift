import SwiftUI

/// Saved-account picker + add-account form, shared by the
/// setup screen (no active login) and Settings (quick switch).
/// One component, both surfaces — no漏面.
struct AccountsSection: View {
    @Environment(AppModel.self) private var model
    @State private var busyId: String?
    @State private var error: String?
    @State private var showingAdd = false
    @State private var removing: AccountProfile?

    var body: some View {
        Section {
            ForEach(model.profiles) { profile in
                Button { switchTo(profile) } label: {
                    HStack(spacing: 10) {
                        Image(systemName: profile.id == model.activeProfileId
                              ? "checkmark.circle.fill" : "person.crop.circle")
                            .foregroundStyle(profile.id == model.activeProfileId
                                             ? Color.accentColor : .secondary)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(profile.displayName)
                                .foregroundStyle(.primary)
                            Text(profile.subtitle)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                        Spacer()
                        if busyId == profile.id { ProgressView() }
                    }
                }
                .disabled(busyId != nil)
                .swipeActions(edge: .trailing) {
                    Button(role: .destructive) { removing = profile } label: {
                        Label("删除", systemImage: "trash")
                    }
                }
            }
            Button { showingAdd = true } label: {
                Label("添加账号", systemImage: "person.crop.circle.badge.plus")
            }
            if let error {
                Text(error).foregroundStyle(.red).font(.footnote)
            }
        } header: {
            Text("账号与服务器")
        } footer: {
            Text("点按快速切换；凭据存 Keychain，可保存多个服务器/账号。左滑删除。")
        }
        .sheet(isPresented: $showingAdd) {
            NavigationStack {
                AccountFormView { showingAdd = false }
                    .navigationTitle("添加账号")
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button("取消") { showingAdd = false }
                        }
                    }
            }
        }
        .confirmationDialog(
            "删除账号「\(removing?.displayName ?? "")」？凭据一并清除。",
            isPresented: Binding(get: { removing != nil },
                                 set: { if !$0 { removing = nil } }),
            titleVisibility: .visible) {
            Button("删除", role: .destructive) {
                if let removing { model.removeProfile(removing) }
                removing = nil
            }
            Button("取消", role: .cancel) { removing = nil }
        }
    }

    private func switchTo(_ profile: AccountProfile) {
        guard profile.id != model.activeProfileId else { return }
        busyId = profile.id
        error = nil
        Task {
            do { try await model.switchTo(profile) }
            catch { self.error = "切换失败（仍在原账号）：\(error.localizedDescription)" }
            busyId = nil
        }
    }
}

/// Add/login form: name (optional) + server + credential.
/// On success the account is saved and becomes active.
struct AccountFormView: View {
    @Environment(AppModel.self) private var model
    var onDone: (() -> Void)? = nil
    @State private var name = ""
    @State private var urlText = "https://tmux.122990.xyz"
    @State private var credential = ""
    @State private var usesToken = true
    @State private var error: String?
    @State private var busy = false

    var body: some View {
        Form {
            Section("账号") {
                TextField("名称（可选，如 robo / 家里）", text: $name)
                    .autocorrectionDisabled()
                TextField("https://…", text: $urlText)
                    .keyboardType(.URL)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
            }
            Section {
                Picker("凭据类型", selection: $usesToken) {
                    Text("API token").tag(true)
                    Text("登录密码").tag(false)
                }
                SecureField(usesToken ? "服务端 .env 里的 api_token"
                                      : "TmuxWeb 登录密码",
                            text: $credential)
            } footer: {
                Text(usesToken
                     ? "推荐。token 长期有效，存入 Keychain；WebSocket 连接前自动换 session cookie。"
                     : "兜底方案。cookie 7 天过期，过期后需重新输入密码。")
            }
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            Section {
                Button(busy ? "连接中…" : "连接并保存") { connect() }
                    .disabled(busy || credential.isEmpty)
            }
        }
    }

    private func connect() {
        guard let normalized = AccountProfileLogic.normalizedURL(urlText),
              let url = URL(string: normalized) else {
            error = "服务器地址无效"
            return
        }
        busy = true
        error = nil
        Task {
            do {
                try await model.configure(ServerConfig(
                    baseURL: url, credential: credential,
                    usesToken: usesToken, profileName: name))
                onDone?()
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }
}
