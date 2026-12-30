import SwiftUI
import UIKit

/// Web settings tile palette (web/assets/settings.js):
/// 25px colored rounded-square icon blocks, white glyph.
enum SettingsTilePalette {
    static let appearance = Color(hex: 0x8258DA)
    static let session = Color(hex: 0x259E67)
    static let host = Color(hex: 0x317BE0)
    static let harness = Color(hex: 0x475266)
    static let childNode = Color(hex: 0x128D9C)
    static let publicAddress = Color(hex: 0x248CCA)
    static let plugin = Color(hex: 0xD47C1C)
    static let extBot = Color(hex: 0x605AD8)
    static let mail = Color(hex: 0x2785DF)
    static let password = Color(hex: 0x65768D)
    static let importExport = Color(hex: 0x29956F)
}

/// Shared settings row label: colored rounded-square tile
/// (25pt, white icon) + title, matching the Web console's
/// settings menu. Every settings navigation row uses this.
struct SettingsTileLabel: View {
    let title: String
    let systemImage: String
    let color: Color
    var emphasized = false

    var body: some View {
        HStack(spacing: 12) {
            ZStack {
                RoundedRectangle(cornerRadius: 6)
                    .fill(color)
                Image(systemName: systemImage)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
            }
            .frame(width: 25, height: 25)
            Text(title)
                .font(emphasized ? .body.weight(.semibold) : .body)
                .foregroundStyle(.primary)
        }
    }
}

/// Server info, theme/layout prefs (synced via /api/prefs),
/// password change, settings export, version-update banner,
/// sign out. Sign-out POSTs /logout (best effort) then calls
/// `onSignOut` so the integrator clears local credentials
/// (AppModel.signOut) even if the POST fails.
struct SettingsView: View {
    let api: APIClient
    var onSignOut: () -> Void
    var onOpenPane: ((String) -> Void)?

    @AppStorage("appTheme") private var themeRaw = AppTheme.warm.rawValue
    @AppStorage("listDensity") private var densityRaw = ListDensity.compact.rawValue
    @AppStorage("sidebarWidthLandscape") private var sidebarWidthLandscape = 300.0
    @AppStorage(SplashQuoteLogic.defaultsKey)
    private var splashQuoteSeconds = SplashQuoteLogic.defaultSeconds
    @AppStorage(PerfProbe.defaultsKey) private var perfProbe = false
    @AppStorage(DebugLogic.enabledDefaultsKey)
    private var debugServerOn = false
    @State private var debugToken: String?
    @State private var debugCopied = false
    @State private var debugPortText = String(
        DebugServer.configuredPort)
    @State private var debugPortError: String?
    @State private var debugStatusTick = 0
    @State private var confirmingDebugRotate = false
    @State private var settings: ServerSettings?
    @State private var version: String?
    @State private var baselineVersion: String?
    @State private var updateAvailable = false
    @State private var prefs: [String: String] = [:]
    @State private var prefsLoaded = false
    /// Per-harness default interface (prefs interface_defaults,
    /// a JSON string); native until the server copy loads.
    @State private var interfaceDefaults = InterfaceDefaults()
    @State private var error: String?
    @State private var notice: String?
    @State private var confirmingSignOut = false
    @State private var exportText: String?
    @State private var exporting = false
    @State private var busy = false

    private var theme: AppTheme {
        AppTheme(rawValue: themeRaw) ?? .warm
    }

    /// Marketing version = release version (VERSION /
    /// CHANGELOG), kept in sync in project.yml each release.
    static var appVersion: String {
        let v = Bundle.main.infoDictionary?[
            "CFBundleShortVersionString"] as? String ?? "?"
        let b = Bundle.main.infoDictionary?[
            "CFBundleVersion"] as? String ?? "?"
        return "\(v) (\(b))"
    }

