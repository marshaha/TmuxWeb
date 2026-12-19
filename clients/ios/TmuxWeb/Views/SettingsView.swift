import SwiftUI

/// Server info + sign out. Sign-out POSTs /logout (best effort)
/// then calls `onSignOut` so the integrator clears local
/// credentials (AppModel.signOut) even if the POST fails.
struct SettingsView: View {
    let api: APIClient
    var onSignOut: () -> Void

    @State private var settings: ServerSettings?
    @State private var version: String?
    @State private var error: String?
    @State private var confirmingSignOut = false
    @State private var busy = false

    var body: some View {
        Form {
            Section("服务器") {
                LabeledContent("地址", value: api.config.baseURL.absoluteString)
                LabeledContent("凭据类型",
                               value: api.config.usesToken ? "API token" : "登录密码")
                LabeledContent("版本", value: version ?? "…")
                if let release = settings?.release {
                    LabeledContent("Release", value: release)
                }
            }
            Section("服务端配置") {
                if let hosts = settings?.hosts {
                    LabeledContent("主机数", value: String(hosts))
                }
                if let source = settings?.passwordSource {
                    LabeledContent("密码来源", value: source)
                }
                if let token = settings?.apiToken {
                    LabeledContent("API token",
                                   value: token ? "已配置" : "未配置")
                }
                if settings == nil && error == nil {
                    HStack(spacing: 8) {
                        ProgressView()
                        Text("加载中…").foregroundStyle(.secondary)
                    }
                }
            }
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            Section {
                Button(role: .destructive) {
                    confirmingSignOut = true
                } label: {
                    Text(busy ? "退出中…" : "退出登录")
                }
                .disabled(busy)
            } footer: {
                Text("退出会清除本机保存的服务器凭据（Keychain）。")
            }
        }
        .navigationTitle("设置")
        .confirmationDialog("退出登录？",
                            isPresented: $confirmingSignOut,
                            titleVisibility: .visible) {
            Button("退出登录", role: .destructive) { signOut() }
            Button("取消", role: .cancel) {}
        }
        .refreshable { await load() }
        .task { await load() }
    }

    private func load() async {
        do {
            settings = try await api.settings()
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
        version = try? await api.version()
    }

    private func signOut() {
        busy = true
        Task {
            // Best effort: local sign-out must not depend on the
            // server being reachable.
            try? await api.logout()
            busy = false
            onSignOut()
        }
    }
}