    var body: some View {
        Form {
            if updateAvailable {
                Section {
                    Label("服务器已更新到 \(version ?? "新版本")，请刷新或重连",
                          systemImage: "arrow.down.circle.fill")
                        .foregroundStyle(.orange)
                    Button("知道了") {
                        baselineVersion = version
                        updateAvailable = false
                    }
                }
            }
            // Web settings menu (web/assets/settings.js):
            // groups of menu rows only — every panel is
            // folded by default and a tap pushes the next
            // level, exactly like the Web console. Nothing
            // renders expanded inline on this top level.
            Section("通用") {
                NavigationLink {
                    appearancePage
                } label: {
                    SettingsTileLabel(
                        title: "外观与侧栏",
                        systemImage: "paintpalette.fill",
                        color: SettingsTilePalette.appearance)
                }
                NavigationLink {
                    sessionPage
                } label: {
                    SettingsTileLabel(
                        title: "会话与分享",
                        systemImage: "bubble.left.and.bubble.right.fill",
                        color: SettingsTilePalette.session)
                }
            }
            Section("账号") {
                NavigationLink {
                    Form { AccountsSection() }
                        .navigationTitle("账号与服务器")
                        .navigationBarTitleDisplayMode(.inline)
                        .appThemed()
                } label: {
                    SettingsTileLabel(
                        title: "账号与服务器",
                        systemImage: "person.crop.circle",
                        color: SettingsTilePalette.host)
                }
            }
            Section("主机与连接") {
                NavigationLink {
                    AdminView(api: api, group: .hosts,
                              initialSection: .hosts)
                } label: {
                    SettingsTileLabel(
                        title: "主机管理",
                        systemImage: "desktopcomputer",
                        color: SettingsTilePalette.host)
                }
                NavigationLink {
                    HarnessAdminView(api: api)
                        .navigationTitle("Harness 管理")
                        .navigationBarTitleDisplayMode(.inline)
                } label: {
                    SettingsTileLabel(
                        title: "Harness 管理",
                        systemImage: "terminal.fill",
                        color: SettingsTilePalette.harness)
                }
                NavigationLink {
                    AdminView(api: api, group: .hosts,
                              initialSection: .federation)
                } label: {
                    SettingsTileLabel(
                        title: "子节点接入",
                        systemImage: "point.3.connected.trianglepath.dotted",
                        color: SettingsTilePalette.childNode)
                }
                NavigationLink {
                    AdminView(api: api, group: .hosts,
                              initialSection: .tunnel)
                } label: {
                    SettingsTileLabel(
                        title: "公网地址", systemImage: "globe",
                        color: SettingsTilePalette.publicAddress)
                }
                NavigationLink {
                    ImportedChatsView(api: api)
                } label: {
                    SettingsTileLabel(
                        title: "导入的分享",
                        systemImage: "square.and.arrow.down",
                        color: SettingsTilePalette.importExport)
                }
            }
            Section("插件与 Bot") {
                NavigationLink {
                    AdminView(api: api, group: .plugins,
                              initialSection: .plugins)
                } label: {
                    SettingsTileLabel(
                        title: "插件",
                        systemImage: "puzzlepiece.extension.fill",
                        color: SettingsTilePalette.plugin)
                }
                NavigationLink {
                    AdminView(api: api, group: .plugins,
                              initialSection: .extBots)
                } label: {
                    SettingsTileLabel(
                        title: "外部机器人", systemImage: "cpu.fill",
                        color: SettingsTilePalette.extBot)
                }
                NavigationLink {
                    AdminView(api: api, group: .plugins,
                              initialSection: .relay)
                } label: {
                    SettingsTileLabel(
                        title: "委派",
                        systemImage: "arrow.left.arrow.right",
                        color: SettingsTilePalette.extBot)
                }
                // Web puts 邮件通知 in 插件与 Bot, not 系统.
                NavigationLink {
                    AdminDeepView(api: api, scope: .mail)
                } label: {
                    SettingsTileLabel(
                        title: "邮件通知", systemImage: "envelope.fill",
                        color: SettingsTilePalette.mail)
                }
                NavigationLink {
                    BotsView(api: api, hosts: [],
                             onOpenPane: { onOpenPane?($0) })
                } label: {
                    SettingsTileLabel(
                        title: "Bots", systemImage: "person.2.fill",
                        color: SettingsTilePalette.extBot)
                }
                // Muse 账号 / WorkBuddy 登录等插件自有设置不在
                // 顶层单开入口：插件在 plugin.toml 声明
                // [settings] native，入口在「插件」列表每行的
                // 齿轮里（PluginSettingsView）。
            }
            Section("Agent 调用") {
                NavigationLink {
                    AgentsView(api: api, paneId: nil)
                } label: {
                    SettingsTileLabel(
                        title: "Agent 调用",
                        systemImage: "arrow.triangle.branch",
                        color: SettingsTilePalette.harness)
                }
            }
            Section("系统") {
                NavigationLink {
                    ChangePasswordView(api: api) {
                        notice = "密码已修改，其他设备需重新登录"
                    }
                } label: {
                    SettingsTileLabel(
                        title: "修改密码", systemImage: "lock.fill",
                        color: SettingsTilePalette.password)
                }
                NavigationLink {
                    exportPage
                } label: {
                    SettingsTileLabel(
                        title: "导入 / 导出",
                        systemImage: "arrow.up.arrow.down",
                        color: SettingsTilePalette.importExport)
                }
                NavigationLink {
                    serverInfoPage
                } label: {
                    SettingsTileLabel(
                        title: "服务器信息 / 版本",
                        systemImage: "info.circle.fill",
                        color: SettingsTilePalette.password)
                }
                NavigationLink {
                    LogFeedbackView(api: api)
                } label: {
                    SettingsTileLabel(
                        title: "日志反馈",
                        systemImage: "doc.text.magnifyingglass",
                        color: SettingsTilePalette.password)
                }
                NavigationLink {
                    diagnosticsPage
                } label: {
                    SettingsTileLabel(
                        title: "系统诊断 / MCP 调试",
                        systemImage: "stethoscope",
                        color: SettingsTilePalette.harness)
                }
            }
            if let notice {
                Section { Text(notice).foregroundStyle(.green) }
            }
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            Section {
                Button(role: .destructive) {
                    confirmingSignOut = true
                } label: {
                    Text(busy ? "退出中…" : "退出登录")
                        .frame(maxWidth: .infinity)
                        .multilineTextAlignment(.center)
                }
                .disabled(busy)
            } footer: {
                Text("退出会删除当前账号及其凭据；其他已保存账号保留，可在「账号与服务器」快速切换。")
            }
        }
        .navigationTitle("设置")
        .appThemed()
        .onAppear {
            // Read-only load: opening Settings must
            // never mint/refresh the token.
            debugToken = DebugServer.token()
            debugPortText = String(
                DebugServer.configuredPort)
        }
        .confirmationDialog("退出登录？",
                            isPresented: $confirmingSignOut,
                            titleVisibility: .visible) {
            Button("退出登录", role: .destructive) { signOut() }
            Button("取消", role: .cancel) {}
        }
        .refreshable { await load() }
        .task { await load() }
        .task { await pollVersion() }
    }

    // MARK: - folded sub-pages (Web panels)

    private var appearancePage: some View {
        Form {
            Section {
            SettingsTileLabel(
                title: "外观与侧栏", systemImage: "paintpalette.fill",
                color: SettingsTilePalette.appearance, emphasized: true)
            themePicker
            if AppTheme(rawValue: themeRaw) == nil {
                Text("当前使用扩展中心主题 \(UserDefaults.standard.string(forKey: "extThemeLabel") ?? themeRaw)，在插件 → 扩展中心管理。")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Text("与 Web 控制台共用同一偏好，切换会同步到服务器（/api/prefs）。")
                .font(.caption).foregroundStyle(.secondary)
            SettingsTileLabel(
                title: "启动页格言", systemImage: "quote.bubble.fill",
                color: SettingsTilePalette.appearance, emphasized: true)
            Stepper(value: $splashQuoteSeconds,
                    in: 0...SplashQuoteLogic.maxSeconds) {
                HStack {
                    Text("停留时间")
                    Spacer()
                    Text(splashQuoteSeconds == 0
                         ? "关闭"
                         : "\(splashQuoteSeconds) 秒")
                        .foregroundStyle(.secondary)
                }
            }
            Text("应用启动时显示每日名人格言，倒计时结束自动跳过，点击任意处强制跳过；设为关闭则不显示。内容在格言下并行加载，不拖慢启动。")
                .font(.caption).foregroundStyle(.secondary)
            SettingsTileLabel(
                title: "布局与偏好", systemImage: "rectangle.3.group.fill",
                color: SettingsTilePalette.appearance, emphasized: true)
            Picker("列表密度", selection: $densityRaw) {
                ForEach(ListDensity.allCases) { d in
                    Text(d.rawValue).tag(d.rawValue)
                }
            }
            .pickerStyle(.segmented)
            // Live preview: sample rows at the chosen density.
            VStack(spacing: (ListDensity(rawValue: densityRaw)
                             ?? .compact).sectionSpacing) {
                ForEach(["#32 codex_tmuxweb", "#580 规划小托福评测",
                         "#52 kimi"], id: \.self) { title in
                    HStack(spacing: 10) {
                        Circle().fill(.green)
                            .frame(width: 8, height: 8)
                        Text(title).font(.system(size: 15,
                                                 weight: .medium))
                            .lineLimit(1)
                        Spacer()
                        Text("localhost").font(.caption2)
                            .foregroundStyle(.tertiary)
                    }
                    .padding(.horizontal, 16)
                    .frame(height: (ListDensity(rawValue: densityRaw)
                                    ?? .compact).rowHeight)
                    .background(Color.twSecondaryGroupedBackground,
                                in: RoundedRectangle(cornerRadius: 10))
                }
            }
            .animation(.spring(response: 0.3, dampingFraction: 0.85),
                       value: densityRaw)
            .listRowInsets(EdgeInsets(top: 6, leading: 16,
                                      bottom: 6, trailing: 16))
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("横屏侧边栏宽度")
                    Spacer()
                    Text("\(Int(sidebarWidthLandscape)) pt")
                        .font(.caption.monospaced())
                        .foregroundStyle(.secondary)
                }
                Slider(value: $sidebarWidthLandscape,
                       in: 220...420, step: 10)
                // Live preview: sidebar/chat split at the
                // chosen width (scaled to the row).
                GeometryReader { geo in
                    let scale = geo.size.width / 844
                    HStack(spacing: 0) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("会话").font(.caption2.weight(.semibold))
                            ForEach(["#32 codex", "#618 a100",
                                     "#580 小托福"], id: \.self) { t in
                                Text(t).font(.caption2)
                                    .lineLimit(1)
                            }
                            Spacer()
                        }
                        .padding(6)
                        .frame(width: CGFloat(sidebarWidthLandscape) * scale,
                               alignment: .leading)
                        .background(Color.twTertiaryFill)
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Chat").font(.caption2.weight(.semibold))
                            Text("最后一条消息…")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                            Spacer()
                        }
                        .padding(6)
                        .frame(maxWidth: .infinity,
                               alignment: .leading)
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 10))
                }
                .frame(height: 72)
                .animation(.spring(response: 0.3,
                                   dampingFraction: 0.85),
                           value: sidebarWidthLandscape)
            }
            Picker("布局", selection: Binding(
                get: { prefs["layout"] ?? AppLayout.stored.rawValue },
                set: { value in
                    prefs["layout"] = value
                    AppLayout.stored = AppLayout(rawValue: value) ?? .auto
                    syncPrefs(["layout": value])
                })) {
                ForEach(AppLayout.allCases) { layout in
                    Text(layout.label).tag(layout.rawValue)
                }
            }
            .disabled(!prefsLoaded)
            Text("自动跟随主题（绒紫→紧凑、松墨→工作台）。紧凑在窄屏收起主页/搜索入口；工作台在宽屏改侧栏分栏。窄屏专用布局在宽屏自动退回经典，反之亦然。")
                .font(.caption2).foregroundStyle(.secondary)
            prefPicker("侧栏", key: "sidebar", choices: [
                ("pane", "显示"), ("none", "隐藏"),
            ])
            prefPicker("悬停预览延迟", key: "preview", choices: [
                ("off", "关闭"), ("1", "1 秒"),
                ("2", "2 秒"), ("3", "3 秒"),
            ])
            prefPicker("文件直连传输", key: "transfer", choices: [
                ("off", "关闭"), ("on", "开启"),
            ])
            prefPicker("手动检查提问", key: "manual_inspect", choices: [
                ("off", "关闭"), ("on", "开启"),
            ])
            if !prefsLoaded {
                HStack(spacing: 8) {
                    ProgressView()
                    Text("偏好加载中…").foregroundStyle(.secondary)
                }
            }
            }
        }
        .navigationTitle("外观与侧栏")
        .navigationBarTitleDisplayMode(.inline)
        .appThemed()
    }

    private var sessionPage: some View {
        Form {
            Section {
            SettingsTileLabel(
                title: "默认会话界面",
                systemImage: "bubble.left.and.bubble.right.fill",
                color: SettingsTilePalette.session, emphasized: true)
            ForEach(interfaceDefaults.catalog) { harness in
                InterfaceDefaultRow(
                    harness: harness,
                    mode: interfaceDefaults.mode(for: harness.id),
                    disabled: !prefsLoaded
                ) { mode in
                    interfaceDefaults = interfaceDefaults
                        .setting(harness.id, to: mode)
                    let json = interfaceDefaults.jsonString
                    prefs["interface_defaults"] = json
                    syncPrefs(["interface_defaults": json])
                }
                .equatable()
            }
            if !prefsLoaded {
                HStack(spacing: 8) {
                    ProgressView()
                    Text("默认界面加载中…").foregroundStyle(.secondary)
                }
            }
            Text("新建会话默认使用的界面，与 Web 控制台共用同一偏好（/api/prefs 的 interface_defaults）。新建时可单次覆盖，不改变这里的默认。Hermes 的终端始终保留，只切换普通消息的发送方式。")
                .font(.caption).foregroundStyle(.secondary)
            SettingsTileLabel(
                title: "推送通知", systemImage: "bell.fill",
                color: SettingsTilePalette.mail, emphasized: true)
            Toggle("needs-you 推送", isOn: Binding(
                get: { PushManager.shared.isEnabled },
                set: { PushManager.shared.isEnabled = $0 }))
                .task { await PushManager.shared.refreshStatus() }
            LabeledContent("状态", value: PushManager.shared.statusText)
            Text("窗格等你回答时推送，点击通知直达该窗格。需要带推送权限的签名构建（TestFlight/开发者证书），侧载重签通常收不到。")
                .font(.caption).foregroundStyle(.secondary)
            }
            Section("会话") {
                NavigationLink {
                    AdminView(api: api, group: .sessions)
                } label: {
                    SettingsTileLabel(
                        title: "会话休眠 / 对话快照",
                        systemImage: "moon.zzz.fill",
                        color: SettingsTilePalette.session)
                }
                NavigationLink {
                    SharesView(api: api)
                } label: {
                    SettingsTileLabel(
                        title: "分享链接", systemImage: "link",
                        color: SettingsTilePalette.session)
                }
                NavigationLink {
                    ShareGuestView(serverURL: api.config.baseURL)
                } label: {
                    SettingsTileLabel(
                        title: "打开分享链接",
                        systemImage: "link.badge.plus",
                        color: SettingsTilePalette.session)
                }
            }
        }
        .navigationTitle("会话与分享")
        .navigationBarTitleDisplayMode(.inline)
        .appThemed()
    }

    private var exportPage: some View {
        Form {
            Section {
            Button {
                exportSettings()
            } label: {
                SettingsTileLabel(
                    title: exporting ? "导出中…" : "导出设置 JSON",
                    systemImage: "arrow.up.arrow.down",
                    color: SettingsTilePalette.importExport)
            }
            .disabled(exporting)
            if let exportText {
                Text(exportText)
                    .font(.caption2.monospaced())
                    .lineLimit(8)
                    .textSelection(.enabled)
                ShareLink(item: exportText) {
                    Label("分享导出 JSON…",
                          systemImage: "square.and.arrow.up")
                }
                Button {
                    UIPasteboard.general.string = exportText
                    notice = "导出 JSON 已复制"
                } label: {
                    Label("复制导出 JSON", systemImage: "doc.on.doc")
                }
            }
            } footer: {
                Text("导出包含主机凭据明文，请妥善保管。Web 端导出时会先加密；加密导入在 iOS 上暂未实现，请在 Web 控制台导入。")
            }
        }
        .navigationTitle("导入 / 导出")
        .navigationBarTitleDisplayMode(.inline)
        .appThemed()
    }

    private var serverInfoPage: some View {
        Form {
            Section {
        LabeledContent("地址", value: api.config.baseURL.absoluteString)
        LabeledContent("凭据类型",
                       value: api.config.usesToken ? "API token" : "登录密码")
        LabeledContent("服务器版本", value: version ?? "…")
        LabeledContent("App 版本", value: Self.appVersion)
        if let release = settings?.release {
            LabeledContent("Release", value: release)
        }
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
        }
        .navigationTitle("服务器信息 / 版本")
        .navigationBarTitleDisplayMode(.inline)
        .appThemed()
    }

    private var diagnosticsPage: some View {
        Form {
            Section {
                Toggle("性能探针（PerfProbe）", isOn: $perfProbe)
                    .onChange(of: perfProbe) {
                        PerfProbe.setEnabled(perfProbe)
                    }
            } header: {
                Text("系统诊断")
            } footer: {
                Text("默认关闭。开启后每 10 秒把帧率直方图、卡顿、输入延迟、body 次数和内存写入日志（不记消息内容），复现卡顿后到「日志反馈」一键上传。")
            }
            Section {
                Toggle("远程调试服务（局域网 / tailnet）",
                       isOn: $debugServerOn)
                    .onChange(of: debugServerOn) {
                        DebugServer.shared
                            .setEnabled(debugServerOn)
                        debugToken = DebugServer.token()
                        debugCopied = false
                        debugStatusTick += 1
                    }
                HStack {
                    Text("监听端口")
                    Spacer()
                    TextField("8765", text: $debugPortText)
                        .keyboardType(.numberPad)
                        .multilineTextAlignment(.trailing)
                        .frame(width: 90)
                    Button("应用") {
                        if DebugServer.shared
                            .setPort(debugPortText) {
                            debugPortError = nil
                            debugPortText = String(
                                DebugServer.configuredPort)
                        } else {
                            debugPortError =
                                "端口需为 1024–65535 的整数"
                        }
                        debugStatusTick += 1
                    }
                }
                if let debugPortError {
                    Text(debugPortError)
                        .font(.footnote)
                        .foregroundStyle(.red)
                }
                LabeledContent("当前端口", value:
                    "\(DebugServer.configuredPort)"
                    + (DebugServer.shared.status.boundPort
                        .map { "（监听中 \($0)）" }
                        ?? (debugServerOn
                            ? "（未监听）" : "（已关闭）")))
                    .id(debugStatusTick)
                if let err = DebugServer.shared.status.error,
                   debugServerOn {
                    Text(err)
                        .font(.footnote)
                        .foregroundStyle(.red)
                        .id(debugStatusTick)
                }
                LabeledContent("token 状态", value:
                    debugToken == nil
                        ? "未生成（开启时生成一次）"
                        : "已保存 · 持久不变，主动轮换才换")
                if debugToken != nil {
                    LabeledContent("token 存储", value:
                        DebugServer.tokenStorage
                            .disclosure)
                        .id(debugStatusTick)
                }
                if let created = DebugServer.tokenCreatedAt,
                   debugToken != nil {
                    LabeledContent("token 生成于", value:
                        created.formatted(
                            date: .abbreviated,
                            time: .shortened))
                }
                if let debugToken {
                    Text(debugToken)
                        .font(.caption.monospaced())
                        .textSelection(.enabled)
                    HStack {
                        Button(debugCopied ? "已复制" : "复制 token") {
                            UIPasteboard.general.string =
                                debugToken
                            debugCopied = true
                        }
                        Spacer()
                        Button("轮换 token",
                               role: .destructive) {
                            confirmingDebugRotate = true
                        }
                    }
                } else {
                    Button("生成 token") {
                        debugToken =
                            DebugServer.ensureToken()
                    }
                }
            } header: {
                Text("系统 · MCP 调试")
            } footer: {
                Text("默认关闭，每次启动 App 都回到关闭，需手动开启。开启后在本机所设端口（默认 8765，可改避冲突）提供只读调试接口（状态/日志/性能/网络/截图），接受局域网来源（10/8、172.16/12、192.168/16、链路本地、ULA）与 Tailscale tailnet 来源（100.64.0.0/10、fd7a:115c:a1e0::/48），且必须带上面的 Bearer token；公网来源一律拒绝。局域网是明文 HTTP，同网段设备能看到流量，只在可信网络开启。截图包含当前屏幕内容，只给可信的调试端。随时关闭开关即停监听、断开现有连接、终止在途请求，端口随即不可达。token 持久保存：优先 Keychain（首次解锁后可用）；侧载导致 Keychain 不可用时兜底 App 容器文件（CompleteUntilFirstUserAuthentication 保护等级、排除 iCloud/iTunes 备份，弱于 Keychain，上方「token 存储」明示当前实际位置）。开关/重启/升级都不刷新，只有主动轮换才换；轮换先清除旧兜底文件，旧 token 立即失效。MCP 客户端端口用 TMUXWEB_IOS_DEBUG_PORT 对齐。")
            }
        }
        .navigationTitle("系统诊断 / MCP 调试")
        .navigationBarTitleDisplayMode(.inline)
        .appThemed()
        .confirmationDialog(
            "轮换 token？旧 token 立即失效，调试端需更新。",
            isPresented: $confirmingDebugRotate,
            titleVisibility: .visible) {
            Button("轮换", role: .destructive) {
                debugToken = DebugServer.rotateToken()
                debugCopied = false
            }
            Button("取消", role: .cancel) {}
        }
    }

    // MARK: - theme

    private var themePicker: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 96), spacing: 10)],
                  spacing: 10) {
            ForEach(AppTheme.allCases) { candidate in
                Button {
                    selectTheme(candidate)
                } label: {
                    VStack(spacing: 6) {
                        // iOS preview: semantic surface, assistant
                        // bubble gray, user bubble in theme accent.
                        ZStack {
                            RoundedRectangle(cornerRadius: 10)
                                .fill(Color.twSecondaryBackground)
                            VStack(spacing: 4) {
                                Capsule()
                                    .fill(Color.twTertiaryFill)
                                    .frame(width: 34, height: 12)
                                    .frame(maxWidth: .infinity,
                                           alignment: .leading)
                                Capsule()
                                    .fill(candidate.accentColor)
                                    .frame(width: 34, height: 12)
                                    .frame(maxWidth: .infinity,
                                           alignment: .trailing)
                            }
                            .padding(.horizontal, 10)
                        }
                        .frame(height: 44)
                        .overlay {
                            RoundedRectangle(cornerRadius: 10)
                                .stroke(candidate == theme
                                            ? candidate.accentColor
                                            : Color.secondary.opacity(0.3),
                                        lineWidth: candidate == theme ? 2.5 : 1)
                        }
                        Text(candidate.label)
                            .font(.caption)
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                        Text(candidate.hint)
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.vertical, 4)
    }

    private func selectTheme(_ candidate: AppTheme) {
        themeRaw = candidate.rawValue
        prefs["theme"] = candidate.rawValue
        syncPrefs(["theme": candidate.rawValue])
    }

    // MARK: - prefs

    private func prefPicker(_ title: String, key: String,
                            choices: [(String, String)]) -> some View {
        Picker(title, selection: Binding(
            get: { prefs[key] ?? choices.first?.0 ?? "" },
            set: { value in
                prefs[key] = value
                syncPrefs([key: value])
            })) {
            ForEach(choices, id: \.0) { choice in
                Text(choice.1).tag(choice.0)
            }
        }
        .disabled(!prefsLoaded)
    }

    private func syncPrefs(_ changes: [String: String]) {
        Task {
            do {
                prefs = try await api.updatePrefs(changes)
                error = nil
            } catch {
                self.error = "偏好同步失败：\(error.localizedDescription)"
            }
        }
    }

    // MARK: - load / version poll / export / sign out

    private func load() async {
        do {
            settings = try await api.settings()
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
        if let loaded = try? await api.prefsWithCatalog() {
            let fetched = loaded.prefs
            let catalog = loaded.catalog
            prefs = fetched
            prefsLoaded = true
            // Server theme wins on load (another device may have set it).
            if let serverTheme = fetched["theme"],
               AppTheme(rawValue: serverTheme) != nil
                || ExtensionThemeStore.accent(for: serverTheme) != nil {
                themeRaw = serverTheme
            }
            if let serverLayout = fetched["layout"],
               let layout = AppLayout(rawValue: serverLayout) {
                AppLayout.stored = layout
            }
            interfaceDefaults = InterfaceDefaults(
                raw: fetched["interface_defaults"],
                catalog: catalog)
        }
        if let current = try? await api.version() {
            version = current
            if baselineVersion == nil {
                baselineVersion = current
            }
        }
    }

    /// Poll /api/version like the web console; a change against the
    /// baseline seen at load means the server was redeployed.
    private func pollVersion() async {
        while !Task.isCancelled {
            try? await Task.sleep(for: .seconds(60))
            if Task.isCancelled { return }
            guard let current = try? await api.version() else { continue }
            if current != version { version = current }
            if let baseline = baselineVersion, current != baseline {
                updateAvailable = true
            } else if baselineVersion == nil {
                baselineVersion = current
            }
        }
    }

    private func exportSettings() {
        exporting = true
        error = nil
        Task {
            do {
                exportText = try await api.exportSettingsJSON()
                notice = "导出完成（包含凭据明文，注意保管）"
            } catch {
                self.error = error.localizedDescription
            }
            exporting = false
        }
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

/// One harness's default-interface picker. Equatable on its
/// value inputs so the settings form skips rows that did not
/// change (the closure is re-created every render).
private struct InterfaceDefaultRow: View, Equatable {
    var harness: InterfaceDefaults.Harness
    var mode: String
    var disabled: Bool
    var onChange: (String) -> Void

    static func == (lhs: InterfaceDefaultRow,
                    rhs: InterfaceDefaultRow) -> Bool {
        lhs.harness == rhs.harness && lhs.mode == rhs.mode
            && lhs.disabled == rhs.disabled
    }

    var body: some View {
        Picker(harness.label, selection: Binding(
            get: { mode },
            set: { onChange($0) })) {
            Text(harness.nativeLabel).tag("native")
            Text(harness.structuredLabel).tag("structured")
        }
        .disabled(disabled)
    }
}

private struct ChangePasswordView: View {
    let api: APIClient
    var onChanged: () -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var current = ""
    @State private var next = ""
    @State private var confirm = ""
    @State private var error: String?
    @State private var busy = false

    private var valid: Bool {
        !current.isEmpty && next.count >= 6 && next == confirm
            && next != current
    }

    var body: some View {
        Form {
            Section {
                SecureField("当前密码", text: $current)
                    SecureField("新密码（至少 6 位）", text: $next)
                    SecureField("再次输入新密码", text: $confirm)
                } footer: {
                    Text("修改后其他设备的登录会话失效，本机保持登录。")
                }
                if !next.isEmpty && next.count < 6 {
                    Section {
                        Text("新密码至少 6 位")
                            .font(.caption).foregroundStyle(.red)
                    }
                }
                if !confirm.isEmpty && next != confirm {
                    Section {
                        Text("两次输入的新密码不一致")
                            .font(.caption).foregroundStyle(.red)
                    }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("修改登录密码")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "修改中…" : "修改") { change() }
                        .disabled(busy || !valid)
                }
            }
    }

    private func change() {
        busy = true
        error = nil
        Task {
            do {
                try await api.changePassword(current: current, next: next)
                onChanged()
                dismiss()
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }
}


/// One-tap diagnostic feedback: preview the sanitized log,
/// upload it to the server (returns an id to quote), share
/// it, or clear it. Log holds counts/geometry/state only —
/// no tokens, no message text.
struct LogFeedbackView: View {
    let api: APIClient
    @State private var preview = ""
    @State private var shareText: String?
    @State private var busy = false
    @State private var notice: String?
    @State private var error: String?
    @State private var logID: String?
    @State private var copied = false

    var body: some View {
        List {
            Section {
                Button {
                    Task { await upload() }
                } label: {
                    Label(busy ? "上传中…" : "一键上传日志到服务器",
                          systemImage: "arrow.up.doc")
                }
                .disabled(busy || preview.isEmpty)
                // report() sync-reads up to 512KiB + 3 regexes;
                // never run it in body — generate on tap only.
                Button {
                    shareText = AppLog.report()
                } label: {
                    Label("分享日志", systemImage: "square.and.arrow.up")
                }
                Button(role: .destructive) {
                    AppLog.clear()
                    preview = ""
                    notice = "日志已清空"
                } label: {
                    Label("清空日志", systemImage: "trash")
                }
            } footer: {
                Text("日志只记滚动/键盘/消息数/错误等决策链，"
                     + "不含 token 与消息全文，上传与分享前都会脱敏。"
                     + "白屏复现后先来这里一键上传，再把返回的日志编号发给开发者。")
            }
            if let logID {
                Section {
                    Button {
                        UIPasteboard.general.string = logID
                        copied = true
                    } label: {
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("已上传，日志编号（点按复制）")
                                    .foregroundStyle(.green)
                                Text(logID).font(.body.monospaced())
                                    .foregroundStyle(.primary)
                            }
                            Spacer()
                            Image(systemName: copied ? "checkmark.circle.fill" : "doc.on.doc")
                                .foregroundStyle(copied ? .green : .secondary)
                        }
                    }
                    if copied {
                        Text("已复制").foregroundStyle(.green)
                    }
                }
            } else if let notice {
                Section { Text(notice).foregroundStyle(.green) }
            }
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            Section("日志预览（尾部）") {
                Text(preview.isEmpty ? "暂无日志" : preview)
                    .font(.caption.monospaced())
                    .textSelection(.enabled)
            }
        }
        .navigationTitle("日志反馈")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear { preview = String(AppLog.readAll().suffix(6000)) }
        .refreshable { preview = String(AppLog.readAll().suffix(6000)) }
        .sheet(item: Binding(
            get: { shareText.map { ShareTextBox(text: $0) } },
            set: { shareText = $0?.text })) { box in
            TextShareSheet(text: box.text)
        }
    }

    private func upload() async {
        busy = true
        defer { busy = false }
        do {
            let id = try await api.uploadClientLog(AppLog.report())
            logID = id
            copied = false
            notice = nil
            error = nil
            AppLog.log("feedback", "uploaded id=\(id)")
            preview = AppLog.readAll()
        } catch {
            self.error = error.localizedDescription
        }
    }
}
